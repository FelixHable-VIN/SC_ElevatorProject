# Open questions to Group 1 (author of the SRS)

Status as of the start of Phase 2. Each item blocks or distorts an
implementation decision; none can be resolved by us alone.

## 1. F-INT-12 and F-INT-13 are referenced but not defined

Appendix A lists them as "Simulation test-control interface", and
N-PERF-01 cites F-INT-13 as the output record that proves response times.
Section 3.1 defines only F-INT-01 … F-INT-11.

*Consequence:* almost every acceptance criterion in Section 3 ("inject a
fault", "simulate doors not locked", "activate all 48 Elevator Requests")
presupposes an interface that does not exist in the document.

*Our assumption until answered:* `EquipmentSimulator.inject_*` /
`press_*` / `set_*` plus `ec/recorder.py`.

## 2. F-DSP-16 contradicts F-DSP-30

F-DSP-16 requires an idle cab to stay at its floor, with the acceptance
criterion "an idle cab at 15 stays at 15 for 5 min without a request".
F-DSP-30 requires the lowest-ID idle cab to travel to floor 1 once all
passenger cabs have been idle for IDLE PARKING TIME (5 min).

For cab 1 the two acceptance criteria cannot both pass.

*Question:* which rule wins at t = IDLE PARKING TIME?

## 3. Zone sectoring has no effect on eligibility

F-DSP-22 assigns the three DOWN-designated cabs to zones 2–8, 9–16 and
17–24, but only as the destination of the express return. The eligibility
rule F-DSP-02 contains no zone restriction, so F-DSP-04 ("nearest cab")
can assign a High-Zone cab to a Low-Zone request.

*Question:* should zone membership be part of eligibility during the
morning window, or is the zone only a parking strategy?

## 4. Priority inversion between F-DSP-02 and the rush-hour block

F-DSP-02 is Vital and refers to Designated Direction and idle scavenging,
but F-DSP-17 … F-DSP-22, F-DSP-26 and F-DSP-29 are all Desirable.

*Question:* if the rush-hour feature is deferred, what is the intended
Vital wording of F-DSP-02?

*Our decision (WP-3):* rush hour is deferred (stage 9), so the Designated
Direction and idle-scavenging clauses of F-DSP-02 never apply. A cab is
eligible when it is Dispatchable and either idle or travelling in the
requested direction with the floor ahead and reachable. Implemented in
`ec/dispatcher.py` (`ineligibility`); verified by
`test_f_dsp_02_unavailable_and_full_cabs_are_not_considered`.

## 5. Simulated time is not specified

Rush-hour windows, credential expiry and the 60-minute runs of Table 3.7
require a controllable clock; DEC-26 only states "local clock".

*Our assumption:* a simulated clock with an arbitrary start date and
instant advancement (`ec/clock.py`).

## 6. Waiting-time target versus fixed algorithm

N-PERF-05 (Vital) fixes an outcome (average wait ≤ 35 s) while F-DSP-04
(Vital) fixes the method (nearest cab by floor distance, queue length
ignored — acknowledged in the design note of 3.2.2.2).

*Question:* if the simulation misses the target, which requirement gives way?

## 7. Obstruction while the doors are fully open

F-DR-06 specifies the reaction to an obstruction *during closing* only.
For an obstruction while the doors are already fully open, the only
guidance is the Figure 5 transition table (Section 5.2), whose cell for
the Open state reads "Open (timer restarted **or** held)" — two
different behaviours in one cell.

*Our decision:* PERIOD TIME is **held** while the doorway is obstructed
and **restarted** when it clears, so the doors do not close the instant
the obstruction is removed. Implemented in `ec/doors.py`; verified by
`test_decision_a_obstruction_while_open_holds_period_time`.

## 8. A new obstruction during nudging

F-DR-08 states that a new obstruction during nudging "stops the doors".
The Figure 5 transition table instead gives Nudging → **Opening**.
Stopping and reopening are different outcomes.

*Our decision:* follow Figure 5 and **reopen**. Merely stopping would
leave a half-closed door with no requirement that reopens it.
Implemented in `ec/doors.py`; verified by
`test_decision_b_new_obstruction_during_nudging_reopens`.

A related gap: F-DR-03 ("holding the button") and F-DR-08 both depend on
press/release semantics that the button interface of Table 4 does not
define — see item 5 of the review report.

---

# WP-4 Floor access control (F-ACC-01 … F-ACC-13, N-SEC-02/03)

Raised while building `ec/access.py`. Every "Our decision" below is
implemented and verified by the test named next to it in
`tests/test_access.py`. Item 18 was decided in WP-1 (`ec/cab.py`). Item 20e
was decided together with WP-6 (work-log D-25). The full design note is `docs/wp4-access-control.md`.

## 9. CREDENTIAL TABLE has no format and no checksum definition

Table 5 lists the content (identifier, type, permitted floors, validity
period, "an integrity checksum"), and F-ACC-12 depends on telling a valid
table from a corrupted one. The SRS defines neither the format nor the
checksum algorithm, so "corrupted" cannot be tested as written.

*Known:* the SRS names the building, Vinhomes Ocean Park in Vietnam
(section 1, "Purpose"). It never names the card technology or the
identifier format (3.1.1, Table 3), which is a finding for the review
report. From building information outside the SRS, residential buildings
at Ocean Park use **13.56 MHz Mifare smart cards** (ISO/IEC 14443-A).
We take **Mifare Classic** as our guideline. Classic cards send a fixed
UID, either 4 bytes (8 hex digits) or 7 bytes (14 hex digits), so the UID
can serve as the credential identifier. Classic has no random-UID mode, so
that concern doesn't apply.

*Our decision:*
- The table is a dict
  `{"credentials": [{"id", "type", "status", "floors", "valid_from", "valid_until"}], "checksum"}`.
  - `type` is RESIDENT, GUEST or DELIVERY.
  - `status` is described in item 10.
  - `floors` holds labels such as `"B1"` and `"12"`.
  - The dates are naive local ISO 8601 (DEC-26).
- The checksum is SHA-256 over the canonical JSON of `credentials` (sorted
  keys, no spaces, UTF-8), written as 64 lowercase hex digits. It detects
  corruption, not tampering: anyone who edits the table can recompute it.
  That meets "an integrity checksum" as written. The tampering risk goes to
  the SRS author.
- `id` is the Mifare UID in uppercase hex, with no separators. The reader's
  input is trimmed and upper-cased, and a read that still isn't a UID is
  rejected as UNKNOWN.
- A table that is missing, malformed (any row breaking these rules) or
  fails the checksum counts as "no valid CREDENTIAL TABLE" (F-ACC-12).

*Verified by:* `test_decision_q09_*` (checksum independent of formatting,
checksum mismatch, 14 malformed variants, UID format, reader input
normalised).

## 10. Revocation has no representation in the table

F-ACC-02 says a credential is valid only if it is "listed, not revoked
and within its validity period", and F-ACC-09 tests revocation. But
Table 5 has no revocation field, and DEC-06 says revocation happens
outside the EC.

*Question:* is a revoked card removed from the table, or listed with a flag?

*Our decision:* every table row carries a required **`status` field**,
with the values **ACTIVE**, **SUSPENDED** and **REVOKED**. This adds a
column to Table 5, which goes in the review report as a change to the SRS.
The check runs in this order:
1. Not in the table: result UNKNOWN.
2. `status` other than ACTIVE: SUSPENDED or REVOKED gives that result. Any
   other value gives INVALID_STATUS, so the check fails secure. A row
   *without* a status is malformed, so the whole table is invalid (item 9).
3. ACTIVE but outside `valid_from` … `valid_until`: result EXPIRED.
4. Otherwise ACCEPTED.

Passengers see "Card not accepted" for every rejection (F-ACC-04). Only
the log (F-ACC-11) tells the cases apart.

*Verified by:* `test_decision_q10_*` and `test_f_acc_04_revoked_card_rejected`.

## 11. Time boundaries for CARD UNLOCK TIME and credential expiry

F-ACC-03 ("within 10 s … after 10 s") and F-ACC-06 ("accepted at 17:59
… rejected at 18:01") avoid the boundary instants. F-ACC-06 also leaves
open whether an unlock granted just before expiry lasts its full
CARD UNLOCK TIME.

*Question:* is a press at exactly t + 10 s accepted? Is a card valid at
exactly 18:00:00? Does an unlock granted at 17:59:55 end at 18:00:00 or
at 18:00:05?

*Our decision:* both are half-open intervals. A card is valid while
`valid_from <= now < valid_until`, and an unlock is open while
`now < grant + CARD UNLOCK TIME`. Expiry is checked only when the card is
presented (F-ACC-02), so an unlock that has started runs its full time.
A card that isn't valid yet is also rejected as EXPIRED, since F-ACC-04
names only unknown, revoked and expired.

*Verified by:* `test_decision_q11_*`.

## 12. Unlock window with several credentials

F-ACC-08 requires the union of floors for cards presented "within CARD
UNLOCK TIME", but doesn't say what the second card does to the window
opened by the first.

*Question:* does each card's set of floors expire on its own timer, or
does a new valid card restart the window for all floors unlocked in that cab?

*Our decision:* each card has its own timer. Card A's floors expire
CARD UNLOCK TIME after card A was read. Card B doesn't extend them. A
floor stays selectable while at least one card that permits it is still
inside its window. Presenting the same card again restarts that card's
own timer.

*Verified by:* `test_decision_q12_*`, `test_f_acc_08_union_cards_a_and_b`.

## 13. A rejected card during an active unlock

F-ACC-04 says an invalid credential "unlocks no floors", but doesn't say
whether it cancels floors already unlocked in that cab by another card.

*Question:* does an invalid read end a running unlock?

*Our decision:* no. It shows "Card not accepted" and leaves the running
unlock alone, so one passenger's bad card can't lock out another
passenger.

*Verified by:* `test_decision_q13_rejected_card_does_not_cancel_running_unlock`.

## 14. Effects of a table reload

F-ACC-09 covers only "revoke a card and reload: the card is rejected".
Two cases are left open:
- a reload that revokes a card whose unlock is still running;
- a reload whose table is invalid. Should the EC keep the old valid table,
  or fail secure as in F-ACC-12, which mentions only Turn ON?

*Question:* which behaviour is intended in each case?

*Our decision:* a revocation affects only future reads (running unlocks
finish). An invalid reload is rejected, the previous valid table stays in
use, and a staff alert is sent. If no valid table was loaded before, card
service stays unavailable until a valid reload restores it.

*Verified by:* `test_decision_q14_*`.

## 15. "Doors begin to close" has no signal

F-ACC-07 ends an unlock "when the doors begin to close". The equipment
interface (Table 4 / `EquipmentObserver`) reports only "doors closed and
locked". There is no closing-started signal.

*Question:* which event marks the start of closing?

*Our decision:* the moment the EC itself issues `close_doors` or
`close_doors_nudging` for that cab (the door state machine entering
Closing). If the doors then reopen for an obstruction, the unlock stays
ended ("pressing 14 is rejected until a new valid read"). `ec/access.py`
provides `on_doors_closing(cab_id)`, and the controller (WP-6) calls it at
that moment.

*Verified by:* `test_f_acc_07_*`, `test_decision_q15_unlock_stays_ended_if_doors_reopen`.

## 16. Card messages: durations and display precedence

"Card not accepted" has a duration (3 s, F-ACC-04). "Select your floor"
(F-ACC-03) and "Card service unavailable" (F-ACC-12) don't. F-CAB-26 sets
precedence among "floor not permitted", "clear the doorway" and
"OVERLOAD" only, but all of them share one cab message display.

*Question:* how long are the two messages shown, and where do card
messages rank?

*Our decision:* "Select your floor" stays up while any unlock in the cab
is open. "Card service unavailable" is shown for 3 s, like F-ACC-04. A
rejection notice takes priority over "Select your floor" and returns to it
afterwards. Access control only blanks the display if it put the text
there, so it never erases another module's message.

The wider precedence (OVERLOAD > clear the doorway > floor not permitted >
card messages) needs one arbiter for the shared display. That belongs to
WP-1/WP-6, so `AccessControl` takes a `show_message` callback they can
route through it.

*Verified by:* `test_decision_q16_*`.

## 17. Cards presented outside AUTO and HOLD

UC-15's precondition is "the cab is in AUTO or HOLD". F-ACC-10 exempts
fire recall, backup evacuation and SERVICE from access checks. F-ACC-11
requires recording "each credential check". The SRS doesn't say what a
card read does in SERVICE, during fire recall, or while the EC is OFF.

*Question:* is such a read checked and recorded, or ignored?

*Our decision:* ignored. It isn't checked, unlocks nothing, shows no
message and is not recorded, because no check takes place. The controller
switches a cab's reader off and on with
`set_card_reader_enabled(cab_id, enabled)`. Switching it off also ends
the cab's unlocks.

*Verified by:* `test_f_acc_10_*`, `test_decision_q17_*`.

## 18. Re-pressing a floor that is registered but no longer unlocked

F-ACC-07 keeps requests registered during an unlock after the unlock
ends. If the passenger presses that floor again, two rules apply:
F-ACC-05 / F-CAB-02 (non-permitted, show "floor not permitted") and
F-CAB-03 (already registered, ignore the press).

*Question:* which one wins?

*Our decision:* F-CAB-03 wins. The press is ignored silently, the
request and its lit lamp stay as they are, and N-SEC-03 still holds
because the queue doesn't change. Implemented in `ec/cab.py`
(`on_floor_request_button` checks the Pending Queue before asking access
control).

*Verified by:* `test_decision_q18_repress_of_registered_floor_after_unlock_is_ignored`.

## 19. Fail-secure details (F-ACC-12, F-ACC-13)

Three points are left open:
- whether the staff alert is sent once at Turn ON or on every rejected card;
- which list wins for an identifier that appears in both the STAFF
  CREDENTIAL LIST and the CREDENTIAL TABLE;
- whether a card read while the table is unavailable is recorded under
  F-ACC-11.

*Our decision:* one alert per Turn ON, and one per failed reload
(item 14). The STAFF CREDENTIAL LIST wins, since it must keep working when
the table is invalid (DEC-32). The read is recorded with result
UNAVAILABLE.

*Verified by:* `test_decision_q19_*`, `test_f_acc_12_*`.

## 20. STAFF CREDENTIAL LIST (F-ACC-13, N-SEC-02, DEC-32, F-FLT-08)

Table 6 defines the list as "staff card identifiers, set at deployment".
It has no type, floors, validity period or status.

**20a. A staff card cannot be revoked.** The `status` field (item 10)
exists only in the CREDENTIAL TABLE. A lost staff card, which unlocks
every floor (F-ACC-13), stays valid until the list is redeployed and the
EC restarted.

*Question:* should the staff list carry a status or validity period, or
be reloadable like the CREDENTIAL TABLE?

*Our position:* we implement the SRS as written (deployment-time only, no
revocation) and raise this with the SRS author. No change in code.

**20b. The list is never validated.** Table 6 gives no valid range for it,
so an empty list passes Turn ON, and no staff member could ever
authenticate (staff reset under F-FLT-08, card unlock under F-ACC-13).

*Our position:* the SRS design is kept for now. The SRS assumes the list
is filled in at deployment, and nothing checks it. An empty list is
accepted, and then no card is treated as staff. Like 20a, this is a
potential security weakness, and it is raised with the SRS author rather
than changed in code.

*Verified by:* `test_decision_q20_empty_staff_list_means_no_staff_cards`.

**20c. One staff check for the whole EC.** F-ACC-13 (card unlock) and
F-FLT-08 (staff reset with key and card) both need the same check.

*Our decision:* `ec/access.py` provides `is_staff(credential_id)` as the
only implementation. The safety and controller modules call it instead of
reading the list themselves.

*Verified by:* `test_decision_q20c_is_staff_is_the_single_staff_check`.

**20d. Staff checks are recorded.** F-ACC-11 applies to "each credential
check".

*Our decision:* a staff card read is recorded like any other check
(identifier, cab, result, time), with result STAFF.

*Verified by:* `test_f_acc_11_every_check_is_recorded`.

**20e. Nothing checks who reloads the CREDENTIAL TABLE.** Table 5 and
DEC-06 say the table is loaded "on an authorized staff reload", and
DEC-32 keeps the staff list separate "so staff can still authenticate and
reload a table". F-ACC-09 tests only that a reload takes effect. The
signal `EquipmentObserver.on_credential_table_reload(table, at)` carries
no credential identifier, so `controller.py` applies every reload it
receives. Nothing in the SRS says how the authorization is given (staff
card, key, or by the Building Management Office link itself).

*Question:* how is a reload authorized, and what does the EC do with an
unauthorized one?

*Our decision (agreed with WP-6, work-log D-25):* a reload carries the
staff card that authorized it:
`EquipmentObserver.on_credential_table_reload(table, credential_id, at)`.
`AccessControl.reload_table(table, credential_id)` applies the table only
for a card on the STAFF CREDENTIAL LIST, using the same `is_staff()`
check as everything else (item 20c), and returns `APPLIED`, `NOT_STAFF`
or `INVALID_TABLE`. A refused reload keeps the current table and sends
one staff alert; `controller.py` records every outcome
(`CREDENTIAL_TABLE_RELOADED` with the staff credential, or
`CREDENTIAL_TABLE_RELOAD_REJECTED` with the reason), and only an applied
table is used at the next Turn ON (the controller keeps its own copy). A
reload is accepted while the EC is OFF: N-SEC-01 covers key-operated
state and mode changes, not data loads, and the staff card still
authorizes it. Refusals are not throttled: one alert per refused reload,
as for failed reloads in item 19, and every refusal is logged. Because the staff list does not depend
on the table, staff can still reload when the current table is invalid
(DEC-32). We rejected a key switch (the SRS gives the reload none) and
trusting the office link itself (DEC-32 ties reloading to staff
authentication).

*Verified by:* `test_decision_q20e_*` (unit and end to end) and
`test_f_acc_09_*`.

---

# WP-3 Group dispatching (F-DSP-01 … F-DSP-15, F-DSP-23 … F-DSP-25)

Raised while building `ec/dispatcher.py`. Every "Our decision" below is
implemented and verified by the test named next to it in
`tests/test_dispatcher.py`. Items 9–20 belong to WP-4 (floor access
control) and are in the section above.

## 21. "Idle" is never defined

Policy rule 3, F-DSP-05, F-DSP-10 and F-CAB-12 ("otherwise it shall become
idle") all rely on an idle cab, but Table 5 defines Unavailable, Full,
In-Service and Dispatchable, not idle.

*Our decision:* a cab is idle when it is stopped with an empty Pending
Queue **and holds no hall call**. Its doors may be open. The cab reports
the first two (WP-1); the dispatcher adds the third, because only it knows
which hall calls it has handed out. A cab that reports idle but has just
been given a hall call is treated as a cab serving requests. Verified by
`test_decision_q21_cab_with_an_assignment_is_not_idle`.

## 22. The Elevator Request button lamp is not specified

Section 3.2.6 says "Elevator Request button lamps are specified with
Elevator Request handling in 3.2.1", but 3.2.1 never says when the lamp
goes on or off. Only F-DSP-28 mentions a "lit button".

*Our decision:* the lamp lights as soon as a valid press is accepted,
whether or not a cab is available, and goes out when the assigned cab's
doors begin opening at that floor, which is the moment the request ends
under F-DSP-15. The assigned-cab indicator (F-DSP-24) is cleared at the
same moment. Verified by
`test_decision_q22_hall_lamp_lit_on_accept_off_on_service`.

## 23. A cab travelling empty to an opposite-direction pickup

An idle cab at 8 assigned DOWN at 10 travels **up** to reach it. Read
literally, F-DSP-02 makes it eligible for an UP request at 9 on the way
("travelling in the requested direction with the requesting floor
ahead"). Taking that request would carry an UP passenger to a cab that
then turns down at 10.

*Our decision:* a cab holding a hall call is committed to that call's
direction. It is not eligible for requests in the other direction until
the call is served, wherever it is travelling. Verified by
`test_decision_q23_cab_heading_to_opposite_pickup_is_committed`.

## 24. Several requests evaluated in one pass

When a cab returns to service, rule 5 re-evaluates every unassigned
request. The SRS does not say whether a cab that has just been given the
oldest request is still idle for the next one in the same pass.

*Our decision:* no. Each request is evaluated against the cab's state
including the hall calls handed out earlier in the same pass, so the cab
counts as travelling towards its first pickup (items 21 and 23). Verified
by `test_decision_q24_same_pass_does_not_reuse_an_idle_cab_as_idle` and
`test_f_dsp_03_oldest_unassigned_request_is_considered_first`.

## 25. What triggers re-evaluation

Rule 5 of 3.2.2.2 re-evaluates unassigned requests "whenever a cab becomes
idle, available or no longer Full". A travelling cab that reverses at the
end of its run can become eligible without any of the three happening.

*Our decision:* unassigned requests are re-evaluated on **every** cab
state change the cab reports, a change of direction included. This does
more than the rule asks and contradicts nothing. Requests that are already
assigned are never moved to a cab that has become closer; only F-DSP-14
(Unavailable or Full) takes a request away. Verified by
`test_decision_q25_reevaluation_on_any_cab_state_change` and
`test_decision_q25_assigned_requests_are_not_reoptimised`.

## 26. "Service unavailability shall be indicated" (F-FLT-03)

F-FLT-03 requires that service unavailability is indicated when no
eligible cab remains, but not where or how. Table 4 has no output for it.

*Our decision:* the landing keeps its request lamp lit, its assigned-cab
indicator is cleared, and the dispatcher reports one `SERVICE_UNAVAILABLE`
event per request for the event log (stage 8). We did not add a new
display output, because that would change the shared equipment interface.
The long-wait staff alert after LONG WAIT TIME (N-PERF-07) is the
escalation. Verified by
`test_decision_q26_service_unavailable_is_reported_once` and
`test_f_flt_03_faulted_only_cab_requests_stay_pending`.

---

# WP-2 Safety guard, faults, sensors (N-SAF-01 … N-SAF-09, F-FLT-01 … F-FLT-09, F-SEN-01 … F-SEN-05)

Raised while building `ec/safety.py`. Every "Our decision" below is
implemented and verified by the test named next to it in
`tests/test_safety.py`. Design note: `docs/wp2-safety.md`.

## 27. Who holds the fault and sensor latches (Table 3.5, F-FLT-06)

Table 3.5 puts Emergency Stop and "sensor, door or stopping fault" in
rank 1, which the build plan gives to `conditions.py` (WP-5). F-FLT and
F-SEN give the same conditions to the safety guard (WP-2). Two modules
holding the same latch would disagree sooner or later.

*Our decision:* `ec/safety.py` holds every latch for Emergency Stop,
equipment, door and stopping faults and sensor failures, and is the only
place a staff reset clears them. `conditions.py` reads them through
`is_available()` and `latched()`, and adds its own movement-inhibiting
conditions through the `inhibitor` hook, so a move is refused when either
module says no. Overload is not latched (it ends when the load drops,
F-OVL); it stays with `conditions.py`, and the guard only refuses to move
an overloaded cab (N-SAF-01). Verified by
`test_decision_q27_conditions_module_can_add_an_inhibitor` and
`test_n_saf_07_clearing_overload_keeps_sensor_fault`.

## 28. "Contradictory safety-signal combination" is not listed (F-SEN-01)

F-SEN-01's acceptance criterion says "inject contradictory door
confirmations", but the SRS never says which combinations are
contradictory.

*Our decision:* contradictory are (a) a cab moving or levelling while the
door signals are valid but not "closed and locked", (b) "doors fully
open" reported while the cab is moving, (c) door lock reported valid with
no door state. Explicitly invalid are a floor position flagged valid but
missing or outside B1–24, and a load flagged valid but negative. Each is
latched as a sensor fault. Verified by
`test_f_sen_01_contradictory_door_confirmations_are_sensor_fault` and
`test_decision_q28_floor_outside_building_is_invalid`.

*Question:* is this the list Group 1 intended, and is anything missing?

## 29. When SENSOR SIGNAL TIMEOUT starts counting (F-SEN-01, N-SAF-08, DEC-18)

DEC-18 makes a periodic signal not refreshed within 0.5 s a sensor fault,
but does not say what applies before the first report after start, or
whether a report at exactly 0.5 s is in time.

*Our decision:* the timeout runs from the latest status report. Before the
first report the cab is unknown: unavailable and unable to move
(N-SAF-08), but not faulted. A report at exactly 0.5 s counts as
"within". Verified by
`test_f_sen_01_withheld_update_beyond_timeout_is_sensor_fault`,
`test_decision_q29_no_timeout_before_first_report` and
`test_decision_q29_update_exactly_at_timeout_is_in_time`.

## 30. Key-only reset and all-cabs reset (F-FLT-08 against DEC-20)

F-FLT-08 rejects a reset "with the key only", but the staff reset signal
has no field that says so. DEC-20 lets a reset apply to all cabs, while
F-FLT-08 returns a repaired cab only through a reset made at that cab.

*Our decision:* the staff reset signal implies the key (N-SEC-01); its
credential is the staff card. An empty credential, or one that
`access.is_staff()` rejects, is a key-only reset: rejected and recorded.
An all-cabs reset is recorded but clears no cab fault; we read it as the
system-level reset of F-FIR-08 / F-PWR-08, which is outside WP-2.
Verified by `test_f_flt_08_reset_with_key_only_is_rejected_and_recorded`,
`test_decision_q30_resident_card_cannot_reset` and
`test_decision_q30_all_cabs_reset_does_not_clear_cab_faults`.

## 31. "Power is sufficient" is not defined (N-SAF-01)

N-SAF-01 requires sufficient power for every move, but no requirement
defines "sufficient". Power-failure handling (F-PWR) is outside our scope
(build plan, section 07).

*Our decision:* power is sufficient while main power is present, or once
the Electricity System reports backup power on. Limiting backup travel
to BACKUP CAB LIMIT belongs to F-PWR and is not implemented. Verified by
`test_n_saf_01_no_move_when_power_insufficient` and
`test_decision_q31_backup_power_counts_as_sufficient`.

## 32. When a door timeout's "initiating condition" has cleared (F-FLT-06, F-FLT-02)

F-FLT-06 releases a latch only once its initiating condition has cleared.
For a fault the equipment reports, that is visible: the fault flag goes
away. For a door fault the EC detected itself (no confirmation within
DOOR OPERATION TIMEOUT), nothing signals that the doors are repaired.

*Our decision:* an EC-detected door fault counts as cleared while the
equipment reports no door fault, so the staff reset can clear it. The
F-FLT-09 door cycle is the real proof: if the doors still fail, the fault
latches again. Verified by
`test_decision_q32_ec_detected_door_fault_cleared_by_reset` and
`test_f_flt_09_failed_cycle_latches_door_fault_again`.

## 33. The Door Way Sensor has no validity signal (F-SEN-03, DEC-21)

F-SEN-03 reacts to an invalid Door Way Sensor and DEC-21 says the
equipment reports signal validity, but our interface carried validity
only for floor position, stopped status, door lock and load.

*Our decision:* `DOORWAY` was added to `SignalName`, and the simulator
reports its validity in every status report. This is the only change to
the shared interface. An invalid Door Way Sensor latches a sensor fault,
closing is refused, and at a landing the doors reopen. Verified by
`test_f_sen_03_invalid_doorway_sensor_during_closing_reopens`.

## 34. Opening the doors after a fault, and "empty" (F-FLT-05, UC-11, F-FLT-09)

F-FLT-05 only *permits* opening after a fault; UC-11 step 5 says the EC
*opens* the doors when the cab is stopped in a door zone. F-FLT-09 runs a
door cycle "with the cab empty" without a threshold.

*Our decision:* we follow UC-11. When a cab latches a condition while
stopped at a landing with valid door signals, the doors open once so
passengers can leave; not after a door fault, where automatic door
operation has ceased (F-FLT-02). "Empty" means below EMPTY LOAD
THRESHOLD (15 kg), as in F-CAB-09; the cycle waits until the cab is empty
and at a landing. Verified by
`test_f_flt_05_fault_at_landing_opens_doors` and
`test_f_flt_09_cycle_waits_until_cab_is_empty`.

## 35. "Simultaneous" commands at a momentary interface (N-SAF-03, N-SAF-04)

Our boundary has momentary commands (`move_up`, `open_doors`, …), not
outputs that stay on, so "simultaneous" needs a meaning.

*Our decision:* a direction stays active from the move command until a
confirmed stop; a move the other way is refused until then (N-SAF-05). A
door command stays active until its end state is confirmed. A close is
refused while an open is in progress; an open may replace a close,
because reopening is the safe direction (F-DR-06). Verified by
`test_n_saf_03_never_up_and_down_together`,
`test_n_saf_04_close_refused_while_open_in_progress` and
`test_n_saf_04_simultaneous_open_and_close_buttons`.

## 36. The assistance message is missing from the message precedence (F-CAB-26, F-FLT-05)

F-CAB-26 lists the cab messages and lets OVERLOAD win, but does not
mention "OUT OF SERVICE - PRESS ALARM FOR ASSISTANCE" (F-FLT-05,
F-ALM-03), and F-FLT-07 does not say which displays show
"OUT OF SERVICE".

*Our decision:* "OUT OF SERVICE" goes on the cab position display and on
the cab's display at every landing. The assistance message goes on the
cab message display while the cab is latched and not at a landing. On
release the displays show the floor until `cab.py` writes floor and
direction again. Precedence against OVERLOAD and card messages is left to
WP-1 and WP-6, who own the message display. Verified by
`test_f_flt_07_door_fault_alert_and_out_of_service` and
`test_f_flt_05_fault_between_floors_message_and_no_open`.

---

# WP-5 Overriding conditions (F-EM-01 … F-EM-06, F-FIR-01 … F-FIR-08, F-OVL-01 … F-OVL-04, F-ALM-01 … F-ALM-03)

## 37. How the system-level staff reset after a fire is given

The recovery paragraph under Table 3.5 requires, after a fire or power
event, that "the system-level staff reset has been received
(F-FIR-08, F-PWR-08)" — a reset distinct from the per-cab reset of
F-FLT-08. DEC-20 only says a reset "applies to one cab or to all cabs"
and is given with the staff key control. It does not say which of the
two releases the fire override, nor whether a reset at a single cab
releases it for the building.

*Our decision:* the fire override is a building-wide condition, so it is
released by a reset at any cab or by an all-cabs reset, and only after
the alarm itself has cleared. Cab-level latches stay with `safety.py`
and are unaffected. Verified by
`test_f_fir_08_alarm_cleared_plus_reset_releases` and
`test_f_fir_08_a_cab_with_another_condition_stays_unavailable`.

## 38. F-OVL-03 needs a latched condition the fault taxonomy does not have

F-OVL-03 requires an overload reported while the cab is moving to be
treated as "an abnormal load condition" that inhibits further movement
and "require[s] staff reset after the condition is resolved" — that is,
a latched condition. The equipment fault list of DEC-21 and the fault
handling of F-FLT-01 to F-FLT-09 contain no load fault, so there is no
defined kind for it to latch as.

*Our decision:* the condition is latched **once**, in `safety.py`.
`conditions.py` reports it with `report_fault(..., source="ABNORMAL_LOAD",
trigger=<cab still overloaded>)` and reads it back with
`fault_latched()`, so the existing latch, alert and staff-reset machinery
applies and a staff reset is refused while the cab is still overloaded
(N-SAF-07). An earlier version held a second copy in `conditions.py`; a
reset cleared the copy in `safety.py` first and briefly reported the cab
available while the other copy still refused to move it (PR #8 review,
B3). Verified by `test_f_ovl_03_one_latch_held_by_safety`,
`test_f_ovl_03_reset_while_still_overloaded_keeps_the_cab_out` and
`test_f_ovl_03_one_reset_after_the_load_drops_releases_both`.

## 39. Is the Alarm Bell powered between main power loss and backup power on

F-ALM-01 requires the bell to work "whenever the EC and Alarm Bell are
powered". DEC-16 says that *on backup power* the EC, displays, door
equipment and Alarm Bell remain powered, and F-PWR-01 assumes the EC
stays powered when main power is lost. Neither says whether the bell is
powered in the interval after main power is lost and before backup power
is confirmed.

*Our decision:* the bell is treated as unpowered until either main or
backup power is available, because claiming an alarm was raised when it
may not have sounded is the worse failure. Verified by
`test_f_alm_01_the_bell_is_silent_without_power` and
`test_f_alm_01_the_bell_works_on_backup_power`.

## 40. Open Door Requests at FIRE RECALL FLOOR

F-FIR-01 rejects new ordinary Elevator Requests and Floor Stop Requests
while the alarm is active. F-FIR-05 then parks each cab at FIRE RECALL
FLOOR with its doors open. The SRS does not say whether the Open Door
button still works there, and F-DR-03 is not listed among the requests
that fire handling suspends.

*Our decision:* out of scope for this module — the doors are already
open and `doors.py` owns the button. Flagged so that WP-1 and WP-6 do
not each assume the other handles it. No behaviour was implemented on
this reading.

## 41. Message precedence covers three messages, many more exist

F-CAB-26 names three cab messages and gives OVERLOAD precedence. The
implementation has more: "FIRE RECALL BLOCKED" (F-FIR-07),
"OUT OF SERVICE - PRESS ALARM FOR ASSISTANCE" (F-FLT-05, F-ALM-03,
question 36), "please clear the doorway" (F-DR-07), "floor not
permitted" (F-CAB-02) and three card messages (F-ACC-03, F-ACC-04,
F-ACC-12). Four modules write them: `access.py`, `doors.py`,
`safety.py` and `conditions.py`.

*Our decision:* within `conditions.py`, OVERLOAD outranks FIRE RECALL
BLOCKED, following the F-CAB-26 rule. The cab message display has one
arbiter, the per-cab message priority in `cab.py`; `controller.py`
routes every module's message into it. Verified by
`test_f_fir_07_overload_outranks_the_fire_message`.

---

# WP-6 Event log, Turn ON / OFF, controller (N-SEC-04, N-SEC-05, N-REL-05, F-SYS-01 … F-SYS-08)

## 42. Retention against append-only, and how a failed export is retried

N-SEC-05 requires records to be kept "for at least LOG RETENTION
PERIOD" and N-SEC-04 forbids any EC function from deleting a record.
Together they leave no moment at which a record may be removed. N-SEC-05
also says a failed export is retried, but not how soon, and that a staff
alert is sent, but not how often during a long outage.

*Our decision:* the EC never deletes a record, so every record is kept
for at least the retention period. Pruning, if the office wants it, is
done on the exported copy. A failed export keeps every record and is
retried after 300 s (the shortest LOG EXPORT INTERVAL Table 6 allows);
one staff alert is sent per run of failures, and the first success
afterwards is recorded. After a restart all stored records are offered
again, because whether the last ones reached the office is unknown; the
office copy keys on the sequence number. Verified by
`test_n_sec_05_failed_export_alerts_keeps_and_delivers_after_reconnect`,
`test_n_sec_05_records_are_kept_not_deleted` and
`test_n_rel_05_records_survive_a_restart_and_pass_the_check`.

## 43. When several cabs return to service at the same instant (F-DSP-04, 3.2.2.2 rule 5)

Rule 5 re-evaluates unassigned requests "whenever a cab becomes
available" (our question 25 widened that to any state change). The SRS
does not say what happens when one input returns several cabs at once:
main power restored, Turn ON, the fire override released, a building
staff reset. Such an input reaches the cabs one after another. Assigning
on the first cab's report gives a waiting request to whichever cab
happens to be told first. That is cab 1, because of the order the cabs
are listed in, so the choice is not the nearest cab as F-DSP-04 requires.
Found in the live console: after a power cut, UP at 16 went to cab 1 at
the lobby, not to cab 3 waiting at 15.

*Our decision:* an input that reaches every cab is delivered to all of
them before the dispatcher chooses. The controller wraps the power
event, the fire alarm, the system key and the staff reset in
`Dispatcher.holding_evaluation()`. Inside it a cab that becomes
unavailable still gives its requests back at once (F-DSP-14). Only the
choice of a new cab waits, and it is still made in the same simulated
instant, so F-DSP-25 timing is unchanged. We rejected deferring every
re-evaluation to the end of the instant. It would change behaviour for
single-cab changes too, and 14 existing tests of F-DSP-14 and F-FLT-03
rightly expect the reassignment within the same call. Verified by
`test_f_dsp_04_cabs_returning_in_one_input_are_compared_together`,
`test_decision_q43_holding_still_reassigns_a_lost_cabs_requests` and
`test_f_dsp_04_power_restored_waiting_request_goes_to_nearest_cab`.

---

# Wear balancing — the new NFR (N-WEAR-01 … N-WEAR-04, F-DSP-31/32)

Not in the Group 1 SRS. The note we received, the IDs we gave it and the
evidence are in `docs/nfr-wear-balancing.md`. These items are questions
to whoever owns the note, not to Group 1. Every decision is in the code
and verified by the test named next to it in `tests/test_wear.py`.

## 44. "All units" includes the goods cab, which cannot be balanced

The note limits the spread between "all units". DEC-02 keeps the goods
cab (cab 5) outside group dispatching, so the dispatcher never chooses
it and has nothing with which to steer its distance. In our simulations
it travelled 0 floors, so any spread that includes it would be 100 %.

*Our decision:* every cab is counted and logged, but the spread is taken
over the four passenger cabs only. Verified by
`test_decision_q44_the_goods_cab_is_counted_but_not_in_the_spread`.

## 45. What "2 %" is measured against, and when

The note gives no denominator (the maximum, the mean, the minimum), does
not say whether the spread is checked continuously or once a month, and
does not say whether "a month" means the floors of that month alone or
the counters since the last reset. Read literally, the two limits also
overlap: if the cumulative counters are within 2 % at every month end,
they are within 2 % at the end of month 6 as well, so the 5 % limit
never binds.

*Our decision:* spread = (maximum − minimum) / maximum of the cumulative
counters since the last reset. It is recorded at every month end
(`WEAR_MONTH_END`, checked against 2 %) and at the period end
(`WEAR_COUNTERS_RESET`, checked against 5 %). We read the 5 % as a hard
ceiling and the 2 % as the target the controller steers to. Verified by
`test_decision_q45_spread_is_relative_to_the_busiest_cab`,
`test_decision_q45_each_month_end_records_counters_and_spread` and
`test_decision_q45_the_period_end_records_the_six_month_spread`. These
tests check that and when the spread is recorded, not that it stays within
2 % or 5 %. N-WEAR-02 rests on a manual 31-day run and N-WEAR-03 is
unverified (`docs/nfr-wear-balancing.md`).

## 46. Which travel counts

The dispatcher steers only hall calls. A cab also moves for Floor Stop
Requests, in SERVICE mode, on a fire recall and when it parks at Turn
OFF. The note does not say whether those floors count.

*Our decision:* every floor counts, whatever the cab was doing, because
the machine wears the same way. The dispatcher compensates through the
hall calls it does control. Verified by
`test_n_wear_01_the_controller_counts_every_floor_a_cab_travels`.

## 47. "Trip counter" against distance

The limits are stated in distance ("e.g., number of floors"), but the
reset applies to a "trip counter". Trips (departures, door cycles) and
floors are different measures of wear.

*Our decision:* the counter counts floors. Trips are not counted. If door
cycles matter as well, that is a second counter and a second limit, not
this one. Verified by `test_n_wear_01_each_floor_report_adds_the_floors_moved`.

## 48. The note's hierarchy, as written, breaks the limit and three Vital requirements

The note switches to the balance logic once the spread reaches 2 %. At
that moment the limit is already broken. Right after a reset every
counter is near zero, so the first trip makes the spread 100 % and the
balance logic would run for days. Ranking the balance logic above
distance also overrides F-DSP-04 and F-DSP-05 (Vital), and every tie
goes to the lowest cab ID under F-DSP-06 (Vital), which is the main
cause of the imbalance.

*Our decision:* the hierarchy is kept, with three changes. (1) When
several cabs are at the same distance, the counter decides first, before
the idle cab (F-DSP-05) and the lowest cab ID (F-DSP-06) (F-DSP-31). This
removes most of the drift without sending any cab farther. (2) The balance
logic switches on at 1.5 % and off at 1.0 %, never before the busiest
cab has travelled 200 floors (F-DSP-32). (3) While it is on, it may
choose a cab at most 4 floors farther than the nearest. Eligibility is
never relaxed and wear never delays an assignment. F-DSP-05 and F-DSP-06
therefore decide only between equal counters, at all times, so their
acceptance criteria fail whenever the cab they name has travelled more.
F-DSP-04 is broken only while balancing is on and only within that bound.
All three are deliberate changes for the NFR and are declared in section 3
of the review report. `WEAR_BALANCING_ENABLED = False` restores the SRS
rule. Revised in review on 18 Nov: the first version put the counter after
the idle cab, so F-DSP-05 held whenever balancing was off. Verified by
`test_decision_q48_no_balancing_before_the_minimum_floors`,
`test_decision_q48_trigger_at_or_above_the_limit_is_a_configuration_error`
and the `test_f_dsp_31_*` and `test_f_dsp_32_*` tests.

## 49. A passenger cab that stands still for a long time

The spread is taken over all four passenger cabs (question 44). A cab
that is out of service for days, for example with a fault waiting for
repair, held in HOLD or under maintenance, travels no floors while the
other three keep counting. Neither the note nor questions 44 to 48 say
what should happen then. With the first version of the code:

1. **Balancing stays on for as long as the cab is out.** The cab that is
   out has the lowest counter, so the spread stays above `WEAR_BALANCE_TRIGGER`.
   F-DSP-32 keeps sending the other three cabs up to 4 floors farther, for
   a spread it cannot close while that cab is ineligible (F-DSP-02).
2. **The 2 % limit can be broken and nobody is told.** The month-end
   spread is written to the event log (`WEAR_MONTH_END`), but nothing
   compares it with 2 % and no staff alert is sent. For scale: in the
   31-day normal-profile run each passenger cab travelled about
   13 600 floors a day, so one day out of service leaves a cab about 3 %
   behind at the end of that month unless it catches up.
3. **When the cab returns, it is preferred for most calls.** It has the
   smallest counter, so it wins every distance tie (F-DSP-31) and, while
   balancing is on, every call where it is at most 4 floors farther than
   the nearest cab (F-DSP-32), until its counter catches up. A cab just
   back from repair takes the largest share of the work.

*Question:* what should the controller do while a passenger cab is out of
service, and what should staff be told?

*Options:*

- **A. Keep the measure, alert staff.** Count all four cabs as now. Send a
  staff alert (Table 5, "Staff alerts", through `send_staff_alert`) when a
  month-end spread is above 2 % or the period-end spread is above 5 %. The
  smallest change. It makes a breach visible but changes nothing in 1 or 3,
  and it adds a reason for an alert that Table 5 does not list.
- **B. Steer only by the cabs in service.** Decide the F-DSP-32 on/off
  mode from the passenger cabs that are in service, but keep recording all
  four at month ends (with the alert from A). This removes 1. A returning
  cab rejoins the mode decision and is caught up within the 4-floor bound,
  so 3 remains, at a limited cost to waiting time.
- **C. Limit the catch-up.** Steer a returning cab by a counter raised to
  the lowest of the others, while the log keeps its real floors. This
  removes 3, but the counters the dispatcher uses would no longer be the
  ones N-WEAR-02 measures, so the limit could be broken by design.
- **D. Excuse the time out of service.** Record a month in which a cab was
  out for longer than an agreed time, but do not judge it against 2 %.
  This changes the requirement itself and needs whoever owns the note to
  agree.

A and B can be combined; C and D change what the NFR measures.

*Our decision (review, 19 Nov):* A and B together.

- **A.** All four passenger cabs are still counted. When a
  `WEAR_MONTH_END` spread is above 2 % (N-WEAR-02) or the
  `WEAR_COUNTERS_RESET` spread is above 5 % (N-WEAR-03), `wear.py` also
  writes a `WEAR_LIMIT_EXCEEDED` record giving the period, the counters and
  the spread. The event log sends every such record as a staff alert
  through `send_staff_alert`, the way it raises its own alerts, so
  `wear.py` still only measures. A spread exactly at the limit is not a
  breach. This adds an alert reason that Table 5 does not list; it belongs
  to the new NFR and is declared in section 3 of the review report.
- **B.** `Dispatcher._wear_picture` decides the F-DSP-32 on/off mode from
  the passenger cabs whose view is `in_service`, the flag eligibility
  already uses (F-DSP-02, F-DSP-12), so "out of service" needs no new
  definition. With fewer than two passenger cabs in service, balancing is
  off. `WEAR_MIN_FLOORS` is part of that decision and is applied to the
  same cabs: the busiest cab in service must have travelled that far.
- **Unchanged:** the month-end and period-end records, and the alert, use
  all four cabs, so what N-WEAR-02 and N-WEAR-03 measure stays as it is.
  F-DSP-31 and F-DSP-32 rank by the real counters, so a returning cab is
  still caught up within the 4-floor bound (effect 3 above). That is what
  the NFR asks for, and we accept it.

This removes effects 1 and 2: balancing switches off while a cab is out,
and a breach reaches staff. Rejected: C, because the dispatcher would
steer by other numbers than the ones the limit is measured on; D, because
it changes the requirement, which is not ours to do. Verified by
`test_decision_q49_month_end_spread_above_2_percent_alerts_staff`,
`test_decision_q49_month_end_spread_at_2_percent_sends_no_alert`,
`test_decision_q49_period_end_spread_above_5_percent_alerts_staff`,
`test_decision_q49_period_end_spread_at_5_percent_sends_no_period_alert`,
`test_decision_q49_a_cab_out_of_service_and_far_behind_keeps_balancing_off`,
`test_decision_q49_a_returning_cab_counts_again_in_the_mode_decision` and
`test_decision_q49_with_fewer_than_two_cabs_in_service_balancing_is_off`.
