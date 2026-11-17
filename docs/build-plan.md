<!-- Snapshot of the Team 4 Phase 2 build plan artifact
     https://claude.ai/code/artifact/957ebe8a-a02a-4da0-92fb-85da29befbd0
     taken 2026-11-11. The live page may change; re-export if it does. -->

COMP2030 · Phase 2 · Team 4

# Group Elevator Controller

Architecture, scope and work packages for the implementation phase. We are building the SRS written by Group 1: a controller for five cabs in a 25-floor residential tower, delivered as a software simulation.

Deadline  
17 Nov

Tests green  
473

Packages merged  
4 / 6

Deliverables  
2

> **Status is tracked in `docs/work-log.md`.** The numbers above are a
> snapshot; the log carries the timeline, the decisions and what is open.

01

## What we submit

Two artefacts, both due 17 November. Late submission is not accepted.

### Implementation and demo

- A running simulation of the Group Elevator Controller. Judged by what we can show working, not by how many requirement IDs appear in the code.
- A scripted demo covering one full passenger journey plus the safety and emergency behaviour. Rehearsed, not improvised.
- Every team member able to explain the module they own. The Q&A is individual. AI-assisted development is encouraged; treating it as a black box is not.

### SRS review report

- Weaknesses, ambiguities, inconsistencies and missing requirements we found in the Group 1 SRS.
- Which of them we addressed, and how we resolved each one.
- Features we added, changed or removed, each with a justification. Constructive in tone. The goal is a better system, not a fault list.

**The report is half written already.** Our eight open questions in `docs/open-questions.md` cover section 1 in the depth required. What they still need is the shift from question to decision: “which requirement wins?” must become “we chose X because Y, implemented in Z.” An open question with no decision behind it only counts half.

02

## Two rules nobody breaks

Both are cheap to honour and expensive to repair. Every pull request is reviewed against them.

### No real clock outside `ec/clock.py`

No `time.time()`, no `time.sleep()`, no `datetime.now()` anywhere else. The SRS asks for 60-minute runs and rush-hour windows tied to times of day; with a virtual clock those finish in milliseconds and give the same answer every run.

### The controller never imports the simulator

It depends only on `ElevatorEquipment` and `EquipmentObserver`. That is what lets a user interface, or one day real hardware, take the simulator's place without the controller noticing (N-CON-08).

03

## Architecture

Five layers. Everything crosses the middle one, and the middle one is the only place where the controller meets the outside world.

_[Architecture diagram omitted — see the module table below.]_

The clock sits underneath all of it: the simulator schedules every sensor report on `SimulationClock`, and tests advance time explicitly. Nothing in the diagram polls, sleeps or runs a loop of its own.

| Module        | Responsibility                           | Requirements         | Status |
|---------------|------------------------------------------|----------------------|--------|
| clock.py      | Virtual time, deterministic event queue  | N-PERF-01/02         | done   |
| config.py     | Table 6 parameters with range validation | F-SYS-01, N-CON-07   | done   |
| signals.py    | Floor indices, directions, signal types  | DEC-01, DEC-21       | done   |
| equipment.py  | The boundary: commands out, signals in   | 3.1.1 – 3.1.4        | done   |
| simulator.py  | Simulated equipment, fault injection     | F-INT-12/13 (ours)   | done   |
| recorder.py   | Response-time evidence                   | N-PERF-01            | done   |
| render.py     | Text view for debugging                  | —                    | done   |
| doors.py      | Door state machine, five states          | F-DR-01–11, F-FLT-02 | done   |
| cab.py        | Pending Queue, travel, stopping          | F-CAB-01–26          | done   |
| safety.py     | Movement guard, faults, sensor failure   | N-SAF, F-FLT, F-SEN  | done   |
| dispatcher.py | Which cab serves which hall call         | F-DSP-01–15          | done   |
| access.py     | Credentials and permitted floors         | F-ACC-01–13          | done   |
| conditions.py | Overriding conditions, fire recall       | F-EM, F-FIR, F-OVL   | done   |
| eventlog.py   | Append-only log, staff alerts            | N-SEC-04/05          | review |
| controller.py | Event routing, modes, precedence         | F-SYS, F-MOD         | review |
| wear.py       | Floors per cab, wear balancing (new NFR) | N-WEAR, F-DSP-31/32  | review |

