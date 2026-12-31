"""Unit tests for Monitoring Event Protocol v2, redaction, backpressure, and adapter plan."""

from __future__ import annotations

import json
import queue
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from ata.api.redaction import redact_response
from ata.core.config.settings import Settings
from ata.core.db import db_session
from ata.core.logging.broker import LogBroker
from ata.core.logging.redaction import redact_event_dict
from ata.execution.evidence import KINDS, SOURCES, normalize_evidence
from ata.monitoring.events import (
    EVENT_TYPES,
    MONITORING_SCHEMA_VERSION,
    BackendLogNormalizer,
    build_event,
    read_new_json_lines,
)
from ata.monitoring.service import MonitoringService
from ata.monitoring.source_watch import diff_files, scan_files
from ata.projects.adapters import get_registry
from ata.projects.adapters.contract import CapabilityNotSupportedError
from ata.projects.repository import ProjectRepository

BASE = Path(__file__).resolve().parents[1] / "evaluation" / "base"


def _ev(**overrides):
    kw = {
        "event_type": "backend_log",
        "monitoring_id": "mon_0123456789abcdef",
        "project_id": "prj_0123456789abcdef",
        "source": "backend",
        "kind": "error",
        "severity": "ERROR",
        "message": "boom",
        "correlation_id": "corr_abc123",
        "payload": {"stream": "stderr"},
    }
    kw.update(overrides)
    return build_event(**kw)


def test_protocol_v2_shape_ids_and_key_names_survive_redaction() -> None:
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=SimpleNamespace(redaction_extra_keys=()))))
    ev = _ev()
    assert ev["schema_version"] == MONITORING_SCHEMA_VERSION == "2.0"
    assert ev["event_type"] in EVENT_TYPES
    assert ev["id"].startswith("mevt_")
    assert ev["monitoring_id"] == "mon_0123456789abcdef"
    assert ev["ts"] and ev["correlation_id"] == "corr_abc123"
    ev2 = _ev()
    assert ev2["id"] != ev["id"]
    # Field names such as monitoring_id must never be scrubbed as secret keys.
    assert redact_event_dict(ev)["monitoring_id"] == ev["monitoring_id"]
    assert redact_response({"items": [ev]}, req)["items"][0]["monitoring_id"] == ev["monitoring_id"]


def test_secrets_redacted_before_build_and_across_all_fields() -> None:
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefgh12345678"
    secret_kv = "hunter2_secret_val"
    ev = _ev(
        message=f"login failed password={secret_kv} token=tok_supersecret_99 Bearer {jwt} https://u:pw123456@127.0.0.1/x?token=qsecret99",
        stack_trace="Error: bad api_key=sk_live_987654321\n    at fn (/app/server.js:3:1)",
        payload={"password": "p@ssw0rd999", "apiKey": "apikey_abcdef123", "headers": {"authorization": "Bearer abcdefgh12345"}, "url": "http://127.0.0.1/api?secret=shhh12345"},
        extra_keys=("customCredential",),
    )
    ev_extra = build_event(
        event_type="source_change",
        monitoring_id="mon_1",
        project_id="prj_1",
        source="system",
        kind="status",
        severity="INFO",
        message="my customCredential=extra_secret_value_999 leaked",
        correlation_id="corr_x",
        extra_keys=("customCredential",),
    )
    blob = json.dumps([ev, ev_extra])
    for secret in ("hunter2_secret_val", "tok_supersecret_99", "pw123456", "qsecret99", "sk_live_987654321", "p@ssw0rd999", "apikey_abcdef123", "abcdefgh12345", "shhh12345", "extra_secret_value_999", jwt):
        assert secret not in blob
    assert "[REDACTED]" in ev["message"] and "[REDACTED]" in ev["stack_trace"]


