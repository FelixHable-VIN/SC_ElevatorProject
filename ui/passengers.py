"""Passengers who ride by themselves, for the simple live console.

"Send a person from floor 7 to floor 12" is the one thing anybody can try
without knowing the SRS. A :class:`Passenger` does what a real person
does, through the simulator's test-control interface only: press UP or
DOWN at the landing, wait, step into the cab that opens there, show a key
card if the floor needs one, press the destination, and step out when the
doors open at it. Every step is reported in plain words.

The EC decides everything, as always. If it refuses the floor, recalls
the cab for a fire or stops it with a fault, the passenger notices and
says so; nothing here works around the controller.

A :class:`Move` is the goods elevator's job (UC-04, DEC-02): cab 5 takes
no landing calls, so a furniture move is staff turning its key to HOLD,
selecting the pickup floor, loading, selecting the destination,
unloading and turning the key back to AUTO.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import count
from typing import List, Optional

from ec.signals import Direction, DoorState, OperatingMode, floor_label

from .demo_system import DemoSystem

#: Weight one passenger adds to a cab.
PERSON_KG = 75.0

#: How many finished trips stay in the list. A count, not a time: at 8x
#: a few simulated seconds pass before anyone can read them.
SHOW_DONE = 8

#: A passenger who has waited this long gives up (simulated seconds).
GIVE_UP_AFTER = 240.0

#: Weight of the furniture in a move, and how long loading takes.
FURNITURE_KG = 250.0
LOADING_TIME = 4.0


@dataclass
class Passenger:
    id: int
    origin: int
    destination: int
    card: Optional[str]          # None: a visitor without a key card
    since: float
    state: str = "waiting"       # waiting, boarding, riding, done
    cab: Optional[int] = None
    text: str = ""
    ok: Optional[bool] = None    # outcome once done
    done_at: Optional[float] = None
    presses: int = 1
    boarded_at: float = 0.0

    @property
    def direction(self) -> Direction:
        return Direction.UP if self.destination > self.origin else Direction.DOWN

    kind = "person"

    def as_dict(self) -> dict:
        return {"id": self.id, "kind": self.kind, "from": floor_label(self.origin),
                "to": floor_label(self.destination), "state": self.state,
                "cab": self.cab, "text": self.text, "ok": self.ok}


@dataclass
class Move(Passenger):
    """Furniture carried in the goods elevator, in HOLD (UC-04)."""

    stage: str = "key"           # key, fetch, loading, carry, unloading
    stage_at: float = 0.0
    loaded: bool = False
    press_floor: Optional[int] = None
    press_at: float = 0.0

    kind = "goods"


class Passengers:
    """Everyone riding in one live building."""

    def __init__(self, system: DemoSystem, card: str) -> None:
        self.system = system
        self.card = card
        self.people: List[Passenger] = []
        self._ids = count(1)

    # ------------------------------------------------------------------

    def add(self, origin: int, destination: int, has_card: bool = True) -> Passenger:
        system = self.system
        person = Passenger(next(self._ids), origin, destination,
                           self.card if has_card else None, system.now)
        self.people.append(person)
        system.note(f"A person on floor {floor_label(origin)} wants to go to floor "
                    f"{floor_label(destination)}"
                    f"{'' if has_card else ' (a visitor, no key card)'}.", "UC-01")
        system.call(origin, person.direction)
        self._waiting_text(person)
        return person

    def add_move(self, origin: int, destination: int) -> Move:
        """Staff move furniture in the goods elevator (UC-04)."""
        system = self.system
        cab = system.config.GOODS_CAB_ID
        move = Move(next(self._ids), origin, destination, self.card, system.now,
                    state="riding", cab=cab, stage_at=system.now)
        self.people.append(move)
        system.note(f"Furniture to move from floor {floor_label(origin)} to floor "
                    f"{floor_label(destination)}. Staff turn the goods elevator's key "
                    f"to HOLD: it takes no calls and keeps its doors open.",
                    "UC-04, DEC-02, F-MOD-10")
        if system.cabs[cab].mode is not OperatingMode.HOLD:
            system.sim.turn_mode_key(cab, OperatingMode.HOLD)
        move.text = f"Staff turned elevator {cab}'s key to HOLD."
        return move

    def moving_furniture(self) -> bool:
        return any(isinstance(p, Move) and p.state != "done" for p in self.people)

    def as_list(self) -> List[dict]:
        return [p.as_dict() for p in self.people]

    def riders(self) -> dict:
        """How many people are inside each cab, by cab id.

        The EC itself never knows this: the Load Sensor reports kilograms
        and nothing else (F-CAB-16, F-OVL-01). This is the simulation
        telling the viewer who is actually aboard, so the display can say
        "3 people" instead of estimating from the weight. Furniture is
        not a person and is left out.
        """
        counts: dict = {}
        for person in self.people:
            if isinstance(person, Move) or person.state != "riding":
                continue
            if person.cab is not None:
                counts[person.cab] = counts.get(person.cab, 0) + 1
        return counts

    def step(self) -> None:
        done = [p for p in self.people if p.done_at is not None]
        if len(done) > SHOW_DONE:
            old = {id(p) for p in sorted(done, key=lambda p: p.done_at)[:-SHOW_DONE]}
            self.people = [p for p in self.people if id(p) not in old]
        for person in self.people:
            if isinstance(person, Move):
                if person.state != "done":
                    self._move(person)
            elif person.state == "waiting":
                self._wait(person)
            elif person.state == "boarding":
                self._board(person)
            elif person.state == "riding":
                self._ride(person)

    # ------------------------------------------------------------------
    # one passenger, one step
    # ------------------------------------------------------------------

    def _usable(self, cab_id: int) -> bool:
        ec = self.system.ec
        cab = ec.cabs[cab_id]
        return (ec.monitor.is_available(cab_id) and cab.mode is OperatingMode.AUTO
                and not cab.recalling and ec.on)

    def _open_at(self, cab_id: int, floor: int, states=(DoorState.OPEN,)) -> bool:
        status = self.system.sim.status(cab_id)
        return status.floor == floor and status.door_state in states and status.in_door_zone

    def _wait(self, p: Passenger) -> None:
        system = self.system
        request = system.dispatcher.request(p.origin, p.direction)
        if request is not None and request.assigned_cab is not None:
            p.cab = request.assigned_cab
        cabs = [c for c in system.config.PASSENGER_CAB_IDS if self._usable(c)]
        ready = [c for c in cabs if self._open_at(c, p.origin)]
        if ready:
            cab = p.cab if p.cab in ready else ready[0]
            p.cab, p.state, p.boarded_at = cab, "boarding", system.now
            system.sim.set_load(cab, system.sim.status(cab).load_kg + PERSON_KG)
            if p.card is not None and p.destination not in system.config.PUBLIC_FLOORS:
                system.sim.present_card(cab, p.card)
                p.text = f"Elevator {cab} is here. Stepping in and showing the key card…"
            else:
                p.text = f"Elevator {cab} is here. Stepping in…"
            return
        coming = [c for c in cabs if self._open_at(
            c, p.origin, (DoorState.OPENING, DoorState.OPEN))]
        if system.now - p.since > GIVE_UP_AFTER:
            return self._finish(p, False, "Waited too long and took the stairs.")
        if request is None and not coming:
            # The call ended without a cab to step into: cancelled by a fire
            # alarm or Turn OFF, or a cab came and went. Press once more.
            if system.dispatcher.suspended is not None or p.presses >= 3:
                reason = system.dispatcher.suspended or "no elevator came"
                return self._finish(p, False, f"No elevator available ({reason}). Took the stairs.")
            p.presses += 1
            system.call(p.origin, p.direction)
        if coming:
            p.text = f"Elevator {coming[0]} is arriving at floor {floor_label(p.origin)}…"
        else:
            self._waiting_text(p)

    def _waiting_text(self, p: Passenger) -> None:
        request = self.system.dispatcher.request(p.origin, p.direction)
        button = "▲ UP" if p.direction is Direction.UP else "▼ DOWN"
        if request is not None and request.assigned_cab is not None:
            p.text = (f"Pressed {button} on floor {floor_label(p.origin)}. "
                      f"Elevator {request.assigned_cab} is coming.")
        elif request is not None:
            p.text = (f"Pressed {button} on floor {floor_label(p.origin)}. "
                      f"No elevator can come right now; waiting.")
        else:
            p.text = f"Pressed {button} on floor {floor_label(p.origin)}."

    def _board(self, p: Passenger) -> None:
        system = self.system
        if system.now - p.boarded_at < 0.5:
            return                                  # the card is read first
        system.select(p.cab, p.destination)
        p.state = "riding"
        p.boarded_at = system.now
        p.text = f"In elevator {p.cab}, pressed {floor_label(p.destination)}."

    def _ride(self, p: Passenger) -> None:
        system = self.system
        cab = system.cabs[p.cab]
        status = system.sim.status(p.cab)
        wanted = p.destination in cab.pending
        if self._open_at(p.cab, p.destination):
            seconds = system.now - p.since
            return self._step_out(p, True, f"Arrived at floor {floor_label(p.destination)} "
                                           f"in {seconds:.0f} s.")
        if not wanted and system.now - p.boarded_at < 2.0 and status.door_state is not DoorState.CLOSED:
            if p.card is None and p.destination not in system.config.PUBLIC_FLOORS:
                why = "visitors without a key card may only go to B1 and 1"
            else:
                why = "the elevator did not accept it"
            return self._step_out(p, False, f"Floor {floor_label(p.destination)} was refused: "
                                            f"{why}. Stepped back out.")
        if not wanted and status.door_state is DoorState.OPEN and status.in_door_zone:
            return self._step_out(p, False, f"Trip cancelled ({self._reason(p.cab)}). Got out "
                                            f"at floor {floor_label(status.floor)}.")
        if not system.ec.monitor.is_available(p.cab) and not status.in_door_zone:
            p.text = (f"Stuck in elevator {p.cab} between floors ({self._reason(p.cab)}). "
                      f"Choose elevator {p.cab} and press “Fix it”.")
        elif wanted:
            p.text = f"Riding elevator {p.cab} to floor {floor_label(p.destination)}."

    def _move(self, m: Move) -> None:
        system, sim = self.system, self.system.sim
        cab_id = m.cab
        cab = system.cabs[cab_id]
        now = system.now
        if (not system.ec.monitor.is_available(cab_id) or cab.recalling
                or not system.ec.on):
            return self._end_move(m, False, f"Stopped: {self._reason(cab_id)}.")
        if now - m.since > GIVE_UP_AFTER:
            return self._end_move(m, False, "Took too long; the move was called off.")
        if m.press_floor is not None and now >= m.press_at:
            system.select(cab_id, m.press_floor)
            m.press_floor = None

        if m.stage != "key" and cab.mode is not OperatingMode.HOLD:
            return self._end_move(m, False, f"Elevator {cab_id}'s key was turned back "
                                            f"to {cab.mode.value}; the move was called off.")
        if m.stage == "key":
            if cab.mode is not OperatingMode.HOLD:
                if now - m.stage_at > 3.0:
                    return self._end_move(m, False, f"Elevator {cab_id} did not switch to HOLD.")
                return
            status = sim.status(cab_id)
            if status.door_state is not DoorState.OPEN or not status.in_door_zone:
                m.text = f"Elevator {cab_id} is in HOLD and opening its doors…"
                return
            if status.floor == m.origin:
                return self._load(m)
            self._press(m, m.origin, "fetch")
            m.text = (f"Elevator {cab_id} is in HOLD. Going straight to floor "
                      f"{floor_label(m.origin)} for the furniture…")
        elif m.stage == "fetch":
            if self._open_at(cab_id, m.origin):
                self._load(m)
        elif m.stage == "loading":
            if now - m.stage_at >= LOADING_TIME:
                self._press(m, m.destination, "carry")
                m.text = (f"Loaded. Elevator {cab_id} goes non-stop to floor "
                          f"{floor_label(m.destination)}…")
        elif m.stage == "carry":
            if self._open_at(cab_id, m.destination):
                sim.set_load(cab_id, max(0.0, sim.status(cab_id).load_kg - FURNITURE_KG))
                m.loaded = False
                m.stage, m.stage_at = "unloading", now
                m.text = f"Unloading at floor {floor_label(m.destination)}…"
        elif m.stage == "unloading":
            if now - m.stage_at >= LOADING_TIME:
                self._end_move(m, True, f"Delivered to floor {floor_label(m.destination)} in "
                                        f"{now - m.since:.0f} s. Elevator {cab_id} is back "
                                        f"in AUTO.")

    def _press(self, m: Move, floor: int, stage: str) -> None:
        """Show the card if the floor needs one, press the floor half a second later."""
        if m.card is not None and floor not in self.system.config.PUBLIC_FLOORS:
            self.system.sim.present_card(m.cab, m.card)
        m.press_floor, m.press_at = floor, self.system.now + 0.5
        m.stage, m.stage_at = stage, self.system.now

    def _load(self, m: Move) -> None:
        sim = self.system.sim
        sim.set_load(m.cab, sim.status(m.cab).load_kg + FURNITURE_KG)
        m.loaded = True
        m.stage, m.stage_at = "loading", self.system.now
        m.text = f"Loading the furniture at floor {floor_label(m.origin)}…"

    def _end_move(self, m: Move, ok: bool, text: str) -> None:
        sim = self.system.sim
        if m.loaded:
            sim.set_load(m.cab, max(0.0, sim.status(m.cab).load_kg - FURNITURE_KG))
            m.loaded = False
        if self.system.cabs[m.cab].mode is OperatingMode.HOLD:
            sim.turn_mode_key(m.cab, OperatingMode.AUTO)     # the key goes back
        self._finish(m, ok, text)

    def _reason(self, cab_id: int) -> str:
        ec = self.system.ec
        if ec.conditions.fire_alarm_active or ec.conditions.fire_override:
            return "fire alarm"
        if not ec.on:
            return "the system was turned off"
        if not self.system.sim.main_power:
            return "power cut"
        if not ec.monitor.is_available(cab_id):
            return "the elevator broke down"
        return "the trip was cancelled"

    def _step_out(self, p: Passenger, ok: bool, text: str) -> None:
        sim = self.system.sim
        sim.set_load(p.cab, max(0.0, sim.status(p.cab).load_kg - PERSON_KG))
        self._finish(p, ok, text)

    def _finish(self, p: Passenger, ok: bool, text: str) -> None:
        p.state, p.ok, p.text, p.done_at = "done", ok, text, self.system.now

