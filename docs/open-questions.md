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

<<<<<<< HEAD
# WP-4 Floor access control (F-ACC-01 … F-ACC-13, N-SEC-02/03)

Raised while building `ec/access.py`. Every "Our decision" below is
implemented and verified by the test named next to it in
`tests/test_access.py`. Item 18 belongs to WP-1 (`ec/cab.py`) and is still
a proposal. The full design note is `docs/wp4-access-control.md`.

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

*Proposed assumption (for WP-1, not implemented in WP-4):* F-CAB-03. The
press is ignored silently, the request and its lit lamp stay as they are,
and N-SEC-03 still holds because the queue doesn't change.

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
=======
# WP-3 Group dispatching (F-DSP-01 … F-DSP-15, F-DSP-23 … F-DSP-25)

Raised while building `ec/dispatcher.py`. Every "Our decision" below is
implemented and verified by the test named next to it in
`tests/test_dispatcher.py`. Items 9–20 belong to WP-4 (floor access
control) and live on its branch until it is merged.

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
>>>>>>> origin
