"""Test bootstrap: deterministic local auth token for in-process TestClient calls."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

TEST_TOKEN = "test-local-token"


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "no_auth_header: disable the default TestClient auth header")


@pytest.fixture(autouse=True)
def _local_auth_test_env(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    monkeypatch.setenv("ATA_API_TOKEN", TEST_TOKEN)
    if "no_auth_header" in request.keywords:
        return
    original_init = TestClient.__init__

    def _authenticated_init(self: TestClient, *args: object, **kwargs: object) -> None:
        headers = httpx.Headers(kwargs.pop("headers", None))
        headers.setdefault("X-ATA-Token", TEST_TOKEN)
        original_init(self, *args, headers=headers, **kwargs)

    monkeypatch.setattr(TestClient, "__init__", _authenticated_init)