04

## One passenger journey

A resident on floor 7 travels to floor 12. This is the path the demo follows, and it shows which module owns each step — which is also how the work packages were cut.

Passenger presses UP at floor 7 controller.pyF-INT-01

The request carries a floor and a direction, never a destination. A repeated press does not create a second request.

The dispatcher picks exactly one cab dispatcher.pyF-DSP-01–06

Eligible cabs only; nearest by floor distance; ties go to an idle cab, then to the lowest cab ID. Within 1 second of the press.

The safety guard clears the move safety.pyN-SAF-01

Doors closed and locked, load valid and within limit, position valid, power sufficient, no movement-inhibiting condition. Every one of them, every time.

Cab 2 travels, floor by floor cab.pyF-CAB-11, F-CAB-17

The Floor Sensor reports each floor; displays update within 0.5 s. The cab keeps its direction while stops remain ahead.

Slowdown point for floor 7 → slow down, then stop cab.pyF-CAB-13, F-CAB-18

A stop decided after the slowdown point is passed cannot be served on this trip; the request stays pending.

Doors open, arrival chime, 5 seconds doors.py ✓F-DR-01, F-CAB-23

PERIOD TIME counts from the “doors fully open” signal. Once up for an UP trip, twice for DOWN.

Card presented inside the cab access.pyF-ACC-02/03

Checked against the CREDENTIAL TABLE within 0.5 s; permitted floors unlock for 10 s. B1 and floor 1 need no card.

Floor 12 selected and registered cab.pyF-CAB-01

Added to that cab's Pending Queue, lamp lit within 0.5 s. A non-permitted floor is refused with a message and no lamp.

Doors close, cab travels to 12, doors open doors.py ✓ · cab.pyF-DR-02, F-CAB-08

On opening, the floor-12 request leaves the queue and its lamp goes out.

Every step above is recorded eventlog.pyN-SEC-04

Append-only, each record carrying a sequence number and the hash of the one before it.

05

## What beats what

Table 3.5 of the SRS is the single most useful thing in the document. Fire, power loss and faults are not extra operating modes — there are only ever three of those — they are conditions that override. We implement this as one filter in front of the normal logic, not as special cases scattered through it.

1

#### Movement-inhibiting conditions

Emergency Stop, invalid safety signal, sensor or door fault, overload, insufficient power. Beats everything below, fire recall included.

2

#### Fire alarm

Recall to floor 1, park with doors open. Beats Turn OFF, staff modes and all ordinary service.

3

#### Main power loss, backup operation

Stop, then evacuate to the nearest reachable floor, one cab at a time.

4

#### Turn OFF

Each moving cab parks at its next scheduled stop.

5

#### Staff mode request

SERVICE, HOLD, AUTO. Applied only when no condition above is active; otherwise rejected outright, never queued.

6

#### Ordinary service

Dispatching, rush hour, lobby parking.

**The rule that makes recovery safe.** A cab returns to rank 6 only when no rank 1 to 3 condition is active, every latched condition has been cleared by an authorised staff reset, and any system-level reset after a fire or power event has arrived. Clearing one condition never releases a cab while another remains (N-SAF-07).

06

## Ten stages, each one runnable

The order is not arbitrary. Dispatching is the interesting part but depends on everything beneath it; interlocks come early because retrofitting them touches every line written before; the interface comes last so that logic cannot leak into it.

01 Simulation harness clock, boundary, simulator, recorder, text view done · 83

02 Door state machine F-DR-01 – F-DR-11, F-FLT-02 done · 48

