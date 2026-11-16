"""Simulated elevator equipment — the stand-in for motors, doors and sensors.

This module is deliberately *dumb*: it obeys commands, lets simulated time
pass, and reports what happened. It makes no decisions. Every decision
belongs in the controller.

It also provides the test-control interface that the SRS references as
F-INT-12 / F-INT-13 but never defines (see ``inject_*`` / ``press_*`` /
``set_*`` methods below). Without it none of the acceptance criteria in
Section 3 can be executed.

Timing follows SRS Table 3.7:
    floor-to-floor travel   2.0 s
    stop overhead           3.0 s  (1.5 s deceleration + 1.5 s levelling)
    door opening / closing  2.0 s / 3.0 s
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .clock import (
    PRIORITY_EQUIPMENT,
    PRIORITY_FIRE,
    PRIORITY_PASSENGER,
    PRIORITY_POWER,
    PRIORITY_SAFETY,
    PRIORITY_STAFF,
    EventHandle,
    SimulationClock,
)
from .config import Config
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

TRAVEL_TIME_PER_FLOOR = 2.0
SLOWDOWN_LEAD = 0.8          # slowdown point is reported this early in a leg
DECELERATION_EXTRA = 1.5     # added to a leg once slow_down is commanded
LEVELLING_TIME = 1.5         # from reaching the floor to "stopped in door zone"
DOOR_OPEN_TIME = 2.0
DOOR_CLOSE_TIME = 3.0
DOOR_NUDGE_TIME = 6.0
HEARTBEAT_INTERVAL = 0.25    # must stay below SENSOR SIGNAL TIMEOUT (0.5 s)


@dataclass
class _CabState:
    """Everything the simulated hardware of one cab knows about itself."""

    cab_id: int
    floor: int = 0
    motion: MotionState = MotionState.STOPPED
    direction: Direction = Direction.NONE
    in_door_zone: bool = True
    door_state: DoorState = DoorState.CLOSED
    doorway: DoorwayState = DoorwayState.CLEAR
    load_kg: float = 0.0
    fault: Optional[FaultKind] = None
    emergency_stop: bool = False
    slow_down_commanded: bool = False
    valid: Dict[SignalName, bool] = field(default_factory=dict)
    _leg_arrival: Optional[EventHandle] = None
    _leg_slowdown: Optional[EventHandle] = None
    _door_timer: Optional[EventHandle] = None

    def __post_init__(self) -> None:
        if not self.valid:
            self.valid = {name: True for name in SignalName}

    def cancel_leg(self) -> None:
        for handle in (self._leg_arrival, self._leg_slowdown):
            if handle is not None:
                handle.cancel()
        self._leg_arrival = None
        self._leg_slowdown = None

    def cancel_door_timer(self) -> None:
        if self._door_timer is not None:
            self._door_timer.cancel()
        self._door_timer = None


class EquipmentSimulator(ElevatorEquipment):
    """In-memory elevator equipment driven by a :class:`SimulationClock`."""

    def __init__(
        self,
        clock: SimulationClock,
        config: Optional[Config] = None,
        observer: Optional[EquipmentObserver] = None,
        start_floors: Optional[Dict[int, int]] = None,
        heartbeat: bool = True,
    ) -> None:
        self.clock = clock
        self.config = config or Config()
        self.observer: EquipmentObserver = observer or EquipmentObserver()  # type: ignore[abstract]
        self.cabs: Dict[int, _CabState] = {}
        for cab_id in self.config.ALL_CAB_IDS:
            start = (start_floors or {}).get(cab_id, self.config.BOTTOM_FLOOR)
            self.cabs[cab_id] = _CabState(cab_id=cab_id, floor=start)

        # Outputs the EC has produced, for assertions in tests.
        self.displays: Dict[str, str] = {}
        self.lamps: Dict[str, bool] = {}
        self.buzzers: Dict[int, bool] = {}
        self.bells: Dict[int, bool] = {}
        self.staff_alerts: List[str] = []
        self.exported_records: List[object] = []
        self.export_works: bool = True
        self.announcements: List[tuple] = []

        self.fire_alarm_active: bool = False
        self.main_power: bool = True
        self.backup_power: bool = False

        if heartbeat:
            self.clock.every(
                HEARTBEAT_INTERVAL,
                self._emit_heartbeat,
                label="equipment-heartbeat",
                priority=PRIORITY_EQUIPMENT,
            )

    # ================================================================
    # helpers
    # ================================================================

    def set_observer(self, observer: EquipmentObserver) -> None:
        """Attach the controller. Call before advancing the clock."""
        self.observer = observer

    @property
    def _now(self) -> float:
        return self.clock.now

    def cab(self, cab_id: int) -> _CabState:
        try:
            return self.cabs[cab_id]
        except KeyError:
            raise ValueError(f"unknown cab {cab_id}") from None

    def status(self, cab_id: int) -> CabStatus:
        """Current snapshot of one cab's signals."""
        cab = self.cab(cab_id)
        return CabStatus(
            cab_id=cab.cab_id,
            timestamp=self._now,
            floor=cab.floor if cab.valid[SignalName.FLOOR_POSITION] else None,
            floor_valid=cab.valid[SignalName.FLOOR_POSITION],
            motion=cab.motion,
            direction=cab.direction,
            stopped_valid=cab.valid[SignalName.STOPPED_STATUS],
            in_door_zone=cab.in_door_zone,
            door_state=cab.door_state,
            door_lock_valid=cab.valid[SignalName.DOOR_LOCK],
            doorway=cab.doorway,
            doorway_valid=cab.valid[SignalName.DOORWAY],
            load_kg=cab.load_kg,
            load_valid=cab.valid[SignalName.LOAD],
            fault=cab.fault,
        )

    def _emit_heartbeat(self) -> None:
        for cab_id in self.cabs:
            self.observer.on_status_tick(self.status(cab_id))

    def _violation(self, cab_id: int, detail: str) -> None:
        """The EC issued a command the equipment must not accept.

        Reported as a fault so that interlock bugs fail loudly instead of
        silently producing impossible behaviour.
        """
        self.observer.on_fault(
            cab_id, FaultKind.PROTOCOL_VIOLATION, detail, self._now
        )

    def _movement_blocked(self, cab: _CabState) -> Optional[str]:
        if cab.emergency_stop:
            return "emergency stop is active"
        if cab.fault is not None:
            return f"cab has an active fault: {cab.fault.value}"
        if cab.door_state is not DoorState.CLOSED:
            return f"doors are {cab.door_state.value}, not closed and locked"
        if not cab.valid[SignalName.DOOR_LOCK]:
            return "door lock signal is invalid"
        if not self.main_power and not self.backup_power:
            return "no power available"
        return None

    # ================================================================
    # ElevatorEquipment — movement
    # ================================================================

    def move_up(self, cab_id: int) -> None:
        self._move(cab_id, Direction.UP)

    def move_down(self, cab_id: int) -> None:
        self._move(cab_id, Direction.DOWN)

    def _move(self, cab_id: int, direction: Direction) -> None:
        cab = self.cab(cab_id)
        reason = self._movement_blocked(cab)
        if reason is not None:
            self._violation(cab_id, f"move {direction.value} refused: {reason}")
            return
        if cab.motion is MotionState.MOVING and cab.direction is direction:
            return  # already under way
        if cab.motion is not MotionState.STOPPED and cab.direction is not direction:
            self._violation(cab_id, "direction reversal while moving (N-SAF-05)")
            return
        cab.direction = direction
        cab.motion = MotionState.MOVING
        cab.in_door_zone = False
        cab.slow_down_commanded = False
        self.observer.on_motion_started(cab_id, direction, self._now)
        self._start_leg(cab)

    def _start_leg(self, cab: _CabState) -> None:
        """One floor-to-floor leg of travel."""
        target = cab.floor + cab.direction.step
        if not self.config.BOTTOM_FLOOR <= target <= self.config.TOP_FLOOR:
            cab.motion = MotionState.STOPPED
            cab.direction = Direction.NONE
            cab.fault = FaultKind.OVERRUN
            self.observer.on_fault(
                cab.cab_id,
                FaultKind.OVERRUN,
                f"move beyond terminal floor {floor_label(cab.floor)}",
                self._now,
            )
            return

        direction = cab.direction
        cab._leg_slowdown = self.clock.at(
            TRAVEL_TIME_PER_FLOOR - SLOWDOWN_LEAD,
            lambda: self.observer.on_slowdown_point(
                cab.cab_id, target, direction, self._now
            ),
            label=f"cab{cab.cab_id}-slowdown-{target}",
            priority=PRIORITY_EQUIPMENT,
        )
        cab._leg_arrival = self.clock.at(
            TRAVEL_TIME_PER_FLOOR,
            lambda: self._arrive(cab, target),
            label=f"cab{cab.cab_id}-arrive-{target}",
            priority=PRIORITY_EQUIPMENT,
        )

    def slow_down(self, cab_id: int) -> None:
        cab = self.cab(cab_id)
        if cab.motion is not MotionState.MOVING:
            self._violation(cab_id, "slow_down while not moving")
            return
        if cab.slow_down_commanded:
            return
        cab.slow_down_commanded = True
        cab.motion = MotionState.LEVELLING
        # Deceleration lengthens the current leg.
        if cab._leg_arrival is not None:
            due = cab._leg_arrival.due
            target = cab.floor + cab.direction.step
            cab._leg_arrival.cancel()
            delay = max(0.0, due + DECELERATION_EXTRA - self._now)
            cab._leg_arrival = self.clock.at(
                delay,
                lambda: self._arrive(cab, target),
                label=f"cab{cab.cab_id}-arrive-{target}",
                priority=PRIORITY_EQUIPMENT,
            )

    def _arrive(self, cab: _CabState, target: int) -> None:
        cab.floor = target
        cab._leg_arrival = None
        cab._leg_slowdown = None
        self.observer.on_floor_reached(cab.cab_id, target, self._now)
        if cab.slow_down_commanded:
            self.clock.at(
                LEVELLING_TIME,
                lambda: self._settle(cab),
                label=f"cab{cab.cab_id}-settle-{target}",
                priority=PRIORITY_EQUIPMENT,
            )
        else:
            self._start_leg(cab)  # collective operation: keep going

    def _settle(self, cab: _CabState) -> None:
        cab.motion = MotionState.STOPPED
        cab.slow_down_commanded = False
        cab.in_door_zone = True
        self.observer.on_stopped(cab.cab_id, cab.floor, True, self._now)

    def stop(self, cab_id: int) -> None:
        cab = self.cab(cab_id)
        if cab.motion is MotionState.STOPPED:
            return
        if cab.motion is MotionState.LEVELLING:
            return  # the normal landing stop completes via _settle
        # Unplanned stop between floors (Emergency Stop, fault, power loss).
        cab.cancel_leg()
        cab.motion = MotionState.STOPPED
        cab.slow_down_commanded = False
        cab.in_door_zone = False
        self.observer.on_stopped(cab_id, cab.floor, False, self._now)

    # ================================================================
    # ElevatorEquipment — doors
    # ================================================================

    def open_doors(self, cab_id: int) -> None:
        cab = self.cab(cab_id)
        if cab.motion is not MotionState.STOPPED or not cab.in_door_zone:
            self._violation(cab_id, "open_doors outside a confirmed door zone "
                                    "(N-SAF-02)")
            return
        if cab.door_state is DoorState.OPEN:
            return
        cab.cancel_door_timer()
        cab.door_state = DoorState.OPENING
        cab._door_timer = self.clock.at(
            DOOR_OPEN_TIME,
            lambda: self._doors_open(cab),
            label=f"cab{cab_id}-doors-open",
            priority=PRIORITY_EQUIPMENT,
        )

    def _doors_open(self, cab: _CabState) -> None:
        cab.door_state = DoorState.OPEN
        cab._door_timer = None
        self.observer.on_doors_fully_open(cab.cab_id, self._now)

    def close_doors(self, cab_id: int) -> None:
        self._close(cab_id, DOOR_CLOSE_TIME, DoorState.CLOSING)

    def close_doors_nudging(self, cab_id: int) -> None:
        self._close(cab_id, DOOR_NUDGE_TIME, DoorState.NUDGING)

    def _close(self, cab_id: int, duration: float, state: DoorState) -> None:
        cab = self.cab(cab_id)
        if cab.door_state is DoorState.CLOSED:
            return
        cab.cancel_door_timer()
        cab.door_state = state
        cab._door_timer = self.clock.at(
            duration,
            lambda: self._doors_closed(cab),
            label=f"cab{cab_id}-doors-closed",
            priority=PRIORITY_EQUIPMENT,
        )

    def _doors_closed(self, cab: _CabState) -> None:
        cab._door_timer = None
        if cab.doorway is DoorwayState.OBSTRUCTED:
            # Physically blocked: the door never reports closed-and-locked.
            # The EC must notice this via DOOR OPERATION TIMEOUT (F-FLT-02).
            return
        cab.door_state = DoorState.CLOSED
        self.observer.on_doors_closed_and_locked(cab.cab_id, self._now)

    # ================================================================
    # ElevatorEquipment — displays, indicators, sound
    # ================================================================

    def set_cab_position_display(self, cab_id: int, text: str) -> None:
        self.displays[f"cab{cab_id}.position"] = text

    def set_cab_message(self, cab_id: int, message: str) -> None:
        self.displays[f"cab{cab_id}.message"] = message

    def set_floor_display(self, floor: int, cab_id: int, text: str) -> None:
        self.displays[f"floor{floor}.cab{cab_id}"] = text

    def set_arrival_indicator(
        self, floor: int, cab_id: int, direction: Direction, lit: bool
    ) -> None:
        self.lamps[f"arrival.floor{floor}.cab{cab_id}.{direction.value}"] = lit

    def set_floor_button_lamp(self, cab_id: int, floor: int, lit: bool) -> None:
        self.lamps[f"cab{cab_id}.floor{floor}"] = lit

    def set_elevator_request_lamp(
        self, floor: int, direction: Direction, lit: bool
    ) -> None:
        self.lamps[f"hall.floor{floor}.{direction.value}"] = lit

    def set_assigned_cab_indicator(
        self, floor: int, direction: Direction, cab_id: Optional[int]
    ) -> None:
        key = f"assigned.floor{floor}.{direction.value}"
        self.displays[key] = "" if cab_id is None else str(cab_id)

    def set_buzzer(self, cab_id: int, on: bool) -> None:
        self.buzzers[cab_id] = on

    def set_alarm_bell(self, cab_id: int, on: bool) -> None:
        self.bells[cab_id] = on

    def play_arrival_chime(self, cab_id: int, floor: int, times: int) -> None:
        self.announcements.append((self._now, "chime", cab_id, floor, times))

    def announce_floor(self, cab_id: int, floor: int) -> None:
        self.announcements.append((self._now, "voice", cab_id, floor, 1))

    def play_card_tone(self, cab_id: int, accepted: bool) -> None:
        self.announcements.append((self._now, "card", cab_id, accepted, 1))

    def send_staff_alert(self, message: str) -> None:
        self.staff_alerts.append(f"[{self._now:.3f}] {message}")

    def export_event_log(self, records: list) -> bool:
        if not self.export_works:
            return False
        self.exported_records.extend(records)
        return True

    # ================================================================
    # Test-control interface (the undefined F-INT-12 / F-INT-13)
    # ================================================================

    # --- passenger inputs ---

    def press_elevator_button(self, floor: int, direction: Direction) -> None:
        self.observer.on_elevator_request_button(floor, direction, True, self._now)

    def release_elevator_button(self, floor: int, direction: Direction) -> None:
        self.observer.on_elevator_request_button(floor, direction, False, self._now)

    def hold_elevator_button(
        self, floor: int, direction: Direction, seconds: float
    ) -> None:
        """Press, wait ``seconds`` of simulated time, release (F-DSP-28)."""
        self.press_elevator_button(floor, direction)
        self.clock.advance(seconds)
        self.release_elevator_button(floor, direction)

    def press_floor_button(self, cab_id: int, floor: int) -> None:
        self.observer.on_floor_request_button(cab_id, floor, True, self._now)

    def release_floor_button(self, cab_id: int, floor: int) -> None:
        self.observer.on_floor_request_button(cab_id, floor, False, self._now)

    def hold_floor_button(self, cab_id: int, floor: int, seconds: float) -> None:
        """Press, wait, release — used for cancellation (F-CAB-05)."""
        self.press_floor_button(cab_id, floor)
        self.clock.advance(seconds)
        self.release_floor_button(cab_id, floor)

    def press_open_door(self, cab_id: int, pressed: bool = True) -> None:
        self.observer.on_open_door_button(cab_id, pressed, self._now)

    def press_close_door(self, cab_id: int, pressed: bool = True) -> None:
        self.observer.on_close_door_button(cab_id, pressed, self._now)

    def press_alarm(self, cab_id: int, pressed: bool = True) -> None:
        self.observer.on_alarm_button(cab_id, pressed, self._now)

    def present_card(self, cab_id: int, credential_id: str) -> None:
        self.observer.on_card_presented(cab_id, credential_id, self._now)

    # --- staff inputs ---

    def turn_power_key(self, on: bool) -> None:
        self.observer.on_power_key(on, self._now)

    def turn_mode_key(self, cab_id: int, mode: OperatingMode) -> None:
        self.observer.on_mode_key(cab_id, mode, self._now)

    def staff_reset(self, cab_id: Optional[int], credential_id: str) -> None:
        self.observer.on_staff_reset(cab_id, credential_id, self._now)

    def reload_credential_table(self, table: dict, credential_id: str) -> None:
        """A staff member reloads the CREDENTIAL TABLE with their card (q20e)."""
        self.observer.on_credential_table_reload(table, credential_id, self._now)

    # --- physical conditions ---

    def set_load(self, cab_id: int, kg: float) -> None:
        """Set the measured cab load (F-DR-09, F-OVL-01)."""
        cab = self.cab(cab_id)
        cab.load_kg = kg
        self.observer.on_load(cab_id, kg, cab.valid[SignalName.LOAD], self._now)

    def set_doorway(self, cab_id: int, obstructed: bool) -> None:
        """Obstruct or clear the doorway (F-DR-06, F-DR-07)."""
        cab = self.cab(cab_id)
        cab.doorway = DoorwayState.OBSTRUCTED if obstructed else DoorwayState.CLEAR
        self.observer.on_doorway(cab_id, cab.doorway, self._now)

    # --- fault injection ---

    def inject_fault(
        self, cab_id: int, kind: FaultKind, detail: str = ""
    ) -> None:
        """Inject an equipment fault (3.2.8.5). Stops the cab where it is."""
        cab = self.cab(cab_id)
        cab.fault = kind
        cab.cancel_leg()
        if cab.motion is not MotionState.STOPPED:
            cab.motion = MotionState.STOPPED
            cab.in_door_zone = False
            self.observer.on_stopped(cab_id, cab.floor, False, self._now)
        self.observer.on_fault(cab_id, kind, detail, self._now)

    def clear_fault(self, cab_id: int) -> None:
        """Repair the equipment. Does NOT return the cab to service — the
        EC keeps the condition latched until a staff reset (F-FLT-06)."""
        self.cab(cab_id).fault = None

    def set_emergency_stop(self, cab_id: int, active: bool) -> None:
        """Latching Emergency Stop control (DEC-20, F-FLT-01)."""
        cab = self.cab(cab_id)
        cab.emergency_stop = active
        if active:
            cab.cancel_leg()
            if cab.motion is not MotionState.STOPPED:
                cab.motion = MotionState.STOPPED
                cab.in_door_zone = False
                self.observer.on_stopped(cab_id, cab.floor, False, self._now)
        self.observer.on_emergency_stop(cab_id, active, self._now)

    def set_signal_valid(
        self, cab_id: int, signal: SignalName, valid: bool
    ) -> None:
        """Invalidate or restore one safety signal (F-SEN-01 to F-SEN-05)."""
        cab = self.cab(cab_id)
        cab.valid[signal] = valid
        self.observer.on_signal_validity(cab_id, signal, valid, self._now)

    def place_cab_between_floors(self, cab_id: int, lower_floor: int) -> None:
        """Park a cab out of any door zone, just above ``lower_floor``.

        Needed for the evacuation criteria of F-PWR-04 and for F-ALM-03.
        """
        cab = self.cab(cab_id)
        cab.cancel_leg()
        cab.floor = lower_floor
        cab.motion = MotionState.STOPPED
        cab.in_door_zone = False
        cab.door_state = DoorState.CLOSED
        self.observer.on_stopped(cab_id, lower_floor, False, self._now)

    # --- external systems ---

    def set_fire_alarm(self, active: bool) -> None:
        """Fire Alarm System signal (F-INT-09)."""
        self.fire_alarm_active = active
        self.observer.on_fire_alarm(active, self._now)

    def send_power_event(self, event: PowerEvent) -> None:
        """Electricity System event (F-INT-10)."""
        if event is PowerEvent.MAIN_POWER_LOST:
            self.main_power = False
        elif event is PowerEvent.BACKUP_POWER_ON:
            self.backup_power = True
        elif event is PowerEvent.MAIN_POWER_RESTORED:
            self.main_power = True
            self.backup_power = False
        self.observer.on_power_event(event, self._now)
