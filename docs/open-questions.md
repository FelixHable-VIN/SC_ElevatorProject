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
