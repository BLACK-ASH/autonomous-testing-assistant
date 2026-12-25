"""Isolation probe and bwrap command construction tests (fail closed)."""

from __future__ import annotations

import itertools
import shutil
import sys
from pathlib import Path

import pytest

from ata.core.config.settings import Settings
from ata.execution.isolation import (
    IsolationBlocked,
    IsolationProbe,
    build_bwrap_argv,
    verify_isolation,
)


def test_verify_isolation_probes_real_sandbox(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data", api_port=18111, dashboard_port=13111)
    probe = verify_isolation(settings)
    assert probe.verified is True
    assert probe.details["userns"] is True
    assert probe.details["readonly_system"] is True
    assert probe.details["writable_artifacts"] is True
    assert probe.details["loopback"] is True
    assert probe.details["external_blocked"] is True
    assert probe.details["clean_env"] is True


def test_verify_isolation_fails_closed_without_bwrap(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data", api_port=18112, dashboard_port=13112)
    with pytest.raises(IsolationBlocked, match="bwrap"):
        verify_isolation(settings, bwrap="/nonexistent/bwrap")


def test_build_bwrap_argv_constrains_binds_and_env(tmp_path: Path) -> None:
    probe = IsolationProbe(
        bwrap="/usr/bin/bwrap",
        python=sys.executable,
        venv_dir=Path(sys.prefix).resolve(),
        node_bin=Path(shutil.which("node") or "/usr/bin/node"),
        ata_src=Path(__file__).resolve().parents[2] / "src",
        runner_dir=Path(__file__).resolve().parents[3] / "runner",
        browsers_dir=tmp_path / "browsers",
        verified=True,
        details={},
    )
    argv = build_bwrap_argv(
        probe,
        command=["/opt/ata/venv/bin/python", "/opt/ata/src/ata/execution/supervisor.py"],
        workspace=tmp_path / "workspace",
        artifacts=tmp_path / "artifacts",
        job_file=tmp_path / "job.json",
        env={"ATA_SANDBOX_TEST_ONLY": "1", "SECRET_KEY": "must-not-pass"},
    )
    assert argv[0] == "/usr/bin/bwrap"
    assert "--unshare-all" in argv
    assert "--die-with-parent" in argv
    assert "--new-session" in argv
    assert "--clearenv" in argv
    assert argv.index("--tmpfs", 0, argv.index("--bind")) < argv.index("--bind")
    assert str(tmp_path / "workspace") in argv
    assert str(tmp_path / "artifacts") in argv
    assert "/tmp/ata-job.json" in argv
    assert "SECRET_KEY" not in argv
    assert ["ATA_SANDBOX_TEST_ONLY", "1"] in [list(p) for p in itertools.pairwise(argv)]
