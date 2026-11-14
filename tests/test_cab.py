"""Tests for one-cab queue and movement controller (SRS F-CAB-01..18)."""

import unittest

from ec.cab import Cab
from ec.dispatcher import Dispatcher
from ec.safety import SafetyMonitor
from ec.clock import SimulationClock
from ec.config import Config
from ec.signals import Direction, DoorState, FaultKind, MotionState, OperatingMode, SignalName
from ec.simulator import EquipmentSimulator


class AccessStub:
    def __init__(self, permitted=None):
        self.permitted = set(permitted if permitted is not None else range(25))

    def is_selectable(self, cab_id, floor):
        return floor in self.permitted


class FanoutObserver:
    """Route equipment feedback to safety first, then the cab controller."""

    def __init__(self, *observers):
        self.observers = observers

    def __getattr__(self, name):
        def route(*args, **kwargs):
            for observer in self.observers:
                callback = getattr(observer, name, None)
                if callback is not None:
                    callback(*args, **kwargs)
        return route


class CabTestCase(unittest.TestCase):
    def setUp(self):
        self.clock = SimulationClock()
        self.config = Config()
        self.sim = EquipmentSimulator(
            self.clock, self.config, start_floors={1: 1}, heartbeat=False
        )
        self.events = []
        self.faults = []
        self.cab = Cab(
            1, self.clock, self.sim, self.config,
            on_event=lambda kind, detail: self.events.append((kind, detail)),
            on_fault=lambda cab, kind, detail: self.faults.append((cab, kind, detail)),
        )
        self.sim.set_observer(self.cab)
        self.cab.on_status_tick(self.sim.status(1))

    def press(self, floor):
        self.sim.press_floor_button(1, floor)

    def advance(self, seconds=100):
        self.clock.advance(seconds)


class TestCabQueue(CabTestCase):
    def test_f_cab_01_registers_floor_and_lights_button(self):
        self.press(8)
        self.assertIn(8, self.cab.pending_queue)
        self.assertTrue(self.sim.lamps["cab1.floor8"])

    def test_f_cab_03_duplicate_request_is_only_registered_once(self):
        self.press(8)
        self.sim.release_floor_button(1, 8)
        self.press(8)
        self.assertEqual(len(self.cab.pending_queue), 1)
        self.assertEqual(sum(k == "FLOOR_STOP_REGISTERED" for k, _ in self.events), 1)

    def test_f_cab_02_non_permitted_floor_is_rejected_for_three_seconds(self):
        cab = Cab(1, self.clock, self.sim, self.config, access_control=AccessStub({1}))
        self.sim.set_observer(cab)
        cab.on_status_tick(self.sim.status(1))
        self.sim.press_floor_button(1, 12)
        self.assertNotIn(12, cab.pending_queue)
        self.assertFalse(self.sim.lamps.get("cab1.floor12", False))
        self.assertEqual(self.sim.displays["cab1.message"], "floor not permitted")
        self.clock.advance(3.0)
        self.assertEqual(self.sim.displays["cab1.message"], "")

    def test_f_cab_04_current_floor_button_reopens_or_opens_door_without_queue(self):
        self.press(1)
        self.assertFalse(self.cab.pending_queue)
        self.assertIs(self.cab.doors.state, DoorState.OPENING)

    def test_f_cab_05_short_repeat_press_does_not_cancel(self):
        self.press(8)
        self.sim.release_floor_button(1, 8)
        self.press(8)
        self.clock.advance(1.0)
        self.sim.release_floor_button(1, 8)
        self.assertIn(8, self.cab.pending_queue)

    def test_f_cab_05_held_repeat_press_cancels_before_slowdown_point(self):
        self.press(8)
        self.sim.release_floor_button(1, 8)
        self.clock.advance(0.2)
        self.sim.hold_floor_button(1, 8, self.config.CANCEL_HOLD_TIME)
        self.assertNotIn(8, self.cab.pending_queue)
        self.assertFalse(self.sim.lamps["cab1.floor8"])

    def test_f_cab_06_service_mode_ignores_floor_requests(self):
        self.cab.set_mode(OperatingMode.SERVICE)
        self.sim.press_floor_button(1, 8)
        self.assertNotIn(8, self.cab.pending_queue)
        self.assertFalse(self.sim.lamps.get("cab1.floor8", False))

    def test_f_cab_10_does_not_move_without_valid_closed_lock_signal(self):
        self.sim.set_signal_valid(1, SignalName.DOOR_LOCK, False)
        self.sim.press_floor_button(1, 8)
        self.assertIs(self.sim.status(1).motion, MotionState.STOPPED)
        self.sim.set_signal_valid(1, SignalName.DOOR_LOCK, True)
        self.cab.on_status_tick(self.sim.status(1))
        self.assertIs(self.sim.status(1).motion, MotionState.MOVING)

    def test_f_cab_16_does_not_move_above_maximum_weight(self):
        self.sim.set_load(1, self.config.MAXIMUM_WEIGHT + 50)
        self.sim.press_floor_button(1, 8)
        self.assertIs(self.sim.status(1).motion, MotionState.STOPPED)
        self.assertIn(8, self.cab.pending_queue)

    def test_f_cab_17_updates_current_floor_from_sensor(self):
        self.press(4)
        self.clock.advance(2.0)
        self.assertEqual(self.cab.floor, 2)
        self.assertEqual(self.sim.displays["cab1.position"], "2 ▲")


