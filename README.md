# Group Elevator Controller (EC)

COMP2030 Software Construction — Phase 2 implementation.
Team 4 implements the SRS written by **Group 1** (`Group No. 1 SRS.pdf`).

The EC coordinates five cabs (1–4 passenger, 5 goods) in a 25-floor
residential building (B1, 1–24). This repository is the Phase 2 software
simulation; no real hardware is involved.

## Try the GUI yourself

You need Python 3.10 or newer and nothing else: no `pip install`, no
internet connection once the code is on your machine.

```bash
git clone https://github.com/FelixHable-VIN/SC_ElevatorProject.git
cd SC_ElevatorProject
python3 -m ui.live          # Windows: py -m ui.live
```

Your browser opens http://127.0.0.1:8765/ by itself (if it does not,
open that address). Pick two floors and press *Send*, or try the buttons
in the sections on the right. Stop the server with Ctrl+C in the
terminal.

- *Address already in use*: another copy is still running, or the port
  is taken. Stop the other one, or run `python3 -m ui.live --port 8766`
  and open http://127.0.0.1:8766/.
- *python3 not found* on Windows: use `py`; on macOS, install Python from
  python.org.
- The server answers only your own computer, so nobody else on the
  network can drive your building. Everyone runs their own copy.
- No server at all: `python3 -m ui.build_replay` writes
  `ui/out/replay.html`, the thirteen recorded scenarios, which opens by
  double-click.

