"""Single-cab request queue and movement controller (SRS 3.2.3-3.2.4).

Implements the AUTO-mode Pending Queue and collective movement rules in
F-CAB-01..F-CAB-18, plus the desirable nuisance-call and button-hold rules
F-CAB-05/F-CAB-09. The cab's share of fire recall (F-FIR-03 to F-FIR-05,
:meth:`Cab.recall`) and of Turn OFF / Turn ON (F-SYS-02, F-SYS-04,
F-SYS-08, :meth:`Cab.turn_off`) is here too; *when* to call them is
decided by ``conditions.py`` and ``controller.py``.  The desirable re-levelling recovery in F-CAB-19 is
left to a later safety-recovery change; a failed levelling operation is
reported as a stopping fault and the cab remains unavailable.

The class is deliberately one-cab-at-a-time and implements both the
``DispatchCab`` protocol and the relevant ``EquipmentObserver`` callbacks.
A system-level controller can fan each equipment signal out to the safety
monitor first, then to each cab and its door controller.  The equipment
passed here must be the safety monitor's ``guard`` whenever a monitor is
used; this keeps every movement command behind N-SAF-01..N-SAF-06.

No simulator imports and no real clock calls are permitted in this module.
"""

from __future__ import annotations

from typing import Callable, Dict, List, Optional, Set, Tuple

from .clock import EventHandle, SimulationClock
from .config import Config
from .dispatcher import CabView, Dispatcher
from .doors import DoorController
from .equipment import ElevatorEquipment, EquipmentObserver
from .signals import (
    CabStatus,
    Direction,
    DoorState,
    DoorwayState,
    FaultKind,
    MotionState,
    OperatingMode,
    PowerEvent,
    SignalName,
    floor_label,
)

HallCall = Tuple[int, Direction]
MESSAGE_NOT_PERMITTED = "floor not permitted"
MESSAGE_OVERLOAD = "OVERLOAD"
MESSAGE_OBSTRUCTION = "please clear the doorway"
MESSAGE_ASSISTANCE = "OUT OF SERVICE - PRESS ALARM FOR ASSISTANCE"
MESSAGE_TIME = 3.0


class PendingQueue:
    """Set-like collection of unique Floor Stop Requests (F-CAB-01/03/08)."""

    def __init__(self) -> None:
        self._floors: Set[int] = set()

    def add(self, floor: int) -> bool:
        """Add a floor; return False when it was already registered."""
        if floor in self._floors:
            return False
        self._floors.add(floor)
        return True

    def discard(self, floor: int) -> bool:
        existed = floor in self._floors
        self._floors.discard(floor)
        return existed

    def clear(self) -> List[int]:
        removed = sorted(self._floors)
        self._floors.clear()
        return removed

    def __contains__(self, floor: object) -> bool:
        return floor in self._floors

    def __iter__(self):
        return iter(sorted(self._floors))

    def __len__(self) -> int:
        return len(self._floors)

    def __bool__(self) -> bool:
        return bool(self._floors)

    def as_frozenset(self) -> frozenset[int]:
        return frozenset(self._floors)


