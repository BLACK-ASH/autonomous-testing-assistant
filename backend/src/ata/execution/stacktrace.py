"""Normalized stack-trace frame parsing (Node/Chrome/Playwright/Python)."""

from __future__ import annotations

import re
from typing import Any

from ata.core.logging.redaction import redact_multiline

# "    at getUser (/workspace/server/routes/users.js:42:15)" or browser "http://127.0.0.1:PORT/app.js:3:9"
_CHROME_NAMED_RE = re.compile(
    r"^\s*at\s+(?P<func>[^\s(]+(?:\s+\[as\s+[^\]]+\])?)\s+\((?P<file>.+?):(?P<line>\d+)(?::(?P<col>\d+))?\)\s*$"
)
# "    at async /workspace/server/app.js:18:5" or "    at /app/index.js:3:9"
_CHROME_FILE_RE = re.compile(
    r"^\s*at\s+(?:(?P<func>async|new\s+\w+)\s+)?(?P<file>.+?):(?P<line>\d+)(?::(?P<col>\d+))?\s*$"
)
# '  File "/workspace/server/handler.py", line 77, in handle'
_PYTHON_RE = re.compile(
    r'^\s*File\s+"(?P<file>[^"]+)",\s+line\s+(?P<line>\d+)(?:,\s+in\s+(?P<func>[^\s]+))?\s*$'
)


def parse_stack_trace(text: str, *, max_frames: int = 50) -> list[dict[str, Any]]:
    """Return normalized frames; input is redacted before parsing."""
    safe = redact_multiline(text or "")
    frames: list[dict[str, Any]] = []
    for line in safe.splitlines():
        if len(frames) >= max_frames:
            break
        frame: dict[str, Any] | None = None
        for pattern in (_CHROME_NAMED_RE, _CHROME_FILE_RE, _PYTHON_RE):
            m = pattern.match(line)
            if m:
                g = m.groupdict()
                frame = {
                    "file": g["file"],
                    "line": int(g["line"]),
                    "column": int(g["col"]) if g.get("col") else None,
                    "function": g.get("func") or None,
                    "raw": line.strip(),
                }
                break
        if frame:
            frames.append(frame)
    return frames
