"""Tests for the safety guard, cab faults and sensor failures (WP-2).

One test per acceptance criterion of N-SAF-01 to N-SAF-09, F-FLT-01 to
F-FLT-09 and F-SEN-01 to F-SEN-05, plus the decisions recorded as open
questions 27 to 36.

Baseline: all five cabs stand at floor 5, stopped in the door zone,
doors closed and locked, empty. The simulator heartbeat runs (every
0.25 s), and ``setUp`` advances to the first status report, so every
test starts at t = 0.25 with every cab known and available.

Commands are captured by a Recorder placed between the monitor and the
simulator. "No move command is issued" is therefore checked on the real
output trace, not on the monitor's opinion of itself. A test also fails
if the simulator ever reports a PROTOCOL_VIOLATION, the simulator's own
second line of defence.
"""

import dataclasses
import pathlib
import unittest
from typing import Dict, List, Set

import ec.safety
from ec.access import AccessControl
from ec.clock import PRIORITY_EQUIPMENT, SimulationClock
from ec.config import Config
from ec.dispatcher import CabView, Dispatcher
from ec.doors import DoorController
from ec.equipment import EquipmentObserver
from ec.recorder import Recorder
from ec.safety import (
    MESSAGE_ASSISTANCE,
    OUT_OF_SERVICE,
    ConditionKind,
    SafetyMonitor,
)
from ec.signals import (
    Direction,
    DoorState,
    FaultKind,
    MotionState,
    OperatingMode,
    PowerEvent,
    SignalName,
)
from ec.simulator import HEARTBEAT_INTERVAL, EquipmentSimulator

STAFF = "STAFF-01"
START_FLOOR = 5
DOOR_OPEN_TIME = 2.0          # simulator
DOOR_CLOSE_TIME = 3.0         # simulator


# ======================================================================
# wiring helpers (the controller of WP-6 will do this for real)
# ======================================================================

class Fanout(EquipmentObserver):
    """Sends every signal to each target in order; can withhold signals."""

    def __init__(self, *targets: EquipmentObserver) -> None:
        self.targets = list(targets)
        self.drop: Set[str] = set()


def _forward(name: str):
    def method(self, *args, **kwargs):
        if name in self.drop:
            return
        for target in self.targets:
            getattr(target, name)(*args, **kwargs)
    method.__name__ = name
    return method


for _name in [n for n in vars(EquipmentObserver) if n.startswith("on_")]:
    setattr(Fanout, _name, _forward(_name))


class DoorRouter(EquipmentObserver):
    """Routes door-related signals to the DoorController of each cab."""

    def __init__(self, doors: Dict[int, DoorController]) -> None:
        self.doors = doors

    def on_doors_fully_open(self, cab_id, at):
        if cab_id in self.doors:
            self.doors[cab_id].on_doors_fully_open()

    def on_doors_closed_and_locked(self, cab_id, at):
        if cab_id in self.doors:
            self.doors[cab_id].on_doors_closed_and_locked()

    def on_doorway(self, cab_id, state, at):
        if cab_id in self.doors:
            self.doors[cab_id].on_doorway(state)

    def on_load(self, cab_id, kg, valid, at):
        if cab_id in self.doors:
            self.doors[cab_id].on_load(kg, valid)

    def on_stopped(self, cab_id, floor, in_door_zone, at):
        if cab_id in self.doors:
            self.doors[cab_id].set_cab_stationary_in_door_zone(in_door_zone)

    def on_motion_started(self, cab_id, direction, at):
        if cab_id in self.doors:
            self.doors[cab_id].set_cab_stationary_in_door_zone(False)

    def on_open_door_button(self, cab_id, pressed, at):
        if cab_id in self.doors:
            self.doors[cab_id].on_open_button(pressed)

    def on_close_door_button(self, cab_id, pressed, at):
        if cab_id in self.doors:
            self.doors[cab_id].on_close_button(pressed)


class MonitoredCab:
    """Stand-in for cab.py towards the dispatcher: ``in_service`` comes
    from the safety monitor (F-FLT-03)."""

    def __init__(self, cab_id: int, monitor: SafetyMonitor, floor: int) -> None:
        self.cab_id = cab_id
        self.monitor = monitor
        self.floor = floor
        self.hall_calls: List[tuple] = []

    def view(self) -> CabView:
        return CabView(
            cab_id=self.cab_id,
            floor=self.floor,
            direction=Direction.NONE,
            idle=True,
            in_service=self.monitor.is_available(self.cab_id),
            load_kg=0.0,
        )

    def assign_hall_call(self, floor, direction):
        self.hall_calls.append((floor, direction))

    def cancel_hall_call(self, floor, direction):
        self.hall_calls.remove((floor, direction))


# ======================================================================
# base test case
# ======================================================================

