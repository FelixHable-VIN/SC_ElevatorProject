"""Tests for floor access control — SRS 3.2.9 and 3.5.4.

One test per acceptance criterion of F-ACC-01 to F-ACC-13, N-SEC-02 and
N-SEC-03, named after the requirement. Tests named ``test_decision_qNN_*``
verify a decision recorded as item NN in ``docs/open-questions.md``.

Scenario used throughout: cab 1, simulated clock starting on
Thursday 2026-11-12 at 17:00, CARD UNLOCK TIME 10 s, PUBLIC FLOORS B1 and 1.
Credential identifiers are Mifare UIDs (8 or 14 uppercase hex digits).

Two layers:

- Unit tests drive ``AccessControl`` alone. ``StubCab`` implements only
  the interface agreed with WP-1: it asks ``is_selectable`` and on a "no"
  applies F-CAB-02 (no registration, lamp stays off, "floor not
  permitted"). It keeps these tests independent of cab movement.
- Integration tests (end of file) run the whole EC: the real cabs and
  doors from ``ec/cab.py`` and the wiring in ``ec/controller.py``, driven
  only through the simulator, as the demo drives it.
"""

import json
import unittest
from dataclasses import fields
from datetime import datetime
from typing import Dict, List

from ec.access import (
    MESSAGE_CARD_NOT_ACCEPTED,
    MESSAGE_CARD_SERVICE_UNAVAILABLE,
    MESSAGE_SELECT_FLOOR,
    MESSAGE_TIME,
    AccessControl,
    ReloadResult,
    CheckRecord,
    CheckResult,
    CredentialTableError,
    compute_checksum,
    is_mifare_uid,
    parse_credential_table,
)
from ec.cab import MESSAGE_NOT_PERMITTED
from ec.clock import SimulationClock
from ec.config import Config
from ec.controller import ElevatorController
from ec.signals import DoorState, OperatingMode
from ec.simulator import EquipmentSimulator

CAB = 1
START = datetime(2026, 11, 12, 17, 0, 0)

# Mifare UIDs used as credential identifiers ----------------------------
RESIDENT_1_12 = "04A1B2C3D4E5F6"     # resident, floors 1 and 12
RESIDENT_12_14 = "04C0FFEE123456"    # resident, floors 12 and 14
CARD_A = "0A0B0C0D"                  # resident, floor 5
CARD_B = "1A2B3C4D"                  # resident, floor 9
GUEST_9 = "04112233445566"           # guest, floor 9, expires today 18:00
GUEST_EXPIRED = "0499887766554A"     # guest, floor 9, expired today 12:00
DELIVERY_7 = "0D0E0F10"              # delivery, floor 7, expires today 18:00
REVOKED_CARD = "DEADBEEF"            # resident, floor 12, REVOKED
SUSPENDED_CARD = "CAFEBABE"          # resident, floor 12, SUSPENDED
UNLISTED_CARD = "11223344"           # valid UID, not in the table
STAFF_CARD = "5AFF0001"              # on the STAFF CREDENTIAL LIST

RESIDENT_FROM = "2026-01-01T00:00:00"
RESIDENT_UNTIL = "2027-01-01T00:00:00"


def row(cid, floors, ctype="RESIDENT", status="ACTIVE",
        valid_from=RESIDENT_FROM, valid_until=RESIDENT_UNTIL) -> Dict:
    """One CREDENTIAL TABLE row in the agreed format (open question 9)."""
    return {
        "id": cid,
        "type": ctype,
        "status": status,
        "floors": list(floors),
        "valid_from": valid_from,
        "valid_until": valid_until,
    }


def make_table(rows: List[Dict]) -> Dict:
    """A valid table: the rows plus the SHA-256 checksum over them."""
    return {"credentials": rows, "checksum": compute_checksum(rows)}


def default_rows() -> List[Dict]:
    return [
        row(RESIDENT_1_12, ["1", "12"]),
        row(RESIDENT_12_14, ["12", "14"]),
        row(CARD_A, ["5"]),
        row(CARD_B, ["9"]),
        row(GUEST_9, ["9"], ctype="GUEST",
            valid_from="2026-11-12T08:00:00", valid_until="2026-11-12T18:00:00"),
        row(GUEST_EXPIRED, ["9"], ctype="GUEST",
            valid_from="2026-11-12T08:00:00", valid_until="2026-11-12T12:00:00"),
        row(DELIVERY_7, ["7"], ctype="DELIVERY",
            valid_from="2026-11-12T08:00:00", valid_until="2026-11-12T18:00:00"),
        row(REVOKED_CARD, ["12"], status="REVOKED"),
        row(SUSPENDED_CARD, ["12"], status="SUSPENDED"),
    ]


def corrupted_table() -> Dict:
    """A table altered after its checksum was computed."""
    table = make_table(default_rows())
    table["credentials"][0]["floors"].append("15")
    return table


class StubCab:
    """Placeholder for WP-1 (``ec/cab.py``): F-CAB-01/02 only."""

    MESSAGE_NOT_PERMITTED = "floor not permitted"

    def __init__(self, cab_id, access, equipment) -> None:
        self.cab_id = cab_id
        self.access = access
        self.equipment = equipment
        self.queue: List[int] = []

    def press(self, floor: int) -> bool:
        if not self.access.is_selectable(self.cab_id, floor):
            self.equipment.set_cab_message(self.cab_id, self.MESSAGE_NOT_PERMITTED)
            return False
        if floor not in self.queue:
            self.queue.append(floor)
            self.equipment.set_floor_button_lamp(self.cab_id, floor, True)
        return True


class _CommandLog:
    """Wraps the equipment and records the name of every command issued."""

    def __init__(self, inner) -> None:
        self._inner = inner
        self.names: List[str] = []

    def __getattr__(self, name):
        attr = getattr(self._inner, name)
        if not callable(attr):
            return attr

        def wrapper(*args, **kwargs):
            self.names.append(name)
            return attr(*args, **kwargs)

        return wrapper


class AccessTestCase(unittest.TestCase):
    """Cab 1, 17:00, default table loaded, one staff card configured."""

    def setUp(self):
        self.clock = SimulationClock(start=START)
        self.config = Config(STAFF_CREDENTIAL_LIST=(STAFF_CARD,))
        self.sim = EquipmentSimulator(self.clock, self.config, heartbeat=False)
        self.records: List[CheckRecord] = []
        self.access = AccessControl(
            self.clock, self.sim, self.config, record=self.records.append,
        )
        self.assertTrue(self.access.load_table(make_table(default_rows())))
        self.cab = StubCab(CAB, self.access, self.sim)

    # helpers ----------------------------------------------------------

    def present(self, cid: str):
        return self.access.present_card(CAB, cid)

    def selectable(self, floor: int) -> bool:
        return self.access.is_selectable(CAB, floor)

    def message(self) -> str:
        return self.sim.displays.get(f"cab{CAB}.message", "")

    def card_tones(self) -> List[tuple]:
        return [a for a in self.sim.announcements if a[1] == "card"]

    def lamp(self, floor: int) -> bool:
        return self.sim.lamps.get(f"cab{CAB}.floor{floor}", False)

    def advance_to(self, hour: int, minute: int, second: int = 0) -> None:
        target = datetime(2026, 11, 12, hour, minute, second)
        self.clock.advance((target - self.clock.now_datetime()).total_seconds())


