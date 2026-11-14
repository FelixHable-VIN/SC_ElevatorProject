"""Group Elevator Controller (EC) — Team 4 implementation of the Group 1 SRS.

The package contains the deterministic simulation harness and the controller
modules built in stages. Controller code depends on the equipment boundary,
not on the simulator implementation.
"""

from .clock import SimulationClock
from .cab import Cab, PendingQueue
from .conditions import ConditionsController, Rank
from .config import Config, ConfigurationError
from .controller import ElevatorController
from .dispatcher import CabView, Dispatcher, ElevatorRequest
from .doors import DoorController
from .equipment import ElevatorEquipment, EquipmentObserver
from .eventlog import EventLog, LogRecord
from .recorder import Recorder, TraceEntry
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
    floor_distance,
    floor_index,
    floor_label,
)
from .simulator import EquipmentSimulator

__all__ = [
    "SimulationClock",
    "Cab",
    "PendingQueue",
    "ConditionsController",
    "Rank",
    "Config",
    "ConfigurationError",
    "ElevatorController",
    "EventLog",
    "LogRecord",
    "CabView",
    "Dispatcher",
    "DoorController",
    "ElevatorRequest",
    "ElevatorEquipment",
    "EquipmentObserver",
    "EquipmentSimulator",
    "Recorder",
    "TraceEntry",
    "CabStatus",
    "Direction",
    "DoorState",
    "DoorwayState",
    "FaultKind",
    "MotionState",
    "OperatingMode",
    "PowerEvent",
    "SignalName",
    "floor_distance",
    "floor_index",
    "floor_label",
]
