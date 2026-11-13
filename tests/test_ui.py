"""Tests for the trace replay viewer (stage 10, D-8).

The viewer itself is a static page with no logic of its own; what can go
wrong is upstream of it: a scenario that stops working, a trace the page
cannot read, or an EC module that starts depending on the UI. Each of
those is checked here.

The scenarios double as end-to-end tests of the wired EC modules: if a
change to ``cab.py``, ``dispatcher.py``, ``safety.py`` or ``access.py``
breaks the passenger journey, these tests fail before the demo does.
"""

import json
import pathlib
import re
import unittest

from ec.signals import Direction, DoorState
from ui.build_replay import PLACEHOLDER, TEMPLATE, build, render
from ui.scenarios import BY_KEY, SCENARIOS
from ui.trace_export import DROPPED, export, to_json

ROOT = pathlib.Path(__file__).resolve().parent.parent


class ScenarioOutcomeTest(unittest.TestCase):
    """Each scenario ends in the state its captions claim."""

    def test_journey_delivers_the_resident_to_12(self):
        system = BY_KEY["journey"].build()
        cab = system.cabs[1]
        self.assertEqual(cab.floor, 12)
        self.assertTrue(cab.idle)
        self.assertIs(system.sim.status(1).door_state, DoorState.CLOSED)
        self.assertEqual(system.dispatcher.active_requests(), [])
        served = [e for e in system.recorder.entries
                  if e.name == "on_stopped" and e.args[0] == 1]
        self.assertEqual([e.args[1] for e in served], [7, 12])

    def test_busy_building_serves_every_call(self):
        system = BY_KEY["busy"].build()
        self.assertEqual(system.dispatcher.active_requests(), [])
        for cab_id in (1, 2, 3, 4):
            self.assertTrue(system.cabs[cab_id].idle, f"cab {cab_id}")
            self.assertEqual(system.sim.status(cab_id).load_kg, 0.0)
        # The call at 12 was collected by the cab already travelling down.
        assigned = [e.args for e in system.recorder.entries
                    if e.name == "set_assigned_cab_indicator" and e.args[0] == 12]
        self.assertEqual(assigned[0], (12, Direction.DOWN, 4))

    def test_emergency_reassigns_and_reset_returns_cab_to_service(self):
        system = BY_KEY["emergency"].build()
        indicator = [e.args[2] for e in system.recorder.entries
                     if e.name == "set_assigned_cab_indicator" and e.args[0] == 14
                     and e.args[2] is not None]
        self.assertEqual(indicator, [3, 4])            # F-DSP-14
        availability = [e.args for e in system.recorder.entries
                        if e.direction == "EC" and e.args[0] == 3]
        self.assertEqual(availability, [(3, True), (3, False), (3, True)])
        self.assertTrue(system.cabs[3].view().in_service)
        self.assertEqual(system.cabs[3].floor, 10)


class TraceExportTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.traces = build()

    def test_every_scenario_is_exported_with_captions(self):
        self.assertEqual([t["key"] for t in self.traces], [s.key for s in SCENARIOS])
        for trace in self.traces:
            captions = [e for e in trace["entries"] if e["dir"] == "NOTE"]
            self.assertGreaterEqual(len(captions), 5, trace["key"])

    def test_trace_is_plain_json_in_time_order(self):
        for trace in self.traces:
            json.loads(json.dumps(trace))
            times = [e["t"] for e in trace["entries"]]
            self.assertEqual(times, sorted(times), trace["key"])
            self.assertLessEqual(times[-1], trace["duration"])
            self.assertFalse({e["name"] for e in trace["entries"]} & DROPPED)
            self.assertEqual({e["dir"] for e in trace["entries"]} - {"IN", "OUT", "NOTE", "EC"},
                             set())

    def test_enums_are_exported_as_their_values(self):
        trace = self.traces[0]
        press = next(e for e in trace["entries"] if e["name"] == "on_elevator_request_button")
        self.assertEqual(press["args"][:3], [7, "UP", True])

    def test_builds_are_reproducible(self):
        """Rule 1 (simulated clock): same scenarios, byte-identical output."""
        self.assertEqual(to_json(self.traces), to_json(build()))


class ViewerPageTest(unittest.TestCase):

    def test_template_keeps_its_placeholder(self):
        self.assertIn(PLACEHOLDER, TEMPLATE.read_text(encoding="utf-8"))

    def test_rendered_page_embeds_the_traces(self):
        page = render(build(["journey"]))
        self.assertNotIn(PLACEHOLDER, page)
        self.assertIn('"key":"journey"', page)

    def test_embedded_json_cannot_close_the_script_element(self):
        system = BY_KEY["journey"].build()
        system.note("</script><b>caption</b>")
        text = to_json([export(system, BY_KEY["journey"])])
        self.assertNotIn("</script>", text)
        self.assertIn("</script><b>caption</b>", json.loads(text)[0]["entries"][-1]["args"][0])

    def test_page_loads_nothing_from_the_network(self):
        template = TEMPLATE.read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"""(src|href)\s*=\s*["']https?:""", template))


class ArchitectureTest(unittest.TestCase):

    def test_no_ec_module_imports_the_ui(self):
        """The UI depends on the EC, never the other way round (N-CON-08)."""
        offences = []
        for path in sorted((ROOT / "ec").glob("*.py")):
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if re.match(r"\s*(from\s+ui[\s.]|import\s+ui\b)", line):
                    offences.append(f"{path.name}:{number}")
        self.assertEqual(offences, [])

    def test_ui_uses_no_real_clock(self):
        for path in sorted((ROOT / "ui").glob("*.py")):
            source = path.read_text(encoding="utf-8")
            for call in ("time.time(", "time.sleep(", "datetime.now(", "time.monotonic("):
                self.assertNotIn(call, source, path.name)


if __name__ == "__main__":
    unittest.main()
