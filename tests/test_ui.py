"""Tests for the trace replay viewer (stage 10, D-8).

The viewer itself is a static page with no logic of its own; what can go
wrong is upstream of it: a scenario that stops working, a trace the page
cannot read, or an EC module that starts depending on the UI. Each of
those is checked here.

The scenarios double as end-to-end tests of the wired EC modules: if a
change to ``cab.py``, ``dispatcher.py``, ``safety.py`` or ``access.py``
breaks the passenger journey, these tests fail before the demo does.
"""

import contextlib
import http.client
import io
import json
import pathlib
import re
import threading
import unittest
from http.server import ThreadingHTTPServer

from ec.signals import Direction, DoorState, OperatingMode
from ui.build_replay import LIVE_PLACEHOLDER, PLACEHOLDER, TEMPLATE, build, render, render_page
from ui.live import ACTIONS, MAX_STEP, Console, InputError, make_handler
from ui.demo_system import UNEVEN_WEAR
from ui.scenarios import BY_KEY, SCENARIOS
from ui.trace_export import DROPPED, export, to_json

ROOT = pathlib.Path(__file__).resolve().parent.parent


def availability(system, cab_id):
    """The safety monitor's in/out-of-service verdicts for one cab, in order."""
    return [e.name for e in system.recorder.entries
            if e.direction == "EC" and e.name in ("CAB_AVAILABLE", "CAB_UNAVAILABLE")
            and e.args[0] == cab_id]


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
        self.assertEqual(availability(system, 3),
                         ["CAB_AVAILABLE", "CAB_UNAVAILABLE", "CAB_AVAILABLE"])
        self.assertTrue(system.cabs[3].view().in_service)
        self.assertEqual(system.cabs[3].floor, 10)

    def test_doors_close_early_reopen_hold_and_nudge(self):
        system = BY_KEY["doors"].build()
        cab = 3
        names = [(e.time, e.name) for e in system.recorder.entries
                 if e.direction == "OUT" and e.args and e.args[0] == cab
                 and e.name in ("open_doors", "close_doors", "close_doors_nudging")]
        sequence = [n for _, n in names]
        # open at 9, early close, reopen, close after Open Door, open at 1, nudge
        self.assertEqual(sequence, ["open_doors", "close_doors", "open_doors", "close_doors",
                                    "open_doors", "close_doors_nudging"])
        fully_open = next(e.time for e in system.recorder.entries
                          if e.name == "on_doors_fully_open" and e.args[0] == cab)
        self.assertAlmostEqual(names[1][0] - fully_open, system.config.DOOR_MINIMUM_OPEN_TIME,
                               places=1)                                     # F-DR-05
        self.assertIn("DOOR_OBSTRUCTION", system.log_kinds(cab))            # F-DR-07
        self.assertNotIn("DOOR_FAULT", system.log_kinds(cab))
        self.assertIs(system.door(cab), DoorState.CLOSED)

    def test_access_unlocks_only_the_card_floors_for_a_while(self):
        system = BY_KEY["access"].build()
        registered = [e.args[1] for e in system.recorder.entries
                      if e.name == "FLOOR_STOP_REGISTERED"]
        self.assertEqual(registered, ["cab 1: floor 12", "cab 1: floor B1"])
        checks = [e.args[1] for e in system.recorder.entries if e.name == "CARD_CHECK"]
        self.assertEqual(len(checks), 2)
        self.assertIn("UNKNOWN", checks[0])
        self.assertIn("ACCEPTED", checks[1])
        self.assertIn("NUISANCE_CALLS_CANCELLED", system.log_kinds(1))   # F-CAB-09

    def test_overload_holds_the_doors_until_it_clears(self):
        system = BY_KEY["overload"].build()
        kinds = system.log_kinds(2)
        self.assertLess(kinds.index("OVERLOAD"), kinds.index("OVERLOAD_CLEARED"))
        cleared = system.ec.log.find("OVERLOAD_CLEARED", 2)[0].time
        overloaded = system.ec.log.find("OVERLOAD", 2)[0].time
        moves = [e.time for e in system.recorder.entries
                 if e.name in ("close_doors", "move_down", "move_up") and e.args[0] == 2]
        self.assertFalse([t for t in moves if overloaded <= t < cleared])  # F-OVL-02
        self.assertEqual(system.cabs[2].floor, 1)

    def test_fault_alarm_and_reset(self):
        system = BY_KEY["alarm"].build()
        bell = [e.args for e in system.recorder.entries if e.name == "set_alarm_bell"]
        self.assertEqual(bell, [(4, True), (4, False)])                   # F-CAB-27
        self.assertTrue(any("PRESS ALARM" in e.args[1] for e in system.recorder.entries
                            if e.name == "set_cab_message"))              # F-ALM-03
        self.assertEqual(availability(system, 4)[-2:], ["CAB_UNAVAILABLE", "CAB_AVAILABLE"])
        self.assertEqual(system.cabs[4].floor, 1)

    def test_hold_takes_no_calls_and_returns_to_auto(self):
        system = BY_KEY["hold"].build()
        modes = [e.args[1] for e in system.recorder.entries if e.name == "STAFF_MODE"]
        self.assertEqual(modes, ["cab 2: HOLD accepted", "cab 2: AUTO accepted"])
        self.assertEqual(system.ec.log.find("REQUEST_ASSIGNED")[0].detail, "UP at 6 to cab 1")
        self.assertEqual(system.ec.log.find("REQUEST_ASSIGNED")[-1].detail, "UP at 2 to cab 2")
        self.assertIs(system.cabs[2].mode, OperatingMode.AUTO)

    def test_service_reassigns_and_recalls_to_next_floor(self):
        system = BY_KEY["service"].build()
        self.assertIn("REQUEST_REASSIGNMENT", system.log_kinds())
        self.assertEqual(system.ec.log.find("REQUEST_SERVED")[0].detail[:20], "UP at 16 served by c")
        self.assertNotIn("cab 3", system.ec.log.find("REQUEST_SERVED")[0].detail)
        self.assertEqual(system.cabs[3].floor, 12)
        self.assertIs(system.cabs[3].mode, OperatingMode.AUTO)

    def test_fire_recalls_healthy_cabs_and_blocks_the_faulted_one(self):
        system = BY_KEY["fire"].build()
        arrived = {r.cab_id for r in system.ec.log.find("FIRE_RECALL_ARRIVED")}
        self.assertEqual(arrived, {1, 2, 3, 5})                            # F-FIR-03
        self.assertEqual([r.cab_id for r in system.ec.log.find("FIRE_RECALL_BLOCKED")], [4])
        self.assertIn("REQUEST_REJECTED", system.log_kinds())             # F-FIR-01
        self.assertIn("FIRE_RESET", system.log_kinds())                   # F-FIR-08
        self.assertEqual(system.ec.log.find("REQUEST_ASSIGNED")[-1].detail, "DOWN at 18 to cab 4")

    def test_turn_off_parks_and_turn_on_restores_nothing(self):
        system = BY_KEY["onoff"].build()
        kinds = system.log_kinds()
        self.assertEqual(kinds.count("SYSTEM_ON"), 2)
        self.assertEqual(kinds.count("SYSTEM_OFF"), 1)
        self.assertIn("REQUEST_REJECTED", kinds)                          # while OFF
        self.assertIn("FLOOR_STOP_REJECTED", kinds)                       # F-SYS-04
        self.assertEqual(system.cabs[3].floor, 16)                        # parked at its stop
        self.assertEqual(system.dispatcher.active_requests(), [])         # F-SYS-07

    def test_power_loss_holds_cabs_and_is_declared_a_gap(self):
        system = BY_KEY["power"].build()
        self.assertEqual({r.detail for r in system.ec.log.find("POWER")},
                         {"MAIN_POWER_LOST", "BACKUP_POWER_ON", "MAIN_POWER_RESTORED"})
        self.assertIn("SERVICE_UNAVAILABLE", system.log_kinds())
        # question 43: on restore the waiting call goes to cab 3 at 15, the
        # nearest, not to cab 1, the first cab told that power is back
        self.assertEqual(system.ec.log.find("REQUEST_ASSIGNED")[-1].detail, "UP at 16 to cab 3")
        captions = " ".join(e.args[0] + e.args[1] for e in system.recorder.entries
                            if e.direction == "NOTE")
        self.assertIn("declared gap", captions)
        self.assertEqual(system.dispatcher.active_requests(), [])

    def test_f_dsp_32_wear_scenario_sends_the_less_worn_cab(self):
        system = BY_KEY["wear"].build()
        assigned = [e.args for e in system.recorder.entries
                    if e.name == "set_assigned_cab_indicator" and e.args[2] is not None]
        self.assertEqual(assigned[0], (2, Direction.UP, 2))      # cab 1 is nearer
        self.assertEqual(assigned[1], (16, Direction.DOWN, 4))   # tie: cab 4 less worn
        self.assertIn("WEAR_BALANCING_ON", system.log_kinds())

    def test_every_use_case_has_a_scenario(self):
        """UC-01 to UC-16 each appear in some scenario's coverage line."""
        covered = " ".join(s.covers for s in SCENARIOS)
        missing = [f"UC-{n:02d}" for n in range(1, 17) if f"UC-{n:02d}" not in covered]
        self.assertEqual(missing, [])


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

    def test_trace_carries_the_load_limit_the_viewer_must_show(self):
        """The replay has no server, so the limit travels in the header."""
        for trace in self.traces:
            self.assertEqual(trace["max_weight"], 1000.0, trace["key"])
            self.assertEqual(trace["full_load"], 800.0, trace["key"])
            self.assertEqual(trace["person_kg"], 75.0, trace["key"])

    def test_overload_scenario_reports_a_load_above_the_limit(self):
        """The viewer can only draw an overload if the trace shows one."""
        trace = next(t for t in self.traces if t["key"] == "overload")
        loads = [e["args"][1] for e in trace["entries"] if e["name"] == "on_load"]
        self.assertTrue(any(kg > trace["max_weight"] for kg in loads), loads)

    def test_builds_are_reproducible(self):
        """Rule 1 (simulated clock): same scenarios, byte-identical output."""
        self.assertEqual(to_json(self.traces), to_json(build()))