def test_all_event_types_compatible_with_existing_evidence_normalizer() -> None:
    samples = [
        _ev(event_type="source_change", source="system", kind="status", severity="WARNING"),
        _ev(event_type="backend_log", source="backend", kind="stdout", severity="INFO"),
        _ev(event_type="http_exchange", source="api", kind="http_exchange", severity="INFO", payload={"method": "GET", "path": "/api/users", "status_code": 200, "duration_ms": 3}),
        _ev(event_type="browser_console", source="browser", kind="console_error"),
        _ev(event_type="browser_page_error", source="browser", kind="page_error", stack_trace="Error: x\n    at main (http://127.0.0.1:1234/app.js:1:5)"),
    ]
    for s in samples:
        norm = normalize_evidence(s, execution_id=s["monitoring_id"])
        assert norm["id"] == s["id"]
        assert norm["source"] in SOURCES
        assert norm["kind"] in KINDS
        assert norm["correlation_id"] == s["correlation_id"]
        assert norm["ts"] == s["ts"]
    with pytest.raises(ValueError):
        _ev(event_type="not_a_type")
    with pytest.raises(ValueError):
        _ev(source="external")


def test_backend_log_normalizer_json_timestamps_correlation_and_stacks() -> None:
    n = BackendLogNormalizer()
    assert n.feed("stdout", "   ") is None
    iso = n.feed("stdout", "2026-12-31T12:00:00.123Z info started")
    assert iso["ts"] == "2026-12-31T12:00:00.123Z"

    js = n.feed("stdout", '{"level":"error","message":"query failed","correlation_id":"req_abc12345","password":"pw12345678","duration":12}')
    assert js["severity"] == "ERROR" and js["kind"] == "error"
    assert js["correlation_id"] == "req_abc12345"
    assert js["message"] == "query failed"
    red = build_event(event_type="backend_log", monitoring_id="m", project_id="p", source="backend", payload=js["payload"], message=js["message"], correlation_id=js["correlation_id"], severity=js["severity"], kind=js["kind"])
    assert "pw12345678" not in json.dumps(red)
    assert red["payload"]["fields"]["duration"] == 12

    f1 = n.feed("stderr", "Traceback (most recent call last):", fallback_corr="corr_fb12345")
    f2 = n.feed("stderr", '  File "/workspace/server/app.js", line 42, in handle', fallback_corr="corr_other999")
    f3 = n.feed("stderr", "Error: exploded")
    f4 = n.feed("stderr", "    at handler (/workspace/server/routes/users.js:10:5)")
    assert f3["kind"] == "error"
    assert f4["kind"] == "stack_trace"
    assert f4["correlation_id"] == f3["correlation_id"]
    assert f4["payload"]["frames"][0]["line"] == 10
    assert f1 is not None and f2 is not None

    plain = n.feed("stdout", "plain line without id", fallback_corr="corr_window123")
    assert plain["correlation_id"] == "corr_window123"  # window correlation links nearby sources


def test_queue_backpressure_increments_drop_counter_without_blocking() -> None:
    svc = MonitoringService.__new__(MonitoringService)
    q: queue.Queue = queue.Queue(maxsize=2)
    s = SimpleNamespace(queue=q, lock=threading.Lock(), dropped_events=0)
    for i in range(20):
        svc.offer(s, {"i": i})  # would block if offer used blocking put
    assert s.dropped_events == 18
    assert q.qsize() == 2


def test_source_watch_diff_ignores_node_modules_and_deletions(tmp_path: Path) -> None:
    (tmp_path / "server").mkdir()
    (tmp_path / "server" / "a.js").write_text("const a=1;\n")
    (tmp_path / "node_modules" / "x").mkdir(parents=True)
    (tmp_path / "node_modules" / "x" / "b.js").write_text("const b=1;\n")
    (tmp_path / "gone.js").write_text("let g = 1;\n")
    prev = scan_files(tmp_path)
    assert prev is not None and set(prev) == {"server/a.js", "gone.js"}
    (tmp_path / "server" / "a.js").write_text("const a=22; // changed\n")
    (tmp_path / "gone.js").unlink()
    (tmp_path / "server" / "new.ts").write_text("export const n = 1;\n")
    curr = scan_files(tmp_path)
    changes = dict(diff_files(prev, curr))
    assert changes == {"server/a.js": "modified", "gone.js": "deleted", "server/new.ts": "added"}


