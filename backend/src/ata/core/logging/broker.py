"""In-process log event broker for SSE live streaming."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

from .redaction import redact_event_dict

_MAX_SUBSCRIBERS = 100


class LogBroker:
    def __init__(
        self,
        *,
        queue_size: int = 256,
        max_subscribers: int = _MAX_SUBSCRIBERS,
        extra_redaction_keys: tuple[str, ...] = (),
    ) -> None:
        self._queue_size = max(1, queue_size)
        self._max_subscribers = max(1, max_subscribers)
        self._extra_redaction_keys = tuple(extra_redaction_keys)
        self._subscribers: set[asyncio.Queue[dict[str, Any] | None]] = set()
        self._lock = asyncio.Lock()

    def apply_extra_redaction_keys(self, keys: tuple[str, ...]) -> None:
        self._extra_redaction_keys = tuple(keys)

    async def subscribe(self) -> asyncio.Queue[dict[str, Any] | None]:
        q: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=self._queue_size)
        async with self._lock:
            if len(self._subscribers) >= self._max_subscribers:
                raise RuntimeError("too many log subscribers")
            self._subscribers.add(q)
        return q

    async def unsubscribe(self, q: asyncio.Queue[dict[str, Any] | None]) -> None:
        async with self._lock:
            self._subscribers.discard(q)

    async def publish(self, event: dict[str, Any]) -> None:
        safe = redact_event_dict(dict(event), self._extra_redaction_keys)
        async with self._lock:
            subscribers = list(self._subscribers)
        for q in subscribers:
            if q.full():
                # Drop oldest event to bound memory; keep newest.
                try:
                    _ = q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(safe)
            except asyncio.QueueFull:
                # Queue is still full (e.g. concurrent puts); drop event for this slow client.
                continue

    async def stream(self) -> AsyncIterator[dict[str, Any]]:
        q = await self.subscribe()
        try:
            while True:
                item = await q.get()
                if item is None:
                    break
                yield item
        except asyncio.CancelledError:
            return
        finally:
            await self.unsubscribe(q)

    async def subscriber_count(self) -> int:
        async with self._lock:
            return len(self._subscribers)


def sse_format(event: dict[str, Any], *, event_name: str = "log") -> str:
    payload = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event_name}\ndata: {payload}\n\n"