03 Single cab in AUTO F-CAB-01 – F-CAB-26 WP-1

04 Safety interlocks and faults N-SAF-01 – 09, F-FLT, F-SEN WP-2

05 Group dispatching F-DSP-01 – 15, 23 – 25 WP-3

06 Overriding conditions, fire recall F-EM, F-FIR, F-OVL, F-ALM WP-5

07 Floor access control F-ACC-01 – 13 WP-4

08 Event log, Turn ON / OFF F-SYS-01 – 08, N-SEC-04/05 WP-6

09 Rush hour, zones, express return F-DSP-16 – 22, 26, 29, 30 cut

10 Graphical user interface text view stands in cut

07

## What we leave out, and why

The SRS holds roughly 145 requirements, about 115 of them Vital. All of it is a multi-month job. A gap we declare costs little; a Vital requirement quietly missing costs a lot. Each line below goes into section 3 of the review report.

### Removed

- **Rush-hour operation** — direction allocation, zone sectoring, express return, idle scavenging, lobby parking. Almost entirely *Desirable* in the SRS itself, and carrying two of our findings: the zones never affect eligibility, and a Vital requirement (F-DSP-02) depends on Desirable ones.
- **Power failure and backup evacuation** vital Declared as a gap, with the condition-precedence slot left in place so it can be added without rework.
- **Voice announcements, nudging beyond one attempt** *Desirable*, no effect on any other behaviour.

### Added

- **A test-control interface** F-INT-12 and F-INT-13 are referenced by the traceability matrix and by N-PERF-01 but never defined. Without them no acceptance criterion in Section 3 can be executed, so we specified and built them.
- **A controllable simulation clock** DEC-26 says only “local clock”. The 60-minute runs of Table 3.7 and the 0.2 s response limits need time we can advance.
- **Press and release semantics for buttons** F-DSP-28 and F-CAB-05 require a held button; Table 4 defines no release event.

08

## Work packages

Cut along module boundaries, so two people rarely touch the same file. One owner and one named reviewer each. WP-3, WP-4, WP-5 and WP-6 start today; WP-2 needs the interface from WP-1, not its implementation.

WP-1 · CRITICAL PATH

### Cab movement and queue

**Member 1** · review: Member 6

File**ec/cab.py**

CoversF-CAB-01–09 Pending Queue and floor stop requests, F-CAB-10–19 travel, slowdown, levelling, F-CAB-20–26 displays and indicators

Needsdoors.py (done). Calls `is_ready_to_move()` before every move.

BlocksWP-2, WP-3, WP-5

Done when One cab accepts floor selections, serves them in travel order, reverses only when nothing remains ahead, and goes idle. About 40 tests.

WP-2

### Safety guard, faults, sensors

**Member 2** · review: Member 1

File**ec/safety.py**

CoversN-SAF-01–09, F-FLT-01–09 faults and staff reset, F-SEN-01–05 sensor failure

NeedsWP-1's interface only. Design and test it against the simulator first.

ShapeOne function every move and door command passes through. No bypass path exists.

Done when Each prerequisite of N-SAF-01 can be falsified separately and no move command is issued in any case. Latched conditions survive their trigger clearing. About 30 tests.

WP-3 · START NOW

### Group dispatching

**Member 3** · review: Member 2

File**ec/dispatcher.py**

CoversF-DSP-01–15, F-DSP-23–25. No rush hour, no zones.

NeedsNothing. It reasons over cab state objects, which can be stubbed.

WatchPress-time order, reassignment keeping the original press time, re-evaluation whenever a cab frees up.

Done when The four worked examples in SRS 3.2.2.5 run as tests and pass unmodified. About 30 tests.

WP-4 · START NOW

### Floor access control

**Member 4** · review: Member 5

File**ec/access.py**

CoversF-ACC-01–13, N-SEC-02/03

NeedsNothing. Fully independent of the rest.

WatchThe union of several cards (F-ACC-08), failing secure with no table (F-ACC-12), and that a check never blocks a passenger from leaving.