class Cab(EquipmentObserver):
    """Controller for one elevator cab.

    Args:
        cab_id: Equipment ID, 1..ELEVATORS_COUNT.
        clock: Shared deterministic simulation clock.
        equipment: ``ElevatorEquipment`` implementation. If ``safety`` is
            supplied, ``safety.guard`` is used instead of this raw object.
        access_control: Optional WP-4 object exposing ``is_selectable``.
        safety: Optional WP-2 monitor. Signals must reach it before this Cab.
        dispatcher: Optional WP-3 dispatcher; may also be attached later.
        doors: Optional already-constructed DoorController. When omitted,
            Cab creates one using the guarded equipment path.
    """

    def __init__(
        self,
        cab_id: int,
        clock: SimulationClock,
        equipment: ElevatorEquipment,
        config: Optional[Config] = None,
        *,
        access_control: Optional[object] = None,
        safety: Optional[object] = None,
        dispatcher: Optional[Dispatcher] = None,
        doors: Optional[DoorController] = None,
        on_event: Optional[Callable[[str, str], None]] = None,
        on_fault: Optional[Callable[[int, FaultKind, str], None]] = None,
    ) -> None:
        self.config = config or Config()
        if cab_id not in self.config.ALL_CAB_IDS:
            raise ValueError(f"unknown cab {cab_id}")
        self.cab_id = cab_id
        self.clock = clock
        self.safety = safety
        if safety is not None:
            guarded_equipment = getattr(safety, "guard", None)
            if guarded_equipment is None:
                raise ValueError("safety monitor must expose GuardedEquipment as .guard")
            self.equipment = guarded_equipment
        else:
            self.equipment = equipment
        self.access_control = access_control
        self.dispatcher = dispatcher
        self._on_event = on_event or (lambda kind, detail: None)
        self._external_fault = on_fault or (lambda cab, kind, detail: None)

        self.pending = PendingQueue()
        self._hall_calls: Set[HallCall] = set()
        # Calls assigned while this cab is stopped/idle are pickup calls:
        # it may approach the floor in either direction, then reverse to
        # serve the direction requested by the waiting passenger.
        self._pickup_calls: Set[HallCall] = set()

        self.mode = self.config.DEFAULT_MODE
        self.floor: Optional[int] = None
        self.motion = MotionState.STOPPED
        self.direction = Direction.NONE
        self._last_direction = Direction.NONE
        self.load_kg = 0.0
        self._load_valid = False
        self._door_lock_valid = False
        self._door_state_signal = DoorState.UNKNOWN
        self._status_known = False
        self._in_door_zone = False
        self._emergency_active = False
        self._power_event_active = False
        self._faulted = False

        self._passed_slowdown: Set[int] = set()
        self._stopping_for: Optional[int] = None
        self._turnaround_at: Optional[int] = None
        self._leveling_timer: Optional[EventHandle] = None
        self._cancel_timers: Dict[int, EventHandle] = {}
        self._message_sources: Dict[str, str] = {}
        self._message_priorities = {
            "safety": 100,
            "overload": 80,
            "conditions": 80,       # OVERLOAD from conditions.py (F-OVL-03 latch)
            "fire_blocked": 75,     # FIRE RECALL BLOCKED (F-FIR-07, question 41)
            "obstruction": 70,
            "not_permitted": 60,
            "access": 40,
            "info": 20,
        }
        self._message_shown = ""
        self._display_available = False
        self._not_permitted_timer: Optional[EventHandle] = None
        self._arrival_indicators: Set[Tuple[int, Direction]] = set()
        self._pending_mode: Optional[OperatingMode] = None
        self._force_next_stop = False
        self._just_served_stop = False
        #: F-FIR-03: the recall destination while fire recall is in force.
        self._recall_target: Optional[int] = None
        #: F-SYS-04: the system is OFF; the cab parks and stays parked.
        self._off = False
        self._shutdown_stop: Optional[int] = None

        if doors is not None and safety is not None and doors.equipment is not self.equipment:
            raise ValueError("DoorController must use the same SafetyMonitor.guard as Cab")
        self.doors = doors or DoorController(
            cab_id,
            clock,
            self.equipment,
            self.config,
            on_event=self._door_event,
            on_fault=self._door_fault,
            on_closed=self._on_doors_closed,
            on_closing=self._on_doors_closing,
            show_message=self._show_door_message,
        )
        # A caller-provided DoorController remains supported; its callback
        # wiring is the caller's responsibility.
        self.doors.set_mode(self.mode)
        if self.dispatcher is not None:
            self.dispatcher.register_cab(self)

    # ------------------------------------------------------------------
    # public state / dispatcher contract
    # ------------------------------------------------------------------

    @property
    def pending_queue(self) -> frozenset[int]:
        """Read-only snapshot of the Floor Stop Request queue."""
        return self.pending.as_frozenset()

    @property
    def hall_calls(self) -> frozenset[HallCall]:
        return frozenset(self._hall_calls)

    @property
    def idle(self) -> bool:
        # The dispatcher separately accounts for assigned hall calls.
        return self.motion is MotionState.STOPPED and not self.pending

    def view(self) -> CabView:
        """Return the stable snapshot required by ``DispatchCab`` (D-4)."""
        available = self.mode is OperatingMode.AUTO
        if self.safety is not None:
            available = available and bool(self.safety.is_available(self.cab_id))
        else:
            available = available and self._status_known and not self._faulted
        available = available and not self._emergency_active and not self._power_event_active
        available = available and self._pending_mode not in (OperatingMode.HOLD, OperatingMode.SERVICE)
        available = available and self._recall_target is None and not self._off
        direction = self.direction if self.motion is not MotionState.STOPPED else self._planned_direction()
        return CabView(
            cab_id=self.cab_id,
            floor=self.floor,
            direction=direction,
            idle=self.idle,
            in_service=available,
            load_kg=self.load_kg if self._load_valid else self.config.MAXIMUM_WEIGHT + 1,
            next_stoppable_floor=self.next_stoppable_floor,
        )

    @property
    def next_stoppable_floor(self) -> Optional[int]:
        """Nearest floor whose slowdown point has not passed (F-CAB-13/14)."""
        if self.motion is MotionState.STOPPED or self.floor is None:
            return None
        if self._stopping_for is not None:
            return self._stopping_for
        candidate = self.floor + self.direction.step
        while self.config.BOTTOM_FLOOR <= candidate <= self.config.TOP_FLOOR:
            if candidate not in self._passed_slowdown:
                return candidate
            candidate += self.direction.step
        return None

    def attach_dispatcher(self, dispatcher: Dispatcher) -> None:
        self.dispatcher = dispatcher
        dispatcher.register_cab(self)
        dispatcher.on_cab_state_changed(self.cab_id)

    # ------------------------------------------------------------------
    # fire recall (F-FIR-03 to F-FIR-05) and Turn OFF / ON (F-SYS)
    # ------------------------------------------------------------------

    @property
    def recalling(self) -> bool:
        return self._recall_target is not None

    @property
    def turned_off(self) -> bool:
        return self._off

    def recall(self, floor: int) -> None:
        """Travel to ``floor`` and park there with the doors open.

        Called by ``conditions.py`` through the controller. Requests are
        cancelled (F-FIR-02), the trip makes no intermediate stop
        (F-FIR-03), a cab moving away stops at the next reachable floor
        with its doors closed and reverses only after stopped status
        (F-FIR-04, through the same turnaround stop as F-CAB-14), and at
        the destination the doors open and stay open (F-FIR-05). Every
        move still goes through the safety guard, so a fault, overload or
        missing power keeps the cab where it is (F-EM-02, F-FIR-07).
        Calling it again for the same floor only retries the trip.
        """
        if not self.config.BOTTOM_FLOOR <= floor <= self.config.TOP_FLOOR:
            raise ValueError(f"recall floor {floor} is outside the building")
        if self._recall_target != floor:
            self._recall_target = floor
            self._pending_mode = None                  # F-EM-03
            self._force_next_stop = False
            self._shutdown_stop = None
            self._cancel_all_floor_stops("fire recall")    # F-FIR-02
            self._hall_calls.clear()
            self._pickup_calls.clear()
            if self._stopping_for is not None and self._stopping_for != floor:
                # A stop already committed for another floor is made with
                # the doors closed (F-FIR-03: no intermediate service).
                self._turnaround_at = self._stopping_for
            # HOLD door behaviour: no PERIOD TIME closing at the recall
            # floor (F-FIR-05). The cab's own mode is left untouched.
            self.doors.set_mode(OperatingMode.HOLD)
            self._on_event("FIRE_RECALL_STARTED",
                           f"cab {self.cab_id}: recall to {floor_label(floor)}")
            self._refresh_displays()
            self._notify_dispatcher()
        self._maybe_depart()

    def end_recall(self) -> None:
        """The fire override is released (F-FIR-08): back to the cab's mode."""
        if self._recall_target is None:
            return
        self._recall_target = None
        self.doors.set_mode(OperatingMode.AUTO if self._off else self.mode)
        self._on_event("FIRE_RECALL_ENDED", f"cab {self.cab_id}")
        self._refresh_displays()
        self._notify_dispatcher()
        self._maybe_depart()

    def turn_off(self) -> None:
        """F-SYS-04, F-SYS-05, F-SYS-08: park and stay parked.

        New Floor Stop Requests are refused and pending ones cancelled. A
        moving cab stops at its next scheduled stop (or, with none ahead,
        the next reachable floor) and opens its doors there; a cab already
        stopped at a floor opens its doors. The doors close after PERIOD
        TIME and the cab issues no further move. Open Door still reopens
        them. A fire recall in progress is finished first (F-SYS-06).
        """
        if self._off:
            return
        self._off = True
        self._pending_mode = None
        self._force_next_stop = False
        self._shutdown_stop = (
            self._next_scheduled_stop() if self.motion is not MotionState.STOPPED else None
        )
        self._cancel_all_floor_stops("Turn OFF")       # F-SYS-05
        self._hall_calls.clear()
        self._pickup_calls.clear()
        self._on_event("CAB_TURNED_OFF", f"cab {self.cab_id}")
        self._refresh_displays()
        self._notify_dispatcher()
        if self._recall_target is not None:
            return                                     # F-SYS-06
        self.doors.set_mode(OperatingMode.AUTO)        # open PERIOD TIME, then close
        if (self.motion is MotionState.STOPPED and self._in_door_zone
                and self.doors.state is DoorState.CLOSED):
            self.doors.open_for_service()              # F-SYS-08

    def turn_on(self) -> None:
        """F-SYS-02, F-MOD-01: a cab with a valid floor enters DEFAULT MODE."""
        self._off = False
        self._shutdown_stop = None
        if self.floor is not None:
            self.mode = self.config.DEFAULT_MODE
        if self._recall_target is None:
            self.doors.set_mode(self.mode)
        self._on_event("CAB_TURNED_ON", f"cab {self.cab_id}: {self.mode.value}")
        self._refresh_displays()
        self._notify_dispatcher()
        self._maybe_depart()

    def _next_scheduled_stop(self) -> Optional[int]:
        """The nearest registered stop still reachable ahead (F-SYS-04)."""
        if self._stopping_for is not None:
            return self._stopping_for
        if self.floor is None or self.direction is Direction.NONE:
            return None
        targets = set(self.pending) | {f for f, _ in self._hall_calls}
        ahead = [f for f in targets
                 if self._is_ahead(f, self.direction) and f not in self._passed_slowdown]
        if not ahead:
            return None
        return min(ahead, key=lambda f: abs(f - self.floor))

    def _recall_step(self) -> None:
        """One step of the recall trip from a stopped cab (F-FIR-03 to 05)."""
        target = self._recall_target
        assert target is not None
        if self._movement_inhibited():
            return                       # F-FIR-07: conditions.py shows it
        if self.floor == target:
            if self._in_door_zone and self.doors.state is DoorState.CLOSED:
                self.doors.open_for_service()          # F-FIR-05
            return
        if self.doors.state is DoorState.OPEN:
            self.doors.close_for_travel()
            return
        if self.doors.state is not DoorState.CLOSED:
            return
        self._start_movement(Direction.UP if target > self.floor else Direction.DOWN)

    def assign_hall_call(self, floor: int, direction: Direction) -> None:
        """Accept a dispatcher assignment (F-CAB-11(b))."""
        call = (floor, direction)
        if not self.config.BOTTOM_FLOOR <= floor <= self.config.TOP_FLOOR:
            return
        if call in self._hall_calls:
            return
        was_idle = self.motion is MotionState.STOPPED and not self.pending and not self._hall_calls
        self._hall_calls.add(call)
        if was_idle:
            self._pickup_calls.add(call)
        self._notify_dispatcher()
        self._maybe_depart()

    def cancel_hall_call(self, floor: int, direction: Direction) -> None:
        call = (floor, direction)
        self._hall_calls.discard(call)
        self._pickup_calls.discard(call)
        self._notify_dispatcher()

    # ------------------------------------------------------------------
    # passenger input: Floor Stop Request queue
    # ------------------------------------------------------------------

    def on_floor_request_button(
        self, cab_id: int, floor: int, pressed: bool, at: float = 0.0
    ) -> None:
        if cab_id != self.cab_id:
            return
        if not pressed:
            self._cancel_button_released(floor)
            return
        if not self.config.BOTTOM_FLOOR <= floor <= self.config.TOP_FLOOR:
            return
        if self.mode is OperatingMode.SERVICE or self._input_inhibited():
            return  # F-CAB-06
        if self.motion is not MotionState.STOPPED and self.mode is OperatingMode.HOLD:
            return  # F-MOD-15: ignore selections while travelling in HOLD

        # F-CAB-03 wins over the access check for an already-registered
        # floor (open question 18): duplicate presses are ignored silently.
        if floor in self.pending:
            self._start_cancel_hold(floor)
            return

        # F-CAB-04: pressing the current floor while stopped is an Open Door
        # Request, not a new destination and not an access-control decision.
        if self.floor == floor and self.motion is MotionState.STOPPED:
            self.doors.on_open_button(True)
            self.doors.on_open_button(False)
            return

        if self.access_control is not None:
            selectable = bool(self.access_control.is_selectable(self.cab_id, floor))
            if not selectable:
                self._show_not_permitted()
                return

        if not self.pending.add(floor):
            return
        self.equipment.set_floor_button_lamp(self.cab_id, floor, True)
        self._notify_dispatcher()
        self._on_event("FLOOR_STOP_REGISTERED", f"cab {self.cab_id}: floor {floor_label(floor)}")

        if self.mode is OperatingMode.HOLD:
            # F-MOD-15: a HOLD destination is a direct trip; no intermediate stops.
            if self.motion is MotionState.STOPPED:
                self.doors.close_for_travel()
        else:
            self._maybe_depart()

    def _start_cancel_hold(self, floor: int) -> None:
        """F-CAB-05: a repeated press must remain held for CANCEL HOLD TIME."""
        if self.motion is MotionState.STOPPED or floor in self._passed_slowdown:
            return
        if not self._is_ahead(floor, self.direction):
            return
        previous = self._cancel_timers.get(floor)
        if previous is not None:
            previous.cancel()
        self._cancel_timers[floor] = self.clock.at(
            self.config.CANCEL_HOLD_TIME,
            lambda: self._cancel_floor_request(floor),
            label=f"cab{self.cab_id}-cancel-floor-{floor}",
        )

    def _cancel_button_released(self, floor: int) -> None:
        handle = self._cancel_timers.pop(floor, None)
        if handle is not None:
            handle.cancel()

    def _cancel_floor_request(self, floor: int) -> None:
        self._cancel_timers.pop(floor, None)
        if floor not in self.pending or floor in self._passed_slowdown:
            return
        self.pending.discard(floor)
        self.equipment.set_floor_button_lamp(self.cab_id, floor, False)
        self._on_event("FLOOR_STOP_CANCELLED", f"cab {self.cab_id}: floor {floor_label(floor)}")
        self._notify_dispatcher()
        self._maybe_depart()

    def _show_not_permitted(self) -> None:
        if self._not_permitted_timer is not None:
            self._not_permitted_timer.cancel()
        self.set_message("not_permitted", MESSAGE_NOT_PERMITTED)
        self._not_permitted_timer = self.clock.at(
            MESSAGE_TIME,
            self._clear_not_permitted,
            label=f"cab{self.cab_id}-floor-not-permitted",
        )

    def _clear_not_permitted(self) -> None:
        self._not_permitted_timer = None
        self.set_message("not_permitted", "")

    # ------------------------------------------------------------------
    # equipment signals
    # ------------------------------------------------------------------

    def on_status_tick(self, status: CabStatus) -> None:
        if status.cab_id != self.cab_id:
            return
        old_floor, old_direction, old_mode = self.floor, self.direction, self.mode
        self._status_known = True
        self.floor = status.floor if status.floor_valid else None
        self.motion = status.motion
        self.direction = status.direction if status.motion is not MotionState.STOPPED else Direction.NONE
        if self.direction is not Direction.NONE:
            self._last_direction = self.direction
        self._door_lock_valid = status.door_lock_valid
        self._door_state_signal = status.door_state
        self._in_door_zone = status.in_door_zone
        self.load_kg = status.load_kg
        self._load_valid = status.load_valid
        self._faulted = status.fault is not None
        self.doors.set_cab_stationary_in_door_zone(
            status.motion is MotionState.STOPPED and status.in_door_zone
        )
        self.doors.on_load(status.load_kg, status.load_valid)
        # After a staff reset safety.py leaves only the bare floor label on
        # the displays; redraw them when availability changes (F-CAB-20).
        available = self.safety is None or bool(self.safety.is_available(self.cab_id))
        availability_changed = available != self._display_available
        self._display_available = available
        if self.floor is not None and (old_floor != self.floor or old_direction != self.direction
                                       or old_mode != self.mode or availability_changed):
            self._refresh_displays()
        self._refresh_message()
        if status.motion is MotionState.STOPPED:
            if self._stopping_for is not None:
                self._handle_stop_confirmation(self.floor, status.in_door_zone)
            self._maybe_depart()
        self._notify_dispatcher()

    def on_floor_reached(self, cab_id: int, floor: int, at: float = 0.0) -> None:
        if cab_id != self.cab_id:
            return
        self.floor = floor
        self._passed_slowdown.discard(floor)
        self._refresh_displays()
        if self._stopping_for is not None:
            target = self._stopping_for
            if floor == target:
                # F-CAB-13: slow-down was already commanded at the sensor's
                # slowdown point; issue STOP at the target floor.
                self.equipment.stop(self.cab_id)
                self._arm_leveling_timeout(target)
            elif self.direction is not Direction.NONE and (floor - target) * self.direction.step > 0:
                self._report_stopping_fault(
                    f"cab {self.cab_id} passed target floor {floor_label(target)} and reached {floor_label(floor)}"
                )
        self._notify_dispatcher()

    def on_slowdown_point(
        self, cab_id: int, floor: int, direction: Direction, at: float = 0.0
    ) -> None:
        if cab_id != self.cab_id or direction is not self.direction:
            return
        if self._must_stop_at(floor, direction):
            self._stopping_for = floor
            self.equipment.slow_down(self.cab_id)
        elif self._needs_nonservice_stop(direction):
            # A request arriving after its slowdown point cannot be served
            # on this pass (F-CAB-14). Stop at the next reachable floor
            # without opening the doors, then reverse. The same safe stop
            # handles a request cancelled while the cab is already moving.
            self._turnaround_at = floor
            self._stopping_for = floor
            self.equipment.slow_down(self.cab_id)
        else:
            self._passed_slowdown.add(floor)
        self._notify_dispatcher()

    def on_motion_started(self, cab_id: int, direction: Direction, at: float = 0.0) -> None:
        if cab_id != self.cab_id:
            return
        self.motion = MotionState.MOVING
        self.direction = direction
        self._last_direction = direction
        self._in_door_zone = False
        self.doors.set_cab_stationary_in_door_zone(False)
        self._refresh_displays()
        self._notify_dispatcher()

    def on_stopped(
        self, cab_id: int, floor: Optional[int], in_door_zone: bool, at: float = 0.0
    ) -> None:
        if cab_id != self.cab_id:
            return
        self.motion = MotionState.STOPPED
        self.direction = Direction.NONE
        self._in_door_zone = in_door_zone
        if floor is not None:
            self.floor = floor
        self.doors.set_cab_stationary_in_door_zone(in_door_zone)
        self._handle_stop_confirmation(floor, in_door_zone)
        self._refresh_displays()
        self._notify_dispatcher()

    def _handle_stop_confirmation(
        self, floor: Optional[int], in_door_zone: bool
    ) -> None:
        """Accept a stopped/door-zone confirmation from either observer signal."""
        target = self._stopping_for
        if target is not None and floor == target and in_door_zone:
            self._cancel_leveling_timeout()
            self._stopping_for = None
            turnaround = self._turnaround_at == floor
            if turnaround:
                self._turnaround_at = None
            # F-MOD-11, F-MOD-22: a HOLD or SERVICE request made while moving
            # takes effect at the next stop, and a turnaround stop is a stop.
            # Checked before the turnaround branch: otherwise the request is
            # never applied and the cab stays parked, closed and unavailable.
            staff_stop = self._pending_mode in (OperatingMode.HOLD, OperatingMode.SERVICE)
            if turnaround and not staff_stop:
                if self._pending_mode is OperatingMode.AUTO:
                    self._pending_mode = None
                    self._force_next_stop = False
                    self.mode = OperatingMode.AUTO
                    self.doors.set_mode(self.mode)
                    self._refresh_displays()
                if self.pending or self._hall_calls:
                    self._last_direction = self._last_direction.opposite()
                else:
                    self._last_direction = Direction.NONE
                self._maybe_depart()
            elif self._pending_mode is not None:
                pending_mode = self._pending_mode
                self._pending_mode = None
                self._force_next_stop = False
                if pending_mode is OperatingMode.AUTO:
                    self.mode = OperatingMode.AUTO
                    self.doors.set_mode(self.mode)
                    self._refresh_displays()
                    self._serve_floor(floor, arrival_direction=self._last_direction)
                else:
                    self.mode = pending_mode
                    self._cancel_all_floor_stops("mode changed")
                    if self.dispatcher is not None:
                        self.dispatcher.on_cab_state_changed(self.cab_id)
                    else:
                        self._hall_calls.clear()
                        self._pickup_calls.clear()
                    self.doors.set_mode(self.mode)
                    self._refresh_displays()
                    self.doors.open_for_service()
            else:
                self._serve_floor(floor, arrival_direction=self._last_direction)
        elif target is not None:
            # Missing door-zone confirmation is allowed to arrive later,
            # but a sensor report at another floor is an immediate fault.
            if floor is not None and floor != target:
                self._report_stopping_fault(
                    f"cab {self.cab_id} stopped at {floor_label(floor)}, expected {floor_label(target)}"
                )
        elif in_door_zone and floor is not None and self._has_service_request(floor):
            # A hall call may be assigned to a cab already stopped at that floor.
            self._serve_floor(floor, arrival_direction=self._last_direction)

    def on_doors_fully_open(self, cab_id: int, at: float = 0.0) -> None:
        if cab_id == self.cab_id:
            self._door_state_signal = DoorState.OPEN
            self.doors.on_doors_fully_open()
            if self._recall_target is not None:
                if self.floor != self._recall_target:
                    self.doors.close_for_travel()      # recall trip continues
            elif self.mode is OperatingMode.HOLD and self.pending:
                self.doors.close_for_travel()

    def on_doors_closed_and_locked(self, cab_id: int, at: float = 0.0) -> None:
        if cab_id == self.cab_id:
            self._door_state_signal = DoorState.CLOSED
            self.doors.on_doors_closed_and_locked()

    def on_load(self, cab_id: int, kg: float, valid: bool, at: float = 0.0) -> None:
        if cab_id != self.cab_id:
            return
        self.load_kg = kg
        self._load_valid = valid
        self.doors.on_load(kg, valid)
        self._notify_dispatcher()
        if valid and kg > self.config.MAXIMUM_WEIGHT:
            self.set_message("overload", MESSAGE_OVERLOAD)
        elif valid:
            self.set_message("overload", "")

    def on_fault(self, cab_id: int, kind: FaultKind, detail: str, at: float = 0.0) -> None:
        if cab_id != self.cab_id:
            return
        self._faulted = True
        self._on_event("CAB_FAULT", f"cab {cab_id}: {kind.value}: {detail}")
        self._refresh_displays()
        self._refresh_message()
        if self.safety is None:
            self._external_fault(cab_id, kind, detail)
        self._notify_dispatcher()

    def on_signal_validity(self, cab_id: int, signal: SignalName, valid: bool, at: float = 0.0) -> None:
        if cab_id != self.cab_id:
            return
        if signal is SignalName.FLOOR_POSITION and not valid:
            self.floor = None
        if signal is SignalName.DOOR_LOCK:
            self._door_lock_valid = valid

    def on_doorway(self, cab_id: int, state: DoorwayState, at: float = 0.0) -> None:
        if cab_id == self.cab_id:
            self.doors.on_doorway(state)

    def on_open_door_button(self, cab_id: int, pressed: bool, at: float = 0.0) -> None:
        if cab_id == self.cab_id and self.mode is not OperatingMode.SERVICE:
            self.doors.on_open_button(pressed)

    def on_close_door_button(self, cab_id: int, pressed: bool, at: float = 0.0) -> None:
        if (cab_id == self.cab_id and self.mode is OperatingMode.AUTO
                and self._recall_target is None):           # F-FIR-05: stay open
            self.doors.on_close_button(pressed)

    def on_emergency_stop(self, cab_id: int, active: bool, at: float = 0.0) -> None:
        if cab_id == self.cab_id:
            self._emergency_active = active
            self._notify_dispatcher()

    def on_power_event(self, event: PowerEvent, at: float = 0.0) -> None:
        self._power_event_active = event is not PowerEvent.MAIN_POWER_RESTORED
        self._notify_dispatcher()

    def on_card_presented(self, cab_id: int, credential_id: str, at: float = 0.0) -> None:
        if (cab_id == self.cab_id and self.access_control is not None
                and self.mode in (OperatingMode.AUTO, OperatingMode.HOLD)
                and not self._input_inhibited()):
            self.access_control.present_card(cab_id, credential_id)

    def on_mode_key(self, cab_id: int, mode: OperatingMode, at: float = 0.0) -> None:
        if cab_id == self.cab_id:
            self.set_mode(mode)

    # ------------------------------------------------------------------
    # mode handling (the movement rules remain behind the same guard)
    # ------------------------------------------------------------------

    def set_mode(self, mode: OperatingMode) -> None:
        if mode is self.mode:
            if self._pending_mode is not None:
                # The key went back to the current mode before the cab
                # reached its stop: the earlier request no longer applies.
                self._pending_mode = None
                self._force_next_stop = False
                self._notify_dispatcher()
            return
        if mode is OperatingMode.HOLD and self.mode is not OperatingMode.AUTO:
            return  # F-MOD-17
        if mode is OperatingMode.SERVICE and self.mode is OperatingMode.SERVICE:
            return  # F-MOD-26
        if mode is OperatingMode.AUTO:
            if self.motion is not MotionState.STOPPED:
                self._pending_mode = mode
                return  # F-MOD-04: finish current trip first
            if self.safety is not None and not self.safety.is_available(self.cab_id):
                return  # F-MOD-25: do not release an unresolved safety latch
            if self._faulted or self._emergency_active:
                return
            self.mode = mode
            self.doors.set_mode(mode)
            self._refresh_displays()
            self._notify_dispatcher()
            return
        if mode in (OperatingMode.HOLD, OperatingMode.SERVICE):
            if self.motion is MotionState.STOPPED:
                self.mode = mode
                self._cancel_all_floor_stops("mode changed")
                if self.dispatcher is not None:
                    self.dispatcher.on_cab_state_changed(self.cab_id)
                elif self._hall_calls:
                    self._hall_calls.clear()
                    self._pickup_calls.clear()
                self.doors.set_mode(mode)
                self._refresh_displays()
                if mode is OperatingMode.HOLD:
                    self.doors.open_for_service()
                elif self._in_door_zone:
                    self.doors.open_for_service()
                self._notify_dispatcher()
            else:
                self._pending_mode = mode
                self._force_next_stop = True
                self._notify_dispatcher()

    def _complete_pending_mode(self) -> None:
        mode = self._pending_mode
        if mode is None:
            return
        self._pending_mode = None
        if mode is OperatingMode.AUTO:
            if self.safety is not None and not self.safety.is_available(self.cab_id):
                return
            if self._faulted or self._emergency_active:
                return
            self.mode = OperatingMode.AUTO
            self.doors.set_mode(self.mode)
            self._refresh_displays()
            self._notify_dispatcher()
            return
        self.mode = mode
        self._force_next_stop = False
        self._cancel_all_floor_stops("mode changed")
        if self.dispatcher is not None:
            self.dispatcher.on_cab_state_changed(self.cab_id)
        else:
            self._hall_calls.clear()
            self._pickup_calls.clear()
        self.doors.set_mode(mode)
        self._refresh_displays()
        self.doors.open_for_service()
        self._notify_dispatcher()

    # ------------------------------------------------------------------
    # movement and collective-operation policy
    # ------------------------------------------------------------------

    def _movement_inhibited(self) -> bool:
        """A condition under which this cab must not start any trip."""
        unavailable = self.safety is not None and not self.safety.is_available(self.cab_id)
        return (self._emergency_active or self._power_event_active
                or self._faulted or unavailable)

    def _input_inhibited(self) -> bool:
        """Passenger input and ordinary departures are refused."""
        mode_transition = self._pending_mode in (OperatingMode.HOLD, OperatingMode.SERVICE)
        return (self._movement_inhibited() or mode_transition
                or self._recall_target is not None or self._off)

    def _is_ahead(self, floor: int, direction: Direction) -> bool:
        if self.floor is None or direction is Direction.NONE:
            return False
        return (floor - self.floor) * direction.step > 0

    def _has_service_request(self, floor: int) -> bool:
        return floor in self.pending or any(call_floor == floor for call_floor, _ in self._hall_calls)

    def _must_stop_at(self, floor: int, direction: Direction) -> bool:
        if self._turnaround_at == floor:
            return True
        if self._recall_target is not None:
            return floor == self._recall_target            # F-FIR-03
        if self._off:
            # F-SYS-04: the next scheduled stop, else the next reachable floor.
            return self._shutdown_stop is None or floor == self._shutdown_stop
        if self._force_next_stop:
            return True
        if self.mode is OperatingMode.HOLD:
            return bool(self.pending) and floor == next(iter(self.pending))
        if floor in self.pending:
            return True
        if (floor, direction) in self._hall_calls:
            return True
        return any(call_floor == floor for call_floor, _ in self._pickup_calls)

    def _needs_nonservice_stop(self, direction: Direction) -> bool:
        """Whether the next floor is needed to stop safely and reverse/idle."""
        targets = set(self.pending)
        targets.update(f for f, _ in self._hall_calls)
        if self._recall_target is not None:
            targets = {self._recall_target}                # F-FIR-04
        elif self._off and self._shutdown_stop is not None:
            targets = {self._shutdown_stop}                # F-SYS-04
        if not targets:
            return True
        if self.floor is None:
            return False
        reachable_ahead = any(
            (floor - self.floor) * direction.step > 0
            and floor not in self._passed_slowdown
            for floor in targets
        )
        return not reachable_ahead

    def _planned_direction(self) -> Direction:
        if self.floor is None:
            return Direction.NONE
        targets = set(self.pending)
        targets.update(f for f, _ in self._hall_calls)
        if not targets:
            return Direction.NONE
        if self._last_direction is not Direction.NONE:
            step = self._last_direction.step
            if any((f - self.floor) * step > 0 for f in targets):
                return self._last_direction
            if any((f - self.floor) * step < 0 for f in targets):
                return self._last_direction.opposite()
        nearest = min(targets, key=lambda f: (abs(f - self.floor), 0 if f >= self.floor else 1))
        if nearest == self.floor:
            return self._last_direction if self._last_direction is not Direction.NONE else Direction.UP
        return Direction.UP if nearest > self.floor else Direction.DOWN

    def _maybe_depart(self) -> None:
        if self.motion is not MotionState.STOPPED or self.floor is None:
            return
        if self._recall_target is not None:
            self._recall_step()                            # F-EM-03: before any mode
            return
        if self._input_inhibited() or self.mode is OperatingMode.SERVICE:
            return
        if self.mode is OperatingMode.HOLD:
            if not self.pending:
                return
            target = next(iter(self.pending))
            if target == self.floor:
                self._serve_floor(target, self._last_direction)
                return
            if self.doors.state is DoorState.OPEN:
                self.doors.close_for_travel()
                return
            if self.doors.state is not DoorState.CLOSED:
                return
            direction = Direction.UP if target > self.floor else Direction.DOWN
            self._start_movement(direction)
            return

        direction = self._planned_direction()
        if direction is Direction.NONE:
            return
        if self._has_service_request(self.floor):
            self._serve_floor(self.floor, direction)
            return
        if self.doors.state is not DoorState.CLOSED or not self._door_lock_valid:
            return
        self._start_movement(direction)

    def _start_movement(self, direction: Direction) -> bool:
        if direction is Direction.NONE or self.floor is None:
            return False
        if not self._status_known or not self._door_lock_valid or self._door_state_signal is not DoorState.CLOSED:
            return False  # F-CAB-10: require a current closed-and-locked signal
        if self.doors.state is not DoorState.CLOSED or not self.doors.is_ready_to_move():
            return False
        if not self._load_valid or self.load_kg > self.config.MAXIMUM_WEIGHT:
            return False  # F-CAB-16; fail safe on an invalid load signal
        if self._movement_inhibited():
            return False
        if self._recall_target is None and self._input_inhibited():
            return False
        if self.safety is not None:
            reason = self.safety.move_blocked_reason(self.cab_id, direction)
            if reason is not None:
                return False
        self._last_direction = direction
        self._passed_slowdown.clear()
        self._stopping_for = None
        self._turnaround_at = None
        if direction is Direction.UP:
            self.equipment.move_up(self.cab_id)
        else:
            self.equipment.move_down(self.cab_id)
        return True

    def _serve_floor(self, floor: int, arrival_direction: Direction) -> None:
        """Clear requests and open doors at a confirmed stop (F-CAB-08)."""
        if self.floor != floor or not self._in_door_zone:
            return
        if self._stopping_for is not None and self._stopping_for != floor:
            return
        if self.pending.discard(floor):
            self.equipment.set_floor_button_lamp(self.cab_id, floor, False)
            self._cancel_button_released(floor)
            self._on_event("FLOOR_STOP_SERVED", f"cab {self.cab_id}: floor {floor_label(floor)}")

        calls_here = [call for call in self._hall_calls if call[0] == floor]
        served_call_direction: Optional[Direction] = None
        for call_floor, call_direction in calls_here:
            if call_direction is arrival_direction or (call_floor, call_direction) in self._pickup_calls:
                served = True
                if self.dispatcher is not None:
                    served = self.dispatcher.on_request_served(self.cab_id, call_floor, call_direction)
                if served:
                    self._hall_calls.discard((call_floor, call_direction))
                    self._pickup_calls.discard((call_floor, call_direction))
                    served_call_direction = call_direction
                    self.equipment.set_arrival_indicator(floor, self.cab_id, call_direction, True)
                    self._arrival_indicators.add((floor, call_direction))
                    self.equipment.play_arrival_chime(
                        self.cab_id, floor, 1 if call_direction is Direction.UP else 2
                    )
        if served_call_direction is not None and served_call_direction is not arrival_direction:
            # Idle cab approached a pickup from the opposite side; after
            # boarding, travel in the passenger's requested direction.
            self._last_direction = served_call_direction
        self._just_served_stop = True
        self.equipment.announce_floor(self.cab_id, floor)
        self._refresh_displays()
        self.doors.open_for_service()
        self._notify_dispatcher()

    def _arm_leveling_timeout(self, floor: int) -> None:
        self._cancel_leveling_timeout()
        self._leveling_timer = self.clock.at(
            self.config.LEVELING_TIMEOUT,
            lambda: self._leveling_timeout(floor),
            label=f"cab{self.cab_id}-leveling-{floor}",
        )

    def _leveling_timeout(self, floor: int) -> None:
        self._leveling_timer = None
        if self._stopping_for == floor:
            self._report_stopping_fault(
                f"cab {self.cab_id}: no stopped/door-zone confirmation at floor {floor_label(floor)} within LEVELING TIMEOUT"
            )

    def _cancel_leveling_timeout(self) -> None:
        if self._leveling_timer is not None:
            self._leveling_timer.cancel()
        self._leveling_timer = None

    def _report_stopping_fault(self, detail: str) -> None:
        self._cancel_leveling_timeout()
        self._on_event("STOPPING_FAULT", detail)
        if self.safety is not None:
            self.safety.report_fault(self.cab_id, FaultKind.STOPPING_FAULT, detail)
        else:
            self._faulted = True
            self._external_fault(self.cab_id, FaultKind.STOPPING_FAULT, detail)
        self._stopping_for = None
        self._turnaround_at = None
        if self.safety is None:
            self._cancel_all_floor_stops("stopping fault")
        self._notify_dispatcher()

    # ------------------------------------------------------------------
    # door callbacks and display/message arbitration
    # ------------------------------------------------------------------

    def _on_doors_closing(self, cab_id: int) -> None:
        if self.access_control is not None:
            callback = getattr(self.access_control, "on_doors_closing", None)
            if callback is not None:
                callback(cab_id)
        for floor, direction in list(self._arrival_indicators):
            self.equipment.set_arrival_indicator(floor, self.cab_id, direction, False)
            self._arrival_indicators.discard((floor, direction))

    def _on_doors_closed(self, cab_id: int) -> None:
        if self._just_served_stop and self._load_valid and self.load_kg < self.config.EMPTY_LOAD_THRESHOLD and self.pending:
            removed = self.pending.clear()
            for floor in removed:
                self.equipment.set_floor_button_lamp(self.cab_id, floor, False)
                self._cancel_button_released(floor)
            self._on_event(
                "NUISANCE_CALLS_CANCELLED",
                f"cab {self.cab_id}: cancelled floor requests {', '.join(floor_label(f) for f in removed)} because load is below EMPTY LOAD THRESHOLD",
            )
        self._just_served_stop = False
        self._complete_pending_mode()
        self._maybe_depart()
        self._notify_dispatcher()

    def _show_door_message(self, cab_id: int, message: str) -> None:
        self.set_message("overload" if message == MESSAGE_OVERLOAD else "obstruction", message)

    def set_access_message(self, cab_id: int, message: str) -> None:
        """Callback to pass to AccessControl(show_message=...)."""
        if cab_id == self.cab_id:
            self.set_message("access", message)

    def set_message(self, source: str, message: str) -> None:
        if message:
            self._message_sources[source] = message
        else:
            self._message_sources.pop(source, None)
        self._refresh_message()

    def _refresh_displays(self) -> None:
        """F-CAB-20/21/25: update cab and landing position indicators."""
        if (self._faulted or (self.safety is not None
                              and not self.safety.is_available(self.cab_id))):
            text = "OUT OF SERVICE"
        elif self._recall_target is not None:
            text = "FIRE RECALL"                            # Table 3.5, rank 2
        elif self._off:
            text = "OUT OF SERVICE"                         # F-SYS-05
        elif self.mode is not OperatingMode.AUTO:
            text = self.mode.value
        elif self.floor is None:
            text = "UNKNOWN"
        else:
            arrow = {
                Direction.UP: "▲",
                Direction.DOWN: "▼",
                Direction.NONE: "—",
            }[self.direction]
            text = f"{floor_label(self.floor)} {arrow}"
        self.equipment.set_cab_position_display(self.cab_id, text)
        for floor in self.config.ALL_FLOORS:
            self.equipment.set_floor_display(floor, self.cab_id, text)

    def _refresh_message(self) -> None:
        safety_latched = self.safety is not None and bool(self.safety.latched(self.cab_id))
        if safety_latched and not self._in_door_zone:
            self._message_sources["safety"] = MESSAGE_ASSISTANCE
        else:
            self._message_sources.pop("safety", None)
        if not self._message_sources:
            wanted = ""
        else:
            source = max(
                self._message_sources,
                key=lambda name: self._message_priorities.get(name, 0),
            )
            wanted = self._message_sources[source]
        if wanted != self._message_shown:
            self._message_shown = wanted
            self.equipment.set_cab_message(self.cab_id, wanted)

    def _door_event(self, kind: str, detail: str) -> None:
        self._on_event(kind, detail)

    def _door_fault(self, cab_id: int, kind: FaultKind, detail: str) -> None:
        if self.safety is not None:
            self.safety.report_fault(cab_id, kind, detail)
        else:
            self._external_fault(cab_id, kind, detail)

    def cancel_floor_stops(self, cab_id: int, reason: str = "safety condition") -> None:
        """SafetyMonitor callback (F-FLT-04): cancel destinations for this cab."""
        if cab_id != self.cab_id:
            return
        self._cancel_all_floor_stops(reason)
        self._notify_dispatcher()

    def _cancel_all_floor_stops(self, reason: str) -> None:
        removed = self.pending.clear()
        for floor in removed:
            self.equipment.set_floor_button_lamp(self.cab_id, floor, False)
            self._cancel_button_released(floor)
        if removed:
            self._on_event(
                "FLOOR_STOPS_CANCELLED",
                f"cab {self.cab_id}: {', '.join(floor_label(f) for f in removed)} ({reason})",
            )

    def _notify_dispatcher(self) -> None:
        if self.dispatcher is not None:
            self.dispatcher.on_cab_state_changed(self.cab_id)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"<Cab {self.cab_id} floor={self.floor} motion={self.motion.value} "
            f"direction={self.direction.value} mode={self.mode.value} "
            f"pending={list(self.pending)} hall_calls={sorted((f, d.value) for f, d in self._hall_calls)}>"
        )