def test_read_new_json_lines_only_consumes_complete_lines(tmp_path: Path) -> None:
    p = tmp_path / "events.jsonl"
    p.write_bytes(b'{"a":1}\n{"a":')
    items, off = read_new_json_lines(p, 0)
    assert items == [{"a": 1}]
    with p.open("ab") as f:
        f.write(b"2}\n")
    items2, off2 = read_new_json_lines(p, off)
    assert items2 == [{"a": 2}]
    assert off2 == p.stat().st_size


def test_adapter_monitor_capability_and_safe_start_plan() -> None:
    reg = get_registry()
    mern = reg.get("mern")
    assert mern is not None and mern.supports("monitor")
    plan = mern.monitor("plan", {"root": str(BASE)})
    assert plan["start_argv"] == ["node", "server/app.js"]
    assert plan["sources"]["backend_log"] is True
    with pytest.raises(ValueError):
        mern.monitor("spawn_shell", {"root": str(BASE)})

    py = reg.get("python")
    assert py is not None and not py.supports("monitor")
    assert list(py.capabilities()) == ["detect", "profile"]
    with pytest.raises(CapabilityNotSupportedError):
        reg.invoke("python", "monitor", "plan", {"root": str(tmp_path_fixture())})


def tmp_path_fixture() -> Path:
    return BASE


@pytest.mark.parametrize(
    "script",
    [
        "node -e \"require('http').createServer()\"",
        "node server/app.js && touch /tmp/pwned",
        "node ../outside.js",
        "node --eval console.log(1)",
        "npm run nonexistent_script_xyz",
    ],
)
def test_malicious_or_unsafe_start_scripts_rejected(tmp_path: Path, script: str) -> None:
    from ata.projects.adapters.mern import _safe_node_start_argv

    (tmp_path / "server.js").write_text("console.log('ok')\n")
    with pytest.raises(ValueError):
        _safe_node_start_argv(tmp_path, {"start": script})


def test_persisted_events_dedup_stable_ids(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ATA_API_TOKEN", "test-local-token")
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    with db_session(settings.db_path):
        pass
    repo = ProjectRepository(settings.db_path)
    proj = repo.create(name="p", root_path=str(tmp_path), adapter_id="mern", config={})
    broker = LogBroker()
    svc = MonitoringService(settings, broker, queue_maxsize=2)
    # Directly exercise persistence + INSERT OR IGNORE dedup via internal batch helper.
    from ata.monitoring.service import _Session

    s = _Session(
        sid="mon_dedup000000000",
        project_id=proj.id,
        root_path=Path(tmp_path),
        adapter_id="mern",
        mode="attached",
        base_url=None,
        port=None,
        sources=[],
        capabilities=[],
        queue_maxsize=2,
        run_dir=settings.runs_dir / "mon_dedup000000000",
        runs_dir=settings.runs_dir,
    )
    with db_session(settings.db_path) as conn:
        conn.execute(
            "INSERT INTO monitoring_sessions (id, project_id, adapter_id, mode, status, created_at) VALUES (?,?,?,?,?,?)",
            (s.id, proj.id, "mern", "attached", "running", "2026-01-01T00:00:00+00:00"),
        )
    item = {"channel": "http", "method": "GET", "path": "/api/health", "status_code": 200, "duration_ms": 1.5}
    svc._process_batch(s, [item])
    first = svc.list_events(monitoring_id=s.id)
    # Replay the same prebuilt events with identical IDs by intercepting _raw_to_events once.
    evs = svc._raw_to_events(s, item)
    orig = svc._raw_to_events
    svc._raw_to_events = lambda _s, _i: evs  # type: ignore[method-assign]
    try:
        svc._process_batch(s, [item, item])
    finally:
        svc._raw_to_events = orig  # type: ignore[method-assign]
    after = svc.list_events(monitoring_id=s.id)
    assert len(first) == 1
    assert len(after) == 2  # 1 unique from first + 1 unique ID from second batch, duplicate ignored
    assert after[0]["id"] == first[0]["id"]
    assert s.persisted_events == 2
