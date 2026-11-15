"""Tests for group dispatching — SRS 3.2.1 and 3.2.2, without rush hour.

One test per acceptance criterion of F-DSP-01 to F-DSP-15 and F-DSP-23 to
F-DSP-25, plus F-FLT-03 (reassignment part), N-PERF-03 (capacity) and the
worked examples of 3.2.2.5. Tests named ``test_decision_qNN_*`` verify a
decision recorded as item NN in ``docs/open-questions.md``.

``StubCab`` stands in for WP-1's ``ec/cab.py`` until that lands. It
implements only the agreed interface (``ec.dispatcher.DispatchCab``): it
reports a ``CabView`` and records the hall calls the dispatcher gives it
and takes back. Tests move it by editing its fields and then telling the
dispatcher, exactly as the real cab will.

The simulator is used only as the equipment, so that the lamps and the
assigned-cab indicators the dispatcher drives can be asserted on.
"""

import unittest
from typing import List, Optional, Tuple

from ec.clock import SimulationClock
from ec.config import Config
from ec.dispatcher import (
    CabView,
    Dispatcher,
    ElevatorRequest,
    ineligibility,
    select_cab,
)
from ec.equipment import EquipmentObserver
from ec.recorder import Recorder
from ec.signals import Direction
from ec.simulator import EquipmentSimulator

UP = Direction.UP
DOWN = Direction.DOWN
NONE = Direction.NONE

FULL = Config().FULL_LOAD_THRESHOLD          # 800 kg


class StubCab:
    """Minimal stand-in for one cab of WP-1 (``ec/cab.py``)."""

    def __init__(
        self,
        cab_id: int,
        floor: int = 1,
        direction: Direction = NONE,
        idle: bool = True,
        in_service: bool = True,
        load_kg: float = 0.0,
        next_stoppable_floor: Optional[int] = None,
    ) -> None:
        self.cab_id = cab_id
        self.floor = floor
        self.direction = direction
        self.idle = idle
        self.in_service = in_service
        self.load_kg = load_kg
        self.next_stoppable_floor = next_stoppable_floor
        self.hall_calls: List[Tuple[int, Direction]] = []
        self.cancelled: List[Tuple[int, Direction]] = []

    def view(self) -> CabView:
        return CabView(
            cab_id=self.cab_id,
            floor=self.floor,
            direction=self.direction,
            idle=self.idle,
            in_service=self.in_service,
            load_kg=self.load_kg,
            next_stoppable_floor=self.next_stoppable_floor,
        )

    def assign_hall_call(self, floor: int, direction: Direction) -> None:
        self.hall_calls.append((floor, direction))

    def cancel_hall_call(self, floor: int, direction: Direction) -> None:
        self.hall_calls.remove((floor, direction))
        self.cancelled.append((floor, direction))

    # helpers for tests -------------------------------------------------

    def travelling(self, direction: Direction, floor: int,
                   next_stoppable: Optional[int] = None) -> "StubCab":
        self.idle = False
        self.direction = direction
        self.floor = floor
        self.next_stoppable_floor = (
            floor + direction.step if next_stoppable is None else next_stoppable
        )
        return self


def view(cab_id, floor, direction=NONE, idle=True, in_service=True,
         load_kg=0.0, next_stoppable_floor=None) -> CabView:
    return CabView(cab_id, floor, direction, idle, in_service, load_kg,
                   next_stoppable_floor)