class SafetyTestCase(unittest.TestCase):
    HEARTBEAT = True

    def setUp(self):
        self.clock = SimulationClock()
        self.config = Config(STAFF_CREDENTIAL_LIST=(STAFF,))
        self.sim = EquipmentSimulator(
            self.clock, self.config,
            start_floors={c: START_FLOOR for c in self.config.ALL_CAB_IDS},
            heartbeat=self.HEARTBEAT,
        )
        self.recorder = Recorder(self.clock)
        self.access = AccessControl(self.clock, self.sim, self.config)

        self.availability: List[tuple] = []
        self.availability_listeners: List = []
        self.cancelled: List[tuple] = []
        self.cancel_listeners: List = []
        self.cleared: List[tuple] = []
        self.doors: Dict[int, DoorController] = {}

        self.monitor = SafetyMonitor(
            self.clock, self.recorder.wrap_equipment(self.sim), self.config,
            is_staff=self.access.is_staff,
            on_availability_change=self._availability_changed,
            cancel_floor_stops=self._cancel_floor_stops,
            open_doors_for_release=self._open_for_release,
            on_conditions_cleared=self._conditions_cleared,
        )
        self.guard = self.monitor.guard
        self.fanout = Fanout(self.monitor, DoorRouter(self.doors))
        self.sim.set_observer(self.fanout)
        if self.HEARTBEAT:
            self.clock.advance(HEARTBEAT_INTERVAL)        # first status report

    # --- wiring callbacks ---------------------------------------------

    def _availability_changed(self, cab_id, available):
        self.availability.append((self.clock.now, cab_id, available))
        for listener in self.availability_listeners:
            listener(cab_id, available)

    def _cancel_floor_stops(self, cab_id, reason):
        self.cancelled.append((self.clock.now, cab_id, reason))
        for listener in self.cancel_listeners:
            listener(cab_id, reason)

    def _open_for_release(self, cab_id):
        if cab_id in self.doors:
            self.doors[cab_id].open_for_service()
        else:
            self.guard.open_doors(cab_id)

    def _conditions_cleared(self, cab_id, kinds):
        self.cleared.append((self.clock.now, cab_id, kinds))
        if ConditionKind.DOOR_FAULT in kinds and cab_id in self.doors:
            self.doors[cab_id].reset_fault()

    def add_doors(self, cab_id: int) -> DoorController:
        doors = DoorController(
            cab_id, self.clock, self.guard, self.config,
            on_fault=self.monitor.report_fault,
        )
        self.doors[cab_id] = doors
        return doors

    # --- queries ------------------------------------------------------

    def commands(self, name: str, cab_id: int, after: float = -1.0):
        return self.recorder.find(
            name=name, direction="OUT", after=after,
            where=lambda e: e.args and e.args[0] == cab_id,
        )

    def refusals(self, cab_id: int) -> List[str]:
        return [r.detail for r in self.monitor.records
                if r.kind == "COMMAND_REFUSED" and r.cab_id == cab_id]

    def records(self, kind: str, cab_id=None):
        return [r for r in self.monitor.records
                if r.kind == kind and (cab_id is None or r.cab_id == cab_id)]

    def kinds(self, cab_id: int) -> Set[ConditionKind]:
        return {c.kind for c in self.monitor.latched(cab_id)}

    def keys(self, cab_id: int) -> Set[str]:
        return {c.key for c in self.monitor.latched(cab_id)}

    def start_moving_up(self, cab_id: int) -> None:
        """Move up and stop mid-leg between floor 5 and 6."""
        self.guard.move_up(cab_id)
        self.clock.advance(1.0)
        self.assertIs(self.sim.cab(cab_id).motion, MotionState.MOVING)

    # --- assertions ---------------------------------------------------

    def assert_no_violation(self):
        for cab_id in self.config.ALL_CAB_IDS:
            faults = {c.fault for c in self.monitor.latched(cab_id)}
            self.assertNotIn(FaultKind.PROTOCOL_VIOLATION, faults,
                             f"simulator refused a command for cab {cab_id}")

    def assert_no_move(self, cab_id: int):
        self.assertEqual(self.commands("move_up", cab_id), [])
        self.assertEqual(self.commands("move_down", cab_id), [])
        self.assertIs(self.sim.cab(cab_id).motion, MotionState.STOPPED)
        self.assert_no_violation()

    def assert_refused_because(self, cab_id: int, text: str):
        self.assertTrue(any(text in reason for reason in self.refusals(cab_id)),
                        f"no refusal mentioning {text!r}: {self.refusals(cab_id)}")


# ======================================================================
# N-SAF-01: every prerequisite of a move, falsified one at a time
# ======================================================================

class MovementPrerequisiteTests(SafetyTestCase):

    def test_n_saf_01_move_issued_when_every_prerequisite_holds(self):
        self.guard.move_up(1)
        self.assertEqual(len(self.commands("move_up", 1)), 1)
        self.assertEqual(self.refusals(1), [])
        self.assertIs(self.sim.cab(1).motion, MotionState.MOVING)
        self.assert_no_violation()

    def test_n_saf_01_no_move_when_doors_not_closed_and_locked(self):
        self.guard.open_doors(1)
        self.clock.advance(DOOR_OPEN_TIME)
        self.guard.move_up(1)
        self.assert_no_move(1)
        self.assert_refused_because(1, "not closed and locked")

    def test_n_saf_01_no_move_when_load_invalid(self):
        self.sim.set_signal_valid(1, SignalName.LOAD, False)
        self.guard.move_up(1)
        self.assert_no_move(1)
        self.assert_refused_because(1, "load reading invalid")

    def test_n_saf_01_no_move_when_load_above_limit(self):
        self.sim.set_load(1, self.config.MAXIMUM_WEIGHT + 0.5)
        self.guard.move_up(1)
        self.assert_no_move(1)
        self.assert_refused_because(1, "MAXIMUM WEIGHT")

    def test_n_saf_01_load_equal_to_limit_is_within_limit(self):
        self.sim.set_load(1, self.config.MAXIMUM_WEIGHT)     # F-OVL-01: strictly greater
        self.guard.move_up(1)
        self.assertEqual(len(self.commands("move_up", 1)), 1)

    def test_n_saf_01_no_move_when_position_invalid(self):
        self.sim.set_signal_valid(1, SignalName.FLOOR_POSITION, False)
        self.guard.move_up(1)
        self.assert_no_move(1)
        self.assert_refused_because(1, "floor position invalid")

    def test_n_saf_01_no_move_when_power_insufficient(self):
        self.sim.send_power_event(PowerEvent.MAIN_POWER_LOST)
        self.guard.move_up(1)
        self.assert_no_move(1)
        self.assert_refused_because(1, "power insufficient")

    def test_n_saf_01_no_move_while_inhibiting_condition_active(self):
        self.sim.set_emergency_stop(1, True)
        self.sim.set_emergency_stop(1, False)     # trigger gone, still latched
        self.guard.move_up(1)
        self.assert_no_move(1)
        self.assert_refused_because(1, "latched")

    def test_decision_q31_backup_power_counts_as_sufficient(self):
        self.sim.send_power_event(PowerEvent.MAIN_POWER_LOST)
        self.sim.send_power_event(PowerEvent.BACKUP_POWER_ON)
        self.guard.move_up(1)
        self.assertEqual(len(self.commands("move_up", 1)), 1)


