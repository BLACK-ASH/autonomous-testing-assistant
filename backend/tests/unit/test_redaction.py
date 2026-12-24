from __future__ import annotations

from ata.core.logging.redaction import (
    REDACTED,
    is_secret_key,
    redact_event_dict,
    redact_text,
    redact_value,
)


def test_redacts_secret_keys():
    assert is_secret_key("password")
    assert is_secret_key("API_TOKEN")
    assert is_secret_key("client_secret")
    assert not is_secret_key("project_name")


def test_redacts_secret_value_by_key():
    event = {"password": "hunter2", "token": "abc", "username": "ashif"}
    out = redact_event_dict(event)
    assert out["password"] == REDACTED
    assert out["token"] == REDACTED
    assert out["username"] == "ashif"


def test_redacts_authorization_cookie_headers():
    event = {"headers": {"Authorization": "Bearer real-secret", "Cookie": "a=b", "set-cookie": "sid=x", "x-api-key": "k", "content-type": "json"}}
    out = redact_event_dict(event)
    assert out["headers"]["Authorization"] == REDACTED
    assert out["headers"]["Cookie"] == REDACTED
    assert out["headers"]["set-cookie"] == REDACTED
    assert out["headers"]["x-api-key"] == REDACTED
    assert out["headers"]["content-type"] == "json"


def test_redacts_bearer_jwt_and_kv_patterns():
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.signaturepayload"
    text = f"Authorization: Bearer abc.def token=abc123 api_key:xyz password=hunter2 jwt={jwt}"
    out = redact_text(text)
    assert "abc.def" not in out
    assert "abc123" not in out
    assert "xyz" not in out
    assert "hunter2" not in out
    assert jwt not in out
    assert REDACTED in out


def test_redacts_url_credentials_and_query_secrets():
    url = "https://user:superpass@example.com/path?access_token=abc&ok=1&password=pw"
    out = redact_text(url)
    assert "superpass" not in out
    assert "access_token=abc" not in out
    assert "password=pw" not in out
    assert "ok=1" in out
    assert "user:[REDACTED]@" in out


def test_redacts_nested_structures_and_tuples():
    event = {
        "payload": {"nested": {"api_key": "x", "safe": "y"}},
        "list": [{"password": "p"}, ("token", "abc")],
    }
    out = redact_event_dict(event)
    assert out["payload"]["nested"]["api_key"] == REDACTED
    assert out["payload"]["nested"]["safe"] == "y"
    assert out["list"][0]["password"] == REDACTED
    # secret marker present; string token value also redacted by pattern where possible
    assert out["list"][1][0] == "token"


def test_redacts_exception_text():
    err = ValueError("db password=hunter2 token=abc")
    out = redact_value("error", err)
    assert isinstance(out, str)
    assert "hunter2" not in out
    assert "abc" not in out
