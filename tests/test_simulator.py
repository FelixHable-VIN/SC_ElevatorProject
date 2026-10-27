"""Tests for the equipment simulator — the Stage 1 acceptance tests.

No controller exists yet. These tests drive the simulator directly and
check that it behaves like plausible elevator hardware.
"""

import unittest

from ec.clock import SimulationClock
from ec.config import Config
from ec.equipment import EquipmentObserver
from ec.recorder import Recorder
from ec.signals import (
    Direction,
    DoorState,
    DoorwayState,
    FaultKind,
    MotionState,
    PowerEvent,
    SignalName,
)
from ec.simulator import (
    DOOR_CLOSE_TIME,
    DOOR_OPEN_TIME,
    HEARTBEAT_INTERVAL,
    TRAVEL_TIME_PER_FLOOR,
    EquipmentSimulator,
)


class SpyObserver(EquipmentObserver):
    """Records every signal the equipment sends, for assertions."""

    def __init__(self):
        self.floors = []        # (time, cab, floor)
        self.slowdowns = []     # (time, cab, floor, direction)
        self.stops = []         # (time, cab, floor, in_door_zone)
        self.doors_open = []    # (time, cab)
        self.doors_closed = []  # (time, cab)
        self.doorway = []       # (time, cab, state)
        self.loads = []         # (time, cab, kg, valid)
        self.faults = []        # (time, cab, kind, detail)
        self.ticks = 0
        self.fire = []
        self.power = []

    def on_floor_reached(self, cab_id, floor, at):
        self.floors.append((at, cab_id, floor))

    def on_slowdown_point(self, cab_id, floor, direction, at):
        self.slowdowns.append((at, cab_id, floor, direction))

    def on_stopped(self, cab_id, floor, in_door_zone, at):
        self.stops.append((at, cab_id, floor, in_door_zone))

    def on_doors_fully_open(self, cab_id, at):
        self.doors_open.append((at, cab_id))

    def on_doors_closed_and_locked(self, cab_id, at):
        self.doors_closed.append((at, cab_id))

    def on_doorway(self, cab_id, state, at):
        self.doorway.append((at, cab_id, state))

    def on_load(self, cab_id, kg, valid, at):
        self.loads.append((at, cab_id, kg, valid))

    def on_fault(self, cab_id, kind, detail, at):
        self.faults.append((at, cab_id, kind, detail))

    def on_status_tick(self, status):
        self.ticks += 1

    def on_fire_alarm(self, active, at):
        self.fire.append((at, active))

    def on_power_event(self, event, at):
        self.power.append((at, event))


class SimulatorTestCase(unittest.TestCase):
    """Shared fixture: five cabs at B1, doors closed, clock at 0."""

    def setUp(self):
        self.clock = SimulationClock()
        self.config = Config()
        self.spy = SpyObserver()
        self.sim = EquipmentSimulator(
            self.clock, self.config, observer=self.spy, heartbeat=False
        )


class TestStartingState(SimulatorTestCase):

    def test_five_cabs_exist(self):
        self.assertEqual(sorted(self.sim.cabs), [1, 2, 3, 4, 5])

    def test_all_cabs_start_stopped_at_b1_with_doors_closed(self):
        for cab_id in self.sim.cabs:
            status = self.sim.status(cab_id)
            self.assertEqual(status.floor, 0)                  # B1
            self.assertIs(status.motion, MotionState.STOPPED)
            self.assertIs(status.door_state, DoorState.CLOSED)
            self.assertTrue(status.in_door_zone)
            self.assertTrue(status.doors_closed_and_locked)

    def test_start_floors_can_be_configured(self):
        sim = EquipmentSimulator(
            SimulationClock(), self.config, start_floors={2: 14}, heartbeat=False
        )
        self.assertEqual(sim.status(2).floor, 14)
        self.assertEqual(sim.status(1).floor, 0)


