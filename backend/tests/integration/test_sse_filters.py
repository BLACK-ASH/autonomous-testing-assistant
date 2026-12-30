"""Phase 6: server-side SSE filtering, validation, and subscriber cleanup."""

from __future__ import annotations

import json
import queue
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from ata.api.app import create_app
from ata.core.logging.logger import reset_logging


def _client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("ATA_DATA_DIR", str(tmp_path / "data"))
    reset_logging()
    return TestClient(create_app())


def _start_stream(
    client: TestClient, url: str
) -> tuple[queue.Queue[tuple[str, Any]], threading.Thread, list[Any]]:
    lines: queue.Queue[tuple[str, Any]] = queue.Queue()
    responses: list[Any] = []

    def _read() -> None:
        try:
            with client.stream("GET", url) as resp:
                responses.append(resp)
                lines.put(("status", resp.status_code))
                for line in resp.iter_lines():
                    if line:
                        lines.put(("line", line))
        except Exception as e:  # noqa: BLE001 - surface stream failures to the test
            lines.put(("error", repr(e)))

    thread = threading.Thread(target=_read, daemon=True)
    thread.start()
    return lines, thread, responses


def _wait_for(lines: queue.Queue[tuple[str, Any]], predicate, timeout: float = 3.0) -> tuple[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        kind, value = lines.get(timeout=max(0.01, deadline - time.monotonic()))
        if kind == "error":
            raise AssertionError(f"stream failed: {value}")
        if predicate(kind, value):
            return kind, value
    raise AssertionError("timed out waiting for stream data")


def _publish(client: TestClient, events: list[dict[str, Any]]) -> None:
    broker = client.app.state.log_broker  # type: ignore[attr-defined]
    for event in events:
        client.portal.call(broker.publish, event)  # type: ignore[attr-defined]


def _log_data(lines: queue.Queue[tuple[str, Any]], timeout: float = 3.0) -> dict[str, Any]:
    kind, line = _wait_for(lines, lambda k, v: k == "line" and v.startswith("data: ") and '"event":"connected"' not in v, timeout)
    return json.loads(line[len("data: "):])


@pytest.mark.parametrize(
    "query,expected_message",
    [
        ("?severity=ERROR", "want"),
        ("?component=api", "want"),
        ("?project_id=prj_a", "want"),
        ("?execution_id=exe_a", "want"),
        ("?correlation_id=cor_a", "want"),
        ("?test_id=tst_a", "want"),
        ("?severity=ERROR&component=api&project_id=prj_a&execution_id=exe_a&correlation_id=cor_a&test_id=tst_a", "want"),
    ],
)
def test_sse_filters_suppress_non_matching_events(query: str, expected_message: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    base = {
        "severity": "ERROR",
        "component": "api",
        "project_id": "prj_a",
        "execution_id": "exe_a",
        "correlation_id": "cor_a",
        "test_id": "tst_a",
        "message": "want",
    }
    noise = [
        {
            "severity": "INFO",
            "component": "runner",
            "project_id": "prj_b",
            "execution_id": "exe_b",
            "correlation_id": "cor_b",
            "test_id": "tst_b",
            "message": "wrong all",
        },
        {
            "severity": "DEBUG",
            "component": "runner",
            "project_id": None,
            "execution_id": None,
            "correlation_id": None,
            "test_id": None,
            "message": "missing ids",
        },
    ]
    with _client(tmp_path, monkeypatch) as client:
        lines, _, _ = _start_stream(client, f"/api/logs/stream{query}")
        assert _wait_for(lines, lambda k, v: k == "status" and v == 200)[1] == 200
        assert _wait_for(lines, lambda k, v: k == "line" and v.startswith("event: system"))[1].startswith("event: system")
        _publish(client, noise + [base])
        got = _log_data(lines)
        assert got["message"] == expected_message


def test_sse_rejects_invalid_filter_values(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    with _client(tmp_path, monkeypatch) as client:
        for query in (
            "?severity=BOGUS",
            "?component=bad/../path",
            "?project_id=prj_a;DROP",
            "?execution_id=" + "x" * 200,
        ):
            assert client.get(f"/api/logs/stream{query}").status_code == 400, query


def test_sse_subscriber_cleanup_and_reconnect(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import ata.api.routes.logs as logs_routes

    monkeypatch.setattr(logs_routes, "_HEARTBEAT_SECONDS", 0.2)
    with _client(tmp_path, monkeypatch) as client:
        broker = client.app.state.log_broker  # type: ignore[attr-defined]
        assert client.portal.call(broker.subscriber_count) == 0  # type: ignore[attr-defined]
        for i in range(2):
            lines, thread, responses = _start_stream(client, "/api/logs/stream?severity=INFO")
            assert _wait_for(lines, lambda k, v: k == "line" and v.startswith("event: system"))[1]
            assert _wait_for(lines, lambda k, v: k == "line" and v == ": keepalive")[1] == ": keepalive"
            _publish(client, [{"severity": "INFO", "message": f"tick-{i}"}])
            assert _log_data(lines)["message"] == f"tick-{i}"
            responses[0].close()
            thread.join(timeout=3)
            assert not thread.is_alive()
            deadline = time.monotonic() + 3
            while client.portal.call(broker.subscriber_count) > 0 and time.monotonic() < deadline:  # type: ignore[attr-defined]
                time.sleep(0.05)
            assert client.portal.call(broker.subscriber_count) == 0  # type: ignore[attr-defined]