# ======================================================================
# F-ACC-01  PUBLIC FLOORS need no credential
# ======================================================================

class TestFACC01(AccessTestCase):

    def test_f_acc_01_public_floor_without_card(self):
        """No card presented, press 1: the Floor Stop Request is registered."""
        self.assertTrue(self.cab.press(1))
        self.assertEqual(self.cab.queue, [1])
        self.assertTrue(self.selectable(0))          # B1 as well
        self.assertEqual(self.records, [])           # no check took place


# ======================================================================
# F-ACC-02  check against the CREDENTIAL TABLE within 0.5 s
# ======================================================================

class TestFACC02(AccessTestCase):

    def test_f_acc_02_check_result_within_0_5_s(self):
        """Listed, unexpired Resident Card: result available within 0.5 s.

        The check is synchronous in simulated time: the result, the record
        and the unlock all exist before the clock moves at all.
        """
        before = self.clock.now
        result = self.present(RESIDENT_1_12)
        self.assertIs(result, CheckResult.ACCEPTED)
        self.assertLessEqual(self.clock.now - before, 0.5)
        self.assertEqual(self.records[-1].timestamp, self.clock.now_datetime())
        self.assertTrue(self.selectable(12))


# ======================================================================
# F-ACC-03  unlock for CARD UNLOCK TIME, tone, "Select your floor"
# ======================================================================

class TestFACC03(AccessTestCase):

    def test_f_acc_03_floor_12_selectable_within_10_s_rejected_after(self):
        """Card permitting 12: selectable within 10 s; rejected after 10 s."""
        self.present(RESIDENT_1_12)
        self.clock.advance(9.9)
        self.assertTrue(self.selectable(12))
        self.clock.advance(0.2)
        self.assertFalse(self.selectable(12))
        self.assertFalse(self.cab.press(12))

    def test_f_acc_03_acceptance_tone_and_select_your_floor(self):
        self.present(RESIDENT_1_12)
        self.assertEqual(len(self.card_tones()), 1)
        self.assertTrue(self.card_tones()[0][3])     # accepted=True
        self.assertEqual(self.message(), MESSAGE_SELECT_FLOOR)

    def test_decision_q16_select_your_floor_clears_when_unlock_ends(self):
        self.present(RESIDENT_1_12)
        self.clock.advance(10.0)
        self.assertEqual(self.message(), "")


# ======================================================================
# F-ACC-04  unknown, revoked or expired credential
# ======================================================================

class TestFACC04(AccessTestCase):

    def test_f_acc_04_expired_guest_unlocks_nothing_message_3_s_recorded(self):
        """Expired guest credential: nothing unlocked, message 3 s, recorded."""
        result = self.present(GUEST_EXPIRED)
        self.assertIs(result, CheckResult.EXPIRED)
        self.assertEqual(self.access.unlocked_floors(CAB), frozenset())
        self.assertFalse(self.selectable(9))
        self.assertEqual(self.message(), MESSAGE_CARD_NOT_ACCEPTED)
        self.clock.advance(MESSAGE_TIME - 0.1)
        self.assertEqual(self.message(), MESSAGE_CARD_NOT_ACCEPTED)
        self.clock.advance(0.1)
        self.assertEqual(self.message(), "")
        self.assertEqual(self.records[-1].result, CheckResult.EXPIRED)
        self.assertEqual(self.card_tones(), [])      # acceptance tone only

    def test_f_acc_04_unknown_card_rejected(self):
        self.assertIs(self.present(UNLISTED_CARD), CheckResult.UNKNOWN)
        self.assertEqual(self.message(), MESSAGE_CARD_NOT_ACCEPTED)
        self.assertEqual(self.access.unlocked_floors(CAB), frozenset())

    def test_f_acc_04_revoked_card_rejected(self):
        self.assertIs(self.present(REVOKED_CARD), CheckResult.REVOKED)
        self.assertFalse(self.selectable(12))
        self.assertEqual(self.records[-1].result, CheckResult.REVOKED)


# ======================================================================
# F-ACC-05  neither public nor unlocked -> non-permitted (F-CAB-02)
# ======================================================================

class TestFACC05(AccessTestCase):

    def test_f_acc_05_no_card_floor_15_not_permitted(self):
        """No card presented, press 15: "floor not permitted", nothing registered."""
        self.assertFalse(self.selectable(15))
        self.assertFalse(self.cab.press(15))
        self.assertEqual(self.cab.queue, [])
        self.assertEqual(self.message(), StubCab.MESSAGE_NOT_PERMITTED)
        self.assertFalse(self.lamp(15))


# ======================================================================
# F-ACC-06  guest credential: listed floors only, rejected after expiry
# ======================================================================

class TestFACC06(AccessTestCase):

    def test_f_acc_06_guest_floor_9_accepted_1759_rejected_1801(self):
        """Guest for floor 9 expiring 18:00: accepted 17:59 for 9 only; rejected 18:01."""
        self.advance_to(17, 59)
        self.assertIs(self.present(GUEST_9), CheckResult.ACCEPTED)
        self.assertEqual(self.access.unlocked_floors(CAB), frozenset({9}))
        self.assertTrue(self.selectable(9))
        self.assertFalse(self.selectable(12))
        self.advance_to(18, 1)
        self.assertIs(self.present(GUEST_9), CheckResult.EXPIRED)
        self.assertFalse(self.selectable(9))

    def test_f_acc_06_delivery_credential_follows_same_rule(self):
        """DEC-07: delivery credentials carry their own floors and expiry."""
        self.assertIs(self.present(DELIVERY_7), CheckResult.ACCEPTED)
        self.assertEqual(self.access.unlocked_floors(CAB), frozenset({7}))
        self.advance_to(18, 1)
        self.assertIs(self.present(DELIVERY_7), CheckResult.EXPIRED)


# ======================================================================
# F-ACC-07  unlock ends at timeout or when the doors begin to close
# ======================================================================