class TestMovement(SimulatorTestCase):

    def test_acceptance_b1_to_floor_5(self):
        """Stage 1 acceptance: command up, let time pass, cab is at floor 5.

        2.0 s per floor (Table 3.7) x 5 floors = 10.0 s.
        """
        self.sim.move_up(1)
        self.clock.advance(10.0)
        self.assertEqual(self.sim.status(1).floor, 5)

    def test_floor_sensor_reports_every_floor_in_order(self):
        self.sim.move_up(1)
        self.clock.advance(10.0)
        reported = [floor for _, cab, floor in self.spy.floors if cab == 1]
        self.assertEqual(reported, [1, 2, 3, 4, 5])

    def test_each_leg_takes_two_seconds(self):
        self.sim.move_up(1)
        self.clock.advance(10.0)
        times = [t for t, cab, _ in self.spy.floors if cab == 1]
        self.assertEqual(times, [2.0, 4.0, 6.0, 8.0, 10.0])

    def test_slowdown_point_is_reported_before_each_floor(self):
        self.sim.move_up(1)
        self.clock.advance(4.5)
        reported = [(t, floor) for t, cab, floor, _ in self.spy.slowdowns
                    if cab == 1]
        self.assertEqual(reported[0], (TRAVEL_TIME_PER_FLOOR - 0.8, 1))
        self.assertEqual(reported[1], (TRAVEL_TIME_PER_FLOOR * 2 - 0.8, 2))

    def test_cab_keeps_travelling_without_a_stop_command(self):
        """Collective operation: a moving cab does not stop by itself."""
        self.sim.move_up(1)
        self.clock.advance(20.0)
        self.assertEqual(self.sim.status(1).floor, 10)
        self.assertIs(self.sim.status(1).motion, MotionState.MOVING)

    def test_slow_down_then_stop_lands_in_the_door_zone(self):
        """F-CAB-13: slow-down at the slowdown point, then a stop."""
        self.sim.move_up(1)
        self.clock.advance(3.2)            # slowdown point of floor 2
        self.sim.slow_down(1)
        self.clock.advance(10.0)
        status = self.sim.status(1)
        self.assertEqual(status.floor, 2)
        self.assertIs(status.motion, MotionState.STOPPED)
        self.assertTrue(status.in_door_zone)
        self.assertEqual([(cab, floor, zone)
                          for _, cab, floor, zone in self.spy.stops],
                         [(1, 2, True)])

    def test_stop_overhead_is_three_seconds(self):
        """Table 3.7: 3 s per stop for deceleration and acceleration."""
        self.sim.move_up(1)
        self.clock.advance(3.2)
        self.sim.slow_down(1)
        self.clock.advance(10.0)
        stopped_at = self.spy.stops[0][0]
        plain_travel = 2 * TRAVEL_TIME_PER_FLOOR     # B1 -> 2 without stopping
        self.assertAlmostEqual(stopped_at - plain_travel, 3.0, places=6)

    def test_downward_travel(self):
        sim = EquipmentSimulator(
            self.clock, self.config, observer=self.spy,
            start_floors={1: 10}, heartbeat=False
        )
        sim.move_down(1)
        self.clock.advance(6.0)
        self.assertEqual(sim.status(1).floor, 7)

    def test_overrun_past_the_top_floor_is_a_fault(self):
        sim = EquipmentSimulator(
            self.clock, self.config, observer=self.spy,
            start_floors={1: 24}, heartbeat=False
        )
        sim.move_up(1)
        self.clock.advance(1.0)
        kinds = [kind for _, _, kind, _ in self.spy.faults]
        self.assertIn(FaultKind.OVERRUN, kinds)

    def test_reversal_while_moving_is_refused(self):
        """N-SAF-05: no direction change before confirmed stopped status."""
        self.sim.move_up(1)
        self.clock.advance(1.0)
        self.sim.move_down(1)
        kinds = [kind for _, _, kind, _ in self.spy.faults]
        self.assertIn(FaultKind.PROTOCOL_VIOLATION, kinds)


