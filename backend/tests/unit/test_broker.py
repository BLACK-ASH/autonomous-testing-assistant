from __future__ import annotations

import asyncio

from ata.core.logging.broker import LogBroker, sse_format


def test_sse_format_redacts_not_needed_but_serializes():
    out = sse_format({"message": "ok"}, event_name="log")
    assert out.startswith("event: log\n")
    assert "data:" in out


def test_slow_client_drops_oldest():
    async def run():
        broker = LogBroker(queue_size=1)
        q = await broker.subscribe()
        await broker.publish({"n": 1})
        await broker.publish({"n": 2})
        got = await asyncio.wait_for(q.get(), timeout=1)
        assert got["n"] == 2
        await broker.unsubscribe(q)

    asyncio.run(run())
