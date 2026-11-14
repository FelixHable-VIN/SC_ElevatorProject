"""Tests for the event log — N-SEC-04, N-SEC-05, N-REL-05, F-ACC-11, F-EM-05."""

import dataclasses
import json
import pathlib
import tempfile
import unittest
from datetime import datetime

from ec.access import CheckRecord, CheckResult
from ec.clock import SimulationClock
from ec.config import Config
from ec.eventlog import (
    EXPORT_RETRY_INTERVAL,
    GENESIS_HASH,
    EventLog,
    verify_records,
)
from ec.safety import SafetyRecord
from ec.simulator import EquipmentSimulator


class EventLogTestCase(unittest.TestCase):
    def setUp(self):
        self.clock = SimulationClock()
        self.config = Config()
        self.sim = EquipmentSimulator(self.clock, self.config, heartbeat=False)
        self.tmp = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self.tmp.name) / "events.jsonl"
        self.log = EventLog(self.clock, self.sim, self.config, path=self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def fill(self, n=10):
        for i in range(n):
            self.clock.advance(1.0)
            self.log.append("TEST", f"event {i}", cab_id=1 + i % 5)


class TestNSec04AppendOnly(EventLogTestCase):

    def test_n_sec_04_each_record_carries_seq_and_previous_hash(self):
        self.fill(3)
        first, second, third = self.log.records
        self.assertEqual([r.seq for r in self.log.records], [1, 2, 3])
        self.assertEqual(first.prev_hash, GENESIS_HASH)
        self.assertEqual(second.prev_hash, first.hash)
        self.assertEqual(third.prev_hash, second.hash)
        self.assertEqual(self.log.verify(), [])

    def test_n_sec_04_an_altered_stored_record_is_reported(self):
        """Acceptance: alter one stored record outside the EC, run the check."""
        self.fill(10)
        lines = self.path.read_text(encoding="utf-8").splitlines()
        data = json.loads(lines[4])
        data["detail"] = "nothing happened here"
        lines[4] = json.dumps(data)
        self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        problems = self.log.verify()
        self.assertTrue(any("record 5" in p and "altered" in p for p in problems), problems)

    def test_n_sec_04_a_deleted_record_is_reported(self):
        self.fill(5)
        records = list(self.log.records)
        del records[2]
        self.assertTrue(verify_records(records))

    def test_n_sec_04_reordered_records_are_reported(self):
        self.fill(5)
        records = list(self.log.records)
        records[1], records[2] = records[2], records[1]
        self.assertTrue(verify_records(records))

    def test_n_sec_04_no_interface_changes_or_deletes_a_record(self):
        self.fill(2)
        records = self.log.records
        self.assertIsInstance(records, tuple)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            records[0].detail = "changed"          # type: ignore[misc]
        public = [name for name in dir(self.log) if not name.startswith("_")]
        for verb in ("delete", "remove", "edit", "update", "clear", "truncate"):
            self.assertFalse(any(verb in name for name in public), verb)


class TestNSec05Export(EventLogTestCase):

    def test_n_sec_05_new_records_are_exported_every_interval(self):
        self.fill(3)
        self.clock.advance(self.config.LOG_EXPORT_INTERVAL)
        self.assertEqual([r.seq for r in self.sim.exported_records], [1, 2, 3])
        self.log.append("LATER")
        self.clock.advance(self.config.LOG_EXPORT_INTERVAL)
        self.assertEqual(len(self.sim.exported_records), 4, "only new records")

    def test_n_sec_05_failed_export_alerts_keeps_and_delivers_after_reconnect(self):
        """Acceptance: disconnect for 2 h; alert sent; afterwards all arrive."""
        self.fill(5)
        self.sim.export_works = False
        self.clock.advance(2 * 3600.0)
        self.assertEqual(self.sim.exported_records, [])
        self.assertEqual(len(self.sim.staff_alerts), 1, "one alert per outage")
        self.assertGreater(len(self.log.find("LOG_EXPORT_FAILED")), 1, "it retried")
        self.sim.export_works = True
        self.clock.advance(EXPORT_RETRY_INTERVAL)
        exported = [r.seq for r in self.sim.exported_records]
        self.assertEqual(exported[:5], [1, 2, 3, 4, 5])
        self.assertEqual(self.log.unexported, 1, "only the RESTORED note itself")
        self.assertTrue(self.log.find("LOG_EXPORT_RESTORED"))

    def test_n_sec_05_records_are_kept_not_deleted(self):
        self.fill(5)
        self.clock.advance(40 * 24 * 3600.0)      # beyond any retention period
        self.assertEqual([r.seq for r in self.log.records][:5], [1, 2, 3, 4, 5])


class TestNRel05Storage(EventLogTestCase):

    def test_n_rel_05_records_survive_a_restart_and_pass_the_check(self):
        """Acceptance: record 10 events, restart; all 10 present and verified."""
        self.fill(10)
        restarted = EventLog(SimulationClock(), self.sim, self.config, path=self.path)
        self.assertEqual(len(restarted), 10)
        self.assertEqual(restarted.verify(), [])
        self.assertEqual(restarted.load_problems, [])
        nxt = restarted.append("AFTER_RESTART")
        self.assertEqual(nxt.seq, 11)
        self.assertEqual(nxt.prev_hash, restarted.records[9].hash)

    def test_n_rel_05_a_tampered_log_is_reported_at_start(self):
        self.fill(4)
        lines = self.path.read_text(encoding="utf-8").splitlines()
        del lines[1]
        self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        alerts = len(self.sim.staff_alerts)
        restarted = EventLog(SimulationClock(), self.sim, self.config, path=self.path)
        self.assertTrue(restarted.load_problems)
        self.assertEqual(len(self.sim.staff_alerts), alerts + 1)

    def test_n_rel_05_a_record_cut_short_by_power_loss_does_not_stop_the_restart(self):
        self.fill(3)
        with self.path.open("a", encoding="utf-8") as stored:
            stored.write('{"seq": 4, "time": 4.0, "sta')     # power lost mid-write
        alerts = len(self.sim.staff_alerts)
        restarted = EventLog(SimulationClock(), self.sim, self.config, path=self.path)
        self.assertEqual(len(restarted), 3)
        self.assertTrue(restarted.load_problems)
        self.assertEqual(len(self.sim.staff_alerts), alerts + 1)
        self.assertEqual(restarted.append("AFTER_RESTART").seq, 4)
        # The new record starts on a line of its own and survives the next restart.
        again = EventLog(SimulationClock(), self.sim, self.config, path=self.path)
        self.assertEqual([r.kind for r in again.records],
                         ["TEST", "TEST", "TEST", "AFTER_RESTART"])

    def test_n_sec_04_an_unreadable_stored_record_is_reported_not_fatal(self):
        self.fill(3)
        lines = self.path.read_text(encoding="utf-8").splitlines()
        altered = json.loads(lines[1])
        altered["extra"] = "inserted by hand"
        lines[1] = json.dumps(altered)
        self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.assertTrue(any("not a readable record" in p for p in self.log.verify()))
        restarted = EventLog(SimulationClock(), self.sim, self.config, path=self.path)
        self.assertEqual(len(restarted), 2)
        self.assertTrue(restarted.load_problems)
        self.assertTrue(restarted.verify())


class TestAdapters(EventLogTestCase):

    def test_f_em_05_a_safety_record_keeps_kind_cab_and_time(self):
        self.clock.advance(12.0)
        self.log.record(SafetyRecord(self.clock.now, "CONDITION_LATCHED", 3, "door fault"))
        rec = self.log.records[-1]
        self.assertEqual((rec.kind, rec.cab_id, rec.source), ("CONDITION_LATCHED", 3, "safety"))
        self.assertEqual(rec.time, 12.0)
        self.assertTrue(rec.stamp)

    def test_f_em_05_system_scope_has_no_cab(self):
        self.log.sink("conditions")(SafetyRecord(0.0, "FIRE_ALARM", None, "active"))
        self.assertIsNone(self.log.records[-1].cab_id)
        self.assertEqual(self.log.records[-1].source, "conditions")

    def test_on_event_adapter_for_cab_and_dispatcher(self):
        self.log.on_event("dispatcher")("REQUEST_ACCEPTED", "UP at 7")
        self.log.on_event("cab", cab_id=2)("FLOOR_STOP_REGISTERED", "cab 2: 12")
        self.assertEqual([(r.source, r.cab_id) for r in self.log.records],
                         [("dispatcher", None), ("cab", 2)])

    def test_f_acc_11_card_check_stores_only_id_cab_result_time(self):
        check = CheckRecord("R-1001", 2, CheckResult.ACCEPTED, datetime(2026, 11, 17, 9, 0))
        rec = self.log.record_access_check(check)
        self.assertEqual(rec.cab_id, 2)
        self.assertIn("R-1001", rec.detail)
        self.assertEqual(rec.kind, "CARD_CHECK")


if __name__ == "__main__":
    unittest.main()