class TestMovementInterlocks(SimulatorTestCase):

    def test_move_refused_while_doors_are_open(self):
        """F-CAB-10 / F-DR-11: no move without doors closed and locked."""
        self.sim.open_doors(1)
        self.clock.advance(DOOR_OPEN_TIME + 0.1)
        self.sim.move_up(1)
        self.clock.advance(5.0)
        self.assertEqual(self.sim.status(1).floor, 0)
        self.assertIn(
            FaultKind.PROTOCOL_VIOLATION,
            [kind for _, _, kind, _ in self.spy.faults],
        )

    def test_move_refused_while_emergency_stop_is_active(self):
        self.sim.set_emergency_stop(1, True)
        self.sim.move_up(1)
        self.clock.advance(5.0)
        self.assertEqual(self.sim.status(1).floor, 0)

    def test_move_refused_after_a_fault(self):
        self.sim.inject_fault(1, FaultKind.EQUIPMENT_FAULT, "brake sensor")
        self.sim.move_up(1)
        self.clock.advance(5.0)
        self.assertEqual(self.sim.status(1).floor, 0)

    def test_move_refused_without_power(self):
        self.sim.send_power_event(PowerEvent.MAIN_POWER_LOST)
        self.sim.move_up(1)
        self.clock.advance(5.0)
        self.assertEqual(self.sim.status(1).floor, 0)

    def test_open_doors_refused_outside_a_door_zone(self):
        """N-SAF-02: open-door only when stationary in a valid door zone."""
        self.sim.move_up(1)
        self.clock.advance(1.0)
        self.sim.open_doors(1)
        self.clock.advance(3.0)
        self.assertIs(self.sim.status(1).door_state, DoorState.CLOSED)
        self.assertIn(
            FaultKind.PROTOCOL_VIOLATION,
            [kind for _, _, kind, _ in self.spy.faults],
        )


class TestDoors(SimulatorTestCase):

    def test_open_cycle_timing(self):
        self.sim.open_doors(1)
        self.clock.advance(DOOR_OPEN_TIME - 0.1)
        self.assertIs(self.sim.status(1).door_state, DoorState.OPENING)
        self.clock.advance(0.2)
        self.assertIs(self.sim.status(1).door_state, DoorState.OPEN)
        self.assertEqual(len(self.spy.doors_open), 1)

    def test_close_cycle_timing(self):
        self.sim.open_doors(1)
        self.clock.advance(DOOR_OPEN_TIME)
        self.sim.close_doors(1)
        self.clock.advance(DOOR_CLOSE_TIME - 0.1)
        self.assertIs(self.sim.status(1).door_state, DoorState.CLOSING)
        self.clock.advance(0.2)
        self.assertIs(self.sim.status(1).door_state, DoorState.CLOSED)
        self.assertEqual(len(self.spy.doors_closed), 1)

    def test_obstruction_is_reported_but_not_acted_on(self):
        """F-DR-06: reopening is the EC's job, not the equipment's."""
        self.sim.open_doors(1)
        self.clock.advance(DOOR_OPEN_TIME)
        self.sim.close_doors(1)
        self.clock.advance(1.0)
        self.sim.set_doorway(1, True)
        self.clock.advance(5.0)
        self.assertIs(self.sim.status(1).door_state, DoorState.CLOSING)
        self.assertEqual(self.spy.doors_closed, [])
        self.assertEqual(self.spy.doorway[-1][2], DoorwayState.OBSTRUCTED)

    def test_doors_close_after_the_obstruction_clears(self):
        self.sim.open_doors(1)
        self.clock.advance(DOOR_OPEN_TIME)
        self.sim.set_doorway(1, True)
        self.sim.close_doors(1)
        self.clock.advance(5.0)
        self.assertEqual(self.spy.doors_closed, [])
        self.sim.set_doorway(1, False)
        self.sim.close_doors(1)
        self.clock.advance(DOOR_CLOSE_TIME + 0.1)
        self.assertEqual(len(self.spy.doors_closed), 1)


