"""Redaction: NEVER expose secrets/tokens/env values. Key names may be recorded elsewhere."""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

REDACTED = "[REDACTED]"

# Key-name patterns (case-insensitive). Values for matching keys are scrubbed.
SECRET_KEY_RE = re.compile(
    r"("
    r"secret|token|password|passwd|pwd|api[_-]?key|private[_-]?key|access[_-]?key|"
    r"auth|cookie|session|credential|bearer|client[_-]?secret|refresh[_-]?token|"
    r"id[_-]?token|jwt|signature"
    r")",
    re.IGNORECASE,
)

_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
_BEARER_RE = re.compile(r"\bBearer\s+[A-Za-z0-9\-._~+/]+=*\b", re.IGNORECASE)
_KV_SECRET_RE = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|client[_-]?secret|"
    r"refresh[_-]?token|id[_-]?token)\b(\\?[\"']?\s*[:=]\s*\\?[\"']?)([^\s,;\"'\\}]+)"
)
_URL_RE = re.compile(r"[a-z][a-z0-9+.-]*://[^\s\"'<>]+", re.IGNORECASE)
_SECRET_QUERY_KEYS = {
    "token",
    "access_token",
    "refresh_token",
    "id_token",
    "api_key",
    "apikey",
    "key",
    "secret",
    "client_secret",
    "password",
    "signature",
    "sig",
    "auth",
    "authorization",
    "code",
}
_SENSITIVE_HEADER_KEYS = {
    "authorization",
    "cookie",
    "set-cookie",
    "x-api-key",
    "proxy-authorization",
}


def _looks_sensitive_query_key(key: str) -> bool:
    k = key.lower()
    return k in _SECRET_QUERY_KEYS or bool(SECRET_KEY_RE.search(k))


def _redact_query_string(value: str) -> str:
    try:
        parts = parse_qsl(value, keep_blank_values=True, strict_parsing=False)
    except ValueError:
        return value
    if not parts:
        return value
    changed = False
    out: list[tuple[str, str]] = []
    for k, v in parts:
        if _looks_sensitive_query_key(k):
            out.append((k, REDACTED))
            changed = True
        else:
            out.append((k, v))
    return urlencode(out, doseq=True) if changed else value


def _redact_url(value: str) -> str:
    try:
        split = urlsplit(value)
    except ValueError:
        return value
    if not split.scheme or not split.netloc:
        return value
    netloc = split.netloc
    userinfo, _, hostpart = netloc.rpartition("@")
    if userinfo:
        user, sep, _pwd = userinfo.partition(":")
        netloc = f"{user}:{REDACTED}@{hostpart}" if sep else f"{REDACTED}@{hostpart}"
    query = _redact_query_string(split.query) if split.query else split.query
    return urlunsplit((split.scheme, netloc, split.path, query, split.fragment))


def _looks_like_query_string(value: str) -> bool:
    # Only redact bare query strings (e.g. "?token=a&b=1" or "token=a&b=1"), not normal prose.
    v = value.lstrip("?")
    if "=" not in v or " " in v or "://" in v:
        return False
    parts = v.split("&")
    return all("=" in p for p in parts if p)


def _redact_string(value: str) -> str:
    out = value
    if "://" in out:
        out = _URL_RE.sub(lambda m: _redact_url(m.group(0)), out)
    if _looks_like_query_string(out):
        redacted_q = _redact_query_string(out.lstrip("?"))
        out = ("?" + redacted_q) if out.startswith("?") else redacted_q
    out = _BEARER_RE.sub(f"Bearer {REDACTED}", out)
    out = _JWT_RE.sub(REDACTED, out)
    # Iterated so nested/adjacent JSON-encoded secrets (e.g. escaped quotes) are all caught.
    for _ in range(3):
        new = _KV_SECRET_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", out)
        if new == out:
            break
        out = new
    return out


@lru_cache(maxsize=32)
def _extra_kv_re(extra_keys: tuple[str, ...]) -> re.Pattern[str] | None:
    if not extra_keys:
        return None
    alts = "|".join(re.escape(k) for k in sorted(extra_keys))
    return re.compile(
        rf"(?i)\b({alts})\b(\\?[\"']?\s*[:=]\s*\\?[\"']?)([^\s,;\"'\\}}]+)"
    )


def is_secret_key(key: str, extra_keys: tuple[str, ...] | list[str] | None = None) -> bool:
    k = key.lower()
    if bool(SECRET_KEY_RE.search(k)) or k in _SENSITIVE_HEADER_KEYS:
        return True
    return bool(extra_keys) and any(e in k for e in extra_keys)


def redact_value(
    key: str | None,
    value: Any,
    _seen: set[int] | None = None,
    extra_keys: tuple[str, ...] | list[str] | None = None,
) -> Any:
    extras = tuple(extra_keys or ())
    if key and is_secret_key(key, extras):
        return REDACTED
    if isinstance(value, str):
        out = _redact_string(value)
        pattern = _extra_kv_re(extras)
        if pattern is not None:
            out = pattern.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", out)
        return out
    if isinstance(value, (bytes, bytearray)):
        return REDACTED if (key and is_secret_key(key, extras)) else f"<bytes:{len(value)}>"
    if isinstance(value, dict):
        seen = _seen or set()
        oid = id(value)
        if oid in seen:
            return "<circular>"
        seen.add(oid)
        # HAR-style entries store a key name in a sibling "name" field; treat the
        # paired "value" as keyed by that name so secrets cannot pass through.
        name = value.get("name") or value.get("key")
        name_is_secret = isinstance(name, str) and is_secret_key(name, extras)
        return {
            str(k): REDACTED
            if (name_is_secret and str(k) == "value")
            else redact_value(str(k), v, set(seen), extras)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple, set)):
        seen = _seen or set()
        oid = id(value)
        if oid in seen:
            return "<circular>"
        seen.add(oid)
        redacted = [redact_value(None, v, set(seen), extras) for v in value]
        if isinstance(value, tuple):
            return tuple(redacted)
        if isinstance(value, set):
            return redacted
        return redacted
    if isinstance(value, BaseException):
        return _redact_string("".join(traceback_format_exception(value)))
    return value


def traceback_format_exception(exc: BaseException) -> list[str]:
    import traceback

    return traceback.format_exception(type(exc), exc, exc.__traceback__)


def redact_event_dict(
    event: dict[str, Any],
    extra_keys: tuple[str, ...] | list[str] | None = None,
) -> dict[str, Any]:
    """Return a new dict with secret values redacted."""
    extras = tuple(extra_keys or ())
    return {str(k): redact_value(str(k), v, set(), extras) for k, v in event.items()}


def redact_text(text: str, extra_keys: tuple[str, ...] | list[str] | None = None) -> str:
    """Redact a plain text blob (stack traces, exception strings)."""
    out = _redact_string(text)
    pattern = _extra_kv_re(tuple(extra_keys or ()))
    return pattern.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", out) if pattern else out


def redact_multiline(text: str, extra_keys: tuple[str, ...] | list[str] | None = None) -> str:
    """Redact line by line so multi-line logs are not mistaken for one query string."""
    return "\n".join(redact_text(line, extra_keys) for line in text.splitlines())