# ======================================================================
# N-SAF-02 to N-SAF-06: doors, exclusion, reversal, no override
# ======================================================================

class InterlockTests(SafetyTestCase):

    def test_n_saf_02_no_open_while_moving(self):
        self.start_moving_up(1)
        self.guard.open_doors(1)
        self.assertEqual(self.commands("open_doors", 1), [])
        self.assert_refused_because(1, "not confirmed stationary")
        self.assert_no_violation()

    def test_n_saf_02_no_open_between_floors_whatever_the_request(self):
        self.sim.place_cab_between_floors(1, 7)
        self.clock.advance(HEARTBEAT_INTERVAL)
        requests = {
            "fire alarm": lambda: self.sim.set_fire_alarm(True),
            "alarm button": lambda: self.sim.press_alarm(1),
            "staff mode": lambda: self.sim.turn_mode_key(1, OperatingMode.HOLD),
        }
        for name, make_request in requests.items():
            with self.subTest(request=name):
                make_request()
                self.guard.open_doors(1)
                self.assertEqual(self.commands("open_doors", 1), [])
        self.assert_refused_because(1, "outside a confirmed door zone")
        self.assert_no_violation()

    def test_n_saf_02_open_allowed_when_stationary_in_door_zone(self):
        self.guard.open_doors(1)
        self.assertEqual(len(self.commands("open_doors", 1)), 1)
        self.clock.advance(DOOR_OPEN_TIME)
        self.assertIs(self.sim.cab(1).door_state, DoorState.OPEN)

    def test_n_saf_03_never_up_and_down_together(self):
        self.guard.move_up(1)
        self.guard.move_down(1)                       # conflicting trip input
        self.sim.set_emergency_stop(1, True)          # emergency input
        self.guard.move_down(1)
        self.assertEqual(len(self.commands("move_up", 1)), 1)
        self.assertEqual(self.commands("move_down", 1), [])
        self.assert_no_violation()

    def test_n_saf_04_close_refused_while_open_in_progress(self):
        self.guard.open_doors(1)
        self.guard.close_doors(1)                     # same instant
        self.assertEqual(self.commands("close_doors", 1), [])
        self.assert_refused_because(1, "open command is still in progress")
        self.clock.advance(DOOR_OPEN_TIME)            # open confirmed
        self.guard.close_doors(1)
        self.assertEqual(len(self.commands("close_doors", 1)), 1)

    def test_n_saf_04_simultaneous_open_and_close_buttons(self):
        self.add_doors(1)
        self.sim.press_open_door(1)
        self.sim.press_close_door(1)                  # same instant
        self.sim.press_open_door(1, pressed=False)
        self.assertEqual(len(self.commands("open_doors", 1)), 1)
        self.assertEqual(self.commands("close_doors", 1), [])
        self.assert_no_violation()

    def test_n_saf_05_no_reversal_before_stop_confirmed(self):
        self.start_moving_up(1)
        self.guard.move_down(1)
        self.assertEqual(self.commands("move_down", 1), [])
        self.assert_refused_because(1, "not confirmed stopped")

        self.guard.stop(1)                            # simulator confirms at once
        self.assertIs(self.sim.cab(1).motion, MotionState.STOPPED)
        self.guard.move_down(1)
        self.assertEqual(len(self.commands("move_down", 1)), 1)
        self.assert_no_violation()

    def test_n_saf_06_staff_mode_and_card_do_not_override_interlock(self):
        self.sim.set_signal_valid(1, SignalName.DOOR_LOCK, False)
        for mode in (OperatingMode.AUTO, OperatingMode.HOLD):
            with self.subTest(mode=mode):
                self.sim.turn_mode_key(1, mode)
                self.sim.present_card(1, STAFF)
                self.guard.move_up(1)
        self.assert_no_move(1)


# ======================================================================
# N-SAF-07 to N-SAF-09: recovery, restart, precedence
# ======================================================================

