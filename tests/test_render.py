"""Tests for the read-only text view."""

import unittest

from ec.clock import SimulationClock
from ec.config import Config
from ec.render import render, render_line
from ec.signals import Direction, DoorState, FaultKind, SignalName
from ec.simulator import DOOR_OPEN_TIME, EquipmentSimulator


class RenderTestCase(unittest.TestCase):

    def setUp(self):
        self.clock = SimulationClock()
        self.config = Config()
        self.sim = EquipmentSimulator(self.clock, self.config, heartbeat=False)

    def grid_row(self, text, label):
        """The grid line whose floor label is ``label``."""
        for line in text.splitlines():
            if line.startswith(label.rjust(5) + " |"):
                return line
        return None


class TestRender(RenderTestCase):

    def test_output_is_pure_ascii(self):
        """The Windows console mangles non-ASCII under its default code page."""
        text = render(self.sim)
        self.assertTrue(all(ord(c) < 128 for c in text))

    def test_header_shows_the_simulated_time(self):
        self.clock.advance(12.5)
        self.assertIn("t=    12.5s", render(self.sim))

    def test_one_column_per_cab(self):
        header = render(self.sim).splitlines()[1]
        for cab_id in self.config.ALL_CAB_IDS:
            self.assertIn(f"Cab{cab_id}", header)

    def test_full_view_has_one_row_per_floor(self):
        text = render(self.sim)
        rows = [line for line in text.splitlines() if line[:5].strip()
                and "|" in line and not line.startswith("Floor")]
        floor_rows = [r for r in rows if r.split("|")[0].strip().lstrip("B").isdigit()
                      or r.split("|")[0].strip() == "B1"]
        self.assertEqual(len(floor_rows), self.config.FLOORS_COUNT)

    def test_all_cabs_start_on_the_b1_row(self):
        row = self.grid_row(render(self.sim), "B1")
        self.assertIsNotNone(row)
        self.assertEqual(row.count("[#]"), self.config.ELEVATORS_COUNT)

    def test_marker_follows_the_cab(self):
        self.sim.move_up(1)
        self.clock.advance(6.0)                      # cab 1 is on floor 3
        text = render(self.sim)
        self.assertIn("[#]^", self.grid_row(text, "3"))
        self.assertNotIn("[#]^", self.grid_row(text, "B1"))

    def test_direction_arrow_is_shown(self):
        sim = EquipmentSimulator(
            self.clock, self.config, start_floors={1: 10}, heartbeat=False
        )
        sim.move_down(1)
        self.clock.advance(2.0)
        self.assertIn("v", self.grid_row(render(sim), "9"))

    def test_stopped_cab_shows_a_dash(self):
        self.assertIn("[#]-", self.grid_row(render(self.sim), "B1"))

    def test_open_doors_change_the_marker(self):
        self.sim.open_doors(1)
        self.clock.advance(DOOR_OPEN_TIME + 0.1)
        self.assertIn("[ ]-", self.grid_row(render(self.sim), "B1"))

    def test_fault_overrides_the_marker(self):
        self.sim.inject_fault(2, FaultKind.DOOR_FAULT, "stuck")
        self.assertIn("[!]", self.grid_row(render(self.sim), "B1"))

    def test_invalid_position_removes_the_cab_from_the_grid(self):
        self.sim.set_signal_valid(1, SignalName.FLOOR_POSITION, False)
        row = self.grid_row(render(self.sim), "B1")
        self.assertEqual(row.count("[#]"), self.config.ELEVATORS_COUNT - 1)

    def test_footer_reports_motion_door_zone_load_and_fault(self):
        self.sim.set_load(1, 640.0)
        self.sim.inject_fault(3, FaultKind.EMERGENCY_STOP, "")
        text = render(self.sim)
        self.assertIn("Motion", text)
        self.assertIn("STOP", text)
        self.assertIn("CLSD", text)
        self.assertIn("640", text)
        self.assertIn("EMERG", text)

    def test_doorway_obstruction_is_visible(self):
        self.sim.set_doorway(4, True)
        self.assertIn("OBST", render(self.sim))

    def test_invalid_load_shows_not_available(self):
        self.sim.set_signal_valid(5, SignalName.LOAD, False)
        self.assertIn("n/a", render(self.sim))

    def test_datetime_can_be_shown(self):
        self.assertIn("05:30", render(self.sim, show_datetime=True))
        self.assertNotIn("05:30", render(self.sim, show_datetime=False))


class TestCompactView(RenderTestCase):

    def test_compact_view_is_much_shorter(self):
        full = len(render(self.sim).splitlines())
        compact = len(render(self.sim, compact=True).splitlines())
        self.assertLess(compact, full)

    def test_compact_view_keeps_occupied_floors(self):
        sim = EquipmentSimulator(
            self.clock, self.config,
            start_floors={1: 0, 2: 7, 3: 7, 4: 18, 5: 24}, heartbeat=False
        )
        text = render(sim, compact=True)
        self.assertIsNotNone(self.grid_row(text, "7"))
        self.assertIsNotNone(self.grid_row(text, "18"))
        self.assertIsNotNone(self.grid_row(text, "24"))
        self.assertIsNotNone(self.grid_row(text, "B1"))

    def test_compact_view_marks_skipped_floors(self):
        self.assertIn("...", render(self.sim, compact=True))


class TestRenderLine(RenderTestCase):

    def test_line_contains_every_cab(self):
        line = render_line(self.sim)
        for cab_id in self.config.ALL_CAB_IDS:
            self.assertIn(f"{cab_id}:", line)

    def test_line_is_a_single_line(self):
        self.assertNotIn("\n", render_line(self.sim))

    def test_line_shows_floor_and_door_state(self):
        self.sim.move_up(1)
        self.clock.advance(4.0)
        self.assertIn("1:2^ CLSD", render_line(self.sim))

    def test_line_marks_a_faulted_cab(self):
        self.sim.inject_fault(1, FaultKind.EQUIPMENT_FAULT, "")
        self.assertIn("!", render_line(self.sim))

    def test_line_is_pure_ascii(self):
        self.assertTrue(all(ord(c) < 128 for c in render_line(self.sim)))


class TestRenderIsReadOnly(RenderTestCase):
    """The view must never change the system it describes."""

    def test_rendering_does_not_advance_the_clock(self):
        self.clock.advance(5.0)
        render(self.sim)
        render_line(self.sim)
        self.assertEqual(self.clock.now, 5.0)

    def test_rendering_issues_no_commands(self):
        before = dict(self.sim.displays), dict(self.sim.lamps)
        render(self.sim)
        self.assertEqual((self.sim.displays, self.sim.lamps), before)

    def test_rendering_does_not_change_cab_state(self):
        before = [self.sim.status(c) for c in self.config.ALL_CAB_IDS]
        render(self.sim)
        after = [self.sim.status(c) for c in self.config.ALL_CAB_IDS]
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
