"""Tests for the controller — F-SYS-01…08, the F-EM-06 gate, routing.

The whole EC runs here: safety, conditions, five cabs with their doors,
dispatcher, access control and event log, driven only through the
simulator's test-control interface (F-INT-12/13), exactly as the demo
drives it. Each acceptance criterion of F-SYS-01 to F-SYS-08 is one test;
the rest check that the modules work together the way their own tests
assume (signal order, message arbiter, staff reset, fire end to end).
"""

import unittest
from datetime import datetime

from ec.access import compute_checksum
from ec.cab import MESSAGE_ASSISTANCE
from ec.clock import SimulationClock
from ec.conditions import MESSAGE_FIRE_RECALL_BLOCKED, MESSAGE_OVERLOAD
from ec.config import Config
from ec.controller import CONFIGURATION_ERROR, ElevatorController
from ec.eventlog import verify_records
from ec.signals import (
    Direction,
    DoorState,
    FaultKind,
    MotionState,
    OperatingMode,
    PowerEvent,
    SignalName,
)
from ec.simulator import EquipmentSimulator

UP, DOWN = Direction.UP, Direction.DOWN
STAFF = "5AFF0001"
RESIDENT = "04A1B2C3D4E5F6"              # floors 9, 10, 12, 14, 20
START = datetime(2026, 11, 17, 10, 0, 0)          # a Tuesday, outside rush hour


def credential_table():
    rows = [{
        "id": RESIDENT, "type": "RESIDENT", "status": "ACTIVE",
        "floors": ["9", "10", "12", "14", "20"],
        "valid_from": "2026-01-01T00:00:00", "valid_until": "2027-01-01T00:00:00",
    }]
    return {"credentials": rows, "checksum": compute_checksum(rows)}


class ControllerTestCase(unittest.TestCase):
    """The whole EC; cab 1 at floor 1, cab 2 at 3, cab 3 at 8, cab 4 at 15,
    goods cab 5 at B1. Turned ON, signals current, nobody inside."""

    START_FLOORS = {1: 1, 2: 3, 3: 8, 4: 15, 5: 0}
    TURN_ON = True

    def setUp(self):
        self.clock = SimulationClock(START)
        self.config = self.make_config()
        self.sim = EquipmentSimulator(self.clock, self.config,
                                      start_floors=self.START_FLOORS, heartbeat=True)
        self.ec = ElevatorController(self.clock, self.sim, self.config,
                                     credential_table=credential_table())
        self.sim.set_observer(self.ec)
        self.clock.advance(0.5)                   # first status reports
        for cab_id in self.config.ALL_CAB_IDS:
            self.sim.set_load(cab_id, 75.0)       # one person each (not empty)
        if self.TURN_ON:
            self.sim.turn_power_key(True)

    def make_config(self):
        return Config(STAFF_CREDENTIAL_LIST=(STAFF,))

    # helpers -----------------------------------------------------------

    def cab(self, cab_id):
        return self.ec.cabs[cab_id]

    def kinds(self, cab_id=None):
        return [r.kind for r in self.ec.log.records
                if cab_id is None or r.cab_id == cab_id]

    def message(self, cab_id):
        return self.sim.displays.get(f"cab{cab_id}.message", "")

    def position(self, cab_id):
        return self.sim.displays.get(f"cab{cab_id}.position", "")

    def hall_lamp(self, floor, direction):
        return self.sim.lamps.get(f"hall.floor{floor}.{direction.value}", False)

    def select(self, cab_id, floor):
        """Present the resident card, then press a floor (F-ACC-02, F-CAB-01)."""
        self.sim.present_card(cab_id, RESIDENT)
        self.sim.press_floor_button(cab_id, floor)
        self.sim.release_floor_button(cab_id, floor)


# ======================================================================
# F-SYS-01 … F-SYS-03  Turn ON
# ======================================================================

