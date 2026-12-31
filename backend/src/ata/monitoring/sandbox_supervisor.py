"""Managed-monitoring supervisor. Runs INSIDE bwrap, never on the host.

Starts the app server from the isolated workspace snapshot, continuously drains its
stdout/stderr, launches the loopback browser monitor runner, performs read-only HTTP
probes, and appends redacted records to ATA_EVENTS_PATH for the host to persist.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from ata.core.logging.redaction import redact_event_dict, redact_multiline
from ata.execution.supervisor import apply_resource_limits
from ata.monitoring.events import read_new_json_lines

_SANDBOX_WORKSPACE = Path("/tmp/ata-workspace")
_NODE_BIN = "/opt/ata/node/bin/node"
_FORBIDDEN_FLAGS = {"-e", "--eval", "-p", "--print"}
_SHELL_META = set("|&;<>$`()\n\r")
_SAFE_HEADERS = frozenset({"content-type", "content-length", "location"})
_CHILD_ENV_KEYS = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "PYTHONPATH",
    "NODE_ENV",
    "PLAYWRIGHT_BROWSERS_PATH",
    "TMPDIR",
)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _validate_job(job: dict[str, Any]) -> None:
    port = job.get("port")
    if not isinstance(port, int) or isinstance(port, bool) or not (1 <= port <= 65535):
        raise ValueError("invalid monitoring port")
    argv = job.get("start_argv")
    if not isinstance(argv, list) or len(argv) < 2 or argv[0] != _NODE_BIN:
        raise ValueError("start_argv must invoke sandbox node binary")
    script_seen = False
    for tok in argv[1:]:
        if not isinstance(tok, str) or not tok or len(tok) > 512:
            raise ValueError("invalid start token")
        if any(c in _SHELL_META for c in tok) or "~" in tok or ".." in Path(tok).parts:
            raise ValueError("unsafe start token")
        if tok in _FORBIDDEN_FLAGS or (tok.startswith("-") and not tok.startswith("--")):
            raise ValueError("node flag not allowed")
        if not tok.startswith("-"):
            script_seen = True
    if not script_seen:
        raise ValueError("start_argv missing script path")
    paths = job.get("probe_paths") or []
    if not isinstance(paths, list) or len(paths) > 32:
        raise ValueError("invalid probe_paths")
    for p in paths:
        if not isinstance(p, str) or not p.startswith("/") or ".." in p or "?" in p or len(p) > 200:
            raise ValueError("unsafe probe path")


class _Recorder:
    def __init__(self) -> None:
        self.path = Path(os.environ["ATA_EVENTS_PATH"])
        self.lock = threading.Lock()

    def write(self, rec: dict[str, Any]) -> None:
        rec = redact_event_dict({**rec, "ts": rec.get("ts") or _now()})
        line = json.dumps(rec, ensure_ascii=False, separators=(",", ":"))
        if len(line.encode("utf-8")) > 65_536:
            line = json.dumps({"record_type": "event", "channel": "backend", "stream": "stderr", "line": "log line exceeded size cap", "ts": _now()})
        with self.lock, self.path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")


def _drain_pipe(pipe: Any, on_line: Any, tail: deque[str]) -> None:
    try:
        for line in pipe:
            s = line.rstrip("\r\n")
            tail.append(s[:300])
            if on_line is not None:
                on_line(s)
    except (OSError, ValueError):
        pass


def _stop_group(proc: subprocess.Popen | None, grace: float = 3.0) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except OSError:
        pass
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline and proc.poll() is None:
        time.sleep(0.05)
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=3)


def run(job: dict[str, Any]) -> int:
    _validate_job(job)
    apply_resource_limits()
    recorder = _Recorder()
    stop_event = threading.Event()

    def _on_signal(signum: int, frame: Any) -> None:
        stop_event.set()

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    port = int(job["port"])
    base_url = f"http://127.0.0.1:{port}"
    sources = set(job.get("sources") or [])
    artifacts = Path(os.environ.get("ATA_ARTIFACTS", "/tmp/ata-artifacts"))
    browser_artifacts = artifacts / "browser"
    browser_artifacts.mkdir(parents=True, exist_ok=True)
    browser_events_file = browser_artifacts / "monitor-events.jsonl"

    child_env = {k: os.environ[k] for k in _CHILD_ENV_KEYS if k in os.environ}
    for k, v in os.environ.items():
        if k.startswith("ATA_SANDBOX_"):
            child_env[k] = v
    child_env["ATA_FIXTURE_PORT"] = str(port)
    child_env["PORT"] = str(port)

    server_proc: subprocess.Popen | None = None
    browser_proc: subprocess.Popen | None = None
    server_log_tail: deque[str] = deque(maxlen=30)
    threads: list[threading.Thread] = []
    http_client: httpx.Client | None = None
    exit_code = 0
    server_ready = False

    try:
        # cwd is fixed to the isolated workspace snapshot inside bwrap, never the host project.
        server_proc = subprocess.Popen(
            job["start_argv"],
            cwd=str(_SANDBOX_WORKSPACE),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            env=child_env,
            start_new_session=True,
        )
        for stream_name in ("stdout", "stderr"):
            pipe = server_proc.stdout if stream_name == "stdout" else server_proc.stderr
            t = threading.Thread(
                target=_drain_pipe,
                args=(pipe, lambda s, st=stream_name: recorder.write({"record_type": "event", "channel": "backend", "stream": st, "line": s}), server_log_tail),
                daemon=True,
            )
            t.start()
            threads.append(t)

        deadline = time.monotonic() + min(max(float(job.get("ready_timeout_s", 15.0)), 1.0), 30.0)
        while time.monotonic() < deadline and not stop_event.is_set():
            if server_proc.poll() is not None:
                break
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                    server_ready = True
                    break
            except OSError:
                time.sleep(0.1)

        if not server_ready:
            exit_code = 0 if stop_event.is_set() else 1
            recorder.write({
                "record_type": "lifecycle",
                "state": "server_failed",
                "message": "server stopped during startup" if server_proc.poll() is not None else "server did not become ready before timeout",
                "detail": server_log_tail[-5:],
            })
            return exit_code

        recorder.write({"record_type": "lifecycle", "state": "server_ready", "message": "app server ready"})

        if "browser" in sources:
            req = {
                "protocol": "ata-runner/v0.2",
                "action": "monitor_browser",
                "id": str(job.get("monitoring_id") or "monitor"),
                "payload": {
                    "url": f"{base_url}/",
                    "executionId": str(job.get("monitoring_id") or "monitor"),
                    "testId": "monitor",
                    "artifactsDir": str(browser_artifacts),
                    "correlationId": f"browser_{job.get('monitoring_id', '')}",
                    "durationMs": 3_600_000,
                },
            }
            runner_cwd = os.environ.get("ATA_RUNNER_DIR", "/opt/ata/runner")
            node_bin = os.environ.get("ATA_NODE_BIN", _NODE_BIN)
            browser_proc = subprocess.Popen(
                [node_bin, "--import", "tsx", "src/index.ts", "--request-json", json.dumps(req)],
                cwd=runner_cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                start_new_session=True,
            )
            for pipe in (browser_proc.stdout, browser_proc.stderr):
                t = threading.Thread(target=_drain_pipe, args=(pipe, None, deque(maxlen=20)), daemon=True)
                t.start()
                threads.append(t)

        probe_paths = [p for p in (job.get("probe_paths") or []) if "http_exchange" in sources]
        interval = min(max(float(job.get("http_interval_s", 2.0)), 0.5), 30.0)
        http_client = httpx.Client(trust_env=False, timeout=5.0, follow_redirects=False) if probe_paths else None
        browser_offset = 0
        next_probe = time.monotonic() + 0.3
        next_tail = time.monotonic()
        fail_count = 0

        while not stop_event.is_set():
            now = time.monotonic()
            if now >= next_tail:
                items, browser_offset = read_new_json_lines(browser_events_file, browser_offset)
                for evt in items:
                    recorder.write({"record_type": "event", "channel": "browser", "evt": evt})
                next_tail = now + 0.2

            if http_client is not None and now >= next_probe:
                for path in probe_paths:
                    if stop_event.is_set():
                        break
                    start = time.monotonic()
                    try:
                        resp = http_client.get(f"{base_url}{path}")
                        duration_ms = round((time.monotonic() - start) * 1000, 2)
                        ctype = resp.headers.get("content-type", "")
                        preview = ""
                        if ctype.startswith(("application/json", "text/")):
                            preview = redact_multiline(resp.text[:256])
                        recorder.write({
                            "record_type": "event",
                            "channel": "http",
                            "method": "GET",
                            "path": path,
                            "status_code": resp.status_code,
                            "duration_ms": duration_ms,
                            "response_headers": {k.lower(): v for k, v in resp.headers.items() if k.lower() in _SAFE_HEADERS},
                            "response_preview": preview,
                            "initiator": "probe",
                        })
                    except httpx.HTTPError as exc:
                        recorder.write({
                            "record_type": "event",
                            "channel": "http",
                            "method": "GET",
                            "path": path,
                            "status_code": None,
                            "duration_ms": round((time.monotonic() - start) * 1000, 2),
                            "error": type(exc).__name__,
                            "initiator": "probe",
                        })
                next_probe = time.monotonic() + interval

            if server_proc.poll() is not None:
                fail_count += 1
                recorder.write({
                    "record_type": "lifecycle",
                    "state": "server_failed",
                    "message": f"app server exited unexpectedly (code {server_proc.returncode})",
                    "detail": server_log_tail[-5:],
                })
                exit_code = 1
                break
            time.sleep(0.1)
    except Exception as exc:  # noqa: BLE001 - supervisor must record failure, never hang silently
        exit_code = 1
        recorder.write({"record_type": "lifecycle", "state": "server_failed", "message": f"monitoring supervisor error: {type(exc).__name__}: {exc}"})
    finally:
        stop_event.set()
        _stop_group(browser_proc, grace=3.0)
        _stop_group(server_proc, grace=3.0)
        for t in threads:
            t.join(timeout=1.0)
        if http_client is not None:
            http_client.close()
        with contextlib.suppress(OSError, ValueError):
            items, _ = read_new_json_lines(browser_events_file, locals().get("browser_offset", 0))
            for evt in items:
                recorder.write({"record_type": "event", "channel": "browser", "evt": evt})
        result_path = os.environ.get("ATA_RESULT_PATH")
        if result_path:
            with Path(result_path).open("w", encoding="utf-8") as f:
                json.dump({"status": "stopped" if exit_code == 0 else "failed", "server_ready": server_ready, "finished_at": _now()}, f)
    return exit_code


def main() -> None:
    job_file = os.environ.get("ATA_JOB_FILE")
    if not job_file:
        sys.exit(2)
    job = json.loads(Path(job_file).read_text(encoding="utf-8"))
    sys.exit(run(job))


if __name__ == "__main__":
    main()
