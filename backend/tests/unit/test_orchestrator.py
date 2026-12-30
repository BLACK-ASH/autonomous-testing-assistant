"""Execution orchestrator lifecycle and persistence tests."""

from __future__ import annotations

from ata.core.config.settings import Settings
from ata.core.logging.broker import LogBroker
from ata.execution.evidence import EvidenceStore
from ata.execution.orchestrator import ExecutionOrchestrator


def test_status_updates_preserve_correlated_evidence(tmp_path: object) -> None:
    settings = Settings(data_dir=str(tmp_path / "data"))  # type: ignore[arg-type]
    broker = LogBroker()
    orch = ExecutionOrchestrator(settings, broker)
    orch._persist_execution(
        type(
            "Rec",
            (),
            {
                "id": "exe_persist1",
                "project_id": None,
                "status": "queued",
                "trigger": "manual",
                "started_at": "2026-01-01T00:00:00+00:00",
                "finished_at": None,
                "config_snapshot": {},
                "summary": {},
            },
        )()
    )
    store = EvidenceStore(settings.db_path, settings.runs_dir)
    store.add({"execution_id": "exe_persist1", "test_id": "t1", "source": "browser", "kind": "page_error", "message": "boom", "ts": "2026-01-01T00:00:01+00:00"})

    # Simulate final status update via the same persistence path.
    rec = type(
        "Rec",
        (),
        {
            "id": "exe_persist1",
            "project_id": None,
            "status": "failed",
            "trigger": "manual",
            "started_at": "2026-01-01T00:00:00+00:00",
            "finished_at": "2026-01-01T00:00:02+00:00",
            "config_snapshot": {},
            "summary": {"return_code": 1},
        },
    )()
    orch._persist_execution(rec)

    assert len(store.list_for_execution("exe_persist1")) == 1
    assert store.list_for_execution("exe_persist1")[0]["test_id"] == "t1"


def test_cancel_while_queued_does_not_run_sandbox(tmp_path: object) -> None:
    import threading

    settings = Settings(data_dir=str(tmp_path / "data"))  # type: ignore[arg-type]
    from ata.core.db import db_session

    with db_session(settings.db_path) as conn:
        conn.execute(
            "INSERT INTO projects(id,name,root_path,created_at,updated_at) VALUES (?,?,?,?,?)",
            ("prj_1", "p", str(tmp_path), "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"),
        )
    orch = ExecutionOrchestrator(settings, LogBroker())
    gate = threading.Event()
    orch._semaphore = type("Sem", (), {"acquire": lambda self, timeout=None: gate.wait(2), "release": lambda self: None})()

    class Rec:
        id = "exe_queued_cancel"
        project_id = "prj_1"
        status = "queued"
        trigger = "manual"
        started_at = "2026-01-01T00:00:00+00:00"
        finished_at = None
        config_snapshot = None
        summary = None
        cancel_requested = False
        process = None
        workspace = None
        run_dir = None

        def as_dict(self):
            return {"id": self.id, "status": self.status}

    rec = Rec()
    orch._active[rec.id] = rec  # type: ignore[assignment]
    t = threading.Thread(target=orch._run, args=(rec, str(tmp_path), "none", [], 10), daemon=True)  # type: ignore[arg-type]
    t.start()
    orch.cancel(rec.id)
    t.join(timeout=5)
    assert rec.status == "cancelled"
    assert not (settings.runs_dir / rec.id).exists()


def test_ingest_events_forces_execution_correlation(tmp_path: object) -> None:
    settings = Settings(data_dir=str(tmp_path / "data"))  # type: ignore[arg-type]
    from ata.core.db import db_session

    with db_session(settings.db_path) as conn:
        conn.execute(
            "INSERT INTO projects(id,name,root_path,created_at,updated_at) VALUES (?,?,?,?,?)",
            ("prj_1", "p", str(tmp_path), "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"),
        )
        conn.execute(
            "INSERT INTO executions(id,project_id,status,started_at) VALUES (?,?,?,?)",
            ("exe_force_corr", "prj_1", "running", "2026-01-01T00:00:00+00:00"),
        )
    orch = ExecutionOrchestrator(settings, LogBroker())

    class Rec:
        id = "exe_force_corr"
        project_id = "prj_1"
        status = "running"
        trigger = "manual"
        started_at = "2026-01-01T00:00:00+00:00"
        finished_at = None
        config_snapshot = None
        summary = None
        cancel_requested = False
        process = None
        workspace = None
        run_dir = None

    events = settings.runs_dir / "exe_force_corr" / "artifacts" / "events.jsonl"
    events.parent.mkdir(parents=True)
    events.write_text('{"source":"browser","kind":"page_error","message":"boom"}\n', encoding="utf-8")
    orch._ingest_events_file(Rec(), events, 0)  # type: ignore[arg-type]
    items = orch.evidence.list_for_execution("exe_force_corr")
    assert len(items) == 1
    assert items[0]["execution_id"] == "exe_force_corr"