class RecoveryAndRestartTests(SafetyTestCase):

    def test_n_saf_07_clearing_overload_keeps_sensor_fault(self):
        self.sim.set_load(1, 1100.0)                              # overload
        self.sim.set_signal_valid(1, SignalName.FLOOR_POSITION, False)
        self.sim.set_load(1, 500.0)                               # overload cleared
        self.clock.advance(1.0)
        self.assertFalse(self.monitor.is_available(1))
        self.sim.staff_reset(1, STAFF)                            # sensor still bad
        self.assertFalse(self.monitor.is_available(1))
        self.assertIn(ConditionKind.SENSOR_FAULT, self.kinds(1))
        self.guard.move_up(1)
        self.assert_no_move(1)

    def test_n_saf_08_restart_needs_current_signals(self):
        restarted = SafetyMonitor(self.clock, self.recorder.wrap_equipment(self.sim),
                                  self.config)
        self.sim.set_observer(Fanout(restarted))
        restarted.guard.move_up(1)
        self.assert_no_move(1)
        self.assertFalse(restarted.is_available(1))

        self.clock.advance(HEARTBEAT_INTERVAL)                    # current report
        restarted.guard.move_up(1)
        self.assertEqual(len(self.commands("move_up", 1)), 1)

    def test_n_saf_08_previously_valid_door_status_not_enough(self):
        self.sim.set_signal_valid(1, SignalName.DOOR_LOCK, False)
        restarted = SafetyMonitor(self.clock, self.recorder.wrap_equipment(self.sim),
                                  self.config)
        self.sim.set_observer(Fanout(restarted))
        self.clock.advance(HEARTBEAT_INTERVAL)
        restarted.guard.move_up(1)
        self.assertEqual(self.commands("move_up", 1), [])
        self.assertIn(ConditionKind.SENSOR_FAULT,
                      {c.kind for c in restarted.latched(1)})

    def test_n_saf_09_emergency_overrides_pending_trip(self):
        self.start_moving_up(1)                       # a trip is under way
        self.sim.set_emergency_stop(1, True)
        self.assertTrue(self.commands("stop", 1))
        self.assertEqual([c for _, c, _ in self.cancelled], [1])
        self.assertFalse(self.monitor.is_available(1))
        self.guard.move_up(1)
        self.assertEqual(len(self.commands("move_up", 1)), 1)   # only the first
        self.assert_no_violation()


# ======================================================================
# F-FLT-01 to F-FLT-09: faults, Emergency Stop and staff reset
# ======================================================================

