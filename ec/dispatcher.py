"""Group dispatching — SRS 3.2.1 and 3.2.2, without rush hour.

Implements F-DSP-01 to F-DSP-15 and F-DSP-23 to F-DSP-25, the
reassignment part of F-FLT-03, and DEC-02 (the goods cab is outside group
dispatching). Rush-hour operation (F-DSP-16 to F-DSP-22, 26, 29, 30) and
cancellation by holding the button (F-DSP-28) are not implemented.

Wear balancing (our F-DSP-31 and F-DSP-32, for the new requirement
N-WEAR-02/03, ``docs/nfr-wear-balancing.md``) sits on top of policy rules
1 to 3 as a hierarchy:

* **Always:** when several cabs are at the same distance, the one that
  has travelled least in the current wear period wins. The idle cab
  (F-DSP-05) and then the lowest cab ID (F-DSP-06) decide only between
  equal counters (F-DSP-31).
* **Only while the counters of the passenger cabs in service are too far
  apart:** the least-travelled eligible cab at most ``WEAR_DETOUR_LIMIT``
  floors farther than the nearest wins (F-DSP-32). The mode switches on
  at ``WEAR_BALANCE_TRIGGER`` and off at ``WEAR_BALANCE_RELEASE``. A cab
  out of service is left out of that decision (question 49).

Eligibility (rule 1) is never relaxed for wear, and wear never leaves a
request waiting while an eligible cab exists. ``WEAR_BALANCING_ENABLED =
False`` restores rules 1 to 3 exactly.

Three design choices worth knowing:

1. **The dispatcher decides, the cab drives.** It hands a hall call to a
   cab (:meth:`DispatchCab.assign_hall_call`) and takes it back on
   reassignment; it never issues a movement or door command. F-CAB-11 (b)
   makes the cab stop for the hall calls it holds.

2. **Cab selection is a pure function.** :func:`select_cab` takes cab
   snapshots (:class:`CabView`) and returns a cab ID, so the worked
   examples of 3.2.2.5 are table tests and the rule can be read side by
   side with policy rules 1 to 3 of 3.2.2.2.

3. **Everything happens in the instant of the event.** A press is assigned,
   and a lost cab's requests are reassigned, in the same simulated instant
   as the signal that caused it. That is how F-DSP-25 (1 s, 2 s) is met;
   the recorder trace is the evidence.

Points where the SRS is silent or ambiguous are items 21 to 26 of
``docs/open-questions.md``; each one names the test that verifies it.
"""

from __future__ import annotations

import itertools
from contextlib import contextmanager
from dataclasses import dataclass
from typing import (
    Callable,
    Dict,
    Iterable,
    Iterator,
    List,
    Mapping,
    Optional,
    Protocol,
    Sequence,
    Tuple,
)

from .clock import SimulationClock
from .config import Config
from .equipment import ElevatorEquipment
from .signals import Direction, floor_distance, floor_label
from .wear import relative_spread

#: (floor, direction) of one Elevator Request.
HallCall = Tuple[int, Direction]


# ======================================================================
# what the dispatcher needs to know about a cab
# ======================================================================

@dataclass(frozen=True)
class CabView:
    """One cab as the dispatcher sees it. Provided by ``ec/cab.py``.

    ``floor`` is the last floor reported by the Floor Sensor (F-CAB-17).
    ``direction`` is the current direction of travel, NONE when stopped
    without a direction. ``idle`` means stopped with an empty Pending Queue
    (open question 21). ``in_service`` is False whenever the cab is
    Unavailable (Table 5): not in AUTO, faulted, in an emergency, without
    power. ``next_stoppable_floor`` is the nearest floor in the direction
    of travel at which the cab can still stop, i.e. whose slowdown point
    has not been passed (F-CAB-13, F-CAB-18); None for a stopped cab.
    """

    cab_id: int
    floor: Optional[int]
    direction: Direction
    idle: bool
    in_service: bool
    load_kg: float
    next_stoppable_floor: Optional[int] = None


