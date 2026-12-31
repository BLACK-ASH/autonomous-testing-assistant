"""Phase 9 integration tests: managed/attached monitoring, protocol v2 stream, security, cleanup."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Self

import pytest
from fastapi.testclient import TestClient

from ata.api.app import create_app
from ata.execution.evidence import normalize_evidence

NODE_BIN = shutil.which("node") or "node"

APP_JS = r"""
const http = require("node:http");
const fs = require("node:fs");
const path = require("node:path");

const app = {
  routes: [],
  get(p, h) { this.routes.push({ method: "GET", path: p, handler: h }); },
  post(p, h) { this.routes.push({ method: "POST", path: p, handler: h }); },
};

app.get("/api/health", function healthHandler(req, res) {
  res.writeHead(200, { "Content-Type": "application/json" });
  res.end(JSON.stringify({ status: "ok" }));
});

app.get("/api/boom", function boomHandler(req, res) {
  console.error("ERROR correlation_id=req_boom_12345 password=supersecret_pw_999 boom triggered");
  console.error("Error: intentional boom\n    at boomHandler (" + __filename + ":20:5)");
  res.writeHead(500, { "Content-Type": "application/json" });
  res.end(JSON.stringify({ error: "boom" }));
});

const HTML = `<!doctype html><html><body><script>
fetch('/api/boom').catch(() => {});
console.error('browser console leaked api_key=browser_secret_987654');
setTimeout(() => { throw new Error('page exploded secret=page_secret_555'); }, 50);
</script></body></html>`;

const server = http.createServer((req, res) => {
  const u = new URL(req.url, "http://127.0.0.1");
  for (const r of app.routes) {
    if (r.method === req.method && r.path === u.pathname) return r.handler(req, res);
  }
  if (u.pathname === "/") {
    res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
    res.end(HTML);
    return;
  }
  res.writeHead(404, { "Content-Type": "application/json" });
  res.end(JSON.stringify({ error: "not found" }));
});