class DispatcherTestCase(unittest.TestCase):
    """Four passenger cabs plus the goods cab, all idle at floor 1."""

    def setUp(self) -> None:
        self.clock = SimulationClock()
        self.config = Config()
        self.sim = EquipmentSimulator(self.clock, self.config, heartbeat=False)
        self.events: List[Tuple[str, str]] = []
        self.dispatcher = Dispatcher(
            self.clock, self.sim, self.config,
            on_event=lambda kind, detail: self.events.append((kind, detail)),
        )
        self.cabs = {i: StubCab(i) for i in self.config.ALL_CAB_IDS}
        for cab in self.cabs.values():
            self.dispatcher.register_cab(cab)

    # helpers -----------------------------------------------------------

    def press(self, floor: int, direction: Direction) -> Optional[ElevatorRequest]:
        return self.dispatcher.on_elevator_request_button(floor, direction, True)

    def changed(self, cab_id: int) -> None:
        self.dispatcher.on_cab_state_changed(cab_id)

    def assigned(self, floor: int, direction: Direction) -> Optional[int]:
        request = self.dispatcher.request(floor, direction)
        return None if request is None else request.assigned_cab

    def take_out_of_service(self, *cab_ids: int) -> None:
        for cab_id in cab_ids:
            self.cabs[cab_id].in_service = False
            self.changed(cab_id)

    def hall_lamp(self, floor: int, direction: Direction) -> Optional[bool]:
        return self.sim.lamps.get(f"hall.floor{floor}.{direction.value}")

    def indicator(self, floor: int, direction: Direction) -> Optional[str]:
        return self.sim.displays.get(f"assigned.floor{floor}.{direction.value}")

    def event_kinds(self) -> List[str]:
        return [kind for kind, _ in self.events]


# ======================================================================
# 3.2.1 Elevator Request handling
# ======================================================================

class ElevatorRequestHandlingTest(DispatcherTestCase):

    def test_f_dsp_23_invalid_requests_are_ignored(self):
        """Inject UP at 24 and DOWN at B1: no Elevator Request is created."""
        self.assertIsNone(self.press(24, UP))
        self.assertIsNone(self.press(0, DOWN))
        self.assertEqual(self.dispatcher.active_requests(), [])
        self.assertIsNone(self.hall_lamp(24, UP))
        self.assertIsNone(self.hall_lamp(0, DOWN))
        for cab in self.cabs.values():
            self.assertEqual(cab.hall_calls, [])

    def test_f_dsp_23_floors_outside_the_building_are_ignored(self):
        self.assertIsNone(self.press(25, DOWN))
        self.assertIsNone(self.press(-1, UP))
        self.assertIsNone(self.press(7, NONE))
        self.assertEqual(self.dispatcher.active_requests(), [])

    def test_f_dsp_15_repeated_presses_are_one_request_with_first_press_time(self):
        """Press UP at 7 three times before a cab arrives: one Active
        Request exists, carrying the time of the first press."""
        self.take_out_of_service(1, 2, 3, 4)     # so no cab arrives meanwhile
        self.clock.advance(3.0)
        self.press(7, UP)
        self.clock.advance(4.0)
        self.press(7, UP)
        self.clock.advance(4.0)
        self.press(7, UP)

        requests = self.dispatcher.active_requests()
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0].press_time, 3.0)

    def test_f_dsp_15_duplicate_press_of_assigned_request_changes_nothing(self):
        self.clock.advance(1.0)
        self.press(7, UP)
        cab = self.assigned(7, UP)
        self.clock.advance(5.0)
        self.press(7, UP)
        request = self.dispatcher.request(7, UP)
        self.assertEqual(request.press_time, 1.0)
        self.assertEqual(request.assigned_cab, cab)
        self.assertEqual(self.cabs[cab].hall_calls, [(7, UP)])

    def test_f_dsp_15_request_ends_when_assigned_cab_opens_doors(self):
        """After the doors open, a new press is a new request."""
        self.press(7, UP)
        cab = self.assigned(7, UP)
        self.clock.advance(20.0)
        self.assertTrue(self.dispatcher.on_request_served(cab, 7, UP))
        self.assertIsNone(self.dispatcher.request(7, UP))

        self.clock.advance(1.0)
        request = self.press(7, UP)
        self.assertEqual(request.press_time, 21.0)

    def test_f_dsp_13_no_eligible_cab_request_stays_unassigned_until_service(self):
        """Make all passenger cabs Unavailable and press UP at 7: the
        request stays unassigned and is assigned when a cab returns."""
        self.take_out_of_service(1, 2, 3, 4)
        self.press(7, UP)
        self.clock.advance(60.0)
        self.assertIsNone(self.assigned(7, UP))
        self.assertEqual(len(self.dispatcher.unassigned_requests()), 1)

        self.cabs[3].in_service = True
        self.changed(3)
        self.assertEqual(self.assigned(7, UP), 3)
        self.assertEqual(self.cabs[3].hall_calls, [(7, UP)])

    def test_f_dsp_03_request_without_eligible_cab_does_not_delay_newer(self):
        """Requests at floor 5 (pressed first) and floor 9: floor 5 is
        evaluated first; if it has no eligible cab, floor 9 is still
        assigned."""
        self.take_out_of_service(2, 3, 4)
        self.cabs[1].travelling(UP, floor=6)     # 5 is behind, 9 is ahead
        self.changed(1)
        self.press(5, UP)
        self.clock.advance(1.0)
        self.press(9, UP)
        self.assertIsNone(self.assigned(5, UP))
        self.assertEqual(self.assigned(9, UP), 1)

    def test_f_dsp_03_oldest_unassigned_request_is_considered_first(self):
        self.take_out_of_service(1, 2, 3, 4)
        self.press(3, UP)                        # older, 5 floors from cab 1
        self.clock.advance(1.0)
        self.press(9, UP)                        # newer, 1 floor from cab 1
        self.cabs[1].floor = 8
        self.cabs[1].in_service = True
        self.changed(1)
        # Request order decides first: the older request at 3 takes cab 1,
        # which then heads down and is no longer eligible for UP at 9.
        self.assertEqual(self.assigned(3, UP), 1)
        self.assertIsNone(self.assigned(9, UP))
        self.assertEqual(self.cabs[1].hall_calls, [(3, UP)])

    def test_f_dsp_24_floor_indicator_shows_assigned_cab(self):
        """Press UP at 7: the floor indicator at 7 shows the number of the
        assigned cab."""
        self.press(7, UP)
        self.assertEqual(self.indicator(7, UP), str(self.assigned(7, UP)))