class TestFaultInjection(SimulatorTestCase):
    """The test-control interface the SRS calls F-INT-12 / F-INT-13."""

    def test_fault_between_floors_leaves_the_cab_out_of_the_door_zone(self):
        """F-ALM-03 / F-FLT-05 need exactly this situation."""
        self.sim.move_up(1)
        self.clock.advance(1.0)
        self.sim.inject_fault(1, FaultKind.EQUIPMENT_FAULT, "drive fault")
        status = self.sim.status(1)
        self.assertIs(status.motion, MotionState.STOPPED)
        self.assertFalse(status.in_door_zone)
        self.assertIs(status.fault, FaultKind.EQUIPMENT_FAULT)

    def test_emergency_stop_stops_a_moving_cab(self):
        self.sim.move_up(1)
        self.clock.advance(3.0)
        self.sim.set_emergency_stop(1, True)
        before = self.sim.status(1).floor
        self.clock.advance(10.0)
        self.assertEqual(self.sim.status(1).floor, before)

    def test_load_can_be_injected(self):
        self.sim.set_load(2, 1050.0)
        self.assertEqual(self.sim.status(2).load_kg, 1050.0)
        self.assertEqual(self.spy.loads[-1][1:3], (2, 1050.0))

    def test_signal_can_be_invalidated(self):
        self.sim.set_signal_valid(3, SignalName.FLOOR_POSITION, False)
        status = self.sim.status(3)
        self.assertFalse(status.floor_valid)
        self.assertIsNone(status.floor)

    def test_cab_can_be_placed_between_floors(self):
        self.sim.place_cab_between_floors(4, 8)
        status = self.sim.status(4)
        self.assertEqual(status.floor, 8)
        self.assertFalse(status.in_door_zone)

    def test_fault_in_one_cab_does_not_touch_the_others(self):
        """F-EM-04 / N-REL-04 at the equipment level."""
        self.sim.inject_fault(2, FaultKind.DOOR_FAULT, "")
        for cab_id in (1, 3, 4, 5):
            self.assertIsNone(self.sim.status(cab_id).fault)

    def test_fire_alarm_and_power_events_reach_the_observer(self):
        self.sim.set_fire_alarm(True)
        self.sim.send_power_event(PowerEvent.MAIN_POWER_LOST)
        self.sim.send_power_event(PowerEvent.BACKUP_POWER_ON)
        self.assertEqual(self.spy.fire, [(0.0, True)])
        self.assertEqual([e for _, e in self.spy.power],
                         [PowerEvent.MAIN_POWER_LOST, PowerEvent.BACKUP_POWER_ON])


class TestHeartbeat(unittest.TestCase):

    def test_heartbeat_is_faster_than_the_sensor_timeout(self):
        """DEC-18: refreshed signals must not age past SENSOR SIGNAL TIMEOUT."""
        self.assertLess(HEARTBEAT_INTERVAL, Config().SENSOR_SIGNAL_TIMEOUT)

    def test_every_cab_is_refreshed_on_every_tick(self):
        clock = SimulationClock()
        spy = SpyObserver()
        EquipmentSimulator(clock, Config(), observer=spy, heartbeat=True)
        clock.advance(1.0)
        ticks_expected = int(1.0 / HEARTBEAT_INTERVAL) * 5   # 4 ticks x 5 cabs
        self.assertEqual(spy.ticks, ticks_expected)


class TestRecorder(unittest.TestCase):

    def test_trace_captures_commands_and_signals_with_timestamps(self):
        clock = SimulationClock()
        recorder = Recorder(clock)
        spy = SpyObserver()
        sim = EquipmentSimulator(clock, Config(), heartbeat=False)
        sim.set_observer(recorder.wrap_observer(spy))
        equipment = recorder.wrap_equipment(sim)

        equipment.move_up(1)
        clock.advance(4.0)

        names = [e.name for e in recorder.entries]
        self.assertIn("move_up", names)
        self.assertIn("on_floor_reached", names)
        first_floor = recorder.first("on_floor_reached")
        self.assertEqual(first_floor.time, 2.0)
        self.assertEqual(first_floor.direction, "IN")

    def test_response_time_measurement(self):
        """The measurement N-PERF-01 asks for, once a controller exists."""
        clock = SimulationClock()
        recorder = Recorder(clock)
        sim = EquipmentSimulator(clock, Config(), heartbeat=False)

        class Reflex(EquipmentObserver):
            def on_elevator_request_button(self, floor, direction, pressed, at):
                equipment.set_elevator_request_lamp(floor, direction, True)

        equipment = recorder.wrap_equipment(sim)
        sim.set_observer(recorder.wrap_observer(Reflex()))

        clock.advance(1.0)
        sim.press_elevator_button(7, Direction.UP)
        delay = recorder.response_time(
            "on_elevator_request_button", "set_elevator_request_lamp"
        )
        self.assertIsNotNone(delay)
        self.assertLessEqual(delay, 0.5)


if __name__ == "__main__":
    unittest.main()