class TestFACC07(AccessTestCase):

    def test_f_acc_07_doors_closing_keeps_12_rejects_14_until_new_read(self):
        """Select 12, doors close: 12 stays; 14 rejected until a new valid read."""
        self.present(RESIDENT_12_14)
        self.assertTrue(self.cab.press(12))
        self.access.on_doors_closing(CAB)
        self.assertEqual(self.cab.queue, [12])
        self.assertFalse(self.cab.press(14))
        self.present(RESIDENT_12_14)
        self.assertTrue(self.cab.press(14))
        self.assertEqual(self.cab.queue, [12, 14])

    def test_f_acc_07_doors_closing_clears_select_your_floor(self):
        self.present(RESIDENT_12_14)
        self.access.on_doors_closing(CAB)
        self.assertEqual(self.message(), "")

    def test_decision_q15_unlock_stays_ended_if_doors_reopen(self):
        """Doors reopening (obstruction) within the 10 s does not restore it."""
        self.present(RESIDENT_12_14)
        self.clock.advance(2.0)
        self.access.on_doors_closing(CAB)
        self.clock.advance(1.0)                      # doors reopen here
        self.assertFalse(self.selectable(14))


# ======================================================================
# F-ACC-08  several credentials -> union of their floors
# ======================================================================

class TestFACC08(AccessTestCase):

    def test_f_acc_08_union_cards_a_and_b(self):
        """Card A (5) and card B (9) within 10 s: both 5 and 9 selectable."""
        self.present(CARD_A)
        self.clock.advance(4.0)
        self.present(CARD_B)
        self.assertTrue(self.selectable(5))
        self.assertTrue(self.selectable(9))
        self.assertEqual(self.access.unlocked_floors(CAB), frozenset({5, 9}))

    def test_decision_q12_each_card_has_its_own_timer(self):
        self.present(CARD_A)                         # t = 0, until 10
        self.clock.advance(4.0)
        self.present(CARD_B)                         # t = 4, until 14
        self.clock.advance(6.0)                      # t = 10
        self.assertFalse(self.selectable(5))
        self.assertTrue(self.selectable(9))
        self.clock.advance(4.0)                      # t = 14
        self.assertFalse(self.selectable(9))

    def test_decision_q12_same_card_again_restarts_its_own_timer(self):
        self.present(CARD_A)                         # t = 0
        self.clock.advance(6.0)
        self.present(CARD_A)                         # t = 6, until 16
        self.clock.advance(5.0)                      # t = 11
        self.assertTrue(self.selectable(5))
        self.clock.advance(5.0)                      # t = 16
        self.assertFalse(self.selectable(5))


# ======================================================================
# F-ACC-09  reload within 60 s, without restarting
# ======================================================================

class TestFACC09(AccessTestCase):

    def revoked_table(self) -> Dict:
        rows = default_rows()
        rows[0]["status"] = "REVOKED"                # RESIDENT_1_12
        return make_table(rows)

    def test_f_acc_09_revoked_card_rejected_after_reload(self):
        """Revoke a card and reload the table: the card is rejected within 60 s."""
        self.assertIs(self.present(RESIDENT_1_12), CheckResult.ACCEPTED)
        self.clock.advance(20.0)
        reloaded_at = self.clock.now
        self.assertIs(self.access.reload_table(self.revoked_table(), STAFF_CARD),
                      ReloadResult.APPLIED)
        self.assertIs(self.present(RESIDENT_1_12), CheckResult.REVOKED)
        self.assertLess(self.clock.now - reloaded_at, 60.0)

    def test_f_acc_09_new_card_accepted_after_reload(self):
        new_card = "77665544"
        self.assertIs(self.present(new_card), CheckResult.UNKNOWN)
        self.access.reload_table(make_table(default_rows() + [row(new_card, ["20"])]), STAFF_CARD)
        self.assertIs(self.present(new_card), CheckResult.ACCEPTED)
        self.assertTrue(self.selectable(20))

    def test_decision_q14_running_unlock_survives_revocation(self):
        self.present(RESIDENT_1_12)
        self.clock.advance(2.0)
        self.access.reload_table(self.revoked_table(), STAFF_CARD)
        self.assertTrue(self.selectable(12))         # finishes its 10 s
        self.clock.advance(8.0)
        self.assertFalse(self.selectable(12))

    def test_decision_q14_invalid_reload_keeps_previous_table_and_alerts(self):
        alerts = len(self.sim.staff_alerts)
        self.assertIs(self.access.reload_table(corrupted_table(), STAFF_CARD),
                      ReloadResult.INVALID_TABLE)
        self.assertTrue(self.access.card_service_available)
        self.assertIs(self.present(RESIDENT_1_12), CheckResult.ACCEPTED)
        self.assertEqual(len(self.sim.staff_alerts), alerts + 1)

    def test_decision_q20e_resident_card_cannot_reload(self):
        alerts = len(self.sim.staff_alerts)
        self.assertIs(self.access.reload_table(self.revoked_table(), RESIDENT_1_12),
                      ReloadResult.NOT_STAFF)
        self.assertIs(self.present(RESIDENT_1_12), CheckResult.ACCEPTED,
                      "the current table stays in use")
        self.assertEqual(len(self.sim.staff_alerts), alerts + 1)
        self.assertIn(RESIDENT_1_12, self.sim.staff_alerts[-1])

    def test_decision_q20e_unknown_or_missing_credential_cannot_reload(self):
        for cid in (UNLISTED_CARD, "", None):
            self.assertIs(self.access.reload_table(self.revoked_table(), cid),
                          ReloadResult.NOT_STAFF, repr(cid))
        self.assertIs(self.present(RESIDENT_1_12), CheckResult.ACCEPTED)

    def test_decision_q20e_blank_credential_alert_names_no_id(self):
        """Review (PR #13): an empty read shows '-', not a blank id."""
        self.assertIs(self.access.reload_table(self.revoked_table(), "   "),
                      ReloadResult.NOT_STAFF)
        self.assertIn("credential - is not a staff card", self.sim.staff_alerts[-1])

    def test_decision_q20e_stale_positional_caller_raises_type_error(self):
        """Review (PR #13): the old (table, at) form passes a timestamp as the
        credential; it must fail loudly, not be refused as NOT_STAFF."""
        alerts = len(self.sim.staff_alerts)
        with self.assertRaises(TypeError):
            self.access.reload_table(self.revoked_table(), 12.5)
        self.assertIs(self.present(RESIDENT_1_12), CheckResult.ACCEPTED)
        self.assertEqual(len(self.sim.staff_alerts), alerts)

    def test_decision_q20e_staff_card_is_matched_like_a_card_read(self):
        """Same normalisation as the reader: case and spaces don't matter."""
        self.assertIs(self.access.reload_table(self.revoked_table(),
                                               f" {STAFF_CARD.lower()} "),
                      ReloadResult.APPLIED)

    def test_decision_q20e_staff_reload_restores_service_without_a_table(self):
        """DEC-32: staff can reload a table when the current one is invalid."""
        access = AccessControl(self.clock, self.sim, self.config)
        access.load_table(corrupted_table())
        self.assertIs(access.reload_table(make_table(default_rows()), STAFF_CARD),
                      ReloadResult.APPLIED)
        self.assertTrue(access.card_service_available)


