"""Shared vocabulary: floor indices, directions and signal value types.

Everything here follows the SRS wording so that requirement IDs can be
traced into the code.

Floor Index (3.2.2.1, DEC-01): B1 = 0, floor n = n for n = 1..24.
Distance between two floors = |FI(a) - FI(b)|.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional

BOTTOM_FLOOR_INDEX = 0   # B1 (N-CON-02)
TOP_FLOOR_INDEX = 24     # floor 24 (N-CON-02)


def floor_label(index: int) -> str:
    """Floor Index -> the label shown to passengers (DEC-01)."""
    if index == BOTTOM_FLOOR_INDEX:
        return "B1"
    return str(index)


def floor_index(label: str) -> int:
    """Passenger-facing label -> Floor Index (DEC-01)."""
    text = label.strip().upper()
    if text == "B1":
        return BOTTOM_FLOOR_INDEX
    return int(text)


def floor_distance(a: int, b: int) -> int:
    """Distance in floors, as used by F-DSP-04."""
    return abs(a - b)


class Direction(Enum):
    """Travel direction of a cab or of an Elevator Request."""

    UP = "UP"
    DOWN = "DOWN"
    NONE = "NONE"

    @property
    def step(self) -> int:
        if self is Direction.UP:
            return 1
        if self is Direction.DOWN:
            return -1
        return 0

    def opposite(self) -> "Direction":
        if self is Direction.UP:
            return Direction.DOWN
        if self is Direction.DOWN:
            return Direction.UP
        return Direction.NONE


class MotionState(Enum):
    """Physical motion state reported by the equipment."""

    STOPPED = "STOPPED"
    MOVING = "MOVING"
    LEVELLING = "LEVELLING"   # slow-down commanded, settling at a floor


class DoorState(Enum):
    """Door states of Figure 5. Inner and outer doors move together."""

    CLOSED = "CLOSED"       # fully closed AND locked
    OPENING = "OPENING"
    OPEN = "OPEN"           # fully open
    CLOSING = "CLOSING"
    NUDGING = "NUDGING"     # reduced-speed close (F-DR-08, Desirable)
    UNKNOWN = "UNKNOWN"     # no valid confirmation available


class DoorwayState(Enum):
    """Door Way Sensor (Table 4)."""

    CLEAR = "CLEAR"
    OBSTRUCTED = "OBSTRUCTED"


class SignalName(Enum):
    """Safety signals whose validity the equipment reports (DEC-21, F-SEN-01).

    The first four are the periodically refreshed signals of DEC-18: they
    must be re-sent at least every SENSOR SIGNAL TIMEOUT or the EC has to
    treat them as a sensor fault. DOORWAY is the Door Way Sensor, whose
    validity F-SEN-03 needs (open question 33).
    """

    FLOOR_POSITION = "FLOOR_POSITION"
    STOPPED_STATUS = "STOPPED_STATUS"
    DOOR_LOCK = "DOOR_LOCK"
    LOAD = "LOAD"
    DOORWAY = "DOORWAY"


class FaultKind(Enum):
    """Equipment-reported abnormal conditions (DEC-21, 3.2.8.5)."""

    EMERGENCY_STOP = "EMERGENCY_STOP"
    EQUIPMENT_FAULT = "EQUIPMENT_FAULT"
    DOOR_FAULT = "DOOR_FAULT"
    STOPPING_FAULT = "STOPPING_FAULT"
    OVERRUN = "OVERRUN"              # cab passed the terminal floor
    PROTOCOL_VIOLATION = "PROTOCOL_VIOLATION"  # EC issued an illegal command


class PowerEvent(Enum):
    """Logical events from the Electricity System (3.1.4)."""

    MAIN_POWER_LOST = "MAIN_POWER_LOST"
    BACKUP_POWER_ON = "BACKUP_POWER_ON"
    MAIN_POWER_RESTORED = "MAIN_POWER_RESTORED"


class OperatingMode(Enum):
    """The only three operating modes (3.2.7)."""

    AUTO = "AUTO"
    SERVICE = "SERVICE"
    HOLD = "HOLD"


@dataclass(frozen=True)
class CabStatus:
    """One heartbeat of a cab's periodically refreshed signals.

    ``*_valid`` flags let tests invalidate a single signal (F-SEN-01 to
    F-SEN-05) without touching the rest.
    """

    cab_id: int
    timestamp: float
    floor: Optional[int]
    floor_valid: bool
    motion: MotionState
    direction: Direction
    stopped_valid: bool
    in_door_zone: bool
    door_state: DoorState
    door_lock_valid: bool
    doorway: DoorwayState
    doorway_valid: bool
    load_kg: float
    load_valid: bool
    fault: Optional[FaultKind]

    @property
    def doors_closed_and_locked(self) -> bool:
        """The signal F-CAB-10 and F-DR-11 require before any move."""
        return self.door_lock_valid and self.door_state is DoorState.CLOSED

    @property
    def doors_fully_open(self) -> bool:
        return self.door_lock_valid and self.door_state is DoorState.OPEN
