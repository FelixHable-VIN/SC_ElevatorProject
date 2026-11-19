"""Tests for wear balancing — N-WEAR-01 to N-WEAR-04, F-DSP-31 and F-DSP-32.

The requirement is not in the Group 1 SRS; its wording, our IDs and our
interpretation are in ``docs/nfr-wear-balancing.md``. Tests named
``test_decision_qNN_*`` verify item NN of ``docs/open-questions.md``.

Three layers, as in the code:

* :class:`TestWearMeter` — ``ec/wear.py`` counting floors, month ends,
  the six-monthly reset and storage, driven directly.
* :class:`TestSelection` and :class:`TestBalancingMode` — the dispatcher's
  hierarchy, as a pure function and with stub cabs.
* :class:`TestThroughTheController` — the whole EC with the simulator.

No test in this file verifies the monthly and six-monthly limits
themselves (N-WEAR-02, N-WEAR-03): they need weeks of simulated traffic.
N-WEAR-02 rests on a manual 31-day run of ``python3 -m ui.wear_run``;
N-WEAR-03 is unverified. Both are stated in ``docs/nfr-wear-balancing.md``.
"""

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Tuple

from ec.clock import SimulationClock
from ec.config import Config, ConfigurationError
from ec.controller import ElevatorController
from ec.dispatcher import Dispatcher, select_cab
from ec.signals import Direction
from ec.simulator import EquipmentSimulator
from ec.wear import WearMeter, add_months, relative_spread
from tests.test_controller import ControllerTestCase
from tests.test_dispatcher import FULL, StubCab, view

UP, DOWN = Direction.UP, Direction.DOWN
DAY = 86400.0
START = datetime(2026, 1, 15, 8, 0, 0)


def travel(meter, cab_id, floors):
    """Floor reports that add ``floors`` to a cab that has not moved yet."""
    meter.on_floor_reached(cab_id, 1)          # first report: position only
    here = 1
    while floors > 0:
        step = min(floors, 20)
        here = here + step if here == 1 else here - step
        meter.on_floor_reached(cab_id, here)
        floors -= step


# ======================================================================
# ec/wear.py
# ======================================================================