class TestTurnOn(ControllerTestCase):
    TURN_ON = False

    def test_f_sys_01_a_parameter_out_of_range_blocks_service_and_shows_error(self):
        """Acceptance: PERIOD TIME 30 s, Turn ON: no service, error displayed."""
        self.config = Config(STAFF_CREDENTIAL_LIST=(STAFF,), PERIOD_TIME=30.0)
        self.ec = ElevatorController(self.clock, self.sim, self.config,
                                     credential_table=credential_table())
        self.sim.set_observer(self.ec)
        self.clock.advance(0.5)
        self.sim.turn_power_key(True)
        self.assertFalse(self.ec.on)
        self.assertEqual(self.position(2), CONFIGURATION_ERROR)
        self.assertEqual(self.sim.displays.get("floor7.cab2"), CONFIGURATION_ERROR)
        self.sim.press_elevator_button(7, UP)
        self.assertIsNone(self.ec.dispatcher.request(7, UP))
        self.assertIn("CONFIGURATION_ERROR", self.kinds())

    def test_f_sys_01_turn_on_loads_the_credential_table(self):
        self.sim.turn_power_key(True)
        self.assertTrue(self.ec.on)
        self.assertTrue(self.ec.access.card_service_available)

    def test_f_sys_02_a_cab_without_valid_position_stays_unavailable(self):
        """Acceptance: invalid position for cab 3; 1, 2, 4, 5 enter AUTO."""
        self.sim.set_signal_valid(3, SignalName.FLOOR_POSITION, False)
        self.clock.advance(0.5)
        self.sim.turn_power_key(True)
        for cab_id in (1, 2, 4, 5):
            self.assertIs(self.cab(cab_id).mode, OperatingMode.AUTO)
            self.assertTrue(self.cab(cab_id).view().in_service, cab_id)
        self.assertFalse(self.cab(3).view().in_service)

    def test_f_sys_03_requests_are_accepted_within_10_s_of_turn_on(self):
        """Acceptance: Turn ON and press UP at 3 after 10 s: accepted."""
        self.sim.turn_power_key(True)
        self.clock.advance(10.0)
        self.sim.press_elevator_button(5, UP)
        request = self.ec.dispatcher.request(5, UP)
        self.assertIsNotNone(request)
        self.assertIsNotNone(request.assigned_cab)

    def test_n_sec_01_nothing_is_accepted_before_turn_on(self):
        self.sim.press_elevator_button(3, UP)
        self.sim.press_floor_button(1, 12)
        self.assertIsNone(self.ec.dispatcher.request(3, UP))
        self.assertFalse(self.cab(1).pending_queue)
        self.assertIn("FLOOR_STOP_REJECTED", self.kinds())


# ======================================================================
# F-SYS-04 … F-SYS-08  Turn OFF
# ======================================================================

class TestTurnOff(ControllerTestCase):

    def test_f_sys_04_a_travelling_cab_stops_at_its_stop_and_nothing_new_is_accepted(self):
        """Acceptance: Turn OFF while cab 2 travels to 10: stops at 10, opens."""
        self.select(2, 10)
        self.clock.advance(3.0)
        self.assertIs(self.cab(2).motion, MotionState.MOVING)
        self.sim.turn_power_key(False)
        self.clock.advance(20.0)
        self.assertEqual(self.cab(2).floor, 10)
        self.assertIn(self.cab(2).doors.state, (DoorState.OPENING, DoorState.OPEN))
        self.sim.press_elevator_button(5, UP)
        self.sim.press_floor_button(2, 14)
        self.assertIsNone(self.ec.dispatcher.request(5, UP))
        self.assertFalse(self.cab(2).pending_queue)
        self.clock.advance(60.0)
        self.assertEqual(self.cab(2).floor, 10, "no further movement command")

    def test_f_sys_05_requests_cancelled_lamps_off_out_of_service_recorded(self):
        """Acceptance: pending requests; lamps off, every display OUT OF SERVICE."""
        self.sim.press_elevator_button(20, DOWN)
        self.select(1, 12)
        self.assertTrue(self.hall_lamp(20, DOWN))
        self.sim.turn_power_key(False)
        self.assertFalse(self.hall_lamp(20, DOWN))
        self.assertFalse(self.sim.lamps.get("cab1.floor12", False))
        self.assertEqual(self.ec.dispatcher.active_requests(), [])
        for cab_id in self.config.ALL_CAB_IDS:
            self.assertEqual(self.position(cab_id), "OUT OF SERVICE", cab_id)
            self.assertEqual(self.sim.displays.get(f"floor9.cab{cab_id}"), "OUT OF SERVICE")
        self.assertIn("SYSTEM_OFF", self.kinds())

    def test_f_sys_06_turn_off_does_not_interrupt_fire_recall(self):
        """Acceptance: Turn OFF during fire recall: the recall is completed."""
        self.sim.set_fire_alarm(True)
        self.clock.advance(1.0)
        self.sim.turn_power_key(False)
        self.clock.advance(90.0)
        self.assertEqual(self.cab(4).floor, self.config.FIRE_RECALL_FLOOR)
        self.assertIs(self.cab(4).doors.state, DoorState.OPEN)

    def test_f_sys_07_turn_on_does_not_restore_old_requests(self):
        """Acceptance: request for 7 pending, Turn OFF, Turn ON: no request."""
        for cab_id in self.config.PASSENGER_CAB_IDS:
            self.sim.set_emergency_stop(cab_id, True)    # nobody can serve it
        self.sim.press_elevator_button(7, UP)
        self.assertIsNotNone(self.ec.dispatcher.request(7, UP))
        self.sim.turn_power_key(False)
        self.sim.turn_power_key(True)
        self.assertIsNone(self.ec.dispatcher.request(7, UP))

    def test_f_sys_08_doors_open_for_period_time_then_close_open_door_reopens(self):
        """Acceptance: passengers in cab 2: open, close after 5 s, Open Door reopens."""
        self.sim.turn_power_key(False)
        self.assertIs(self.cab(2).doors.state, DoorState.OPENING)
        self.clock.advance(2.0 + self.config.PERIOD_TIME + 3.5)
        self.assertIs(self.cab(2).doors.state, DoorState.CLOSED)
        self.sim.press_open_door(2)
        self.sim.press_open_door(2, False)
        self.assertIs(self.cab(2).doors.state, DoorState.OPENING)


