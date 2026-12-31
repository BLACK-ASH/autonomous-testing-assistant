"""Sandboxed execution supervisor.

Runs INSIDE bwrap. Reads job spec from ATA_JOB_FILE. Writes redacted NDJSON
events to ATA_EVENTS_PATH and final result to ATA_RESULT_PATH. Never touches
the host source project; only /tmp/ata-workspace and /tmp/ata-artifacts.
"""

from __future__ import annotations

import json
import os
import resource
import shlex
import signal
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx

from ata.core.logging.redaction import redact_event_dict, redact_multiline

MAX_EVENT_BYTES = 65_536

_SAFE_ENV_KEYS = {"HOME", "XDG_CONFIG_HOME", "PATH", "PYTHONPATH", "PLAYWRIGHT_BROWSERS_PATH", "TMPDIR", "LANG", "LC_ALL"}


def _sandbox_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k in _SAFE_ENV_KEYS or k.startswith("ATA_")}
    if extra:
        env.update(extra)
    return env

# Defense-in-depth caps inherited by every process spawned inside bwrap.
RESOURCE_LIMITS = {
    "RLIMIT_CPU": (600, 600),
    "RLIMIT_FSIZE": (256 * 1024 * 1024, 256 * 1024 * 1024),
    "RLIMIT_NOFILE": (4096, 4096),
    "RLIMIT_NPROC": (512, 512),
}


def apply_resource_limits() -> None:
    """Cap CPU/file/FD/process usage for the whole sandbox process tree."""
    for name, soft_hard in RESOURCE_LIMITS.items():
        try:
            resource.setrlimit(getattr(resource, name), soft_hard)
        except (ValueError, OSError):
            pass


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _events_path() -> Path:
    return Path(os.environ["ATA_EVENTS_PATH"])


def _result_path() -> Path:
    return Path(os.environ["ATA_RESULT_PATH"])


def emit(event: dict[str, Any]) -> None:
    safe = redact_event_dict(dict(event))
    safe.setdefault("ts", _now())
    line = json.dumps(safe, ensure_ascii=False, separators=(",", ":"))
    if len(line.encode("utf-8")) > MAX_EVENT_BYTES:
        safe["message"] = str(safe.get("message", ""))[:2000] + "…[truncated]"
        safe.pop("payload", None)
        line = json.dumps(safe, ensure_ascii=False, separators=(",", ":"))
    p = _events_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def _write_result(result: dict[str, Any]) -> None:
    p = _result_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(redact_event_dict(result), ensure_ascii=False), encoding="utf-8")


def _run_cmd(cmd: list[str], *, cwd: str, timeout: int, env: dict[str, str] | None = None) -> dict[str, Any]:
    env = _sandbox_env(env)
    started = time.monotonic()
    if env is None:
        env = {k: v for k, v in os.environ.items() if k.startswith("ATA_")}
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        start_new_session=True,
    )
    try:
        out, err = proc.communicate(timeout=timeout)
        status = "passed" if proc.returncode == 0 else "failed"
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        out, err = proc.communicate()
        status = "timeout"
    duration_ms = int((time.monotonic() - started) * 1000)
    return {
        "status": status,
        "exit_code": proc.returncode,
        "duration_ms": duration_ms,
        "stdout": redact_multiline((out or "")[-8000:]),
        "stderr": redact_multiline((err or "")[-8000:]),
    }