class DispatchCab(Protocol):
    """The interface a cab offers the dispatcher (agreed with WP-1)."""

    cab_id: int

    def view(self) -> CabView:
        """Current snapshot of the cab."""

    def assign_hall_call(self, floor: int, direction: Direction) -> None:
        """Stop at ``floor`` to serve ``direction`` (F-CAB-11 (b))."""

    def cancel_hall_call(self, floor: int, direction: Direction) -> None:
        """Drop a hall call given earlier (F-DSP-14 reassignment)."""


@dataclass
class ElevatorRequest:
    """An Active Elevator Request (3.2.1). Carries no destination."""

    floor: int
    direction: Direction
    press_time: float                 # first press; never modified (F-DSP-15)
    seq: int                          # arrival order for equal press times
    assigned_cab: Optional[int] = None
    assigned_at: Optional[float] = None
    unavailable_reported: bool = False

    @property
    def call(self) -> HallCall:
        return (self.floor, self.direction)

    def __str__(self) -> str:  # pragma: no cover - debugging aid
        who = "unassigned" if self.assigned_cab is None else f"cab {self.assigned_cab}"
        return f"{floor_label(self.floor)} {self.direction.value} ({who})"


# ======================================================================
# cab selection — policy rules 1 to 3 of 3.2.2.2, as pure functions
# ======================================================================

def _motion(
    view: CabView, assigned: Sequence[HallCall]
) -> Tuple[bool, Direction, int]:
    """(idle, travel direction, first floor still reachable) of a cab.

    A cab that reports idle but already holds hall calls is not idle
    (open questions 21 and 24): it is about to travel towards its first
    pickup.
    """
    floor = view.floor
    assert floor is not None
    if view.idle and not assigned:
        return True, Direction.NONE, floor
    if view.idle:
        pickup_floor, pickup_direction = assigned[0]
        if pickup_floor == floor:
            travel = pickup_direction
        else:
            travel = Direction.UP if pickup_floor > floor else Direction.DOWN
        return False, travel, floor
    reach = floor if view.next_stoppable_floor is None else view.next_stoppable_floor
    return False, view.direction, reach


def ineligibility(
    view: CabView,
    floor: int,
    direction: Direction,
    full_threshold: float,
    assigned: Sequence[HallCall] = (),
) -> Optional[str]:
    """Why ``view`` may not take the request, or None if it is eligible.

    F-DSP-02 without the rush-hour clauses (open question 4), F-DSP-08,
    F-DSP-09 and F-DSP-12. ``assigned`` are the hall calls the cab already
    holds.
    """
    if not view.in_service:
        return "Unavailable"
    if view.floor is None:
        return "position unknown"
    if view.load_kg >= full_threshold:
        return "Full"                                       # F-DSP-12
    if any(d is not direction for _, d in assigned):
        return "committed to the other direction"           # question 23
    idle, travel, reach = _motion(view, assigned)
    if idle:
        return None                                         # F-DSP-10
    if travel is not direction:
        return "travelling the other way"                   # F-DSP-08
    if (floor - reach) * direction.step < 0:
        return "floor behind the cab or no longer reachable"  # F-DSP-09
    return None


