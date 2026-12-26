"""Heartbeats on event streams, and what happens when the client disconnects."""
import asyncio
import time

import pytest

from verdikt.api import sse


@pytest.fixture(autouse=True)
def fast_heartbeat(monkeypatch):
    monkeypatch.setattr(sse, "HEARTBEAT_SECONDS", 0.05)


async def _collect(response) -> list[str]:
    return [chunk async for chunk in response.body_iterator]


def test_heartbeats_while_a_step_is_slow():
    def events():
        yield "a"
        time.sleep(0.2)
        yield "b"

    chunks = asyncio.run(_collect(sse.sse_response(events())))
    assert chunks.count(sse.HEARTBEAT) >= 2
    assert [c for c in chunks if c != sse.HEARTBEAT] == ["a", "b"]


def test_errors_are_passed_on():
    def events():
        yield "a"
        raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        asyncio.run(_collect(sse.sse_response(events())))


def test_disconnect_waits_for_the_running_step_then_stops():
    log = []

    def events():
        try:
            yield "a"
            time.sleep(0.3)
            log.append("step finished")
            yield "b"
            log.append("must not get here")
        finally:
            log.append("closed")

    async def run():
        sent = asyncio.Event()

        async def receive():
            await sent.wait()
            await asyncio.sleep(0.1)
            return {"type": "http.disconnect"}

        async def send(_message):
            sent.set()

        await sse.sse_response(events())({"type": "http", "asgi": {"spec_version": "2.3"}}, receive, send)
        # The request's DB session is closed right after this
        assert log == ["step finished", "closed"]

    asyncio.run(run())


@pytest.mark.parametrize("module", ["works", "batch_ingest", "pipeline", "profile"])
def test_routers_use_the_shared_response(module):
    from importlib import import_module
    from pathlib import Path

    source = Path(import_module(f"verdikt.api.routers.{module}").__file__).read_text()
    assert "text/event-stream" not in source