# ======================================================================
# 3.2.2 Group dispatching
# ======================================================================

class AssignmentTest(DispatcherTestCase):

    def test_f_dsp_01_exactly_one_cab_is_assigned(self):
        """Press UP at 7 with all passenger cabs idle: exactly one cab is
        assigned."""
        self.press(7, UP)
        given = [c.cab_id for c in self.cabs.values() if c.hall_calls]
        self.assertEqual(len(given), 1)
        self.assertEqual(self.assigned(7, UP), given[0])

    def test_f_dsp_02_unavailable_and_full_cabs_are_not_considered(self):
        self.cabs[1].in_service = False          # nearest, but Unavailable
        self.cabs[2].load_kg = FULL              # next, but Full
        self.cabs[1].floor = self.cabs[2].floor = 7
        self.cabs[3].floor = 10
        self.cabs[4].floor = 15
        self.press(7, UP)
        self.assertEqual(self.assigned(7, UP), 3)

    def test_f_dsp_02_slowdown_point_passed_means_not_reachable(self):
        self.take_out_of_service(2, 3, 4)
        # Cab 1 moving up at 9 has passed the slowdown point for 10.
        self.cabs[1].travelling(UP, floor=9, next_stoppable=11)
        self.changed(1)
        self.press(10, UP)
        self.assertIsNone(self.assigned(10, UP))
        self.press(11, UP)
        self.assertEqual(self.assigned(11, UP), 1)

    def test_f_dsp_04_nearest_eligible_cab_is_assigned(self):
        """Example 1 (3.2.2.5): cab 2 at floor 8 is assigned UP at 10."""
        self.cabs[1].travelling(UP, floor=5)
        self.cabs[2].travelling(UP, floor=8)
        self.cabs[3].floor = 7
        self.cabs[4].travelling(DOWN, floor=12)
        self.press(10, UP)
        self.assertEqual(self.assigned(10, UP), 2)

    def test_f_dsp_05_idle_cab_wins_a_distance_tie(self):
        """Example 2 (3.2.2.5): idle cab 3 is chosen over cab 2 at the same
        distance."""
        self.cabs[1].travelling(UP, floor=5)
        self.cabs[2].travelling(UP, floor=8)
        self.cabs[3].floor = 12
        self.cabs[4].travelling(DOWN, floor=14)
        self.press(10, UP)
        self.assertEqual(self.assigned(10, UP), 3)

    def test_f_dsp_06_lowest_cab_id_wins_remaining_tie(self):
        """Cabs 1 and 3 idle at the same distance: cab 1 is assigned."""
        self.take_out_of_service(2, 4)
        self.cabs[1].floor = 5
        self.cabs[3].floor = 9
        self.press(7, UP)
        self.assertEqual(self.assigned(7, UP), 1)

    def test_f_dsp_07_assigned_request_not_served_by_another_cab(self):
        """Cab 2 is assigned UP at 10; cab 4 passes floor 10 travelling up
        and does not stop for that request."""
        self.take_out_of_service(1, 3)
        self.cabs[2].floor = 10
        self.cabs[4].travelling(UP, floor=3)
        self.press(10, UP)
        self.assertEqual(self.assigned(10, UP), 2)

        self.assertTrue(self.dispatcher.should_stop_for(2, 10, UP))
        self.assertFalse(self.dispatcher.should_stop_for(4, 10, UP))
        # Cab 4 opening its doors at 10 for its own reasons serves nothing.
        self.assertFalse(self.dispatcher.on_request_served(4, 10, UP))
        self.assertEqual(self.assigned(10, UP), 2)

    def test_f_dsp_08_travelling_cab_only_gets_same_direction_ahead(self):
        """Cab travelling UP at floor 6 is not assigned DOWN at 9 or UP at 4."""
        self.take_out_of_service(2, 3, 4)
        self.cabs[1].travelling(UP, floor=6)
        self.changed(1)
        self.press(9, DOWN)
        self.press(4, UP)
        self.assertIsNone(self.assigned(9, DOWN))
        self.assertIsNone(self.assigned(4, UP))
        self.assertEqual(self.cabs[1].hall_calls, [])

    def test_f_dsp_09_travelling_cab_not_reversed_for_request_behind(self):
        """Cab travelling UP at floor 12 with an UP request at 8: the cab
        does not reverse."""
        self.take_out_of_service(2, 3, 4)
        self.cabs[1].travelling(UP, floor=12)
        self.changed(1)
        self.press(8, UP)
        self.assertIsNone(self.assigned(8, UP))
        self.assertEqual(self.cabs[1].hall_calls, [])

    def test_f_dsp_10_idle_cab_takes_either_direction(self):
        """Idle cab at 12 assigned DOWN at 10 (and an idle cab assigned an
        UP request below it): the hall call is handed to the cab, which
        travels there and then serves the requested direction."""
        self.take_out_of_service(2, 3, 4)
        self.cabs[1].floor = 12
        self.press(10, DOWN)
        self.assertEqual(self.assigned(10, DOWN), 1)
        self.assertEqual(self.cabs[1].hall_calls, [(10, DOWN)])

        self.dispatcher.on_request_served(1, 10, DOWN)
        self.cabs[1].floor = 10
        self.press(4, UP)
        self.assertEqual(self.assigned(4, UP), 1)

    def test_f_dsp_11_travelling_cab_takes_same_direction_request_ahead(self):
        """Cab 2 travelling UP from 5 is the nearest eligible cab for a new
        UP request at 10: it serves 10 on the same trip."""
        self.cabs[1].floor = 20
        self.cabs[2].travelling(UP, floor=5)
        self.cabs[3].floor = 22
        self.cabs[4].floor = 24
        self.press(10, UP)
        self.assertEqual(self.assigned(10, UP), 2)
        self.assertTrue(self.dispatcher.should_stop_for(2, 10, UP))

    def test_f_dsp_12_full_cab_gets_nothing_until_load_drops(self):
        """Increase cab 2's measured load to FULL LOAD THRESHOLD: cab 2
        becomes Full and receives no new assignments. Reduce it below the
        threshold: cab 2 may be considered again."""
        self.take_out_of_service(1, 3, 4)
        self.cabs[2].load_kg = FULL
        self.changed(2)
        self.press(7, UP)
        self.assertIsNone(self.assigned(7, UP))

        self.cabs[2].load_kg = FULL - 1
        self.changed(2)
        self.assertEqual(self.assigned(7, UP), 2)

    def test_dec_02_goods_cab_is_never_assigned(self):
        self.take_out_of_service(1, 2, 3, 4)
        self.cabs[5].floor = 7                   # idle, right at the floor
        self.press(7, UP)
        self.assertIsNone(self.assigned(7, UP))
        self.assertEqual(self.cabs[5].hall_calls, [])


