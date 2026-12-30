"""Execution orchestrator: lifecycle, isolation, evidence persistence, progress events."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from ata.core.db import db_session
from ata.core.logging.broker import LogBroker
from ata.core.logging.logger import get_logger
from ata.core.logging.redaction import redact_event_dict, redact_text
from ata.execution import queue as queue_mod
from ata.execution.evidence import EvidenceStore
from ata.execution.isolation import IsolationBlocked, build_bwrap_argv, verify_isolation
from ata.execution.workspace import cleanup_workspace, hash_tree, prepare_workspace
from ata.projects import adapters
from ata.projects.adapters.contract import RuntimeBinding

TERMINAL = set(queue_mod.TERMINAL)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


@dataclass
class ExecutionRecord:
    id: str
    project_id: str
    status: str
    trigger: str
    started_at: str
    finished_at: str | None = None
    config_snapshot: dict[str, Any] = field(default_factory=dict)
    summary: dict[str, Any] = field(default_factory=dict)
    cancel_requested: bool = False
    process: subprocess.Popen[str] | None = None
    workspace: str | None = None
    run_dir: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "project_id": self.project_id,
            "status": self.status,
            "trigger": self.trigger,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "config_snapshot": self.config_snapshot,
            "summary": self.summary,
        }


class ExecutionOrchestrator:
    def __init__(self, settings: Any, broker: LogBroker) -> None:
        self.settings = settings
        self.broker = broker
        self.db_path = Path(settings.db_path)
        self.runs_dir = Path(settings.runs_dir)
        self.evidence = EvidenceStore(self.db_path, self.runs_dir)
        self._lock = threading.Lock()
        self._active: dict[str, ExecutionRecord] = {}
        self._max_concurrent = max(1, min(8, int(getattr(settings, "max_concurrent_executions", 2))))
        self._max_timeout_s = max(30, int(getattr(settings, "max_execution_timeout_s", 600)))
        self._semaphore = threading.Semaphore(self._max_concurrent)
        self._log = get_logger("execution")
        self._loop: asyncio.AbstractEventLoop | None = None

    def apply_settings(self, settings: Any) -> None:
        self.settings = settings
        self._max_concurrent = max(1, min(8, int(getattr(settings, "max_concurrent_executions", 2))))
        self._max_timeout_s = max(30, int(getattr(settings, "max_execution_timeout_s", 600)))
        self._semaphore = threading.Semaphore(self._max_concurrent)

    def set_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def _publish(self, event: dict[str, Any]) -> None:
        safe = redact_event_dict(event)
        loop = getattr(self, "_loop", None)
        if loop is not None and loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(self.broker.publish(safe), loop)
                return
            except RuntimeError:
                pass
        try:
            loop2 = asyncio.get_running_loop()
            loop2.create_task(self.broker.publish(safe))
        except RuntimeError:
            pass

    def _persist_execution(self, rec: ExecutionRecord, *, conn: Any = None) -> None:
        if conn is None:
            with db_session(self.db_path) as c:
                self._persist_execution(rec, conn=c)
            return
        conn.execute(
            """
            INSERT INTO executions(id,project_id,status,trigger,started_at,finished_at,config_snapshot_json,summary_json)
            VALUES (?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET
                status=excluded.status,
                finished_at=excluded.finished_at,
                config_snapshot_json=excluded.config_snapshot_json,
                summary_json=excluded.summary_json
            """,
            (
                rec.id,
                rec.project_id,
                rec.status,
                rec.trigger,
                rec.started_at,
                rec.finished_at,
                _json(rec.config_snapshot),
                _json(rec.summary),
            ),
        )
        if rec.status in TERMINAL:
            conn.execute(
                "UPDATE execution_queue SET finished_at=? WHERE execution_id=? AND state='completed'",
                (rec.finished_at, rec.id),
            )

    def _project_root(self, project_id: str) -> tuple[str, str]:
        with db_session(self.db_path) as conn:
            row = conn.execute("SELECT root_path, adapter_id FROM projects WHERE id=?", (project_id,)).fetchone()
        if row is None:
            raise KeyError(project_id)
        return str(row["root_path"]), str(row["adapter_id"] or "none")

    def list(self, *, project_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        clauses = []
        params: list[Any] = []
        if project_id:
            clauses.append("project_id=?")
            params.append(project_id)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(max(1, min(limit, 500)))
        with db_session(self.db_path) as conn:
            rows = conn.execute(
                f"SELECT * FROM executions {where} ORDER BY COALESCE(started_at,'') DESC LIMIT ?",
                params,
            ).fetchall()
        return [self._row(r) for r in rows]

    @staticmethod
    def _row(row: Any) -> dict[str, Any]:
        d = dict(row)
        d["config_snapshot"] = json.loads(d.pop("config_snapshot_json") or "{}")
        d["summary"] = json.loads(d.pop("summary_json") or "{}")
        return d

    def get(self, execution_id: str) -> dict[str, Any] | None:
        with db_session(self.db_path) as conn:
            row = conn.execute("SELECT * FROM executions WHERE id=?", (execution_id,)).fetchone()
        return self._row(row) if row else None

    def start(self, *, project_id: str, tests: list[dict[str, Any]], trigger: str = "manual", timeout_s: int | None = None) -> dict[str, Any]:
        project_root, adapter_id = self._project_root(project_id)  # raises KeyError if missing
        timeout_s = max(5, int(timeout_s if timeout_s is not None else getattr(self.settings, "default_execution_timeout_s", 120)))
        timeout_s = min(timeout_s, self._max_timeout_s)
        execution_id = f"exe_{uuid4().hex[:16]}"
        started = _now()
        rec = ExecutionRecord(
            id=execution_id,
            project_id=project_id,
            status="queued",
            trigger=trigger,
            started_at=started,
            config_snapshot={
                "tests": [{"id": t.get("id"), "test_id": t.get("test_id"), "kind": t.get("kind"), "name": t.get("name")} for t in tests],
                "timeout_s": timeout_s,
                "adapter_id": adapter_id,
            },
        )
        with self._lock:
            self._active[execution_id] = rec
            try:
                with db_session(self.db_path) as conn:
                    queue_mod.begin_immediate(conn)
                    self._persist_execution(rec, conn=conn)
                    queue_mod.enqueue(conn, execution_id, started)
            except Exception:
                self._active.pop(execution_id, None)
                raise
        t = threading.Thread(target=self._run, args=(rec, project_root, adapter_id, tests, timeout_s), daemon=True, name=f"ata-exec-{execution_id}")
        t.start()
        return rec.as_dict()

    def cancel(self, execution_id: str) -> dict[str, Any] | None:
        queue_mod.request_cancel(self.db_path, execution_id)
        with self._lock:
            rec = self._active.get(execution_id)
            if rec is None:
                row = self.get(execution_id)
                if row is not None:
                    row["cancel_requested"] = True
                return row
            rec.cancel_requested = True
            proc = rec.process
        if proc and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                try:
                    proc.terminate()
                except OSError:
                    pass
        return rec.as_dict()

    def _claim(self, rec: ExecutionRecord) -> bool:
        with db_session(self.db_path) as conn:
            try:
                tracked = queue_mod.transition(
                    conn, rec.id, "running", execution_status="running", last_error=None
                )
            except queue_mod.TransitionError as err:
                self._log.error("execution claim rejected", execution_id=rec.id, error=str(err))
                return False
        if not tracked:
            self._set_status(rec, "running")
        return True

    def _set_status(self, rec: ExecutionRecord, status: str, *, summary: dict[str, Any] | None = None) -> bool:
        new_status = status
        new_summary = summary if summary is not None else rec.summary
        finished_at = _now() if status in TERMINAL else rec.finished_at
        with db_session(self.db_path) as conn:
            try:
                queue_mod.transition(
                    conn,
                    rec.id,
                    queue_mod.queue_state_for_status(status),
                    execution_status=status,
                    finished_at=finished_at,
                )
            except queue_mod.TransitionError as err:
                self._log.error("invalid execution status transition", execution_id=rec.id, status=status, error=str(err))
                return False
            previous_status, previous_summary, previous_finished = rec.status, rec.summary, rec.finished_at
            rec.status, rec.summary, rec.finished_at = new_status, new_summary, finished_at
            try:
                self._persist_execution(rec, conn=conn)
            except Exception:
                rec.status, rec.summary, rec.finished_at = previous_status, previous_summary, previous_finished
                raise
        return True

    def _ingest_events_file(self, rec: ExecutionRecord, events_path: Path, seen: int) -> int:
        if not events_path.is_file():
            return seen
        lines = events_path.read_text(encoding="utf-8", errors="replace").splitlines()
        for raw in lines[seen:]:
            if not raw.strip():
                continue
            try:
                evt = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(evt, dict):
                continue
            try:
                evt["execution_id"] = rec.id
                stored = self.evidence.add(evt, test_id=evt.get("test_id"))
            except Exception as err:  # noqa: BLE001
                self._log.warning("evidence ingest failed", execution_id=rec.id, error=str(err))
                continue
            # Publish selected progress/status events to broker.
            if evt.get("kind") in {"status", "progress", "error"}:
                self._publish({"event_type": "execution_event", "execution_id": rec.id, **stored})
        return len(lines)

    def _runtime_bindings_for(self, adapter_id: str) -> tuple[RuntimeBinding, ...]:
        reg = adapters.get_registry()
        adapter = reg.get(adapter_id)
        if adapter is None:
            return ()
        return tuple(getattr(adapter.metadata, "runtime_bindings", ()) or ())

    def _run(self, rec: ExecutionRecord, project_root: str, adapter_id: str, tests: list[dict[str, Any]], timeout_s: int) -> None:
        acquired = self._semaphore.acquire(timeout=max(1, min(timeout_s, 300)))
        if not acquired:
            self._set_status(rec, "cancelled" if rec.cancel_requested else "blocked", summary={"error": "execution concurrency limit reached"})
            return
        workspace_dir = None
        try:
            if rec.cancel_requested:
                self._set_status(rec, "cancelled", summary={"cancelled": True})
                self._publish({"event_type": "execution_status", "execution_id": rec.id, "status": "cancelled"})
                return
            if not self._claim(rec):
                return
            self._publish({"event_type": "execution_status", "execution_id": rec.id, "status": "running"})

            try:
                runtime_bindings = self._runtime_bindings_for(adapter_id)
                probe = verify_isolation(self.settings, runtime_bindings=runtime_bindings)
            except IsolationBlocked as e:
                self._set_status(rec, "blocked", summary={"error": str(e), "blocked": True})
                self._publish({"event_type": "execution_status", "execution_id": rec.id, "status": "blocked", "error": str(e)})
                return

            run_dir = self.runs_dir / rec.id
            artifacts_dir = run_dir / "artifacts"
            workspace_dir = run_dir / "workspace"
            artifacts_dir.mkdir(parents=True, exist_ok=True)
            rec.run_dir = str(run_dir)
            rec.workspace = str(workspace_dir)

            src_hash = hash_tree(Path(project_root))
            ws_info = prepare_workspace(Path(project_root), workspace_dir)
            rec.config_snapshot["workspace"] = {"source_hash": src_hash, "file_count": ws_info["file_count"]}
            self._persist_execution(rec)

            # Never expose host paths, URL query secrets, or command argv verbatim to target code.
            job = redact_event_dict({"execution_id": rec.id, "tests": tests})
            job_file = run_dir / "job.json"
            job_file.write_text(_json(job), encoding="utf-8")
            events_path = artifacts_dir / "events.jsonl"
            result_path = artifacts_dir / "result.json"

            cmd = build_bwrap_argv(
                probe,
                command=["/opt/ata/venv/bin/python", "-m", "ata.execution.supervisor"],
                workspace=workspace_dir,
                artifacts=artifacts_dir,
                job_file=job_file,
            )
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env={"PATH": "/usr/bin:/bin"}, start_new_session=True)
            with self._lock:
                rec.process = proc

            deadline = time.monotonic() + max(5, min(int(timeout_s), self._max_timeout_s))
            seen = 0
            timed_out = False
            cancel_at: float | None = None
            while proc.poll() is None:
                seen = self._ingest_events_file(rec, events_path, seen)
                if rec.cancel_requested:
                    if cancel_at is None:
                        cancel_at = time.monotonic() + 2
                    sig = signal.SIGKILL if time.monotonic() >= cancel_at else signal.SIGTERM
                    try:
                        os.killpg(proc.pid, sig)
                    except OSError:
                        pass
                if time.monotonic() > deadline:
                    timed_out = True
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except OSError:
                        pass
                time.sleep(0.2)
            # drain remaining events
            for _ in range(10):
                if events_path.exists():
                    lines = events_path.read_text(encoding="utf-8", errors="replace").splitlines()
                    if len(lines) == seen:
                        break
                    seen = self._ingest_events_file(rec, events_path, seen)
                else:
                    break
                time.sleep(0.05)

            _stdout, stderr = proc.communicate(timeout=5)
            if stderr and stderr.strip() != "bwrap: Only the last --chdir option will take effect":
                self.evidence.add({"execution_id": rec.id, "source": "system", "kind": "stderr", "severity": "WARNING", "message": stderr[-4000:], "ts": _now()})

            summary: dict[str, Any] = {"return_code": proc.returncode}
            if result_path.is_file():
                try:
                    summary.update(json.loads(result_path.read_text(encoding="utf-8")))
                except ValueError:
                    summary["result_parse_error"] = True
            # Verify original project unchanged.
            summary["workspace_source_hash_before"] = src_hash
            summary["workspace_source_hash_after"] = hash_tree(Path(project_root))
            summary["original_project_unchanged"] = summary["workspace_source_hash_before"] == summary["workspace_source_hash_after"]

            final = "cancelled" if rec.cancel_requested else ("timeout" if timed_out else str(summary.get("status") or ("passed" if proc.returncode == 0 else "failed")))
            if final not in TERMINAL:
                final = "failed"
            self._set_status(rec, final, summary=summary)
            self._publish({"event_type": "execution_status", "execution_id": rec.id, "status": final})
            try:
                from ata.localization.service import LocalizationService
                LocalizationService(self.db_path).compute_for_execution(rec.id, force=True)
            except Exception as loc_err:  # noqa: BLE001
                self._log.warning("localization compute failed", execution_id=rec.id, error=str(loc_err))
        except Exception as e:  # noqa: BLE001
            import traceback

            tb = redact_text(traceback.format_exc()[-2000:])
            self._log.error("execution failed", execution_id=rec.id, error=redact_text(str(e)), traceback=tb)
            self._set_status(rec, "failed", summary={"error": redact_text(f"{type(e).__name__}: {e}"), "traceback": tb})
            self._publish({"event_type": "execution_status", "execution_id": rec.id, "status": "failed", "error": type(e).__name__})
        finally:
            if rec.status not in TERMINAL:
                try:
                    self._set_status(
                        rec,
                        "cancelled" if rec.cancel_requested else "failed",
                        summary={"error": "execution interrupted"},
                    )
                except Exception as e:  # noqa: BLE001
                    self._log.error("failed to finalize execution", execution_id=rec.id, error=str(e))
            if workspace_dir is not None:
                try:
                    cleanup_workspace(workspace_dir, self.runs_dir)
                except Exception as e:  # noqa: BLE001
                    self._log.warning("workspace cleanup failed", execution_id=rec.id, error=str(e))
            with self._lock:
                self._active.pop(rec.id, None)
            self._semaphore.release()