const port = Number(process.env.PORT || process.env.ATA_FIXTURE_PORT || 0);
server.listen(port, "127.0.0.1", () => {
  console.log(JSON.stringify({ level: "info", message: "fixture listening", correlation_id: "req_explicit_corr_42", port: server.address().port }));
});
"""


def _write_fixture(root: Path, *, start_script: str = "node server/app.js") -> Path:
    (root / "server").mkdir(parents=True, exist_ok=True)
    (root / "package.json").write_text(json.dumps({
        "name": "phase9-mon-fixture",
        "version": "1.0.0",
        "private": True,
        "scripts": {"start": start_script},
    }), encoding="utf-8")
    (root / "server" / "app.js").write_text(APP_JS, encoding="utf-8")
    return root


def _free_port(blocked: set[int] | frozenset[int] = frozenset()) -> int:
    for _ in range(30):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            p = int(s.getsockname()[1])
        if p not in blocked:
            return p
    raise RuntimeError("no free loopback port")


def _env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ATA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ATA_ALLOWED_PROJECT_ROOTS", str(tmp_path))


def _register_project(client: TestClient, root: Path, adapter_id: str = "mern") -> str:
    r = client.post("/api/projects", json={"name": "phase9-fixture", "root_path": str(root), "adapter_id": adapter_id})
    assert r.status_code == 200, r.text
    pid = r.json()["project"]["id"] if "project" in r.json() else r.json()["id"]
    ra = client.post(f"/api/projects/{pid}/analyze")
    assert ra.status_code == 200, ra.text
    return pid


def _wait_until(fn, predicate, timeout: float = 25.0, interval: float = 0.2) -> Any:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = fn()
        if predicate(last):
            return last
        time.sleep(interval)
    raise AssertionError(f"condition not met within {timeout}s; last={str(last)[:600]}")


def _events(client: TestClient, sid: str, **params: Any) -> list[dict[str, Any]]:
    r = client.get(f"/api/monitoring/sessions/{sid}/events", params={"limit": 1000, **params})
    assert r.status_code == 200, r.text
    return r.json()["items"]


def _running(client: TestClient, sid: str) -> dict[str, Any]:
    return _wait_until(
        lambda: client.get(f"/api/monitoring/sessions/{sid}").json()["monitoring"],
        lambda s: s["status"] == "running",
        timeout=30.0,
    )


def _procs_with_token(token: str) -> list[int]:
    hits: list[int] = []
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        try:
            cmd = (p / "cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", "ignore")
        except OSError:
            continue
        if token in cmd:
            hits.append(int(p.name))
    return hits


class _SseCollector:
    def __init__(self, client: TestClient, params: dict[str, Any]) -> None:
        self.client = client
        self.params = params
        self.lines: list[str] = []
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.lock = threading.Lock()
        self.stop_flag = threading.Event()
        self.resp: Any = None
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        with contextlib.suppress(Exception), self.client.stream("GET", "/api/monitoring/stream", params=self.params, timeout=30.0) as r:
            self.resp = r
            cur_event = "message"
            for line in r.iter_lines():
                if self.stop_flag.is_set():
                    break
                with self.lock:
                    self.lines.append(line)
                if line.startswith("event:"):
                    cur_event = line.split(":", 1)[1].strip()
                elif line.startswith("data:"):
                    try:
                        data = json.loads(line.split(":", 1)[1].strip())
                    except ValueError:
                        data = {}
                    with self.lock:
                        self.events.append((cur_event, data))

    def __enter__(self) -> Self:
        self.thread.start()
        _wait_until(lambda: self.lines, lambda lines: any("connected" in ln for ln in lines), timeout=5.0)
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop_flag.set()
        with contextlib.suppress(Exception):
            if self.resp is not None:
                self.resp.close()
        self.thread.join(timeout=3.0)


def test_managed_full_stream_stale_redaction_correlation_and_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _write_fixture(tmp_path / "proj")
    _env(tmp_path, monkeypatch)

    with TestClient(create_app()) as client:
        pid = _register_project(client, root)
        cap = client.get("/api/monitoring/capabilities", params={"project_id": pid}).json()
        assert cap["supports_monitor"] is True
        assert set(cap["sources"]["managed"]) == {"source_change", "backend_log", "http_exchange", "browser"}

        r = client.post("/api/monitoring/sessions", json={"project_id": pid, "mode": "managed"})
        assert r.status_code == 200, r.text
        sess = r.json()["monitoring"]
        sid = sess["id"]
        assert sid.startswith("mon_") and sess["monitoring_id"] == sid
        assert sess["status"] in ("starting", "running")
        assert sess["port"] not in (80, 3000, 4000, 6379, 8001, 27017)

        with _SseCollector(client, {"monitoring_id": sid}) as sse:
            s_run = _running(client, sid)
            assert s_run["started_at"] is not None
            assert s_run["base_url"] == f"http://127.0.0.1:{s_run['port']}"

            # All four runtime event types from one unified stream.
            all_ev = _wait_until(
                lambda: _events(client, sid),
                lambda items: {"backend_log", "http_exchange", "browser_console", "browser_page_error"}.issubset(
                    {e["event_type"] for e in items}
                ),
                timeout=35.0,
            )

            # Source edit -> source_change within 2 seconds (measured on host monotonic clock).
            app_file = root / "server" / "app.js"
            t0 = time.monotonic()
            app_file.write_text(APP_JS + "\n// phase9 source change marker\n", encoding="utf-8")
            src_ev = _wait_until(
                lambda: _events(client, sid, event_type="source_change"),
                lambda items: any(e["payload"].get("rel_path") == "server/app.js" for e in items),
                timeout=5.0,
                interval=0.05,
            )
            elapsed = time.monotonic() - t0
            match = next(e for e in src_ev if e["payload"].get("rel_path") == "server/app.js")
            assert elapsed < 2.0, f"source_change took {elapsed:.3f}s (>=2s SLA)"
            assert match["schema_version"] == "2.0"
            assert match["payload"]["reanalysis_required"] is True
            assert match["payload"]["indexed"] is True
            assert len(match["payload"]["surface_ids"]) > 0

            # Stale surfaces marked; re-analysis resolves them.
            stale = _wait_until(
                lambda: client.get("/api/monitoring/stale-surfaces", params={"project_id": pid}).json()["items"],
                lambda items: len(items) > 0,
                timeout=5.0,
            )
            assert all(s["rel_path"] == "server/app.js" for s in stale)
            ra = client.post("/api/monitoring/reanalyze", json={"project_id": pid})
            assert ra.status_code == 200, ra.text
            assert ra.json()["resolved_stale_count"] >= len(stale)
            assert client.get("/api/monitoring/stale-surfaces", params={"project_id": pid}).json()["items"] == []

            # Also resolved via standard project analyze route.
            app_file.write_text(APP_JS + "\n// second edit\n", encoding="utf-8")
            _wait_until(
                lambda: client.get("/api/monitoring/stale-surfaces", params={"project_id": pid}).json()["items"],
                lambda items: len(items) > 0,
                timeout=5.0,
            )
            assert client.post(f"/api/projects/{pid}/analyze").status_code == 200
            assert client.get("/api/monitoring/stale-surfaces", params={"project_id": pid}).json()["items"] == []

            # Protocol v2 shape, stable IDs, correlation, source references, evidence compatibility.
            all_ev = _events(client, sid)
            for ev in all_ev:
                assert ev["schema_version"] == "2.0"
                assert ev["id"].startswith("mevt_")
                assert ev["monitoring_id"] == sid and ev["project_id"] == pid
                assert ev["ts"] and ev["correlation_id"]
                assert ev["source"] in ("browser", "api", "backend", "system")
                norm = normalize_evidence(ev, execution_id=sid)
                assert norm["id"] == ev["id"] and norm["correlation_id"] == ev["correlation_id"]
            assert len({e["id"] for e in all_ev}) == len(all_ev)

            explicit = [e for e in all_ev if e["correlation_id"] == "req_explicit_corr_42"]
            assert explicit and any(e["event_type"] == "backend_log" for e in explicit)

            # Window correlation links browser signals of one page load into shared correlation IDs.
            by_corr: dict[str, set[str]] = {}
            for ev in all_ev:
                by_corr.setdefault(ev["correlation_id"], set()).add(ev["event_type"])
            assert any({"browser_console", "http_exchange"}.issubset(types) for types in by_corr.values()), by_corr

            # Source mapping attached to backend stack and HTTP surface hits.
            http_mapped = [e for e in all_ev if e["event_type"] == "http_exchange" and e["file"]]
            assert http_mapped and http_mapped[0]["file"].endswith("server/app.js")
            be_mapped = [e for e in all_ev if e["event_type"] == "backend_log" and e["file"]]
            assert be_mapped and be_mapped[0]["file"].endswith("server/app.js")

            # Secret redaction before REST, before SQLite persistence, and before SSE.
            secrets = ("supersecret_pw_999", "browser_secret_987654", "page_secret_555")
            rest_blob = json.dumps(all_ev)
            for sec in secrets:
                assert sec not in rest_blob
            assert "[REDACTED]" in rest_blob

            db_path = client.app.state.settings.db_path
            raw_db = sqlite3.connect(str(db_path)).execute(
                "SELECT group_concat(message || coalesce(stack_trace,'') || payload_json, '\n') FROM monitoring_events WHERE monitoring_id=?",
                (sid,),
            ).fetchone()[0] or ""
            for sec in secrets:
                assert sec not in raw_db
            # `session_id` trap check: monitoring_id column value was not scrubbed in DB rows.
            cnt = sqlite3.connect(str(db_path)).execute(
                "SELECT COUNT(*) FROM monitoring_events WHERE monitoring_id=?", (sid,)
            ).fetchone()[0]
            assert cnt == len(all_ev) or cnt >= len(all_ev) - 5

            # SSE delivered matching IDs and redacted data.
            _wait_until(lambda: sse.events, lambda evs: sum(1 for name, _ in evs if name == "monitoring") >= 5, timeout=5.0)
            sse_v2 = [d for name, d in sse.events if name == "monitoring"]
            assert sse_v2 and all(d["schema_version"] == "2.0" for d in sse_v2)
            rest_ids = {e["id"] for e in _events(client, sid)}
            assert all(d["id"] in rest_ids for d in sse_v2)
            sse_blob = json.dumps(sse_v2)
            for sec in secrets:
                assert sec not in sse_blob

        # Managed server runs from snapshot copy in an isolated network namespace:
        # live source edits did not break it (probes still 200 after edit) and host cannot reach it.
        assert not _can_connect(s_run["port"])
        post_edit_200 = _wait_until(
            lambda: _events(client, sid, event_type="http_exchange"),
            lambda evs: sum(
                1 for e in evs
                if e["payload"].get("initiator") == "probe"
                and e["payload"].get("status_code") == 200
                and e["ts"] > match["ts"]
            ) >= 1,
            timeout=8.0,
        )
        assert post_edit_200

        # Stop is idempotent, cleans workspace and owned process tree.
        s1 = client.post(f"/api/monitoring/sessions/{sid}/stop")
        assert s1.status_code == 200 and s1.json()["monitoring"]["status"] == "stopped"
        s2 = client.post(f"/api/monitoring/sessions/{sid}/stop")
        assert s2.status_code == 200 and s2.json()["monitoring"]["status"] == "stopped"
        assert s2.json()["monitoring"]["finished_at"] is not None
        run_dir = client.app.state.settings.runs_dir / sid
        assert not (run_dir / "workspace").exists()
        assert _procs_with_token(sid) == []

        assert client.post("/api/monitoring/sessions/mon_missing000000/stop").status_code == 404
        assert client.get("/api/monitoring/sessions/mon_missing000000").status_code == 404

        # Filter validation rejects bad enums and unsafe correlation filters.
        assert client.get("/api/monitoring/events", params={"event_type": "bogus"}).status_code == 400
        assert client.get("/api/monitoring/events", params={"source": "kernel"}).status_code == 400
        assert client.get("/api/monitoring/events", params={"correlation_id": "bad; DROP TABLE"}).status_code == 400


def test_shutdown_cleans_up_active_managed_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _write_fixture(tmp_path / "proj")
    _env(tmp_path, monkeypatch)
    sid = ""
    with TestClient(create_app()) as client:
        pid = _register_project(client, root)
        sid = client.post("/api/monitoring/sessions", json={"project_id": pid, "mode": "managed"}).json()["monitoring"]["id"]
        _running(client, sid)

    # Exiting app lifespan must stop owned sandboxes and mark session stopped.
    with sqlite3.connect(str(tmp_path / "data" / "ata.db")) as conn:
        row = conn.execute("SELECT status, finished_at FROM monitoring_sessions WHERE id=?", (sid,)).fetchone()
    assert row is not None and row[0] == "stopped" and row[1] is not None
    assert not (tmp_path / "data" / "runs" / sid / "workspace").exists()
    assert _procs_with_token(sid) == []


def test_attached_mode_respects_sources_base_url_and_target_survival(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _write_fixture(tmp_path / "proj")
    _env(tmp_path, monkeypatch)
    port = _free_port({80, 3000, 4000, 6379, 8001, 27017})
    env = {**os.environ, "PORT": str(port), "ATA_FIXTURE_PORT": str(port)}
    proc = subprocess.Popen([NODE_BIN, "server/app.js"], cwd=str(root), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    try:
        _wait_until(
            lambda: _can_connect(port),
            lambda ok: ok,
            timeout=10.0,
        )
        base_url = f"http://127.0.0.1:{port}"

        with TestClient(create_app()) as client:
            pid = _register_project(client, root)
            caps = client.get("/api/monitoring/capabilities", params={"project_id": pid}).json()
            assert "backend_log" in caps["sources"]["managed"]
            assert "backend_log" not in caps["sources"]["attached"]

            # Explicit disallowed source and bad base_urls fail closed with 400.
            assert client.post("/api/monitoring/sessions", json={
                "project_id": pid, "mode": "attached", "base_url": base_url, "sources": ["backend_log"],
            }).status_code == 400
            for bad_url in (
                "http://example.com:1234",
                "http://127.0.0.1:3000",
                "http://user:pw@127.0.0.1:12345",
                "https://127.0.0.1:12345",
            ):
                assert client.post("/api/monitoring/sessions", json={
                    "project_id": pid, "mode": "attached", "base_url": bad_url,
                }).status_code == 400

            # Unreachable loopback port -> 400 and persisted failed session row.
            dead_port = _free_port(set(client.app.state.settings.blocked_ports))
            r_dead = client.post("/api/monitoring/sessions", json={
                "project_id": pid, "mode": "attached", "base_url": f"http://127.0.0.1:{dead_port}",
            })
            assert r_dead.status_code == 400
            sessions = client.get("/api/monitoring/sessions", params={"project_id": pid}).json()["items"]
            assert any(s["status"] == "failed" and s["port"] == dead_port for s in sessions)

            r = client.post("/api/monitoring/sessions", json={
                "project_id": pid, "mode": "attached", "base_url": base_url,
            })
            assert r.status_code == 200, r.text
            sid = r.json()["monitoring"]["id"]
            assert r.json()["monitoring"]["status"] == "running"

            items = _wait_until(
                lambda: _events(client, sid),
                lambda evs: {"http_exchange", "browser_console", "browser_page_error"}.issubset({e["event_type"] for e in evs}),
                timeout=30.0,
            )
            assert all(e["event_type"] != "backend_log" for e in items)
            assert any((e["payload"].get("initiator") == "browser") for e in items if e["event_type"] == "http_exchange")
            assert any((e["payload"].get("initiator") == "probe") for e in items if e["event_type"] == "http_exchange")

            # Source watch works in attached mode too.
            f = root / "server" / "app.js"
            f.write_text(f.read_text(encoding="utf-8") + "\n// attached edit\n", encoding="utf-8")
            _wait_until(
                lambda: _events(client, sid, event_type="source_change"),
                lambda evs: len(evs) > 0,
                timeout=4.0,
            )

            stopped = client.post(f"/api/monitoring/sessions/{sid}/stop").json()["monitoring"]
            assert stopped["status"] == "stopped"
            # Attached monitoring never kills or compromises the target application.
            assert proc.poll() is None
            assert _can_connect(port)
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        proc.wait(timeout=5)


def test_capability_limits_unsafe_plans_and_extra_forbid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _env(tmp_path, monkeypatch)
    py_root = tmp_path / "pyproj"
    py_root.mkdir()
    (py_root / "pyproject.toml").write_text('[project]\nname = "p"\nversion = "0.1.0"\n', encoding="utf-8")
    bad_node = _write_fixture(tmp_path / "badnode", start_script='node -e "require(\'http\').createServer()"')

    with TestClient(create_app()) as client:
        py_id = _register_project(client, py_root, adapter_id="python")
        r_py = client.post("/api/monitoring/sessions", json={"project_id": py_id, "mode": "managed"})
        assert r_py.status_code == 400
        cap_py = client.get("/api/monitoring/capabilities", params={"project_id": py_id}).json()
        assert cap_py["supports_monitor"] is False and cap_py["capabilities"] == ["detect", "profile"]

        bad_id = _register_project(client, bad_node, adapter_id="mern")
        r_bad = client.post("/api/monitoring/sessions", json={"project_id": bad_id, "mode": "managed"})
        assert r_bad.status_code == 400

        # Arbitrary command / extra fields rejected by strict schema.
        r_extra = client.post("/api/monitoring/sessions", json={
            "project_id": bad_id, "mode": "managed", "command": "touch /tmp/pwned",
        })
        assert r_extra.status_code == 422

        assert client.get("/api/monitoring/capabilities", params={"project_id": "prj_missing"}).status_code == 404
        assert client.post("/api/monitoring/sessions", json={"project_id": "prj_missing"}).status_code == 404


@pytest.mark.no_auth_header
def test_monitoring_auth_and_origin_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _env(tmp_path, monkeypatch)
    token = os.environ.get("ATA_API_TOKEN", "test-local-token")
    with TestClient(create_app()) as client:
        assert client.get("/api/monitoring/sessions").status_code == 401
        assert client.get("/api/monitoring/events").status_code == 401
        assert client.get("/api/monitoring/stream").status_code == 401
        assert client.post("/api/monitoring/sessions", json={"project_id": "prj_x"}).status_code == 401

        ok_auth_bad_origin = client.get(
            "/api/monitoring/sessions",
            headers={"X-ATA-Token": token, "Origin": "https://evil.example.com"},
        )
        assert ok_auth_bad_origin.status_code == 403

        bad_host = client.get(
            "/api/monitoring/sessions",
            headers={"X-ATA-Token": token, "Host": "evil.example.com"},
        )
        assert bad_host.status_code == 403


def test_queue_overflow_drop_counter_exposed_in_api_and_persisted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _env(tmp_path, monkeypatch)
    root = _write_fixture(tmp_path / "proj")
    gate = threading.Event()
    entered = threading.Event()

    with TestClient(create_app()) as client:
        pid = _register_project(client, root)
        svc = client.app.state.monitoring_service
        svc.queue_maxsize = 1

        orig_process = svc._process_batch

        def blocking_process(s: Any, batch: list[Any]) -> None:
            entered.set()
            gate.wait(timeout=10.0)
            orig_process(s, batch)

        monkeypatch.setattr(svc, "_process_batch", blocking_process)
        # Attach to a live loopback target with only source_change disabled so producers are quiet;
        # drive queue deterministically through offer while consumer is blocked.
        port = _free_port(set(client.app.state.settings.blocked_ports))
        env = {**os.environ, "PORT": str(port)}
        proc = subprocess.Popen([NODE_BIN, "server/app.js"], cwd=str(root), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            _wait_until(lambda: _can_connect(port), lambda ok: ok, timeout=10.0)
            r = client.post("/api/monitoring/sessions", json={
                "project_id": pid, "mode": "attached", "base_url": f"http://127.0.0.1:{port}",
                "sources": ["source_change"],
            })
            assert r.status_code == 200, r.text
            sid = r.json()["monitoring"]["id"]
            s_internal = svc._sessions[sid]
            svc.offer(s_internal, {"channel": "source", "payload": {"rel_path": "prime.js", "change_type": "modified"}})
            assert entered.wait(timeout=5.0)  # consumer picked first item and is blocked

            for i in range(50):
                svc.offer(s_internal, {"channel": "source", "payload": {"rel_path": f"f{i}.js", "change_type": "modified"}})
            assert s_internal.dropped_events >= 40

            sess = client.get(f"/api/monitoring/sessions/{sid}").json()["monitoring"]
            assert sess["dropped_events"] == s_internal.dropped_events
            assert sess["stats"]["queue_depth"] <= 1
            ev_resp = client.get("/api/monitoring/events", params={"monitoring_id": sid}).json()
            assert ev_resp["dropped_events"] == s_internal.dropped_events

            gate.set()
            stopped = client.post(f"/api/monitoring/sessions/{sid}/stop").json()["monitoring"]
            assert stopped["status"] == "stopped" and stopped["dropped_events"] >= 40
            with sqlite3.connect(str(tmp_path / "data" / "ata.db")) as conn:
                db_dropped = conn.execute("SELECT dropped_events FROM monitoring_sessions WHERE id=?", (sid,)).fetchone()[0]
            assert db_dropped == stopped["dropped_events"]
        finally:
            gate.set()
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            proc.wait(timeout=5)


def _can_connect(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False
