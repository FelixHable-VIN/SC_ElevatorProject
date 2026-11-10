"""Tests for the door state machine — SRS 3.2.5, Figure 5.

One test per acceptance criterion of F-DR-01 to F-DR-11, plus the door
fault of F-FLT-02 and the HOLD / SERVICE deviations.

Simulator timing used below: a cab sits at B1, stopped in the door zone.
Opening takes 2.0 s, closing 3.0 s. So in the baseline scenario the
doors report fully open at t = 2.0 and PERIOD TIME (5 s) runs out at
t = 7.0.
"""

import unittest
from typing import List, Optional, Tuple

from ec.clock import SimulationClock
from ec.config import Config
from ec.doors import MESSAGE_OBSTRUCTION, MESSAGE_OVERLOAD, DoorController
from ec.equipment import ElevatorEquipment, EquipmentObserver
from ec.signals import Direction, DoorState, DoorwayState, FaultKind, OperatingMode
from ec.simulator import EquipmentSimulator

CAB = 1
FULLY_OPEN_AT = 2.0          # simulator DOOR_OPEN_TIME


class _DoorAdapter(EquipmentObserver):
    """Routes the simulator's door signals into one DoorController."""

    def __init__(self, doors: DoorController) -> None:
        self.doors = doors

    def on_doors_fully_open(self, cab_id, at):
        if cab_id == self.doors.cab_id:
            self.doors.on_doors_fully_open()

    def on_doors_closed_and_locked(self, cab_id, at):
        if cab_id == self.doors.cab_id:
            self.doors.on_doors_closed_and_locked()

    def on_doorway(self, cab_id, state, at):
        if cab_id == self.doors.cab_id:
            self.doors.on_doorway(state)

    def on_load(self, cab_id, kg, valid, at):
        if cab_id == self.doors.cab_id:
            self.doors.on_load(kg, valid)

    def on_stopped(self, cab_id, floor, in_door_zone, at):
        if cab_id == self.doors.cab_id:
            self.doors.set_cab_stationary_in_door_zone(in_door_zone)

    def on_motion_started(self, cab_id, direction, at):
        if cab_id == self.doors.cab_id:
            self.doors.set_cab_stationary_in_door_zone(False)


class FakeEquipment(ElevatorEquipment):
    """Accepts every command and never reports anything back.

    Used where a test needs a command to go unconfirmed, such as the
    DOOR OPERATION TIMEOUT of F-FLT-02.
    """

    def __init__(self) -> None:
        self.calls: List[Tuple[str, tuple]] = []

    def _record(self, name, *args):
        self.calls.append((name, args))

    def names(self) -> List[str]:
        return [name for name, _ in self.calls]

    def move_up(self, cab_id): self._record("move_up", cab_id)
    def move_down(self, cab_id): self._record("move_down", cab_id)
    def slow_down(self, cab_id): self._record("slow_down", cab_id)
    def stop(self, cab_id): self._record("stop", cab_id)
    def open_doors(self, cab_id): self._record("open_doors", cab_id)
    def close_doors(self, cab_id): self._record("close_doors", cab_id)
    def close_doors_nudging(self, cab_id): self._record("close_doors_nudging", cab_id)
    def set_cab_position_display(self, cab_id, text): self._record("pos", cab_id, text)
    def set_cab_message(self, cab_id, message): self._record("msg", cab_id, message)
    def set_floor_display(self, floor, cab_id, text): self._record("fd", floor, cab_id)
    def set_arrival_indicator(self, floor, cab_id, direction, lit): self._record("ai")
    def set_floor_button_lamp(self, cab_id, floor, lit): self._record("fbl")
    def set_elevator_request_lamp(self, floor, direction, lit): self._record("erl")
    def set_assigned_cab_indicator(self, floor, direction, cab_id): self._record("aci")
    def set_buzzer(self, cab_id, on): self._record("set_buzzer", cab_id, on)
    def set_alarm_bell(self, cab_id, on): self._record("bell", cab_id, on)
    def play_arrival_chime(self, cab_id, floor, times): self._record("chime")
    def announce_floor(self, cab_id, floor): self._record("voice")
    def play_card_tone(self, cab_id, accepted): self._record("tone")
    def send_staff_alert(self, message): self._record("alert", message)
    def export_event_log(self, records): self._record("export"); return True


