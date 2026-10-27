"""Simulation clock and deterministic event queue.

Rule for the whole project: no module outside this one may call
``time.time()``, ``time.sleep()`` or ``datetime.now()``. Every timing
decision goes through :class:`SimulationClock`.

Why: the SRS asks for 60-minute runs (Table 3.7), rush-hour windows
06:00-08:00 (3.2.2.3) and response-time proofs in the 0.2 s range
(N-PERF-01). With a simulated clock a 60-minute run takes well under a
second and always produces the same result.

Determinism: events due at the same simulated time run in order of
``priority`` (lower first), then in insertion order. Two runs of the same
scenario therefore produce byte-identical traces.
"""

from __future__ import annotations

import heapq
import itertools
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable, List, Optional

# Priority bands for events due at the same simulated instant.
# Mirrors the input-processing order required by N-PERF-02.
PRIORITY_SAFETY = 0       # movement-inhibiting conditions, emergency stop
PRIORITY_FIRE = 10        # fire alarm
PRIORITY_POWER = 20       # power events
PRIORITY_STAFF = 30       # staff key commands
PRIORITY_EQUIPMENT = 50   # sensor / equipment feedback
PRIORITY_PASSENGER = 70   # passenger requests
PRIORITY_NORMAL = 100     # everything else (timers)


@dataclass(order=True)
class _ScheduledEvent:
    due: float
    priority: int
    seq: int
    callback: Callable[[], None] = field(compare=False)
    label: str = field(compare=False, default="")
    cancelled: bool = field(compare=False, default=False)


class EventHandle:
    """Reference to a scheduled event, so it can be cancelled."""

    __slots__ = ("_event",)

    def __init__(self, event: _ScheduledEvent) -> None:
        self._event = event

    def cancel(self) -> None:
        self._event.cancelled = True

    @property
    def cancelled(self) -> bool:
        return self._event.cancelled

    @property
    def due(self) -> float:
        return self._event.due

    @property
    def label(self) -> str:
        return self._event.label

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        state = "cancelled" if self._event.cancelled else "pending"
        return f"<EventHandle {self._event.label!r} due={self._event.due:.3f} {state}>"


class SimulationClock:
    """Virtual clock driven by :meth:`advance`.

    ``now`` is elapsed simulated seconds since the start of the run.
    ``now_datetime`` maps that onto a wall-clock date/time, which the
    rush-hour windows, credential validity periods and event timestamps
    need later.
    """

    #: Default start: Monday 2026-01-05, 05:30 — half an hour before the
    #: morning RUSH HOUR WINDOW, so rush-hour tests can step into it.
    DEFAULT_START = datetime(2026, 1, 5, 5, 30, 0)

    def __init__(self, start: Optional[datetime] = None) -> None:
        self._now: float = 0.0
        self._start: datetime = start or self.DEFAULT_START
        self._queue: List[_ScheduledEvent] = []
        self._counter = itertools.count()
        self._processed: int = 0

    # ----- reading time -------------------------------------------------

    @property
    def now(self) -> float:
        """Elapsed simulated seconds since the start of the run."""
        return self._now

    @property
    def start_datetime(self) -> datetime:
        return self._start

    def now_datetime(self) -> datetime:
        """Current simulated wall-clock date and time (DEC-26)."""
        return self._start + timedelta(seconds=self._now)

    @property
    def pending(self) -> int:
        """Number of events still queued (cancelled ones included)."""
        return len(self._queue)

    @property
    def processed(self) -> int:
        """Number of callbacks executed so far."""
        return self._processed

    # ----- scheduling ---------------------------------------------------

    def at(
        self,
        delay: float,
        callback: Callable[[], None],
        label: str = "",
        priority: int = PRIORITY_NORMAL,
    ) -> EventHandle:
        """Run ``callback`` after ``delay`` simulated seconds.

        ``delay`` of 0.0 means "at the current instant, after the callback
        that scheduled it".
        """
        if delay < 0:
            raise ValueError("delay must not be negative")
        event = _ScheduledEvent(
            due=self._now + delay,
            priority=priority,
            seq=next(self._counter),
            callback=callback,
            label=label,
        )
        heapq.heappush(self._queue, event)
        return EventHandle(event)

    def every(
        self,
        interval: float,
        callback: Callable[[], None],
        label: str = "",
        priority: int = PRIORITY_NORMAL,
    ) -> EventHandle:
        """Run ``callback`` repeatedly every ``interval`` seconds.

        Cancelling the returned handle stops the repetition.
        """
        if interval <= 0:
            raise ValueError("interval must be positive")

        marker = _ScheduledEvent(
            due=self._now, priority=priority, seq=next(self._counter),
            callback=lambda: None, label=label,
        )
        handle = EventHandle(marker)

        def tick() -> None:
            if marker.cancelled:
                return
            callback()
            if not marker.cancelled:
                self.at(interval, tick, label=label, priority=priority)

        self.at(interval, tick, label=label, priority=priority)
        return handle

    # ----- advancing time -----------------------------------------------

    def advance(self, seconds: float) -> int:
        """Advance the clock by ``seconds`` and run everything due.

        Returns the number of callbacks executed.
        """
        if seconds < 0:
            raise ValueError("cannot advance backwards")
        return self.run_until(self._now + seconds)

    def run_until(self, target: float) -> int:
        """Advance the clock to absolute simulated time ``target``."""
        if target < self._now:
            raise ValueError("cannot run backwards")
        executed = 0
        while self._queue and self._queue[0].due <= target:
            event = heapq.heappop(self._queue)
            if event.cancelled:
                continue
            self._now = event.due
            event.callback()
            executed += 1
            self._processed += 1
        self._now = target
        return executed

    def run_to_idle(self, limit: float = 24 * 3600) -> int:
        """Run until the queue is empty or ``limit`` seconds have passed."""
        executed = 0
        deadline = self._now + limit
        while self._queue and self._queue[0].due <= deadline:
            event = heapq.heappop(self._queue)
            if event.cancelled:
                continue
            self._now = event.due
            event.callback()
            executed += 1
            self._processed += 1
        return executed