def _http_probe(test: dict[str, Any]) -> dict[str, Any]:
    target = test.get("target") or {}
    method = str(target.get("method", "GET")).upper()
    path = str(target.get("path", "/"))
    port = int(test.get("base_port") or 18080)
    timeout = max(1, min(int(test.get("timeout_s", 10)), 30))
    url = f"http://127.0.0.1:{port}{path}"
    started = time.monotonic()
    body = ""
    status_code = None
    headers: dict[str, str] = {}
    error = None
    try:
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            resp = client.request(method, url, headers={"Accept": "application/json,*/*"})
        status_code = resp.status_code
        headers = {k.lower(): v for k, v in resp.headers.items()}
        raw = resp.content[:4096]
        ctype = headers.get("content-type", "")
        if "json" in ctype or "text" in ctype or "html" in ctype:
            body = redact_multiline(raw[:512].decode("utf-8", errors="replace"))
        else:
            body = f"<binary:{len(raw)} bytes>"
    except Exception as exc:  # noqa: BLE001 - probe must record failure
        error = f"{type(exc).__name__}: {exc}"
    duration_ms = int((time.monotonic() - started) * 1000)
    ok = status_code is not None and status_code < 500
    emit(
        {
            "source": "api",
            "kind": "http_exchange",
            "severity": "INFO" if ok else "ERROR",
            "message": f"{method} {path} -> {status_code or 'error'}",
            "test_id": test.get("test_id"),
            "execution_id": test.get("execution_id"),
            "payload": {
                "method": method,
                "path": path,
                "url": url,
                "status_code": status_code,
                "duration_ms": duration_ms,
                "response_headers": {k: v for k, v in headers.items() if k in {"content-type", "content-length", "location"}},
                "response_preview": body,
                "error": error,
            },
        }
    )
    return {
        "status": "passed" if ok else "failed",
        "status_code": status_code,
        "duration_ms": duration_ms,
        "error": error,
    }


def _browser_test(test: dict[str, Any]) -> dict[str, Any]:
    target = test.get("target") or {}
    url = str(target.get("url") or test.get("url") or "")
    runner_dir = os.environ.get("ATA_RUNNER_DIR", "/opt/ata/runner")
    artifacts = os.path.join(os.environ["ATA_ARTIFACTS"], "browser", str(test.get("test_id", "test")))
    Path(artifacts).mkdir(parents=True, exist_ok=True)
    payload = {
        "url": url,
        "executionId": str(test.get("execution_id")),
        "testId": str(test.get("test_id")),
        "artifactsDir": artifacts,
        "waitMs": int(test.get("wait_ms", 300)),
    }
    req = {"protocol": "ata-runner/v0", "action": "browser_test", "id": str(test.get("test_id")), "payload": payload}
    cmd = [os.environ.get("ATA_NODE_BIN", "/opt/ata/node/bin/node"), "--import", "tsx", "src/index.ts", "--request-json", json.dumps(req)]
    res = _run_cmd(cmd, cwd=runner_dir, timeout=int(test.get("timeout_s", 45)))
    parsed: dict[str, Any] = {}
    for line in (res.get("stdout") or "").splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                parsed = json.loads(line)
            except ValueError:
                continue
    result_payload = parsed.get("result") if isinstance(parsed.get("result"), dict) else {}
    return _runner_result(test, result_payload, res)


def _runner_result(test: dict[str, Any], result_payload: dict[str, Any], res: dict[str, Any]) -> dict[str, Any]:
    status = str(result_payload.get("status") or ("passed" if res["status"] == "passed" else "failed"))
    if status in {"blocked", "error"}:
        status = "blocked"
    # Ingest browser events written by the runner.
    events_file = result_payload.get("eventsFile")
    if isinstance(events_file, str) and Path(events_file).is_file():
        for raw in Path(events_file).read_text(encoding="utf-8", errors="replace").splitlines():
            if not raw.strip():
                continue
            try:
                evt = json.loads(raw)
                if isinstance(evt, dict):
                    emit(evt)
            except ValueError:
                continue
    for key in ("harPath", "screenshotPath", "tracePath"):
        val = result_payload.get(key)
        if isinstance(val, str) and val:
            emit(
                {
                    "source": "browser",
                    "kind": "artifact",
                    "severity": "INFO",
                    "message": f"artifact {key}",
                    "test_id": test.get("test_id"),
                    "execution_id": test.get("execution_id"),
                    "artifact_path": val.replace("/tmp/ata-artifacts/", "artifacts/"),
                    "payload": {"artifact_key": key},
                }
            )
    if res["stderr"]:
        emit({"source": "browser", "kind": "stderr", "severity": "ERROR", "message": res["stderr"][-4000:], "test_id": test.get("test_id"), "execution_id": test.get("execution_id")})
    return {
        "status": status,
        "exit_code": res["exit_code"],
        "duration_ms": res["duration_ms"],
        "consoleErrors": result_payload.get("consoleErrors"),
        "pageErrors": result_payload.get("pageErrors"),
        "networkEvents": result_payload.get("networkEvents"),
        "assertions_total": result_payload.get("assertions_total"),
        "assertions_passed": result_payload.get("assertions_passed"),
        "assertions_failed": result_payload.get("assertions_failed"),
        "steps": result_payload.get("steps"),
    }


