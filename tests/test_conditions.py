"""Tests for the overriding conditions — SRS 3.2.8.1, .2, .4, .6.

One test per acceptance criterion of F-EM-01…06, F-FIR-01…08,
F-OVL-01…04 and F-ALM-01…02, plus the Table 3.5 precedence order and
the recovery rule beneath it.

``cab.py`` does not exist yet, so travel is observed through the
``recall_cab`` callback and produced with the simulator. That is enough
to verify every decision this module makes; actually getting a cab to
the recall floor is cab.py's job and is covered by its own tests.
"""

import unittest
from typing import List, Optional, Tuple

from ec.clock import SimulationClock
from ec.conditions import (
    ABNORMAL_LOAD,
    MESSAGE_FIRE_RECALL_BLOCKED,
    MESSAGE_OVERLOAD,
    ConditionsController,
    Rank,
)
from ec.config import Config
from ec.recorder import Recorder
from ec.safety import SafetyMonitor
from ec.signals import (
    Direction,
    FaultKind,
    OperatingMode,
    PowerEvent,
    SignalName,
)
from ec.simulator import EquipmentSimulator

STAFF_CARD = "STAFF-1"
RECALL_FLOOR = 1


class ConditionsTestCase(unittest.TestCase):
    """Five cabs at B1, stopped in the door zone, nothing wrong."""

    def setUp(self):
        self.clock = SimulationClock()
        self.config = Config()
        self.sim = EquipmentSimulator(self.clock, self.config, heartbeat=False)
        # The project's own way of seeing what a module commanded.
        self.recorder = Recorder(self.clock)
        self.equipment = self.recorder.wrap_equipment(self.sim)

        self.recalled: List[Tuple[float, int, int]] = []
        self.opened: List[int] = []
        self.suspended: List[Tuple[bool, str]] = []
        self.cancelled: List[str] = []
        self.faults: List[Tuple[int, FaultKind, str]] = []
        self.available = {cab: True for cab in self.config.ALL_CAB_IDS}

        self.conditions = ConditionsController(
            self.clock, self.equipment, self.config,
            cab_available=lambda c: self.available[c],
            suspend_ordinary=lambda a, r: self.suspended.append((a, r)),
            cancel_ordinary_requests=lambda r: self.cancelled.append(r),
            recall_cab=lambda c, f: self.recalled.append((self.clock.now, c, f)),
            open_doors=lambda c: self.opened.append(c),
            report_fault=lambda c, k, d, **extra: self.faults.append((c, k, d)),
            is_staff=lambda cred: cred == STAFF_CARD,
        )
        self.sim.set_observer(self.conditions)
        # Everyone starts stopped at B1 in a door zone.
        for cab in self.config.ALL_CAB_IDS:
            self.conditions.on_stopped(cab, 0, True)

    # helpers ----------------------------------------------------------

    def kinds(self) -> List[str]:
        return [r.kind for r in self.conditions.records]

    def message(self, cab_id: int) -> str:
        return self.sim.displays.get(f"cab{cab_id}.message", "")

    def recalled_cabs(self) -> List[int]:
        return [cab for _, cab, _ in self.recalled]

    def put_between_floors(self, cab_id: int, lower: int) -> None:
        self.conditions.on_motion_started(cab_id, Direction.UP)
        self.conditions.on_floor_reached(cab_id, lower)
        self.conditions.on_stopped(cab_id, lower, False)


# ======================================================================
# F-EM-01 … F-EM-06  common handling
# ======================================================================

class TestFEM01(ConditionsTestCase):

    def test_f_em_01_clearing_one_condition_leaves_another_active(self):
        """Acceptance: fire alarm + cab fault, clear fire; the fault remains."""
        self.available[2] = False                      # a cab fault
        self.conditions.on_fire_alarm(True)
        self.conditions.on_fire_alarm(False)
        self.conditions.on_staff_reset(None, STAFF_CARD)
        self.assertFalse(self.conditions.fire_override)
        self.assertFalse(self.available[2])
        self.assertIs(self.conditions.governing_rank(2), Rank.MOVEMENT_INHIBITED)
        self.assertIs(self.conditions.governing_rank(1), Rank.ORDINARY)

    def test_f_em_01_overload_and_fire_are_held_separately(self):
        self.conditions.on_load(3, 1050.0, True)
        self.conditions.on_fire_alarm(True)
        self.conditions.on_fire_alarm(False)
        self.conditions.on_staff_reset(3, STAFF_CARD)
        self.assertTrue(self.conditions.is_overloaded(3))
        self.assertIs(self.conditions.governing_rank(3), Rank.MOVEMENT_INHIBITED)


class TestFEM02(ConditionsTestCase):

    def test_f_em_02_rank_1_outranks_fire_recall(self):
        """Acceptance: recall a cab with Emergency Stop active; no move command."""
        self.conditions.on_load(2, 1050.0, True)       # a rank-1 condition
        self.conditions.on_fire_alarm(True)
        self.assertNotIn(2, self.recalled_cabs())
        self.assertTrue(self.conditions.recall_blocked(2))

    def test_f_em_02_the_inhibitor_still_refuses_during_fire(self):
        self.conditions.on_load(2, 1050.0, True)
        self.conditions.on_fire_alarm(True)
        self.assertIsNotNone(self.conditions.inhibitor(2))


