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
