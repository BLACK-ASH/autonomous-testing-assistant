"""Bubblewrap-based execution isolation: verify once, fail closed, bind only approved paths."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ata.core.config.settings import Settings
from ata.projects.adapters.contract import RuntimeBinding

_REPO_ROOT = Path(__file__).resolve().parents[4]

_HOST_UID_MAP = Path("/proc/self/uid_map").read_text().strip() if Path("/proc/self/uid_map").exists() else ""

_PROBE_SCRIPT = f"""
import json, os, socket
res = {{}}
res["userns"] = (open("/proc/self/uid_map").read().strip() != {_HOST_UID_MAP!r} and os.getppid() == 1)
res["clean_env"] = "ATA_PROBE_CANARY" not in os.environ
try:
    with open("/usr/__ata_probe_write", "w"):
        pass
    res["readonly_system"] = False
except OSError:
    res["readonly_system"] = True
try:
    with open("/tmp/ata-artifacts/__probe", "w") as f:
        f.write("ok")
    os.unlink("/tmp/ata-artifacts/__probe")
    res["writable_artifacts"] = True
except OSError:
    res["writable_artifacts"] = False
try:
    s = socket.socket()
    s.settimeout(1)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.listen(1)
    c = socket.create_connection(("127.0.0.1", port), timeout=1)
    c.close()
    s.close()
    res["loopback"] = True
except OSError:
    res["loopback"] = False
try:
    c = socket.create_connection(("1.1.1.1", 443), timeout=1)
    c.close()
    res["external_blocked"] = False
except OSError:
    res["external_blocked"] = True
