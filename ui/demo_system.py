"""The EC modules wired together for recording demo scenarios.

This is a stand-in for ``ec/controller.py`` (WP-6), which does not exist
yet. It performs only the wiring that ``ec/safety.py`` and
``docs/wp1-cab.md`` prescribe and holds no elevator logic of its own:

* every equipment signal reaches the safety monitor first, then the cabs,
  then the dispatcher (N-PERF-02 order, safety docstring);
* cabs, doors and the dispatcher are handed the recorded equipment, and
  cabs reach it only through ``monitor.guard`` (D-5);
* the recorder sits on both sides of the boundary, so the trace holds
  every command out and every signal in, with its simulated time.

When ``controller.py`` lands, :class:`DemoSystem` should build that
instead and keep its scenario helpers.

Scenario helpers (``board``, ``alight``, ``wait_until``) play the
passengers. They drive the simulator's test-control interface only, the
same F-INT-12 stand-in the tests use.
"""

from __future__ import annotations

from typing import Callable, Dict, Iterable, List, Optional, Sequence

from ec.access import AccessControl, compute_checksum
from ec.cab import Cab
from ec.clock import SimulationClock
from ec.config import Config
from ec.dispatcher import Dispatcher
from ec.recorder import Recorder
from ec.safety import SafetyMonitor
from ec.signals import Direction, DoorState, floor_label
from ec.simulator import EquipmentSimulator

#: Staff card used for resets in the scenarios (STAFF CREDENTIAL LIST).
STAFF_CARD = "5A1F0001"

#: Validity period wide enough for any simulated start date.
_VALID_FROM = "2020-01-01T00:00:00"
_VALID_UNTIL = "2040-01-01T00:00:00"


def resident(card: str, floors: Iterable[int]) -> dict:
    """One CREDENTIAL TABLE row (open question 9) for a resident card."""
    return {
        "id": card,
        "type": "RESIDENT",
        "status": "ACTIVE",
        "floors": [floor_label(f) for f in floors],
        "valid_from": _VALID_FROM,
        "valid_until": _VALID_UNTIL,
    }


class _Fanout:
    """Deliver each observer signal to several modules, in order."""

    def __init__(self, *observers: object) -> None:
        self._observers = observers

    def __getattr__(self, name: str) -> Callable[..., None]:
        if name.startswith("_"):
            raise AttributeError(name)

        def route(*args: object, **kwargs: object) -> None:
            for observer in self._observers:
                callback = getattr(observer, name, None)
                if callback is not None:
                    callback(*args, **kwargs)

        return route


class _DispatcherInput:
    """Landing buttons to the dispatcher (the observer passes ``at``)."""

    def __init__(self, dispatcher: Dispatcher) -> None:
        self._dispatcher = dispatcher

    def on_elevator_request_button(
        self, floor: int, direction: Direction, pressed: bool, at: float
    ) -> None:
        self._dispatcher.on_elevator_request_button(floor, direction, pressed)


class DemoSystem:
    """Simulator + safety + five cabs + dispatcher + access, recorded."""

    def __init__(
        self,
        start_floors: Dict[int, int],
        credentials: Sequence[dict] = (),
        config: Optional[Config] = None,
    ) -> None:
        self.config = config or Config.load({"STAFF_CREDENTIAL_LIST": (STAFF_CARD,)})
        self.clock = SimulationClock()
        self.recorder = Recorder(self.clock)
        self.start_floors = dict(start_floors)
        self.sim = EquipmentSimulator(
            self.clock, self.config, start_floors=self.start_floors, heartbeat=True
        )
        equipment = self.recorder.wrap_equipment(self.sim)

        self.cabs: Dict[int, Cab] = {}
        self.access = AccessControl(
            self.clock, equipment, self.config,
            show_message=lambda cab_id, text: self.cabs[cab_id].set_access_message(cab_id, text),
        )
        rows = list(credentials)
        self.access.load_table({"credentials": rows, "checksum": compute_checksum(rows)})

        self.dispatcher = Dispatcher(self.clock, equipment, self.config)
        self.safety = SafetyMonitor(
            self.clock, equipment, self.config,
            is_staff=self.access.is_staff,
            on_availability_change=self._availability_changed,
            cancel_floor_stops=lambda cab_id, reason: self.cabs[cab_id].cancel_floor_stops(cab_id, reason),
            open_doors_for_release=lambda cab_id: self.cabs[cab_id].doors.open_for_service(),
        )
        for cab_id in self.config.ALL_CAB_IDS:
            cab = Cab(cab_id, self.clock, equipment, self.config,
                      safety=self.safety, access_control=self.access)
            if cab_id in self.config.PASSENGER_CAB_IDS:
                cab.attach_dispatcher(self.dispatcher)
            self.cabs[cab_id] = cab

        self.sim.set_observer(self.recorder.wrap_observer(_Fanout(
            self.safety, *self.cabs.values(), _DispatcherInput(self.dispatcher),
        )))
        self.notes: List[dict] = []

    def _availability_changed(self, cab_id: int, available: bool) -> None:
        """Safety monitor verdict: record it for the viewer, tell the dispatcher.

        Availability is decided inside the EC and never crosses the
        boundary, so the trace would not show it. It is recorded as an
        ``EC`` entry, clearly apart from the IN and OUT entries.
        """
        self.recorder.record("EC", "availability", (cab_id, available), {})
        self.dispatcher.on_cab_state_changed(cab_id)

    # ------------------------------------------------------------------
    # time
    # ------------------------------------------------------------------

    @property
    def now(self) -> float:
        return self.clock.now

    def run(self, seconds: float) -> None:
        self.clock.advance(seconds)

    def wait_until(
        self, condition: Callable[[], bool], limit: float = 120.0, step: float = 0.25
    ) -> float:
        """Advance in small steps until ``condition`` holds; return the time.

        Raises ``TimeoutError`` so a scenario that stops working fails its
        test instead of recording a silent, empty demo.
        """
        deadline = self.clock.now + limit
        while not condition():
            if self.clock.now >= deadline:
                raise TimeoutError(f"condition not met within {limit} s")
            self.clock.advance(step)
        return self.clock.now

    def wait_doors_open(self, cab_id: int, floor: Optional[int] = None,
                        limit: float = 120.0) -> float:
        def ready() -> bool:
            status = self.sim.status(cab_id)
            return (status.door_state is DoorState.OPEN
                    and (floor is None or status.floor == floor))
        return self.wait_until(ready, limit)

    # ------------------------------------------------------------------
    # captions and passengers
    # ------------------------------------------------------------------

    def note(self, text: str, refs: str = "") -> None:
        """A caption for the viewer, stored in the trace as a NOTE entry."""
        self.recorder.record("NOTE", "caption", (text, refs), {})

    def call(self, floor: int, direction: Direction) -> None:
        self.sim.press_elevator_button(floor, direction)

    def assigned_cab(self, floor: int, direction: Direction) -> Optional[int]:
        request = self.dispatcher.request(floor, direction)
        return None if request is None else request.assigned_cab

    def board(self, cab_id: int, kg: float, destination: int,
              card: Optional[str] = None) -> None:
        """A passenger steps in, presents a card if needed, picks a floor."""
        self.sim.set_load(cab_id, self.sim.status(cab_id).load_kg + kg)
        if card is not None:
            self.sim.present_card(cab_id, card)
            self.clock.advance(0.5)
        self.sim.press_floor_button(cab_id, destination)

    def alight(self, cab_id: int, kg: float) -> None:
        self.sim.set_load(cab_id, max(0.0, self.sim.status(cab_id).load_kg - kg))