class TestFEM03(ConditionsTestCase):

    def test_f_em_03_fire_outranks_hold(self):
        """Acceptance: fire alarm while a healthy cab is in HOLD."""
        self.assertTrue(
            self.conditions.request_staff_mode(2, OperatingMode.HOLD))
        self.assertIs(self.conditions.governing_rank(2), Rank.STAFF_MODE)
        self.conditions.on_fire_alarm(True)
        self.assertIs(self.conditions.governing_rank(2), Rank.FIRE)
        self.assertIn(2, self.recalled_cabs())

    def test_f_em_03_fire_outranks_turn_off(self):
        """F-SYS-06: Turn OFF does not interrupt an active recall."""
        self.conditions.set_turned_off(True)
        self.conditions.on_fire_alarm(True)
        self.assertIs(self.conditions.governing_rank(1), Rank.FIRE)


class TestFEM04(ConditionsTestCase):

    def test_f_em_04_a_cab_specific_condition_leaves_the_others_alone(self):
        """Acceptance: inject a condition in cab 2; other cabs keep serving."""
        self.conditions.on_load(2, 1050.0, True)
        self.assertIs(self.conditions.governing_rank(2), Rank.MOVEMENT_INHIBITED)
        for other in (1, 3, 4, 5):
            self.assertIs(self.conditions.governing_rank(other), Rank.ORDINARY)
            self.assertTrue(self.conditions.ordinary_service_allowed(other))

    def test_f_em_04_a_building_wide_condition_reaches_every_cab(self):
        self.conditions.on_fire_alarm(True)
        for cab in self.config.ALL_CAB_IDS:
            self.assertIs(self.conditions.governing_rank(cab), Rank.FIRE)


class TestFEM05(ConditionsTestCase):

    def test_f_em_05_activation_and_clearance_are_both_recorded(self):
        """Acceptance: activate and clear; the record names the cab and both."""
        self.conditions.on_load(3, 1050.0, True)
        self.conditions.on_load(3, 900.0, True)
        records = [r for r in self.conditions.records if r.cab_id == 3]
        self.assertEqual([r.kind for r in records],
                         ["OVERLOAD", "OVERLOAD_CLEARED"])

    def test_f_em_05_every_record_carries_a_timestamp_and_a_scope(self):
        self.clock.advance(12.5)
        self.conditions.on_fire_alarm(True)
        rec = self.conditions.records[0]
        self.assertEqual(rec.time, 12.5)
        self.assertIsNone(rec.cab_id)                  # system scope
        self.assertTrue(rec.kind)

    def test_f_em_05_an_authorized_reset_is_recorded(self):
        self.conditions.on_fire_alarm(True)
        self.conditions.on_fire_alarm(False)
        self.conditions.on_staff_reset(None, STAFF_CARD)
        self.assertIn("FIRE_RESET", self.kinds())


class TestFEM06(ConditionsTestCase):

    def test_f_em_06_a_mode_request_during_a_condition_is_rejected(self):
        """Acceptance: request AUTO during an active condition."""
        self.conditions.on_load(2, 1050.0, True)
        self.assertFalse(
            self.conditions.request_staff_mode(2, OperatingMode.SERVICE))
        self.assertIn("STAFF_MODE_REJECTED", self.kinds())

    def test_f_em_06_a_mode_request_during_a_safety_fault_is_rejected(self):
        """Acceptance, literally: "Request AUTO during an active fault"."""
        self.assertTrue(self.conditions.request_staff_mode(2, OperatingMode.SERVICE))
        self.available[2] = False                      # fault latched in safety.py
        self.assertFalse(self.conditions.request_staff_mode(2, OperatingMode.AUTO))
        self.available[2] = True                       # fault cleared and reset
        self.assertIs(self.conditions.mode(2), OperatingMode.SERVICE)

    def test_f_em_06_the_rejected_request_does_not_resume_later(self):
        """Acceptance: clear the condition; the request does not apply itself."""
        self.conditions.on_load(2, 1050.0, True)
        self.conditions.request_staff_mode(2, OperatingMode.SERVICE)
        self.conditions.on_load(2, 900.0, True)
        self.assertIs(self.conditions.mode(2), OperatingMode.AUTO)
        self.assertTrue(self.conditions.ordinary_service_allowed(2))

    def test_f_em_06_a_fresh_request_after_the_condition_is_accepted(self):
        self.conditions.on_load(2, 1050.0, True)
        self.conditions.request_staff_mode(2, OperatingMode.SERVICE)
        self.conditions.on_load(2, 900.0, True)
        self.assertTrue(
            self.conditions.request_staff_mode(2, OperatingMode.SERVICE))
        self.assertIs(self.conditions.mode(2), OperatingMode.SERVICE)


# ======================================================================
# Table 3.5  precedence order and recovery
# ======================================================================