# ======================================================================
# F-ACC-10  no checks for recall / evacuation / SERVICE; never block exit
# ======================================================================

class TestFACC10(AccessTestCase):
    """The full criterion ("activate the Fire Alarm: recall proceeds without
    any credential", F-FIR-06) is an integration test for WP-5 / WP-6. What
    WP-4 guarantees is tested here: the controller can switch the Card
    Reader off, and access control can never block doors or movement
    because it issues no such command at all.
    """

    def test_f_acc_10_reader_disabled_during_fire_recall_ignores_cards(self):
        self.present(RESIDENT_1_12)
        self.access.set_card_reader_enabled(CAB, False)   # recall starts
        self.assertEqual(self.access.unlocked_floors(CAB), frozenset())
        records = len(self.records)
        tones = len(self.card_tones())
        self.assertIsNone(self.present(RESIDENT_1_12))
        self.assertEqual(len(self.records), records)
        self.assertEqual(len(self.card_tones()), tones)
        self.assertEqual(self.message(), "")

    def test_f_acc_10_reader_enabled_again_after_recall(self):
        self.access.set_card_reader_enabled(CAB, False)
        self.access.set_card_reader_enabled(CAB, True)
        self.assertIs(self.present(RESIDENT_1_12), CheckResult.ACCEPTED)

    def test_f_acc_10_access_never_commands_doors_lamps_or_movement(self):
        log = _CommandLog(self.sim)
        access = AccessControl(self.clock, log, self.config)
        access.load_table(corrupted_table())
        access.reload_table(make_table(default_rows()), STAFF_CARD)
        access.reload_table(corrupted_table(), STAFF_CARD)
        for cid in (RESIDENT_1_12, UNLISTED_CARD, GUEST_EXPIRED, STAFF_CARD):
            access.present_card(CAB, cid)
        access.is_selectable(CAB, 15)
        access.on_doors_closing(CAB)
        access.set_card_reader_enabled(CAB, False)
        self.clock.advance(30.0)
        allowed = {"set_cab_message", "play_card_tone", "send_staff_alert"}
        self.assertTrue(log.names)
        self.assertLessEqual(set(log.names), allowed)

    def test_decision_q17_disabled_reader_records_nothing(self):
        self.access.set_card_reader_enabled(CAB, False)
        for cid in (RESIDENT_1_12, UNLISTED_CARD, STAFF_CARD):
            self.assertIsNone(self.present(cid))
        self.assertEqual(self.records, [])

    def test_decision_q17_disabling_one_cab_leaves_others_working(self):
        self.access.set_card_reader_enabled(2, False)
        self.assertIs(self.present(RESIDENT_1_12), CheckResult.ACCEPTED)


# ======================================================================
# F-ACC-11  record id, cab, result and time — nothing else
# ======================================================================

class TestFACC11(AccessTestCase):

    def test_f_acc_11_record_has_only_id_cab_result_time(self):
        """Present a card: the record contains only id, cab, result and time."""
        self.present(RESIDENT_1_12)
        names = tuple(f.name for f in fields(CheckRecord))
        self.assertEqual(names, ("credential_id", "cab_id", "result", "timestamp"))
        record = self.records[-1]
        self.assertEqual(record.credential_id, RESIDENT_1_12)
        self.assertEqual(record.cab_id, CAB)
        self.assertIs(record.result, CheckResult.ACCEPTED)
        self.assertEqual(record.timestamp, START)

    def test_f_acc_11_every_check_is_recorded(self):
        for cid in (RESIDENT_1_12, UNLISTED_CARD, GUEST_EXPIRED, STAFF_CARD):
            self.present(cid)
        self.assertEqual(
            [r.result for r in self.records],
            [CheckResult.ACCEPTED, CheckResult.UNKNOWN,
             CheckResult.EXPIRED, CheckResult.STAFF],
        )


# ======================================================================
# F-ACC-12  no valid CREDENTIAL TABLE at Turn ON -> fail secure
# ======================================================================

class TestFACC12(AccessTestCase):

    def turn_on_with(self, table) -> AccessControl:
        self.records.clear()
        self.sim.staff_alerts.clear()
        access = AccessControl(self.clock, self.sim, self.config,
                               record=self.records.append)
        self.assertFalse(access.load_table(table))
        self.access = access
        self.cab = StubCab(CAB, access, self.sim)
        return access

    def test_f_acc_12_corrupted_table_public_only_unavailable_alert(self):
        """Corrupted table: service starts, B1 and 1 selectable, resident card
        unlocks nothing, an alert is sent."""
        access = self.turn_on_with(corrupted_table())
        self.assertFalse(access.card_service_available)
        self.assertTrue(self.cab.press(0))
        self.assertTrue(self.cab.press(1))
        self.assertIs(self.present(RESIDENT_1_12), CheckResult.UNAVAILABLE)
        self.assertEqual(access.unlocked_floors(CAB), frozenset())
        self.assertFalse(self.cab.press(12))
        self.assertEqual(self.message(), StubCab.MESSAGE_NOT_PERMITTED)
        self.assertEqual(len(self.sim.staff_alerts), 1)

    def test_f_acc_12_card_service_unavailable_message(self):
        self.turn_on_with(corrupted_table())
        self.present(RESIDENT_1_12)
        self.assertEqual(self.message(), MESSAGE_CARD_SERVICE_UNAVAILABLE)

    def test_f_acc_12_missing_table_same_as_corrupted(self):
        access = self.turn_on_with(None)
        self.assertFalse(access.card_service_available)
        self.assertEqual(len(self.sim.staff_alerts), 1)

    def test_decision_q16_unavailable_message_shown_3_s(self):
        self.turn_on_with(corrupted_table())
        self.present(RESIDENT_1_12)
        self.clock.advance(MESSAGE_TIME)
        self.assertEqual(self.message(), "")

    def test_decision_q19_one_alert_per_turn_on_not_per_card(self):
        self.turn_on_with(corrupted_table())
        for cid in (RESIDENT_1_12, CARD_A, CARD_B):
            self.present(cid)
        self.assertEqual(len(self.sim.staff_alerts), 1)

    def test_decision_q19_unavailable_check_is_recorded(self):
        self.turn_on_with(corrupted_table())
        self.present(RESIDENT_1_12)
        self.assertIs(self.records[-1].result, CheckResult.UNAVAILABLE)

    def test_decision_q19_staff_card_works_without_table(self):
        """DEC-32: staff can still authenticate when the table is invalid."""
        self.turn_on_with(corrupted_table())
        self.assertIs(self.present(STAFF_CARD), CheckResult.STAFF)
        self.assertTrue(self.selectable(18))

    def test_decision_q14_valid_reload_restores_card_service(self):
        access = self.turn_on_with(corrupted_table())
        self.assertIs(access.reload_table(make_table(default_rows()), STAFF_CARD),
                      ReloadResult.APPLIED)
        self.assertTrue(access.card_service_available)
        self.assertIs(self.present(RESIDENT_1_12), CheckResult.ACCEPTED)