Done when A credential unlocks only its floors, only for CARD UNLOCK TIME, and every check is recorded with nothing but the credential id. About 25 tests.

WP-5 · START NOW

### Overriding conditions

**Member 5** · review: Member 3

File**ec/conditions.py**

CoversF-EM-01–06 and Table 3.5, F-FIR-01–08 fire recall, F-OVL-01–04, F-ALM-01–03

NeedsNothing to start: the precedence table is pure logic over a set of active conditions.

ShapeBuild the six ranks first, fire recall second. Every condition is held independently; clearing one never clears another.

Done when Fire recall brings healthy cabs to floor 1 with doors open, a faulted cab shows FIRE RECALL BLOCKED instead, and nothing returns to service without a staff reset. About 30 tests.

WP-6 · INTEGRATOR

### Controller, log, report, demo

**Member 6** · review: Member 4

Files**ec/controller.py**, **ec/eventlog.py**, **docs/srs-review.md**

CoversF-SYS-01–08 Turn ON / OFF, F-MOD mode switching, N-SEC-04/05 log and staff alerts, plus the review report

NeedsThe report needs nothing. The controller grows as the other packages land.

WatchThe controller routes and arbitrates; it holds no elevator logic of its own.

Done when Turn ON loads the parameters and starts service within 10 s, the log survives a restart and detects tampering, the review report covers all three required sections, and the demo script runs start to finish. About 25 tests.

09

## Seven days

Midterms run through this week, so the plan assumes nobody has a full day. Two hard gates: nothing new after Sunday, nothing unrehearsed on Tuesday.

Tue 10 Nov **Kickoff.** Names are assigned to the six slots. Everyone reads this page and their package. WP-3, WP-4, WP-5, WP-6 branch and start. WP-1 branches and starts.

Wed 11 – Thu 12 **Core build.** WP-1 lands the Pending Queue and travel. Everyone else builds against the simulator. First pull requests reviewed the same day they open.

Fri 13 Nov **Gate: WP-1 merged.** WP-2 starts against the real interface. WP-3 integrates with real cabs instead of stubs.

Sat 14 Nov WP-2 and WP-5 land. Member 6 wires the controller and runs the first end-to-end passenger journey.

Sun 15 Nov **Gate: feature freeze.** Every pull request merged or abandoned. Nothing new after today. Whatever is not in `main` is a declared gap in the report.

Mon 16 Nov Demo rehearsal, twice, start to finish. Report finalised. Each member writes three sentences on the module they own and can answer questions about it.

Tue 17 Nov **Submit.** Implementation, demo and review report.

10

## Shape of the review report

Three sections, in the order the brief asks for them. Each finding carries a requirement ID, the SRS location, our decision and the test that proves it. Constructive throughout: the SRS is above average, and the findings are places where it needs sharpening, not evidence of poor work.

#### What we found

Eight findings, sorted by severity: an undefined reference (F-INT-12/13), a direct contradiction (F-DSP-16 against F-DSP-30), a requirement with no effect (zone sectoring), a priority inversion (Vital F-DSP-02 resting on Desirable requirements), a missing signal definition (button press and release), a goal that conflicts with its own method (N-PERF-05 against F-DSP-04), and two door ambiguities already resolved in code.

#### What we decided

One decision per finding, each naming the alternative we rejected and why. Four of the eight are contradictions where one of two acceptance criteria must fail whatever we do — that is the strongest evidence in the report, so state it plainly and without triumph.

#### What we changed

Added: the test-control interface, the simulation clock, button press/release. Removed: rush-hour operation, power failure handling, a handful of Desirable extras. Each with the SRS's own priority label as the justification where one exists, and an honest “no time” where it does not.

Repository `FelixHable-VIN/SC_ElevatorProject` · `main` is always green · every change arrives as a reviewed pull request · every test is named after the acceptance criterion it verifies, which is how the Phase 3 traceability matrix writes itself.