class DoorTestCase(unittest.TestCase):
    """Cab 1 at B1, stopped in the door zone, doors closed, in AUTO."""

    def setUp(self):
        self.clock = SimulationClock()
        self.config = Config()
        self.sim = EquipmentSimulator(self.clock, self.config, heartbeat=False)
        self.events: List[Tuple[float, str, str]] = []
        self.faults: List[Tuple[float, int, FaultKind, str]] = []
        self.closed: List[float] = []
        self.doors = DoorController(
            CAB, self.clock, self.sim, self.config,
            on_event=lambda k, d: self.events.append((self.clock.now, k, d)),
            on_fault=lambda c, k, d: self.faults.append((self.clock.now, c, k, d)),
            on_closed=lambda c: self.closed.append(self.clock.now),
        )
        self.sim.set_observer(_DoorAdapter(self.doors))

    # helpers ----------------------------------------------------------

    def open_and_settle(self):
        """Open the doors and advance to the 'fully open' signal."""
        self.doors.open_for_service()
        self.clock.advance(FULLY_OPEN_AT)
        self.assertIs(self.doors.state, DoorState.OPEN)

    def door_state(self) -> DoorState:
        return self.sim.status(CAB).door_state

    def buzzer(self) -> bool:
        return self.sim.buzzers.get(CAB, False)

    def message(self) -> str:
        return self.sim.displays.get(f"cab{CAB}.message", "")


# ======================================================================
# F-DR-01  doors open and stay fully open for PERIOD TIME
# ======================================================================

class TestFDR01(DoorTestCase):

    def test_f_dr_01_doors_open_when_the_cab_serves_a_floor(self):
        self.doors.open_for_service()
        self.assertIs(self.door_state(), DoorState.OPENING)
        self.clock.advance(FULLY_OPEN_AT)
        self.assertIs(self.door_state(), DoorState.OPEN)

    def test_f_dr_01_doors_stay_fully_open_for_period_time(self):
        """Acceptance: open and remain fully open for 5 s +/- 0.2 s."""
        self.open_and_settle()
        self.clock.advance(self.config.PERIOD_TIME - 0.2)
        self.assertIs(self.doors.state, DoorState.OPEN)
        self.clock.advance(0.4)
        self.assertIs(self.doors.state, DoorState.CLOSING)

    def test_f_dr_01_period_time_is_counted_from_the_fully_open_signal(self):
        """The dwell starts at 'doors fully open', not at the open command."""
        commanded_at = self.clock.now
        self.open_and_settle()
        opened_at = self.clock.now
        self.assertAlmostEqual(opened_at - commanded_at, FULLY_OPEN_AT, places=6)
        self.clock.advance(self.config.PERIOD_TIME)
        self.assertIs(self.doors.state, DoorState.CLOSING)
        self.assertAlmostEqual(
            self.clock.now - opened_at, self.config.PERIOD_TIME, places=6
        )


# ======================================================================
# F-DR-02  close when PERIOD TIME expires, unless blocked
# ======================================================================