More detail in [The GUI: live console and replay](#the-gui-live-console-and-replay).

## Current state — Stage 1 of 10

Only the **test harness** exists. There is no controller yet, on purpose:
every acceptance criterion in the SRS is written as "inject X, observe Y",
and nothing can be injected or observed until the harness is in place.

| Module | Purpose |
|---|---|
| `ec/clock.py` | Simulated time and a deterministic event queue |
| `ec/config.py` | Deployment-time parameters of SRS Table 6, with validation |
| `ec/signals.py` | Floor indices, directions, signal value types |
| `ec/equipment.py` | The EC software boundary: commands out, signals in |
| `ec/simulator.py` | Simulated equipment plus the fault-injection interface |
| `ec/recorder.py` | Timestamped trace of everything crossing the boundary |
| `ec/render.py` | Read-only ASCII view of the building, for debugging |
| `ec/doors.py` | Door state machine, F-DR-01 … F-DR-11 (stage 2) |
| `ec/dispatcher.py` | Group dispatching, F-DSP-01 … F-DSP-15, 23 … 25 (stage 5, tested against stub cabs) |
| `ui/` | Live console and trace replay — the GUI of stage 10, see below (not part of the EC) |

### Two rules that must not be broken

1. **Nobody calls the real clock.** No `time.time()`, no `time.sleep()`,
   no `datetime.now()` outside `ec/clock.py`. A 60-minute run (Table 3.7)
   must finish in milliseconds and produce the same result every time.
2. **The controller never imports the simulator.** It depends only on
   `ElevatorEquipment` and `EquipmentObserver`. That is what lets the same
   controller run against a GUI or real hardware later (N-CON-08).

### A note on the SRS

The SRS references requirements **F-INT-12** and **F-INT-13**
("simulation test-control interface") in Appendix A and in N-PERF-01, but
never defines them in Section 3. The `inject_*`, `press_*` and `set_*`
methods of `EquipmentSimulator`, together with `ec/recorder.py`, are our
implementation of that gap. This is recorded as an open question to
Group 1.

## Running

```bash
python3 -m unittest discover -s tests -t .      # run all tests
python3 -m unittest tests.test_simulator -v     # one module, verbose
python3 demo.py                                 # printed example trace
python3 -m ui.wear_run                          # wear balancing evidence (N-WEAR)
```

The text view is a debugging aid, never a component of the EC. It reads
`simulator.status(...)`, issues no commands and never touches the clock:

```python
from ec.render import render, render_line, watch
print(render(simulator, compact=True))   # grid of the whole building
print(render_line(simulator))            # one line, for long runs
watch(simulator, seconds=20, step=1.0)   # one line per simulated second
```

### The GUI: live console and replay

Two ways to see the EC run, both built on the whole controller
(`ElevatorController`) driven through the simulator's test-control
interface, exactly as the tests drive it.

**Live console** — operate the building yourself:

```bash
python3 -m ui.live          # opens http://127.0.0.1:8765/ ; Windows: py -m ui.live
```

It opens in the **Simple** view: the building, the five elevators next to
it (click one to choose it), and four sections on the right, one open at
a time.

- *Send a person*: pick two floors and press *Send*. The person calls an
  elevator, gets in, shows a key card if the floor needs one, rides and
  gets out. A visitor without a card is refused floors other than B1 and 1.
- *Move furniture*: the goods elevator (5) never answers ▲▼ calls
  (DEC-02). Staff turn its key to HOLD, fetch the furniture, carry it
  non-stop and turn the key back to AUTO (UC-04).
- *Trouble in one elevator*: Emergency Stop, break down, jam the door
  (a door fault: out of service until fixed) or block the doorway (the
  door only reopens). *Fix elevator N* repairs it, resets it with a staff
  card and turns a key left in HOLD or SERVICE back to AUTO. An
  out-of-service elevator also has the button on its own card.
- *Whole building*: fire alarm and *The fire is over*, power cut and
  power back, the system key, and *Start over*.
- *Wear balancing* (the new NFR, `docs/nfr-wear-balancing.md`): floors
  travelled per elevator, the spread against the 2 % limit, whether
  balancing mode is on, and for every call *why* that elevator was
  chosen: nearest (F-DSP-04), tie broken by wear (F-DSP-31) or a
  balancing detour (F-DSP-32). *Start over like this* starts three weeks
  into a wear period with uneven counters, with balancing on or off to
  compare. A usage meter under each elevator number in the building, and
  its card, mark the least-used elevator in green: the one balancing prefers.

Every button says in one line what it does, and every click explains
what the controller does about it. *What's happening* lists each trip.

The **Advanced** switch shows the full panel instead.
Click ▲/▼ at any landing; click a cab (or its card) for its panel: floor
buttons, Open/Close/Alarm (hold them to hold them), Emergency Stop,
cards, load, doorway, faults and repair, sensor signals, the mode key
and staff reset. The bar above the building has the system key, the
fire alarm, power events and a building-wide staff reset, and can
restart the building empty or from the end of any scenario. Time is
simulated: pause, +1 s, or run at 0.5–8×. The server listens on
127.0.0.1 only and accepts a fixed list of inputs. Stop it with Ctrl+C.

**Replay** — thirteen scripted scenarios, one or more per use case plus the
wear-balancing rule, with
captions that cite the requirement IDs. Good for a rehearsed demo; it
needs no server:

```bash
python3 -m ui.build_replay              # all scenarios -> ui/out/replay.html
python3 -m ui.build_replay fire onoff   # just some of them
open ui/out/replay.html                 # Windows: start ui\out\replay.html
```

| Scenario | Covers |
|---|---|
| `journey` | UC-01, UC-02, UC-03, UC-15 |
| `busy` | UC-02, group dispatching |
| `doors` | UC-05, UC-06 |
| `access` | UC-15 |
| `overload` | F-OVL |
| `emergency` | UC-11 |
| `alarm` | UC-10, cab faults |
| `hold` | UC-04, UC-09 |
| `service` | UC-07, UC-08, UC-09 |
| `fire` | UC-12, UC-07 |
| `onoff` | UC-13, UC-14 |
| `power` | UC-16 — declared gap (D-7): cabs stop, no evacuation |

Replay keys: space play/pause, arrows ±1 s (shift ±5 s), `[` `]`
previous/next caption, `1`–`9` scenario. The scenarios are also
end-to-end tests (`tests/test_ui.py`).

No third-party dependencies. Python 3.10 or newer.

## Timing model (SRS Table 3.7)

| Quantity | Value |
|---|---|
| Floor-to-floor travel | 2.0 s |
| Stop overhead | 3.0 s (1.5 s deceleration + 1.5 s levelling) |
| Door opening / closing | 2.0 s / 3.0 s |
| Sensor heartbeat | 0.25 s (below SENSOR SIGNAL TIMEOUT of 0.5 s) |

## Planned stages

1. **Walking skeleton — done**: clock, equipment interface, simulator
2. **Door state machine — done** (F-DR-01 … F-DR-11, F-FLT-02)
3. Single cab in AUTO (F-CAB-01 … F-CAB-19)
4. Safety interlocks (N-SAF-01 … N-SAF-09)
5. **Group dispatching without rush hour — done against stub cabs**
   (F-DSP-01 … F-DSP-15, 23–25); wired to real cabs once stage 3 lands
6. Overriding conditions in the rank order of Table 3.5
7. Floor access control (F-ACC-01 … F-ACC-13)
8. Event log, staff alerts, Turn ON / Turn OFF
9. Rush hour (almost entirely *Desirable* — cut first if time runs out)
10. User interface
