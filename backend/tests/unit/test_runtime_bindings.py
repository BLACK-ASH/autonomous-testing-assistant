from __future__ import annotations

from pathlib import Path

import pytest

from ata.core.config.settings import Settings
from ata.execution.isolation import IsolationBlocked, verify_isolation
from ata.projects.adapters.contract import RuntimeBinding


def test_verify_isolation_rejects_unvalidated_runtime_binding_escape(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data", api_port=18113, dashboard_port=13113)
    bad = [RuntimeBinding(name="bad", host_path="/etc", sandbox_path="/tmp/escape", mode="ro")]
    with pytest.raises(IsolationBlocked, match="escapes allowed runtime root"):
        verify_isolation(settings, runtime_bindings=bad)  # type: ignore[arg-type]


def test_verify_isolation_rejects_missing_runtime_binding_host(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data", api_port=18114, dashboard_port=13114)
    bad = [RuntimeBinding(name="missing", host_path=str(tmp_path / "data" / "adapter-runtime" / "nope"), sandbox_path="/opt/ata/runtime/missing", mode="ro")]
    with pytest.raises(IsolationBlocked, match="host path is missing"):
        verify_isolation(settings, runtime_bindings=bad)  # type: ignore[arg-type]


def test_verify_isolation_mounts_valid_runtime_binding(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data", api_port=18115, dashboard_port=13115)
    host = tmp_path / "data" / "adapter-runtime" / "tool"
    host.mkdir(parents=True)
    (host / "probe.txt").write_text("ok", encoding="utf-8")
    probe = verify_isolation(
        settings,
        runtime_bindings=[RuntimeBinding(name="tool", host_path=str(host), sandbox_path="/opt/ata/runtime/tool", mode="ro")],
    )
    assert probe.verified is True
    assert probe.details["runtime_bindings"] == ["tool"]
