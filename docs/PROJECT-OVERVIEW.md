# Group Elevator Controller — Project Overview

COMP2030 Software Construction, Phase 2. Team 4 implements the SRS
written by **Group 1** (`Group No. 1 SRS.pdf`); the SRS documents were
swapped between groups.

Repository: `github.com/FelixHable-VIN/SC_ElevatorProject` (private)
Language: Python 3.10+, standard library only.

---

## 1. What the system has to do

A Group Elevator Controller (EC) for a 25-floor residential tower
(floors B1, 1–24) with five cabs: **1–4 passenger cabs** under group
dispatching, **cab 5** a goods cab outside dispatching.

Scope in one paragraph: passengers press UP/DOWN at a landing (an
*Elevator Request*, carrying no destination); the EC assigns exactly one
eligible cab. Inside the cab the passenger presents a credential at the
Card Reader and selects a floor (a *Floor Stop Request*). The EC drives
movement, doors, displays and indicators, applies rush-hour direction
allocation, and overrides all of it for fire alarm, power loss, overload
and equipment faults.

Delivered as a **software simulation**; the SRS constrains no platform,
language or UI (N-CON-08).

Scale: ~145 requirements (~115 of them *Vital*), 16 use cases, 35 design
decisions, a 6-rank condition precedence table.

---

## 2. Architecture

Three layers, strictly separated:

```
   Controller (the EC)          ← not written yet
        |  commands out / signals in
   ElevatorEquipment  +  EquipmentObserver      ← the boundary
        |
   EquipmentSimulator           ← simulated motors, doors, sensors
```

**Two rules that must not be broken:**

1. **No real clock outside `ec/clock.py`.** No `time.time()`,
   `time.sleep()` or `datetime.now()` anywhere else. A 60-minute run
   (Table 3.7) must finish in milliseconds and be reproducible.
2. **The controller never imports the simulator.** It depends only on
   `ElevatorEquipment` and `EquipmentObserver`. That is what lets a GUI
   or real hardware replace the simulator later.

---

## 3. Current state — Stage 1 complete

The **test harness** exists; the controller does not. This order is
deliberate: every acceptance criterion in SRS Section 3 is phrased as
"inject X, observe Y", and nothing can be injected or observed until the
harness is in place.

| Module | Purpose |
|---|---|
| `ec/clock.py` | Virtual clock + deterministic event queue |
| `ec/config.py` | SRS Table 6 parameters with range validation (F-SYS-01) |
| `ec/signals.py` | Floor indices, directions, signal value types |
| `ec/equipment.py` | The software boundary: commands out, signals in |
| `ec/simulator.py` | Simulated equipment + fault injection |
| `ec/recorder.py` | Timestamped trace of everything crossing the boundary |
| `ec/render.py` | Read-only ASCII view of the building (debugging) |

**83 tests, all passing, runtime ~20 ms.**

What works today: a cab travels on command, reports every floor and
slowdown point, stops, opens and closes doors, and refuses illegal
commands (moving with open doors, reversing while moving, opening
outside a door zone) by raising a `PROTOCOL_VIOLATION`. It makes **no
decisions** — nothing dispatches, nothing times a door.

### The simulated clock

Time only advances when the test says so:

```python
clock.advance(10.0)      # 10 simulated seconds pass instantly
```

Events due at the same instant run in priority order — safety, fire,
power, staff, equipment, passenger — mirroring N-PERF-02. Two runs of the
same scenario therefore produce identical traces.

### Timing model (SRS Table 3.7)

| Quantity | Value |
|---|---|
| Floor-to-floor travel | 2.0 s |
| Stop overhead | 3.0 s (1.5 deceleration + 1.5 levelling) |
| Door opening / closing | 2.0 s / 3.0 s |
| Sensor heartbeat | 0.25 s (below SENSOR SIGNAL TIMEOUT of 0.5 s) |

---

## 4. Planned stages

Each stage is runnable and demonstrable on its own.

| # | Stage | Requirements |
|---|---|---|
| 1 | Harness: clock, boundary, simulator, recorder | — (done) |
| 2 | Door state machine (Figure 5) | F-DR-01 … F-DR-11 |
| 3 | Single cab in AUTO: Pending Queue, collective operation | F-CAB-01 … F-CAB-19 |
| 4 | Safety interlocks as a precondition to every command | N-SAF-01 … N-SAF-09 |
| 5 | Group dispatching, four cabs, no rush hour | F-DSP-01 … F-DSP-15, 23–25 |
| 6 | Overriding conditions in the rank order of Table 3.5 | F-EM, F-FIR, F-PWR, F-OVL, F-FLT, F-SEN |
| 7 | Floor access control | F-ACC-01 … F-ACC-13 |
| 8 | Event log, staff alerts, Turn ON / Turn OFF | F-SYS, N-SEC-04/05 |
| 9 | Rush hour — almost entirely *Desirable*, cut first if time runs short | F-DSP-16 … F-DSP-22, 26, 29, 30 |
| 10 | Graphical UI | — |