class TestFDR02(DoorTestCase):

    def test_f_dr_02_closing_starts_at_the_end_of_period_time(self):
        self.open_and_settle()
        self.clock.advance(self.config.PERIOD_TIME + 0.01)
        self.assertIs(self.door_state(), DoorState.CLOSING)

    def test_f_dr_02_not_blocked_in_the_normal_case(self):
        self.open_and_settle()
        self.assertIsNone(self.doors._close_blocked_reason())

    def test_f_dr_02_hold_prevents_closing(self):
        """F-MOD-14: in HOLD the doors stay open without a time limit."""
        self.open_and_settle()
        self.doors.set_mode(OperatingMode.HOLD)
        self.clock.advance(120.0)
        self.assertIs(self.doors.state, DoorState.OPEN)

    def test_f_dr_02_service_prevents_closing(self):
        """F-MOD-24: in SERVICE the doors stay open."""
        self.open_and_settle()
        self.doors.set_mode(OperatingMode.SERVICE)
        self.clock.advance(120.0)
        self.assertIs(self.doors.state, DoorState.OPEN)

    def test_f_dr_02_obstruction_prevents_closing(self):
        self.open_and_settle()
        self.sim.set_doorway(CAB, True)
        self.clock.advance(self.config.PERIOD_TIME + 1.0)
        self.assertIs(self.doors.state, DoorState.OPEN)

    def test_f_dr_02_overload_prevents_closing(self):
        self.open_and_settle()
        self.sim.set_load(CAB, self.config.MAXIMUM_WEIGHT + 50)
        self.clock.advance(self.config.PERIOD_TIME + 1.0)
        self.assertIs(self.doors.state, DoorState.OPEN)

    def test_f_dr_02_held_open_button_prevents_closing(self):
        self.open_and_settle()
        self.doors.on_open_button(True)
        self.clock.advance(60.0)
        self.assertIs(self.doors.state, DoorState.OPEN)

    def test_f_dr_02_doors_close_after_the_mode_returns_to_auto(self):
        """F-MOD-03: returning to AUTO starts the normal door-close cycle."""
        self.open_and_settle()
        self.doors.set_mode(OperatingMode.HOLD)
        self.clock.advance(30.0)
        self.doors.set_mode(OperatingMode.AUTO)
        self.clock.advance(self.config.PERIOD_TIME + 0.1)
        self.assertIs(self.doors.state, DoorState.CLOSING)


# ======================================================================
# F-DR-03 / F-DR-04  Open Door Request
# ======================================================================

class TestFDR03(DoorTestCase):

    def test_f_dr_03_reopens_within_half_a_second_during_closing(self):
        """Acceptance: press Open during closing; doors reverse within 0.5 s."""
        self.open_and_settle()
        self.clock.advance(self.config.PERIOD_TIME + 0.5)
        self.assertIs(self.doors.state, DoorState.CLOSING)
        pressed_at = self.clock.now
        self.doors.on_open_button(True)
        self.doors.on_open_button(False)
        self.assertIs(self.door_state(), DoorState.OPENING)
        self.assertLessEqual(self.clock.now - pressed_at, 0.5)

    def test_f_dr_03_period_time_restarts_once_fully_open_again(self):
        """Acceptance: then stay open 5 s."""
        self.open_and_settle()
        self.clock.advance(self.config.PERIOD_TIME + 0.5)
        self.doors.on_open_button(True)
        self.doors.on_open_button(False)
        self.clock.advance(FULLY_OPEN_AT)
        self.assertIs(self.doors.state, DoorState.OPEN)
        reopened_at = self.clock.now
        self.clock.advance(self.config.PERIOD_TIME - 0.1)
        self.assertIs(self.doors.state, DoorState.OPEN)
        self.clock.advance(0.2)
        self.assertIs(self.doors.state, DoorState.CLOSING)
        self.assertAlmostEqual(
            self.clock.now - reopened_at, self.config.PERIOD_TIME + 0.1, places=6
        )

    def test_f_dr_03_holding_the_button_keeps_the_doors_open(self):
        self.open_and_settle()
        self.doors.on_open_button(True)
        self.clock.advance(60.0)
        self.assertIs(self.doors.state, DoorState.OPEN)
        self.doors.on_open_button(False)
        self.clock.advance(self.config.PERIOD_TIME + 0.1)
        self.assertIs(self.doors.state, DoorState.CLOSING)

    def test_f_dr_03_reopens_from_the_closed_state(self):
        self.open_and_settle()
        self.clock.advance(20.0)
        self.assertIs(self.doors.state, DoorState.CLOSED)
        self.doors.on_open_button(True)
        self.assertIs(self.door_state(), DoorState.OPENING)


