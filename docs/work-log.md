# Work log — Phase 2

A record of what was built, when, and why. Kept so that the Phase 2
review report and the Phase 3 traceability work can be written from
evidence rather than memory.

**How to use it.** Append to it in the same pull request as the work it
describes. One entry per merged pull request, one entry per decision
that was not simply "do what the SRS says". Keep entries short; the
detail belongs in the code, in `docs/open-questions.md`, or in the test
that proves the behaviour.

Three sections: what happened (§1), what we decided (§2), what is open
(§3).

---

## 1. Timeline

Every change reached `main` through a reviewed pull request. CI runs the
full suite on every push and every PR; `main` has never been red.

| Date | PR | Change | Author |
|---|---|---|---|
| 27 Oct | — | `600af34` Stage 1: simulation harness — clock, equipment boundary, simulator, recorder | Felix |
| 27 Oct | #1 | `dcd48fa` Stage 1b: read-only ASCII view of the building | Felix |
| 10 Nov | #2 | `86f2109` Stage 2: door state machine (F-DR-01…F-DR-11, F-FLT-02) | Felix |
| 12 Nov | #3 | `edd757a` Shared Claude Code context: build plan, full SRS as text | Minh Hien |
| 12 Nov | #4 | `7003ad8` Stage 5: group dispatching without rush hour (F-DSP-01…15, 23…25) | Do Dinh Phuc |
| 12 Nov | #5 | `be2c73b` WP-4: floor access control (F-ACC-01…13, N-SEC-02/03) | Minh Hien |
| 13 Nov | #6 | `7f38fd7` Stage 4: safety guard, cab faults, sensor failures (N-SAF, F-FLT, F-SEN) | Cao Xuan Cuong |
| 13 Nov | #7 | Housekeeping: architecture rules as tests, duplicate test file removed, this log | Felix |
| 13 Nov | #8 | `ec/conditions.py`: Table 3.5 precedence, fire recall, overload, passenger alarm (F-EM, F-FIR, F-OVL, F-ALM); review fixes B1–B3, S1, M1–M4 | Felix, Cao Xuan Cuong |
| 13 Nov | #9 | `safety.py`: `report_fault(source=, trigger=)` for latches with a live cause | Cao Xuan Cuong |
| 13 Nov | #10 | `ec/cab.py`: Pending Queue, travel, stopping, displays (F-CAB) | Nhan |
| 13 Nov | — | `controller.py`, `eventlog.py`; recall and Turn OFF in `cab.py`; suspend / cancel_all in `dispatcher.py` (in review) | Cao Xuan Cuong |
| 14 Nov | #11 | Stage 10: trace replay viewer (`ui/`), three recorded demo scenarios, first end-to-end runs of cab + dispatcher + safety + access | Do Dinh Phuc |
| 15 Nov | — | Stage 10: live console (`python3 -m ui.live`), one recorded scenario per use case UC-01…UC-16, `ui/` switched to `ElevatorController` (D-24) | Do Dinh Phuc |
| 15 Nov | — | Dispatcher: cabs returning to service in one building-wide input are compared together (F-DSP-04, question 43); found with the live console | Do Dinh Phuc |
| 15 Nov | #13 | WP-4 follow-up: access control tested end to end through the real cab and controller; reload authorization (D-25) in `access.py`, `controller.py`, `equipment.py`, `simulator.py`; review fixes | Minh Hien |
| 17 Nov | — | Dispatcher: a cab leaving service while it held several calls tripped an assertion (F-DSP-14); found from the GUI ("three calls, then a power cut") | Do Dinh Phuc |
| 19 Nov | — | GUI: staff reset and backup power looked dead in the advanced view. Both work as specified (building reset releases only a fire override, F-FIR-08; backup evacuation is the D-7 gap), but nothing on screen said so. The caption now gives the EC's answer, power buttons follow main lost → backup → restored, backup power has a pill | Do Dinh Phuc |
| 19 Nov | — | GUI for wear balancing (N-WEAR, F-DSP-31/32): counters, spread and mode in the live console, each assignment explained (`ui/wear_watch.py`), uneven-wear start, replay scenario 13 | Do Dinh Phuc |
| 17 Nov | — | GUI feedback from Minh Hien: collapsible sections, narrower shafts with the elevators beside them, goods elevator moves (UC-04), jammed door, *Fix* on each out-of-service card, errors reported instead of a dropped connection | Do Dinh Phuc |
| 1 Dec | — | Demo feedback: riders per cab and the load limit. Every cab card now says how many people are inside it and shows its load against MAXIMUM WEIGHT as a bar (amber at FULL LOAD THRESHOLD, red above the limit). The count is exact in the live console, where the passenger simulation knows who is aboard, and divided out of the weight elsewhere — the EC itself only ever sees kilograms. `max_weight`, `full_load` and `person_kg` added to the trace header so the replay needs no server | Felix |

