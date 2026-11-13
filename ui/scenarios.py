"""Scripted demo scenarios, each recorded into one trace.

Every scenario plays passengers and staff against the wired EC modules
(:class:`ui.demo_system.DemoSystem`) and leaves captions in the trace for
the viewer. The EC decides everything; a scenario only presses buttons,
presents cards, changes the load and advances time, then waits for the
EC's reaction before the next step. A scenario that stops working raises
``TimeoutError``, which ``tests/test_ui.py`` turns into a failing test.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Dict, List

from ec.signals import Direction, DoorState

from .demo_system import STAFF_CARD, DemoSystem, resident

UP = Direction.UP
DOWN = Direction.DOWN

RESIDENT_12 = "04A1B2C3D4E5F6"       # lives on 12, may also visit 7
RESIDENT_9 = "0A0B0C0D"              # lives on 9
RESIDENT_16 = "1A2B3C4D"             # lives on 16

CREDENTIALS = [
    resident(RESIDENT_12, [7, 12]),
    resident(RESIDENT_9, [9]),
    resident(RESIDENT_16, [16]),
]


@dataclass
class Scenario:
    key: str
    title: str
    summary: str
    build: Callable[[], DemoSystem]


# ======================================================================
# 1. One passenger journey — the path of the build plan, section 04
# ======================================================================

def passenger_journey() -> DemoSystem:
    system = DemoSystem({1: 1, 2: 1, 3: 15, 4: 20, 5: 0}, CREDENTIALS)
    system.run(1.0)
    system.note("All cabs report in. Cabs 1 and 2 wait at the lobby, 3 at 15, 4 at 20.",
                "N-SAF-08")
    system.run(1.0)

    system.note("A resident on floor 7 presses UP. The request carries no destination.",
                "F-INT-01")
    system.call(7, UP)
    cab = system.assigned_cab(7, UP)
    system.note(f"Cabs 1 and 2 are both 6 floors away and idle; the lowest ID wins. "
                f"Cab {cab} is assigned within the same instant.",
                "F-DSP-04, F-DSP-06, F-DSP-25")
    system.run(4.0)
    system.note(f"Cab {cab} travels up floor by floor; displays follow every Floor Sensor report.",
                "F-CAB-11, F-CAB-20")

    system.wait_doors_open(cab, 7)
    system.note("Slowdown at the floor-7 point, stop, doors open. Arrival lantern lit, "
                "chime once for UP.", "F-CAB-13, F-CAB-23, F-DR-01")
    system.run(1.0)
    system.note("The resident steps in and presents a card: floors 7 and 12 unlock for 10 s.",
                "F-ACC-02, F-ACC-03")
    system.board(cab, 70.0, 12, card=RESIDENT_12)
    system.note("Floor 12 is selected: it joins the Pending Queue and its button lights.",
                "F-CAB-01, F-CAB-22")

    system.wait_until(lambda: system.sim.status(cab).door_state is DoorState.CLOSED)
    system.note("PERIOD TIME ends, the doors close and lock, and only then does the cab move.",
                "F-DR-02, F-DR-11, N-SAF-01")
    system.wait_doors_open(cab, 12)
    system.note("Arrival at 12: the floor-12 request leaves the queue and its lamp goes out.",
                "F-CAB-08")
    system.run(1.0)
    system.alight(cab, 70.0)
    system.note("The resident steps out. The cab closes its doors and goes idle at 12.",
                "F-CAB-12")
    system.wait_until(lambda: system.cabs[cab].idle
                      and system.sim.status(cab).door_state is DoorState.CLOSED)
    system.run(2.0)
    return system


# ======================================================================
# 2. A busy building — group dispatching with several calls
# ======================================================================

def busy_building() -> DemoSystem:
    system = DemoSystem({1: 1, 2: 1, 3: 12, 4: 20, 5: 0}, CREDENTIALS)
    system.run(1.0)
    system.note("Cabs 1 and 2 at the lobby, cab 3 at 12, cab 4 at 20. Three calls arrive at once.",
                "F-DSP-03")
    system.run(1.0)

    system.call(18, DOWN)
    system.call(3, UP)
    system.call(10, DOWN)
    system.note(f"DOWN at 18 goes to cab {system.assigned_cab(18, DOWN)} (2 floors). "
                f"UP at 3 goes to cab {system.assigned_cab(3, UP)} (tie with cab 2, lowest ID). "
                f"DOWN at 10 goes to cab {system.assigned_cab(10, DOWN)} (2 floors).",
                "F-DSP-04, F-DSP-05, F-DSP-06")

    cab_18 = system.assigned_cab(18, DOWN)
    cab_3 = system.assigned_cab(3, UP)
    cab_10 = system.assigned_cab(10, DOWN)

    system.wait_doors_open(cab_3, 3)
    system.board(cab_3, 75.0, 9, card=RESIDENT_9)
    system.note(f"At 3 a resident boards cab {cab_3} for floor 9.", "F-ACC-03, F-CAB-01")

    system.wait_doors_open(cab_10, 10)
    system.board(cab_10, 60.0, 0)
    system.note(f"At 10 a passenger boards cab {cab_10} for B1, a public floor: no card needed.",
                "F-ACC-01")

    system.wait_doors_open(cab_18, 18)
    system.board(cab_18, 80.0, 1)
    system.note(f"At 18 a passenger boards cab {cab_18} for the lobby.", "F-CAB-01")

    system.wait_until(lambda: system.cabs[cab_18].floor == 16 and
                      system.cabs[cab_18].direction is DOWN)
    system.call(12, DOWN)
    collector = system.assigned_cab(12, DOWN)
    system.note(f"DOWN at 12 while cab {cab_18} passes 16 going down. Cab {cab_10} is already "
                f"below 12 and cab {cab_3} travels up, so neither is eligible; idle cab 2 is "
                f"11 floors away. Cab {collector} collects the call on the same trip.",
                "F-DSP-08, F-DSP-09, F-DSP-11")
    system.wait_doors_open(collector, 12)
    system.board(collector, 65.0, 1)

    system.wait_doors_open(cab_3, 9)
    system.alight(cab_3, 75.0)
    system.wait_doors_open(cab_10, 0)
    system.alight(cab_10, 60.0)
    system.wait_doors_open(cab_18, 1)
    system.alight(cab_18, 145.0)
    system.note("Every passenger delivered; each cab goes idle where it stopped.",
                "F-CAB-12, F-DSP-16")
    system.wait_until(lambda: all(system.cabs[c].idle for c in (1, 2, 3, 4))
                      and all(system.sim.status(c).door_state is DoorState.CLOSED
                              for c in (1, 2, 3, 4)))
    system.run(2.0)
    return system


# ======================================================================
# 3. Emergency Stop on the way to a call — fault, reassignment, reset
# ======================================================================

def emergency_stop() -> DemoSystem:
    system = DemoSystem({1: 1, 2: 1, 3: 10, 4: 20, 5: 0}, CREDENTIALS)
    system.run(1.0)
    system.note("Cab 3 idles at 10, cab 4 at 20, cabs 1 and 2 at the lobby.")
    system.run(1.0)

    system.call(14, UP)
    first = system.assigned_cab(14, UP)
    system.note(f"UP at 14: cab {first} is nearest (4 floors) and sets off.", "F-DSP-04")
    system.run(3.0)

    system.sim.set_emergency_stop(first, True)
    system.note(f"Someone in cab {first} pulls the Emergency Stop. The cab stops at once and "
                f"leaves service.", "F-FLT-01, N-SAF-01")
    system.wait_until(lambda: system.assigned_cab(14, UP) not in (None, first), limit=5.0)
    second = system.assigned_cab(14, UP)
    system.note(f"Its call at 14 is reassigned to cab {second}, keeping the original press "
                f"time.", "F-DSP-14, F-FLT-03, F-DSP-25")

    system.wait_doors_open(second, 14)
    system.note(f"Cab {second} serves floor 14.", "F-CAB-23")
    system.run(8.0)

    system.sim.set_emergency_stop(first, False)
    system.note(f"The Emergency Stop is released, but cab {first} stays out of service: the "
                f"fault is latched.", "F-FLT-06, N-SAF-07")
    system.run(3.0)
    system.sim.staff_reset(first, STAFF_CARD)
    system.note(f"A staff member resets cab {first} with the staff key. It returns to service.",
                "F-FLT-06, F-FLT-08")
    system.run(3.0)

    system.call(10, DOWN)
    target = system.assigned_cab(10, DOWN)
    system.note(f"A new call, DOWN at 10, goes to cab {target}: back in service and the "
                f"nearest cab.", "F-DSP-04, F-FLT-06")
    system.wait_doors_open(target, 10)
    system.wait_until(lambda: system.sim.status(target).door_state is DoorState.CLOSED)
    system.run(2.0)
    return system


SCENARIOS: List[Scenario] = [
    Scenario("journey", "One passenger journey",
             "A resident on floor 7 travels to floor 12: call, assignment, travel, "
             "card, floor selection, arrival.", passenger_journey),
    Scenario("busy", "A busy building",
             "Several calls at once: nearest cab, idle tie-break, lowest ID, and a "
             "travelling cab collecting a call ahead.", busy_building),
    Scenario("emergency", "Emergency Stop and recovery",
             "A cab on its way to a call is stopped; the call is reassigned; a staff "
             "reset returns the cab to service.", emergency_stop),
]

BY_KEY: Dict[str, Scenario] = {s.key: s for s in SCENARIOS}