def _generated_spec(test: dict[str, Any]) -> dict[str, Any]:
    spec = (test.get("target") or {}).get("spec") or {}
    runner_dir = os.environ.get("ATA_RUNNER_DIR", "/opt/ata/runner")
    artifacts = os.path.join(os.environ["ATA_ARTIFACTS"], "generated", str(test.get("test_id", "test")))
    Path(artifacts).mkdir(parents=True, exist_ok=True)
    port = int(test.get("base_port") or 18080)
    payload = {
        "protocol": "ata-runner/v0.2",
        "baseUrl": f"http://127.0.0.1:{port}",
        "executionId": str(test.get("execution_id")),
        "testId": str(test.get("test_id")),
        "artifactsDir": artifacts,
        "specId": spec.get("spec_id"),
        "spec": spec,
        "limits": {"timeout_ms": min(int(test.get("timeout_s", 30)) * 1000, 30_000)},
    }
    req = {"protocol": "ata-runner/v0.2", "action": "execute_spec", "id": str(test.get("test_id")), "payload": payload}
    cmd = [os.environ.get("ATA_NODE_BIN", "/opt/ata/node/bin/node"), "--import", "tsx", "src/index.ts", "--request-json", json.dumps(req)]
    res = _run_cmd(cmd, cwd=runner_dir, timeout=max(10, int(test.get("timeout_s", 45)) + 15))
    parsed: dict[str, Any] = {}
    for line in (res.get("stdout") or "").splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                parsed = json.loads(line)
            except ValueError:
                continue
    if not parsed.get("ok"):
        result_payload = {"status": "blocked"}
        emit({"source": "browser", "kind": "stderr", "severity": "ERROR", "message": str(parsed.get("error") or "runner rejected spec"), "test_id": test.get("test_id"), "execution_id": test.get("execution_id")})
    else:
        result_payload = parsed.get("result") if isinstance(parsed.get("result"), dict) else {}
    return _runner_result(test, result_payload, res)


def _project_test(test: dict[str, Any]) -> dict[str, Any]:
    command = test.get("command")
    if isinstance(command, str):
        cmd = shlex.split(command)
    elif isinstance(command, list) and all(isinstance(x, str) for x in command):
        cmd = command
    else:
        return {"status": "blocked", "error": "no safe project test command declared"}
    if not cmd:
        return {"status": "blocked", "error": "empty project test command"}
    cwd = os.environ.get("ATA_WORKSPACE", "/tmp/ata-workspace")
    res = _run_cmd(cmd, cwd=cwd, timeout=int(test.get("timeout_s", 60)))
    if res["stdout"]:
        emit({"source": "project_test", "kind": "stdout", "severity": "INFO", "message": res["stdout"], "test_id": test.get("test_id"), "execution_id": test.get("execution_id")})
    if res["stderr"]:
        sev = "ERROR" if res["status"] != "passed" else "WARNING"
        emit({"source": "project_test", "kind": "stderr", "severity": sev, "message": res["stderr"], "test_id": test.get("test_id"), "execution_id": test.get("execution_id"), "stack_trace": res["stderr"]})
    return {"status": res["status"], "exit_code": res["exit_code"], "duration_ms": res["duration_ms"]}


def _start_local_server(test: dict[str, Any]) -> subprocess.Popen[str] | None:
    server = test.get("server")
    if not isinstance(server, dict):
        return None
    cmd = server.get("command")
    if not (isinstance(cmd, list) and cmd and all(isinstance(x, str) for x in cmd)):
        return None
    cwd = server.get("cwd") or os.environ.get("ATA_WORKSPACE", "/tmp/ata-workspace")
    port = int(server.get("port", 18080))
    env = {k: v for k, v in os.environ.items() if k.startswith("ATA_SANDBOX_")}
    env["ATA_FIXTURE_PORT"] = str(port)
    proc = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env, start_new_session=True)
    deadline = time.time() + min(int(server.get("ready_timeout_s", 10)), 30)
    while time.time() < deadline:
        if proc.poll() is not None:
            out = (proc.stdout.read() if proc.stdout else "")[-4000:]
            emit({"source": "backend", "kind": "stderr", "severity": "ERROR", "message": f"server exited early: {out}", "test_id": test.get("test_id"), "execution_id": test.get("execution_id")})
            return proc
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return proc
        except OSError:
            time.sleep(0.1)
    emit({"source": "backend", "kind": "error", "severity": "ERROR", "message": f"server not ready on 127.0.0.1:{port}", "test_id": test.get("test_id"), "execution_id": test.get("execution_id")})
    return proc