### State at 13 Nov (evening)

473 tests, 0 failures, 2 deliberate skips (rush hour, see D-6).

Merged: `clock`, `config`, `signals`, `equipment`, `simulator`,
`recorder`, `render`, `doors`, `dispatcher`, `access`, `safety`, `cab`.
In review: `conditions` (#8), `controller` and `eventlog`.

Every module now runs as one system: `ElevatorController` wires them and
`tests/test_controller.py` drives the whole EC through the simulator,
including the passenger journey of build plan section 04 and fire recall
end to end.

---

## 2. Decisions

Numbered so the review report can cite them. Each one names what the SRS
left open, what we chose, and where the choice lives.

### Architecture

**D-1 · Build the test harness before any controller logic**
*27 Oct.* Every acceptance criterion in SRS Section 3 is phrased as
"inject X, observe Y". Nothing can be injected or observed without a
harness, so the clock, the boundary, the simulator and the recorder were
built first and the controller second. Cost: two days with nothing
demonstrable. Benefit: every requirement since has been testable the day
it was written.

**D-2 · Two architecture rules, enforced by tests**
*27 Oct, enforced 13 Nov.* (a) No real clock outside `ec/clock.py`.
(b) No controller module imports `ec/simulator.py`. Both are checked by
`tests/test_architecture.py`; a violation fails the build. A convention
nobody checks is a convention nobody keeps.

**D-3 · One boundary, two interfaces**
`ElevatorEquipment` carries commands out of the EC, `EquipmentObserver`
carries signals in. The controller depends on both and on no
implementation; the simulator implements them. This satisfies N-CON-08
structurally rather than by promise, and it is what makes a replay
viewer or real hardware possible later without touching the controller.

**D-4 · The cab contract is `CabView`**
*12 Nov, `ec/dispatcher.py`.* The dispatcher needs cab id, floor,
direction, idle, in_service, load and next stoppable floor. WP-3 defined
and documented that shape before `cab.py` existed, so `cab.py` has a
contract to satisfy instead of an interface to negotiate. This removed
the main integration risk of working in parallel.

**D-5 · The safety guard is the only path to movement**
*13 Nov, `ec/safety.py`.* `GuardedEquipment` has the same interface as
the real equipment and asks the monitor before every move, open and
close. Cab and door logic are handed `monitor.guard`, never the raw
equipment, so no mode, credential or scheduling rule can route around
the check (N-SAF-06).

### Scope

**D-6 · Rush-hour operation removed**
F-DSP-16…22, 26, 29, 30. Almost entirely *Desirable* in the SRS itself,
and the subject of two of our findings (Q-3, Q-4). Two dispatcher tests
are marked `@unittest.skip` with this reason rather than deleted, so the
gap is visible in the test output. Group 1 have since split F-DSP-02 so
that the Vital eligibility rule no longer depends on the rush-hour
block, which makes this cut clean rather than a hole.

**D-7 · Power failure and backup evacuation removed**
F-PWR-01…09. *Vital.* Removed for time, not for principle. Declared as
a gap in the review report, with rank 3 of the Table 3.5 precedence
stack left in place so it can be added without rework.

**D-8 · Graphical interface replaced by a trace replay**
The recorder already captures every command and signal with timestamps.
A replay viewer reads that trace and animates it; it holds no logic,
cannot break the build, and cannot fail live during the demo. Live
interactivity was judged not worth the risk in the remaining time.
*Superseded in part by D-24 (15 Nov).*

**D-24 · A live console beside the replay**
*15 Nov.* Once `ElevatorController` landed, a live interface stopped
being risky: it is the same test-control interface the tests drive,
behind a small local server (`ui/live.py`, standard library only). Any
landing button, any cab's floor buttons, cards, load, doorway, Emergency
Stop, faults, sensor signals, mode keys, the system key, staff reset,
the fire alarm and power events can be operated at any time. Rule 1
holds because the browser only *asks* for simulated time to pass and the
server never reads a clock; rule 2 holds because nothing in `ec/` knows
the console exists. The replay stays, as the safe demo path: twelve (now thirteen, with wear balancing)
recorded scenarios now cover every use case, UC-16 included as a
declared gap. Event-log records are mirrored into the trace as `EC`
entries, so the viewer shows decisions taken inside the EC (a cab
leaving service, a mode change, a recall) and not only the boundary.

The full panel proved too much for anyone who has not read the SRS, so
the console opens in a *Simple* view: send a person between two floors
and watch them ride (`ui/passengers.py` presses buttons, shows a card,
steps in and out, all through the same test-control interface), plus
one-click buttons for fire, power cut, Emergency Stop, breakdown,
blocked door, *Fix it* (repair, then staff reset) and the system key,
each explained in one sentence. The full panel is one switch away.

After team feedback (17 Nov) the simple view gained the goods elevator,
which was unusable from it: cab 5 takes no landing calls (DEC-02), so a
*Move furniture* action plays UC-04 instead (HOLD, pickup, non-stop to the
destination, back to AUTO). A *jammed* door (door fault, F-FLT-02) is now
separate from a *blocked* doorway (F-DR-06/07): the first takes the cab
out of service until it is fixed, the second only reopens the door. A
reported "cab stuck out of service after blocking and unblocking" could
not be reproduced; a test now guards it.

Wear balancing in the console (20 Nov, team feedback): the panel shows
what the dispatcher decides on, the cabs in service (question 49), and
says which cab is left out and why. Until the busiest of them has
travelled `WEAR_MIN_FLOORS` (question 48) it shows "*n* of 200 floors"
with an empty gauge and explains why balancing waits. The goods elevator
shows no wear figures: it takes no hall calls (DEC-02) and is outside the
spread (question 44), though the EC still counts its floors (N-WEAR-01).

### Filling gaps in the SRS

**D-9 · We specified and built F-INT-12 and F-INT-13**
Both are referenced by Appendix A and by N-PERF-01 but never defined in
Section 3.1. We built them as the `inject_*` / `press_*` / `set_*`
methods of `EquipmentSimulator` and as `ec/recorder.py`. Group 1
confirmed on 10 Nov that this matches their intent: injection of buttons,
sensors, fire and power events, a settable and advanceable clock, and
timestamped input/output records.

**D-10 · A controllable simulated clock**
DEC-26 says only "local clock". We read it as a clock belonging to the
simulation, with a settable start date and instant advancement. Group 1
endorsed this reading on 10 Nov. One deliberate divergence: their
proposal falls back to the host clock when no start value is set; we
start at a fixed Monday 05:30 instead, because a reproducible default
matters more to us than realism.

**D-11 · Buttons deliver press and release**
F-DSP-28 and F-CAB-05 require a button held for CANCEL HOLD TIME, but
Table 4 defines no release event. We added press/release to the button
signals. **Still unanswered by Group 1.**

**D-12 · Obstruction while the doors are fully open holds PERIOD TIME**
The Figure 5 table offers "timer restarted *or* held". We hold the timer
while the doorway is blocked and restart it on clearance, so the doors
do not shut the instant the obstruction is removed. Verified by
`test_decision_a_obstruction_while_open_holds_period_time`.

**D-13 · A new obstruction during nudging reopens the doors**
Section 3.2.5 says it "stops the doors"; the Figure 5 table says
Nudging → Opening. We follow Figure 5, because stopping would leave a
half-closed door that no requirement reopens. Verified by
`test_decision_b_new_obstruction_during_nudging_reopens`.

**D-14 · Per-package decisions are recorded with their questions**
Questions 9–20 (access control), 21–26 and 43 (dispatching), 27–36 (safety)
in `docs/open-questions.md` each carry the decision taken alongside the
question. They are not repeated here; the report cites that file.

**D-17 · `conditions.py` decides, it does not drive**
*13 Nov.* Cancelling requests, travelling to the recall floor and
opening doors are callbacks supplied at construction, in the same style
as `safety.py`. Nothing in the module imports `cab.py`, so the whole of
Table 3.5 and fire recall were written and tested before `cab.py`
existed. What the tests verify is every decision; actually reaching the
recall floor is `cab.py`'s own test.

**D-18 · Fire is not a movement-inhibiting condition**
Rank 1 blocks movement; rank 2 redirects it. Fire recall needs the cab
to move, so the fire state is deliberately absent from the inhibitor
that `conditions.py` hands to the safety monitor. F-EM-02 is satisfied
the other way round: a rank-1 condition blocks recall, which is why a
faulted or overloaded cab shows FIRE RECALL BLOCKED instead of moving.

**D-19 · The abnormal load condition of F-OVL-03 is latched by `safety.py`**
F-OVL-03 needs a latch cleared only by a staff reset, but the SRS fault
taxonomy has no load fault (question 38). Rather than build a second
latch mechanism, `conditions.py` reports it to `safety.py` with
`source="ABNORMAL_LOAD"` and a trigger (cab still overloaded), and reads
it back with `fault_latched()`. One latch, one reset (PR #8 review, B3). This was the one Vital requirement that no module
implemented before (`doors.py` covers F-DR-09 at a floor, `safety.py`
only refuses to move an overloaded cab).

**D-20 · The alarm bell is silent without power**
F-ALM-01 says "whenever the EC and Alarm Bell are powered" and the SRS
does not say whether the bell is powered between main power loss and
backup power on (question 39). We treat it as unpowered, because
recording an alarm that may not have sounded is the worse failure.

**D-25 · Only a staff card may reload the CREDENTIAL TABLE**
Table 5 and DEC-06 load the table "on an authorized staff reload", and
DEC-32 keeps the STAFF CREDENTIAL LIST separate "so staff can still
authenticate and reload a table", but no requirement says how the
authorization is given, and the reload signal carried no credential
(question 20e). Anyone able to send a reload could have replaced every
resident's permitted floors. We added the authorizing card to the signal:
`on_credential_table_reload(table, credential_id, at)`.
`AccessControl.reload_table(table, credential_id)` decides, using the
same `is_staff()` check as card unlock and staff reset (question 20c):
`APPLIED`, `NOT_STAFF` or `INVALID_TABLE`. A refusal keeps the current
table, sends one staff alert and is recorded as
`CREDENTIAL_TABLE_RELOAD_REJECTED`; an applied reload is recorded with
the staff credential (normalised, as in `CARD_CHECK` records), and the
EC keeps its own copy as the table used at the next Turn ON. A reload is
accepted while the EC is OFF: N-SEC-01 covers key-operated state and mode
changes, not data loads, maintenance while OFF is plausible, and the
staff card still authorizes it (PR #13 review).
Rejected alternatives: a key switch (the SRS gives the reload no key,
unlike Turn ON and the modes), or trusting the Building Management
Office link (DEC-32 explicitly ties reloading to staff authentication).
F-ACC-09's acceptance criterion is unchanged: a staff reload of a table
that revokes a card takes effect at once. Agreed with WP-6 on 14 Nov.
Verified by the `test_decision_q20e_*` tests in `tests/test_access.py`.

### Beyond the SRS

**D-26 · Wear balancing as a hierarchy on top of the dispatching rule**
A new NFR asks that the floors accumulated by the cabs stay within 2 % of
each other each month and 5 % over six months, with the counter reset
every six months (`docs/nfr-wear-balancing.md`). The SRS rule alone
misses it: in seeded two-day runs the spread was 29.75 % (traffic via the
lobby) and 4.14 % (Table 3.7 normal profile), mostly because F-DSP-06
gives every tie to cab 1. New module `ec/wear.py` counts floors from the
Floor Sensor reports; the controller routes them and hands the counters
to the dispatcher. `select_cab` now breaks every distance tie by the
counter first, before the idle cab and the cab ID (F-DSP-31). When the
spread reaches 1.5 % it switches to the least-travelled eligible cab
within 4 extra floors until the spread is back at 1.0 % (F-DSP-32).
Result: 0.06 % and 0.35 %, with the average wait up by 0.1 s and 0.5 s.
Rejected: the note's literal rule
(switch at 2 %, least-worn cab anywhere). It starts correcting only
after the limit is broken and cost 17 % in average wait in our
prototype. F-DSP-04 to F-DSP-06 are knowingly changed: F-DSP-05 and
F-DSP-06 decide only between equal counters at all times, F-DSP-04 gives
way only while balancing is on. All three go into section 3 of the review
report; the switch `WEAR_BALANCING_ENABLED` restores them. Revised in
review on 18 Nov: the counter moved ahead of the idle rule. N-WEAR-02 rests
on a manual 31-day run; N-WEAR-03 is unverified. A passenger cab out of
service for days (question 49, decided in review on 19 Nov): the on/off
mode is decided from the cabs in service only, so balancing no longer
stays on while one cab stands still, and a spread above 2 % at a month end
or 5 % at the period end is sent to staff as an alert through the event
log. Rejected: steering a returning cab by an adjusted counter, and
excusing the time out of service, which would change the requirement.
Questions 44 to 49; tests in `tests/test_wear.py`.

### Process

**D-15 · Tests are named after the acceptance criterion they verify**
`test_f_dr_01_doors_stay_open_for_period_time`. The Phase 3 traceability
matrix is then a by-product of the test names rather than a separate
exercise.

**D-21 · The controller routes; it decides nothing**
`controller.py` holds no elevator logic. Signals go to `safety.py` first,
`conditions.py` second, the cab third. Mode changes pass the F-EM-06
gate in `conditions.py` before `cab.set_mode`. A staff reset goes to
`safety.py`, then `conditions.py`. Behaviour the controller needed but
nobody owned went into the owning module: the recall trip and Turn OFF
parking into `cab.py`, suspend and cancel-all into `dispatcher.py`.

**D-22 · One cab message arbiter, in `cab.py`**
`safety.py`, `conditions.py`, `doors.py` and `access.py` each get a
`show_message` callback that the controller points at the cab's
priority list (question 41). Nothing writes the cab message display
directly any more.

**D-23 · The EC starts OFF**
Nothing is accepted before Turn ON (N-SEC-01), except a staff-authorized
CREDENTIAL TABLE reload (D-25). Turn ON validates the
configuration (F-SYS-01: `CONFIGURATION ERROR` on every display), loads
the CREDENTIAL TABLE, and resumes dispatching unless fire handling is in
force. Turn OFF never releases a fire recall (F-SYS-06), and a fire
release while OFF does not restart service (PR #8 review, M3).

**D-16 · `main` is always green, every change arrives as a reviewed PR**
Seven pull requests, each reviewed by a second member, CI green before
merge. No direct pushes to `main`.

---

## 3. Open

### Blocking

- Review and merge of #8 (`conditions.py`) and of the controller branch.

### Not yet started

- The SRS review report.
- Slides. The trace replay and live console exist (`ui/`, D-8, D-24).

### Overlaps settled

- **The alarm bell** belongs to `conditions.py`; the controller sends
  the Alarm button there only.
- **The cab message display** has one arbiter, the priority list in
  `cab.py` (D-22, question 41).
- **Observer order** is safety, then conditions, then the cab (D-21).

### Questions Group 1 have not answered

- **Q-5** button press/release semantics (D-11).
- **Q-7, Q-8** the two door ambiguities (D-12, D-13) — these were
  resolved after the first round of questions was sent and have not yet
  been put to them.
- **Q-20e** how a CREDENTIAL TABLE reload is authorized (D-25); our
  answer is in the code, theirs is still to come.
- **Q-6** the waiting-time target against the fixed dispatching rule.
  Group 1 replied on 10 Nov that this is pending a normal-traffic
  simulation they have not run. With our clock a 60-minute run of the
  Table 3.7 normal profile costs milliseconds, so we could answer it
  once `cab.py` and the dispatcher are wired together.

### Known compromises to declare in the report


- Response times are currently measured in simulated time only. Because
  the controller responds within a single simulated instant, every limit
  passes trivially. Group 1's answer of 10 Nov asks for these to be
  checked at 1× real time. Recording real elapsed time alongside
  simulated time in the recorder would close this; it is not done yet.
- `ec/` is a Python package, not an architectural layer: `simulator.py`,
  `recorder.py` and `render.py` live there although they are not part of
  the EC. The import graph, not the folder name, carries the
  architecture, and `tests/test_architecture.py` enforces it.
