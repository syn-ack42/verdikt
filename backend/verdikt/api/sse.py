"""Server-sent event responses that stay alive while the server is busy."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Generator

import anyio
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

# Proxies cut connections that stay silent, nginx after 60 s by default
HEARTBEAT_SECONDS = 15.0
HEARTBEAT = ": heartbeat\n\n"  # an SSE comment, which clients ignore


async def _generator_with_heartbeat(events: Generator[str, None, None]) -> AsyncIterator[str]:
    step: asyncio.Future | None = None
    try:
        while True:
            step = asyncio.ensure_future(run_in_threadpool(next, events, None))
            while not (await asyncio.wait({step}, timeout=HEARTBEAT_SECONDS))[0]:
                yield HEARTBEAT
            event = step.result()
            if event is None:
                return
            yield event
    finally:
        # A running step can't be interrupted and still uses the request's DB session,
        # so wait for it before the request is cleaned up
        with anyio.CancelScope(shield=True):
            if step is not None and not step.done():
                await asyncio.wait({step})
            await run_in_threadpool(events.close)


async def queue_with_heartbeat(queue: asyncio.Queue) -> AsyncIterator[dict | None]:
    """Yield queued items, and None whenever nothing arrived for a while."""
    while True:
        try:
            item = await asyncio.wait_for(queue.get(), HEARTBEAT_SECONDS)
        except TimeoutError:
            item = None
        yield item


def sse_response(events: Generator[str, None, None] | AsyncIterator[str]) -> StreamingResponse:
    """Stream events. Sync generators run in a thread and get heartbeats while they work."""
    return StreamingResponse(
        _generator_with_heartbeat(events) if isinstance(events, Generator) else events,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},  # nginx must pass events on at once
    )
