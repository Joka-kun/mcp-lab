"""Bounded at-least-once event retention shared by executor adapters."""
from __future__ import annotations

import threading
import time
from collections import deque

from .protocol import EventCursorExpired, ExecutorEvent, OutputLimitExceeded, canonical_json, event_to_wire


class EventBuffer:
    """Retain unacknowledged events and apply backpressure instead of dropping.

    A caller acknowledges all events through ``after_sequence`` on its next
    read, after its durable store commit has completed.
    """

    def __init__(self, max_pending_bytes: int) -> None:
        if type(max_pending_bytes) is not int or max_pending_bytes <= 0:
            raise ValueError("max_pending_bytes must be a positive integer")
        self._max_pending_bytes = max_pending_bytes
        self._events: deque[tuple[ExecutorEvent, int]] = deque()
        self._pending_bytes = 0
        self._last_sequence = 0
        self._acknowledged_sequence = 0
        self._condition = threading.Condition()
        self._closed = False

    @property
    def last_sequence(self) -> int:
        with self._condition:
            return self._last_sequence

    @property
    def acknowledged_sequence(self) -> int:
        with self._condition:
            return self._acknowledged_sequence

    def append(self, event: ExecutorEvent, *, timeout: float | None = None) -> None:
        size = len(canonical_json(event_to_wire(event)).encode("utf-8"))
        if size > self._max_pending_bytes:
            raise OutputLimitExceeded("one event exceeds the pending-event byte budget")
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._condition:
            if event.sequence != self._last_sequence + 1:
                raise ValueError("event sequence must be contiguous")
            while self._pending_bytes + size > self._max_pending_bytes:
                if self._closed:
                    raise RuntimeError("event buffer is closed")
                if deadline is None:
                    self._condition.wait()
                else:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise OutputLimitExceeded("pending-event backpressure timed out")
                    self._condition.wait(remaining)
            if self._closed:
                raise RuntimeError("event buffer is closed")
            self._events.append((event, size))
            self._pending_bytes += size
            self._last_sequence = event.sequence
            self._condition.notify_all()

    def page(self, after_sequence: int, limit: int = 100) -> tuple[tuple[ExecutorEvent, ...], int, bool]:
        if type(after_sequence) is not int or after_sequence < 0:
            raise ValueError("after_sequence must be a non-negative integer")
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("event page limit must be between 1 and 1000")
        with self._condition:
            if after_sequence > self._last_sequence:
                raise ValueError("after_sequence is ahead of the latest produced event")
            if after_sequence < self._acknowledged_sequence:
                earliest = self._events[0][0].sequence if self._events else self._last_sequence + 1
                raise EventCursorExpired(earliest)
            if after_sequence > self._acknowledged_sequence:
                self._acknowledged_sequence = after_sequence
                while self._events and self._events[0][0].sequence <= after_sequence:
                    _, size = self._events.popleft()
                    self._pending_bytes -= size
                self._condition.notify_all()
            selected = tuple(event for event, _ in self._events if event.sequence > after_sequence)[:limit]
            next_sequence = selected[-1].sequence if selected else after_sequence
            has_more = any(event.sequence > next_sequence for event, _ in self._events)
            return selected, next_sequence, has_more

    def wait_for_sequence(self, sequence: int, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        with self._condition:
            while self._last_sequence < sequence and not self._closed:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
            return self._last_sequence >= sequence

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._condition.notify_all()