class TestFDR04(DoorTestCase):

    def test_f_dr_04_open_request_ignored_while_moving(self):
        """Acceptance: press Open while moving; no door command is issued."""
        self.sim.move_up(CAB)
        self.clock.advance(1.0)
        self.doors.on_open_button(True)
        self.clock.advance(3.0)
        self.assertIs(self.door_state(), DoorState.CLOSED)

    def test_f_dr_04_open_request_ignored_outside_a_door_zone(self):
        self.sim.place_cab_between_floors(CAB, 8)
        self.doors.on_open_button(True)
        self.clock.advance(3.0)
        self.assertIs(self.door_state(), DoorState.CLOSED)


# ======================================================================
# F-DR-05  Close Door Request
# ======================================================================

class TestFDR05(DoorTestCase):

    def test_f_dr_05_press_before_minimum_open_time_waits(self):
        """Acceptance: press 1 s after fully open; closing starts at 3 s."""
        self.open_and_settle()
        opened_at = self.clock.now
        self.clock.advance(1.0)
        self.doors.on_close_button(True)
        self.assertIs(self.doors.state, DoorState.OPEN)
        self.clock.advance(self.config.DOOR_MINIMUM_OPEN_TIME - 1.0 + 0.01)
        self.assertIs(self.doors.state, DoorState.CLOSING)
        self.assertAlmostEqual(
            self.clock.now - opened_at,
            self.config.DOOR_MINIMUM_OPEN_TIME + 0.01, places=6,
        )

    def test_f_dr_05_press_after_minimum_open_time_closes_at_once(self):
        """Acceptance: press at 4 s; closing starts at once."""
        self.open_and_settle()
        self.clock.advance(4.0)
        self.doors.on_close_button(True)
        self.assertIs(self.door_state(), DoorState.CLOSING)

    def test_f_dr_05_ignored_in_service(self):
        """F-MOD-24: SERVICE ignores passenger Close Door Requests."""
        self.open_and_settle()
        self.doors.set_mode(OperatingMode.SERVICE)
        self.clock.advance(4.0)
        self.doors.on_close_button(True)
        self.assertIs(self.doors.state, DoorState.OPEN)

    def test_f_dr_05_ignored_in_hold(self):
        self.open_and_settle()
        self.doors.set_mode(OperatingMode.HOLD)
        self.clock.advance(4.0)
        self.doors.on_close_button(True)
        self.assertIs(self.doors.state, DoorState.OPEN)


# ======================================================================
# F-DR-06 / F-DR-07 / F-DR-08  obstruction
# ======================================================================

class TestFDR06(DoorTestCase):

    def test_f_dr_06_obstruction_during_closing_reopens_within_point_two(self):
        """Acceptance: obstruct mid-close; open command within 0.2 s."""
        self.open_and_settle()
        self.clock.advance(self.config.PERIOD_TIME + 1.0)
        self.assertIs(self.doors.state, DoorState.CLOSING)
        obstructed_at = self.clock.now
        self.sim.set_doorway(CAB, True)
        self.assertIs(self.door_state(), DoorState.OPENING)
        self.assertLessEqual(self.clock.now - obstructed_at, 0.2)

    def test_f_dr_06_period_time_restarts_after_the_doorway_clears(self):
        self.open_and_settle()
        self.clock.advance(self.config.PERIOD_TIME + 1.0)
        self.sim.set_doorway(CAB, True)
        self.clock.advance(0.5)
        self.sim.set_doorway(CAB, False)
        self.clock.advance(FULLY_OPEN_AT)
        self.assertIs(self.doors.state, DoorState.OPEN)
        reopened_at = self.clock.now
        self.clock.advance(self.config.PERIOD_TIME + 0.01)
        self.assertIs(self.doors.state, DoorState.CLOSING)
        self.assertAlmostEqual(
            self.clock.now - reopened_at, self.config.PERIOD_TIME + 0.01, places=6
        )

    def test_decision_a_obstruction_while_open_holds_period_time(self):
        """SRS ambiguity: Figure 5 says 'timer restarted or held'.

        We hold the timer while the doorway is blocked and restart it on
        clearance, so the doors do not shut the instant it clears.
        """
        self.open_and_settle()
        self.clock.advance(4.0)                      # 1 s of PERIOD TIME left
        self.sim.set_doorway(CAB, True)
        # Stay below OBSTRUCTION TIME LIMIT so F-DR-08 nudging stays out.
        self.clock.advance(self.config.OBSTRUCTION_TIME_LIMIT - 1.0)
        self.assertIs(self.doors.state, DoorState.OPEN)
        self.sim.set_doorway(CAB, False)
        self.clock.advance(self.config.PERIOD_TIME - 0.1)
        self.assertIs(self.doors.state, DoorState.OPEN)   # full 5 s, not 1 s
        self.clock.advance(0.2)
        self.assertIs(self.doors.state, DoorState.CLOSING)