class ReassignmentTest(DispatcherTestCase):

    def test_f_dsp_14_unavailable_cab_request_reassigned_with_press_time(self):
        """Cab 2, assigned UP at 10, enters SERVICE: the request is
        reassigned with its original press time."""
        self.cabs[1].floor = 20
        self.cabs[2].floor = 9
        self.cabs[3].floor = 15
        self.cabs[4].floor = 24
        self.clock.advance(2.0)
        self.press(10, UP)
        self.assertEqual(self.assigned(10, UP), 2)

        self.clock.advance(5.0)
        self.take_out_of_service(2)
        request = self.dispatcher.request(10, UP)
        self.assertEqual(request.assigned_cab, 3)
        self.assertEqual(request.press_time, 2.0)
        self.assertEqual(self.cabs[2].hall_calls, [])
        self.assertEqual(self.cabs[2].cancelled, [(10, UP)])
        self.assertEqual(self.indicator(10, UP), "3")

    def test_f_dsp_14_full_cab_request_is_reassigned(self):
        self.take_out_of_service(3, 4)
        self.cabs[1].floor = 15
        self.cabs[2].floor = 9
        self.press(10, UP)
        self.assertEqual(self.assigned(10, UP), 2)
        self.cabs[2].load_kg = FULL
        self.changed(2)
        self.assertEqual(self.assigned(10, UP), 1)

    def test_f_dsp_14_served_request_is_not_reassigned(self):
        self.press(7, UP)
        cab = self.assigned(7, UP)
        self.dispatcher.on_request_served(cab, 7, UP)
        self.take_out_of_service(cab)
        self.assertEqual(self.dispatcher.active_requests(), [])

    def test_f_flt_03_faulted_only_cab_requests_stay_pending(self):
        """Fault the only eligible cab: its unserved Elevator Requests
        remain pending rather than disappearing."""
        self.take_out_of_service(2, 3, 4)
        self.press(7, UP)
        self.press(12, DOWN)
        self.take_out_of_service(1)
        pending = self.dispatcher.unassigned_requests()
        self.assertEqual([(r.floor, r.direction) for r in pending],
                         [(7, UP), (12, DOWN)])
        self.assertTrue(self.hall_lamp(7, UP))
        self.assertEqual(self.indicator(7, UP), "")