class ViewerPageTest(unittest.TestCase):

    def test_template_keeps_its_placeholders(self):
        template = TEMPLATE.read_text(encoding="utf-8")
        self.assertIn(PLACEHOLDER, template)
        self.assertIn(LIVE_PLACEHOLDER, template)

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

    def test_viewer_shows_riders_and_the_load_limit_on_every_cab(self):
        """Demo feedback: a cab must say how many people are in it and how
        heavy it is against MAXIMUM WEIGHT, so it does not read as a
        personal cab."""
        template = TEMPLATE.read_text(encoding="utf-8")
        self.assertIn("function loadPicture(", template)
        self.assertIn("trace.max_weight", template)
        self.assertIn("MAXIMUM WEIGHT", template)
        # Both cab cards — the simple one and the advanced/replay one —
        # draw the bar; the third match is the function itself.
        self.assertEqual(template.count("loadPicture(c,"), 3)
        self.assertEqual(template.count(".bar}"), 2)

    def test_page_loads_nothing_from_the_network(self):
        template = TEMPLATE.read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"""(src|href)\s*=\s*["']https?:""", template))


class LiveConsoleTest(unittest.TestCase):
    """``ui.live``: inputs in order, simulated time only, nothing unchecked."""

    def setUp(self):
        self.console = Console()
        state = self.console.state()
        self.session, self.next = state["session"], state["next"]

    def step(self, dt=0.0, *actions):
        reply = self.console.step({"session": self.session, "since": self.next,
                                   "dt": dt, "actions": list(actions)})
        self.next = reply["next"]
        return reply

    def run_for(self, seconds, dt=0.25):
        for _ in range(int(seconds / dt)):
            self.step(dt)

    def test_starts_turned_on_with_every_cab_reporting(self):
        status = self.console.state()["status"]
        self.assertTrue(status["on"])
        self.assertEqual(sorted(status["cabs"]), ["1", "2", "3", "4", "5"])

    def test_a_landing_press_is_dispatched_and_served(self):
        reply = self.step(0.0, {"do": "hall", "floor": 9, "dir": "UP", "pressed": True},
                          {"do": "hall", "floor": 9, "dir": "UP", "pressed": False})
        self.assertEqual(reply["errors"], [])
        assigned = [e for e in reply["entries"] if e["name"] == "set_assigned_cab_indicator"]
        self.assertEqual(assigned[0]["args"], [9, "UP", 3])
        self.run_for(12)
        self.assertEqual(self.console.session.system.cabs[3].floor, 9)

    def test_time_passes_only_when_the_page_asks(self):
        before = self.console.session.system.now
        self.step(0.0)
        self.assertEqual(self.console.session.system.now, before)
        self.step(1.5)
        self.assertAlmostEqual(self.console.session.system.now, before + 1.5)

    def test_entries_arrive_once_and_in_order(self):
        self.step(0.0, {"do": "hall", "floor": 3, "dir": "UP"})
        seen = []
        for _ in range(40):
            seen += self.step(0.25)["entries"]
        times = [e["t"] for e in seen]
        self.assertEqual(times, sorted(times))
        full = self.console.state()["trace"]["entries"]
        self.assertEqual(full[-len(seen):], seen)

    def test_unknown_actions_and_bad_arguments_are_refused(self):
        bad = [
            {"do": "exec", "code": "1"},
            {"do": "__init__"},
            {"do": "hall", "floor": 24, "dir": "UP"},          # no UP button at the top
            {"do": "hall", "floor": 0, "dir": "DOWN"},         # nor DOWN at B1
            {"do": "hall", "floor": 99, "dir": "UP"},
            {"do": "hall", "floor": 3, "dir": "NONE"},
            {"do": "floor", "cab": 6, "floor": 3},
            {"do": "floor", "cab": True, "floor": 3},
            {"do": "load", "cab": 1, "kg": -5},
            {"do": "card", "cab": 1, "card": "not hex!"},
            {"do": "fault", "cab": 1, "kind": "PROTOCOL_VIOLATION"},
            {"do": "mode", "cab": 1, "mode": "TURBO"},
            {"do": "fire", "active": "yes"},
            "hall",
        ]
        reply = self.step(0.0, *bad)
        self.assertEqual(len(reply["errors"]), len(bad))
        self.assertFalse([e for e in reply["entries"] if e["dir"] == "IN"])
        with self.assertRaises(InputError):
            self.step(MAX_STEP + 1)

    def test_every_action_is_offered_by_the_page(self):
        template = TEMPLATE.read_text(encoding="utf-8")
        for name in ACTIONS:
            self.assertRegex(template, rf"""["']?do["']?\s*:\s*["']{name}["']""", name)

    def test_a_stale_page_gets_the_whole_building_again(self):
        self.console.reset({})
        reply = self.step(0.0)
        self.assertTrue(reply["stale"])
        self.assertIn("trace", reply)

    def test_start_from_a_scenario(self):
        state = self.console.reset({"scenario": "fire"})
        self.assertIn("Fire evacuation", state["trace"]["title"])
        self.assertTrue(any(e["dir"] == "NOTE" for e in state["trace"]["entries"]))
        with self.assertRaises(InputError):
            self.console.reset({"scenario": "nope"})

    def test_same_inputs_same_building(self):
        """Rule 1: no real clock, so a live session is reproducible."""
        def session():
            console = Console()
            s = console.state()
            sid, n = s["session"], s["next"]
            for i in range(60):
                actions = [{"do": "hall", "floor": 14, "dir": "DOWN"}] if i == 4 else []
                if i == 30:
                    actions = [{"do": "estop", "cab": 4, "active": True}]
                r = console.step({"session": sid, "since": n, "dt": 0.5, "actions": actions})
                n = r["next"]
            return console.state()["trace"]["entries"]
        self.assertEqual(session(), session())

    def test_the_server_answers_only_this_machine(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.console, "<p>page</p>"))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]

            def get(host):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("GET", "/api/state", headers={"Host": host})
                response = conn.getresponse()
                response.read()
                conn.close()
                return response.status
            self.assertEqual(get(f"127.0.0.1:{port}"), 200)
            self.assertEqual(get(f"localhost:{port}"), 200)
            self.assertEqual(get("attacker.example"), 403)    # DNS rebinding
        finally:
            server.shutdown()
            server.server_close()

    def ec_kinds(self, reply):
        return [e["name"] for e in reply["entries"] if e["dir"] == "EC"]

    def test_f_flt_08_building_reset_without_a_fire_says_it_did_nothing(self):
        reply = self.step(0.5, {"do": "reset", "cab": None})
        self.assertIn("STAFF_RESET_NOT_APPLIED", self.ec_kinds(reply))

    def test_f_fir_08_building_reset_after_a_fire_releases_the_override(self):
        self.step(0.0, {"do": "fire", "active": True})
        self.step(3.0, {"do": "fire", "active": False})
        reply = self.step(0.5, {"do": "reset", "cab": None})
        self.assertIn("FIRE_RESET", self.ec_kinds(reply))
        self.assertFalse(self.console.state()["status"]["fire_override"])

    def test_f_flt_06_cab_reset_refuses_while_the_fault_is_active(self):
        self.step(1.0, {"do": "fault", "cab": 2, "kind": "EQUIPMENT_FAULT"})
        reply = self.step(0.5, {"do": "reset", "cab": 2})
        detail = [e["args"][1] for e in reply["entries"] if e["name"] == "STAFF_RESET"][0]
        self.assertIn("cleared: none", detail)
        self.step(1.0, {"do": "repair", "cab": 2})
        reply = self.step(0.5, {"do": "reset", "cab": 2})
        self.assertIn("CAB_AVAILABLE", self.ec_kinds(reply))

    def test_backup_power_is_recorded_and_every_cab_holds(self):
        """F-PWR evacuation is a declared gap (D-7): nothing moves on backup."""
        self.step(0.0, {"do": "hall", "floor": 18, "dir": "DOWN", "pressed": True},
                  {"do": "hall", "floor": 18, "dir": "DOWN", "pressed": False})
        self.step(4.0, {"do": "power", "event": "MAIN_POWER_LOST"})
        self.step(5.0)
        reply = self.step(0.5, {"do": "power", "event": "BACKUP_POWER_ON"})
        self.assertIn("POWER", self.ec_kinds(reply))
        status = self.console.state()["status"]
        self.assertTrue(status["backup_power"])
        floors = {c: s["floor"] for c, s in status["cabs"].items()}
        for _ in range(6):
            reply = self.step(5.0)
        self.assertFalse([e for e in reply["entries"] if e["name"] in ("move_up", "move_down")])
        self.assertEqual(floors, {c: s["floor"] for c, s in
                                  self.console.state()["status"]["cabs"].items()})

    def test_the_page_explains_resets_and_orders_the_power_buttons(self):
        template = TEMPLATE.read_text(encoding="utf-8")
        for needle in ('id="pwBackup"', "STAFF_RESET_NOT_APPLIED", "BACKUP_POWER_ON", "function replyText"):
            self.assertIn(needle, template)

    def test_live_page_is_the_viewer_in_live_mode(self):
        page = render_page([], live=True)
        self.assertIn("const LIVE = true;", page)
        self.assertIn("const LIVE = false;", render(build(["journey"])))