class FaultTests(SafetyTestCase):

    def test_f_flt_01_emergency_stop_in_moving_cab(self):
        self.start_moving_up(2)
        stopped_at = self.clock.now
        self.sim.set_emergency_stop(2, True)
        self.assertTrue(self.commands("stop", 2, after=stopped_at - 1e-9))
        self.assertFalse(self.monitor.is_available(2))
        self.guard.move_up(2)                          # a new trip
        self.assertEqual(len(self.commands("move_up", 2)), 1)
        self.assert_refused_because(2, "EMERGENCY_STOP")

    def test_f_flt_01_equipment_fault_stops_cab(self):
        self.start_moving_up(2)
        self.sim.inject_fault(2, FaultKind.EQUIPMENT_FAULT, "motor overheated")
        self.assertTrue(self.commands("stop", 2))
        self.assertEqual(self.kinds(2), {ConditionKind.EQUIPMENT_FAULT})
        self.assertFalse(self.monitor.is_available(2))

    def test_f_flt_02_unconfirmed_close_records_door_fault(self):
        doors = self.add_doors(1)
        self.fanout.drop.add("on_doors_closed_and_locked")   # withhold it
        doors.open_for_service()
        self.clock.advance(DOOR_OPEN_TIME + self.config.PERIOD_TIME)
        close = self.commands("close_doors", 1)
        self.assertEqual(len(close), 1)

        self.clock.advance(self.config.DOOR_OPERATION_TIMEOUT + 1.0)
        latched = self.records("CONDITION_LATCHED", 1)
        self.assertEqual(len(latched), 1)
        self.assertIn("DOOR_FAULT", latched[0].detail)
        self.assertAlmostEqual(latched[0].time,
                               close[0].time + self.config.DOOR_OPERATION_TIMEOUT)
        self.guard.move_up(1)
        self.assert_no_move(1)

    def test_f_flt_03_faulted_only_cab_requests_stay_pending(self):
        dispatcher = Dispatcher(self.clock, self.sim, self.config)
        dispatcher.register_cab(MonitoredCab(1, self.monitor, START_FLOOR))
        self.availability_listeners.append(lambda c, a: dispatcher.on_cab_state_changed(c))
        dispatcher.on_elevator_request_button(12, Direction.UP)
        self.assertEqual(dispatcher.request(12, Direction.UP).assigned_cab, 1)

        self.sim.inject_fault(1, FaultKind.EQUIPMENT_FAULT)
        request = dispatcher.request(12, Direction.UP)
        self.assertIsNotNone(request)                  # not lost
        self.assertIsNone(request.assigned_cab)        # back to unassigned

    def test_f_flt_03_requests_reassigned_within_reassignment_time(self):
        dispatcher = Dispatcher(self.clock, self.sim, self.config)
        for cab_id in (1, 2):
            dispatcher.register_cab(MonitoredCab(cab_id, self.monitor, START_FLOOR))
        self.availability_listeners.append(lambda c, a: dispatcher.on_cab_state_changed(c))
        dispatcher.on_elevator_request_button(12, Direction.UP)
        self.assertEqual(dispatcher.request(12, Direction.UP).assigned_cab, 1)

        faulted_at = self.clock.now
        self.sim.inject_fault(1, FaultKind.EQUIPMENT_FAULT)
        request = dispatcher.request(12, Direction.UP)
        self.assertEqual(request.assigned_cab, 2)
        self.assertLessEqual(request.assigned_at - faulted_at,
                             self.config.REASSIGNMENT_TIME)

    def test_f_flt_04_floor_stops_cancelled_not_transferred(self):
        stops = {cab_id: set() for cab_id in self.config.ALL_CAB_IDS}
        stops[2].add(18)                               # destination 18 in cab 2

        self.cancel_listeners.append(lambda c, r: stops[c].clear())  # as cab.py

        self.sim.inject_fault(2, FaultKind.EQUIPMENT_FAULT)
        self.assertEqual([c for _, c, _ in self.cancelled], [2])
        self.assertIn("EQUIPMENT_FAULT", self.cancelled[0][2])
        self.assertEqual(stops[2], set())
        for cab_id in (1, 3, 4, 5):
            self.assertNotIn(18, stops[cab_id])
        lit = self.recorder.find(name="set_floor_button_lamp",
                                 where=lambda e: e.args[2] is True)
        self.assertEqual(lit, [])                      # nothing lit elsewhere

    def test_f_flt_05_fault_between_floors_message_and_no_open(self):
        self.sim.place_cab_between_floors(2, 7)
        self.clock.advance(HEARTBEAT_INTERVAL)
        self.sim.inject_fault(2, FaultKind.EQUIPMENT_FAULT)
        self.assertEqual(self.sim.displays["cab2.message"], MESSAGE_ASSISTANCE)
        self.assertEqual(self.commands("open_doors", 2), [])
        self.guard.open_doors(2)
        self.assertEqual(self.commands("open_doors", 2), [])
        self.assert_no_violation()

    def test_f_flt_05_fault_at_landing_opens_doors(self):
        self.sim.set_emergency_stop(2, True)           # UC-11 step 5
        self.assertEqual(len(self.commands("open_doors", 2)), 1)
        self.assertNotEqual(self.sim.displays.get("cab2.message"), MESSAGE_ASSISTANCE)
        self.clock.advance(DOOR_OPEN_TIME)
        self.assertIs(self.sim.cab(2).door_state, DoorState.OPEN)

    def test_f_flt_05_invalid_door_signals_inhibit_opening(self):
        self.sim.set_signal_valid(2, SignalName.DOOR_LOCK, False)
        self.assertEqual(self.commands("open_doors", 2), [])
        self.assertEqual(self.sim.displays["cab2.message"], MESSAGE_ASSISTANCE)

    def test_f_flt_06_cleared_emergency_stop_without_reset(self):
        self.sim.set_emergency_stop(1, True)
        self.sim.set_emergency_stop(1, False)
        self.clock.advance(5.0)
        self.assertFalse(self.monitor.is_available(1))
        (condition,) = self.monitor.latched(1)
        self.assertIs(condition.kind, ConditionKind.EMERGENCY_STOP)
        self.assertFalse(condition.trigger_active)

    def test_f_flt_06_reset_while_trigger_active_keeps_latch(self):
        self.sim.set_emergency_stop(1, True)
        self.sim.staff_reset(1, STAFF)
        self.assertFalse(self.monitor.is_available(1))
        self.assertIn("still active", self.records("STAFF_RESET", 1)[-1].detail)

        self.sim.set_emergency_stop(1, False)
        self.sim.staff_reset(1, STAFF)
        self.assertTrue(self.monitor.is_available(1))
        self.assertEqual(self.sim.displays["cab1.position"], str(START_FLOOR))

    def test_f_flt_07_door_fault_alert_and_out_of_service(self):
        faulted_at = self.clock.now
        self.sim.inject_fault(3, FaultKind.DOOR_FAULT)
        alert = self.recorder.first("send_staff_alert")
        self.assertIsNotNone(alert)
        self.assertLessEqual(alert.time - faulted_at, self.config.EVENT_RESPONSE_TIME)
        self.assertIn("cab 3", alert.args[0])
        self.assertIn("DOOR_FAULT", alert.args[0])
        self.assertIn("2026-01-05 05:30:00", alert.args[0])     # the time
        self.assertEqual(self.sim.displays["cab3.position"], OUT_OF_SERVICE)
        for floor in self.config.ALL_FLOORS:
            self.assertEqual(self.sim.displays[f"floor{floor}.cab3"], OUT_OF_SERVICE)

    def _repaired_door_fault(self, cab_id: int) -> None:
        self.sim.inject_fault(cab_id, FaultKind.DOOR_FAULT)
        self.sim.clear_fault(cab_id)
        self.clock.advance(HEARTBEAT_INTERVAL)        # report shows it repaired

    def test_f_flt_08_reset_with_key_and_staff_card_is_recorded(self):
        self._repaired_door_fault(3)
        self.sim.staff_reset(3, STAFF)
        record = self.records("STAFF_RESET", 3)[-1]
        self.assertIn(STAFF, record.detail)
        self.assertIn("cleared: DOOR_FAULT", record.detail)
        self.assertEqual(record.time, self.clock.now)
        self.assertEqual(self.monitor.latched(3), [])

    def test_f_flt_08_reset_with_key_only_is_rejected_and_recorded(self):
        self._repaired_door_fault(3)
        self.sim.staff_reset(3, "")
        self.assertEqual(len(self.records("STAFF_RESET_REJECTED", 3)), 1)
        self.assertEqual(self.kinds(3), {ConditionKind.DOOR_FAULT})
        self.assertFalse(self.monitor.is_available(3))

    def test_f_flt_08_reset_clears_the_door_controller_fault(self):
        doors = self.add_doors(1)
        self.fanout.drop.add("on_doors_closed_and_locked")
        doors.open_for_service()
        self.clock.advance(DOOR_OPEN_TIME + self.config.PERIOD_TIME
                           + self.config.DOOR_OPERATION_TIMEOUT + 0.5)
        self.assertTrue(doors.faulted)                       # F-FLT-02 fired
        self.fanout.drop.clear()

        self.sim.staff_reset(1, STAFF)
        self.assertFalse(doors.faulted)
        self.clock.advance(DOOR_OPEN_TIME + DOOR_CLOSE_TIME)  # F-FLT-09 cycle
        self.assertIs(doors.state, DoorState.CLOSED)
        self.assertTrue(self.monitor.is_available(1))
        self.assert_no_violation()

    def test_f_flt_09_door_cycle_runs_before_release(self):
        self._repaired_door_fault(3)
        reset_at = self.clock.now
        self.sim.staff_reset(3, STAFF)
        self.assertEqual(len(self.commands("open_doors", 3, after=reset_at - 1e-9)), 1)
        self.assertFalse(self.monitor.is_available(3))

        self.clock.advance(DOOR_OPEN_TIME)            # fully open -> close
        self.assertEqual(len(self.commands("close_doors", 3)), 1)
        self.assertFalse(self.monitor.is_available(3))

        self.clock.advance(DOOR_CLOSE_TIME)           # closed and locked
        self.assertTrue(self.monitor.is_available(3))
        released = [t for t, c, a in self.availability if c == 3 and a]
        self.assertEqual(released[-1], reset_at + DOOR_OPEN_TIME + DOOR_CLOSE_TIME)

    def test_f_flt_09_cycle_waits_until_cab_is_empty(self):
        self._repaired_door_fault(3)
        self.sim.set_load(3, 70.0)
        reset_at = self.clock.now
        self.sim.staff_reset(3, STAFF)
        self.clock.advance(1.0)
        self.assertEqual(self.commands("open_doors", 3, after=reset_at - 1e-9), [])
        self.sim.set_load(3, 0.0)
        self.assertEqual(len(self.commands("open_doors", 3, after=reset_at - 1e-9)), 1)

    def test_f_flt_09_failed_cycle_latches_door_fault_again(self):
        self._repaired_door_fault(3)
        self.sim.set_doorway(3, obstructed=True)      # the doors cannot close
        self.sim.staff_reset(3, STAFF)
        self.clock.advance(DOOR_OPEN_TIME + self.config.DOOR_OPERATION_TIMEOUT + 0.5)
        self.assertEqual(self.kinds(3), {ConditionKind.DOOR_FAULT})
        self.assertFalse(self.monitor.is_available(3))

    def test_f_flt_09_no_cycle_after_emergency_stop(self):
        self.sim.set_emergency_stop(3, True)
        self.sim.set_emergency_stop(3, False)
        self.sim.staff_reset(3, STAFF)
        self.assertTrue(self.monitor.is_available(3))
        self.assertEqual(self.records("DOOR_CHECK_REQUIRED", 3), [])

    def test_decision_q30_resident_card_cannot_reset(self):
        self._repaired_door_fault(3)
        self.sim.staff_reset(3, "R-1001")
        self.assertEqual(len(self.records("STAFF_RESET_REJECTED", 3)), 1)
        self.assertFalse(self.monitor.is_available(3))

    def test_decision_q30_all_cabs_reset_does_not_clear_cab_faults(self):
        self._repaired_door_fault(3)
        self.sim.staff_reset(None, STAFF)
        self.assertEqual(len(self.records("STAFF_RESET_NOT_APPLIED")), 1)
        self.assertEqual(self.kinds(3), {ConditionKind.DOOR_FAULT})

    def test_decision_q32_ec_detected_door_fault_cleared_by_reset(self):
        self.monitor.report_fault(1, FaultKind.DOOR_FAULT, "open not confirmed")
        self.assertFalse(self.monitor.is_available(1))
        self.sim.staff_reset(1, STAFF)
        self.assertEqual(self.monitor.latched(1), [])
        self.assertEqual(len(self.records("DOOR_CHECK_REQUIRED", 1)), 1)