class ResponseTimeTest(unittest.TestCase):
    """F-DSP-25 measured from the trace, as N-PERF-01 requires."""

    def setUp(self) -> None:
        self.clock = SimulationClock()
        self.recorder = Recorder(self.clock)
        self.sim = EquipmentSimulator(self.clock, Config(), heartbeat=False)
        self.dispatcher = Dispatcher(self.clock, self.recorder.wrap_equipment(self.sim))
        self.cabs = {i: StubCab(i) for i in Config().PASSENGER_CAB_IDS}
        for cab in self.cabs.values():
            self.dispatcher.register_cab(cab)

        dispatcher = self.dispatcher

        class Adapter(EquipmentObserver):
            def on_elevator_request_button(self, floor, direction, pressed, at):
                dispatcher.on_elevator_request_button(floor, direction, pressed)

        self.sim.set_observer(self.recorder.wrap_observer(Adapter()))

    def test_f_dsp_25_assignment_within_1_s_and_reassignment_within_2_s(self):
        """Press-to-assignment time is at most 1 s; Unavailable-to-
        reassignment time is at most 2 s."""
        self.clock.advance(3.0)
        self.sim.press_elevator_button(7, UP)
        took = self.recorder.response_time(
            "on_elevator_request_button", "set_assigned_cab_indicator")
        self.assertIsNotNone(took)
        self.assertLessEqual(took, 1.0)

        first = self.dispatcher.request(7, UP).assigned_cab
        self.clock.advance(4.0)
        lost_at = self.clock.now
        self.cabs[first].in_service = False
        self.dispatcher.on_cab_state_changed(first)
        reassigned = self.recorder.find(
            "set_assigned_cab_indicator", after=lost_at - 1e-9,
            where=lambda e: e.args[2] not in (None, first))
        self.assertTrue(reassigned)
        self.assertLessEqual(reassigned[0].time - lost_at, 2.0)