class TestPrecedence(ConditionsTestCase):

    def test_rank_1_beats_everything(self):
        self.conditions.on_load(1, 1050.0, True)
        self.conditions.on_fire_alarm(True)
        self.conditions.on_power_event(PowerEvent.MAIN_POWER_LOST)
        self.conditions.set_turned_off(True)
        self.assertIs(self.conditions.governing_rank(1), Rank.MOVEMENT_INHIBITED)

    def test_rank_2_beats_power_turn_off_and_modes(self):
        self.conditions.on_fire_alarm(True)
        self.conditions.on_power_event(PowerEvent.MAIN_POWER_LOST)
        self.conditions.on_power_event(PowerEvent.BACKUP_POWER_ON)
        self.conditions.set_turned_off(True)
        self.assertIs(self.conditions.governing_rank(1), Rank.FIRE)

    def test_rank_3_beats_turn_off_and_modes(self):
        self.conditions.on_power_event(PowerEvent.MAIN_POWER_LOST)
        self.conditions.on_power_event(PowerEvent.BACKUP_POWER_ON)
        self.conditions.set_turned_off(True)
        self.assertIs(self.conditions.governing_rank(1), Rank.POWER)

    def test_rank_1_includes_insufficient_power(self):
        """Table 3.5: no main and no backup power is rank 1, not rank 3."""
        self.conditions.on_power_event(PowerEvent.MAIN_POWER_LOST)
        self.assertIs(self.conditions.governing_rank(1), Rank.MOVEMENT_INHIBITED)

    def test_rank_1_includes_conditions_held_by_safety(self):
        """B2: a fault latched in safety.py is rank 1 here too."""
        self.available[3] = False
        self.assertIs(self.conditions.governing_rank(3), Rank.MOVEMENT_INHIBITED)
        self.assertFalse(self.conditions.ordinary_service_allowed(3))

    def test_rank_4_beats_modes(self):
        self.conditions.request_staff_mode(1, OperatingMode.HOLD)
        self.conditions.set_turned_off(True)
        self.assertIs(self.conditions.governing_rank(1), Rank.TURNED_OFF)

    def test_rank_5_beats_ordinary_service(self):
        self.conditions.request_staff_mode(1, OperatingMode.HOLD)
        self.assertIs(self.conditions.governing_rank(1), Rank.STAFF_MODE)
        self.assertFalse(self.conditions.ordinary_service_allowed(1))

    def test_rank_6_when_nothing_is_in_force(self):
        self.assertIs(self.conditions.governing_rank(1), Rank.ORDINARY)
        self.assertTrue(self.conditions.ordinary_service_allowed(1))

    def test_recovery_needs_every_condition_gone(self):
        """N-SAF-07: clearing one never releases a cab while another remains."""
        self.conditions.on_load(1, 1050.0, True)
        self.conditions.on_fire_alarm(True)
        self.conditions.on_load(1, 900.0, True)        # rank 1 gone
        self.assertIs(self.conditions.governing_rank(1), Rank.FIRE)
        self.conditions.on_fire_alarm(False)
        self.conditions.on_staff_reset(1, STAFF_CARD)
        self.assertTrue(self.conditions.ordinary_service_allowed(1))

    def test_a_cab_without_power_is_not_reported_in_ordinary_service(self):
        self.conditions.on_power_event(PowerEvent.MAIN_POWER_LOST)
        self.assertFalse(self.conditions.ordinary_service_allowed(1))


# ======================================================================
# F-FIR-01 … F-FIR-08  fire recall
# ======================================================================

class TestFFIR01(ConditionsTestCase):

    def test_f_fir_01_ordinary_service_is_suspended(self):
        """Acceptance: no ordinary request is registered or assigned."""
        self.conditions.on_fire_alarm(True)
        self.assertEqual(self.suspended[0][0], True)
        for cab in self.config.ALL_CAB_IDS:
            self.assertFalse(self.conditions.ordinary_service_allowed(cab))


class TestFFIR02(ConditionsTestCase):

    def test_f_fir_02_pending_requests_are_cancelled_not_served(self):
        """Acceptance: pending requests are cancelled and their lamps turn off."""
        self.conditions.on_fire_alarm(True)
        self.assertEqual(len(self.cancelled), 1)
        self.assertIn("F-FIR-02", self.cancelled[0])

    def test_f_fir_02_cancellation_happens_once_per_alarm(self):
        self.conditions.on_fire_alarm(True)
        self.conditions.on_fire_alarm(True)            # repeated signal
        self.assertEqual(len(self.cancelled), 1)


