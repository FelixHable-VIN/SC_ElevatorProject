"""Scripted demo scenarios, each recorded into one trace.

Every scenario plays passengers and staff against the whole EC
(:class:`ui.demo_system.DemoSystem`) and leaves captions in the trace for
the viewer. The EC decides everything; a scenario only presses buttons,
presents cards, changes the load and advances time, then waits for the
EC's reaction before the next step. A scenario that stops working raises
``TimeoutError``, which ``tests/test_ui.py`` turns into a failing test.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Dict, List

from ec.signals import Direction, DoorState, FaultKind, MotionState, OperatingMode, PowerEvent

from .demo_system import STAFF_CARD, UNEVEN_WEAR, DemoSystem, resident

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
    covers: str          # the use cases / requirement block it demonstrates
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


# ======================================================================
# 4. Doors — Close Door, reopening, Open Door held, nudging (UC-05, UC-06)
# ======================================================================

def door_operation() -> DemoSystem:
    system = DemoSystem({1: 1, 2: 5, 3: 12, 4: 20, 5: 0}, CREDENTIALS)
    system.note("Cab 3 idles at 12. A passenger on 9 calls it to go down to the lobby.",
                "F-INT-01")
    system.call(9, DOWN)
    cab = system.assigned_cab(9, DOWN)
    system.wait_doors_open(cab, 9)
    system.note(f"Cab {cab} opens at 9. PERIOD TIME (5 s) starts at \"doors fully open\".",
                "F-DR-01")
    system.board(cab, 70.0, 1)
    system.run(0.5)
    system.sim.press_close_door(cab)
    system.sim.press_close_door(cab, False)
    system.note("The passenger selects 1 and presses Close Door: the doors close as soon as "
                "DOOR MINIMUM OPEN TIME (3 s) has passed, not after the full PERIOD TIME.",
                "UC-05, F-DR-05")
    system.wait_entry("close_doors", cab)
    system.run(1.0)
    system.sim.set_doorway(cab, True)
    system.note("Someone steps into the doorway while the doors are closing. The Door Way "
                "Sensor reports it and the doors reopen at once.", "F-DR-06")
    system.run(0.5)
    system.sim.set_doorway(cab, False)
    system.wait_doors_open(cab, 9)
    system.run(0.5)
    system.sim.press_open_door(cab, True)
    system.note("A second passenger is running for the cab; the first holds Open Door. "
                "The doors stay open for as long as the button is held.", "UC-06, F-DR-03")
    system.run(9.0)
    system.board(cab, 80.0)
    system.sim.press_open_door(cab, False)
    system.note("Button released: PERIOD TIME runs again from the release, then the doors "
                "close and the cab leaves.", "F-DR-03, F-DR-02")
    system.wait_doors_open(cab, 1)
    system.alight(cab, 150.0)
    system.run(1.0)
    system.sim.set_doorway(cab, True)
    system.note("At the lobby a trolley is left in the doorway.", "F-DR-07")
    system.wait_entry("close_doors_nudging", cab)
    system.note("After 20 s of obstruction the EC sounds the buzzer, shows a message and "
                "closes the doors slowly (nudging).", "F-DR-07, F-DR-08")
    system.run(1.5)
    system.sim.set_doorway(cab, False)
    system.note("The trolley is moved; the nudging close completes and the buzzer stops.",
                "F-DR-08")
    system.wait_doors_closed(cab)
    system.run(2.0)
    return system


# ======================================================================
# 5. Floor access control (UC-15)
# ======================================================================

def floor_access() -> DemoSystem:
    system = DemoSystem({1: 1, 2: 5, 3: 12, 4: 20, 5: 0}, CREDENTIALS)
    system.note("Floors B1 and 1 are public; every other floor needs a card that lists it.",
                "F-ACC-01")
    system.call(3, UP)
    cab = system.assigned_cab(3, UP)
    system.wait_doors_open(cab, 3)
    system.board(cab, 70.0, 12)
    system.note(f"A visitor boards cab {cab} at 3 and presses 12 without a card: refused, "
                f"with a message and no lamp.", "F-ACC-05")
    system.run(1.5)
    system.sim.present_card(cab, "DEADBEEF")
    system.run(0.5)
    system.select(cab, 12)
    system.note("An unknown card unlocks nothing: 12 is refused again.", "F-ACC-02, F-ACC-04")
    system.run(1.5)
    system.sim.present_card(cab, RESIDENT_12)
    system.run(0.5)
    system.note("A resident card for floors 7 and 12 unlocks exactly those floors for "
                "CARD UNLOCK TIME (10 s).", "F-ACC-02, F-ACC-03")
    system.select(cab, 9)
    system.select(cab, 12)
    system.select(cab, 0)
    system.note("9 is not on the card and stays dark; 12 is registered; B1 is public and "
                "needs no card at all.", "F-ACC-03, F-ACC-01, F-CAB-01")
    system.wait_doors_open(cab, 12)
    system.note("Each check is logged with the credential id only, nothing more.",
                "F-ACC-11")
    system.run(1.0)
    system.select(cab, 7)
    system.note("Long after the 10 s unlock, 7 is refused: the card must be presented again.",
                "F-ACC-07")
    system.run(1.0)
    system.alight(cab, 70.0)
    system.wait_entry("NUISANCE_CALLS_CANCELLED", cab)
    system.note("The visitor got out at 12. With the cab empty when the doors close, the "
                "B1 stop left behind is cancelled as a nuisance call.", "F-CAB-09")
    system.wait_idle(cab)
    system.run(2.0)
    return system


# ======================================================================
# 6. Overload (F-OVL)
# ======================================================================

def overload() -> DemoSystem:
    system = DemoSystem({1: 1, 2: 5, 3: 12, 4: 20, 5: 0}, CREDENTIALS)
    system.call(8, DOWN)
    cab = system.assigned_cab(8, DOWN)
    system.note(f"DOWN at 8: cab {cab} comes to collect a group heading for the lobby.",
                "F-DSP-04")
    system.wait_doors_open(cab, 8)
    system.board(cab, 1100.0, 1)
    system.note("Fifteen people squeeze in: 1,100 kg against a MAXIMUM WEIGHT of 1,000 kg. "
                "OVERLOAD is shown, the buzzer sounds and the doors stay open.",
                "F-OVL-01, F-OVL-02, F-DR-09")
    system.run(7.0)
    system.note("PERIOD TIME has long passed, but the cab cannot close or move while "
                "overloaded.", "N-SAF-01, F-OVL-02")
    system.run(6.0)
    system.alight(cab, 350.0)
    system.note("Some step out: 750 kg. The condition clears, the buzzer stops and normal "
                "door closing resumes.", "F-OVL-04")
    system.wait_doors_open(cab, 1)
    system.note("At the lobby everyone steps out and the cab goes idle.", "F-DR-01, F-CAB-12")
    system.alight(cab, 750.0)
    system.wait_idle(cab)
    system.run(2.0)
    return system


# ======================================================================
# 7. Equipment fault and the alarm bell (UC-10)
# ======================================================================

def fault_and_alarm() -> DemoSystem:
    system = DemoSystem({1: 1, 2: 5, 3: 12, 4: 20, 5: 0}, CREDENTIALS)
    system.call(18, DOWN)
    cab = system.assigned_cab(18, DOWN)
    system.note(f"Cab {cab} sets off from 20 to collect DOWN at 18.", "F-DSP-04")
    system.wait_doors_open(cab, 18)
    system.board(cab, 75.0, 1)
    system.wait_until(lambda: system.cabs[cab].floor == 14)
    system.sim.inject_fault(cab, FaultKind.EQUIPMENT_FAULT, "drive overheated")
    system.note(f"Near 14 the drive reports a fault. Cab {cab} stops between floors and leaves "
                f"service; its floor stops are cancelled and a staff alert goes out. The cab "
                f"shows OUT OF SERVICE - PRESS ALARM FOR ASSISTANCE.",
                "F-FLT-01, F-FLT-04, F-FLT-07, F-ALM-03")
    system.run(3.0)
    system.sim.press_alarm(cab, True)
    system.note("The trapped passenger holds the alarm button: the bell rings for as long "
                "as it is held, whatever the condition of the cab. It moves nothing and resets "
                "nothing.", "UC-10, F-CAB-27, F-ALM-01, F-ALM-02")
    system.run(3.0)
    system.sim.press_alarm(cab, False)
    system.run(4.0)
    system.sim.clear_fault(cab)
    system.note("A technician repairs the drive. The fault is latched: the cab stays out of "
                "service until a staff reset.", "F-FLT-06, N-SAF-07")
    system.run(3.0)
    system.sim.staff_reset(cab, STAFF_CARD)
    system.note("Staff reset at the cab: it returns to service. The fault cancelled its "
                "floor stops, so the passenger presses 1 again.", "F-FLT-06, F-FLT-08")
    system.run(3.0)
    system.select(cab, 1)
    system.wait_doors_open(cab, 1)
    system.alight(cab, 75.0)
    system.wait_idle(cab)
    system.run(2.0)
    return system


# ======================================================================
# 8. HOLD and back to AUTO (UC-04, UC-09)
# ======================================================================

def hold_mode() -> DemoSystem:
    system = DemoSystem({1: 1, 2: 5, 3: 12, 4: 20, 5: 0}, CREDENTIALS)
    system.sim.turn_mode_key(2, OperatingMode.HOLD)
    system.note("A resident is moving furniture out of floor 5. Staff turn cab 2's key to "
                "HOLD: it leaves group service and its doors open and stay open.",
                "UC-04, F-MOD-10, F-CAB-25")
    system.run(3.0)
    system.call(6, UP)
    other = system.assigned_cab(6, UP)
    system.note(f"A call at 6, one floor away from cab 2, goes to cab {other} instead: a "
                f"cab in HOLD takes no hall calls.", "F-MOD-13")
    system.run(8.0)
    system.board(2, 120.0, 0)
    system.note("Loaded, the mover selects B1. The doors close only now, and the cab goes "
                "straight there with no intermediate stops.", "F-MOD-15")
    system.wait_doors_open(2, 0)
    system.note("At B1 the doors open and stay open: no PERIOD TIME in HOLD.", "F-MOD-14")
    system.run(10.0)
    system.alight(2, 120.0)
    system.sim.turn_mode_key(2, OperatingMode.AUTO)
    system.note("Done. Staff turn the key back to AUTO: normal door timing resumes and "
                "cab 2 rejoins group dispatching.", "UC-09, F-MOD-03")
    system.wait_doors_closed(2)
    system.run(1.0)
    system.call(2, UP)
    system.note(f"The next call, UP at 2, goes to cab {system.assigned_cab(2, UP)}: back "
                f"in group service and the nearest cab.", "F-DSP-04")
    system.wait_idle()
    system.run(2.0)
    return system


# ======================================================================
# 9. SERVICE: recall and back to AUTO (UC-07, UC-08, UC-09)
# ======================================================================

def service_mode() -> DemoSystem:
    system = DemoSystem({1: 1, 2: 5, 3: 12, 4: 20, 5: 0}, CREDENTIALS)
    system.call(16, UP)
    cab = system.assigned_cab(16, UP)
    system.note(f"Cab {cab} heads up to serve UP at 16.", "F-DSP-04")
    system.wait_until(lambda: system.cabs[cab].floor == 13)
    system.sim.turn_mode_key(cab, OperatingMode.SERVICE)
    system.note(f"A technician turns cab {cab}'s key to SERVICE. The cab is removed from "
                f"group service at once.", "UC-08, F-MOD-20")
    after = system.assigned_cab(16, UP)
    system.note(f"Its call at 16 is reassigned to cab {after}.", "F-MOD-23, F-DSP-14")
    system.wait_doors_open(cab)
    system.note(f"Cab {cab} is recalled to the next reachable floor, "
                f"{system.cabs[cab].floor}, and parks with its doors open.",
                "UC-07, F-MOD-22")
    system.run(3.0)
    system.select(cab, 3)
    system.note("Floor buttons and the card reader are ignored in SERVICE: the cab is "
                "under staff control.", "F-MOD-24, F-ACC-10")
    system.wait_doors_open(after, 16)
    system.run(10.0)
    system.sim.turn_mode_key(cab, OperatingMode.AUTO)
    system.note(f"Work done: back to AUTO. Cab {cab} closes its doors and is available to "
                f"the dispatcher again.", "UC-09, F-MOD-25, F-MOD-03")
    system.wait_idle()
    system.call(12, DOWN)
    system.note(f"DOWN at 12 now goes to cab {system.assigned_cab(12, DOWN)}.", "F-DSP-04")
    system.wait_idle()
    system.run(2.0)
    return system


# ======================================================================
# 10. Fire evacuation (UC-12, UC-07)
# ======================================================================

def fire_evacuation() -> DemoSystem:
    system = DemoSystem({1: 3, 2: 9, 3: 12, 4: 20, 5: 0}, CREDENTIALS)
    system.sim.inject_fault(4, FaultKind.DOOR_FAULT, "door operator")
    system.note("Cab 4 at 20 already has a door fault and is out of service.",
                "F-FLT-01")
    system.call(15, UP)
    system.board(2, 70.0)
    system.select(2, 0)
    system.run(4.0)
    system.sim.set_fire_alarm(True)
    system.note("The Fire Alarm System signals a fire. Every Elevator Request and floor "
                "stop is cancelled and passenger buttons stop working.",
                "UC-12, F-FIR-01, F-FIR-02")
    system.run(1.0)
    system.note("Every healthy cab is recalled to the FIRE RECALL FLOOR (1) without "
                "intermediate stops, the goods cab included. Cab 3, moving up, first stops "
                "at its next reachable floor with the doors closed, then reverses.",
                "UC-07, F-FIR-03, F-FIR-04")
    system.run(2.0)
    system.note("Cab 4 cannot be recalled: it shows FIRE RECALL BLOCKED instead.",
                "F-FIR-07")
    system.wait_until(lambda: all(
        system.cabs[c].floor == 1 and system.door(c) is DoorState.OPEN for c in (1, 2, 3, 5)))
    system.note("All recalled cabs are parked at 1 with the doors open, for the fire "
                "service.", "F-FIR-05")
    system.run(5.0)
    system.call(10, DOWN)
    system.note("A landing call during the fire is refused.", "F-FIR-01")
    system.run(5.0)
    system.sim.set_fire_alarm(False)
    system.note("The alarm clears, but nothing returns to service on its own: the fire "
                "override holds until an authorised staff reset.", "F-FIR-08, N-SAF-07")
    system.run(5.0)
    system.sim.staff_reset(None, STAFF_CARD)
    system.note("Staff reset the fire override. Cabs 1, 2, 3 and 5 resume ordinary "
                "service; cab 4 still has its own latched door fault.", "F-FIR-08, F-FLT-08")
    system.run(8.0)
    system.sim.clear_fault(4)
    system.run(1.0)
    system.sim.staff_reset(4, STAFF_CARD)
    system.note("Cab 4 is repaired and reset at the cab.", "F-FLT-06, F-FLT-08")
    system.wait_entry("DOOR_CHECK_PASSED", 4)
    system.note("One full door cycle proves the doors work before the cab is released.",
                "F-FLT-09")
    system.run(1.0)
    system.call(18, DOWN)
    system.note(f"DOWN at 18 goes to cab {system.assigned_cab(18, DOWN)}: everything is back "
                f"in ordinary service.", "F-DSP-04, N-SAF-07")
    system.wait_idle()
    system.run(2.0)
    return system


# ======================================================================
# 11. Turn ON and Turn OFF (UC-13, UC-14)
# ======================================================================

def turn_on_off() -> DemoSystem:
    system = DemoSystem({1: 1, 2: 5, 3: 12, 4: 20, 5: 0}, CREDENTIALS, turn_on=False)
    system.note("The EC starts OFF. A landing call is refused.", "F-SYS-04")
    system.call(8, UP)
    system.run(2.0)
    system.sim.turn_power_key(True)
    system.note("Staff turn the system key ON: the parameters are validated, the "
                "credential table loaded, every cab starts in AUTO.",
                "UC-13, F-SYS-01, F-SYS-02, F-MOD-01")
    system.run(1.0)
    system.call(16, UP)
    cab = system.assigned_cab(16, UP)
    system.note(f"Service has started: UP at 16 goes to cab {cab}.", "F-SYS-03")
    system.wait_until(lambda: system.cabs[cab].floor == 14)
    system.sim.turn_power_key(False)
    system.note(f"Staff turn the key OFF while cab {cab} is on its way. Every Elevator "
                f"Request is cancelled and recorded; idle cabs park where they are.",
                "UC-14, F-SYS-04, F-SYS-05")
    system.wait_doors_open(cab)
    system.note(f"Cab {cab} parks at its next scheduled stop, {system.cabs[cab].floor}, "
                f"and opens to let anyone out.", "F-SYS-04, F-SYS-08")
    system.run(2.0)
    system.select(cab, 9)
    system.note("Floor buttons are refused while OFF.", "F-SYS-04")
    system.wait_doors_closed(cab)
    system.run(2.0)
    system.sim.press_open_door(cab)
    system.sim.press_open_door(cab, False)
    system.note("Open Door still works for a parked cab, so nobody is ever shut in.",
                "F-SYS-08, F-DR-03")
    system.wait_idle()
    system.run(3.0)
    system.sim.turn_power_key(True)
    system.note("ON again. Nothing from before the shutdown is restored.", "UC-13, F-SYS-07")
    system.run(1.0)
    system.call(10, DOWN)
    system.wait_idle()
    system.run(2.0)
    return system


# ======================================================================
# 12. Power events (UC-16) — declared gap
# ======================================================================

def power_events() -> DemoSystem:
    system = DemoSystem({1: 1, 2: 5, 3: 12, 4: 20, 5: 0}, CREDENTIALS)
    system.call(16, UP)
    cab = system.assigned_cab(16, UP)
    system.note(f"Cab {cab} heads for UP at 16.", "F-DSP-04")
    system.run(5.0)
    system.sim.send_power_event(PowerEvent.MAIN_POWER_LOST)
    system.note("Main power fails. Insufficient power is a movement-inhibiting condition: "
                "a moving cab stops at its next floor and no call can be served.",
                "UC-16, N-SAF-01, Table 3.5")
    system.wait_until(lambda: system.sim.status(cab).motion is MotionState.STOPPED)
    system.run(1.0)
    system.note(f"Cab {cab} has stopped at {system.cabs[cab].floor} and keeps its doors "
                f"closed. Opening them and evacuating belong to the F-PWR block that Phase 2 "
                f"leaves out.", "F-PWR-04: declared gap (D-7)")
    system.run(3.0)
    system.sim.send_power_event(PowerEvent.BACKUP_POWER_ON)
    system.note("Backup power comes on. Evacuation on backup power (one cab at a time to "
                "the nearest floor) is a declared gap of Phase 2 (work log D-7): the EC "
                "recognises the event and holds every cab where it is.",
                "F-PWR-02 to F-PWR-09: declared gap (D-7)")
    system.run(8.0)
    system.sim.send_power_event(PowerEvent.MAIN_POWER_RESTORED)
    system.note(f"Main power returns and the EC simply resumes. Every cab hears it before "
                f"the dispatcher chooses, so the call at 16 goes to the nearest cab, "
                f"{system.assigned_cab(16, UP)}. The recovery reset the SRS asks for is part "
                f"of the gap.", "F-DSP-04, question 43; F-PWR-08: declared gap (D-7)")
    system.wait_idle(limit=240.0)
    system.run(2.0)
    return system


# ======================================================================
# 13. Wear balancing: the new NFR (N-WEAR-02, F-DSP-31, F-DSP-32)
# ======================================================================

def wear_balancing() -> DemoSystem:
    system = DemoSystem({1: 1, 2: 5, 3: 12, 4: 20, 5: 0}, CREDENTIALS, wear=UNEVEN_WEAR)
    floors = system.ec.wear.distances()
    system.note(f"Three weeks into the wear period. Cab 1 has travelled {floors[1]} floors, "
                f"cab 2 only {floors[2]}: a spread of {system.ec.wear.spread():.1%}, above "
                f"the 2 % a month the new requirement allows.",
                "N-WEAR-01, N-WEAR-02, docs/nfr-wear-balancing.md")
    system.run(2.0)
    system.call(2, UP)
    system.note(f"UP at 2. Cab 1 is one floor away, cab 2 three. The spread is above 1.5 %, "
                f"so balancing switches on and the call goes to cab "
                f"{system.assigned_cab(2, UP)}: the least travelled cab no more than 4 "
                f"floors farther than the nearest.", "F-DSP-32, WEAR_DETOUR_LIMIT")
    system.wait_doors_open(2, 2)
    system.board(2, 75.0, 7, card=RESIDENT_12)
    system.note("The resident rides to 7. Every floor cab 2 passes adds to its counter, "
                "and the spread closes.", "N-WEAR-01")
    system.wait_doors_open(2, 7)
    system.alight(2, 75.0)
    system.run(6.0)
    system.call(16, DOWN)
    system.note(f"DOWN at 16: cabs 3 and 4 are both four floors away and idle, a tie. The "
                f"SRS gives ties to the lowest cab ID, cab 3; the wear counters decide "
                f"first, so it goes to cab {system.assigned_cab(16, DOWN)}, which has "
                f"travelled less.", "F-DSP-31, F-DSP-06")
    system.wait_doors_open(4, 16)
    system.run(8.0)
    floors = system.ec.wear.distances()
    system.note(f"Counters now: " + ", ".join(f"cab {c} {floors[c]}" for c in (1, 2, 3, 4))
                + f" floors; spread {system.ec.wear.spread():.1%}. Balancing stays on until "
                f"the spread is down to 1 %, and never relaxes eligibility or delays a call.",
                "F-DSP-32, F-DSP-01")
    system.wait_idle()
    system.run(2.0)
    return system


SCENARIOS: List[Scenario] = [
    Scenario("journey", "One passenger journey", "UC-01 · UC-02 · UC-03 · UC-15",
             "A resident on floor 7 travels to floor 12: call, assignment, travel, "
             "card, floor selection, arrival.", passenger_journey),
    Scenario("busy", "A busy building", "UC-02 · F-DSP",
             "Several calls at once: nearest cab, idle tie-break, lowest ID, and a "
             "travelling cab collecting a call ahead.", busy_building),
    Scenario("doors", "Doors", "UC-05 · UC-06",
             "Close Door, reopening on the doorway sensor, Open Door held, and nudging "
             "after a long obstruction.", door_operation),
    Scenario("access", "Floor access cards", "UC-15",
             "Public floors, a refused floor, an unknown card, a resident card and its "
             "10-second unlock.", floor_access),
    Scenario("overload", "Overload", "F-OVL",
             "Too much weight: message, buzzer, doors held open; clears when people "
             "step out.", overload),
    Scenario("emergency", "Emergency Stop and recovery", "UC-11",
             "A cab on its way to a call is stopped; the call is reassigned; a staff "
             "reset returns the cab to service.", emergency_stop),
    Scenario("alarm", "Fault and the alarm bell", "UC-10 · F-FLT",
             "A drive fault strands a passenger between floors; the alarm bell, repair "
             "and staff reset.", fault_and_alarm),
    Scenario("hold", "HOLD mode", "UC-04 · UC-09",
             "A cab held for moving furniture: no hall calls, doors stay open, direct "
             "trip; back to AUTO.", hold_mode),
    Scenario("service", "SERVICE mode", "UC-07 · UC-08 · UC-09",
             "A cab taken out of service mid-trip: its call reassigned, recall to the "
             "next floor; back to AUTO.", service_mode),
    Scenario("fire", "Fire evacuation", "UC-12 · UC-07",
             "Fire alarm: everything cancelled, healthy cabs recalled to floor 1, a "
             "faulted cab blocked, staff reset.", fire_evacuation),
    Scenario("onoff", "Turn ON and Turn OFF", "UC-13 · UC-14",
             "The system starts OFF, is turned ON, and is turned OFF mid-trip: requests "
             "cancelled, cab parks.", turn_on_off),
    Scenario("power", "Power loss (declared gap)", "UC-16",
             "Main power fails and returns. Cabs stop; backup evacuation is not part of "
             "Phase 2 (D-7).", power_events),
    Scenario("wear", "Wear balancing (new NFR)", "N-WEAR-02 · F-DSP-31 · F-DSP-32",
             "Uneven floor counters: balancing sends a slightly farther cab, and a tie "
             "goes to the least travelled cab.", wear_balancing),
]

BY_KEY: Dict[str, Scenario] = {s.key: s for s in SCENARIOS}