def select_cab(
    floor: int,
    direction: Direction,
    views: Iterable[CabView],
    full_threshold: float,
    assignments: Optional[Mapping[int, Sequence[HallCall]]] = None,
    *,
    travelled: Optional[Mapping[int, int]] = None,
    detour_limit: Optional[int] = None,
) -> Optional[int]:
    """The cab for a request at ``floor`` going ``direction``, or None.

    Nearest eligible cab in floors (F-DSP-04); ties go to the cab that has
    travelled least (F-DSP-31), then to an idle cab (F-DSP-05), then to the
    lowest cab ID, the DEFAULT REQUEST ELEVATOR (F-DSP-06). F-DSP-05 and
    F-DSP-06 therefore decide only between equal counters.

    ``travelled`` maps a cab ID to the floors it has travelled in the
    current wear period; without it every cab counts as equal and the rule
    is exactly F-DSP-04 to F-DSP-06. ``detour_limit`` is given only while
    wear balancing is active (F-DSP-32): the least-travelled eligible cab
    at most ``detour_limit`` floors farther than the nearest is chosen,
    and distance, idle and cab ID break ties between equal counters.
    """
    assignments = assignments or {}
    travelled = travelled or {}
    candidates: List[Tuple[int, int, int, int]] = []
    for view in views:
        assigned = assignments.get(view.cab_id, ())
        if ineligibility(view, floor, direction, full_threshold, assigned):
            continue
        idle, _, _ = _motion(view, assigned)
        candidates.append((
            floor_distance(view.floor, floor),
            travelled.get(view.cab_id, 0),
            0 if idle else 1,
            view.cab_id,
        ))
    if not candidates:
        return None
    if detour_limit is None:
        return min(candidates)[3]                   # F-DSP-04, -31, -05, -06
    nearest = min(distance for distance, _, _, _ in candidates)
    within = [c for c in candidates if c[0] <= nearest + detour_limit]
    return min(within, key=lambda c: (c[1], c[0], c[2], c[3]))[3]   # F-DSP-32


# ======================================================================
# the dispatcher
# ======================================================================