# ======================================================================
# F-ACC-13  staff card unlocks all floors for CARD UNLOCK TIME
# ======================================================================

class TestFACC13(AccessTestCase):

    def test_f_acc_13_staff_card_unlocks_18(self):
        """Staff card (in HOLD) and press 18: the request is registered.

        The operating mode is not access control's concern: HOLD applies the
        same permitted-floors check as AUTO (F-MOD-16).
        """
        self.assertIs(self.present(STAFF_CARD), CheckResult.STAFF)
        self.assertTrue(self.cab.press(18))
        self.assertEqual(self.cab.queue, [18])

    def test_f_acc_13_all_floors_for_card_unlock_time_only(self):
        self.present(STAFF_CARD)
        for floor in self.config.ALL_FLOORS:
            self.assertTrue(self.selectable(floor), floor)
        self.assertEqual(len(self.card_tones()), 1)
        self.clock.advance(self.config.CARD_UNLOCK_TIME)
        self.assertFalse(self.selectable(18))

    def test_decision_q19_staff_list_wins_over_table(self):
        rows = default_rows() + [row(STAFF_CARD, ["3"], status="REVOKED")]
        self.access.reload_table(make_table(rows), STAFF_CARD)
        self.assertIs(self.present(STAFF_CARD), CheckResult.STAFF)

    def test_decision_q20c_is_staff_is_the_single_staff_check(self):
        self.assertTrue(self.access.is_staff(STAFF_CARD))
        self.assertTrue(self.access.is_staff(STAFF_CARD.lower()))
        self.assertFalse(self.access.is_staff(RESIDENT_1_12))

    def test_decision_q20_empty_staff_list_means_no_staff_cards(self):
        """The SRS design is kept: an empty list is accepted, nobody is staff."""
        access = AccessControl(self.clock, self.sim, Config())
        access.load_table(make_table(default_rows()))
        self.assertFalse(access.is_staff(STAFF_CARD))
        self.assertIs(access.present_card(CAB, STAFF_CARD), CheckResult.UNKNOWN)


# ======================================================================
# N-SEC-02 / N-SEC-03
# ======================================================================

class TestNSEC02(AccessTestCase):

    def test_n_sec_02_card_1_and_12_press_15_not_registered(self):
        """Credential for floors 1 and 12, press 15: no request for 15."""
        self.present(RESIDENT_1_12)
        self.assertFalse(self.cab.press(15))
        self.assertNotIn(15, self.cab.queue)
        self.assertTrue(self.cab.press(12))


class TestNSEC03(AccessTestCase):

    def test_n_sec_03_queue_unchanged_lamp_unlit(self):
        """Select a non-permitted floor: queue unchanged, button unlit."""
        self.present(RESIDENT_1_12)
        self.cab.press(12)
        queue_before = list(self.cab.queue)
        self.assertFalse(self.cab.press(15))
        self.assertEqual(self.cab.queue, queue_before)
        self.assertFalse(self.lamp(15))
        self.assertTrue(self.lamp(12))


# ======================================================================
# Decisions without a requirement of their own
# ======================================================================

class TestCredentialTable(unittest.TestCase):
    """Open question 9: table format, SHA-256 checksum, Mifare UIDs."""

    def test_decision_q09_checksum_independent_of_key_order_and_spacing(self):
        rows = [row(GUEST_9, ["9"], ctype="GUEST")]
        reformatted = json.loads(
            '[ { "valid_until": "%s", "floors": ["9"], "status": "ACTIVE",\n'
            '    "type": "GUEST", "id": "%s", "valid_from": "%s" } ]'
            % (RESIDENT_UNTIL, GUEST_9, RESIDENT_FROM)
        )
        self.assertEqual(compute_checksum(rows), compute_checksum(reformatted))
        self.assertEqual(len(compute_checksum(rows)), 64)

    def test_decision_q09_checksum_changes_with_content(self):
        a = [row(GUEST_9, ["9"])]
        b = [row(GUEST_9, ["9", "15"])]
        self.assertNotEqual(compute_checksum(a), compute_checksum(b))

    def test_decision_q09_checksum_mismatch_rejected(self):
        with self.assertRaises(CredentialTableError):
            parse_credential_table(corrupted_table())

    def test_decision_q09_valid_table_parsed_with_floor_indices(self):
        parsed = parse_credential_table(make_table([row(CARD_A, ["B1", "12"])]))
        self.assertEqual(parsed[CARD_A].floors, frozenset({0, 12}))

    def test_decision_q09_malformed_tables_rejected(self):
        good = row(CARD_A, ["5"])

        def variant(**changes):
            r = dict(good)
            r.update(changes)
            return make_table([r])

        missing_field = dict(good)
        del missing_field["status"]
        cases = {
            "not a dict": ["x"],
            "no credentials": {"checksum": compute_checksum([])},
            "no checksum": {"credentials": [good]},
            "missing field": make_table([missing_field]),
            "short UID": variant(id="12345"),
            "lowercase UID": variant(id="0a0b0c0d"),
            "duplicate id": make_table([good, dict(good)]),
            "unknown type": variant(type="VISITOR"),
            "floor outside building": variant(floors=["25"]),
            "floor not a label": variant(floors=["X"]),
            "floors not a list": variant(floors="5"),
            "bad date": variant(valid_from="yesterday"),
            "empty validity period": variant(valid_from=RESIDENT_UNTIL),
            "timezone in date": variant(valid_until="2027-01-01T00:00:00+07:00"),
        }
        for name, table in cases.items():
            with self.subTest(name):
                with self.assertRaises(CredentialTableError):
                    parse_credential_table(table)

    def test_decision_q09_mifare_uid_format(self):
        self.assertTrue(is_mifare_uid("04A1B2C3"))           # 4-byte UID
        self.assertTrue(is_mifare_uid("04A1B2C3D4E5F6"))     # 7-byte UID
        for bad in ("04A1B2C3D4", "04a1b2c3", "GGGGGGGG", "", "04-A1-B2-C3"):
            self.assertFalse(is_mifare_uid(bad), bad)