# ======================================================================
# Faults reported by another module, with a live cause (F-OVL-03)
# ======================================================================

class ReportedFaultTriggerTests(SafetyTestCase):
    """``report_fault(..., source=, trigger=)``: the abnormal load latch of
    F-OVL-03 is held here, once, and survives a reset while its cause does.

    ``self.overloaded`` stands in for the overload state of conditions.py.
    """

    SOURCE = "ABNORMAL_LOAD"

    def setUp(self):
        super().setUp()
        self.overloaded = {c: False for c in self.config.ALL_CAB_IDS}

    def report_abnormal_load(self, cab_id: int) -> None:
        self.overloaded[cab_id] = True
        self.monitor.report_fault(
            cab_id, FaultKind.EQUIPMENT_FAULT,
            f"cab {cab_id}: overload reported while moving (F-OVL-03)",
            source=self.SOURCE,
            trigger=lambda: self.overloaded[cab_id],
        )

    def availability_of(self, cab_id: int, since: int) -> List[bool]:
        """Availability changes of ``cab_id`` from list position ``since`` on."""
        return [available for _, cab, available in self.availability[since:]
                if cab == cab_id]

    def test_f_ovl_03_overload_while_moving_stops_and_inhibits(self):
        self.start_moving_up(2)
        self.report_abnormal_load(2)
        self.assertEqual(len(self.commands("stop", 2)), 1)
        self.assertTrue(self.monitor.fault_latched(2, self.SOURCE))
        self.assertFalse(self.monitor.is_available(2))
        self.assertEqual(self.commands("open_doors", 2), [])
        self.assert_no_violation()

    def test_f_ovl_03_reset_while_still_overloaded_keeps_the_latch(self):
        """Acceptance: travel does not automatically resume."""
        self.report_abnormal_load(2)
        before_reset = len(self.availability)
        self.sim.staff_reset(2, STAFF)
        self.assertTrue(self.monitor.fault_latched(2, self.SOURCE))
        self.assertFalse(self.monitor.is_available(2))
        self.assertIn("still active", self.records("STAFF_RESET", 2)[-1].detail)
        self.guard.move_up(2)
        self.assert_no_move(2)
        self.assert_refused_because(2, "latched")
        self.assertEqual(self.availability_of(2, before_reset), [],
                         "the dispatcher must not be told the cab is back")

    def test_f_ovl_03_reset_after_the_load_is_resolved_clears_the_latch(self):
        """"require staff reset after the condition is resolved"."""
        self.report_abnormal_load(2)
        self.overloaded[2] = False
        self.clock.advance(HEARTBEAT_INTERVAL)
        self.assertTrue(self.monitor.fault_latched(2, self.SOURCE),
                        "resolving the load alone must not release the cab")
        self.sim.staff_reset(2, STAFF)
        self.assertFalse(self.monitor.fault_latched(2, self.SOURCE))
        self.assertTrue(self.monitor.is_available(2))

    def test_n_saf_07_no_release_while_the_reported_cause_remains(self):
        """A second reset after a first kept the latch still needs the cause gone."""
        self.report_abnormal_load(2)
        self.sim.staff_reset(2, STAFF)
        self.clock.advance(5.0)
        self.sim.staff_reset(2, STAFF)
        self.assertFalse(self.monitor.is_available(2))
        self.overloaded[2] = False
        self.sim.staff_reset(2, STAFF)
        self.assertTrue(self.monitor.is_available(2))

    def test_f_flt_06_a_reported_source_has_its_own_latch_and_alert(self):
        """Not merged into an equipment fault of the same kind."""
        self.sim.inject_fault(2, FaultKind.EQUIPMENT_FAULT, "drive")
        alerts = len(self.sim.staff_alerts)
        self.report_abnormal_load(2)
        self.assertEqual(self.keys(2), {"FAULT:EQUIPMENT_FAULT", "FAULT:ABNORMAL_LOAD"})
        self.assertEqual(len(self.sim.staff_alerts), alerts + 1)
        self.assertEqual(len(self.records("CONDITION_LATCHED", 2)), 2)

    def test_f_flt_06_each_latch_is_cleared_by_its_own_cause(self):
        """Repairing the drive releases that latch only; the load latch stays."""
        self.sim.inject_fault(2, FaultKind.EQUIPMENT_FAULT, "drive")
        self.report_abnormal_load(2)
        self.sim.clear_fault(2)
        self.clock.advance(HEARTBEAT_INTERVAL)        # report shows it repaired
        self.sim.staff_reset(2, STAFF)
        self.assertEqual(self.keys(2), {"FAULT:ABNORMAL_LOAD"})
        self.assertFalse(self.monitor.is_available(2))

    def test_f_flt_08_reported_fault_without_trigger_still_clears_on_reset(self):
        """The three-argument form used by doors.py keeps its behaviour (q32)."""
        self.monitor.report_fault(1, FaultKind.EQUIPMENT_FAULT, "detected by the EC")
        self.assertEqual(self.keys(1), {"FAULT:EQUIPMENT_FAULT"})
        self.sim.staff_reset(1, STAFF)
        self.assertEqual(self.monitor.latched(1), [])
        self.assertTrue(self.monitor.is_available(1))

    def test_fault_latched_answers_per_cab_and_per_source(self):
        self.report_abnormal_load(2)
        self.assertTrue(self.monitor.fault_latched(2, self.SOURCE))
        self.assertFalse(self.monitor.fault_latched(1, self.SOURCE))
        self.assertFalse(self.monitor.fault_latched(2, "SOMETHING_ELSE"))
        self.assertEqual(ec.safety.fault_latch_key(FaultKind.EQUIPMENT_FAULT, self.SOURCE),
                         "FAULT:ABNORMAL_LOAD")
        self.assertEqual(ec.safety.fault_latch_key(FaultKind.DOOR_FAULT),
                         "FAULT:DOOR_FAULT")