class TestFFIR03(ConditionsTestCase):

    def test_f_fir_03_every_healthy_cab_is_recalled(self):
        """Acceptance: the cab serves the recall destination, not the requests."""
        for cab in self.config.ALL_CAB_IDS:
            self.conditions.on_stopped(cab, 14, True)
        self.conditions.on_fire_alarm(True)
        self.assertEqual(sorted(self.recalled_cabs()),
                         sorted(self.config.ALL_CAB_IDS))
        for _, _, floor in self.recalled:
            self.assertEqual(floor, RECALL_FLOOR)

    def test_f_fir_03_the_goods_cab_is_recalled_too(self):
        """3.2.8: the emergency requirements apply to all five cabs."""
        self.conditions.on_stopped(self.config.GOODS_CAB_ID, 20, True)
        self.conditions.on_fire_alarm(True)
        self.assertIn(self.config.GOODS_CAB_ID, self.recalled_cabs())

    def test_f_fir_03_recall_is_ordered_within_event_response_time(self):
        self.conditions.on_stopped(2, 14, True)
        self.clock.advance(5.0)
        self.conditions.on_fire_alarm(True)
        ordered_at = [t for t, cab, _ in self.recalled if cab == 2][0]
        self.assertLessEqual(ordered_at - 5.0, self.config.EVENT_RESPONSE_TIME)


class TestFFIR05(ConditionsTestCase):

    def test_f_fir_05_doors_open_on_arrival_at_the_recall_floor(self):
        """Acceptance: doors open and passenger requests remain disabled."""
        self.conditions.on_stopped(2, 14, True)
        self.conditions.on_fire_alarm(True)
        self.assertNotIn(2, self.opened)
        self.conditions.on_motion_started(2, Direction.DOWN)
        self.conditions.on_stopped(2, RECALL_FLOOR, True)
        self.assertIn(2, self.opened)
        self.assertFalse(self.conditions.ordinary_service_allowed(2))

    def test_f_fir_05_a_cab_already_at_the_recall_floor_only_opens(self):
        """UC-12 V1: no travel needed."""
        self.conditions.on_stopped(3, RECALL_FLOOR, True)
        self.conditions.on_fire_alarm(True)
        self.assertNotIn(3, self.recalled_cabs())
        self.assertIn(3, self.opened)

    def test_f_fir_05_doors_open_once_not_on_every_signal(self):
        self.conditions.on_stopped(3, RECALL_FLOOR, True)
        self.conditions.on_fire_alarm(True)
        self.conditions.on_stopped(3, RECALL_FLOOR, True)
        self.conditions.on_stopped(3, RECALL_FLOOR, True)
        self.assertEqual(self.opened.count(3), 1)

    def test_f_fir_05_a_cab_stopped_between_floors_is_not_treated_as_arrived(self):
        self.put_between_floors(4, RECALL_FLOOR)
        self.conditions.on_fire_alarm(True)
        self.assertNotIn(4, self.opened)


class TestFFIR07(ConditionsTestCase):

    def test_f_fir_07_a_faulted_cab_shows_the_message_and_keeps_the_fault(self):
        """Acceptance: the message is shown and the fault is not bypassed."""
        self.available[2] = False
        self.conditions.on_fire_alarm(True)
        self.assertTrue(self.conditions.recall_blocked(2))
        self.assertEqual(self.message(2), MESSAGE_FIRE_RECALL_BLOCKED)
        self.assertNotIn(2, self.recalled_cabs())
        self.assertFalse(self.available[2])

    def test_f_fir_07_an_overloaded_cab_cannot_be_recalled(self):
        self.conditions.on_load(2, 1050.0, True)
        self.conditions.on_fire_alarm(True)
        self.assertTrue(self.conditions.recall_blocked(2))
        self.assertNotIn(2, self.recalled_cabs())

    def test_f_fir_07_no_power_blocks_recall(self):
        self.conditions.on_power_event(PowerEvent.MAIN_POWER_LOST)
        self.conditions.on_fire_alarm(True)
        self.assertEqual(self.recalled_cabs(), [])

    def test_f_fir_07_overload_outranks_the_fire_message(self):
        """F-CAB-26: OVERLOAD takes precedence over other messages."""
        self.conditions.on_load(2, 1050.0, True)
        self.conditions.on_fire_alarm(True)
        self.assertEqual(self.message(2), MESSAGE_OVERLOAD)

    def test_f_fir_07_healthy_cabs_are_recalled_while_one_is_blocked(self):
        self.available[2] = False
        self.conditions.on_stopped(1, 9, True)
        self.conditions.on_fire_alarm(True)
        self.assertIn(1, self.recalled_cabs())
        self.assertNotIn(2, self.recalled_cabs())