class TestCardDecisions(AccessTestCase):
    """Open questions 9, 10, 11, 13 and 16."""

    def test_decision_q09_reader_id_normalised_bad_format_unknown(self):
        self.assertIs(self.present(" 04a1b2c3d4e5f6 "), CheckResult.ACCEPTED)
        self.assertEqual(self.records[-1].credential_id, RESIDENT_1_12)
        self.assertIs(self.present("card-A"), CheckResult.UNKNOWN)

    def test_decision_q10_suspended_card_rejected(self):
        self.assertIs(self.present(SUSPENDED_CARD), CheckResult.SUSPENDED)
        self.assertFalse(self.selectable(12))
        self.assertEqual(self.message(), MESSAGE_CARD_NOT_ACCEPTED)

    def test_decision_q10_unrecognised_status_rejected(self):
        odd = "0F0F0F0F"
        self.access.reload_table(make_table(default_rows() + [row(odd, ["3"], status="LOST")]), STAFF_CARD)
        self.assertIs(self.present(odd), CheckResult.INVALID_STATUS)
        self.assertFalse(self.selectable(3))

    def test_decision_q10_status_checked_before_expiry(self):
        both = "0E0E0E0E"
        rows = default_rows() + [row(both, ["3"], status="REVOKED",
                                     valid_until="2026-11-12T12:00:00")]
        self.access.reload_table(make_table(rows), STAFF_CARD)
        self.assertIs(self.present(both), CheckResult.REVOKED)

    def test_decision_q11_press_at_exactly_10_s_rejected(self):
        self.present(RESIDENT_1_12)
        self.clock.advance(self.config.CARD_UNLOCK_TIME)
        self.assertFalse(self.selectable(12))

    def test_decision_q11_card_rejected_at_exactly_expiry(self):
        self.advance_to(18, 0, 0)
        self.assertIs(self.present(GUEST_9), CheckResult.EXPIRED)

    def test_decision_q11_card_not_yet_valid_rejected(self):
        early = "0C0C0C0C"
        rows = default_rows() + [row(early, ["3"], valid_from="2026-11-13T00:00:00")]
        self.access.reload_table(make_table(rows), STAFF_CARD)
        self.assertIs(self.present(early), CheckResult.EXPIRED)

    def test_decision_q11_unlock_granted_before_expiry_runs_full_time(self):
        self.advance_to(17, 59, 55)
        self.assertIs(self.present(GUEST_9), CheckResult.ACCEPTED)
        self.clock.advance(9.0)                      # 18:00:04
        self.assertTrue(self.selectable(9))
        self.clock.advance(1.0)                      # 18:00:05
        self.assertFalse(self.selectable(9))

    def test_decision_q13_rejected_card_does_not_cancel_running_unlock(self):
        self.present(RESIDENT_1_12)
        self.present(UNLISTED_CARD)
        self.assertTrue(self.selectable(12))
        self.assertEqual(self.message(), MESSAGE_CARD_NOT_ACCEPTED)
        self.clock.advance(MESSAGE_TIME)
        self.assertEqual(self.message(), MESSAGE_SELECT_FLOOR)

    def test_decision_q16_rejection_message_outlives_unlock(self):
        self.present(RESIDENT_1_12)                  # unlock until t = 10
        self.clock.advance(8.0)
        self.present(UNLISTED_CARD)                  # message until t = 11
        self.clock.advance(2.0)                      # t = 10
        self.assertEqual(self.message(), MESSAGE_CARD_NOT_ACCEPTED)
        self.clock.advance(1.0)                      # t = 11
        self.assertEqual(self.message(), "")

    def test_decision_q16_access_does_not_clear_messages_it_did_not_show(self):
        self.sim.set_cab_message(CAB, "OVERLOAD")
        self.access.on_doors_closing(CAB)
        self.clock.advance(30.0)
        self.assertEqual(self.message(), "OVERLOAD")


# ======================================================================
# Integration: the whole EC, real cabs and doors (WP-1) and the
# controller (WP-6), driven only through the simulator's test-control
# interface. These repeat the acceptance criteria above where the real
# modules now carry part of the behaviour: the cab registers or refuses
# the floor (F-CAB-02), the doors end the unlock (F-ACC-07), the
# controller loads and reloads the table and switches the readers.
# ======================================================================

INTEGRATION_FLOORS = {1: 1, 2: 3, 3: 8, 4: 15, 5: 0}


class IntegrationTestCase(unittest.TestCase):
    """Whole EC, turned ON; cab 1 at floor 1, cab 2 at 3, cab 3 at 8,
    cab 4 at 15, goods cab 5 at B1. One passenger in each cab."""

    TABLE = staticmethod(lambda: make_table(default_rows()))

    def setUp(self):
        self.build()

    def build(self, table=None, config=None):
        self.clock = SimulationClock(START)
        self.config = config or Config(STAFF_CREDENTIAL_LIST=(STAFF_CARD,))
        self.sim = EquipmentSimulator(self.clock, self.config,
                                      start_floors=INTEGRATION_FLOORS, heartbeat=True)
        self.ec = ElevatorController(
            self.clock, self.sim, self.config,
            credential_table=self.TABLE() if table is None else table)
        self.sim.set_observer(self.ec)
        self.clock.advance(0.5)
        for cab_id in self.config.ALL_CAB_IDS:
            self.sim.set_load(cab_id, 75.0)
        self.sim.turn_power_key(True)

    # helpers -----------------------------------------------------------

    def press(self, cab_id, floor):
        self.sim.press_floor_button(cab_id, floor)
        self.sim.release_floor_button(cab_id, floor)

    def pending(self, cab_id):
        return set(self.ec.cabs[cab_id].pending)

    def lamp(self, cab_id, floor):
        return bool(self.sim.lamps.get(f"cab{cab_id}.floor{floor}", False))

    def message(self, cab_id):
        return self.sim.displays.get(f"cab{cab_id}.message", "")

    def card_checks(self, cab_id=None):
        return self.ec.log.find("CARD_CHECK", cab_id)

    def advance_to(self, hour, minute):
        target = datetime(START.year, START.month, START.day, hour, minute)
        self.clock.advance((target - self.clock.now_datetime()).total_seconds())