class TestWearMeter(unittest.TestCase):

    def setUp(self):
        self.clock = SimulationClock(START)
        self.config = Config()
        self.events: List[Tuple[str, str]] = []
        self.meter = self.make_meter()

    def make_meter(self, path=None):
        return WearMeter(self.clock, self.config, path=path,
                         on_event=lambda kind, detail: self.events.append((kind, detail)))

    def ride(self, cab_id, *floors, meter=None):
        """Floor Sensor reports for ``floors`` in order."""
        for floor in floors:
            (meter or self.meter).on_floor_reached(cab_id, floor)

    def kinds(self):
        return [kind for kind, _ in self.events]

    # N-WEAR-01 ---------------------------------------------------------

    def test_n_wear_01_each_floor_report_adds_the_floors_moved(self):
        self.ride(2, 3, 4, 5, 6, 5, 4)        # first report sets the position
        self.assertEqual(self.meter.distance(2), 5)
        self.assertEqual(self.meter.distance(1), 0)

    def test_n_wear_01_the_first_position_comes_from_the_status_report(self):
        sim = EquipmentSimulator(self.clock, self.config,
                                 start_floors={1: 1, 2: 3, 3: 1, 4: 1, 5: 0},
                                 heartbeat=False)
        self.meter.on_status_tick(sim.status(2))          # cab 2 stands at 3
        self.ride(2, 4)
        self.assertEqual(self.meter.distance(2), 1)

    def test_n_wear_01_a_missed_floor_report_still_counts_the_whole_distance(self):
        self.ride(1, 1, 2, 5)
        self.assertEqual(self.meter.distance(1), 4)

    def test_n_wear_01_counters_survive_a_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "wear.json"
            meter = self.make_meter(path)
            self.ride(3, 1, 10, 2, meter=meter)
            restarted = self.make_meter(path)
            self.assertEqual(restarted.distance(3), 17)
            self.assertEqual(restarted.period_start, START)

    def test_n_wear_01_an_unreadable_store_starts_a_new_period_and_is_reported(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "wear.json"
            path.write_text("{not json", encoding="utf-8")
            meter = self.make_meter(path)
            self.assertEqual(meter.distances()[1], 0)
            self.assertIn("WEAR_COUNTERS_UNREADABLE", self.kinds())

    # month ends and the period end (question 45) ------------------------
    # These check that and when the spread is recorded, not the 2 % and 5 %
    # limits of N-WEAR-02 and N-WEAR-03: no unit test verifies those.

    def test_decision_q45_each_month_end_records_counters_and_spread(self):
        self.ride(1, 1, 21)                    # cab 1: 20 floors, others none
        self.clock.advance(31 * DAY)           # past 15 February
        self.meter.distances()
        month_ends = [d for k, d in self.events if k == "WEAR_MONTH_END"]
        self.assertEqual(len(month_ends), 1)
        self.assertIn("month 1 of 6", month_ends[0])
        self.assertIn("cab 1 20", month_ends[0])
        self.assertIn("spread 100.00%", month_ends[0])

    def test_decision_q45_the_period_end_records_the_six_month_spread(self):
        for cab_id in (1, 2, 3, 4):
            self.ride(cab_id, 1, 11)           # 10 floors each: spread 0 %
        self.clock.advance(182 * DAY)          # past 15 July
        self.meter.distances()
        resets = [d for k, d in self.events if k == "WEAR_COUNTERS_RESET"]
        self.assertEqual(len(resets), 1)
        self.assertIn("2026-01-15 to 2026-07-15", resets[0])
        self.assertIn("spread 0.00%", resets[0])
        self.assertEqual(self.kinds().count("WEAR_MONTH_END"), 5)

    # N-WEAR-04 ------------------------------------------------------------

    def test_n_wear_04_counters_reset_after_six_calendar_months(self):
        self.ride(1, 1, 9)
        self.clock.advance(180 * DAY)          # 14 July: not yet
        self.assertEqual(self.meter.distance(1), 8)
        self.clock.advance(1 * DAY)            # 15 July 08:00: six months
        self.assertEqual(self.meter.distance(1), 0)
        self.assertEqual(self.meter.period_start, datetime(2026, 7, 15, 8, 0, 0))

    def test_n_wear_04_resets_keep_a_fixed_cadence_when_noticed_late(self):
        self.clock.advance(400 * DAY)          # 13 months off, then a query
        self.meter.distances()
        self.assertEqual(self.kinds().count("WEAR_COUNTERS_RESET"), 2)
        self.assertEqual(self.meter.period_start, datetime(2027, 1, 15, 8, 0, 0))

    def test_n_wear_04_a_month_end_that_does_not_exist_falls_on_the_last_day(self):
        self.assertEqual(add_months(datetime(2026, 1, 31), 1), datetime(2026, 2, 28))
        self.assertEqual(add_months(datetime(2026, 8, 31), 6), datetime(2027, 2, 28))
        self.assertEqual(add_months(datetime(2026, 11, 17), 2), datetime(2027, 1, 17))

    # interpretation -------------------------------------------------------

    def test_decision_q44_the_goods_cab_is_counted_but_not_in_the_spread(self):
        for cab_id in (1, 2, 3, 4):
            self.ride(cab_id, 1, 11)
        self.ride(5, 0, 24)
        self.assertEqual(self.meter.distance(5), 24)
        self.assertEqual(self.meter.spread(), 0.0)

    def test_decision_q45_spread_is_relative_to_the_busiest_cab(self):
        self.assertAlmostEqual(relative_spread([1000, 990, 985, 980]), 0.02)
        self.assertEqual(relative_spread([0, 0, 0, 0]), 0.0)
        self.assertEqual(relative_spread([]), 0.0)


# ======================================================================
# the dispatcher's hierarchy as a pure function
# ======================================================================

class TestSelection(unittest.TestCase):

    def test_f_dsp_31_the_cab_that_travelled_least_wins_a_remaining_tie(self):
        """Cabs 1 and 3 idle at the same distance; cab 1 has travelled more."""
        views = [view(1, 5), view(3, 9)]
        travelled = {1: 900, 3: 800}
        self.assertEqual(select_cab(7, UP, views, FULL, travelled=travelled), 3)

    def test_f_dsp_31_equal_counters_still_give_the_lowest_cab_id(self):
        """F-DSP-06 stays the final tie-break."""
        views = [view(1, 5), view(3, 9)]
        self.assertEqual(select_cab(7, UP, views, FULL, travelled={1: 800, 3: 800}), 1)
        self.assertEqual(select_cab(7, UP, views, FULL), 1)

    def test_f_dsp_31_wear_never_beats_distance_outside_balancing(self):
        """Example 1 (3.2.2.5) holds even when cab 2 has travelled most."""
        views = [view(1, 5, UP, idle=False, next_stoppable_floor=6),
                 view(2, 8, UP, idle=False, next_stoppable_floor=9),
                 view(3, 7),
                 view(4, 12, DOWN, idle=False, next_stoppable_floor=11)]
        travelled = {1: 100, 2: 5000, 3: 100, 4: 100}
        self.assertEqual(select_cab(10, UP, views, FULL, travelled=travelled), 2)

    # Example 2 of 3.2.2.5: cab 2 at 8 serving UP and idle cab 3 at 12 are
    # both 2 floors from the UP request at 10.
    EXAMPLE_2 = [view(1, 5, UP, idle=False, next_stoppable_floor=6),
                 view(2, 8, UP, idle=False, next_stoppable_floor=9),
                 view(3, 12),
                 view(4, 14, DOWN, idle=False, next_stoppable_floor=13)]

    def test_f_dsp_31_at_the_same_distance_wear_beats_the_idle_tie_break(self):
        """Busy cab 2 has travelled less than idle cab 3, so cab 2 wins.
        This deliberately breaks F-DSP-05's acceptance criterion (Example 2)
        whenever the idle cab has travelled more (question 48)."""
        travelled = {1: 100, 2: 100, 3: 5000, 4: 100}
        self.assertEqual(select_cab(10, UP, self.EXAMPLE_2, FULL, travelled=travelled), 2)

    def test_f_dsp_31_equal_counters_still_give_the_idle_cab(self):
        """F-DSP-05 still decides between equal counters: Example 2 holds."""
        travelled = {1: 100, 2: 800, 3: 800, 4: 100}
        self.assertEqual(select_cab(10, UP, self.EXAMPLE_2, FULL, travelled=travelled), 3)
        self.assertEqual(select_cab(10, UP, self.EXAMPLE_2, FULL), 3)

    def test_f_dsp_32_balancing_takes_the_least_travelled_cab_within_the_limit(self):
        """Cab 1 at 8 is nearest to 10; cab 3 at 13 is 1 floor farther and
        has travelled least, so it is chosen while balancing."""
        views = [view(1, 8), view(3, 13)]
        travelled = {1: 1020, 3: 1000}
        self.assertEqual(select_cab(10, UP, views, FULL, travelled=travelled), 1)
        self.assertEqual(select_cab(10, UP, views, FULL, travelled=travelled,
                                    detour_limit=4), 3)

    def test_f_dsp_32_balancing_never_goes_beyond_the_detour_limit(self):
        views = [view(1, 9), view(3, 20)]       # cab 3 is 9 floors farther
        travelled = {1: 1020, 3: 1000}
        self.assertEqual(select_cab(10, UP, views, FULL, travelled=travelled,
                                    detour_limit=4), 1)

    def test_f_dsp_32_balancing_never_considers_an_ineligible_cab(self):
        """The least-travelled cabs are Full, travelling the other way or
        Unavailable: none of them is chosen (F-DSP-02, -08, -12)."""
        views = [view(1, 9),
                 view(2, 10, load_kg=FULL),
                 view(3, 11, DOWN, idle=False, next_stoppable_floor=10),
                 view(4, 10, in_service=False)]
        travelled = {1: 5000, 2: 0, 3: 0, 4: 0}
        self.assertEqual(select_cab(10, UP, views, FULL, travelled=travelled,
                                    detour_limit=24), 1)

    def test_f_dsp_32_the_most_travelled_cab_serves_when_it_is_the_only_one(self):
        """F-DSP-01: wear never leaves a request waiting."""
        views = [view(1, 20), view(2, 3, in_service=False)]
        travelled = {1: 5000, 2: 0}
        self.assertEqual(select_cab(10, UP, views, FULL, travelled=travelled,
                                    detour_limit=4), 1)


# ======================================================================
# the balancing mode inside the dispatcher
# ======================================================================

class TestBalancingMode(unittest.TestCase):
    """Stub cabs, counters set by hand."""

    def setUp(self):
        self.clock = SimulationClock()
        self.travelled: Dict[int, int] = {1: 0, 2: 0, 3: 0, 4: 0, 5: 0}
        self.make({})

    def make(self, overrides):
        self.config = Config(**overrides)
        self.sim = EquipmentSimulator(self.clock, self.config, heartbeat=False)
        self.events: List[Tuple[str, str]] = []
        self.dispatcher = Dispatcher(
            self.clock, self.sim, self.config,
            on_event=lambda kind, detail: self.events.append((kind, detail)),
            travelled=lambda: self.travelled,
        )
        self.cabs = {i: StubCab(i) for i in self.config.ALL_CAB_IDS}
        for cab in self.cabs.values():
            self.dispatcher.register_cab(cab)

    def press(self, floor, direction):
        request = self.dispatcher.on_elevator_request_button(floor, direction)
        return None if request is None else request.assigned_cab

    def kinds(self):
        return [kind for kind, _ in self.events]

    def counters(self, *values):
        self.travelled.update(dict(zip((1, 2, 3, 4), values)))

    def test_f_dsp_32_switches_on_at_the_trigger_and_off_at_the_release(self):
        self.counters(1000, 990, 990, 990)          # 1.0 %: below the trigger
        self.press(5, UP)
        self.assertFalse(self.dispatcher.wear_balancing)
        self.counters(1000, 990, 990, 985)          # 1.5 %: trigger reached
        self.press(6, UP)
        self.assertTrue(self.dispatcher.wear_balancing)
        self.counters(1000, 990, 990, 988)          # 1.2 %: still on
        self.press(7, UP)
        self.assertTrue(self.dispatcher.wear_balancing)
        self.counters(1000, 995, 995, 990)          # 1.0 %: released
        self.press(8, UP)
        self.assertFalse(self.dispatcher.wear_balancing)
        self.assertEqual(self.kinds().count("WEAR_BALANCING_ON"), 1)
        self.assertEqual(self.kinds().count("WEAR_BALANCING_OFF"), 1)

    def test_f_dsp_32_balancing_overrides_the_nearest_cab_within_the_limit(self):
        for cab_id, floor in ((1, 8), (2, 20), (3, 13), (4, 24)):
            self.cabs[cab_id].floor = floor
        self.counters(1000, 1000, 960, 1000)        # 4 %: balancing
        self.assertEqual(self.press(10, UP), 3, "cab 3 at 13 is 1 floor farther")

    def test_decision_q48_no_balancing_before_the_minimum_floors(self):
        self.counters(150, 0, 0, 0)                 # spread 100 %, small volume
        self.press(5, UP)
        self.assertFalse(self.dispatcher.wear_balancing)
        self.assertNotIn("WEAR_BALANCING_ON", self.kinds())

    def test_decision_q48_trigger_at_or_above_the_limit_is_a_configuration_error(self):
        with self.assertRaises(ConfigurationError):
            Config(WEAR_BALANCE_TRIGGER=0.02).validate()
        with self.assertRaises(ConfigurationError):
            Config(WEAR_BALANCE_TRIGGER=0.010, WEAR_BALANCE_RELEASE=0.010).validate()
        with self.assertRaises(ConfigurationError):
            Config(WEAR_DETOUR_LIMIT=25).validate()

    def test_f_dsp_31_disabled_by_configuration_restores_the_srs_rule(self):
        self.make({"WEAR_BALANCING_ENABLED": False})
        self.cabs[1].floor, self.cabs[3].floor = 5, 9
        self.cabs[2].in_service = self.cabs[4].in_service = False
        self.counters(5000, 0, 0, 0)
        self.assertEqual(self.press(7, UP), 1, "F-DSP-06: lowest cab ID")
        self.assertFalse(self.dispatcher.wear_balancing)

    # question 49: cabs out of service ---------------------------------

    def test_decision_q49_a_cab_out_of_service_and_far_behind_keeps_balancing_off(self):
        """Over all four cabs the spread would be 50 %; over cabs 1 to 3,
        the ones in service, it is 0.8 %, below the release threshold."""
        self.cabs[4].in_service = False
        self.counters(1000, 995, 992, 500)
        for floor in (5, 6, 7):
            self.press(floor, UP)
            self.assertFalse(self.dispatcher.wear_balancing)
        self.assertNotIn("WEAR_BALANCING_ON", self.kinds())

    def test_decision_q49_a_returning_cab_counts_again_in_the_mode_decision(self):
        self.counters(1000, 995, 992, 500)
        self.press(5, UP)
        self.assertTrue(self.dispatcher.wear_balancing, "cab 4 is far behind")
        self.cabs[4].in_service = False
        self.press(6, UP)
        self.assertFalse(self.dispatcher.wear_balancing, "cab 4 left service")
        off = [detail for kind, detail in self.events if kind == "WEAR_BALANCING_OFF"]
        self.assertIn("not in service: cab 4", off[-1])
        self.cabs[4].in_service = True
        self.assertEqual(self.press(7, UP), 4,
                         "back in service and least travelled: the real counter ranks")
        self.assertTrue(self.dispatcher.wear_balancing)
        self.assertEqual(self.kinds().count("WEAR_BALANCING_ON"), 2)

    def test_decision_q49_with_fewer_than_two_cabs_in_service_balancing_is_off(self):
        self.counters(1000, 995, 992, 500)
        self.press(5, UP)
        self.assertTrue(self.dispatcher.wear_balancing)
        for cab_id in (2, 3, 4):
            self.cabs[cab_id].in_service = False
        self.press(6, UP)
        self.assertFalse(self.dispatcher.wear_balancing)

    def test_f_dsp_31_disabled_by_configuration_restores_the_idle_tie_break(self):
        """Example 2 (3.2.2.5) with idle cab 3 far more travelled than cab 2:
        with wear balancing off, F-DSP-05 gives cab 3."""
        self.make({"WEAR_BALANCING_ENABLED": False})
        self.cabs[2].floor, self.cabs[2].direction = 8, UP
        self.cabs[2].idle, self.cabs[2].next_stoppable_floor = False, 9
        self.cabs[3].floor = 12
        self.cabs[1].in_service = self.cabs[4].in_service = False
        self.counters(0, 100, 5000, 0)
        self.assertEqual(self.press(10, UP), 3, "F-DSP-05: idle cab")


# ======================================================================
# question 49: a staff alert when a limit is broken, through the whole EC
# ======================================================================

class TestStaffAlertOnABreach(unittest.TestCase):
    """An earlier run stores the counters; the EC starts after a month end
    or the period end and notices it on the first query. The alert reaches
    the simulator's staff alert channel through the event log."""

    def alerts_after(self, floors, days):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "wear.json"
        config = Config()
        earlier = WearMeter(SimulationClock(START), config, path=path)
        for cab_id, count in zip((1, 2, 3, 4), floors):
            travel(earlier, cab_id, count)
        clock = SimulationClock(START + timedelta(days=days))
        self.sim = EquipmentSimulator(clock, config, heartbeat=False)
        self.ec = ElevatorController(clock, self.sim, config,
                                     wear_path=path, export_log=False)
        self.ec.wear.distances()
        return [a for a in self.sim.staff_alerts if "wear balancing" in a]

    def test_decision_q49_month_end_spread_above_2_percent_alerts_staff(self):
        alerts = self.alerts_after((1000, 990, 985, 975), days=31)    # 2.5 %
        self.assertEqual(len(alerts), 1)
        for part in ("N-WEAR-02", "wear period 2026-01-15 to 2026-07-15",
                     "month 1 of 6", "cab 1 1000", "cab 4 975",
                     "spread 2.50%", "above the 2% limit"):
            self.assertIn(part, alerts[0])
        self.assertEqual(len(self.ec.log.find("WEAR_LIMIT_EXCEEDED")), 1)

    def test_decision_q49_month_end_spread_at_2_percent_sends_no_alert(self):
        self.assertEqual(self.alerts_after((1000, 990, 985, 980), days=31), [])
        self.assertIn("spread 2.00%", self.ec.log.find("WEAR_MONTH_END")[0].detail)

    def test_decision_q49_period_end_spread_above_5_percent_alerts_staff(self):
        alerts = self.alerts_after((1000, 990, 970, 940), days=182)   # 6 %
        period_end = [a for a in alerts if "N-WEAR-03" in a]
        self.assertEqual(len(period_end), 1)
        self.assertIn("end of the period", period_end[0])
        self.assertIn("spread 6.00%", period_end[0])
        self.assertIn("above the 5% limit", period_end[0])
        self.assertEqual(len(alerts) - len(period_end), 5, "and months 1 to 5 above 2 %")

    def test_decision_q49_period_end_spread_at_5_percent_sends_no_period_alert(self):
        alerts = self.alerts_after((1000, 990, 970, 950), days=182)   # 5 %
        self.assertEqual([a for a in alerts if "N-WEAR-03" in a], [])
        self.assertIn("spread 5.00%", self.ec.log.find("WEAR_COUNTERS_RESET")[0].detail)


# ======================================================================
# the whole EC
# ======================================================================

class TestThroughTheController(ControllerTestCase):
    """Cab 1 at floor 1, cab 2 at 3, cab 3 at 11, cab 4 at 15."""

    START_FLOORS = {1: 1, 2: 3, 3: 11, 4: 15, 5: 0}

    def test_n_wear_01_the_controller_counts_every_floor_a_cab_travels(self):
        self.select(1, 9)                           # card floor, 8 floors up
        self.clock.advance(60.0)
        self.assertEqual(self.cab(1).floor, 9)
        self.assertEqual(self.ec.wear.distance(1), 8)
        self.assertEqual(self.ec.wear.distance(2), 0)

    def test_f_dsp_31_a_tie_goes_to_the_cab_that_travelled_less(self):
        """Cab 1 rides 1 to 9; then UP at 10 is 1 floor from idle cab 1 and
        idle cab 3. The SRS rule alone gives cab 1; cab 3 has travelled
        less, so it is assigned."""
        self.select(1, 9)
        self.clock.advance(60.0)
        self.assertTrue(self.cab(1).idle)
        self.sim.press_elevator_button(10, UP)
        self.assertEqual(self.ec.dispatcher.request(10, UP).assigned_cab, 3)
