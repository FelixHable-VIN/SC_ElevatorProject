"""Floors travelled per cab, for wear balancing (N-WEAR-01 to N-WEAR-04).

The wear-balancing requirement is not part of the Group 1 SRS; it came to
us as a new non-functional requirement. Its wording, the IDs we gave it
and every interpretation we had to choose are in
``docs/nfr-wear-balancing.md`` and items 44 to 49 of
``docs/open-questions.md``.

This module **measures**; it decides nothing. The dispatcher reads the
counters and decides which cab serves a hall call (F-DSP-31, F-DSP-32).

* Every Floor Sensor report adds the floors moved since the previous
  report to that cab's counter, whatever the cab was doing: ordinary
  service, SERVICE mode, a fire recall or parking at Turn OFF all wear the
  machine the same way (question 46).
* The counters cover one wear period of ``WEAR_RESET_MONTHS`` calendar
  months (six by default) and then start again from zero (N-WEAR-04). The
  months are calendar months of the simulation clock; no real clock is
  read anywhere (CONTRIBUTING rule 1).
* At each month end, and at the end of the period, the counters and their
  spread go into the event log. That record is the evidence for N-WEAR-02
  and N-WEAR-03.
* A spread above the limit at that moment (2 % at a month end, 5 % at the
  period end) is recorded as ``WEAR_LIMIT_EXCEEDED``. The event log turns
  that record into a staff alert; this module sends nothing itself
  (question 49).
* With a ``path`` the counters survive a restart, as the event log does.

Period ends are noticed lazily, on the next floor report or query after
the boundary. Nothing is scheduled on the clock, so a test that runs the
clock to idle sees no extra events.
"""

from __future__ import annotations

import calendar
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, Iterable, Optional, Union

from .clock import SimulationClock
from .config import Config
from .signals import CabStatus

#: N-WEAR-02: the spread allowed at each month end of the wear period.
MONTH_END_LIMIT = 0.02
#: N-WEAR-03: the spread allowed at the end of the wear period.
PERIOD_END_LIMIT = 0.05


def relative_spread(distances: Iterable[float]) -> float:
    """(maximum − minimum) / maximum of ``distances`` (question 45).

    0.0 when nothing has been travelled yet, so a fresh period never looks
    unbalanced.
    """
    values = list(distances)
    if not values:
        return 0.0
    highest = max(values)
    if highest <= 0:
        return 0.0
    return (highest - min(values)) / highest


def add_months(moment: datetime, months: int) -> datetime:
    """The same day and time ``months`` calendar months later.

    A day that does not exist in the target month is moved to that month's
    last day: 31 January plus one month is 28 (or 29) February.
    """
    index = moment.month - 1 + months
    year, month = moment.year + index // 12, index % 12 + 1
    day = min(moment.day, calendar.monthrange(year, month)[1])
    return moment.replace(year=year, month=month, day=day)


