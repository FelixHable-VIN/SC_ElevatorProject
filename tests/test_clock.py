"""Tests for the simulated clock."""

import unittest
from datetime import datetime

from ec.clock import PRIORITY_NORMAL, PRIORITY_SAFETY, SimulationClock


class TestSimulationClock(unittest.TestCase):

    def setUp(self):
        self.clock = SimulationClock()
        self.log = []

    def test_starts_at_zero(self):
        self.assertEqual(self.clock.now, 0.0)

    def test_event_runs_at_its_due_time(self):
        self.clock.at(5.0, lambda: self.log.append(self.clock.now))
        self.clock.advance(4.9)
        self.assertEqual(self.log, [])
        self.clock.advance(0.2)
        self.assertEqual(self.log, [5.0])

    def test_clock_lands_exactly_on_target(self):
        self.clock.advance(7.5)
        self.assertEqual(self.clock.now, 7.5)

    def test_events_run_in_time_order(self):
        self.clock.at(3.0, lambda: self.log.append("c"))
        self.clock.at(1.0, lambda: self.log.append("a"))
        self.clock.at(2.0, lambda: self.log.append("b"))
        self.clock.advance(10.0)
        self.assertEqual(self.log, ["a", "b", "c"])

    def test_priority_decides_same_instant_order(self):
        """N-PERF-02: safety conditions are processed before passenger input."""
        self.clock.at(1.0, lambda: self.log.append("passenger"),
                      priority=PRIORITY_NORMAL)
        self.clock.at(1.0, lambda: self.log.append("safety"),
                      priority=PRIORITY_SAFETY)
        self.clock.advance(2.0)
        self.assertEqual(self.log, ["safety", "passenger"])

    def test_same_priority_keeps_insertion_order(self):
        for name in "abcde":
            self.clock.at(1.0, lambda n=name: self.log.append(n))
        self.clock.advance(2.0)
        self.assertEqual(self.log, list("abcde"))

    def test_callback_may_schedule_further_events(self):
        def step(n):
            self.log.append(n)
            if n < 3:
                self.clock.at(1.0, lambda: step(n + 1))

        self.clock.at(1.0, lambda: step(1))
        self.clock.advance(10.0)
        self.assertEqual(self.log, [1, 2, 3])

    def test_cancel_prevents_execution(self):
        handle = self.clock.at(1.0, lambda: self.log.append("x"))
        handle.cancel()
        self.clock.advance(5.0)
        self.assertEqual(self.log, [])

    def test_every_repeats_until_cancelled(self):
        handle = self.clock.every(1.0, lambda: self.log.append(self.clock.now))
        self.clock.advance(3.5)
        self.assertEqual(self.log, [1.0, 2.0, 3.0])
        handle.cancel()
        self.clock.advance(5.0)
        self.assertEqual(self.log, [1.0, 2.0, 3.0])

    def test_wall_clock_mapping(self):
        clock = SimulationClock(start=datetime(2026, 3, 2, 5, 55, 0))  # Monday
        clock.advance(10 * 60)
        self.assertEqual(clock.now_datetime(), datetime(2026, 3, 2, 6, 5, 0))

    def test_one_simulated_hour_is_instant(self):
        """A 60-minute run (Table 3.7) must not take 60 real minutes."""
        self.clock.every(1.0, lambda: None)
        executed = self.clock.advance(3600.0)
        self.assertEqual(executed, 3600)
        self.assertEqual(self.clock.now, 3600.0)

    def test_cannot_run_backwards(self):
        self.clock.advance(5.0)
        with self.assertRaises(ValueError):
            self.clock.advance(-1.0)

    def test_two_identical_runs_produce_identical_traces(self):
        def run():
            clock = SimulationClock()
            trace = []
            clock.at(2.0, lambda: trace.append((clock.now, "b")))
            clock.at(2.0, lambda: trace.append((clock.now, "a")),
                     priority=PRIORITY_SAFETY)
            clock.at(1.0, lambda: trace.append((clock.now, "c")))
            clock.advance(5.0)
            return trace

        self.assertEqual(run(), run())


if __name__ == "__main__":
    unittest.main()