class TestCabMovement(CabTestCase):
    def test_f_cab_11_stops_at_floor_stop_request(self):
        self.sim.set_load(1, 100)
        self.press(5)
        self.advance(16)
        self.assertEqual(self.cab.floor, 5)
        self.assertNotIn(5, self.cab.pending_queue)
        self.assertIs(self.cab.doors.state, DoorState.OPEN)

    def test_f_cab_12_collective_operation_serves_ahead_then_behind(self):
        # Acceptance scenario: cab is already travelling UP from floor 10.
        self.clock = SimulationClock()
        self.sim = EquipmentSimulator(
            self.clock, self.config, start_floors={1: 10}, heartbeat=False
        )
        self.events = []
        self.cab = Cab(
            1, self.clock, self.sim, self.config,
            on_event=lambda kind, detail: self.events.append((kind, detail)),
        )
        self.sim.set_observer(self.cab)
        self.cab.on_status_tick(self.sim.status(1))
        self.sim.set_load(1, 100)
        self.press(15)
        self.sim.release_floor_button(1, 15)
        self.sim.press_floor_button(1, 3)
        self.advance(80)
        self.assertEqual(self.cab.floor, 3)
        self.assertFalse(self.cab.pending_queue)
        served = [detail for kind, detail in self.events if kind == "FLOOR_STOP_SERVED"]
        self.assertEqual(served, ["cab 1: floor 15", "cab 1: floor 3"])

    def test_f_cab_14_late_request_remains_pending_until_return_trip(self):
        self.sim.set_load(1, 100)
        self.press(8)
        self.clock.advance(1.3)  # floor 2 slowdown point has passed
        self.sim.press_floor_button(1, 2)
        self.assertIn(2, self.cab.pending_queue)
        self.clock.advance(1.0)
        self.assertEqual(self.cab.floor, 2)  # sensor reports it passing, not stopping
        self.assertIs(self.cab.motion, MotionState.MOVING)
        self.advance(150)
        self.assertEqual(self.cab.floor, 2)
        self.assertNotIn(2, self.cab.pending_queue)

    def test_service_request_while_moving_excludes_cab_and_stops_at_next_floor(self):
        self.press(8)
        self.cab.set_mode(OperatingMode.SERVICE)
        self.assertFalse(self.cab.view().in_service)
        self.sim.press_floor_button(1, 10)
        self.assertNotIn(10, self.cab.pending_queue)
        self.advance(20)
        self.assertIs(self.cab.mode, OperatingMode.SERVICE)
        self.assertEqual(self.cab.floor, 2)
        self.assertFalse(self.cab.pending_queue)
        self.assertIs(self.cab.doors.state, DoorState.OPEN)

    def test_f_cab_15_stays_at_last_served_floor_after_doors_close(self):
        self.press(4)
        self.advance(40)
        self.assertEqual(self.cab.floor, 4)
        self.assertFalse(self.cab.pending_queue)
        self.assertIs(self.cab.motion, MotionState.STOPPED)
        self.assertIs(self.cab.doors.state, DoorState.CLOSED)

    def test_f_cab_18_status_tick_can_confirm_stop_and_door_zone(self):
        self.sim = EquipmentSimulator(
            self.clock, self.config, start_floors={1: 1}, heartbeat=True
        )
        self.cab = Cab(1, self.clock, self.sim, self.config)
        self.sim.set_observer(self.cab)
        self.cab.on_status_tick(self.sim.status(1))
        # Deliberately withhold the discrete on_stopped callback; the status
        # heartbeat still reports STOPPED + the correct door zone.
        self.cab.on_stopped = lambda *args, **kwargs: None
        self.sim.press_floor_button(1, 2)
        self.clock.advance(10)
        self.assertNotIn(2, self.cab.pending_queue)
        self.assertIs(self.cab.doors.state, DoorState.OPEN)

    def test_f_cab_18_leveling_timeout_reports_stopping_fault(self):
        # Suppress the simulator's stopped callback after a planned stop.
        original = self.cab.on_stopped
        self.cab.on_stopped = lambda *args, **kwargs: None
        self.press(2)
        self.clock.advance(10.0)
        self.assertTrue(any(kind is FaultKind.STOPPING_FAULT for _, kind, _ in self.faults))
        self.cab.on_stopped = original

    def test_f_cab_09_empty_cab_cancels_remaining_nuisance_calls(self):
        self.sim.set_load(1, 10)
        self.press(5)
        self.sim.release_floor_button(1, 5)
        self.sim.press_floor_button(1, 8)
        self.advance(30)
        self.assertFalse(self.cab.pending_queue)
        self.assertFalse(self.sim.lamps["cab1.floor8"])
        self.assertTrue(any(k == "NUISANCE_CALLS_CANCELLED" for k, _ in self.events))

    def test_hall_call_is_accepted_and_served_through_dispatcher_protocol(self):
        self.cab.assign_hall_call(4, Direction.UP)
        self.advance(20)
        self.assertNotIn((4, Direction.UP), self.cab.hall_calls)
        self.assertEqual(self.cab.floor, 4)


