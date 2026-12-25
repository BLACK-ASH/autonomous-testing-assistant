"""Phase 4 Settings interface: defaults, validation, safe persistence, security invariants."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ata.core.config.settings import (
    DEFAULT_API_PORT,
    DEFAULT_DASHBOARD_PORT,
    SAHER_OCCUPIED_PORTS,
    Settings,
    load_settings,
    public_settings,
    save_settings,
    validate_settings_patch,
)


def test_phase4_defaults_are_safe():
    s = Settings()
    assert s.redaction_extra_keys == []
    assert s.retention_enabled is True
    assert 1 <= s.retention_days <= 3650
    assert 1 <= s.retention_max_runs <= 10000
    assert s.max_concurrent_executions == 2
    assert s.default_execution_timeout_s <= s.max_execution_timeout_s
    assert s.max_inline_tests == 20
    assert s.api_port == DEFAULT_API_PORT
    assert s.dashboard_port == DEFAULT_DASHBOARD_PORT
    assert SAHER_OCCUPIED_PORTS <= set(Settings(blocked_ports=frozenset()).blocked_ports)


@pytest.mark.parametrize(
    "patch",
    [
        {"api_port": 3000},
        {"dashboard_port": 8001},
        {"api_port": 0},
        {"api_port": 70000},
        {"api_port": 9100, "dashboard_port": 9100},
        {"api_host": "0.0.0.0"},
        {"retention_days": 0},
        {"retention_days": 99999},
        {"retention_max_runs": 0},
        {"max_concurrent_executions": 0},
        {"max_concurrent_executions": 100},
        {"default_execution_timeout_s": 2},
        {"default_execution_timeout_s": 900},
        {"max_inline_tests": 0},
        {"max_test_timeout_s": 1000},
        {"redaction_extra_keys": ["../etc/passwd"]},
        {"redaction_extra_keys": ["token"]},  # cannot weaken built-ins, but this is allowed as extra; validated below
    ],
)
def test_invalid_settings_rejected(patch):
    if "redaction_extra_keys" in patch and patch["redaction_extra_keys"] == ["token"]:
        Settings(**patch)  # redundant extra key is accepted, no weakening
        return
    with pytest.raises(ValueError):
        Settings(**patch)


def test_settings_patch_rejects_security_weakening():
    base = Settings()
    for patch in [
        {"allow_external_bind": True},
        {"blocked_ports": []},
        {"api_host": "0.0.0.0"},
        {"enable_dev_log_emit": True},
        {"data_dir": "/tmp/other"},
        {"unknown_key": 1},
        {"api_port": 3000},
        {"retention_enabled": False},
    ]:
        with pytest.raises(ValueError):
            validate_settings_patch(base, patch)


def test_settings_patch_accepts_valid_updates_and_persists(tmp_path: Path):
    base = Settings(data_dir=tmp_path / "data")
    updated = validate_settings_patch(
        base,
        {
            "api_port": 8200,
            "dashboard_port": 3200,
            "retention_days": 14,
            "retention_max_runs": 25,
            "max_concurrent_executions": 3,
            "default_execution_timeout_s": 60,
            "max_execution_timeout_s": 300,
            "max_inline_tests": 10,
            "redaction_extra_keys": ["INTERNAL_CODE", "tenant_pin"],
        },
    )
    assert updated.api_port == 8200
    assert updated.redaction_extra_keys == ["internal_code", "tenant_pin"]
    assert SAHER_OCCUPIED_PORTS <= set(updated.blocked_ports)
    save_settings(updated)
    raw = json.loads((tmp_path / "data" / "settings.json").read_text())
    assert raw["api_port"] == 8200
    assert "allow_external_bind" not in raw
    assert "blocked_ports" not in raw
    loaded = load_settings(tmp_path / "data")
    assert loaded.api_port == 8200
    assert loaded.redaction_extra_keys == ["internal_code", "tenant_pin"]
    assert loaded.api_host == "127.0.0.1"


def test_env_overrides_persisted_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    base = Settings(data_dir=tmp_path / "data")
    save_settings(validate_settings_patch(base, {"api_port": 8200}))
    monkeypatch.setenv("ATA_API_PORT", "8300")
    assert load_settings(tmp_path / "data").api_port == 8300


def test_public_settings_expose_no_secrets():
    data = public_settings(Settings())
    assert data["api_host"] == "127.0.0.1"
    assert set(SAHER_OCCUPIED_PORTS) <= set(data["blocked_ports"])
    assert data["security"]["loopback_only"] is True
    assert data["security"]["builtin_redaction_always_on"] is True
    assert "allow_external_bind" not in data
    assert "data_dir" not in data