# ======================================================================
# One passenger journey (build plan section 04)
# ======================================================================

class TestPassengerJourney(ControllerTestCase):

    def test_journey_floor_7_to_12_with_a_card(self):
        self.sim.press_elevator_button(7, UP)              # F-INT-01
        request = self.ec.dispatcher.request(7, UP)
        self.assertEqual(request.assigned_cab, 3, "cab 3 at 8 is nearest")  # F-DSP-04
        self.clock.advance(30.0)
        self.assertEqual(self.cab(3).floor, 7)
        self.assertIsNone(self.ec.dispatcher.request(7, UP), "served")
        self.assertFalse(self.hall_lamp(7, UP))
        self.sim.present_card(3, RESIDENT)            # F-ACC-02
        self.assertEqual(self.message(3), "Select your floor")
        self.sim.press_floor_button(3, 12)                 # F-CAB-01
        self.assertIn(12, self.cab(3).pending_queue)
        self.assertTrue(self.sim.lamps["cab3.floor12"])
        self.clock.advance(60.0)
        self.assertEqual(self.cab(3).floor, 12)            # F-CAB-08
        self.assertFalse(self.sim.lamps["cab3.floor12"])
        kinds = self.kinds()
        for kind in ("REQUEST_ACCEPTED", "REQUEST_ASSIGNED", "REQUEST_SERVED",
                     "CARD_CHECK", "FLOOR_STOP_REGISTERED", "FLOOR_STOP_SERVED"):
            self.assertIn(kind, kinds)
        self.assertEqual(verify_records(self.ec.log.records), [])   # N-SEC-04

    def test_f_cab_02_a_floor_not_permitted_is_refused_through_the_arbiter(self):
        self.sim.present_card(1, RESIDENT)
        self.sim.press_floor_button(1, 15)
        self.assertNotIn(15, self.cab(1).pending_queue)
        self.assertEqual(self.message(1), "floor not permitted")


# ======================================================================
# Staff inputs: F-EM-06 gate, modes, reset
# ======================================================================

class TestStaffInputs(ControllerTestCase):

    def test_f_em_06_a_mode_change_during_a_fault_is_rejected_and_not_queued(self):
        """Acceptance: request a mode during an active fault, clear it; no change."""
        self.sim.set_emergency_stop(2, True)
        self.sim.turn_mode_key(2, OperatingMode.SERVICE)
        self.assertIs(self.cab(2).mode, OperatingMode.AUTO)
        self.assertIn("STAFF_MODE_REJECTED", self.kinds())
        self.sim.set_emergency_stop(2, False)
        self.sim.staff_reset(2, STAFF)
        self.clock.advance(1.0)
        self.assertIs(self.cab(2).mode, OperatingMode.AUTO)
        self.sim.turn_mode_key(2, OperatingMode.SERVICE)    # a fresh request
        self.assertIs(self.cab(2).mode, OperatingMode.SERVICE)

    def test_f_mod_10_hold_through_the_key(self):
        self.sim.turn_mode_key(1, OperatingMode.HOLD)
        self.assertIs(self.cab(1).mode, OperatingMode.HOLD)
        self.clock.advance(120.0)
        self.assertIs(self.cab(1).doors.state, DoorState.OPEN)

    def test_f_mod_20_service_removes_the_cab_from_dispatching(self):
        self.sim.turn_mode_key(3, OperatingMode.SERVICE)
        self.sim.press_elevator_button(7, UP)
        self.assertNotEqual(self.ec.dispatcher.request(7, UP).assigned_cab, 3)

    def test_f_flt_08_a_door_fault_reset_reaches_the_door_controller(self):
        self.sim.inject_fault(2, FaultKind.DOOR_FAULT)
        self.sim.clear_fault(2)
        self.clock.advance(0.5)
        self.cab(2).doors._faulted = True                   # as doors.py would
        self.sim.staff_reset(2, STAFF)
        self.assertFalse(self.cab(2).doors.faulted)

    def test_n_sec_01_no_mode_change_while_off(self):
        self.sim.turn_power_key(False)
        self.sim.turn_mode_key(1, OperatingMode.HOLD)
        self.assertIs(self.cab(1).mode, OperatingMode.AUTO)