class TestFFIR08(ConditionsTestCase):

    def test_f_fir_08_clearing_the_alarm_alone_does_not_release(self):
        """Acceptance: clear the alarm without resetting; service stays suspended."""
        self.conditions.on_fire_alarm(True)
        self.conditions.on_fire_alarm(False)
        self.assertTrue(self.conditions.fire_override)
        self.assertFalse(self.conditions.ordinary_service_allowed(1))

    def test_f_fir_08_a_reset_while_the_alarm_is_active_is_refused(self):
        self.conditions.on_fire_alarm(True)
        self.conditions.on_staff_reset(None, STAFF_CARD)
        self.assertTrue(self.conditions.fire_override)
        self.assertIn("FIRE_RESET_KEPT", self.kinds())

    def test_f_fir_08_alarm_cleared_plus_reset_releases(self):
        self.conditions.on_fire_alarm(True)
        self.conditions.on_fire_alarm(False)
        self.conditions.on_staff_reset(None, STAFF_CARD)
        self.assertFalse(self.conditions.fire_override)
        self.assertTrue(self.conditions.ordinary_service_allowed(1))

    def test_f_fir_08_a_cab_with_another_condition_stays_unavailable(self):
        """Acceptance: reset with a cab fault still active."""
        self.conditions.on_load(2, 1050.0, True)
        self.conditions.on_fire_alarm(True)
        self.conditions.on_fire_alarm(False)
        self.conditions.on_staff_reset(2, STAFF_CARD)
        self.assertIs(self.conditions.governing_rank(2), Rank.MOVEMENT_INHIBITED)
        self.assertTrue(self.conditions.ordinary_service_allowed(1))

    def test_f_fir_08_a_reset_without_a_staff_card_is_rejected(self):
        self.conditions.on_fire_alarm(True)
        self.conditions.on_fire_alarm(False)
        self.conditions.on_staff_reset(None, "RESIDENT-7")
        self.assertTrue(self.conditions.fire_override)
        self.assertIn("STAFF_RESET_REJECTED", self.kinds())

    def test_f_fir_08_ordinary_service_resumes_for_the_dispatcher(self):
        self.conditions.on_fire_alarm(True)
        self.conditions.on_fire_alarm(False)
        self.conditions.on_staff_reset(None, STAFF_CARD)
        self.assertEqual(self.suspended[-1][0], False)


# ======================================================================
# F-OVL-01 … F-OVL-04  overload
# ======================================================================

class TestFOVL01(ConditionsTestCase):

    def test_f_ovl_01_exactly_maximum_weight_is_not_overload(self):
        """Acceptance: inactive at 1,000 kg, active at 1,001 kg."""
        self.conditions.on_load(1, 1000.0, True)
        self.assertFalse(self.conditions.is_overloaded(1))
        self.conditions.on_load(1, 1001.0, True)
        self.assertTrue(self.conditions.is_overloaded(1))

    def test_f_ovl_01_an_invalid_reading_does_not_change_the_state(self):
        """F-SEN-04 owns invalid readings; they are never 'acceptable load'."""
        self.conditions.on_load(1, 1050.0, False)
        self.assertFalse(self.conditions.is_overloaded(1))


class TestFOVL02(ConditionsTestCase):

    def test_f_ovl_02_movement_is_refused_while_overloaded(self):
        """Acceptance: no move or close command is issued."""
        self.conditions.on_load(1, 1050.0, True)
        self.assertIsNotNone(self.conditions.inhibitor(1))

    def test_f_ovl_02_closing_is_refused_while_overloaded(self):
        self.conditions.on_load(1, 1050.0, True)
        self.assertIsNotNone(self.conditions.close_blocked_reason(1))

    def test_f_ovl_02_fire_recall_does_not_bypass_overload(self):
        """Acceptance names fire recall explicitly."""
        self.conditions.on_load(1, 1050.0, True)
        self.conditions.on_fire_alarm(True)
        self.assertIsNotNone(self.conditions.close_blocked_reason(1))
        self.assertNotIn(1, self.recalled_cabs())

    def test_f_ovl_02_the_overload_message_is_shown(self):
        self.conditions.on_load(1, 1050.0, True)
        self.assertEqual(self.message(1), MESSAGE_OVERLOAD)


class TestFOVL03(ConditionsTestCase):
    """Overload reported while the cab is moving. Implemented nowhere else."""

    def moving_overload(self, cab_id=2):
        self.conditions.on_motion_started(cab_id, Direction.UP)
        self.conditions.on_floor_reached(cab_id, 6)
        self.conditions.on_load(cab_id, 1050.0, True)

    def test_f_ovl_03_a_stop_command_is_issued(self):
        """Acceptance: inject overload between floors; a stop is commanded."""
        self.moving_overload()
        stops = self.recorder.find(name="stop", direction="OUT")
        self.assertEqual([e.args for e in stops], [(2,)])

    def test_f_ovl_03_no_door_open_command_follows(self):
        """Acceptance: no door-open command is issued."""
        self.moving_overload()
        self.assertEqual(self.recorder.find(name="open_doors"), [])
        self.assertEqual(self.opened, [])

    def test_f_ovl_03_further_movement_is_inhibited(self):
        self.moving_overload()
        self.assertIsNotNone(self.conditions.inhibitor(2))
        self.assertIs(self.conditions.governing_rank(2), Rank.MOVEMENT_INHIBITED)

    def test_f_ovl_03_travel_does_not_resume_when_the_load_drops(self):
        """Acceptance: travel does not automatically resume."""
        self.moving_overload()
        self.conditions.on_load(2, 900.0, True)
        self.assertIsNotNone(self.conditions.inhibitor(2))

    def test_f_ovl_03_a_staff_reset_is_required(self):
        self.moving_overload()
        self.conditions.on_load(2, 900.0, True)
        self.conditions.on_staff_reset(2, STAFF_CARD)
        self.assertIsNone(self.conditions.inhibitor(2))

    def test_f_ovl_03_a_reset_while_still_overloaded_keeps_the_latch(self):
        """N-SAF-07: the trigger must be gone first."""
        self.moving_overload()
        self.conditions.on_staff_reset(2, STAFF_CARD)
        self.assertIsNotNone(self.conditions.inhibitor(2))
        self.assertIn("STAFF_RESET_KEPT", self.kinds())

    def test_f_ovl_03_the_condition_is_handed_to_the_safety_latches(self):
        self.moving_overload()
        self.assertEqual(len(self.faults), 1)
        self.assertEqual(self.faults[0][0], 2)
        self.assertIn("F-OVL-03", self.faults[0][2])

    def test_f_ovl_03_a_stationary_overload_is_not_an_abnormal_condition(self):
        self.conditions.on_load(2, 1050.0, True)
        self.assertEqual(self.faults, [])
        self.conditions.on_load(2, 900.0, True)
        self.assertIsNone(self.conditions.inhibitor(2))