class CapacityTest(DispatcherTestCase):

    def test_n_perf_03_all_48_elevator_requests_are_retained(self):
        """Activate all 48 Elevator Requests: each remains represented
        until it is served, cancelled or reassigned."""
        self.take_out_of_service(1, 2, 3, 4)
        for floor in self.config.ALL_FLOORS:
            self.press(floor, UP)
            self.press(floor, DOWN)
        self.assertEqual(len(self.dispatcher.active_requests()), 48)

        for cab_id in (1, 2, 3, 4):
            self.cabs[cab_id].in_service = True
            self.changed(cab_id)
        self.assertEqual(len(self.dispatcher.active_requests()), 48)
        assigned = [r for r in self.dispatcher.active_requests()
                    if r.assigned_cab is not None]
        self.assertGreater(len(assigned), 0)


# ======================================================================
# 3.2.2.5 Worked examples, through the pure selection function
# ======================================================================

class WorkedExamplesTest(unittest.TestCase):

    def test_worked_example_1_nearest_cab(self):
        views = [
            view(1, 5, UP, idle=False, next_stoppable_floor=6),
            view(2, 8, UP, idle=False, next_stoppable_floor=9),
            view(3, 7),
            view(4, 12, DOWN, idle=False, next_stoppable_floor=11),
        ]
        self.assertEqual(select_cab(10, UP, views, FULL), 2)
        self.assertIsNotNone(ineligibility(views[3], 10, UP, FULL))
        # Cab 2 becomes Unavailable: the selection repeats -> cab 3, then 1.
        remaining = [views[0], views[2], views[3]]
        self.assertEqual(select_cab(10, UP, remaining, FULL), 3)
        self.assertEqual(select_cab(10, UP, [views[0], views[3]], FULL), 1)

    def test_worked_example_2_idle_tie_break(self):
        views = [
            view(1, 5, UP, idle=False, next_stoppable_floor=6),
            view(2, 8, UP, idle=False, next_stoppable_floor=9),
            view(3, 12),
            view(4, 14, DOWN, idle=False, next_stoppable_floor=13),
        ]
        self.assertEqual(select_cab(10, UP, views, FULL), 3)

    @unittest.skip("Rush hour is cut (stage 9): Designated Direction and the "
                   "60 s fallback of F-DSP-19 are not implemented.")
    def test_worked_example_3_rush_hour_fallback(self):
        pass

    def test_worked_example_4_new_requests_during_a_run(self):
        # Cab 2 left floor 1 travelling UP with stops for 18 and 20 and is
        # now at 12; the other cabs are busy going down from far away.
        cab2 = view(2, 12, UP, idle=False, next_stoppable_floor=13)
        others = [view(1, 3, DOWN, idle=False, next_stoppable_floor=2),
                  view(3, 2, DOWN, idle=False, next_stoppable_floor=1),
                  view(4, 4, DOWN, idle=False, next_stoppable_floor=3)]
        # UP at 19: cab 2 is the nearest eligible cab and is assigned.
        self.assertEqual(select_cab(19, UP, [cab2] + others, FULL), 2)
        # DOWN at 21: cab 2 travels UP, so it is not eligible.
        self.assertIsNotNone(ineligibility(cab2, 21, DOWN, FULL))
        self.assertIsNone(select_cab(21, DOWN, [cab2] + others, FULL))


# ======================================================================
# Decisions recorded in docs/open-questions.md
# ======================================================================

