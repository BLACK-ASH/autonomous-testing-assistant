from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient

from ata.api.app import create_app
from ata.core.logging.broker import LogBroker
from ata.core.logging.logger import reset_logging


def _make_client(tmp_path, monkeypatch, *, enable_emit: bool):
    monkeypatch.setenv("ATA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ATA_API_PORT", "18100")
    monkeypatch.setenv("ATA_DASHBOARD_PORT", "13100")
    monkeypatch.setenv("ATA_ENABLE_DEV_LOG_EMIT", "true" if enable_emit else "false")
    reset_logging()
    return TestClient(create_app())


def test_health_and_emit_disabled_by_default(tmp_path, monkeypatch):
    with _make_client(tmp_path, monkeypatch, enable_emit=False) as client:
        r = client.get("/api/health")
        assert r.status_code == 200
        assert r.json()["status"] == "ok"

        r = client.post("/api/logs/emit", json={"message": "test"})
        assert r.status_code == 404


def test_emit_redacts_and_validates_size(tmp_path, monkeypatch):
    with _make_client(tmp_path, monkeypatch, enable_emit=True) as client:
        r = client.post(
            "/api/logs/emit",
            json={
                "message": "test event",
                "component": "integration",
                "severity": "INFO",
                "correlation_id": "c1",
                "payload": {"password": "nope", "note": "ok"},
            },
        )
        assert r.status_code == 200
        assert r.json()["ok"] is True

        big = {"blob": "x" * 20000}
        r = client.post("/api/logs/emit", json={"message": "big", "payload": big})
        assert r.status_code == 413

    log_file = tmp_path / "data" / "logs" / "system" / "app.jsonl"
    content = log_file.read_text()
    assert "test event" in content
    assert "nope" not in content
    assert "[REDACTED]" in content


def test_emit_rejects_bad_shape(tmp_path, monkeypatch):
    with _make_client(tmp_path, monkeypatch, enable_emit=True) as client:
        r = client.post("/api/logs/emit", json={"message": "x", "severity": "NOPE"})
        assert r.status_code == 422
        r = client.post("/api/logs/emit", json={"message": "x", "extra": 1})
        assert r.status_code == 422


def test_sse_stream_connects(tmp_path, monkeypatch):
    with _make_client(tmp_path, monkeypatch, enable_emit=False) as client, client.stream("GET", "/api/logs/stream") as r:
        assert r.status_code == 200
        first = b""
        for chunk in r.iter_bytes():
            first += chunk
            if b"log stream connected" in first:
                break
        assert b"event: system" in first
        assert b"log stream connected" in first


def test_broker_multiple_subscribers_and_cleanup():
    async def run():
        broker = LogBroker(queue_size=10)
        q1 = await broker.subscribe()
        q2 = await broker.subscribe()
        assert await broker.subscriber_count() == 2
        await broker.publish({"message": "hello", "password": "secret"})
        e1 = await asyncio.wait_for(q1.get(), timeout=1)
        e2 = await asyncio.wait_for(q2.get(), timeout=1)
        assert e1["message"] == "hello"
        assert e2["message"] == "hello"
        assert e1["password"] == "[REDACTED]"
        await broker.unsubscribe(q1)
        await broker.unsubscribe(q2)
        assert await broker.subscriber_count() == 0

    asyncio.run(run())