class TestCabIntegration(unittest.TestCase):
    def test_safety_monitor_is_first_and_guarded_equipment_is_used(self):
        clock = SimulationClock()
        config = Config()
        sim = EquipmentSimulator(clock, config, start_floors={1: 1}, heartbeat=True)
        cab_holder = {}
        safety = SafetyMonitor(
            clock, sim, config,
            cancel_floor_stops=lambda cab_id, reason: cab_holder[cab_id].cancel_floor_stops(cab_id, reason),
        )
        cab = Cab(1, clock, sim, config, safety=safety)
        cab_holder[1] = cab
        sim.set_observer(FanoutObserver(safety, cab))
        sim.observer.on_status_tick(sim.status(1))
        self.assertTrue(cab.view().in_service)
        sim.press_floor_button(1, 5)
        self.assertIs(sim.status(1).motion, MotionState.MOVING)
        clock.advance(20)
        self.assertEqual(cab.floor, 5)
        self.assertIs(cab.doors.state, DoorState.CLOSING)

    def test_hold_mode_is_a_direct_trip_and_keeps_doors_open(self):
        clock = SimulationClock()
        config = Config()
        sim = EquipmentSimulator(clock, config, start_floors={1: 1}, heartbeat=False)
        cab = Cab(1, clock, sim, config)
        sim.set_observer(cab)
        cab.on_status_tick(sim.status(1))
        cab.set_mode(OperatingMode.HOLD)
        # The destination may be selected while the doors are still opening.
        sim.press_floor_button(1, 6)
        clock.advance(30)
        self.assertIs(cab.mode, OperatingMode.HOLD)
        self.assertEqual(cab.floor, 6)
        self.assertFalse(cab.pending_queue)
        self.assertIs(cab.doors.state, DoorState.OPEN)

    def test_dispatcher_hall_call_arrival_indicator_chime_and_announcement(self):
        clock = SimulationClock()
        config = Config()
        sim = EquipmentSimulator(clock, config, start_floors={1: 1}, heartbeat=False)
        cab = Cab(1, clock, sim, config)
        sim.set_observer(cab)
        cab.on_status_tick(sim.status(1))
        dispatcher = Dispatcher(clock, sim, config)
        cab.attach_dispatcher(dispatcher)
        dispatcher.on_elevator_request_button(4, Direction.UP)
        clock.advance(14)
        self.assertTrue(sim.lamps["arrival.floor4.cab1.UP"])
        self.assertTrue(any(item[1:] == ("chime", 1, 4, 1) for item in sim.announcements))
        self.assertTrue(any(item[1] == "voice" and item[3] == 4 for item in sim.announcements))



class GuardedCabCase(unittest.TestCase):
    """One cab behind a real SafetyMonitor, heartbeat on, empty-ish load."""

    START = 10

    def setUp(self):
        self.clock = SimulationClock()
        self.config = Config()
        self.sim = EquipmentSimulator(
            self.clock, self.config, start_floors={1: self.START}, heartbeat=True)
        holder = {}
        self.events = []
        self.safety = SafetyMonitor(
            self.clock, self.sim, self.config,
            cancel_floor_stops=lambda c, r: holder[c].cancel_floor_stops(c, r),
        )
        self.cab = Cab(1, self.clock, self.sim, self.config, safety=self.safety,
                       on_event=lambda k, d: self.events.append((k, d)))
        holder[1] = self.cab
        self.sim.set_observer(FanoutObserver(self.safety, self.cab))
        self.clock.advance(0.5)
        self.sim.set_load(1, 100)

    def moves(self):
        return [d for k, d in self.events if k == "FLOOR_STOP_SERVED"]