class SimpleConsoleTest(unittest.TestCase):
    """The simple live view: people who ride by themselves, one-click repairs."""

    def setUp(self):
        self.console = Console()
        state = self.console.state()
        self.session, self.next = state["session"], state["next"]

    def step(self, dt=0.0, *actions):
        reply = self.console.step({"session": self.session, "since": self.next,
                                   "dt": dt, "actions": list(actions)})
        self.next = reply["next"]
        return reply

    def status(self):
        return self.console.state()["status"]

    def run_until(self, condition, limit=180.0):
        waited = 0.0
        while not condition():
            self.assertLess(waited, limit, "condition not met")
            self.step(1.0)
            waited += 1.0

    def person(self, index=0):
        return self.status()["people"][index]

    def test_uc_01_a_resident_rides_from_7_to_12_by_themselves(self):
        reply = self.step(0.0, {"do": "ride", "from": 7, "to": 12, "card": True})
        self.assertEqual(reply["errors"], [])
        self.assertEqual(self.person()["state"], "waiting")
        self.run_until(lambda: self.person()["state"] == "done")
        self.assertTrue(self.person()["ok"], self.person()["text"])
        self.assertIn("Arrived at floor 12", self.person()["text"])
        self.assertTrue(any(e["name"] == "CARD_CHECK" for e in self.console.state()["trace"]["entries"]))

    def test_one_cab_carries_several_residents_at_once(self):
        """Demo feedback: the cabs are not personal. Three residents on
        three floors, all going up, are served by one cab, and the status
        reports the headcount inside it while they ride."""
        self.step(0.0, {"do": "ride", "from": 2, "to": 20, "card": True})
        self.step(0.0, {"do": "ride", "from": 4, "to": 21, "card": True})
        self.step(0.0, {"do": "ride", "from": 6, "to": 22, "card": True})
        most = 0
        shared = set()
        def done():
            nonlocal most
            riders = {int(c): v["riders"] for c, v in self.status()["cabs"].items()}
            for cab_id, n in riders.items():
                if n > most:
                    most = n
                if n >= 2:
                    shared.add(cab_id)
            return all(p["state"] == "done" for p in self.status()["people"])
        self.run_until(done, limit=400.0)
        people = self.status()["people"]
        self.assertTrue(all(p["ok"] for p in people), [p["text"] for p in people])
        self.assertGreaterEqual(most, 2, "no cab ever held two residents at once")
        self.assertLess(len({p["cab"] for p in people}), len(people),
                        "every resident got a cab of their own")
        self.assertTrue(shared)

    def test_riders_are_counted_not_estimated_from_the_weight(self):
        """The count comes from the passenger simulation. The EC itself only
        ever sees kilograms (F-CAB-16, F-OVL-01)."""
        self.step(0.0, {"do": "ride", "from": 7, "to": 12, "card": True})
        self.run_until(lambda: self.person()["state"] == "riding", limit=120.0)
        cab_id = self.person()["cab"]
        cab = self.status()["cabs"][str(cab_id)]
        self.assertEqual(cab["riders"], 1)
        self.assertAlmostEqual(cab["load"], 75.0, places=1)
        self.assertEqual(sum(c["riders"] for c in self.status()["cabs"].values()), 1)

    def test_furniture_is_not_counted_as_a_rider(self):
        self.step(0.0, {"do": "move", "from": 3, "to": 9})
        self.step(2.0)
        self.assertEqual(sum(c["riders"] for c in self.status()["cabs"].values()), 0)

    def test_uc_01_a_visitor_without_a_card_is_refused_a_private_floor(self):
        self.step(0.0, {"do": "ride", "from": 3, "to": 15, "card": False})
        self.run_until(lambda: self.person()["state"] == "done")
        self.assertFalse(self.person()["ok"])
        self.assertIn("refused", self.person()["text"])
        self.assertNotIn(15, self.console.session.system.cabs[self.person()["cab"]].pending)

    def test_uc_01_a_ride_to_the_lobby_needs_no_card(self):
        self.step(0.0, {"do": "ride", "from": 20, "to": 0, "card": False})
        self.run_until(lambda: self.person()["state"] == "done")
        self.assertTrue(self.person()["ok"], self.person()["text"])

    def test_a_ride_between_the_same_floor_is_refused(self):
        reply = self.step(0.0, {"do": "ride", "from": 4, "to": 4})
        self.assertEqual(len(reply["errors"]), 1)
        self.assertEqual(self.status()["people"], [])

    def test_f_flt_06_fix_returns_a_broken_cab_to_service(self):
        self.step(0.0, {"do": "fault", "cab": 2, "kind": "EQUIPMENT_FAULT"})
        self.step(1.0)
        self.assertFalse(self.status()["cabs"]["2"]["available"])
        self.step(0.0, {"do": "fix", "cab": 2})
        self.run_until(lambda: self.status()["cabs"]["2"]["available"], limit=10)
        self.assertIsNone(self.status()["cabs"]["2"]["fault"])

    def test_f_flt_06_fix_releases_an_emergency_stop_and_resets_it(self):
        self.step(0.0, {"do": "estop", "cab": 4, "active": True})
        self.step(1.0)
        self.assertFalse(self.status()["cabs"]["4"]["available"])
        self.step(0.0, {"do": "fix", "cab": 4})
        self.run_until(lambda: self.status()["cabs"]["4"]["available"], limit=10)
        self.assertFalse(self.status()["cabs"]["4"]["estop"])

    def test_f_fir_08_fire_over_clears_the_alarm_and_resets_the_building(self):
        self.step(0.0, {"do": "fire", "active": True})
        self.step(2.0)
        self.assertTrue(self.status()["fire_alarm"])
        self.step(0.0, {"do": "fire_over"})
        self.run_until(lambda: not self.status()["fire_override"], limit=10)
        self.assertFalse(self.status()["fire_alarm"])

    def test_uc_04_furniture_moves_in_the_goods_cab_in_hold(self):
        reply = self.step(0.0, {"do": "move", "from": 9, "to": 17})
        self.assertEqual(reply["errors"], [])
        system = self.console.session.system
        self.step(1.0)
        self.assertIs(system.cabs[5].mode, OperatingMode.HOLD)
        self.assertEqual(self.person()["kind"], "goods")
        self.run_until(lambda: self.person()["state"] == "done")
        self.assertTrue(self.person()["ok"], self.person()["text"])
        self.assertEqual(system.cabs[5].floor, 17)
        self.assertIs(system.cabs[5].mode, OperatingMode.AUTO)
        self.assertEqual(self.status()["cabs"]["5"]["load"], 0.0)

    def test_dec_02_the_goods_cab_never_takes_a_landing_call(self):
        self.step(0.0, {"do": "ride", "from": 0, "to": 6})      # cab 5 waits at B1
        self.run_until(lambda: self.person()["state"] == "done")
        self.assertNotEqual(self.person()["cab"], 5)

    def test_one_furniture_move_at_a_time(self):
        self.step(0.0, {"do": "move", "from": 2, "to": 3})
        reply = self.step(0.0, {"do": "move", "from": 4, "to": 5})
        self.assertEqual(len(reply["errors"]), 1)

    def test_f_flt_02_a_jammed_door_stays_out_of_service_until_fixed(self):
        self.step(0.0, {"do": "fault", "cab": 3, "kind": "DOOR_FAULT"})
        for _ in range(6):
            self.step(5.0)
        self.assertFalse(self.status()["cabs"]["3"]["available"])
        self.step(0.0, {"do": "fix", "cab": 3})
        self.run_until(lambda: self.status()["cabs"]["3"]["available"], limit=10)

    def test_fix_turns_a_key_left_in_hold_back_to_auto(self):
        self.step(0.0, {"do": "mode", "cab": 2, "mode": "HOLD"})
        self.step(2.0)
        self.step(0.0, {"do": "fix", "cab": 2})
        self.step(2.0)
        self.assertIs(self.console.session.system.cabs[2].mode, OperatingMode.AUTO)

    def test_blocking_and_clearing_the_doorway_never_strands_a_cab(self):
        """Reported from the GUI; not reproducible, kept as a guard."""
        self.step(0.0, {"do": "hall", "floor": 1, "dir": "UP", "pressed": True},
                  {"do": "hall", "floor": 1, "dir": "UP", "pressed": False})
        blocked = False
        for _ in range(40):
            blocked = not blocked
            self.step(0.25, {"do": "doorway", "cab": 1, "obstructed": blocked})
        self.step(0.0, {"do": "doorway", "cab": 1, "obstructed": False})
        for _ in range(12):
            self.step(5.0)
        self.assertTrue(self.status()["cabs"]["1"]["available"])
        self.assertEqual(self.status()["cabs"]["1"]["door"], "CLOSED")

    def test_an_internal_error_is_answered_not_dropped(self):
        def broken(session, action):
            raise RuntimeError("boom")
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.console, "<p>page</p>"))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        ACTIONS["broken"] = broken
        try:
            conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
            body = json.dumps({"session": self.session, "since": self.next, "dt": 0,
                               "actions": [{"do": "broken"}]})
            with contextlib.redirect_stderr(io.StringIO()):
                conn.request("POST", "/api/step", body, {"Content-Type": "application/json"})
                response = conn.getresponse()
                reply = json.loads(response.read())
            conn.close()
            self.assertEqual(response.status, 500)
            self.assertTrue(reply["internal"])
            self.assertIn("RuntimeError", reply["error"])
        finally:
            del ACTIONS["broken"]
            server.shutdown()
            server.server_close()

    def wear_building(self, balancing=True):
        state = self.console.reset({"wear": "uneven", "balancing": balancing})
        self.session, self.next = state["session"], state["next"]
        return state["status"]["wear"]

    def call(self, floor, direction):
        self.step(0.0, {"do": "hall", "floor": floor, "dir": direction, "pressed": True},
                  {"do": "hall", "floor": floor, "dir": direction, "pressed": False})
        return self.status()["wear"]["decisions"][-1]

    def test_n_wear_01_counters_survive_into_the_live_building(self):
        wear = self.wear_building()
        self.assertEqual(wear["floors"], {str(c): n for c, n in UNEVEN_WEAR.items()})
        self.assertGreater(wear["spread"], wear["limit"])
        self.assertFalse(wear["balancing"])           # switches at the first call
        self.step(0.0, {"do": "floor", "cab": 3, "floor": 1, "pressed": True},
                  {"do": "floor", "cab": 3, "floor": 1, "pressed": False})
        self.run_until(lambda: self.status()["cabs"]["3"]["floor"] == 1, limit=90)
        self.assertEqual(self.status()["wear"]["floors"]["3"], UNEVEN_WEAR[3] + 11)

    def test_f_dsp_32_balancing_sends_a_farther_less_worn_cab_and_says_why(self):
        self.wear_building()
        decision = self.call(2, "UP")
        self.assertEqual((decision["cab"], decision["rule"]), (2, "F-DSP-32"))
        self.assertIn("instead of the nearest, elevator 1", decision["text"])
        self.assertTrue(self.status()["wear"]["balancing"])

    def test_f_dsp_04_with_balancing_off_the_nearest_cab_wins(self):
        self.wear_building(balancing=False)
        decision = self.call(2, "UP")
        self.assertEqual((decision["cab"], decision["rule"]), (1, "F-DSP-04"))
        self.assertFalse(self.status()["wear"]["enabled"])

    def test_f_dsp_31_a_tie_goes_to_the_less_worn_cab(self):
        self.wear_building()
        decision = self.call(16, "DOWN")              # cabs 3 and 4, both 4 floors away
        self.assertEqual((decision["cab"], decision["rule"]), (4, "F-DSP-31"))

    def test_q49_a_cab_out_of_service_is_left_out_of_the_balancing_spread(self):
        wear = self.wear_building()
        self.assertEqual(wear["in_service"], [1, 2, 3, 4])
        self.assertEqual(wear["decision_spread"], wear["spread"])
        self.step(0.0, {"do": "fault", "cab": 2, "kind": "EQUIPMENT_FAULT"})
        self.step(1.0)
        wear = self.status()["wear"]
        self.assertEqual(wear["in_service"], [1, 3, 4])
        self.assertLess(wear["decision_spread"], wear["spread"])   # cab 2 is the least worn
        self.assertEqual(wear["decision_max"], UNEVEN_WEAR[1])

    def test_q48_a_new_building_is_too_early_to_balance(self):
        wear = self.status()["wear"]
        self.assertLess(wear["decision_max"], wear["min_floors"])
        self.assertFalse(wear["balancing"])

    def test_a_new_building_starts_a_new_wear_period(self):
        wear = self.status()["wear"]
        self.assertEqual(set(wear["floors"].values()), {0})
        self.assertEqual(wear["preset"], "new")
        with self.assertRaises(InputError):
            self.console.reset({"wear": "worn out"})

    def test_a_passenger_notices_a_fire_and_takes_the_stairs(self):
        self.step(0.0, {"do": "ride", "from": 18, "to": 3})
        self.step(1.0, {"do": "fire", "active": True})
        self.run_until(lambda: self.person()["state"] == "done", limit=300)
        self.assertFalse(self.person()["ok"])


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
