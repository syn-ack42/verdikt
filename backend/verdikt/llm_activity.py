"""In-memory per-user ring buffer of LLM call events. Thread-safe."""
from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, asdict
from datetime import datetime, timezone


@dataclass
class LLMCallEvent:
    id: str
    timestamp: str
    context: str
    provider: str
    model: str
    prompt: str
    image_count: int
    response: str | None      # None while in-flight
    prompt_tokens: int
    completion_tokens: int
    duration_ms: int | None   # None while in-flight
    error: str | None


class LLMActivityBus:
    def __init__(self, max_per_user: int = 200) -> None:
        self._max = max_per_user
        self._events: dict[str, dict[str, LLMCallEvent]] = {}
        self._order: dict[str, list[str]] = {}
        self._lock = threading.Lock()

    def start(
        self,
        user_id: str,
        context: str,
        provider: str,
        model: str,
        prompt: str,
        image_count: int = 0,
    ) -> str:
        event_id = str(uuid.uuid4())
        event = LLMCallEvent(
            id=event_id,
            timestamp=datetime.now(timezone.utc).isoformat(),
            context=context,
            provider=provider,
            model=model,
            prompt=prompt,
            image_count=image_count,
            response=None,
            prompt_tokens=0,
            completion_tokens=0,
            duration_ms=None,
            error=None,
        )
        with self._lock:
            if user_id not in self._events:
                self._events[user_id] = {}
                self._order[user_id] = []
            self._events[user_id][event_id] = event
            order = self._order[user_id]
            order.append(event_id)
            while len(order) > self._max:
                oldest = order.pop(0)
                self._events[user_id].pop(oldest, None)
        return event_id

    def complete(
        self,
        user_id: str,
        event_id: str,
        response: str,
        prompt_tokens: int,
        completion_tokens: int,
        duration_ms: int,
    ) -> None:
        with self._lock:
            ev = self._events.get(user_id, {}).get(event_id)
            if ev is None:
                return
            ev.response = response
            ev.prompt_tokens = prompt_tokens
            ev.completion_tokens = completion_tokens
            ev.duration_ms = duration_ms

    def error(self, user_id: str, event_id: str, error: str, duration_ms: int) -> None:
        with self._lock:
            ev = self._events.get(user_id, {}).get(event_id)
            if ev is None:
                return
            ev.error = error
            ev.duration_ms = duration_ms

    def get_events(self, user_id: str) -> list[LLMCallEvent]:
        with self._lock:
            order = list(self._order.get(user_id, []))
            events = self._events.get(user_id, {})
            return [events[eid] for eid in order if eid in events]

    def clear(self, user_id: str) -> None:
        with self._lock:
            self._events.pop(user_id, None)
            self._order.pop(user_id, None)


bus = LLMActivityBus()