class WearMeter:
    """Floors travelled by every cab in the current wear period."""

    def __init__(
        self,
        clock: SimulationClock,
        config: Optional[Config] = None,
        *,
        path: Optional[Union[str, Path]] = None,
        on_event: Optional[Callable[[str, str], None]] = None,
    ) -> None:
        self.clock = clock
        self.config = config or Config()
        self._path = Path(path) if path is not None else None
        self._on_event = on_event or (lambda kind, detail: None)

        self._floors: Dict[int, int] = {c: 0 for c in self.config.ALL_CAB_IDS}
        self._last_floor: Dict[int, Optional[int]] = {
            c: None for c in self.config.ALL_CAB_IDS}
        #: When the current wear period began.
        self.period_start: datetime = clock.now_datetime()
        self._months_recorded = 0

        if self._path is not None and self._path.exists():
            self._load()

    # ==================================================================
    # inputs (routed by the controller)
    # ==================================================================

    def on_status_tick(self, status: CabStatus) -> None:
        """Learn where a cab is before its first Floor Sensor report."""
        if (self._last_floor.get(status.cab_id) is None
                and status.floor is not None and status.floor_valid):
            self._last_floor[status.cab_id] = status.floor

    def on_floor_reached(self, cab_id: int, floor: int, at: float = 0.0) -> None:
        """N-WEAR-01: add the floors moved since the previous report."""
        if cab_id not in self._floors:
            return
        self._roll_over()
        last = self._last_floor[cab_id]
        self._last_floor[cab_id] = floor
        if last is None or last == floor:
            return
        self._floors[cab_id] += abs(floor - last)
        self._save()

    # ==================================================================
    # reading
    # ==================================================================

    def distance(self, cab_id: int) -> int:
        """Floors ``cab_id`` has travelled in the current period."""
        self._roll_over()
        return self._floors.get(cab_id, 0)

    def distances(self) -> Dict[int, int]:
        """Floors travelled in the current period, every cab."""
        self._roll_over()
        return dict(self._floors)

    def spread(self) -> float:
        """Relative spread over the passenger cabs only (question 44)."""
        self._roll_over()
        return self._passenger_spread()

    @property
    def period_end(self) -> datetime:
        return add_months(self.period_start, self.config.WEAR_RESET_MONTHS)

    # ==================================================================
    # month ends and the six-monthly reset (N-WEAR-02 to N-WEAR-04)
    # ==================================================================

    def _roll_over(self) -> None:
        now = self.clock.now_datetime()
        months = self.config.WEAR_RESET_MONTHS
        while True:
            upcoming = self._months_recorded + 1
            if upcoming < months and now >= add_months(self.period_start, upcoming):
                self._months_recorded = upcoming
                moment = f"month {upcoming} of {months}"
                self._on_event("WEAR_MONTH_END", f"{moment}: {self._describe()}")
                self._check_limit(moment, MONTH_END_LIMIT, "N-WEAR-02")
                self._save()
                continue
            end = self.period_end
            if now >= end:
                self._on_event(
                    "WEAR_COUNTERS_RESET",
                    f"period {self.period_start:%Y-%m-%d} to {end:%Y-%m-%d} "
                    f"ended: {self._describe()}")
                self._check_limit("end of the period", PERIOD_END_LIMIT, "N-WEAR-03")
                self._floors = {c: 0 for c in self._floors}
                self.period_start = end
                self._months_recorded = 0
                self._save()
                continue
            return

    def _check_limit(self, moment: str, limit: float, requirement: str) -> None:
        """Question 49: record a spread above ``limit``. Only measured here;
        the event log raises the staff alert."""
        if self._passenger_spread() > limit:
            self._on_event(
                "WEAR_LIMIT_EXCEEDED",
                f"{requirement}: wear period {self.period_start:%Y-%m-%d} to "
                f"{self.period_end:%Y-%m-%d}, {moment}: {self._describe()}, "
                f"above the {limit:.0%} limit")

    def _passenger_spread(self) -> float:
        return relative_spread(
            self._floors.get(c, 0) for c in self.config.PASSENGER_CAB_IDS)

    def _describe(self) -> str:
        counts = ", ".join(f"cab {c} {self._floors.get(c, 0)}"
                           for c in self.config.PASSENGER_CAB_IDS)
        return f"{counts} floors; spread {self._passenger_spread():.2%}"

    # ==================================================================
    # storage
    # ==================================================================

    def _save(self) -> None:
        if self._path is None:
            return
        state = {
            "period_start": self.period_start.isoformat(),
            "months_recorded": self._months_recorded,
            "floors": {str(c): n for c, n in self._floors.items()},
        }
        temporary = self._path.with_name(self._path.name + ".tmp")
        temporary.write_text(json.dumps(state), encoding="utf-8")
        os.replace(temporary, self._path)

    def _load(self) -> None:
        """Restore the counters. An unreadable file starts a new period and
        is reported, never silently ignored."""
        assert self._path is not None
        try:
            state = json.loads(self._path.read_text(encoding="utf-8"))
            period_start = datetime.fromisoformat(state["period_start"])
            months_recorded = int(state["months_recorded"])
            floors = {int(c): int(n) for c, n in state["floors"].items()}
            if any(n < 0 for n in floors.values()) or months_recorded < 0:
                raise ValueError("negative counter")
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            self._on_event("WEAR_COUNTERS_UNREADABLE",
                           f"{self._path.name}: {error}; a new period starts now")
            return
        self.period_start = period_start
        self._months_recorded = months_recorded
        for cab_id, count in floors.items():
            if cab_id in self._floors:
                self._floors[cab_id] = count
