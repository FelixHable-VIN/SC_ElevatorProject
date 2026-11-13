"""Group Elevator Controller (EC) — Team 4 implementation of the Group 1 SRS.

Stage 1 (this package so far) contains only the test harness:

    clock.py      simulated time and deterministic event queue
    config.py     deployment-time parameters of SRS Table 6
    signals.py    floor indices, directions, signal value types
    equipment.py  the EC software boundary (commands out, signals in)
    simulator.py  simulated elevator equipment + fault injection
    recorder.py   timestamped trace of everything crossing the boundary

The controller itself is added in later stages and must only ever depend
on ``equipment.ElevatorEquipment`` and ``equipment.EquipmentObserver``.
"""

from .clock import SimulationClock
from .conditions import ConditionsController, Rank
from .config import Config, ConfigurationError
from .dispatcher import CabView, Dispatcher, ElevatorRequest
from .doors import DoorController
from .equipment import ElevatorEquipment, EquipmentObserver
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
    "ConditionsController",
    "Rank",
    "Config",
    "ConfigurationError",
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