class TestFDR07(DoorTestCase):

    def test_f_dr_07_buzzer_and_message_after_obstruction_time_limit(self):
        """Acceptance: obstruct for 21 s; buzzer and message active from 20 s."""
        self.open_and_settle()
        self.sim.set_doorway(CAB, True)
        self.clock.advance(self.config.OBSTRUCTION_TIME_LIMIT - 0.1)
        self.assertFalse(self.buzzer())
        self.clock.advance(0.2)
        self.assertTrue(self.buzzer())
        self.assertEqual(self.message(), MESSAGE_OBSTRUCTION)

    def test_f_dr_07_event_is_recorded(self):
        """Acceptance: event logged."""
        self.open_and_settle()
        self.sim.set_doorway(CAB, True)
        self.clock.advance(self.config.OBSTRUCTION_TIME_LIMIT + 1.0)
        kinds = [kind for _, kind, _ in self.events]
        self.assertIn("DOOR_OBSTRUCTION", kinds)

    def test_f_dr_07_warning_stops_when_the_obstruction_clears(self):
        self.open_and_settle()
        self.sim.set_doorway(CAB, True)
        self.clock.advance(self.config.OBSTRUCTION_TIME_LIMIT + 1.0)
        self.sim.set_doorway(CAB, False)
        self.assertFalse(self.buzzer())
        self.assertEqual(self.message(), "")

    def test_f_dr_07_short_obstruction_raises_no_warning(self):
        self.open_and_settle()
        self.sim.set_doorway(CAB, True)
        self.clock.advance(5.0)
        self.sim.set_doorway(CAB, False)
        self.clock.advance(30.0)
        self.assertFalse(self.buzzer())


class TestFDR08(DoorTestCase):

    def test_f_dr_08_nudging_starts_after_the_obstruction_time_limit(self):
        self.open_and_settle()
        self.sim.set_doorway(CAB, True)
        self.clock.advance(self.config.OBSTRUCTION_TIME_LIMIT + 0.1)
        self.assertIs(self.doors.state, DoorState.NUDGING)
        self.assertIs(self.door_state(), DoorState.NUDGING)

    def test_f_dr_08_buzzer_sounds_while_nudging(self):
        self.open_and_settle()
        self.sim.set_doorway(CAB, True)
        self.clock.advance(self.config.OBSTRUCTION_TIME_LIMIT + 0.1)
        self.assertTrue(self.buzzer())

    def test_f_dr_08_nudging_completes_once_the_doorway_is_clear(self):
        """Acceptance: obstruct for 20 s, then clear; doors close slowly."""
        self.open_and_settle()
        self.sim.set_doorway(CAB, True)
        self.clock.advance(self.config.OBSTRUCTION_TIME_LIMIT + 0.1)
        self.sim.set_doorway(CAB, False)
        self.clock.advance(8.0)
        self.assertIs(self.doors.state, DoorState.CLOSED)

    def test_decision_b_new_obstruction_during_nudging_reopens(self):
        """SRS conflict: 3.2.5 says 'stops the doors', Figure 5 says Opening.

        We follow Figure 5; merely stopping would leave a half-closed
        door that nothing reopens.
        """
        self.open_and_settle()
        self.sim.set_doorway(CAB, True)
        self.clock.advance(self.config.OBSTRUCTION_TIME_LIMIT + 0.1)
        self.sim.set_doorway(CAB, False)
        self.clock.advance(1.0)
        self.assertIs(self.doors.state, DoorState.NUDGING)
        self.sim.set_doorway(CAB, True)
        self.assertIs(self.doors.state, DoorState.OPENING)

    def test_f_dr_08_is_skipped_when_the_equipment_cannot_nudge(self):
        """DEC-09: nudging applies only where the equipment supports it."""
        clock = SimulationClock()
        config = Config.load({"NUDGING_SUPPORTED": False})
        sim = EquipmentSimulator(clock, config, heartbeat=False)
        doors = DoorController(CAB, clock, sim, config)
        sim.set_observer(_DoorAdapter(doors))
        doors.open_for_service()
        clock.advance(FULLY_OPEN_AT)
        sim.set_doorway(CAB, True)
        clock.advance(config.OBSTRUCTION_TIME_LIMIT + 1.0)
        self.assertIs(doors.state, DoorState.OPEN)
        self.assertTrue(sim.buzzers.get(CAB, False))