# Runtime bindings are opt-in explicit mounts; probe reports which ones are visible.
res["runtime_bindings"] = sorted(os.listdir("/opt/ata/runtime")) if os.path.isdir("/opt/ata/runtime") else []
print(json.dumps(res))
"""


class IsolationBlocked(RuntimeError):
    """Raised when the environment cannot provide the required isolation."""


@dataclass
class IsolationProbe:
    bwrap: str
    python: str
    venv_dir: Path
    node_bin: Path
    ata_src: Path
    runner_dir: Path
    browsers_dir: Path
    runtime_bindings: tuple[RuntimeBinding, ...] = ()
    verified: bool = False
    details: dict[str, Any] = field(default_factory=dict)


def _bwrap_base(probe: IsolationProbe, *, artifacts: Path | None = None, job_file: Path | None = None, workspace: Path | None = None) -> list[str]:
    args = [
        probe.bwrap,
        "--unshare-all",
        "--die-with-parent",
        "--new-session",
        "--clearenv",
        "--ro-bind", "/usr", "/usr",
        "--ro-bind", "/bin", "/bin",
        "--ro-bind", "/lib", "/lib",
        "--ro-bind", "/lib64", "/lib64",
        "--dev", "/dev",
        "--tmpfs", "/dev/shm",
        "--proc", "/proc",
        "--tmpfs", "/tmp",
        "--ro-bind", str(probe.venv_dir), "/opt/ata/venv",
        "--ro-bind", str(probe.node_bin), "/opt/ata/node/bin/node",
        "--ro-bind", str(probe.ata_src), "/opt/ata/src",
        "--ro-bind", str(probe.runner_dir), "/opt/ata/runner",
        "--ro-bind", str(probe.browsers_dir), "/opt/ata/browsers",
        "--setenv", "HOME", "/tmp",
        "--setenv", "XDG_CONFIG_HOME", "/tmp",
        "--setenv", "PATH", "/opt/ata/venv/bin:/opt/ata/node/bin:/usr/bin:/bin",
        "--setenv", "PYTHONPATH", "/opt/ata/src",
        "--setenv", "PLAYWRIGHT_BROWSERS_PATH", "/opt/ata/browsers",
    ]
    for binding in probe.runtime_bindings:
        args += ["--ro-bind", binding.host_path, binding.sandbox_path]
    if artifacts is not None:
        args += ["--bind", str(artifacts), "/tmp/ata-artifacts"]
        args += ["--setenv", "ATA_ARTIFACTS", "/tmp/ata-artifacts"]
        args += ["--setenv", "ATA_EVENTS_PATH", "/tmp/ata-artifacts/events.jsonl"]
        args += ["--setenv", "ATA_RESULT_PATH", "/tmp/ata-artifacts/result.json"]
    if job_file is not None:
        args += ["--ro-bind", str(job_file), "/tmp/ata-job.json"]
        args += ["--setenv", "ATA_JOB_FILE", "/tmp/ata-job.json"]
    if workspace is not None:
        args += ["--bind", str(workspace), "/tmp/ata-workspace"]
        args += ["--setenv", "ATA_WORKSPACE", "/tmp/ata-workspace"]
    return args


def build_bwrap_argv(
    probe: IsolationProbe,
    *,
    command: list[str],
    workspace: Path,
    artifacts: Path,
    job_file: Path,
    env: dict[str, str] | None = None,
) -> list[str]:
    """Build an argv-only bwrap command with loopback-only networking and no source bind."""
    args = _bwrap_base(probe, artifacts=artifacts, job_file=job_file, workspace=workspace)
    args += ["--chdir", "/tmp/ata-workspace"]
    args += ["--setenv", "ATA_NODE_BIN", "/opt/ata/node/bin/node"]
    args += ["--setenv", "ATA_RUNNER_DIR", "/opt/ata/runner"]
    for key, value in (env or {}).items():
        if key.startswith("ATA_SANDBOX_") and key.replace("_", "").isalnum():
            args += ["--setenv", key, str(value)]
    return args + ["--", *command]


def _validate_runtime_bindings(
    settings: Settings,
    bindings: tuple[RuntimeBinding, ...] | list[RuntimeBinding] | None,
) -> tuple[RuntimeBinding, ...]:
    # Adapters may only mount explicit read-only paths inside ATA's own runtime directory.
    allowed_host_root = (Path(settings.data_dir) / "adapter-runtime").resolve()
    validated: list[RuntimeBinding] = []
    seen_names: set[str] = set()
    seen_targets: set[str] = set()
    for binding in bindings or ():
        if not isinstance(binding, RuntimeBinding):
            raise IsolationBlocked("runtime binding must be a validated RuntimeBinding")
        if binding.mode != "ro":
            raise IsolationBlocked(f"runtime binding {binding.name!r} must be read-only")
        if not binding.name.replace("_", "").replace("-", "").isalnum():
            raise IsolationBlocked(f"runtime binding {binding.name!r} has invalid name")
        host = Path(binding.host_path).resolve()
        if not host.is_relative_to(allowed_host_root):
            raise IsolationBlocked(f"runtime binding {binding.name!r} host path escapes allowed runtime root")
        if not host.exists() or not (host.is_file() or host.is_dir()):
            raise IsolationBlocked(f"runtime binding {binding.name!r} host path is missing")
        target = Path(binding.sandbox_path)
        if not target.is_absolute() or ".." in target.parts:
            raise IsolationBlocked(f"runtime binding {binding.name!r} sandbox path is invalid")
        if not str(target).startswith("/opt/ata/runtime/"):
            raise IsolationBlocked(f"runtime binding {binding.name!r} sandbox path escapes runtime mount root")
        if binding.name in seen_names or str(target) in seen_targets:
            raise IsolationBlocked("runtime bindings must not contain duplicates")
        seen_names.add(binding.name)
        seen_targets.add(str(target))
        validated.append(RuntimeBinding(name=binding.name, host_path=str(host), sandbox_path=str(target), mode="ro"))
    return tuple(validated)


def verify_isolation(
    settings: Settings,
    *,
    bwrap: str | None = None,
    python: str | None = None,
    node: str | None = None,
    browsers_dir: Path | None = None,
    runtime_bindings: tuple[RuntimeBinding, ...] | list[RuntimeBinding] | None = None,
) -> IsolationProbe:
    """Verify the real sandbox boundary; raise IsolationBlocked on any missing control."""
    bwrap_bin = bwrap or shutil.which("bwrap")
    if not bwrap_bin or not Path(bwrap_bin).exists():
        raise IsolationBlocked("bwrap is required for isolated execution and is unavailable")
    python_bin = Path(python or sys.executable).resolve()
    venv_dir = Path(sys.prefix).resolve()
    if not (venv_dir / "bin" / "python").exists():
        raise IsolationBlocked("project-local python venv is unavailable for sandboxed supervisor")
    node_bin = Path(node or shutil.which("node") or "").resolve()
    if not node_bin.is_file():
        raise IsolationBlocked("node executable is unavailable for sandboxed runner")
    ata_src = _REPO_ROOT / "backend" / "src"
    runner_dir = _REPO_ROOT / "runner"
    if not ata_src.is_dir() or not runner_dir.is_dir():
        raise IsolationBlocked("ATA source/runner files are unavailable for sandbox bind")
    default_browsers = _REPO_ROOT / "data" / "playwright-browsers"
    browser_path = browsers_dir or Path(
        os.environ.get("ATA_PLAYWRIGHT_BROWSERS_PATH")
        or (settings.data_dir / "playwright-browsers" if (settings.data_dir / "playwright-browsers").is_dir() else default_browsers)
    )
    browser_path = browser_path.resolve()
    if not browser_path.is_dir():
        raise IsolationBlocked("Playwright browsers are not installed in project-local data directory")

    validated_bindings = _validate_runtime_bindings(settings, runtime_bindings)
    probe = IsolationProbe(
        bwrap=str(Path(bwrap_bin).resolve()),
        python=str(python_bin),
        venv_dir=venv_dir,
        node_bin=node_bin,
        ata_src=ata_src,
        runner_dir=runner_dir,
        browsers_dir=browser_path,
        runtime_bindings=validated_bindings,
    )
    artifacts = settings.runs_dir / "_isolation_probe"
    artifacts.mkdir(parents=True, exist_ok=True)
    probe_argv = _bwrap_base(probe, artifacts=artifacts) + [
        "--", "/opt/ata/venv/bin/python", "-c", _PROBE_SCRIPT
    ]
    try:
        completed = subprocess.run(
            probe_argv,
            capture_output=True,
            text=True,
            timeout=20,
            env={"ATA_PROBE_CANARY": "LEAKME"},
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise IsolationBlocked(f"bwrap isolation probe failed: {e}") from e
    if completed.returncode != 0:
        raise IsolationBlocked(f"bwrap isolation probe exited {completed.returncode}: {completed.stderr.strip()[:500]}")
    try:
        details = json.loads(completed.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as e:
        raise IsolationBlocked("bwrap isolation probe returned invalid result") from e
    failed = [k for k, v in details.items() if k != "runtime_bindings" and v is not True]
    if failed:
        raise IsolationBlocked(f"bwrap isolation controls failed: {', '.join(sorted(failed))}")
    expected = sorted(b.name for b in validated_bindings)
    if details.get("runtime_bindings") != expected:
        raise IsolationBlocked("bwrap isolation runtime binding visibility check failed")
    probe.verified = True
    probe.details = details
    return probe