class SuspensionTest(DispatcherTestCase):
    """Pausing ordinary service for fire recall and Turn OFF."""

    def test_f_fir_01_no_request_is_registered_while_suspended(self):
        """Acceptance: press hall buttons; no request registered or assigned."""
        self.dispatcher.suspend("fire alarm")
        self.assertIsNone(self.press(7, UP))
        self.assertIsNone(self.dispatcher.request(7, UP))
        self.assertIsNone(self.hall_lamp(7, UP))
        self.assertIn("REQUEST_REJECTED", self.event_kinds())

    def test_f_fir_01_existing_requests_are_not_assigned_while_suspended(self):
        self.take_out_of_service(1, 2, 3, 4)
        self.press(9, DOWN)
        self.dispatcher.suspend("fire alarm")
        self.cabs[1].in_service = True
        self.changed(1)
        self.assertIsNone(self.assigned(9, DOWN))

    def test_f_fir_02_cancel_all_switches_lamps_off_and_takes_calls_back(self):
        """Acceptance: requests cancelled, not reported as served, lamps off."""
        self.press(7, UP)
        self.press(12, DOWN)
        holder = self.assigned(7, UP)
        self.assertEqual(self.dispatcher.cancel_all("fire alarm"), 2)
        self.assertEqual(self.dispatcher.active_requests(), [])
        self.assertFalse(self.hall_lamp(7, UP))
        self.assertFalse(self.hall_lamp(12, DOWN))
        self.assertIn((7, UP), self.cabs[holder].cancelled)
        self.assertNotIn("REQUEST_SERVED", self.event_kinds())
        self.assertEqual(self.event_kinds().count("REQUEST_CANCELLED"), 2)

    def test_f_sys_07_cancelled_requests_are_not_restored_on_resume(self):
        self.press(7, UP)
        self.dispatcher.suspend("Turn OFF")
        self.dispatcher.cancel_all("Turn OFF")
        self.dispatcher.resume("Turn ON")
        self.assertIsNone(self.dispatcher.request(7, UP))

    def test_f_sys_03_requests_are_accepted_again_after_resume(self):
        self.dispatcher.suspend("Turn OFF")
        self.dispatcher.resume("Turn ON")
        self.assertIsNotNone(self.press(3, UP))
        self.assertIsNotNone(self.assigned(3, UP))