# ======================================================================
# F-DR-09  overload
# ======================================================================

class TestFDR09(DoorTestCase):

    def test_f_dr_09_overload_keeps_the_doors_open_with_buzzer_and_message(self):
        """Acceptance: load 1,050 kg; doors stay open, buzzer, OVERLOAD."""
        self.open_and_settle()
        self.sim.set_load(CAB, 1050.0)
        self.clock.advance(self.config.PERIOD_TIME + 5.0)
        self.assertIs(self.doors.state, DoorState.OPEN)
        self.assertTrue(self.buzzer())
        self.assertEqual(self.message(), MESSAGE_OVERLOAD)

    def test_f_dr_09_normal_close_after_the_load_drops(self):
        """Acceptance: drop to 950 kg; normal close after 5 s."""
        self.open_and_settle()
        self.sim.set_load(CAB, 1050.0)
        self.clock.advance(10.0)
        self.sim.set_load(CAB, 950.0)
        self.assertFalse(self.buzzer())
        self.assertEqual(self.message(), "")
        cleared_at = self.clock.now
        self.clock.advance(self.config.PERIOD_TIME - 0.1)
        self.assertIs(self.doors.state, DoorState.OPEN)
        self.clock.advance(0.2)
        self.assertIs(self.doors.state, DoorState.CLOSING)
        self.assertAlmostEqual(
            self.clock.now - cleared_at, self.config.PERIOD_TIME + 0.1, places=6
        )

    def test_f_ovl_01_exactly_maximum_weight_is_not_an_overload(self):
        """F-OVL-01: at 1,000 kg overload is inactive; at 1,001 kg active."""
        self.open_and_settle()
        self.sim.set_load(CAB, self.config.MAXIMUM_WEIGHT)
        self.assertFalse(self.buzzer())
        self.sim.set_load(CAB, self.config.MAXIMUM_WEIGHT + 1)
        self.assertTrue(self.buzzer())

    def test_f_cab_26_overload_takes_precedence_over_the_doorway_message(self):
        """F-CAB-26: if several messages apply, OVERLOAD is shown."""
        self.open_and_settle()
        self.sim.set_doorway(CAB, True)
        self.clock.advance(self.config.OBSTRUCTION_TIME_LIMIT + 0.1)
        self.assertEqual(self.message(), MESSAGE_OBSTRUCTION)
        self.sim.set_load(CAB, 1050.0)
        self.assertEqual(self.message(), MESSAGE_OVERLOAD)

    def test_f_dr_09_overload_during_closing_reopens(self):
        self.open_and_settle()
        self.clock.advance(self.config.PERIOD_TIME + 0.5)
        self.assertIs(self.doors.state, DoorState.CLOSING)
        self.sim.set_load(CAB, 1050.0)
        self.assertIs(self.door_state(), DoorState.OPENING)


# ======================================================================
# F-DR-10 / F-DR-11  safety interlocks
# ======================================================================