def _stop_server(proc: subprocess.Popen[str] | None, test: dict[str, Any]) -> str:
    if proc is None:
        return ""
    try:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=3)
    except Exception:  # noqa: BLE001
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:  # noqa: BLE001, S110
            pass
    out = ""
    try:
        if proc.stdout:
            out = proc.stdout.read()[-8000:]
    except Exception:  # noqa: BLE001
        out = ""
    if out:
        emit({"source": "backend", "kind": "stdout", "severity": "INFO", "message": redact_multiline(out), "test_id": test.get("test_id"), "execution_id": test.get("execution_id")})
    return out


def run_job(job: dict[str, Any]) -> dict[str, Any]:
    execution_id = str(job.get("execution_id"))
    tests = job.get("tests") or []
    emit({"source": "system", "kind": "status", "severity": "INFO", "message": "execution started", "execution_id": execution_id, "payload": {"test_count": len(tests)}})
    results: list[dict[str, Any]] = []
    for test in tests:
        test = dict(test)
        test["execution_id"] = execution_id
        test_id = str(test.get("test_id") or test.get("id") or "test")
        test["test_id"] = test_id
        emit({"source": "system", "kind": "progress", "severity": "INFO", "message": f"test started: {test_id}", "execution_id": execution_id, "test_id": test_id})
        server = _start_local_server(test)
        try:
            kind = str(test.get("kind"))
            if kind == "browser_flow":
                r = _browser_test(test)
            elif kind == "api_probe":
                r = _http_probe(test)
            elif kind == "project_test":
                r = _project_test(test)
            elif kind == "generated_spec":
                r = _generated_spec(test)
            else:
                r = {"status": "blocked", "error": f"unsupported test kind: {kind}"}
        finally:
            _stop_server(server, test)
        r["test_id"] = test_id
        r["kind"] = str(test.get("kind"))
        emit({"source": "system", "kind": "progress", "severity": "INFO" if r.get("status") == "passed" else "ERROR", "message": f"test finished: {test_id} ({r.get('status')})", "execution_id": execution_id, "test_id": test_id, "payload": {"status": r.get("status")}})
        results.append(r)
    overall = "passed" if results and all(r.get("status") == "passed" for r in results) else "failed"
    if not results:
        overall = "failed"
    summary = {
        "execution_id": execution_id,
        "status": overall,
        "tests_total": len(results),
        "tests_passed": sum(1 for r in results if r.get("status") == "passed"),
        "tests_failed": sum(1 for r in results if r.get("status") != "passed"),
        "results": results,
    }
    emit({"source": "system", "kind": "status", "severity": "INFO" if overall == "passed" else "ERROR", "message": f"execution finished: {overall}", "execution_id": execution_id, "payload": {"status": overall}})
    _write_result(summary)
    return summary


def main(argv: list[str] | None = None) -> int:
    apply_resource_limits()
    job_file = os.environ.get("ATA_JOB_FILE")
    if not job_file:
        print(json.dumps({"error": "ATA_JOB_FILE missing"}))
        return 2
    job = json.loads(Path(job_file).read_text(encoding="utf-8"))
    try:
        run_job(job)
        return 0
    except Exception as exc:  # noqa: BLE001
        emit({"source": "system", "kind": "error", "severity": "CRITICAL", "message": f"supervisor error: {type(exc).__name__}: {exc}", "execution_id": str(job.get("execution_id", "")), "stack_trace": redact_multiline("".join(__import__("traceback").format_exception(exc)))})
        _write_result({"execution_id": job.get("execution_id"), "status": "failed", "error": f"{type(exc).__name__}"})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