# ======================================================================
# F-SEN-01 to F-SEN-05: sensor failures
# ======================================================================

class SensorTests(SafetyTestCase):

    def test_f_sen_01_invalid_signal_is_sensor_fault(self):
        self.sim.set_signal_valid(1, SignalName.STOPPED_STATUS, False)
        self.assertIn("SENSOR:STOPPED_STATUS", self.keys(1))
        self.assertTrue(self.records("CONDITION_LATCHED", 1))

    def test_f_sen_01_contradictory_door_confirmations_are_sensor_fault(self):
        with self.subTest(source="status report"):
            report = dataclasses.replace(self.sim.status(1), motion=MotionState.MOVING,
                                         door_state=DoorState.OPEN)
            self.monitor.on_status_tick(report)
            self.assertIn("SENSOR:CONTRADICTORY", self.keys(1))
        with self.subTest(source="door signal"):
            self.start_moving_up(2)
            self.monitor.on_doors_fully_open(2, self.clock.now)
            self.assertIn("SENSOR:CONTRADICTORY", self.keys(2))

    def test_f_sen_02_lost_signal_while_travelling_stops_cab(self):
        lost = {1: SignalName.DOOR_LOCK, 2: SignalName.FLOOR_POSITION,
                3: SignalName.STOPPED_STATUS}
        for cab_id in lost:
            self.guard.move_up(cab_id)
        self.clock.advance(1.0)
        for cab_id, signal in lost.items():
            with self.subTest(signal=signal):
                before = self.clock.now - 1e-9
                self.sim.set_signal_valid(cab_id, signal, False)
                self.assertTrue(self.commands("stop", cab_id, after=before))
                self.assertIs(self.sim.cab(cab_id).motion, MotionState.STOPPED)
                self.guard.move_up(cab_id)
                self.assertEqual(len(self.commands("move_up", cab_id)), 1)
        self.assert_no_violation()

    def test_f_sen_03_invalid_doorway_sensor_during_closing_reopens(self):
        doors = self.add_doors(1)
        doors.open_for_service()
        self.clock.advance(DOOR_OPEN_TIME + self.config.PERIOD_TIME + 1.0)
        self.assertIs(self.sim.cab(1).door_state, DoorState.CLOSING)
        closed_at = self.commands("close_doors", 1)[0].time

        self.sim.set_signal_valid(1, SignalName.DOORWAY, False)
        reopen = self.commands("open_doors", 1, after=closed_at)
        self.assertEqual(len(reopen), 1)
        self.assertIs(self.sim.cab(1).door_state, DoorState.OPENING)
        self.guard.close_doors(1)
        self.assertEqual(len(self.commands("close_doors", 1)), 1)
        self.assert_refused_because(1, "Door Way Sensor invalid")
        self.assert_no_violation()

    def test_f_sen_04_invalid_load_inhibits_departure(self):
        self.assertEqual(self.sim.cab(1).load_kg, 0.0)
        self.sim.set_signal_valid(1, SignalName.LOAD, False)   # reading still "0"
        self.guard.move_up(1)
        self.assert_no_move(1)

    def test_f_sen_04_invalid_load_while_moving_is_fault_stop(self):
        self.start_moving_up(1)
        self.sim.set_signal_valid(1, SignalName.LOAD, False)
        self.assertTrue(self.commands("stop", 1))
        self.assertFalse(self.monitor.is_available(1))
        self.assertEqual([c for _, c, _ in self.cancelled], [1])

    def test_f_sen_05_restored_signal_does_not_clear_fault(self):
        self.sim.set_signal_valid(1, SignalName.FLOOR_POSITION, False)
        self.sim.set_signal_valid(1, SignalName.FLOOR_POSITION, True)
        self.clock.advance(1.0)
        self.assertFalse(self.monitor.is_available(1))
        (condition,) = self.monitor.latched(1)
        self.assertFalse(condition.trigger_active)
        self.sim.staff_reset(1, STAFF)
        self.assertTrue(self.monitor.is_available(1))

    def test_decision_q28_floor_outside_building_is_invalid(self):
        report = dataclasses.replace(self.sim.status(1), floor=30)
        self.monitor.on_status_tick(report)
        self.assertIn("SENSOR:FLOOR_POSITION", self.keys(1))


