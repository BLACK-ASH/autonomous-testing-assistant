from __future__ import annotations

import json

import pytest

from ata.core.logging.logger import configure_logging, get_logger, reset_logging


def test_structlog_writes_redacted_json(tmp_path):
    log_dir = tmp_path / "logs"
    reset_logging()
    configure_logging(log_dir=log_dir, level="INFO")
    log = get_logger("test", log_scope="system")
    log.info("hello", password="supersecret", project_id="p1")

    log_file = log_dir / "app.jsonl"
    assert log_file.exists()
    line = log_file.read_text().strip().splitlines()[-1]
    record = json.loads(line)
    assert record["event"] == "hello"
    assert record["component"] == "test"
    assert record["log_scope"] == "system"
    assert record["project_id"] == "p1"
    assert record["password"] == "[REDACTED]"
    assert "supersecret" not in log_file.read_text()


def test_exception_is_redacted(tmp_path):
    log_dir = tmp_path / "logs"
    reset_logging()
    configure_logging(log_dir=log_dir, level="INFO")
    log = get_logger("test")
    try:
        raise RuntimeError("Bearer topsecret token=abc123 password=hunter2")
    except RuntimeError:
        log.exception("boom")

    content = (log_dir / "app.jsonl").read_text()
    assert "boom" in content
    assert "topsecret" not in content
    assert "abc123" not in content
    assert "hunter2" not in content
    assert "[REDACTED]" in content


def test_invalid_logging_config_rejected(tmp_path):
    reset_logging()
    with pytest.raises((TypeError, ValueError)):
        configure_logging(log_dir=tmp_path / "logs", level="LOUD")
    with pytest.raises(ValueError):
        configure_logging(log_dir=tmp_path / "logs", max_bytes=10)
    with pytest.raises(ValueError):
        configure_logging(log_dir=tmp_path / "logs", backup_count=0)