class TestFOVL04(ConditionsTestCase):

    def test_f_ovl_04_clearing_overload_releases_the_cab(self):
        self.conditions.on_load(1, 1050.0, True)
        self.conditions.on_load(1, 950.0, True)
        self.assertIsNone(self.conditions.inhibitor(1))
        self.assertEqual(self.message(1), "")

    def test_f_ovl_04_clearing_overload_during_fire_does_not_resume_service(self):
        """Acceptance: the cab follows fire handling, not ordinary service."""
        self.conditions.on_load(1, 1050.0, True)
        self.conditions.on_fire_alarm(True)
        self.conditions.on_load(1, 950.0, True)
        self.assertIs(self.conditions.governing_rank(1), Rank.FIRE)
        self.assertFalse(self.conditions.ordinary_service_allowed(1))


# ======================================================================
# F-ALM-01 … F-ALM-02  passenger alarm
# ======================================================================

class TestFALM01(ConditionsTestCase):

    def test_f_alm_01_the_bell_rings_in_service_mode(self):
        """Acceptance: press Alarm during SERVICE; the bell command is issued."""
        self.conditions.request_staff_mode(2, OperatingMode.SERVICE)
        self.conditions.on_alarm_button(2, True)
        self.assertTrue(self.sim.bells.get(2))

    def test_f_alm_01_the_bell_rings_during_a_fault_condition(self):
        self.available[2] = False
        self.conditions.on_load(2, 1050.0, True)
        self.conditions.on_alarm_button(2, True)
        self.assertTrue(self.sim.bells.get(2))

    def test_f_alm_01_the_bell_rings_during_fire_handling(self):
        self.conditions.on_fire_alarm(True)
        self.conditions.on_alarm_button(3, True)
        self.assertTrue(self.sim.bells.get(3))

    def test_f_alm_01_the_bell_stops_when_the_button_is_released(self):
        self.conditions.on_alarm_button(2, True)
        self.conditions.on_alarm_button(2, False)
        self.assertFalse(self.sim.bells.get(2))

    def test_f_alm_01_the_bell_is_silent_without_power(self):
        """"...whenever the EC and Alarm Bell are powered"."""
        self.conditions.on_power_event(PowerEvent.MAIN_POWER_LOST)
        self.conditions.on_alarm_button(2, True)
        self.assertFalse(self.sim.bells.get(2, False))

    def test_f_alm_01_the_bell_works_on_backup_power(self):
        self.conditions.on_power_event(PowerEvent.MAIN_POWER_LOST)
        self.conditions.on_power_event(PowerEvent.BACKUP_POWER_ON)
        self.conditions.on_alarm_button(2, True)
        self.assertTrue(self.sim.bells.get(2))

    def test_f_alm_01_the_press_is_recorded(self):
        self.conditions.on_alarm_button(2, True)
        self.assertIn("ALARM_BELL", self.kinds())


class TestFALM02(ConditionsTestCase):

    def test_f_alm_02_the_alarm_authorizes_nothing(self):
        """Acceptance: the bell operates but nothing moves or opens."""
        self.put_between_floors(2, 8)
        self.conditions.on_load(2, 1050.0, True)
        before_rank = self.conditions.governing_rank(2)
        self.conditions.on_alarm_button(2, True)
        self.assertTrue(self.sim.bells.get(2))
        self.assertIs(self.conditions.governing_rank(2), before_rank)
        self.assertIsNotNone(self.conditions.inhibitor(2))
        self.assertEqual(self.opened, [])

    def test_f_alm_02_the_alarm_does_not_clear_the_fire_override(self):
        self.conditions.on_fire_alarm(True)
        self.conditions.on_fire_alarm(False)
        self.conditions.on_alarm_button(2, True)
        self.assertTrue(self.conditions.fire_override)


# ======================================================================
# F-FIR-03 / F-FIR-07 while the alarm lasts (review S1)
# ======================================================================