class DecisionTest(DispatcherTestCase):

    def test_decision_q21_cab_with_an_assignment_is_not_idle(self):
        """A cab that reports idle but already holds a hall call loses the
        idle tie-break (F-DSP-05) to a truly idle cab."""
        self.take_out_of_service(3, 4)
        self.cabs[1].floor = 5
        self.cabs[2].floor = 13
        self.press(7, UP)                        # cab 1 (2 floors) gets it
        self.assertEqual(self.assigned(7, UP), 1)
        # UP at 9: cab 1 still reports idle at 5 but now holds the call at
        # 7, so it counts as a cab serving requests. Cab 2 is idle at the
        # same distance (4 floors) and wins the F-DSP-05 tie-break; had
        # cab 1 counted as idle, F-DSP-06 would have picked cab 1.
        self.press(9, UP)
        self.assertEqual(self.assigned(9, UP), 2)

    def test_decision_q22_hall_lamp_lit_on_accept_off_on_service(self):
        self.take_out_of_service(1, 2, 3, 4)
        self.press(7, UP)
        self.assertTrue(self.hall_lamp(7, UP))   # lit while unassigned too
        self.cabs[1].in_service = True
        self.changed(1)
        self.assertTrue(self.hall_lamp(7, UP))
        self.dispatcher.on_request_served(1, 7, UP)
        self.assertFalse(self.hall_lamp(7, UP))
        self.assertEqual(self.indicator(7, UP), "")

    def test_decision_q23_cab_heading_to_opposite_pickup_is_committed(self):
        """Idle cab at 8 assigned DOWN at 10 travels up empty; it is not
        eligible for an UP request at 9 on the way."""
        self.take_out_of_service(2, 3, 4)
        self.cabs[1].floor = 8
        self.press(10, DOWN)
        self.assertEqual(self.assigned(10, DOWN), 1)
        self.cabs[1].travelling(UP, floor=8)
        self.changed(1)
        self.press(9, UP)
        self.assertIsNone(self.assigned(9, UP))

    def test_decision_q24_same_pass_does_not_reuse_an_idle_cab_as_idle(self):
        """Two requests waiting, one cab returns: only the older request
        is given to it as an idle cab; the newer one is assigned only if
        the cab is eligible as a cab already serving the older one."""
        self.take_out_of_service(1, 2, 3, 4)
        self.press(5, UP)                        # older
        self.clock.advance(1.0)
        self.press(3, DOWN)                      # newer, opposite direction
        self.cabs[1].in_service = True
        self.changed(1)
        self.assertEqual(self.assigned(5, UP), 1)
        self.assertIsNone(self.assigned(3, DOWN))

    def test_decision_q25_reevaluation_on_any_cab_state_change(self):
        """A cab that turns around (no idle, available or not-Full change)
        still triggers re-evaluation of unassigned requests."""
        self.take_out_of_service(2, 3, 4)
        self.cabs[1].travelling(DOWN, floor=10)
        self.changed(1)
        self.press(14, UP)                       # cab 1 goes the other way
        self.assertIsNone(self.assigned(14, UP))
        self.cabs[1].travelling(UP, floor=3)     # reversed at the bottom
        self.changed(1)
        self.assertEqual(self.assigned(14, UP), 1)

    def test_decision_q25_assigned_requests_are_not_reoptimised(self):
        self.take_out_of_service(3, 4)
        self.cabs[1].floor = 20
        self.cabs[2].in_service = False
        self.press(10, UP)
        self.assertEqual(self.assigned(10, UP), 1)
        self.cabs[2].in_service = True
        self.cabs[2].floor = 10                  # now much closer
        self.changed(2)
        self.assertEqual(self.assigned(10, UP), 1)

    def test_f_dsp_04_cabs_returning_in_one_input_are_compared_together(self):
        """Open question 43: one building-wide input (main power restored)
        reaches the cabs one after another. Assigning on the first cab's
        report would pick whichever cab heard first, not the nearest."""
        self.take_out_of_service(1, 2, 3, 4)
        self.cabs[3].floor = 15
        self.press(16, UP)
        self.assertIsNone(self.assigned(16, UP))
        with self.dispatcher.holding_evaluation():
            for cab_id in (1, 2, 3, 4):
                self.cabs[cab_id].in_service = True
                self.changed(cab_id)
            self.assertIsNone(self.assigned(16, UP))      # nothing decided yet
        self.assertEqual(self.assigned(16, UP), 3)        # nearest: 15 -> 16
        self.assertEqual(self.event_kinds().count("REQUEST_ASSIGNED"), 1)

    def test_decision_q43_holding_still_reassigns_a_lost_cabs_requests(self):
        """Holding defers only the choice of a new cab; the lost cab gives
        its requests back at once (F-DSP-14)."""
        self.take_out_of_service(2, 3, 4)
        self.press(9, UP)
        self.assertEqual(self.assigned(9, UP), 1)
        with self.dispatcher.holding_evaluation():
            self.cabs[1].in_service = False
            self.changed(1)
            self.assertIsNone(self.assigned(9, UP))
            self.cabs[2].in_service = True
            self.changed(2)
        self.assertEqual(self.assigned(9, UP), 2)

    def test_decision_q26_service_unavailable_is_reported_once(self):
        self.take_out_of_service(1, 2, 3, 4)
        self.press(7, UP)
        self.changed(1)
        self.changed(2)
        self.assertEqual(self.event_kinds().count("SERVICE_UNAVAILABLE"), 1)
        self.assertEqual(self.indicator(7, UP), None)

    @unittest.skip("Rush hour is cut (stage 9): no Designated Direction "
                   "exists, so F-DSP-27 holds by construction — the "
                   "dispatcher never sees Floor Stop Requests.")
    def test_f_dsp_27_designation_applies_only_to_elevator_requests(self):
        pass


if __name__ == "__main__":
    unittest.main()
