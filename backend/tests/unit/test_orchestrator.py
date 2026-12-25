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