class TestCabFireRecall(GuardedCabCase):
    """The cab's share of fire recall: F-FIR-02 to F-FIR-05, F-EM-02/03."""

    def test_f_fir_03_recall_travels_to_the_floor_without_intermediate_stops(self):
        self.sim.press_floor_button(1, 14)
        self.clock.advance(1.0)
        self.cab.recall(1)
        self.assertFalse(self.cab.pending_queue)               # F-FIR-02
        self.assertFalse(self.sim.lamps["cab1.floor14"])
        self.clock.advance(60)
        self.assertEqual(self.cab.floor, 1)
        self.assertIs(self.cab.doors.state, DoorState.OPEN)     # F-FIR-05
        self.assertEqual(self.moves(), [], "no ordinary stop was served")

    def test_f_fir_04_a_cab_moving_away_stops_closed_then_reverses(self):
        self.sim.press_floor_button(1, 20)
        self.clock.advance(2.0)                                 # moving up
        self.cab.recall(1)
        self.assertIs(self.cab.motion, MotionState.MOVING)
        self.clock.advance(60)
        self.assertEqual(self.cab.floor, 1)
        opened = [e for e in self.sim.announcements if e[1] == "voice" and e[3] != 1]
        self.assertEqual(opened, [], "doors stayed closed at the turnaround stop")
        refused = [r for r in self.safety.records if r.kind == "COMMAND_REFUSED"]
        self.assertEqual(refused, [], "no reversal was attempted while moving")

    def test_f_fir_05_doors_stay_open_at_the_recall_floor(self):
        self.cab.recall(1)
        self.clock.advance(60)
        self.clock.advance(120)
        self.assertIs(self.cab.doors.state, DoorState.OPEN)
        self.sim.press_close_door(1)
        self.clock.advance(10)
        self.assertIs(self.cab.doors.state, DoorState.OPEN)

    def test_f_fir_01_floor_buttons_and_hall_calls_are_refused_during_recall(self):
        self.cab.recall(1)
        self.sim.press_floor_button(1, 7)
        self.assertNotIn(7, self.cab.pending_queue)
        self.assertFalse(self.cab.view().in_service)

    def test_f_fir_03_a_cab_with_doors_open_closes_and_goes(self):
        self.sim.press_floor_button(1, self.START)              # opens the doors
        self.clock.advance(2.5)
        self.assertIs(self.cab.doors.state, DoorState.OPEN)
        self.cab.recall(1)
        self.clock.advance(60)
        self.assertEqual(self.cab.floor, 1)

    def test_f_em_02_emergency_stop_prevents_recall_travel(self):
        self.sim.set_emergency_stop(1, True)
        self.cab.recall(1)
        self.clock.advance(30)
        self.assertEqual(self.cab.floor, self.START)
        self.assertIs(self.cab.motion, MotionState.STOPPED)

    def test_f_em_03_recall_takes_precedence_over_hold(self):
        self.cab.set_mode(OperatingMode.HOLD)
        self.clock.advance(5)
        self.cab.recall(1)
        self.clock.advance(60)
        self.assertEqual(self.cab.floor, 1)
        self.assertIs(self.cab.mode, OperatingMode.HOLD, "the mode itself is kept")

    def test_f_fir_08_end_recall_returns_the_cab_to_service(self):
        self.cab.recall(1)
        self.clock.advance(60)
        self.cab.end_recall()
        self.assertTrue(self.cab.view().in_service)
        self.clock.advance(20)
        self.assertIs(self.cab.doors.state, DoorState.CLOSED)   # normal PERIOD TIME

    def test_recall_display_shows_fire_recall(self):
        self.cab.recall(1)
        self.assertEqual(self.sim.displays["cab1.position"], "FIRE RECALL")