class TestRecallReevaluation(ConditionsTestCase):

    def test_f_fir_03_an_overloaded_cab_is_recalled_once_the_load_drops(self):
        self.conditions.on_load(5, 1050.0, True)
        self.conditions.on_fire_alarm(True)
        self.assertNotIn(5, self.recalled_cabs())
        self.conditions.on_load(5, 600.0, True)
        self.assertIn(5, self.recalled_cabs())
        self.assertFalse(self.conditions.recall_blocked(5))
        self.assertEqual(self.message(5), "")

    def test_f_fir_03_a_cab_reset_during_the_alarm_is_recalled(self):
        self.available[2] = False
        self.conditions.on_fire_alarm(True)
        self.assertTrue(self.conditions.recall_blocked(2))
        self.available[2] = True                       # repaired and reset
        self.conditions.on_cab_availability(2, True)
        self.assertIn(2, self.recalled_cabs())

    def test_f_fir_07_a_cab_that_faults_during_recall_is_blocked(self):
        self.conditions.on_stopped(3, 12, True)
        self.conditions.on_fire_alarm(True)
        self.assertIn(3, self.recalled_cabs())
        self.available[3] = False
        self.conditions.on_cab_availability(3, False)
        self.assertTrue(self.conditions.recall_blocked(3))
        self.assertEqual(self.message(3), MESSAGE_FIRE_RECALL_BLOCKED)

    def test_f_fir_07_a_cab_already_parked_is_not_re_blocked(self):
        self.conditions.on_fire_alarm(True)            # every cab at B1, not 1
        self.conditions.on_stopped(1, RECALL_FLOOR, True)
        self.available[1] = False
        self.conditions.on_cab_availability(1, False)
        self.assertFalse(self.conditions.recall_blocked(1))

    def test_no_recall_outside_fire_handling(self):
        self.conditions.on_cab_availability(2, True)
        self.conditions.on_load(2, 1050.0, True)
        self.conditions.on_load(2, 500.0, True)
        self.assertEqual(self.recalled, [])


class TestReviewMinors(ConditionsTestCase):

    def test_m1_a_rejected_reset_at_a_cab_is_left_to_safety(self):
        """One event, one record: safety.py records a rejected cab reset."""
        self.conditions.on_staff_reset(2, "RESIDENT-7")
        self.assertNotIn("STAFF_RESET_REJECTED", self.kinds())

    def test_f_alm_01_a_release_without_power_still_silences_the_bell(self):
        self.conditions.on_alarm_button(2, True)
        self.conditions.on_power_event(PowerEvent.MAIN_POWER_LOST)
        self.conditions.on_alarm_button(2, False)
        self.assertFalse(self.sim.bells.get(2, False))

    def test_mode_is_read_from_cab_py_when_wired(self):
        modes = {c: OperatingMode.AUTO for c in self.config.ALL_CAB_IDS}
        conditions = ConditionsController(
            self.clock, self.equipment, self.config, mode_of=lambda c: modes[c])
        self.assertTrue(conditions.request_staff_mode(2, OperatingMode.HOLD))
        self.assertIs(conditions.mode(2), OperatingMode.AUTO,
                      "the gate does not store a mode the cab has not applied")
        modes[2] = OperatingMode.HOLD
        self.assertIs(conditions.governing_rank(2), Rank.STAFF_MODE)


# ======================================================================
# Wired to the real SafetyMonitor, as the controller does (review B1-B3)
# ======================================================================