# ======================================================================
# Fire, end to end (F-FIR-01 … F-FIR-08 through every module)
# ======================================================================

class TestFireEndToEnd(ControllerTestCase):

    def test_f_fir_01_to_05_requests_cancelled_and_healthy_cabs_parked_open(self):
        self.sim.press_elevator_button(20, DOWN)
        self.select(3, 14)
        self.sim.set_fire_alarm(True)
        self.assertEqual(self.ec.dispatcher.active_requests(), [])      # F-FIR-02
        self.assertFalse(self.hall_lamp(20, DOWN))
        self.assertFalse(self.cab(3).pending_queue)
        self.sim.press_elevator_button(9, UP)                           # F-FIR-01
        self.sim.press_floor_button(2, 9)
        self.assertIsNone(self.ec.dispatcher.request(9, UP))
        self.assertFalse(self.cab(2).pending_queue)
        self.clock.advance(90.0)
        for cab_id in self.config.ALL_CAB_IDS:                          # F-FIR-03
            self.assertEqual(self.cab(cab_id).floor, 1, cab_id)
            self.assertIs(self.cab(cab_id).doors.state, DoorState.OPEN)  # F-FIR-05
            self.assertEqual(self.position(cab_id), "FIRE RECALL")

    def test_f_fir_07_a_faulted_cab_shows_fire_recall_blocked(self):
        self.sim.set_emergency_stop(4, True)
        self.sim.set_fire_alarm(True)
        self.clock.advance(60.0)
        self.assertEqual(self.cab(4).floor, 15)
        self.assertEqual(self.message(4), MESSAGE_FIRE_RECALL_BLOCKED)
        self.assertEqual(self.position(4), "OUT OF SERVICE")

    def test_f_fir_07_overload_outranks_the_fire_message(self):
        self.sim.set_load(2, 1050.0)
        self.sim.set_fire_alarm(True)
        self.assertEqual(self.message(2), MESSAGE_OVERLOAD)

    def test_f_fir_08_release_needs_alarm_cleared_and_reset(self):
        self.sim.set_fire_alarm(True)
        self.clock.advance(90.0)
        self.sim.set_fire_alarm(False)
        self.sim.press_elevator_button(9, UP)
        self.assertIsNone(self.ec.dispatcher.request(9, UP), "still suspended")
        self.sim.staff_reset(None, STAFF)
        self.assertFalse(self.cab(2).recalling)
        self.assertTrue(self.cab(2).view().in_service)
        self.sim.press_elevator_button(9, UP)
        self.assertIsNotNone(self.ec.dispatcher.request(9, UP).assigned_cab)

    def test_f_fir_08_release_while_off_keeps_service_suspended(self):
        """Review M3: the fire release does not override Turn OFF."""
        self.sim.set_fire_alarm(True)
        self.sim.turn_power_key(False)
        self.sim.set_fire_alarm(False)
        self.sim.staff_reset(None, STAFF)
        self.sim.press_elevator_button(9, UP)
        self.assertIsNone(self.ec.dispatcher.request(9, UP))

    def test_f_acc_10_card_reader_is_off_during_fire(self):
        self.sim.set_fire_alarm(True)
        checks = len(self.ec.log.find("CARD_CHECK"))
        self.sim.present_card(1, RESIDENT)
        self.assertEqual(len(self.ec.log.find("CARD_CHECK")), checks)

    def test_f_em_05_fire_activation_clearance_and_reset_are_logged(self):
        self.sim.set_fire_alarm(True)
        self.sim.set_fire_alarm(False)
        self.sim.staff_reset(None, STAFF)
        for kind in ("FIRE_ALARM", "FIRE_ALARM_CLEARED", "FIRE_RESET"):
            self.assertIn(kind, self.kinds())
        self.assertEqual(self.ec.log.verify(), [])


