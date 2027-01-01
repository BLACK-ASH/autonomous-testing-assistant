"""Development-time monitoring service (managed bwrap sessions and attached loopback sessions)."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import queue
import re
import shutil
import signal
import socket
import subprocess
import threading
import time
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from fastapi import HTTPException

from ata.core.db import db_session
from ata.core.logging.broker import LogBroker
from ata.core.logging.logger import get_logger
from ata.core.logging.redaction import redact_multiline
from ata.correlation.source_map import (
    load_analysis_snapshot,
    map_frame_to_source,
    map_http_to_surface,
)
from ata.execution.isolation import build_bwrap_argv, verify_isolation
from ata.execution.stacktrace import parse_stack_trace
from ata.execution.workspace import cleanup_workspace, prepare_workspace
from ata.projects import adapters
from ata.projects.adapters.contract import CapabilityNotSupportedError
from ata.projects.repository import ProjectRepository

from .events import (
    MONITOR_SOURCES,
    BackendLogNormalizer,
    build_event,
    read_new_json_lines,
    window_correlation,
)
from .source_watch import diff_files, scan_files

_REPO_ROOT = Path(__file__).resolve().parents[4]
_SANDBOX_NODE = "/opt/ata/node/bin/node"
_SANDBOX_PYTHON = "/opt/ata/venv/bin/python"
_MAX_ACTIVE_SESSIONS = 8
_TERMINAL = frozenset({"stopped", "failed"})
_ACTIVE = frozenset({"starting", "running", "stopping"})
_SEVERITIES = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
_SAFE_CORR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _free_port(blocked_ports: set[int]) -> int:
    for _ in range(25):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = int(sock.getsockname()[1])
        if port not in blocked_ports:
            return port
    raise RuntimeError("no non-blocked ephemeral loopback port available")


def _terminate_group(proc: subprocess.Popen | None, grace: float = 4.0) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except OSError:
        try:
            proc.terminate()
        except OSError:
            return
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline and proc.poll() is None:
        time.sleep(0.05)
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=3)


def _drain_to_deque(pipe: Any, sink: deque[str]) -> None:
    try:
        for line in pipe:
            sink.append(str(line).rstrip("\r\n")[:400])
    except (OSError, ValueError):
        pass


class _Session:
    def __init__(
        self,
        *,
        sid: str,
        project_id: str,
        root_path: Path,
        adapter_id: str,
        mode: str,
        base_url: str | None,
        port: int | None,
        sources: list[str],
        capabilities: list[str],
        queue_maxsize: int,
        run_dir: Path,
        runs_dir: Path,
    ) -> None:
        self.id = sid
        self.project_id = project_id
        self.root_path = root_path
        self.adapter_id = adapter_id
        self.mode = mode
        self.base_url = base_url
        self.port = port
        self.sources = sources
        self.capabilities = capabilities
        self.queue: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=queue_maxsize)
        self.lock = threading.RLock()
        self.snap_lock = threading.Lock()
        self.stop_event = threading.Event()
        self.stop_consuming = threading.Event()
        self.consumer: threading.Thread | None = None
        self.threads: list[threading.Thread] = []
        self.proc: subprocess.Popen | None = None
        self.browser_proc: subprocess.Popen | None = None
        self.proc_log: deque[str] = deque(maxlen=40)
        self.dropped_events = 0
        self.persisted_events = 0
        self.normalizer = BackendLogNormalizer()
        self.snap_cache: dict[str, Any] | None = None
        self.snap_at = 0.0
        self.ws_cleaned = False
        self.status = "starting"
        self.error: str | None = None
        self.started = False
        self.run_dir = run_dir
        self.runs_dir = runs_dir
        self.workspace_dir = run_dir / "workspace"
        self.artifacts_dir = run_dir / "artifacts"


class MonitoringService:
    def __init__(
        self,
        settings: Any,
        broker: LogBroker,
        *,
        queue_maxsize: int = 1000,
        poll_interval_s: float = 0.5,
        http_interval_s: float = 2.0,
    ) -> None:
        self.settings = settings
        self.db_path = Path(settings.db_path)
        self.runs_dir = Path(settings.runs_dir)
        self.broker = broker
        self.queue_maxsize = max(1, int(queue_maxsize))
        self.poll_interval_s = max(0.1, float(poll_interval_s))
        self.http_interval_s = max(0.5, float(http_interval_s))
        self.extra_keys = tuple(settings.redaction_extra_keys or ())
        self.log = get_logger("monitoring")
        self._loop: asyncio.AbstractEventLoop | None = None
        self._sessions: dict[str, _Session] = {}
        self._lock = threading.Lock()
        self._futs: deque[Any] = deque(maxlen=512)
        self._probes: dict[str, Any] = {}
        # Recover sessions left non-terminal by a previous API process.
        with db_session(self.db_path) as conn:
            conn.execute(
                "UPDATE monitoring_sessions SET status='stopped', finished_at=? WHERE status IN ('starting','running','stopping')",
                (_now(),),
            )

    def set_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    # ------------------------------------------------------------------ sessions

    def start_session(
        self,
        *,
        project_id: str,
        mode: str = "managed",
        base_url: str | None = None,
        sources: list[str] | None = None,
    ) -> dict[str, Any]:
        if mode not in ("managed", "attached"):
            raise ValueError("mode must be 'managed' or 'attached'")
        repo = ProjectRepository(self.db_path)
        project = repo.get(project_id)
        if project is None:
            raise LookupError("Project not found")

        reg = adapters.get_registry()
        adapter = reg.get(project.adapter_id)
        if adapter is None or not adapter.supports("monitor"):
            raise CapabilityNotSupportedError(project.adapter_id or "unknown", "monitor")
        try:
            plan = reg.invoke(project.adapter_id, "monitor", "plan", {"root": project.root_path})
        except ValueError as e:
            raise ValueError(str(e)) from e

        allowed_managed = {s for s in MONITOR_SOURCES if plan.get("sources", {}).get(s) and self._source_allowed(adapter, s, "managed")}
        allowed_attached = {s for s in MONITOR_SOURCES if plan.get("sources", {}).get(s) and self._source_allowed(adapter, s, "attached")}
        allowed = allowed_managed if mode == "managed" else allowed_attached

        if sources is None:
            chosen = [s for s in MONITOR_SOURCES if s in allowed]
        else:
            unknown = [s for s in sources if s not in MONITOR_SOURCES]
            if unknown:
                raise ValueError(f"unknown monitoring source(s): {', '.join(sorted(set(unknown)))}")
            for s in sources:
                if s not in allowed:
                    raise CapabilityNotSupportedError(project.adapter_id, f"monitor source '{s}' in {mode} mode")
            chosen = [s for s in MONITOR_SOURCES if s in set(sources)]
        if not chosen:
            raise ValueError(f"no monitoring sources enabled for {mode} mode on adapter '{project.adapter_id}'")

        with self._lock:
            active_count = sum(1 for s in self._sessions.values() if s.status in _ACTIVE)
            if active_count >= _MAX_ACTIVE_SESSIONS:
                raise RuntimeError(f"maximum of {_MAX_ACTIVE_SESSIONS} concurrent monitoring sessions reached")

        if repo.latest_analysis(project_id) is None:
            try:
                analysis = adapters.analyze(project.root_path, adapter_id=project.adapter_id)
                repo.save_analysis(project_id=project.id, adapter_id=project.adapter_id, analysis=analysis)
            except Exception as e:  # noqa: BLE001 - pre-analysis is best-effort; monitoring still runs
                self.log.warning("pre-monitor analysis skipped: %s", type(e).__name__)

        snapshot = load_analysis_snapshot(self.db_path, project_id)
        probe_paths = self._probe_paths(snapshot)

        if mode == "managed":
            if base_url is not None:
                raise ValueError("base_url is only valid for attached mode")
            port = _free_port(set(self.settings.blocked_ports))
            norm_base_url = f"http://127.0.0.1:{port}"
        else:
            if not base_url:
                raise ValueError("base_url is required for attached mode")
            from ata.api.routes.executions import _check_base_url

            try:
                norm_base_url, port = _check_base_url(base_url, set(self.settings.blocked_ports))
            except HTTPException as e:
                raise ValueError(str(e.detail)) from e

        sid = f"mon_{uuid4().hex[:16]}"
        now = _now()
        caps = list(adapter.capabilities())
        run_dir = self.runs_dir / sid
        s = _Session(
            sid=sid,
            project_id=project.id,
            root_path=Path(project.root_path),
            adapter_id=project.adapter_id,
            mode=mode,
            base_url=norm_base_url,
            port=port,
            sources=chosen,
            capabilities=caps,
            queue_maxsize=self.queue_maxsize,
            run_dir=run_dir,
            runs_dir=self.runs_dir,
        )
        with db_session(self.db_path) as conn:
            conn.execute(
                "INSERT INTO monitoring_sessions (id, project_id, adapter_id, mode, status, base_url, port, sources_json, capabilities_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (sid, project.id, project.adapter_id, mode, "starting", norm_base_url, port, _json(chosen), _json(caps), now),
            )
        with self._lock:
            # Keep terminal session cache bounded in long-lived processes.
            terminal_ids = [k for k, v in self._sessions.items() if v.status in _TERMINAL]
            for k in terminal_ids[:-100]:
                self._sessions.pop(k, None)
            self._sessions[sid] = s

        try:
            s.artifacts_dir.mkdir(parents=True, exist_ok=True)
            self._start_consumer(s)
            if mode == "managed":
                self._start_managed(s, adapter, probe_paths, plan["start_argv"])
            else:
                self._start_attached(s, probe_paths)
            return self.get_session(sid) or {}
        except Exception as e:
            msg = redact_multiline(str(e), self.extra_keys)[:1000] or type(e).__name__
            self._set_status(s, "failed", msg)
            s.stop_event.set()
            _terminate_group(s.browser_proc)
            _terminate_group(s.proc)
            for t in s.threads:
                t.join(timeout=2.0)
            s.stop_consuming.set()
            if s.consumer is not None:
                s.consumer.join(timeout=5.0)
            self._cleanup_ws(s)
            if isinstance(e, ValueError):
                raise
            raise ValueError(f"failed to start monitoring: {type(e).__name__}: {msg}") from e

    def stop_session(self, monitoring_id: str) -> dict[str, Any] | None:
        with self._lock:
            s = self._sessions.get(monitoring_id)
        if s is None:
            if self._get_row(monitoring_id) is None:
                return None
            with db_session(self.db_path) as conn:
                conn.execute(
                    "UPDATE monitoring_sessions SET status='stopped', finished_at=COALESCE(finished_at, ?) WHERE id=? AND status IN ('starting','running','stopping')",
                    (_now(), monitoring_id),
                )
            return self.get_session(monitoring_id)

        with s.lock:
            if s.status == "stopped":
                already_stopped = True
            else:
                already_stopped = False
                if s.status != "failed":
                    s.status = "stopping"
        if already_stopped:
            return self.get_session(monitoring_id)
        s.stop_event.set()
        self._persist_status_row(s, status="stopping" if s.status != "failed" else "failed")

        _terminate_group(s.browser_proc)
        _terminate_group(s.proc)
        for t in s.threads:
            t.join(timeout=6.0)
        s.stop_consuming.set()
        if s.consumer is not None:
            s.consumer.join(timeout=12.0)
        self._cleanup_ws(s)

        final_status = "failed" if s.status == "failed" else "stopped"
        with s.lock:
            s.status = final_status
        self._persist_status_row(s, status=final_status, finished=True)
        self._publish({
            "type": "monitoring_status",
            "monitoring_id": s.id,
            "project_id": s.project_id,
            "status": final_status,
            "error": s.error,
            "ts": _now(),
        })
        return self.get_session(monitoring_id)

    def get_session(self, monitoring_id: str) -> dict[str, Any] | None:
        row = self._get_row(monitoring_id)
        if row is None:
            return None
        return self._overlay(self._row_to_session(row))

    def list_sessions(
        self,
        *,
        project_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM monitoring_sessions"
        params: list[Any] = []
        where: list[str] = []
        if project_id:
            where.append("project_id=?")
            params.append(project_id)
        if status:
            where.append("status=?")
            params.append(status)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
        params.append(max(1, min(int(limit), 500)))
        with db_session(self.db_path) as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._overlay(self._row_to_session(r)) for r in rows]

    def capabilities_for_project(self, project_id: str) -> dict[str, Any]:
        project = ProjectRepository(self.db_path).get(project_id)
        if project is None:
            raise LookupError("Project not found")
        adapter = adapters.get_registry().get(project.adapter_id)
        caps = list(adapter.capabilities()) if adapter is not None else []
        supports_monitor = bool(adapter is not None and adapter.supports("monitor"))
        reason: str | None = None
        sources_map = {"managed": [], "attached": []}
        if not supports_monitor:
            reason = f"Adapter '{project.adapter_id}' does not support capability 'monitor'"
        else:
            try:
                plan = adapter.monitor("plan", {"root": project.root_path})
                for s in MONITOR_SOURCES:
                    if plan.get("sources", {}).get(s) and self._source_allowed(adapter, s, "managed"):
                        sources_map["managed"].append(s)
                    if plan.get("sources", {}).get(s) and self._source_allowed(adapter, s, "attached"):
                        sources_map["attached"].append(s)
            except ValueError as e:
                sources_map["managed"] = []
                reason = str(e)
        return {
            "project_id": project_id,
            "adapter_id": project.adapter_id,
            "capabilities": caps,
            "supports_monitor": supports_monitor,
            "sources": sources_map,
            "reason": reason,
        }

    def shutdown(self) -> None:
        with self._lock:
            active = [sid for sid, s in self._sessions.items() if s.status in _ACTIVE]
        for sid in active:
            try:
                self.stop_session(sid)
            except Exception as e:  # noqa: BLE001 - shutdown must continue cleaning other sessions
                self.log.warning("monitoring shutdown error for %s: %s", sid, type(e).__name__)

    # ------------------------------------------------------------------ queries

    def list_events(
        self,
        *,
        project_id: str | None = None,
        monitoring_id: str | None = None,
        event_type: str | None = None,
        source: str | None = None,
        correlation_id: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        where: list[str] = []
        params: list[Any] = []
        for col, val in (
            ("project_id", project_id),
            ("monitoring_id", monitoring_id),
            ("event_type", event_type),
            ("source", source),
            ("correlation_id", correlation_id),
        ):
            if val:
                where.append(f"{col}=?")
                params.append(val)
        inner = "SELECT *, rowid AS _rid FROM monitoring_events"
        if where:
            inner += " WHERE " + " AND ".join(where)
        inner += " ORDER BY rowid DESC LIMIT ?"
        params.append(max(1, min(int(limit), 1000)))
        sql = f"SELECT * FROM ({inner}) ORDER BY _rid ASC"
        with db_session(self.db_path) as conn:
            rows = conn.execute(sql, params).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d.pop("_rid", None)
            try:
                d["payload"] = json.loads(d.pop("payload_json") or "{}")
            except ValueError:
                d["payload"] = {}
                d.pop("payload_json", None)
            out.append(d)
        return out

    def stale_surfaces(self, project_id: str | None = None, *, include_resolved: bool = False) -> list[dict[str, Any]]:
        where: list[str] = []
        params: list[Any] = []
        if project_id:
            where.append("project_id=?")
            params.append(project_id)
        if not include_resolved:
            where.append("resolved_at IS NULL")
        sql = "SELECT * FROM stale_surfaces"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY marked_at DESC, surface_id LIMIT 500"
        with db_session(self.db_path) as conn:
            rows = conn.execute(sql, params).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            try:
                surface = json.loads(d.pop("surface_json") or "{}")
            except ValueError:
                surface = {}
            d["surface"] = surface
            for k in ("kind", "method", "path", "name"):
                d[k] = surface.get(k)
            out.append(d)
        return out

    def reanalyze(self, project_id: str) -> dict[str, Any]:
        repo = ProjectRepository(self.db_path)
        project = repo.get(project_id)
        if project is None:
            raise LookupError("Project not found")
        result = adapters.analyze(project.root_path, adapter_id=project.adapter_id)
        profile_id = repo.save_analysis(project_id=project.id, adapter_id=project.adapter_id, analysis=result)
        status = "analyzed" if result.get("supported") else "unsupported"
        now = _now()
        with db_session(self.db_path) as conn:
            conn.execute("UPDATE projects SET status=?, updated_at=datetime('now') WHERE id=?", (status, project_id))
            cur = conn.execute(
                "UPDATE stale_surfaces SET resolved_at=? WHERE project_id=? AND resolved_at IS NULL",
                (now, project_id),
            )
            resolved_count = int(cur.rowcount or 0)
        return {
            "ok": True,
            "profile_id": profile_id,
            "resolved_stale_count": resolved_count,
            "stale_surfaces": self.stale_surfaces(project_id),
        }

    # ------------------------------------------------------------------ internals: startup

    def _source_allowed(self, adapter: Any, source: str, mode: str) -> bool:
        # shortcut: attached sessions cannot read another process's stdout/stderr pipes, upgrade with opt-in log-file tailing when apps write log files
        if source == "backend_log":
            return mode == "managed" and adapter.supports("collect_backend_signals")
        if source == "source_change":
            return adapter.supports("profile")
        if source in ("http_exchange", "browser"):
            return adapter.supports("discover_surfaces")
        return False

    def _probe_paths(self, snapshot: dict[str, Any] | None) -> list[str]:
        # shortcut: HTTP monitoring uses browser network events and read-only GET probes rather than a MITM proxy, upgrade to a loopback proxy if non-GET body capture is needed
        out: list[str] = []
        if snapshot:
            for s in snapshot.get("surfaces") or []:
                path = s.get("path") or ""
                method = (s.get("method") or "").upper()
                if (
                    s.get("kind") == "api_endpoint"
                    and method == "GET"
                    and path.startswith("/")
                    and len(path) <= 200
                    and not any(x in path for x in (":", "*", "?", ".."))
                    and path not in out
                ):
                    out.append(path)
                if len(out) >= 10:
                    break
        return out or ["/api/health"]

    def _start_managed(self, s: _Session, adapter: Any, probe_paths: list[str], plan_argv: list[str]) -> None:
        # shortcut: managed servers run from a snapshot workspace copy and surface edits via stale-surface events rather than hot-reloading, upgrade with an in-sandbox file sync if live reload is required
        probe = self._isolation_probe(adapter)
        prepare_workspace(s.root_path, s.workspace_dir)
        start_argv = [_SANDBOX_NODE, *[str(a) for a in plan_argv[1:]]]
        job = {
            "monitoring_id": s.id,
            "project_id": s.project_id,
            "port": s.port,
            "base_url": s.base_url,
            "start_argv": start_argv,
            "sources": s.sources,
            "probe_paths": probe_paths,
            "http_interval_s": self.http_interval_s,
            "ready_timeout_s": 15.0,
        }
        job_file = s.run_dir / "monitor-job.json"
        job_file.write_text(_json(job), encoding="utf-8")
        bwrap_argv = build_bwrap_argv(
            probe,
            command=[_SANDBOX_PYTHON, "-m", "ata.monitoring.sandbox_supervisor"],
            workspace=s.workspace_dir,
            artifacts=s.artifacts_dir,
            job_file=job_file,
        )
        s.proc = subprocess.Popen(
            bwrap_argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            env={"PATH": "/usr/bin:/bin"},
        )
        for pipe in (s.proc.stdout, s.proc.stderr):
            t = threading.Thread(target=_drain_to_deque, args=(pipe, s.proc_log), daemon=True)
            t.start()
            s.threads.append(t)
        if "source_change" in s.sources:
            self._spawn_producer(s, self._source_watch_loop)
        self._spawn_producer(s, self._managed_tail_loop)

    def _start_attached(self, s: _Session, probe_paths: list[str]) -> None:
        parts = urlsplit(s.base_url or "")
        host = parts.hostname or "127.0.0.1"
        port = int(parts.port or s.port or 0)
        try:
            with socket.create_connection((host, port), timeout=2.0):
                pass
        except OSError as e:
            raise ValueError("target app is not reachable on loopback base_url") from e

        if "source_change" in s.sources:
            self._spawn_producer(s, self._source_watch_loop)
        if "http_exchange" in s.sources:
            self._spawn_producer(s, self._attached_http_loop, probe_paths)
        if "browser" in s.sources:
            node_bin = shutil.which("node")
            if not node_bin:
                raise RuntimeError("node binary not found on host for attached browser monitoring")
            browser_dir = Path(
                self.settings.data_dir / "playwright-browsers"
                if (Path(self.settings.data_dir) / "playwright-browsers").is_dir()
                else _REPO_ROOT / "data" / "playwright-browsers"
            )
            req = {
                "protocol": "ata-runner/v0.2",
                "action": "monitor_browser",
                "id": s.id,
                "payload": {
                    "url": f"{s.base_url}/",
                    "executionId": s.id,
                    "testId": "monitor",
                    "artifactsDir": str(s.artifacts_dir / "browser"),
                    "correlationId": f"browser_{s.id}",
                    "durationMs": 3_600_000,
                },
            }
            env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "HOME": os.environ.get("HOME", "/tmp"),
                "LANG": os.environ.get("LANG", "C.UTF-8"),
                "ATA_ARTIFACTS": str(s.artifacts_dir),
                "PLAYWRIGHT_BROWSERS_PATH": str(browser_dir),
            }
            s.browser_proc = subprocess.Popen(
                [node_bin, "--import", "tsx", "src/index.ts", "--request-json", json.dumps(req)],
                cwd=str(_REPO_ROOT / "runner"),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
            for pipe in (s.browser_proc.stdout, s.browser_proc.stderr):
                t = threading.Thread(target=_drain_to_deque, args=(pipe, s.proc_log), daemon=True)
                t.start()
                s.threads.append(t)
            self._spawn_producer(s, self._runner_file_loop, s.browser_proc, s.artifacts_dir / "browser" / "monitor-events.jsonl")
        self._set_status(s, "running")

    def _start_consumer(self, s: _Session) -> None:
        t = threading.Thread(target=self._consume, args=(s,), daemon=True, name=f"ata-mon-consume-{s.id}")
        s.consumer = t
        t.start()

    def _spawn_producer(self, s: _Session, target: Any, *args: Any) -> None:
        t = threading.Thread(target=self._guarded, args=(s, target, args), daemon=True, name=f"ata-mon-{s.id[:12]}")
        s.threads.append(t)
        t.start()
        s.started = True

    def _guarded(self, s: _Session, target: Any, args: tuple[Any, ...]) -> None:
        try:
            target(s, *args)
        except Exception as e:  # noqa: BLE001 - a failed collector must not stop app or other collectors
            self.log.warning("monitoring producer %s failed: %s", target.__name__, type(e).__name__)
            self.offer(s, {"channel": "internal_error", "error": f"{type(e).__name__}: {e}"})

    # ------------------------------------------------------------------ internals: loops

    def _managed_tail_loop(self, s: _Session) -> None:
        events_file = s.artifacts_dir / "events.jsonl"
        offset = 0
        rc: int | None = None
        while True:
            recs, offset = read_new_json_lines(events_file, offset)
            for rec in recs:
                self._handle_sandbox_record(s, rec)
            rc = s.proc.poll() if s.proc is not None else 1
            if rc is not None:
                recs, offset = read_new_json_lines(events_file, offset)
                for rec in recs:
                    self._handle_sandbox_record(s, rec)
                break
            time.sleep(0.1)
        if not s.stop_event.is_set() and s.status not in _TERMINAL:
            tail = "\n".join(list(s.proc_log)[-5:]).strip()
            msg = f"managed sandbox exited before monitoring completed (code {rc})"
            if tail:
                msg = f"{msg}: {tail[:400]}"
            self._set_status(s, "failed", msg)
            s.stop_event.set()
        self._cleanup_ws(s)

    def _handle_sandbox_record(self, s: _Session, rec: dict[str, Any]) -> None:
        if rec.get("record_type") == "lifecycle":
            state = rec.get("state")
            if state == "server_ready" and s.status == "starting":
                self._set_status(s, "running")
            elif state == "server_failed":
                detail = rec.get("detail")
                msg = str(rec.get("message") or "app server failed")
                if isinstance(detail, list) and detail and not s.stop_event.is_set():
                    msg = f"{msg} ({'; '.join(str(d) for d in detail[-2:])[:300]})"
                self._set_status(s, "failed", msg)
                s.stop_event.set()
        elif rec.get("record_type") == "event":
            self.offer(s, rec)

    def _runner_file_loop(self, s: _Session, proc: subprocess.Popen, path: Path) -> None:
        offset = 0
        while True:
            items, offset = read_new_json_lines(path, offset)
            for evt in items:
                self.offer(s, {"record_type": "event", "channel": "browser", "evt": evt})
            if s.stop_event.is_set() and proc.poll() is not None:
                items, offset = read_new_json_lines(path, offset)
                for evt in items:
                    self.offer(s, {"record_type": "event", "channel": "browser", "evt": evt})
                break
            if proc.poll() is not None and not items:
                # Runner exited on its own; give file writes a brief settle window once.
                time.sleep(0.2)
                items, offset = read_new_json_lines(path, offset)
                for evt in items:
                    self.offer(s, {"record_type": "event", "channel": "browser", "evt": evt})
                break
            time.sleep(0.2)

    def _attached_http_loop(self, s: _Session, probe_paths: list[str]) -> None:
        client = httpx.Client(trust_env=False, timeout=5.0, follow_redirects=False)
        try:
            while not s.stop_event.is_set():
                for path in probe_paths:
                    if s.stop_event.is_set():
                        break
                    start = time.monotonic()
                    try:
                        resp = client.get(f"{s.base_url}{path}")
                        ctype = resp.headers.get("content-type", "")
                        preview = redact_multiline(resp.text[:256]) if ctype.startswith(("application/json", "text/")) else ""
                        self.offer(s, {
                            "channel": "http",
                            "method": "GET",
                            "path": path,
                            "status_code": resp.status_code,
                            "duration_ms": round((time.monotonic() - start) * 1000, 2),
                            "response_headers": {k.lower(): v for k, v in resp.headers.items() if k.lower() in ("content-type", "content-length", "location")},
                            "response_preview": preview,
                            "initiator": "probe",
                        })
                    except httpx.HTTPError as exc:
                        self.offer(s, {
                            "channel": "http",
                            "method": "GET",
                            "path": path,
                            "status_code": None,
                            "duration_ms": round((time.monotonic() - start) * 1000, 2),
                            "error": type(exc).__name__,
                            "initiator": "probe",
                        })
                s.stop_event.wait(self.http_interval_s)
        finally:
            client.close()

    def _source_watch_loop(self, s: _Session) -> None:
        prev = scan_files(s.root_path)
        while prev is None and not s.stop_event.is_set():
            s.stop_event.wait(self.poll_interval_s)
            prev = scan_files(s.root_path)
        while not s.stop_event.is_set():
            s.stop_event.wait(self.poll_interval_s)
            if s.stop_event.is_set():
                break
            curr = scan_files(s.root_path)
            if curr is None or prev is None:
                continue
            changes = diff_files(prev, curr)
            prev = curr
            for rel, change_type in changes:
                if s.stop_event.is_set():
                    break
                self.offer(s, {"channel": "source", "payload": self._source_payload(s, rel, change_type)})

    def _source_payload(self, s: _Session, rel: str, change_type: str) -> dict[str, Any]:
        sha: str | None = None
        if change_type in ("added", "modified"):
            try:
                fpath = (s.root_path / rel).resolve()
                if fpath.is_relative_to(s.root_path.resolve()) and fpath.is_file() and fpath.stat().st_size <= 2_000_000:
                    sha = hashlib.sha256(fpath.read_bytes()).hexdigest()
            except OSError:
                sha = None
        snap = self._snapshot(s)
        source_file_id: str | None = None
        symbols: list[dict[str, Any]] = []
        surfaces: list[dict[str, Any]] = []
        if snap:
            for sf in snap.get("source_files") or []:
                if sf.get("rel_path") == rel:
                    source_file_id = sf.get("id")
                    break
            if source_file_id:
                symbols = [
                    {"id": sym.get("id"), "name": sym.get("name"), "kind": sym.get("kind"), "start_line": sym.get("start_line"), "end_line": sym.get("end_line")}
                    for sym in (snap.get("symbols") or [])
                    if sym.get("source_file_id") == source_file_id
                ][:50]
                surfaces = [
                    {"id": su.get("id"), "kind": su.get("kind"), "method": su.get("method"), "path": su.get("path"), "name": su.get("name")}
                    for su in (snap.get("surfaces") or [])
                    if su.get("source_file_id") == source_file_id
                ][:100]
        surface_ids = [su["id"] for su in surfaces if su.get("id")]
        return {
            "rel_path": rel,
            "change_type": change_type,
            "sha256": sha,
            "indexed": source_file_id is not None,
            "source_file_id": source_file_id,
            "symbols": symbols,
            "surfaces": surfaces,
            "surface_ids": surface_ids,
            "stale_surface_ids": list(surface_ids),
            "reanalysis_required": True,
        }

    # ------------------------------------------------------------------ internals: queue & persistence

    def offer(self, s: _Session, raw: dict[str, Any]) -> None:
        try:
            s.queue.put_nowait(raw)
        except queue.Full:
            with s.lock:
                s.dropped_events += 1

    def _consume(self, s: _Session) -> None:
        while True:
            if s.stop_consuming.is_set() and s.queue.empty():
                break
            try:
                item = s.queue.get(timeout=0.2)
            except queue.Empty:
                continue
            batch = [item]
            while len(batch) < 50:
                try:
                    batch.append(s.queue.get_nowait())
                except queue.Empty:
                    break
            try:
                self._process_batch(s, batch)
            except Exception as e:  # noqa: BLE001 - consumer loop must survive bad batches
                self.log.warning("monitoring batch persist failed for %s: %s", s.id, type(e).__name__)
                with s.lock:
                    s.dropped_events += len(batch)

    def _process_batch(self, s: _Session, batch: list[dict[str, Any] | None]) -> None:
        events: list[dict[str, Any]] = []
        stale_upserts: list[tuple[Any, ...]] = []
        for item in batch:
            if item is None:
                continue
            try:
                evs = self._raw_to_events(s, item)
                for ev in evs:
                    events.append(ev)
                    if ev["event_type"] == "source_change":
                        p = ev["payload"]
                        for su in p.get("surfaces") or []:
                            if su.get("id"):
                                stale_upserts.append((
                                    s.project_id, su["id"], s.id, p.get("rel_path") or "",
                                    _json(su), f"source_{p.get('change_type', 'modified')}", ev["ts"],
                                ))
            except Exception as e:  # noqa: BLE001 - malformed items counted as dropped, never fatal
                self.log.warning("monitoring item dropped on transform: %s", type(e).__name__)
                with s.lock:
                    s.dropped_events += 1

        inserted: list[dict[str, Any]] = []
        with s.lock:
            dropped = s.dropped_events
        with db_session(self.db_path) as conn:
            for su in stale_upserts:
                conn.execute(
                    "INSERT INTO stale_surfaces (project_id, surface_id, monitoring_id, rel_path, surface_json, reason, marked_at, resolved_at) VALUES (?,?,?,?,?,?,?,NULL) "
                    "ON CONFLICT(project_id, surface_id) DO UPDATE SET monitoring_id=excluded.monitoring_id, rel_path=excluded.rel_path, surface_json=excluded.surface_json, reason=excluded.reason, marked_at=excluded.marked_at, resolved_at=NULL",
                    su,
                )
            for ev in events:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO monitoring_events (id, schema_version, monitoring_id, project_id, event_type, kind, source, severity, ts, correlation_id, message, file, line, stack_trace, payload_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        ev["id"], ev["schema_version"], ev["monitoring_id"], ev["project_id"],
                        ev["event_type"], ev["kind"], ev["source"], ev["severity"], ev["ts"],
                        ev["correlation_id"], ev["message"], ev["file"], ev["line"],
                        ev["stack_trace"], _json(ev["payload"]),
                    ),
                )
                if cur.rowcount:
                    inserted.append(ev)
            persisted = s.persisted_events + len(inserted)
            conn.execute(
                "UPDATE monitoring_sessions SET persisted_events=?, dropped_events=? WHERE id=?",
                (persisted, dropped, s.id),
            )
        with s.lock:
            s.persisted_events = max(s.persisted_events, persisted)
        for ev in inserted:
            self._publish(ev)

    def _raw_to_events(self, s: _Session, item: dict[str, Any]) -> list[dict[str, Any]]:
        channel = item.get("channel")
        snap = self._snapshot(s)
        common = {
            "monitoring_id": s.id,
            "project_id": s.project_id,
            "extra_keys": self.extra_keys,
        }

        if channel == "backend":
            fallback = window_correlation(s.id)
            norm = s.normalizer.feed(str(item.get("stream") or "stdout"), str(item.get("line") or ""), fallback)
            if norm is None:
                return []
            payload = dict(norm.pop("payload") or {})
            frames = payload.get("frames") or (parse_stack_trace(norm["stack_trace"], max_frames=10) if norm.get("stack_trace") else [])
            file = None
            line = None
            if frames and snap:
                payload["frames"] = frames[:20]
                m = self._map_frame(frames[0], snap)
                if m:
                    file, line = m.get("file_path"), m.get("line")
                    payload["source_ref"] = m
            ev = build_event(
                event_type="backend_log",
                source="backend",
                file=file,
                line=line,
                payload=payload,
                **{k: norm.get(k) for k in ("kind", "severity", "message", "ts", "correlation_id", "stack_trace")},
                **common,
            )
            return [ev]

        if channel == "http":
            method = str(item.get("method") or "GET")
            path = str(item.get("path") or "/")
            status_code = item.get("status_code")
            err = item.get("error")
            sev = "ERROR" if (isinstance(status_code, int) and status_code >= 500) or err else "INFO"
            payload: dict[str, Any] = {
                "method": method,
                "path": path,
                "status_code": status_code,
                "duration_ms": item.get("duration_ms"),
                "initiator": item.get("initiator") or "probe",
            }
            if item.get("response_headers"):
                payload["response_headers"] = item["response_headers"]
            if item.get("response_preview"):
                payload["response_preview"] = item["response_preview"]
            if err:
                payload["error"] = err
            file = None
            line = None
            if snap:
                m = self._map_http(method, path, snap)
                payload["surface"] = m
                if m and m.get("status") == "mapped":
                    file, line = m.get("file_path"), m.get("line_start")
            status_text = str(status_code) if status_code is not None else (err or "error")
            return [build_event(
                event_type="http_exchange",
                kind="http_exchange",
                source="api",
                severity=sev,
                message=f"{method} {path} -> {status_text}",
                correlation_id=item.get("correlation_id") or window_correlation(s.id, item.get("ts")),
                file=file,
                line=line,
                payload=payload,
                ts=item.get("ts"),
                **common,
            )]

        if channel == "browser":
            evt = item.get("evt") or {}
            kind = evt.get("kind")
            payload = dict(evt.get("payload") or {})
            sev = str(evt.get("severity") or "INFO")
            if sev not in _SEVERITIES:
                sev = "INFO"
            ts = evt.get("ts")
            corr = window_correlation(s.id, ts)
            if evt.get("correlationId"):
                payload["browser_correlation_id"] = str(evt["correlationId"])[:128]
            msg = str(evt.get("message") or "")
            file = None
            line = None
            stack_trace = payload.get("stack_trace") or evt.get("stack_trace")

            if kind == "page_error":
                ev_type, ev_kind, source = "browser_page_error", "page_error", "browser"
            elif kind in ("console_error", "console"):
                ev_type, ev_kind, source = "browser_console", "console_error", "browser"
            elif kind == "http_exchange":
                ev_type, ev_kind, source = "http_exchange", "http_exchange", "api"
                payload["initiator"] = "browser"
                method = str(payload.get("method") or "GET")
                path = str(payload.get("path") or "/")
                sc = payload.get("status_code")
                if sev == "INFO" and isinstance(sc, int) and sc >= 500:
                    sev = "ERROR"
                msg = msg or f"{method} {path} -> {sc or 'error'}"
                if snap:
                    m = self._map_http(method, path, snap)
                    payload["surface"] = m
                    if m and m.get("status") == "mapped":
                        file, line = m.get("file_path"), m.get("line_start")
            else:
                return []

            if snap and ev_type in ("browser_page_error", "browser_console"):
                frames = parse_stack_trace(str(stack_trace or msg), max_frames=5)
                if frames:
                    payload["frames"] = frames
                frame_hint: dict[str, Any] | None = frames[0] if frames else None
                if frame_hint is None and isinstance(payload.get("location"), dict):
                    loc = payload["location"]
                    if loc.get("url"):
                        frame_hint = {"file": loc.get("url"), "line": loc.get("lineNumber") or 1}
                if frame_hint:
                    m = self._map_frame(frame_hint, snap)
                    if m:
                        file, line = m.get("file_path"), m.get("line")
                        payload["source_ref"] = m

            ev = build_event(
                event_type=ev_type,
                kind=ev_kind,
                source=source,
                severity=sev,
                message=msg,
                correlation_id=corr,
                ts=ts if isinstance(ts, str) else None,
                file=file,
                line=line,
                stack_trace=str(stack_trace) if stack_trace else None,
                payload=payload,
                **common,
            )
            return [ev]

        if channel == "source":
            p = item["payload"]
            n_sur = len(p.get("surface_ids") or [])
            msg = f"Source {p['change_type']}: {p['rel_path']} ({n_sur} surfaces stale; re-analysis required)"
            return [build_event(
                event_type="source_change",
                kind="status",
                source="system",
                severity="WARNING",
                message=msg,
                correlation_id=window_correlation(s.id),
                payload=p,
                **common,
            )]

        if channel == "internal_error":
            return [build_event(
                event_type="backend_log",
                kind="error",
                source="system",
                severity="WARNING",
                message=f"monitoring collector warning: {item.get('error', '')}",
                correlation_id=window_correlation(s.id),
                payload={"collector": True},
                **common,
            )]
        return []

    def _map_frame(self, frame: dict[str, Any], snap: dict[str, Any]) -> dict[str, Any] | None:
        try:
            m = map_frame_to_source(frame, snap)
        except Exception:  # noqa: BLE001 - mapping helpers must never break event ingestion
            return None
        if m and m.get("status") == "mapped":
            return {k: m.get(k) for k in ("status", "file_path", "line", "symbol_name", "symbol_id")}
        return None

    def _map_http(self, method: str, path: str, snap: dict[str, Any]) -> dict[str, Any] | None:
        try:
            m = map_http_to_surface(method, path, snap)
        except Exception:  # noqa: BLE001 - mapping helpers must never break event ingestion
            return None
        if not isinstance(m, dict):
            return None
        if m.get("status") == "mapped" and not m.get("line_start") and m.get("file_path") and m.get("symbol_name"):
            # Surfaces record handler name rather than symbol_id; resolve line from matching symbol.
            file_ids = {sf.get("id") for sf in (snap.get("source_files") or []) if sf.get("rel_path") == m["file_path"]}
            sym = next(
                (
                    s for s in (snap.get("symbols") or [])
                    if s.get("source_file_id") in file_ids and s.get("name") == m["symbol_name"]
                ),
                None,
            )
            if sym:
                m["line_start"] = sym.get("start_line")
                m["symbol_id"] = sym.get("id")
        return {k: m.get(k) for k in ("status", "surface_id", "method", "route_path", "file_path", "symbol_name", "symbol_id", "line_start") if k in m}

    def _snapshot(self, s: _Session) -> dict[str, Any] | None:
        with s.snap_lock:
            if s.snap_cache is not None and time.monotonic() - s.snap_at < 5.0:
                return s.snap_cache
            try:
                snap = load_analysis_snapshot(self.db_path, s.project_id)
            except Exception:  # noqa: BLE001 - fall back to cached snapshot on transient DB lock
                return s.snap_cache
            s.snap_cache = snap
            s.snap_at = time.monotonic()
            return snap

    # ------------------------------------------------------------------ internals: status & helpers

    def _set_status(self, s: _Session, status: str, error: str | None = None) -> None:
        allowed = {
            "starting": {"running", "stopping", "stopped", "failed"},
            "running": {"stopping", "stopped", "failed"},
            "stopping": {"stopped", "failed"},
        }
        safe_err = redact_multiline(str(error), self.extra_keys)[:2000] if error else None
        with s.lock:
            if status not in allowed.get(s.status, set()):
                return
            s.status = status
            if safe_err:
                s.error = safe_err
            status_now = s.status
        self._persist_status_row(s, status=status_now, error=s.error, finished=status_now in _TERMINAL, start_if_running=status_now == "running")
        self._publish({
            "type": "monitoring_status",
            "monitoring_id": s.id,
            "project_id": s.project_id,
            "status": status_now,
            "error": s.error,
            "ts": _now(),
        })

    def _persist_status_row(
        self,
        s: _Session,
        *,
        status: str,
        error: str | None = None,
        finished: bool = False,
        start_if_running: bool = False,
    ) -> None:
        now = _now()
        with s.lock:
            dropped, persisted = s.dropped_events, s.persisted_events
        with db_session(self.db_path) as conn:
            conn.execute(
                "UPDATE monitoring_sessions SET status=?, error=?, dropped_events=?, persisted_events=?, "
                "started_at=CASE WHEN ? AND started_at IS NULL THEN ? ELSE started_at END, "
                "finished_at=CASE WHEN ? THEN ? ELSE finished_at END WHERE id=?",
                (status, error if error is not None else s.error, dropped, persisted, start_if_running, now, finished, now, s.id),
            )

    def _cleanup_ws(self, s: _Session) -> None:
        with s.lock:
            if s.ws_cleaned:
                return
            s.ws_cleaned = True
        try:
            if s.workspace_dir.exists():
                cleanup_workspace(s.workspace_dir, s.runs_dir)
        except Exception as e:  # noqa: BLE001 - cleanup failure logged without failing stop
            self.log.warning("monitoring workspace cleanup failed for %s: %s", s.id, type(e).__name__)

    def _isolation_probe(self, adapter: Any) -> Any:
        key = adapter.id
        if key not in self._probes:
            bindings = tuple(getattr(adapter.metadata, "runtime_bindings", ()) or ())
            self._probes[key] = verify_isolation(self.settings, runtime_bindings=bindings)
        return self._probes[key]

    def _publish(self, item: dict[str, Any]) -> None:
        loop = self._loop
        if loop is None or not loop.is_running():
            return
        try:
            fut = asyncio.run_coroutine_threadsafe(self.broker.publish(item), loop)
            self._futs.append(fut)
        except RuntimeError:
            pass

    def _get_row(self, monitoring_id: str):
        with db_session(self.db_path) as conn:
            return conn.execute("SELECT * FROM monitoring_sessions WHERE id=?", (monitoring_id,)).fetchone()

    def _row_to_session(self, row: Any) -> dict[str, Any]:
        try:
            stats = json.loads(row["stats_json"] or "{}")
        except ValueError:
            stats = {}
        return {
            "id": row["id"],
            "monitoring_id": row["id"],
            "project_id": row["project_id"],
            "adapter_id": row["adapter_id"],
            "mode": row["mode"],
            "status": row["status"],
            "base_url": row["base_url"],
            "port": row["port"],
            "sources": json.loads(row["sources_json"] or "[]"),
            "capabilities": json.loads(row["capabilities_json"] or "[]"),
            "dropped_events": int(row["dropped_events"] or 0),
            "persisted_events": int(row["persisted_events"] or 0),
            "stats": stats,
            "error": row["error"],
            "created_at": row["created_at"],
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
        }

    def _overlay(self, data: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            s = self._sessions.get(data["id"])
        if s is not None:
            with s.lock:
                data["status"] = s.status
                data["error"] = s.error
                data["dropped_events"] = s.dropped_events
                data["persisted_events"] = s.persisted_events
                data["stats"] = {
                    **data["stats"],
                    "queue_depth": s.queue.qsize(),
                    "dropped": s.dropped_events,
                    "persisted": s.persisted_events,
                }
        return data