class SensorTimeoutTests(SafetyTestCase):
    """Status reports are sent by hand, so they can be withheld."""

    HEARTBEAT = False

    def report(self):
        for cab_id in self.config.ALL_CAB_IDS:
            self.monitor.on_status_tick(self.sim.status(cab_id))

    def test_f_sen_01_withheld_update_beyond_timeout_is_sensor_fault(self):
        self.report()                                  # t = 0.0
        self.clock.advance(0.4)
        self.report()                                  # t = 0.4
        self.clock.advance(0.4)
        self.assertEqual(self.monitor.latched(1), [])  # t = 0.8, still fresh
        self.clock.advance(0.2)                        # t = 1.0
        self.assertIn("SENSOR:STALE", self.keys(1))
        latched = self.records("CONDITION_LATCHED", 1)[0]
        self.assertAlmostEqual(latched.time, 0.4 + self.config.SENSOR_SIGNAL_TIMEOUT)
        self.assertTrue(self.commands("stop", 1))

    def test_decision_q29_update_exactly_at_timeout_is_in_time(self):
        self.report()
        self.clock.at(self.config.SENSOR_SIGNAL_TIMEOUT, self.report,
                      priority=PRIORITY_EQUIPMENT)
        self.clock.advance(self.config.SENSOR_SIGNAL_TIMEOUT + 0.1)
        self.assertEqual(self.monitor.latched(1), [])

    def test_decision_q29_no_timeout_before_first_report(self):
        self.clock.advance(10.0)
        self.assertEqual(self.records("CONDITION_LATCHED"), [])
        self.assertFalse(self.monitor.is_available(1))
        self.guard.move_up(1)
        self.assertEqual(self.commands("move_up", 1), [])
        self.assert_refused_because(1, "no current safety signals")


# ======================================================================
# the module boundary
# ======================================================================

class BoundaryTests(SafetyTestCase):

    def test_decision_q27_conditions_module_can_add_an_inhibitor(self):
        monitor = SafetyMonitor(
            self.clock, self.recorder.wrap_equipment(self.sim), self.config,
            inhibitor=lambda cab_id: "FIRE RECALL BLOCKED" if cab_id == 1 else None,
        )
        self.sim.set_observer(Fanout(monitor))
        self.clock.advance(HEARTBEAT_INTERVAL)
        monitor.guard.move_up(1)
        self.assertEqual(self.commands("move_up", 1), [])
        monitor.guard.move_up(2)
        self.assertEqual(len(self.commands("move_up", 2)), 1)

    def test_guard_passes_other_outputs_through(self):
        self.guard.set_cab_message(1, "hello")
        self.guard.set_floor_button_lamp(1, 12, True)
        self.guard.play_arrival_chime(1, 5, 1)
        self.assertEqual(self.sim.displays["cab1.message"], "hello")
        self.assertTrue(self.sim.lamps["cab1.floor12"])
        self.assertEqual(len(self.sim.announcements), 1)

    def test_rule_no_real_clock_and_no_simulator_import(self):
        source = pathlib.Path(ec.safety.__file__).read_text(encoding="utf-8")
        imports = [line for line in source.splitlines()
                   if line.startswith(("import ", "from "))]
        self.assertFalse(any("simulator" in line for line in imports))
        self.assertFalse(any(line.split()[1] in ("time", "datetime")
                             for line in imports))
        for call in ("time.time(", "time.sleep(", "datetime.now("):
            self.assertNotIn(call, source)


if __name__ == "__main__":
    unittest.main()
