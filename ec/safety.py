"""Safety guard, cab faults and sensor failures for every cab (WP-2).

Implements N-SAF-01 to N-SAF-08, the safety share of N-SAF-09,
F-FLT-01 to F-FLT-09 and F-SEN-01 to F-SEN-05.

Two classes, one job each:

* :class:`SafetyMonitor` listens to the equipment and keeps, per cab,
  what the safety signals say *now* and which conditions are latched.
  It answers "may this cab move / open / close?" and "is this cab
  available?", and it reacts to faults: stop, latch, staff alert,
  OUT OF SERVICE, hand the cab's work back.
* :class:`GuardedEquipment` is the only path for movement and door
  commands. It has the same interface as the real equipment, asks the
  monitor before every move, open and close, and drops a refused
  command. The cab and door logic are given ``monitor.guard``, never the
  raw equipment, so no mode, credential or scheduling rule can get
  around the check (N-SAF-06).

Wiring, done by the controller (WP-6)::

    monitor = SafetyMonitor(
        clock, equipment, config,
        is_staff=access.is_staff,                       # F-FLT-08, q20c
        on_availability_change=...,                     # cab.py / dispatcher
        cancel_floor_stops=...,                         # cab.py, F-FLT-04
        open_doors_for_release=lambda c: doors[c].open_for_service(),
        on_conditions_cleared=...,                      # doors[c].reset_fault()
        inhibitor=conditions.inhibitor,                 # WP-5, rank-1 extras
    )
    doors = DoorController(cab_id, clock, monitor.guard, config,
                           on_fault=monitor.report_fault)

Every :class:`EquipmentObserver` signal must reach the monitor *before*
any other module (then ``conditions.py``, then the rest), so that, for
example, the cab never asks to move on a "doors closed and locked"
signal the monitor has not seen yet.

A module that detects a latched condition of its own reports it with
:meth:`SafetyMonitor.report_fault`. If that condition has a cause that
can still be present, it passes ``source`` (its own latch) and
``trigger`` (is the cause still there?), and then reads the latch back
with :meth:`SafetyMonitor.fault_latched` instead of keeping a second
copy. F-OVL-03, the abnormal load condition of ``conditions.py``, is
the case this exists for (question 27)::

    monitor.report_fault(cab_id, FaultKind.EQUIPMENT_FAULT, detail,
                         source="ABNORMAL_LOAD",
                         trigger=lambda: overloaded[cab_id])
    monitor.fault_latched(cab_id, "ABNORMAL_LOAD")    # True until reset

Where the SRS leaves room we decided, and recorded the decision in
``docs/open-questions.md`` (questions 27 to 36). In short:

* Safety state is built only from live signals. At start nothing is
  known, so nothing moves until the first status report (N-SAF-08).
* Each latched condition is held on its own, with a flag saying whether
  its trigger is still active. A reset at the cab clears only the
  conditions whose trigger is gone, and only while every safety signal
  is valid (F-FLT-06, N-SAF-07, F-SEN-05).
* A refused door command is never confirmed, so the door controller
  records a door fault after DOOR OPERATION TIMEOUT. When two layers
  disagree, the outcome is always the safe state.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Dict, Iterable, List, Optional

from .clock import PRIORITY_NORMAL, PRIORITY_SAFETY, EventHandle, SimulationClock
from .config import Config
from .equipment import ElevatorEquipment, EquipmentObserver
from .signals import (
    CabStatus,
    Direction,
    DoorState,
    FaultKind,
    MotionState,
    PowerEvent,
    SignalName,
    floor_label,
)

OUT_OF_SERVICE = "OUT OF SERVICE"                                      # F-FLT-07
MESSAGE_ASSISTANCE = "OUT OF SERVICE - PRESS ALARM FOR ASSISTANCE"     # F-FLT-05


class ConditionKind(Enum):
    """The latched movement-inhibiting conditions owned here (Table 3.5, rank 1).

    Overload is rank 1 too, but it is not latched: it ends when the load
    drops (F-OVL). It is owned by ``conditions.py``; this module only
    refuses to move an overloaded cab (N-SAF-01).
    """

    EMERGENCY_STOP = "EMERGENCY_STOP"
    EQUIPMENT_FAULT = "EQUIPMENT_FAULT"
    DOOR_FAULT = "DOOR_FAULT"
    STOPPING_FAULT = "STOPPING_FAULT"
    SENSOR_FAULT = "SENSOR_FAULT"


_CONDITION_OF_FAULT = {
    FaultKind.EMERGENCY_STOP: ConditionKind.EMERGENCY_STOP,
    FaultKind.DOOR_FAULT: ConditionKind.DOOR_FAULT,
    FaultKind.STOPPING_FAULT: ConditionKind.STOPPING_FAULT,
}   # every other FaultKind is an EQUIPMENT_FAULT

#: F-FLT-09: after a reset that clears one of these, the doors are cycled
#: once before the cab is released.
_DOOR_CHECK_AFTER = (ConditionKind.DOOR_FAULT, ConditionKind.STOPPING_FAULT)

_KEY_EMERGENCY_STOP = "EMERGENCY_STOP"


def fault_latch_key(kind: FaultKind, source: Optional[str] = None) -> str:
    """The latch key for a fault: one latch per ``source``, else per kind."""
    return f"FAULT:{source}" if source else f"FAULT:{kind.value}"

_KEY_STALE = "SENSOR:STALE"
_KEY_CONTRADICTORY = "SENSOR:CONTRADICTORY"


@dataclass
class LatchedCondition:
    """One latched condition of one cab (F-FLT-06).

    ``trigger_active`` says whether whatever caused it is still present.
    Even when it is False, the condition stays latched until an
    authorized staff reset at the cab (F-FLT-08, F-SEN-05).
    """

    key: str
    kind: ConditionKind
    detail: str
    since: float
    trigger_active: bool = True
    fault: Optional[FaultKind] = None       # equipment or EC-detected fault
    signal: Optional[SignalName] = None     # invalid sensor signal
    #: For a fault reported by another module: is its cause still there?
    trigger: Optional[Callable[[], bool]] = field(
        default=None, repr=False, compare=False
    )

    def describe(self) -> str:
        return f"{self.kind.value} ({self.detail})" if self.detail else self.kind.value


@dataclass(frozen=True)
class SafetyRecord:
    """One entry for the event log (WP-6 connects ``record`` to it)."""

    time: float
    kind: str
    cab_id: Optional[int]
    detail: str


@dataclass
class _CabSafety:
    """What the monitor knows about one cab. Built only from live signals."""

    cab_id: int
    known: bool = False                      # a status report since start
    stale: bool = False                      # F-SEN-01 timeout ran out
    watchdog: Optional[EventHandle] = None
    valid: Dict[SignalName, bool] = field(
        default_factory=lambda: {name: False for name in SignalName}
    )
    floor: Optional[int] = None
    motion: MotionState = MotionState.STOPPED
    direction: Direction = Direction.NONE
    in_door_zone: bool = False
    door_state: DoorState = DoorState.UNKNOWN
    load_kg: float = 0.0
    equipment_fault: Optional[FaultKind] = None
    emergency_stop: bool = False
    contradiction: Optional[str] = None

    commanded: Direction = Direction.NONE    # last move sent, until stopped
    door_command: Optional[str] = None       # "open" / "close" until confirmed

    latches: Dict[str, LatchedCondition] = field(default_factory=dict)
    door_check: Optional[str] = None         # F-FLT-09: waiting/opening/closing
    door_check_timer: Optional[EventHandle] = None

    available: bool = False
    out_of_service_shown: bool = False
    message: str = ""                        # what we last wrote to the cab
    release_requested: bool = False          # UC-11 step 5 done once


class SafetyMonitor(EquipmentObserver):
    """Safety state, latched conditions and recovery for every cab."""

    def __init__(
        self,
        clock: SimulationClock,
        equipment: ElevatorEquipment,
        config: Optional[Config] = None,
        *,
        is_staff: Optional[Callable[[str], bool]] = None,
        record: Optional[Callable[[SafetyRecord], None]] = None,
        on_availability_change: Optional[Callable[[int, bool], None]] = None,
        cancel_floor_stops: Optional[Callable[[int, str], None]] = None,
        open_doors_for_release: Optional[Callable[[int], object]] = None,
        on_conditions_cleared: Optional[
            Callable[[int, List[ConditionKind]], None]
        ] = None,
        inhibitor: Optional[Callable[[int], Optional[str]]] = None,
        show_message: Optional[Callable[[int, str], None]] = None,
    ) -> None:
        self.clock = clock
        self.equipment = equipment
        self.config = config or Config()

        # Without a staff check every reset is rejected: fail secure.
        self._is_staff = is_staff or (lambda credential_id: False)
        self._record_sink = record or (lambda rec: None)
        self._on_availability_change = on_availability_change or (
            lambda cab_id, available: None
        )
        self._cancel_floor_stops = cancel_floor_stops or (
            lambda cab_id, reason: None
        )
        self._open_doors_for_release = open_doors_for_release
        self._on_conditions_cleared = on_conditions_cleared or (
            lambda cab_id, kinds: None
        )
        # Hook for conditions.py (WP-5): any further movement-inhibiting
        # condition it holds, as a reason string, or None.
        self._inhibitor = inhibitor or (lambda cab_id: None)
        # The cab message display has one arbiter (cab.py, question 41);
        # the controller routes this module's message into it.
        self._show_message = show_message or self.equipment.set_cab_message

        self.main_power: bool = True
        self.backup_power: bool = False
        self.records: List[SafetyRecord] = []
        self._cabs: Dict[int, _CabSafety] = {
            cab_id: _CabSafety(cab_id) for cab_id in self.config.ALL_CAB_IDS
        }
        #: The only door and movement path the cab and door logic may use.
        self.guard = GuardedEquipment(equipment, self)

    # ==================================================================
    # questions other modules ask
    # ==================================================================

    def is_available(self, cab_id: int) -> bool:
        """False while the cab may not take passengers (Table 5, F-FLT-01).

        cab.py reports this as ``in_service``; the dispatcher then hands
        the cab's Elevator Requests to another cab (F-FLT-03).
        """
        return self._cab(cab_id).available

    def latched(self, cab_id: int) -> List[LatchedCondition]:
        """The conditions currently latched for ``cab_id``."""
        return list(self._cab(cab_id).latches.values())

    def fault_latched(
        self, cab_id: int, source: str, kind: FaultKind = FaultKind.EQUIPMENT_FAULT
    ) -> bool:
        """Is the fault reported under ``source`` still latched?

        Lets the reporting module read the one latch back instead of
        holding a second copy that a reset could leave out of step.
        """
        return fault_latch_key(kind, source) in self._cab(cab_id).latches

    def move_blocked_reason(self, cab_id: int, direction: Direction) -> Optional[str]:
        """Why a move command must not be issued now, or None (N-SAF-01).

        Each prerequisite of N-SAF-01 is its own check, so each can be
        falsified on its own, as the acceptance criterion asks. Every
        failed check is named, not only the first.
        """
        s = self._cab(cab_id)
        if direction is Direction.NONE:
            return "a move needs a direction"
        return self._reasons(s, (
            self._no_current_signals,
            self._doors_not_closed_and_locked,
            self._load_not_acceptable,
            self._position_invalid,
            self._stopped_status_invalid,
            self._power_insufficient,
            self._inhibiting_condition_active,
            lambda cab: self._direction_change_unconfirmed(cab, direction),
        ))

    def open_blocked_reason(self, cab_id: int) -> Optional[str]:
        """Why an open command must not be issued now, or None (N-SAF-02)."""
        return self._reasons(self._cab(cab_id), (
            self._no_current_signals,
            self._not_at_landing,
            self._door_fault_latched,
        ))

    def close_blocked_reason(self, cab_id: int) -> Optional[str]:
        """Why a close command must not be issued now, or None."""
        return self._reasons(self._cab(cab_id), (
            self._no_current_signals,
            self._door_fault_latched,
            self._doorway_sensor_invalid,
            self._open_in_progress,
        ))

    @staticmethod
    def _reasons(
        s: _CabSafety, checks: Iterable[Callable[[_CabSafety], Optional[str]]]
    ) -> Optional[str]:
        found = [reason for reason in (check(s) for check in checks) if reason]
        return "; ".join(found) if found else None

    # ==================================================================
    # the prerequisites, one method each
    # ==================================================================

    def _no_current_signals(self, s: _CabSafety) -> Optional[str]:
        """N-SAF-08: stored state never authorizes anything."""
        if not s.known:
            return "no current safety signals since start (N-SAF-08)"
        if s.stale:
            return "safety signals not refreshed within SENSOR SIGNAL TIMEOUT (F-SEN-01)"
        return None

    def _doors_not_closed_and_locked(self, s: _CabSafety) -> Optional[str]:
        """N-SAF-01, F-DR-11: valid and active closed-and-locked confirmation."""
        if not s.valid[SignalName.DOOR_LOCK]:
            return "door lock signal invalid (N-SAF-01, F-SEN-02)"
        if s.door_state is not DoorState.CLOSED:
            return f"doors are {s.door_state.value}, not closed and locked (N-SAF-01)"
        return None

    def _load_not_acceptable(self, s: _CabSafety) -> Optional[str]:
        """N-SAF-01, F-SEN-04: an invalid reading is never "zero load"."""
        if not s.valid[SignalName.LOAD]:
            return "load reading invalid (N-SAF-01, F-SEN-04)"
        if s.load_kg > self.config.MAXIMUM_WEIGHT:            # F-OVL-01
            return "load above MAXIMUM WEIGHT (N-SAF-01)"
        return None

    def _position_invalid(self, s: _CabSafety) -> Optional[str]:
        """N-SAF-01, F-SEN-02."""
        if not s.valid[SignalName.FLOOR_POSITION] or s.floor is None:
            return "floor position invalid (N-SAF-01, F-SEN-02)"
        return None

    def _stopped_status_invalid(self, s: _CabSafety) -> Optional[str]:
        """F-SEN-02."""
        if not s.valid[SignalName.STOPPED_STATUS]:
            return "stopped status invalid (F-SEN-02)"
        return None

    def _power_insufficient(self, s: _CabSafety) -> Optional[str]:
        """N-SAF-01. Main power, or backup power once it is on (question 31)."""
        if not (self.main_power or self.backup_power):
            return "power insufficient (N-SAF-01)"
        return None

    def _inhibiting_condition_active(self, s: _CabSafety) -> Optional[str]:
        """N-SAF-01, N-SAF-07, N-SAF-09: any latched or outside condition."""
        if s.latches:
            names = ", ".join(c.describe() for c in s.latches.values())
            return f"latched: {names} (N-SAF-01, F-FLT-06)"
        if s.door_check is not None:
            return "door check after staff reset not finished (F-FLT-09)"
        return self._inhibitor(s.cab_id)

    def _direction_change_unconfirmed(
        self, s: _CabSafety, direction: Direction
    ) -> Optional[str]:
        """N-SAF-03, N-SAF-05: reverse only after a confirmed stop."""
        current = s.commanded
        if current is Direction.NONE and s.motion is not MotionState.STOPPED:
            current = s.direction
        if current is not Direction.NONE and current is not direction:
            return (f"travel {current.value} not confirmed stopped; a reversal "
                    "needs stopped status first (N-SAF-03, N-SAF-05)")
        return None

    def _at_landing(self, s: _CabSafety) -> bool:
        """Stopped status, door-zone confirmation and door signals all valid."""
        return self._no_current_signals(s) is None and self._not_at_landing(s) is None

    def _not_at_landing(self, s: _CabSafety) -> Optional[str]:
        """N-SAF-02 and F-FLT-05."""
        if not s.valid[SignalName.STOPPED_STATUS]:
            return "stopped status invalid (N-SAF-02, F-FLT-05)"
        if s.motion is not MotionState.STOPPED:
            return "cab not confirmed stationary (N-SAF-02)"
        if not s.in_door_zone:
            return "cab outside a confirmed door zone (N-SAF-02)"
        if not s.valid[SignalName.DOOR_LOCK]:
            return "door-control signals invalid (F-FLT-05)"
        return None

    def _door_fault_latched(self, s: _CabSafety) -> Optional[str]:
        """F-FLT-02: no automatic door retries after a door fault."""
        if any(c.kind is ConditionKind.DOOR_FAULT for c in s.latches.values()):
            return "door fault latched; automatic door operation ceased (F-FLT-02)"
        return None

    def _doorway_sensor_invalid(self, s: _CabSafety) -> Optional[str]:
        """F-SEN-03: no closing without a valid Door Way Sensor."""
        if not s.valid[SignalName.DOORWAY]:
            return "Door Way Sensor invalid (F-SEN-03)"
        return None

    def _open_in_progress(self, s: _CabSafety) -> Optional[str]:
        """N-SAF-04: a close never overrides an open that is still running."""
        if s.door_command == "open":
            return "an open command is still in progress (N-SAF-04)"
        return None

    # ==================================================================
    # signals from the equipment (EquipmentObserver)
    # ==================================================================

    def on_status_tick(self, status: CabStatus) -> None:
        """The periodic refresh of every safety signal (F-SEN-01, DEC-18)."""
        s = self._cab(status.cab_id)
        s.known = True
        s.stale = False
        self._arm_watchdog(s)

        s.valid[SignalName.FLOOR_POSITION] = status.floor_valid
        s.valid[SignalName.STOPPED_STATUS] = status.stopped_valid
        s.valid[SignalName.DOOR_LOCK] = status.door_lock_valid
        s.valid[SignalName.LOAD] = status.load_valid
        s.valid[SignalName.DOORWAY] = status.doorway_valid
        for signal in self._explicitly_invalid(status):
            s.valid[signal] = False

        s.floor = status.floor
        s.motion = status.motion
        s.direction = status.direction
        s.in_door_zone = status.in_door_zone
        s.door_state = status.door_state
        s.load_kg = status.load_kg
        s.equipment_fault = status.fault
        s.contradiction = self._contradiction(status)

        # A confirmed end state closes the door command it belongs to.
        if (s.door_command == "open" and s.door_state is DoorState.OPEN) or (
            s.door_command == "close" and s.door_state is DoorState.CLOSED
        ):
            s.door_command = None
        self._evaluate(s)

    def on_floor_reached(self, cab_id: int, floor: int, at: float = 0.0) -> None:
        self._cab(cab_id).floor = floor

    def on_stopped(
        self, cab_id: int, floor: Optional[int], in_door_zone: bool, at: float = 0.0
    ) -> None:
        """Confirmed stop: a reversal is allowed from now on (N-SAF-05)."""
        s = self._cab(cab_id)
        s.motion = MotionState.STOPPED
        s.commanded = Direction.NONE
        s.in_door_zone = in_door_zone
        if floor is not None:
            s.floor = floor
        self._evaluate(s)

    def on_motion_started(self, cab_id: int, direction: Direction, at: float = 0.0) -> None:
        s = self._cab(cab_id)
        s.motion = MotionState.MOVING
        s.direction = direction
        s.in_door_zone = False
        if s.latches:
            self._withdraw_movement(s)        # never let a latched cab travel
        self._evaluate(s)

    def on_doors_fully_open(self, cab_id: int, at: float = 0.0) -> None:
        s = self._cab(cab_id)
        s.door_state = DoorState.OPEN
        if s.door_command == "open":
            s.door_command = None
        if s.motion is not MotionState.STOPPED:
            s.contradiction = "doors reported fully open while the cab is moving"
        if s.door_check == "opening":
            self._door_check_step(s, "closing")
        self._evaluate(s)

    def on_doors_closed_and_locked(self, cab_id: int, at: float = 0.0) -> None:
        s = self._cab(cab_id)
        s.door_state = DoorState.CLOSED
        if s.door_command == "close":
            s.door_command = None
        if s.door_check == "closing":
            self._cancel_door_check(s)
            self._record("DOOR_CHECK_PASSED", cab_id,
                         f"cab {cab_id}: door cycle after reset completed (F-FLT-09)")
        self._evaluate(s)

    def on_load(self, cab_id: int, kg: float, valid: bool, at: float = 0.0) -> None:
        """F-SEN-04: an invalid reading is a sensor fault, never zero load."""
        s = self._cab(cab_id)
        s.load_kg = kg
        s.valid[SignalName.LOAD] = valid and not (math.isnan(kg) or kg < 0)
        if not s.valid[SignalName.LOAD]:
            self._latch_sensor(s, SignalName.LOAD)
        self._evaluate(s)

    def on_signal_validity(
        self, cab_id: int, signal: SignalName, valid: bool, at: float = 0.0
    ) -> None:
        """F-SEN-01: an explicitly invalid signal is a sensor fault."""
        s = self._cab(cab_id)
        s.valid[signal] = valid
        if not valid:
            self._latch_sensor(s, signal)
        self._evaluate(s)

    def on_fault(self, cab_id: int, kind: FaultKind, detail: str, at: float = 0.0) -> None:
        """F-FLT-01: an equipment-reported fault."""
        s = self._cab(cab_id)
        s.equipment_fault = kind
        self._latch_fault(s, kind, detail)
        self._evaluate(s)

    def report_fault(
        self,
        cab_id: int,
        kind: FaultKind,
        detail: str = "",
        *,
        source: Optional[str] = None,
        trigger: Optional[Callable[[], bool]] = None,
    ) -> None:
        """A fault the EC itself detected, e.g. F-FLT-02 in ``doors.py``.

        With only the first three arguments it matches ``DoorController``'s
        ``on_fault`` callback. Such a fault has no live cause the monitor
        can see, so the next authorized reset clears it (question 32).

        ``source`` gives the fault its own latch, so it is neither merged
        with an equipment fault of the same kind nor cleared with it.
        ``trigger`` says whether its cause is still present; while it
        returns True a staff reset keeps the latch (F-FLT-06, N-SAF-07).
        F-OVL-03 uses both: the abnormal load latch must survive a reset
        for as long as the cab is still overloaded.
        """
        s = self._cab(cab_id)
        self._latch_fault(s, kind, detail, source=source, trigger=trigger)
        self._evaluate(s)

    def on_emergency_stop(self, cab_id: int, active: bool, at: float = 0.0) -> None:
        """F-FLT-01, F-FLT-06: the latching Emergency Stop control (DEC-20)."""
        s = self._cab(cab_id)
        s.emergency_stop = active
        if active:
            self._latch(s, _KEY_EMERGENCY_STOP, ConditionKind.EMERGENCY_STOP,
                        "Emergency Stop activated")
        else:
            self._record("EMERGENCY_STOP_CLEARED", cab_id,
                         f"cab {cab_id}: control cleared; stays latched until "
                         "an authorized staff reset (F-FLT-06)")
        self._evaluate(s)

    def on_power_event(self, event: PowerEvent, at: float = 0.0) -> None:
        """Power for the N-SAF-01 check. Evacuation itself is out of scope."""
        if event is PowerEvent.MAIN_POWER_LOST:
            self.main_power = False
        elif event is PowerEvent.BACKUP_POWER_ON:
            self.backup_power = True
        elif event is PowerEvent.MAIN_POWER_RESTORED:
            self.main_power = True
            self.backup_power = False
        self._record("POWER", None, event.value)

    def on_staff_reset(
        self, cab_id: Optional[int], credential_id: str, at: float = 0.0
    ) -> None:
        """F-FLT-06, F-FLT-08, N-SAF-07: an authorized reset at one cab.

        The staff key is implied by the signal (N-SEC-01); the staff card
        is ``credential_id``. A reset clears only the conditions whose
        trigger is gone, and only while every safety signal is valid.
        """
        credential = (credential_id or "").strip()
        shown = credential or "-"
        if cab_id is None:
            # Other modules may act on it (F-FIR-08 in conditions.py); only
            # the cab-level latches held here are left untouched.
            self._record("STAFF_RESET_NOT_APPLIED", None,
                         f"all-cabs reset (credential {shown}): cab-level "
                         "latches are not cleared by it; each needs a reset "
                         "at that cab (F-FLT-08)")
            return
        s = self._cab(cab_id)
        if not credential or not self._is_staff(credential):
            self._record("STAFF_RESET_REJECTED", cab_id,
                         f"cab {cab_id}: staff key without a valid staff card "
                         f"(credential {shown}) (F-FLT-08)")
            return
        if not s.latches:
            self._record("STAFF_RESET", cab_id,
                         f"cab {cab_id}: credential {credential}; nothing latched")
            return

        problem = self._signals_problem(s)
        cleared: List[LatchedCondition] = []
        kept: List[str] = []
        for key, condition in list(s.latches.items()):
            condition.trigger_active = self._trigger_active(s, condition)
            if condition.trigger_active:
                kept.append(f"{condition.describe()}: still active")
            elif problem is not None:
                kept.append(f"{condition.describe()}: {problem}")
            else:
                cleared.append(condition)
                del s.latches[key]

        self._record(
            "STAFF_RESET", cab_id,
            f"cab {cab_id}: credential {credential}; cleared: "
            f"{', '.join(c.describe() for c in cleared) or 'none'}; "
            f"still latched: {'; '.join(kept) or 'none'}",
        )
        if cleared:
            kinds = [c.kind for c in cleared]
            if ConditionKind.DOOR_FAULT in kinds:
                s.door_command = None
            if not s.latches and s.motion is MotionState.STOPPED:
                s.commanded = Direction.NONE
            if not s.latches and any(k in _DOOR_CHECK_AFTER for k in kinds):
                s.door_check = "waiting"
                self._record("DOOR_CHECK_REQUIRED", cab_id,
                             f"cab {cab_id}: one door cycle before release (F-FLT-09)")
            self._on_conditions_cleared(cab_id, kinds)
        self._evaluate(s)

    # ==================================================================
    # called by GuardedEquipment
    # ==================================================================

    def _note_move(self, cab_id: int, direction: Direction) -> None:
        self._cab(cab_id).commanded = direction

    def _note_door_command(self, cab_id: int, command: str) -> None:
        # The command itself is known at once; the next status report
        # would only show it up to one heartbeat later.
        s = self._cab(cab_id)
        s.door_command = command
        s.door_state = DoorState.OPENING if command == "open" else DoorState.CLOSING

    def _refused(self, cab_id: int, command: str, reason: str) -> None:
        self._record("COMMAND_REFUSED", cab_id, f"cab {cab_id}: {command} refused: {reason}")

    # ==================================================================
    # classification (F-SEN-01)
    # ==================================================================

    def _explicitly_invalid(self, status: CabStatus) -> List[SignalName]:
        """Values that are flagged valid but cannot be (question 28)."""
        bad = []
        if status.floor_valid and (
            status.floor is None
            or not self.config.BOTTOM_FLOOR <= status.floor <= self.config.TOP_FLOOR
        ):
            bad.append(SignalName.FLOOR_POSITION)
        if status.load_valid and (math.isnan(status.load_kg) or status.load_kg < 0):
            bad.append(SignalName.LOAD)
        return bad

    @staticmethod
    def _contradiction(status: CabStatus) -> Optional[str]:
        """Signal combinations that cannot all be true (question 28)."""
        moving = status.motion is not MotionState.STOPPED
        if moving and status.door_lock_valid and status.door_state is not DoorState.CLOSED:
            return (f"cab {status.motion.value} while doors report "
                    f"{status.door_state.value}")
        if status.door_lock_valid and status.door_state is DoorState.UNKNOWN:
            return "door lock reported valid without a door state"
        return None

    def _signals_problem(self, s: _CabSafety) -> Optional[str]:
        """F-FLT-06: "the required safety signals are valid"."""
        reason = self._no_current_signals(s)
        if reason is not None:
            return reason
        invalid = [name.value for name, ok in s.valid.items() if not ok]
        if invalid:
            return f"invalid signals: {', '.join(invalid)}"
        if s.contradiction is not None:
            return f"contradictory signals: {s.contradiction}"
        return None

    # ==================================================================
    # latching (F-FLT-01, F-FLT-06, F-SEN-02)
    # ==================================================================

    def _latch_fault(
        self,
        s: _CabSafety,
        kind: FaultKind,
        detail: str,
        source: Optional[str] = None,
        trigger: Optional[Callable[[], bool]] = None,
    ) -> None:
        condition = _CONDITION_OF_FAULT.get(kind, ConditionKind.EQUIPMENT_FAULT)
        if not detail and condition.value != kind.value:
            detail = kind.value                     # e.g. EQUIPMENT_FAULT (OVERRUN)
        self._latch(s, fault_latch_key(kind, source), condition, detail,
                    fault=kind, trigger=trigger)

    def _latch_sensor(self, s: _CabSafety, signal: SignalName) -> None:
        self._latch(s, f"SENSOR:{signal.value}", ConditionKind.SENSOR_FAULT,
                    f"{signal.value} signal invalid", signal=signal)

    def _latch(
        self,
        s: _CabSafety,
        key: str,
        kind: ConditionKind,
        detail: str,
        fault: Optional[FaultKind] = None,
        signal: Optional[SignalName] = None,
        trigger: Optional[Callable[[], bool]] = None,
    ) -> None:
        existing = s.latches.get(key)
        if existing is not None:
            existing.trigger_active = True
            if trigger is not None:
                existing.trigger = trigger
            return
        condition = LatchedCondition(key, kind, detail, self.clock.now,
                                     fault=fault, signal=signal, trigger=trigger)
        s.latches[key] = condition
        self._cancel_door_check(s)
        self._record("CONDITION_LATCHED", s.cab_id,
                     f"cab {s.cab_id}: {condition.describe()}")
        stamp = self.clock.now_datetime().strftime("%Y-%m-%d %H:%M:%S")
        self.equipment.send_staff_alert(                  # F-FLT-07
            f"cab {s.cab_id} OUT OF SERVICE: {condition.describe()} at {stamp}"
        )
        # Last, because the equipment may answer the stop with a signal.
        self._withdraw_movement(s)                        # F-FLT-01, F-SEN-02

    def _withdraw_movement(self, s: _CabSafety) -> None:
        """Stop is always allowed; it never passes through the guard."""
        self.equipment.stop(s.cab_id)

    def _trigger_active(self, s: _CabSafety, c: LatchedCondition) -> bool:
        """Is whatever caused ``c`` still present? (F-FLT-06, F-SEN-05)"""
        if c.trigger is not None:
            return bool(c.trigger())        # reported by another module
        if c.key == _KEY_EMERGENCY_STOP:
            return s.emergency_stop
        if c.fault is not None:
            return s.equipment_fault is c.fault
        if c.key == _KEY_STALE:
            return s.stale
        if c.key == _KEY_CONTRADICTORY:
            return s.contradiction is not None
        if c.signal is not None:
            return not s.valid[c.signal]
        return False

    def _evaluate(self, s: _CabSafety) -> None:
        """Latch what the current signals show, then bring outputs up to date."""
        if s.known:
            for signal, ok in s.valid.items():
                if not ok:
                    self._latch_sensor(s, signal)            # F-SEN-01, F-SEN-02
        if s.contradiction is not None:
            self._latch(s, _KEY_CONTRADICTORY, ConditionKind.SENSOR_FAULT,
                        f"contradictory signals: {s.contradiction}")
        if s.equipment_fault is not None:
            self._latch_fault(s, s.equipment_fault, "")
        for condition in s.latches.values():
            condition.trigger_active = self._trigger_active(s, condition)
        self._advance_door_check(s)
        self._refresh(s)

    # ==================================================================
    # sensor timeout (F-SEN-01)
    # ==================================================================

    def _arm_watchdog(self, s: _CabSafety) -> None:
        # PRIORITY_NORMAL, not SAFETY: a report that arrives exactly at the
        # deadline runs first and counts as "within" the timeout.
        if s.watchdog is not None:
            s.watchdog.cancel()
        s.watchdog = self.clock.at(
            self.config.SENSOR_SIGNAL_TIMEOUT,
            lambda: self._on_signals_stale(s.cab_id),
            label=f"cab{s.cab_id}-sensor-timeout",
            priority=PRIORITY_NORMAL,
        )

    def _on_signals_stale(self, cab_id: int) -> None:
        s = self._cab(cab_id)
        s.watchdog = None
        s.stale = True
        self._latch(s, _KEY_STALE, ConditionKind.SENSOR_FAULT,
                    "safety signals not refreshed within SENSOR SIGNAL TIMEOUT "
                    f"({self.config.SENSOR_SIGNAL_TIMEOUT:g} s)")
        self._evaluate(s)

    # ==================================================================
    # door check after reset (F-FLT-09)
    # ==================================================================

    def _advance_door_check(self, s: _CabSafety) -> None:
        """Start the cycle once the cab is empty and stationary at a landing."""
        if s.door_check != "waiting" or s.latches or not self._at_landing(s):
            return
        empty = (s.valid[SignalName.LOAD]
                 and s.load_kg < self.config.EMPTY_LOAD_THRESHOLD)
        if not empty:
            return
        if s.door_state is DoorState.OPEN:
            self._door_check_step(s, "closing")
        else:
            self._door_check_step(s, "opening")

    def _door_check_step(self, s: _CabSafety, step: str) -> None:
        s.door_check = step
        if s.door_check_timer is not None:
            s.door_check_timer.cancel()
        s.door_check_timer = self.clock.at(
            self.config.DOOR_OPERATION_TIMEOUT,
            lambda: self._on_door_check_timeout(s.cab_id, step),
            label=f"cab{s.cab_id}-door-check-{step}",
            priority=PRIORITY_SAFETY,
        )
        if step == "opening":
            self.guard.open_doors(s.cab_id)
        else:
            self.guard.close_doors(s.cab_id)

    def _on_door_check_timeout(self, cab_id: int, step: str) -> None:
        s = self._cab(cab_id)
        s.door_check_timer = None
        if s.door_check != step:
            return
        self.report_fault(
            cab_id, FaultKind.DOOR_FAULT,
            f"door check after reset: {step} not confirmed within "
            f"DOOR OPERATION TIMEOUT (F-FLT-09)",
        )

    def _cancel_door_check(self, s: _CabSafety) -> None:
        s.door_check = None
        if s.door_check_timer is not None:
            s.door_check_timer.cancel()
            s.door_check_timer = None

    # ==================================================================
    # outputs: displays, message, release, availability
    # ==================================================================

    def _refresh(self, s: _CabSafety) -> None:
        inhibited = bool(s.latches) or s.door_check is not None

        # F-FLT-07, F-CAB-25: OUT OF SERVICE on the cab and every landing.
        if inhibited and not s.out_of_service_shown:
            s.out_of_service_shown = True
            self._show_on_all_displays(s.cab_id, OUT_OF_SERVICE)
        elif not inhibited and s.out_of_service_shown:
            s.out_of_service_shown = False
            # Neutral text until cab.py writes floor and direction again.
            label = floor_label(s.floor) if s.floor is not None else ""
            self._show_on_all_displays(s.cab_id, label)

        # F-FLT-05, F-ALM-03, DEC-23: assistance message off a landing.
        wanted = MESSAGE_ASSISTANCE if inhibited and not self._at_landing(s) else ""
        if wanted != s.message:
            self._show_message(s.cab_id, wanted)
            s.message = wanted

        # UC-11 step 5, F-FLT-05: let passengers out at a landing, once.
        if (
            s.latches
            and not s.release_requested
            and s.door_state not in (DoorState.OPEN, DoorState.OPENING)
            and self.open_blocked_reason(s.cab_id) is None
        ):
            s.release_requested = True
            self._record("DOORS_OPENED_FOR_RELEASE", s.cab_id,
                         f"cab {s.cab_id}: stopped at a landing, doors opened (F-FLT-05)")
            if self._open_doors_for_release is not None:
                self._open_doors_for_release(s.cab_id)
            else:
                self.guard.open_doors(s.cab_id)

        available = s.known and not s.stale and not inhibited
        if available != s.available:
            s.available = available
            if available:
                s.release_requested = False
                self._record("CAB_AVAILABLE", s.cab_id, f"cab {s.cab_id} in service")
            else:
                reason = ", ".join(c.describe() for c in s.latches.values())
                self._record("CAB_UNAVAILABLE", s.cab_id,
                             f"cab {s.cab_id} out of service: {reason}")
                self._cancel_floor_stops(s.cab_id, reason)      # F-FLT-04
            self._on_availability_change(s.cab_id, available)  # F-FLT-03

    def _show_on_all_displays(self, cab_id: int, text: str) -> None:
        self.equipment.set_cab_position_display(cab_id, text)
        for floor in self.config.ALL_FLOORS:
            self.equipment.set_floor_display(floor, cab_id, text)

    # ==================================================================
    # helpers
    # ==================================================================

    def _record(self, kind: str, cab_id: Optional[int], detail: str) -> None:
        rec = SafetyRecord(self.clock.now, kind, cab_id, detail)
        self.records.append(rec)
        self._record_sink(rec)

    def _cab(self, cab_id: int) -> _CabSafety:
        try:
            return self._cabs[cab_id]
        except KeyError:
            raise ValueError(f"unknown cab {cab_id}") from None


class GuardedEquipment(ElevatorEquipment):
    """The one path for movement and door commands (N-SAF-01 to N-SAF-06).

    Move, open and close are checked by the monitor first; a refused
    command is dropped and recorded. ``stop`` and ``slow_down`` are always
    allowed. Displays, lamps and sounds pass straight through.
    """

    def __init__(self, equipment: ElevatorEquipment, monitor: SafetyMonitor) -> None:
        self._equipment = equipment
        self._monitor = monitor

    # --- movement ---

    def move_up(self, cab_id: int) -> None:
        self._move(cab_id, Direction.UP)

    def move_down(self, cab_id: int) -> None:
        self._move(cab_id, Direction.DOWN)

    def _move(self, cab_id: int, direction: Direction) -> None:
        reason = self._monitor.move_blocked_reason(cab_id, direction)
        if reason is not None:
            self._monitor._refused(cab_id, f"move {direction.value}", reason)
            return
        self._monitor._note_move(cab_id, direction)
        if direction is Direction.UP:
            self._equipment.move_up(cab_id)
        else:
            self._equipment.move_down(cab_id)

    def slow_down(self, cab_id: int) -> None:
        self._equipment.slow_down(cab_id)

    def stop(self, cab_id: int) -> None:
        self._equipment.stop(cab_id)

    # --- doors ---

    def open_doors(self, cab_id: int) -> None:
        reason = self._monitor.open_blocked_reason(cab_id)
        if reason is not None:
            self._monitor._refused(cab_id, "open doors", reason)
            return
        self._monitor._note_door_command(cab_id, "open")
        self._equipment.open_doors(cab_id)

    def close_doors(self, cab_id: int) -> None:
        if self._close_allowed(cab_id, "close doors"):
            self._equipment.close_doors(cab_id)

    def close_doors_nudging(self, cab_id: int) -> None:
        if self._close_allowed(cab_id, "close doors (nudging)"):
            self._equipment.close_doors_nudging(cab_id)

    def _close_allowed(self, cab_id: int, command: str) -> bool:
        reason = self._monitor.close_blocked_reason(cab_id)
        if reason is not None:
            self._monitor._refused(cab_id, command, reason)
            return False
        self._monitor._note_door_command(cab_id, "close")
        return True

    # --- everything else passes straight through ---

    def set_cab_position_display(self, cab_id: int, text: str) -> None:
        self._equipment.set_cab_position_display(cab_id, text)

    def set_cab_message(self, cab_id: int, message: str) -> None:
        self._equipment.set_cab_message(cab_id, message)

    def set_floor_display(self, floor: int, cab_id: int, text: str) -> None:
        self._equipment.set_floor_display(floor, cab_id, text)

    def set_arrival_indicator(
        self, floor: int, cab_id: int, direction: Direction, lit: bool
    ) -> None:
        self._equipment.set_arrival_indicator(floor, cab_id, direction, lit)

    def set_floor_button_lamp(self, cab_id: int, floor: int, lit: bool) -> None:
        self._equipment.set_floor_button_lamp(cab_id, floor, lit)

    def set_elevator_request_lamp(
        self, floor: int, direction: Direction, lit: bool
    ) -> None:
        self._equipment.set_elevator_request_lamp(floor, direction, lit)

    def set_assigned_cab_indicator(
        self, floor: int, direction: Direction, cab_id: Optional[int]
    ) -> None:
        self._equipment.set_assigned_cab_indicator(floor, direction, cab_id)

    def set_buzzer(self, cab_id: int, on: bool) -> None:
        self._equipment.set_buzzer(cab_id, on)

    def set_alarm_bell(self, cab_id: int, on: bool) -> None:
        self._equipment.set_alarm_bell(cab_id, on)

    def play_arrival_chime(self, cab_id: int, floor: int, times: int) -> None:
        self._equipment.play_arrival_chime(cab_id, floor, times)

    def announce_floor(self, cab_id: int, floor: int) -> None:
        self._equipment.announce_floor(cab_id, floor)

    def play_card_tone(self, cab_id: int, accepted: bool) -> None:
        self._equipment.play_card_tone(cab_id, accepted)

    def send_staff_alert(self, message: str) -> None:
        self._equipment.send_staff_alert(message)

    def export_event_log(self, records: list) -> bool:
        return self._equipment.export_event_log(records)