class TestCabModeRequestedWhileMoving(GuardedCabCase):
    """F-MOD-11, F-MOD-22: a mode requested while moving applies at the next
    stop. A turnaround stop (nothing left ahead, F-CAB-14) is a stop too."""

    def start_turnaround(self):
        """Depart for 14, then cancel it (F-CAB-05). With nothing left ahead
        the cab commits to a stop at the next reachable floor."""
        self.sim.press_floor_button(1, 14)
        self.sim.release_floor_button(1, 14)
        self.clock.advance(0.2)
        self.assertIs(self.cab.motion, MotionState.MOVING)
        self.sim.hold_floor_button(1, 14, self.config.CANCEL_HOLD_TIME + 0.1)
        self.assertFalse(self.cab.pending_queue)
        for _ in range(100):
            if self.sim.cab(1).slow_down_commanded:
                return
            self.clock.advance(0.05)
        self.fail("the cab never committed to a turnaround stop")

    def test_f_mod_11_hold_requested_before_a_turnaround_stop_is_entered_there(self):
        self.start_turnaround()
        self.cab.set_mode(OperatingMode.HOLD)
        self.clock.advance(30)
        self.assertIs(self.cab.motion, MotionState.STOPPED)
        self.assertIs(self.cab.mode, OperatingMode.HOLD)
        self.assertIs(self.cab.doors.state, DoorState.OPEN)

    def test_f_mod_22_service_requested_before_a_turnaround_stop_is_entered_there(self):
        self.start_turnaround()
        self.cab.set_mode(OperatingMode.SERVICE)
        self.clock.advance(30)
        self.assertIs(self.cab.motion, MotionState.STOPPED)
        self.assertIs(self.cab.mode, OperatingMode.SERVICE)
        self.assertIs(self.cab.doors.state, DoorState.OPEN)

    def test_f_mod_11_key_back_to_auto_before_the_stop_withdraws_hold(self):
        self.sim.press_floor_button(1, 14)
        self.sim.release_floor_button(1, 14)
        self.clock.advance(1.0)
        self.cab.set_mode(OperatingMode.HOLD)
        self.cab.set_mode(OperatingMode.AUTO)
        self.clock.advance(60)
        self.assertIs(self.cab.mode, OperatingMode.AUTO)
        self.assertEqual(self.moves(), ["cab 1: floor 14"])
        self.assertTrue(self.cab.view().in_service)


class TestCabTurnOff(GuardedCabCase):
    """The cab's share of Turn OFF / ON: F-SYS-02, F-SYS-04 to F-SYS-08."""

    def test_f_sys_04_a_moving_cab_stops_at_its_next_scheduled_stop(self):
        """Acceptance: cab travels to 10, Turn OFF: it stops at 10, doors open."""
        self.sim.press_floor_button(1, 14)
        self.sim.release_floor_button(1, 14)
        self.sim.press_floor_button(1, 18)
        self.clock.advance(2.0)
        self.cab.turn_off()
        self.assertFalse(self.cab.pending_queue)               # F-SYS-05
        self.clock.advance(15)
        self.assertEqual(self.cab.floor, 14)
        self.assertIn(self.cab.doors.state, (DoorState.OPENING, DoorState.OPEN))
        self.clock.advance(60)
        self.assertEqual(self.cab.floor, 14, "no further movement")
        self.assertIs(self.cab.doors.state, DoorState.CLOSED)

    def test_f_sys_04_no_new_floor_stop_request_is_accepted(self):
        self.cab.turn_off()
        self.sim.press_floor_button(1, 3)
        self.assertNotIn(3, self.cab.pending_queue)
        self.assertFalse(self.cab.view().in_service)

    def test_f_sys_08_a_parked_cab_opens_for_period_time_then_closes(self):
        """Acceptance: doors open, close after 5 s; Open Door reopens them."""
        self.cab.turn_off()
        self.assertIs(self.cab.doors.state, DoorState.OPENING)
        self.clock.advance(2.0 + self.config.PERIOD_TIME + 3.5)
        self.assertIs(self.cab.doors.state, DoorState.CLOSED)
        self.sim.press_open_door(1)
        self.sim.press_open_door(1, False)
        self.assertIs(self.cab.doors.state, DoorState.OPENING)

    def test_f_sys_05_displays_show_out_of_service(self):
        self.cab.turn_off()
        self.assertEqual(self.sim.displays["cab1.position"], "OUT OF SERVICE")

    def test_f_sys_06_turn_off_does_not_interrupt_recall(self):
        self.cab.recall(1)
        self.clock.advance(1.0)
        self.cab.turn_off()
        self.clock.advance(60)
        self.assertEqual(self.cab.floor, 1)
        self.assertIs(self.cab.doors.state, DoorState.OPEN)

    def test_f_sys_02_turn_on_enters_default_mode(self):
        self.cab.set_mode(OperatingMode.SERVICE)
        self.cab.turn_off()
        self.cab.turn_on()
        self.assertIs(self.cab.mode, OperatingMode.AUTO)
        self.assertTrue(self.cab.view().in_service)


if __name__ == "__main__":
    unittest.main()
