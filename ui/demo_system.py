"""The whole EC, recorded, with helpers that play passengers and staff.

:class:`DemoSystem` builds exactly what the tests build: one
:class:`ec.controller.ElevatorController` attached to one
:class:`ec.simulator.EquipmentSimulator`. It adds only observation:

* the recorder sits on both sides of the boundary, so the trace holds
  every command out (``OUT``) and every signal in (``IN``) with its
  simulated time;
* every record the controller writes to its event log is mirrored into
  the trace as an ``EC`` entry. Decisions taken inside the EC (a cab left
  service, a mode change was rejected, a fire recall started) never cross
  the boundary, and without this the viewer could not show them.

The scripted scenarios (``ui/scenarios.py``) and the live console
(``ui/live.py``) both drive a ``DemoSystem``. They reach the EC only
through the simulator's test-control interface, the F-INT-12 stand-in the
tests use, so nothing here can do what a passenger or staff member could
not.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import weakref
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence

from ec.access import compute_checksum
from ec.cab import Cab
from ec.clock import SimulationClock
from ec.config import Config
from ec.controller import ElevatorController
from ec.recorder import Recorder
from ec.signals import Direction, DoorState, floor_label
from ec.simulator import EquipmentSimulator

#: Staff card used for resets (STAFF CREDENTIAL LIST).
STAFF_CARD = "5A1F0001"

#: Simulated start: a Tuesday morning, outside any rush-hour window.
START = datetime(2026, 11, 17, 10, 0, 0)

#: Floors travelled per cab three weeks into a wear period (N-WEAR-01), as
#: after a stretch with wear balancing switched off: cab 1 well ahead,
#: cab 4 just behind cab 3. The spread over cabs 1 to 4 is 3.3 %, above
#: WEAR_BALANCE_TRIGGER, so F-DSP-32 switches on at the first call.
UNEVEN_WEAR: Dict[int, int] = {1: 6420, 2: 6205, 3: 6330, 4: 6290, 5: 910}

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


def credential_table(rows: Sequence[dict]) -> dict:
    rows = list(rows)
    return {"credentials": rows, "checksum": compute_checksum(rows)}


class DemoSystem:
    """Simulator + the whole EC, recorded. Turned ON unless told otherwise."""

    def __init__(
        self,
        start_floors: Dict[int, int],
        credentials: Sequence[dict] = (),
        config: Optional[Config] = None,
        *,
        turn_on: bool = True,
        wear: Optional[Dict[int, int]] = None,
        wear_days: int = 21,
    ) -> None:
        self.config = config or Config.load({"STAFF_CREDENTIAL_LIST": (STAFF_CARD,)})
        self.clock = SimulationClock(START)
        self.recorder = Recorder(self.clock)
        self.start_floors = dict(start_floors)
        #: Called with (kind, detail, cab_id) after every event-log record.
        self.listeners: List[Callable[[str, str, Optional[int]], None]] = []
        self.sim = EquipmentSimulator(
            self.clock, self.config, start_floors=self.start_floors, heartbeat=True
        )
        self.ec = ElevatorController(
            self.clock, self.recorder.wrap_equipment(self.sim), self.config,
            credential_table=credential_table(credentials),
            wear_path=self._wear_file(wear, wear_days),
        )
        self._mirror_event_log()
        self.sim.set_observer(self.recorder.wrap_observer(self.ec))

        self.run(0.5)                       # first status reports (N-SAF-08)
        if turn_on:
            self.sim.turn_power_key(True)   # F-SYS-01

    def _wear_file(self, floors: Optional[Dict[int, int]], days: int) -> Optional[Path]:
        """Counters as the EC stored them before a restart (N-WEAR-01).

        A building that has run for ``days`` of its wear period: the EC
        reads the file through its own ``wear_path``, exactly as after a
        restart, and keeps writing to it. The folder lives as long as this
        object.
        """
        if floors is None:
            return None
        folder = tempfile.mkdtemp(prefix="ec-wear-")
        weakref.finalize(self, shutil.rmtree, folder, True)
        path = Path(folder) / "wear.json"
        path.write_text(json.dumps({
            "period_start": (START - timedelta(days=days)).isoformat(),
            "months_recorded": 0,
            "floors": {str(c): n for c, n in floors.items()},
        }), encoding="utf-8")
        return path

    def _mirror_event_log(self) -> None:
        """Copy every event-log record into the trace as an ``EC`` entry.

        Observation only: the record is written exactly as before, and the
        log's hash chain is untouched (N-SEC-04).
        """
        log = self.ec.log
        append = log.append

        def mirrored(kind: str, detail: str = "", cab_id: Optional[int] = None,
                     source: str = "ec"):
            record = append(kind, detail, cab_id, source)
            self.recorder.record("EC", kind, (cab_id, detail, source), {})
            for listen in self.listeners:
                listen(kind, detail, cab_id)
            return record

        log.append = mirrored               # type: ignore[method-assign]

    # ------------------------------------------------------------------
    # the EC's parts, for reading state
    # ------------------------------------------------------------------

    @property
    def cabs(self) -> Dict[int, Cab]:
        return self.ec.cabs

    @property
    def dispatcher(self):
        return self.ec.dispatcher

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

    def door(self, cab_id: int) -> DoorState:
        return self.sim.status(cab_id).door_state

    def wait_doors_open(self, cab_id: int, floor: Optional[int] = None,
                        limit: float = 120.0) -> float:
        def ready() -> bool:
            status = self.sim.status(cab_id)
            return (status.door_state is DoorState.OPEN
                    and (floor is None or status.floor == floor))
        return self.wait_until(ready, limit)

    def wait_doors_closed(self, cab_id: int, limit: float = 120.0) -> float:
        return self.wait_until(lambda: self.door(cab_id) is DoorState.CLOSED, limit)

    def wait_entry(self, name: str, cab_id: Optional[int] = None,
                   limit: float = 120.0) -> float:
        """Wait for a new trace entry ``name`` (for ``cab_id``, if given)."""
        start = len(self.recorder.entries)

        def seen() -> bool:
            return any(e.name == name and (cab_id is None or (e.args and e.args[0] == cab_id))
                       for e in self.recorder.entries[start:])
        return self.wait_until(seen, limit, step=0.05)

    def wait_idle(self, *cab_ids: int, limit: float = 180.0) -> float:
        ids = cab_ids or tuple(self.config.PASSENGER_CAB_IDS)
        return self.wait_until(
            lambda: all(self.cabs[c].idle and self.door(c) is DoorState.CLOSED for c in ids),
            limit,
        )

    # ------------------------------------------------------------------
    # captions and passengers
    # ------------------------------------------------------------------

    def note(self, text: str, refs: str = "") -> None:
        """A caption for the viewer, stored in the trace as a NOTE entry."""
        self.recorder.record("NOTE", "caption", (text, refs), {})

    def log_kinds(self, cab_id: Optional[int] = None) -> List[str]:
        return [r.kind for r in self.ec.log.records
                if cab_id is None or r.cab_id == cab_id]

    def call(self, floor: int, direction: Direction) -> None:
        """A tap on a landing button: press, then release."""
        self.sim.press_elevator_button(floor, direction)
        self.sim.release_elevator_button(floor, direction)

    def select(self, cab_id: int, floor: int) -> None:
        """A tap on a floor button inside the cab."""
        self.sim.press_floor_button(cab_id, floor)
        self.sim.release_floor_button(cab_id, floor)

    def assigned_cab(self, floor: int, direction: Direction) -> Optional[int]:
        request = self.dispatcher.request(floor, direction)
        return None if request is None else request.assigned_cab

    def board(self, cab_id: int, kg: float, destination: Optional[int] = None,
              card: Optional[str] = None) -> None:
        """A passenger steps in, presents a card if needed, picks a floor."""
        self.sim.set_load(cab_id, self.sim.status(cab_id).load_kg + kg)
        if card is not None:
            self.sim.present_card(cab_id, card)
            self.clock.advance(0.5)
        if destination is not None:
            self.select(cab_id, destination)

    def alight(self, cab_id: int, kg: float) -> None:
        self.sim.set_load(cab_id, max(0.0, self.sim.status(cab_id).load_kg - kg))