# ======================================================================
# Overload, alarm, messages through the whole EC
# ======================================================================

class TestOverloadAndAlarm(ControllerTestCase):

    def overload_while_moving(self):
        self.select(2, 12)
        self.clock.advance(3.0)
        self.sim.set_load(2, 1050.0)
        self.clock.advance(1.0)

    def test_f_ovl_03_stop_inhibit_and_reset_only_after_resolved(self):
        self.overload_while_moving()
        self.assertIs(self.cab(2).motion, MotionState.STOPPED)
        self.assertFalse(self.ec.monitor.is_available(2))
        self.sim.staff_reset(2, STAFF)
        self.assertFalse(self.ec.monitor.is_available(2), "still overloaded")
        self.sim.set_load(2, 300.0)
        self.clock.advance(1.0)
        self.assertFalse(self.ec.monitor.is_available(2), "needs a reset")
        self.sim.staff_reset(2, STAFF)
        self.clock.advance(1.0)
        self.assertTrue(self.ec.monitor.is_available(2))
        self.assertIsNone(self.ec.conditions.inhibitor(2))

    def test_f_flt_05_a_cab_stopped_between_floors_asks_for_the_alarm(self):
        self.overload_while_moving()
        self.sim.set_load(2, 300.0)
        self.clock.advance(1.0)
        self.assertEqual(self.message(2), MESSAGE_ASSISTANCE)

    def test_f_alm_01_the_bell_rings_even_when_off(self):
        self.sim.turn_power_key(False)
        self.sim.press_alarm(3)
        self.assertTrue(self.sim.bells.get(3))
        self.sim.press_alarm(3, False)
        self.assertFalse(self.sim.bells.get(3))


class TestBuildingWideInputs(ControllerTestCase):
    """An input that reaches every cab is dispatched on the whole picture."""

    def test_f_dsp_04_power_restored_waiting_request_goes_to_nearest_cab(self):
        self.sim.send_power_event(PowerEvent.MAIN_POWER_LOST)
        self.clock.advance(1.0)
        self.sim.press_elevator_button(16, UP)            # nobody can take it
        self.clock.advance(1.0)
        self.assertIsNone(self.ec.dispatcher.request(16, UP).assigned_cab)
        self.sim.send_power_event(PowerEvent.MAIN_POWER_RESTORED)
        # cab 4 waits at 15, one floor away; cab 1 at the lobby heard first
        self.assertEqual(self.ec.dispatcher.request(16, UP).assigned_cab, 4)

    def _three_calls_for_cab_4(self):
        for floor in (20, 21, 22):                        # cab 4 at 15 is nearest
            self.sim.press_elevator_button(floor, UP)
            self.sim.release_elevator_button(floor, UP)
        self.clock.advance(0.5)
        self.assertGreaterEqual(len(self.ec.dispatcher.assigned_requests(4)), 2)

    def test_f_dsp_14_power_lost_with_several_calls_on_one_cab(self):
        """Found with the live console: three calls, then a power cut, crashed."""
        self._three_calls_for_cab_4()
        self.sim.send_power_event(PowerEvent.MAIN_POWER_LOST)
        self.clock.advance(1.0)
        self.assertEqual(self.ec.dispatcher.assigned_requests(4), [])
        self.sim.send_power_event(PowerEvent.MAIN_POWER_RESTORED)
        self.clock.advance(1.0)
        for floor in (20, 21, 22):
            self.assertIsNotNone(self.ec.dispatcher.request(floor, UP).assigned_cab)

    def test_f_dsp_14_cab_lost_with_several_calls_reassigns_all_of_them(self):
        self._three_calls_for_cab_4()
        self.sim.set_emergency_stop(4, True)
        self.clock.advance(1.0)
        self.assertEqual(self.ec.dispatcher.assigned_requests(4), [])
        for floor in (20, 21, 22):
            self.assertNotIn(self.ec.dispatcher.request(floor, UP).assigned_cab, (None, 4))


class TestArchitecture(unittest.TestCase):

    def test_n_con_08_controller_does_not_import_the_simulator(self):
        import ec.controller
        import pathlib
        source = pathlib.Path(ec.controller.__file__).read_text(encoding="utf-8")
        imports = [l for l in source.splitlines() if l.startswith(("import ", "from "))]
        self.assertFalse(any("simulator" in l for l in imports))


if __name__ == "__main__":
    unittest.main()