**Why this order.** Dispatching is the interesting part but depends on
everything below it and contains the unresolved SRS contradictions.
Interlocks come at stage 4, not later: retrofitting them touches every
line written before. The UI comes last so that logic cannot leak into it.

**Scope warning.** Implementing all ~115 Vital requirements is a
multi-month effort for six people. Stage 9 is the legitimate cut,
justified by the SRS's own priority labels.

---

## 5. Tools and workflow

**Git / GitHub.** `main` is always green. Nobody pushes to `main`
directly; every change arrives as a pull request on a branch named after
its stage (`stage-2-doors`). One teammate reviews and approves, checking
the tests against the SRS wording, before merge.

**CI.** `.github/workflows/tests.yml` runs the suite on every push and
pull request. A red build is never merged.

**Division of work.** Split by module, not by person, so two people
rarely edit the same file: doors, cab movement, dispatching, access
control, emergencies, event log, UI. Stages 2–4 are sequential and best
done by one person while others prepare independent modules. Real
parallelism starts at stage 5.

---

## 6. Testing

**Unit test = Arrange, Act, Assert.** Set up a situation, do one thing,
check one result.

```python
def test_acceptance_b1_to_floor_5(self):
    self.sim.move_up(1)
    self.clock.advance(10.0)
    self.assertEqual(self.sim.status(1).floor, 5)
```

**The test cases are already written.** Every SRS requirement carries an
acceptance criterion, and each one is literally a test case. F-DR-01
says *"Cab stops at 12: doors open and remain fully open for 5 s ±
0.2 s"* — that is the test.

**Name tests after the requirement ID:**

```python
def test_f_dr_01_doors_stay_open_for_period_time(self):
```

This produces the Phase 3 traceability evidence as a by-product instead
of a final-night exercise.

**Write the test before the implementation.** It must fail first. A test
that was never red proves nothing.

**Running:**

```bash
python -m unittest discover -s tests -t .       # all tests
python -m unittest discover -s tests -t . -v    # with test names
python demo.py                                  # example trace
```

**Debugging aid:**

```python
from ec.render import render, render_line, watch
print(render(simulator, compact=True))   # grid of the whole building
watch(simulator, seconds=20, step=1.0)   # one line per simulated second
```

`render` is read-only by construction — it issues no commands and never
touches the clock, so logic cannot migrate into it.

---

## 7. Open questions to Group 1

Full text in `docs/open-questions.md`. Four of the six block or distort
an implementation decision and cannot be resolved by us:

1. **F-INT-12 / F-INT-13 are referenced but never defined.** Appendix A
   lists them as the "simulation test-control interface" and N-PERF-01
   cites F-INT-13 as the response-time record; Section 3.1 defines only
   F-INT-01 … F-INT-11. Almost every acceptance criterion presupposes
   them. *Our stand-in:* the `inject_*` / `press_*` / `set_*` methods of
   `EquipmentSimulator` plus `ec/recorder.py`.
2. **F-DSP-16 contradicts F-DSP-30.** One requires an idle cab to stay
   at floor 15 for 5 minutes; the other requires the lowest-ID idle cab
   to park at the lobby after IDLE PARKING TIME (5 min). For cab 1 both
   acceptance criteria cannot pass.
3. **Zone sectoring has no effect.** F-DSP-22 assigns morning zones
   (2–8 / 9–16 / 17–24) only as the express-return destination; the
   eligibility rule F-DSP-02 contains no zone restriction, so F-DSP-04
   can still send a High-Zone cab to a Low-Zone request.
4. **Priority inversion.** Vital F-DSP-02 depends on Designated
   Direction and idle scavenging, both defined only in *Desirable*
   requirements. Deferring rush hour requires rewording a Vital
   requirement.
5. Simulated time is unspecified (DEC-26 says only "local clock").
6. N-PERF-05 fixes an outcome (average wait ≤ 35 s) while F-DSP-04 fixes
   the method; if the simulation misses the target, neither may give way.