class TestIntegrationWithCab(IntegrationTestCase):

    def test_f_acc_01_real_cab_registers_public_floor_without_card(self):
        self.press(2, 1)
        self.assertEqual(self.pending(2), {1})
        self.assertTrue(self.lamp(2, 1))

    def test_f_acc_05_real_cab_no_card_floor_15_not_permitted(self):
        self.press(2, 15)
        self.assertEqual(self.pending(2), set())
        self.assertEqual(self.message(2), MESSAGE_NOT_PERMITTED)

    def test_n_sec_02_real_cab_card_1_and_12_press_15_not_registered(self):
        self.sim.present_card(2, RESIDENT_1_12)
        self.press(2, 15)
        self.assertNotIn(15, self.pending(2))
        self.press(2, 12)
        self.assertIn(12, self.pending(2))

    def test_n_sec_03_real_cab_queue_unchanged_lamp_unlit(self):
        self.press(2, 1)                              # a queue to keep
        before = self.pending(2)
        self.press(2, 15)
        self.assertEqual(self.pending(2), before)
        self.assertFalse(self.lamp(2, 15))

    def test_f_acc_03_real_cab_12_rejected_after_card_unlock_time(self):
        self.sim.present_card(2, RESIDENT_1_12)
        self.assertEqual(self.message(2), MESSAGE_SELECT_FLOOR)
        self.clock.advance(self.config.CARD_UNLOCK_TIME + 0.1)
        self.press(2, 12)
        self.assertEqual(self.pending(2), set())
        self.assertEqual(self.message(2), MESSAGE_NOT_PERMITTED)

    def test_f_acc_07_real_doors_closing_keeps_12_rejects_14(self):
        cab = self.ec.cabs[1]
        self.sim.press_open_door(1)
        self.sim.press_open_door(1, False)
        self.clock.advance(4.0)
        self.assertIs(cab.doors.state, DoorState.OPEN)
        self.sim.present_card(1, RESIDENT_12_14)
        self.press(1, 12)
        for _ in range(200):                          # until the doors begin to close
            if cab.doors.state is not DoorState.OPEN:
                break
            self.clock.advance(0.1)
        self.assertIs(cab.doors.state, DoorState.CLOSING)
        self.assertLess(self.clock.now - 4.5, self.config.CARD_UNLOCK_TIME,
                        "the doors, not the timer, ended the unlock")
        self.press(1, 14)
        self.assertEqual(self.pending(1), {12})
        self.assertFalse(self.lamp(1, 14))

    def test_decision_q18_repress_of_registered_floor_after_unlock_is_ignored(self):
        self.sim.present_card(2, RESIDENT_1_12)
        self.press(2, 12)
        self.clock.advance(self.config.CARD_UNLOCK_TIME + 2.0)
        self.assertNotIn(12, self.ec.access.unlocked_floors(2))
        records = len(self.ec.log.records)
        self.press(2, 12)
        self.assertEqual(self.pending(2), {12})
        self.assertTrue(self.lamp(2, 12))
        self.assertNotEqual(self.message(2), MESSAGE_NOT_PERMITTED)
        self.assertEqual(len(self.ec.log.records), records, "silently ignored")

    def test_f_acc_06_real_cab_guest_floor_9_accepted_1759_rejected_1801(self):
        self.advance_to(17, 59)
        self.sim.present_card(2, GUEST_9)
        self.press(2, 12)
        self.press(2, 9)
        self.assertEqual(self.pending(2), {9})
        self.advance_to(18, 1)
        self.sim.present_card(3, GUEST_9)
        self.assertEqual(self.message(3), MESSAGE_CARD_NOT_ACCEPTED)
        self.press(3, 9)
        self.assertEqual(self.pending(3), set())

    def test_f_acc_08_real_cab_cards_a_and_b_both_selectable(self):
        self.sim.present_card(2, CARD_A)
        self.clock.advance(5.0)
        self.sim.present_card(2, CARD_B)
        self.press(2, 5)
        self.press(2, 9)
        self.assertEqual(self.pending(2), {5, 9})

    def test_f_acc_11_real_log_record_has_only_id_cab_result_time(self):
        self.sim.present_card(2, RESIDENT_1_12)
        (record,) = self.card_checks()
        self.assertEqual(record.cab_id, 2)
        self.assertEqual(record.detail,
                         f"credential {RESIDENT_1_12}: {CheckResult.ACCEPTED.value}")
        self.assertEqual(record.stamp, str(self.clock.now_datetime()))


