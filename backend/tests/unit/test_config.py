from __future__ import annotations

import pytest

from ata.core.config.settings import (
    DEFAULT_API_PORT,
    DEFAULT_DASHBOARD_PORT,
    SAHER_OCCUPIED_PORTS,
    Settings,
)


def test_defaults_are_local_and_safe():
    s = Settings()
    assert s.api_host == "127.0.0.1"
    assert s.api_port == DEFAULT_API_PORT
    assert s.dashboard_port == DEFAULT_DASHBOARD_PORT
    assert s.api_port not in SAHER_OCCUPIED_PORTS
    assert s.dashboard_port not in SAHER_OCCUPIED_PORTS
    assert s.enable_dev_log_emit is False


def test_rejects_saher_port():
    with pytest.raises(ValueError):
        Settings(api_port=3000)


def test_rejects_equal_ports():
    with pytest.raises(ValueError):
        Settings(api_port=9100, dashboard_port=9100)


def test_rejects_out_of_range():
    with pytest.raises(ValueError):
        Settings(api_port=70000)


def test_rejects_non_loopback_by_default():
    with pytest.raises(ValueError):
        Settings(api_host="0.0.0.0")


def test_allows_loopback_aliases_and_explicit_external_opt_in():
    Settings(api_host="localhost")
    Settings(api_host="::1")
    Settings(api_host="0.0.0.0", allow_external_bind=True)


def test_rejects_invalid_logging_config():
    with pytest.raises(ValueError):
        Settings(log_level="LOUD")
    with pytest.raises(ValueError):
        Settings(log_max_bytes=10)
    with pytest.raises(ValueError):
        Settings(log_backup_count=0)


def test_data_dirs(tmp_path):
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    assert (tmp_path / "data").exists()
    assert (tmp_path / "data" / "logs" / "system").exists()
    assert (tmp_path / "data" / "runs").exists()
    assert s.db_path.name == "ata.db"