class TestFDR10(DoorTestCase):

    def test_f_dr_10_no_open_command_outside_a_valid_door_zone(self):
        """Acceptance / N-SAF-02: no open-door command is issued."""
        self.sim.place_cab_between_floors(CAB, 8)
        self.assertFalse(self.doors.open_for_service())
        self.clock.advance(5.0)
        self.assertIs(self.door_state(), DoorState.CLOSED)

    def test_f_dr_10_no_open_command_while_the_cab_is_moving(self):
        self.sim.move_up(CAB)
        self.clock.advance(1.0)
        self.assertFalse(self.doors.open_for_service())
        self.clock.advance(3.0)
        self.assertIs(self.door_state(), DoorState.CLOSED)

    def test_f_dr_10_opening_resumes_once_the_cab_is_back_in_a_door_zone(self):
        self.sim.place_cab_between_floors(CAB, 8)
        self.assertFalse(self.doors.open_for_service())
        self.doors.set_cab_stationary_in_door_zone(True)
        self.assertTrue(self.doors.open_for_service())


class TestFDR11(DoorTestCase):

    def test_f_dr_11_ready_to_move_only_when_closed_and_locked(self):
        """Acceptance: doors closed but lock signal missing -> not ready."""
        self.assertTrue(self.doors.is_ready_to_move())
        self.doors.open_for_service()
        self.assertFalse(self.doors.is_ready_to_move())     # OPENING
        self.clock.advance(FULLY_OPEN_AT)
        self.assertFalse(self.doors.is_ready_to_move())     # OPEN
        self.clock.advance(self.config.PERIOD_TIME + 0.1)
        self.assertFalse(self.doors.is_ready_to_move())     # CLOSING
        self.clock.advance(5.0)
        self.assertTrue(self.doors.is_ready_to_move())      # CLOSED

    def test_f_dr_11_closed_callback_fires_once_per_cycle(self):
        self.open_and_settle()
        self.clock.advance(20.0)
        self.assertEqual(len(self.closed), 1)


# ======================================================================
# F-FLT-02  door operation timeout
# ======================================================================

class TestFFLT02(unittest.TestCase):
    """A command that is never confirmed must become a door fault."""

    def setUp(self):
        self.clock = SimulationClock()
        self.config = Config()
        self.equipment = FakeEquipment()
        self.faults = []
        self.doors = DoorController(
            CAB, self.clock, self.equipment, self.config,
            on_fault=lambda c, k, d: self.faults.append((self.clock.now, c, k, d)),
        )

    def test_f_flt_02_unconfirmed_open_becomes_a_door_fault(self):
        self.doors.open_for_service()
        self.clock.advance(self.config.DOOR_OPERATION_TIMEOUT - 0.1)
        self.assertEqual(self.faults, [])
        self.clock.advance(0.2)
        self.assertEqual(len(self.faults), 1)
        self.assertIs(self.faults[0][2], FaultKind.DOOR_FAULT)

    def test_f_flt_02_unconfirmed_close_becomes_a_door_fault(self):
        self.doors.open_for_service()
        self.doors.on_doors_fully_open()
        self.clock.advance(self.config.PERIOD_TIME + 0.1)
        self.assertEqual(self.faults, [])
        self.clock.advance(self.config.DOOR_OPERATION_TIMEOUT)
        self.assertEqual(len(self.faults), 1)

    def test_f_flt_02_no_automatic_retry_after_the_fault(self):
        """Acceptance: a fault is recorded and no move command follows."""
        self.doors.open_for_service()
        self.clock.advance(self.config.DOOR_OPERATION_TIMEOUT + 0.1)
        before = len(self.equipment.calls)
        self.clock.advance(120.0)
        self.assertEqual(len(self.equipment.calls), before)

    def test_f_flt_02_faulted_cab_is_never_ready_to_move(self):
        self.doors.open_for_service()
        self.clock.advance(self.config.DOOR_OPERATION_TIMEOUT + 0.1)
        self.assertTrue(self.doors.faulted)
        self.assertFalse(self.doors.is_ready_to_move())

    def test_f_flt_02_confirmed_command_raises_no_fault(self):
        self.doors.open_for_service()
        self.doors.on_doors_fully_open()
        self.clock.advance(self.config.DOOR_OPERATION_TIMEOUT + 1.0)
        self.doors.on_doors_closed_and_locked()
        self.clock.advance(60.0)
        self.assertEqual(self.faults, [])


if __name__ == "__main__":
    unittest.main()