class TestIntegrationWithController(IntegrationTestCase):

    def test_f_acc_12_turn_on_with_corrupted_table_end_to_end(self):
        self.build(table=corrupted_table())
        self.assertTrue(self.ec.on, "service starts")
        self.assertFalse(self.ec.access.card_service_available)
        self.press(2, 0)
        self.press(2, 1)
        self.assertEqual(self.pending(2), {0, 1})
        self.sim.present_card(2, RESIDENT_1_12)
        self.assertEqual(self.message(2), MESSAGE_CARD_SERVICE_UNAVAILABLE)
        self.press(2, 12)
        self.assertNotIn(12, self.pending(2))
        alerts = [a for a in self.sim.staff_alerts if "CREDENTIAL TABLE" in a]
        self.assertEqual(len(alerts), 1)

    def test_f_acc_13_staff_card_in_hold_registers_18_end_to_end(self):
        self.sim.turn_mode_key(3, OperatingMode.HOLD)
        self.clock.advance(1.0)
        self.assertIs(self.ec.cabs[3].mode, OperatingMode.HOLD)
        self.press(3, 18)
        self.assertEqual(self.pending(3), set(), "no card: refused")
        self.sim.present_card(3, STAFF_CARD)
        self.press(3, 18)
        self.assertEqual(self.pending(3), {18})
        self.assertTrue(self.lamp(3, 18))

    def test_f_acc_09_reload_through_controller_rejects_revoked_card(self):
        rows = default_rows()
        rows[0]["status"] = "REVOKED"                 # RESIDENT_1_12
        self.sim.reload_credential_table(make_table(rows), STAFF_CARD)
        self.sim.present_card(2, RESIDENT_1_12)
        self.assertEqual(self.message(2), MESSAGE_CARD_NOT_ACCEPTED)
        self.assertTrue(self.card_checks()[-1].detail.endswith(CheckResult.REVOKED.value))
        self.assertTrue(self.ec.log.find("CREDENTIAL_TABLE_RELOADED"))

    def test_f_acc_09_invalid_reload_through_controller_keeps_previous_table(self):
        self.sim.reload_credential_table(corrupted_table(), STAFF_CARD)
        self.sim.present_card(2, RESIDENT_1_12)
        self.assertEqual(self.message(2), MESSAGE_SELECT_FLOOR)
        self.assertFalse(self.ec.log.find("CREDENTIAL_TABLE_RELOADED"))
        (rejected,) = self.ec.log.find("CREDENTIAL_TABLE_RELOAD_REJECTED")
        self.assertIn(ReloadResult.INVALID_TABLE.value, rejected.detail)
        self.assertTrue(any("reload rejected" in a for a in self.sim.staff_alerts))

    # question 20e: only a staff card may reload --------------------------

    def revoked_table(self):
        rows = default_rows()
        rows[0]["status"] = "REVOKED"                 # RESIDENT_1_12
        return make_table(rows)

    def test_decision_q20e_reload_by_resident_card_refused_end_to_end(self):
        alerts = len(self.sim.staff_alerts)
        self.sim.reload_credential_table(self.revoked_table(), RESIDENT_1_12)
        self.sim.present_card(2, RESIDENT_1_12)
        self.assertEqual(self.message(2), MESSAGE_SELECT_FLOOR, "old table in use")
        self.assertFalse(self.ec.log.find("CREDENTIAL_TABLE_RELOADED"))
        (rejected,) = self.ec.log.find("CREDENTIAL_TABLE_RELOAD_REJECTED")
        self.assertEqual(rejected.detail,
                         f"credential {RESIDENT_1_12}: {ReloadResult.NOT_STAFF.value}")
        self.assertEqual(len(self.sim.staff_alerts), alerts + 1)

    def test_decision_q20e_staff_reload_is_recorded_with_the_staff_credential(self):
        self.sim.reload_credential_table(self.revoked_table(), STAFF_CARD)
        (reloaded,) = self.ec.log.find("CREDENTIAL_TABLE_RELOADED")
        self.assertEqual(reloaded.detail, f"credential {STAFF_CARD}")
        self.assertEqual(self.ec.log.verify(), [], "hash chain intact")

    def test_decision_q20e_refused_reload_is_not_used_at_next_turn_on(self):
        self.sim.reload_credential_table(self.revoked_table(), UNLISTED_CARD)
        self.sim.turn_power_key(False)
        self.clock.advance(60.0)
        self.sim.turn_power_key(True)
        self.sim.present_card(2, RESIDENT_1_12)
        self.assertEqual(self.card_checks()[-1].detail,
                         f"credential {RESIDENT_1_12}: {CheckResult.ACCEPTED.value}")

    def test_decision_q20e_applied_reload_survives_turn_off_and_on(self):
        self.sim.reload_credential_table(self.revoked_table(), STAFF_CARD)
        self.sim.turn_power_key(False)
        self.clock.advance(60.0)
        self.sim.turn_power_key(True)
        self.sim.present_card(2, RESIDENT_1_12)
        self.assertEqual(self.card_checks()[-1].detail,
                         f"credential {RESIDENT_1_12}: {CheckResult.REVOKED.value}")

    def test_decision_q20e_staff_reload_restores_card_service_end_to_end(self):
        """DEC-32: corrupted table at Turn ON, a staff card reloads a good one."""
        self.build(table=corrupted_table())
        self.sim.reload_credential_table(make_table(default_rows()), STAFF_CARD)
        self.assertTrue(self.ec.access.card_service_available)
        self.sim.present_card(2, RESIDENT_1_12)
        self.press(2, 12)
        self.assertIn(12, self.pending(2))

    def turn_off_and_on(self):
        self.sim.turn_power_key(False)
        self.clock.advance(60.0)
        self.sim.turn_power_key(True)

    def last_check(self):
        return self.card_checks()[-1].detail

    def test_decision_q20e_reload_log_uses_the_normalised_staff_id(self):
        """Review (PR #13): the record matches the CARD_CHECK form."""
        self.sim.reload_credential_table(self.revoked_table(),
                                         f" {STAFF_CARD.lower()} ")
        (reloaded,) = self.ec.log.find("CREDENTIAL_TABLE_RELOADED")
        self.assertEqual(reloaded.detail, f"credential {STAFF_CARD}")

    def test_decision_q20e_sender_editing_its_table_after_reload_changes_nothing(self):
        """Review (PR #13): the EC keeps its own copy of the applied table."""
        sent = self.revoked_table()
        self.sim.reload_credential_table(sent, STAFF_CARD)
        sent["credentials"][0]["floors"].append("15")     # checksum now wrong
        self.turn_off_and_on()
        self.assertTrue(self.ec.access.card_service_available)
        self.sim.present_card(2, RESIDENT_1_12)
        self.assertEqual(self.last_check(),
                         f"credential {RESIDENT_1_12}: {CheckResult.REVOKED.value}")

    def test_decision_q20e_turn_on_table_is_the_ecs_own_copy(self):
        sent = make_table(default_rows())
        self.build(table=sent)
        sent["credentials"][0]["floors"].append("15")
        self.turn_off_and_on()
        self.assertTrue(self.ec.access.card_service_available)

    def test_decision_q20e_staff_reload_while_off_is_used_at_turn_on(self):
        """Decision (PR #13 review): a staff reload is accepted while OFF.
        N-SEC-01 covers state and mode changes, not data loads."""
        self.sim.turn_power_key(False)
        self.sim.reload_credential_table(self.revoked_table(), STAFF_CARD)
        self.assertTrue(self.ec.log.find("CREDENTIAL_TABLE_RELOADED"))
        self.sim.turn_power_key(True)
        self.sim.present_card(2, RESIDENT_1_12)
        self.assertEqual(self.last_check(),
                         f"credential {RESIDENT_1_12}: {CheckResult.REVOKED.value}")

    def test_f_acc_10_card_reader_off_in_service_end_to_end(self):
        self.sim.turn_mode_key(2, OperatingMode.SERVICE)
        self.clock.advance(1.0)
        self.sim.present_card(2, RESIDENT_1_12)
        self.assertEqual(self.card_checks(2), [], "no check takes place (q17)")

    def test_f_acc_10_access_never_prevents_leaving_the_cab(self):
        """Cab 2 stopped at floor 3, a non-public floor: a rejected card and
        a refused floor come first, and the doors still open on request."""
        self.sim.present_card(2, UNLISTED_CARD)
        self.assertEqual(self.message(2), MESSAGE_CARD_NOT_ACCEPTED)
        self.press(2, 15)
        self.assertEqual(self.pending(2), set())
        self.assertFalse(self.ec.access.is_selectable(2, 3))
        self.sim.press_open_door(2)
        self.sim.press_open_door(2, False)
        self.clock.advance(4.0)
        self.assertIs(self.ec.cabs[2].doors.state, DoorState.OPEN)

    def test_f_fir_06_recall_reaches_non_public_floor_without_credential(self):
        """Floor 1 is made non-public and the table is corrupt: no card
        could authorize floor 1, and every cab is still recalled there."""
        self.build(table=corrupted_table(),
                   config=Config(STAFF_CREDENTIAL_LIST=(STAFF_CARD,),
                                 PUBLIC_FLOORS=(0,)))
        self.assertFalse(self.ec.access.is_selectable(4, 1))
        self.sim.set_fire_alarm(True)
        self.clock.advance(120.0)
        for cab_id in self.config.ALL_CAB_IDS:
            cab = self.ec.cabs[cab_id]
            self.assertEqual(cab.floor, self.config.FIRE_RECALL_FLOOR, f"cab {cab_id}")
            self.assertIs(cab.doors.state, DoorState.OPEN, f"cab {cab_id}")


if __name__ == "__main__":
    unittest.main()