class TestWiredWithSafety(unittest.TestCase):
    """conditions.py and safety.py exactly as the module docstring wires them."""

    def setUp(self):
        self.clock = SimulationClock()
        self.config = Config()
        self.sim = EquipmentSimulator(
            self.clock, self.config, start_floors={1: 7, 2: 12}, heartbeat=True)
        self.recalled: List[int] = []
        holder = {}
        self.monitor = SafetyMonitor(
            self.clock, self.sim, self.config,
            is_staff=lambda c: c == STAFF_CARD,
            inhibitor=lambda c: holder["conditions"].inhibitor(c),
            on_availability_change=lambda c, a: holder["conditions"].on_cab_availability(c, a),
        )
        self.conditions = ConditionsController(
            self.clock, self.monitor.guard, self.config,
            cab_available=self.monitor.is_available,
            recall_cab=lambda c, f: self.recalled.append(c),
            report_fault=self.monitor.report_fault,
            abnormal_load_latched=lambda c: self.monitor.fault_latched(c, ABNORMAL_LOAD),
            is_staff=lambda c: c == STAFF_CARD,
        )
        holder["conditions"] = self.conditions
        monitor, conditions = self.monitor, self.conditions

        class Fan:
            def __getattr__(self, name):
                handlers = [getattr(t, name) for t in (monitor, conditions)
                            if hasattr(t, name)]

                def call(*args, **kwargs):
                    for handler in handlers:
                        handler(*args, **kwargs)
                return call

        self.sim.set_observer(Fan())
        self.clock.advance(1.0)

    def overload_while_moving(self, cab_id=3):
        self.sim.move_up(cab_id)
        self.clock.advance(3.0)
        self.sim.set_load(cab_id, 1050.0)
        self.clock.advance(1.0)

    def test_f_fir_03_doors_open_or_moving_down_do_not_block_recall(self):
        """B1: only fault, overload or insufficient power block recall."""
        self.sim.open_doors(1)
        self.clock.advance(5.0)
        self.sim.move_down(2)
        self.clock.advance(2.0)
        self.sim.set_fire_alarm(True)
        self.assertEqual(sorted(self.recalled), [1, 2, 3, 4, 5])
        self.assertFalse(self.conditions.recall_blocked(1))
        self.assertFalse(self.conditions.recall_blocked(2))

    def test_f_em_06_a_mode_request_during_emergency_stop_is_rejected(self):
        """B2: rank 1 held by safety.py reaches the F-EM-06 gate."""
        self.sim.set_emergency_stop(4, True)
        self.assertIs(self.conditions.governing_rank(4), Rank.MOVEMENT_INHIBITED)
        self.assertFalse(self.conditions.request_staff_mode(4, OperatingMode.SERVICE))
        self.assertFalse(self.conditions.ordinary_service_allowed(4))

    def test_f_fir_07_emergency_stop_blocks_recall(self):
        self.sim.set_emergency_stop(4, True)
        self.sim.set_fire_alarm(True)
        self.assertNotIn(4, self.recalled)
        self.assertTrue(self.conditions.recall_blocked(4))

    def test_f_ovl_03_one_latch_held_by_safety(self):
        """B3: the abnormal load latch lives in safety.py only."""
        self.overload_while_moving()
        self.assertTrue(self.monitor.fault_latched(3, ABNORMAL_LOAD))
        self.assertTrue(self.conditions.abnormal_load(3))
        self.assertEqual(self.conditions._abnormal_load[3], False,
                         "no second copy when safety.py is wired")

    def test_f_ovl_03_reset_while_still_overloaded_keeps_the_cab_out(self):
        self.overload_while_moving()
        self.sim.staff_reset(3, STAFF_CARD)
        self.assertTrue(self.monitor.fault_latched(3, ABNORMAL_LOAD))
        self.assertFalse(self.monitor.is_available(3))
        self.assertIsNotNone(self.conditions.inhibitor(3))

    def test_f_ovl_03_one_reset_after_the_load_drops_releases_both(self):
        self.overload_while_moving()
        self.sim.set_load(3, 500.0)
        self.clock.advance(1.0)
        self.assertIsNotNone(self.monitor.move_blocked_reason(3, Direction.UP),
                             "travel does not resume without a reset")
        self.sim.staff_reset(3, STAFF_CARD)
        self.clock.advance(0.5)
        self.assertFalse(self.monitor.fault_latched(3, ABNORMAL_LOAD))
        self.assertTrue(self.monitor.is_available(3))
        self.assertIsNone(self.conditions.inhibitor(3))
        self.assertIs(self.conditions.governing_rank(3), Rank.ORDINARY)


# ======================================================================
# Integration with safety.py
# ======================================================================

class TestSafetyIntegration(unittest.TestCase):
    """The inhibitor hook: conditions.py feeds rank 1 into the guard."""

    def setUp(self):
        self.clock = SimulationClock()
        self.config = Config()
        self.sim = EquipmentSimulator(self.clock, self.config, heartbeat=True)
        self.conditions = ConditionsController(
            self.clock, self.sim, self.config,
            is_staff=lambda c: c == STAFF_CARD,
        )
        self.monitor = SafetyMonitor(
            self.clock, self.sim, self.config,
            is_staff=lambda c: c == STAFF_CARD,
            inhibitor=self.conditions.inhibitor,
        )

        class Fan:
            """Safety first, then conditions — the order the controller uses."""

            def __init__(self, monitor, conditions):
                self.targets = (monitor, conditions)

            def __getattr__(self, name):
                handlers = [getattr(t, name) for t in self.targets
                            if hasattr(t, name)]

                def call(*args, **kwargs):
                    for handler in handlers:
                        handler(*args, **kwargs)

                return call

        self.sim.set_observer(Fan(self.monitor, self.conditions))
        self.clock.advance(1.0)        # let the first status reports arrive

    def test_an_overloaded_cab_is_refused_by_the_guard(self):
        self.sim.set_load(1, 1050.0)
        self.assertIsNotNone(self.monitor.move_blocked_reason(1, Direction.UP))
        self.monitor.guard.move_up(1)
        self.clock.advance(5.0)
        self.assertEqual(self.sim.status(1).floor, 0)

    def test_a_healthy_cab_is_cleared_by_the_guard(self):
        self.assertIsNone(self.monitor.move_blocked_reason(1, Direction.UP))

    def test_the_abnormal_load_condition_reaches_the_guard(self):
        self.sim.move_up(1)
        self.clock.advance(3.0)
        self.sim.set_load(1, 1050.0)
        self.clock.advance(1.0)
        reason = self.monitor.move_blocked_reason(1, Direction.UP)
        self.assertIsNotNone(reason)
        self.sim.set_load(1, 500.0)
        self.clock.advance(1.0)
        self.assertIsNotNone(
            self.monitor.move_blocked_reason(1, Direction.UP),
            "F-OVL-03: travel must not resume without a staff reset",
        )


if __name__ == "__main__":
    unittest.main()