class Dispatcher:
    """Assigns every Elevator Request to exactly one passenger cab."""

    def __init__(
        self,
        clock: SimulationClock,
        equipment: ElevatorEquipment,
        config: Optional[Config] = None,
        on_event: Optional[Callable[[str, str], None]] = None,
        travelled: Optional[Callable[[], Mapping[int, int]]] = None,
    ) -> None:
        self.clock = clock
        self.equipment = equipment
        self.config = config or Config()
        # Stage 8 wires the event log here.
        self._on_event = on_event or (lambda kind, detail: None)
        #: Floors travelled per cab in the current wear period, read from
        #: ``ec/wear.py`` (N-WEAR-01). None: no wear balancing.
        self._travelled = travelled
        #: True while the passenger cabs' counters are too far apart
        #: (F-DSP-32).
        self.wear_balancing = False

        self._cabs: Dict[int, DispatchCab] = {}
        self._requests: Dict[HallCall, ElevatorRequest] = {}
        self._seq = itertools.count()
        self._evaluating = False
        self._evaluate_again = False
        self._held = 0
        self._held_pending = False
        #: Why ordinary service is paused (fire, Turn OFF), or None.
        self.suspended: Optional[str] = None

    # ==================================================================
    # wiring
    # ==================================================================

    def register_cab(self, cab: DispatchCab) -> None:
        """Make a cab known. The goods cab may be registered but is never
        considered (DEC-02)."""
        self._cabs[cab.cab_id] = cab

    # ==================================================================
    # suspending ordinary service (F-FIR-01, F-FIR-02, F-SYS-04, F-SYS-05)
    # ==================================================================

    def suspend(self, reason: str) -> None:
        """Stop accepting and assigning Elevator Requests.

        New presses are rejected — no lamp, no request (F-FIR-01,
        F-SYS-04). Existing requests stay until :meth:`cancel_all`.
        """
        if self.suspended is None:
            self._on_event("DISPATCH_SUSPENDED", reason)
        self.suspended = reason

    def resume(self, reason: str) -> None:
        """Accept and assign Elevator Requests again."""
        if self.suspended is None:
            return
        self.suspended = None
        self._on_event("DISPATCH_RESUMED", reason)
        self.evaluate()

    def cancel_all(self, reason: str) -> int:
        """Cancel every Active Request; none is reported as served.

        Lamps and assigned-cab indicators go off and each assigned cab
        gives the hall call back (F-FIR-02, F-SYS-05). Returns how many
        requests were cancelled. Cancelled requests are never restored
        (F-SYS-07, F-PWR-07).
        """
        cancelled = self.active_requests()
        for request in cancelled:
            del self._requests[request.call]
            self.equipment.set_elevator_request_lamp(
                request.floor, request.direction, False)
            self.equipment.set_assigned_cab_indicator(
                request.floor, request.direction, None)
            if request.assigned_cab is not None:
                self._cabs[request.assigned_cab].cancel_hall_call(
                    request.floor, request.direction)
            self._on_event("REQUEST_CANCELLED",
                           f"{self._describe(request)} ({reason})")
        return len(cancelled)

    # ==================================================================
    # inputs
    # ==================================================================

    def on_elevator_request_button(
        self, floor: int, direction: Direction, pressed: bool = True
    ) -> Optional[ElevatorRequest]:
        """UP/DOWN pressed at a landing (F-INT-01).

        Returns the Active Request the press belongs to, or None when the
        press is ignored. A release is ignored: cancelling by holding the
        button (F-DSP-28) is not implemented.
        """
        if not pressed:
            return None
        if not self._valid_call(floor, direction):
            return None                                     # F-DSP-23
        if self.suspended is not None:
            self._on_event(                                 # F-FIR-01, F-SYS-04
                "REQUEST_REJECTED",
                f"{direction.value} at {floor_label(floor)}: {self.suspended}")
            return None

        existing = self._requests.get((floor, direction))
        if existing is not None:
            return existing                                 # F-DSP-15

        request = ElevatorRequest(
            floor=floor,
            direction=direction,
            press_time=self.clock.now,
            seq=next(self._seq),
        )
        self._requests[request.call] = request
        self.equipment.set_elevator_request_lamp(floor, direction, True)  # q22
        self._on_event("REQUEST_ACCEPTED", self._describe(request))
        self.evaluate()
        return request

    def on_cab_state_changed(self, cab_id: int) -> None:
        """The cab's state changed in any way (open question 25).

        If the cab became Unavailable or Full, its unserved requests are
        reassigned with their original press time (F-DSP-14, F-FLT-03).
        Then every unassigned request is re-evaluated (3.2.2.2 rule 5).
        """
        cab = self._cabs.get(cab_id)
        if cab is not None and cab_id in self.config.PASSENGER_CAB_IDS:
            view = cab.view()
            lost = not view.in_service
            full = view.load_kg >= self.config.FULL_LOAD_THRESHOLD
            if lost or full:
                reason = "Unavailable" if lost else "Full"
                for request in self.assigned_requests(cab_id):
                    # Taking one call away tells the cab, which reports back
                    # here and may already have taken the rest away.
                    if request.assigned_cab == cab_id:
                        self._unassign(request, reason)
        self.evaluate()

    def on_request_served(self, cab_id: int, floor: int, direction: Direction) -> bool:
        """The cab's doors begin opening at ``floor`` to serve ``direction``.

        Ends the Active Request (F-DSP-15): lamp off, indicator cleared.
        Only the assigned cab can serve a request (F-DSP-07); a call from
        any other cab is ignored and returns False.
        """
        request = self._requests.get((floor, direction))
        if request is None or request.assigned_cab != cab_id:
            return False
        del self._requests[request.call]
        self.equipment.set_elevator_request_lamp(floor, direction, False)
        self.equipment.set_assigned_cab_indicator(floor, direction, None)
        self._on_event(
            "REQUEST_SERVED",
            f"{self._describe(request)} served by cab {cab_id}, waited "
            f"{self.clock.now - request.press_time:.1f} s",
        )
        return True

    # ==================================================================
    # questions the cab asks
    # ==================================================================

    def should_stop_for(self, cab_id: int, floor: int, direction: Direction) -> bool:
        """Only the assigned cab stops for a request (F-DSP-07)."""
        request = self._requests.get((floor, direction))
        return request is not None and request.assigned_cab == cab_id

    # ==================================================================
    # reading the request list
    # ==================================================================

    def request(self, floor: int, direction: Direction) -> Optional[ElevatorRequest]:
        return self._requests.get((floor, direction))

    def active_requests(self) -> List[ElevatorRequest]:
        """All Active Requests, oldest press first."""
        return sorted(self._requests.values(), key=lambda r: (r.press_time, r.seq))

    def unassigned_requests(self) -> List[ElevatorRequest]:
        return [r for r in self.active_requests() if r.assigned_cab is None]

    def assigned_requests(self, cab_id: int) -> List[ElevatorRequest]:
        return [r for r in self.active_requests() if r.assigned_cab == cab_id]

    # ==================================================================
    # evaluation — 3.2.2.2 rules 1 to 5
    # ==================================================================

    @contextmanager
    def holding_evaluation(self) -> Iterator[None]:
        """Decide on the whole picture after one building-wide input.

        An input that reaches every cab (main power restored, the system
        key, the fire alarm, a building reset) is delivered to the cabs
        one after another, and each reports its state change at once.
        Evaluating on the first report would give a waiting request to
        whichever cab heard first rather than the nearest (F-DSP-04, open
        question 43). Inside this block requests are still taken from a
        lost cab immediately (F-DSP-14); only choosing a new cab waits
        until the block ends, in the same simulated instant. Nests.
        """
        self._held += 1
        try:
            yield
        finally:
            self._held -= 1
            if self._held == 0 and self._held_pending:
                self._held_pending = False
                self.evaluate()

    def evaluate(self) -> None:
        """Try to assign every unassigned request, oldest press first.

        Re-entrant: a cab that reports a state change while receiving a
        hall call triggers one more pass instead of a nested one.
        """
        if self.suspended is not None:
            return                                          # F-FIR-01
        if self._held:
            self._held_pending = True                       # q43
            return
        if self._evaluating:
            self._evaluate_again = True
            return
        self._evaluating = True
        try:
            while True:
                self._evaluate_again = False
                self._evaluate_once()
                if not self._evaluate_again:
                    break
        finally:
            self._evaluating = False

    def _evaluate_once(self) -> None:
        for request in self.unassigned_requests():          # F-DSP-03
            if request.assigned_cab is not None:
                continue            # assigned by a nested state change
            views = self._passenger_views()
            travelled = self._wear_picture(views)
            cab_id = select_cab(
                request.floor,
                request.direction,
                views,
                self.config.FULL_LOAD_THRESHOLD,
                self._assignments(),
                travelled=travelled,
                detour_limit=(self.config.WEAR_DETOUR_LIMIT
                              if self.wear_balancing else None),
            )
            if cab_id is None:
                if not request.unavailable_reported:        # F-DSP-13, q26
                    request.unavailable_reported = True
                    self._on_event(
                        "SERVICE_UNAVAILABLE",
                        f"{self._describe(request)}: no eligible cab",
                    )
                continue
            self._assign(request, cab_id)

    def _assign(self, request: ElevatorRequest, cab_id: int) -> None:
        """F-DSP-01, F-DSP-24."""
        request.assigned_cab = cab_id
        request.assigned_at = self.clock.now
        request.unavailable_reported = False
        self.equipment.set_assigned_cab_indicator(
            request.floor, request.direction, cab_id
        )
        self._on_event(
            "REQUEST_ASSIGNED", f"{self._describe(request)} to cab {cab_id}"
        )
        self._cabs[cab_id].assign_hall_call(request.floor, request.direction)

    def _unassign(self, request: ElevatorRequest, reason: str) -> None:
        """F-DSP-14: back to unassigned, original press time kept."""
        cab_id = request.assigned_cab
        assert cab_id is not None
        request.assigned_cab = None
        request.assigned_at = None
        self.equipment.set_assigned_cab_indicator(
            request.floor, request.direction, None
        )
        self._on_event(
            "REQUEST_REASSIGNMENT",
            f"{self._describe(request)} taken from cab {cab_id} ({reason})",
        )
        self._cabs[cab_id].cancel_hall_call(request.floor, request.direction)

    # ==================================================================
    # helpers
    # ==================================================================

    def _valid_call(self, floor: int, direction: Direction) -> bool:
        """F-DSP-23: no UP at the top floor, no DOWN at the bottom floor."""
        if not self.config.BOTTOM_FLOOR <= floor <= self.config.TOP_FLOOR:
            return False
        if direction is Direction.UP:
            return floor < self.config.TOP_FLOOR
        if direction is Direction.DOWN:
            return floor > self.config.BOTTOM_FLOOR
        return False

    def _wear_picture(self, views: List[CabView]) -> Optional[Dict[int, int]]:
        """Floors travelled per passenger cab, and the balancing mode.

        F-DSP-32: balancing switches on when the relative spread reaches
        WEAR_BALANCE_TRIGGER and off when it falls to WEAR_BALANCE_RELEASE.
        Both are below the 2 % limit, so the correction starts before the
        limit is reached, and the gap between them stops the mode from
        flapping. Before the busiest cab has travelled WEAR_MIN_FLOORS a
        single trip moves the percentage by tens of points, so balancing
        stays off (question 48).

        Question 49: the mode is decided from the passenger cabs in service
        only, the same ``in_service`` flag eligibility uses (F-DSP-02,
        F-DSP-12). A cab that stands still for days would otherwise keep the
        spread above the trigger, and balancing would never switch off.
        With fewer than two cabs in service there is nothing to balance.
        The counters returned are those of every passenger cab: F-DSP-31
        and F-DSP-32 rank by the real ones, so a returning cab is caught up
        within WEAR_DETOUR_LIMIT.
        """
        if self._travelled is None or not self.config.WEAR_BALANCING_ENABLED:
            return None
        counters = self._travelled()
        travelled = {c: counters.get(c, 0) for c in self.config.PASSENGER_CAB_IDS}
        in_service = {v.cab_id: travelled[v.cab_id] for v in views
                      if v.in_service and v.cab_id in travelled}
        spread = relative_spread(in_service.values())
        if (len(in_service) < 2
                or max(in_service.values()) < self.config.WEAR_MIN_FLOORS):
            balancing = False
        elif self.wear_balancing:
            balancing = spread > self.config.WEAR_BALANCE_RELEASE
        else:
            balancing = spread >= self.config.WEAR_BALANCE_TRIGGER
        if balancing != self.wear_balancing:
            self.wear_balancing = balancing
            counts = ", ".join(f"cab {c} {n}" for c, n in in_service.items())
            left_out = [f"cab {c}" for c in travelled if c not in in_service]
            note = f"; not in service: {', '.join(left_out)}" if left_out else ""
            self._on_event(
                "WEAR_BALANCING_ON" if balancing else "WEAR_BALANCING_OFF",
                f"spread {spread:.2%} over the cabs in service "
                f"({counts or 'none'} floors){note}",
            )
        return travelled

    def _passenger_views(self) -> List[CabView]:
        """Snapshots of the passenger cabs only (DEC-02)."""
        return [
            self._cabs[cab_id].view()
            for cab_id in self.config.PASSENGER_CAB_IDS
            if cab_id in self._cabs
        ]

    def _assignments(self) -> Dict[int, List[HallCall]]:
        """Hall calls each cab holds, oldest press first."""
        result: Dict[int, List[HallCall]] = {}
        for request in self.active_requests():
            if request.assigned_cab is not None:
                result.setdefault(request.assigned_cab, []).append(request.call)
        return result

    @staticmethod
    def _describe(request: ElevatorRequest) -> str:
        return f"{request.direction.value} at {floor_label(request.floor)}"
