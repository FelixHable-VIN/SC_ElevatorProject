# Wear balancing — a new non-functional requirement

Not part of the Group 1 SRS. It reached the team as a note for a new
NFR. This page holds its wording, the IDs we gave it, how we read it, how
it is built and the evidence that it is met. The interpretations we had
to choose are items 44 to 48 of `docs/open-questions.md`.

## The note as received

> - New elevator controller algorithm to balance the "wear and tear" of
>   each unit as evenly as practical.
> - In particular, the difference between the distances (e.g., number of
>   floors) accumulated by all units be kept in under 2% a month (between
>   the minimum and maximum distances) and at most 5% in 6 months.
> - "Trip counter" will be reset every 6 months.
> - Idea: combine the two logics for dispatching in a hierarchy. The
>   condition "difference between the distances accumulated by units
>   should be kept under 2%" is the higher priority: as long as the
>   difference is under 2%, the dispatcher relies on the distance logic.

## Requirements, with the IDs we gave them

| ID | Requirement | Acceptance criterion | Test |
|---|---|---|---|
| N-WEAR-01 | The EC shall count the floors travelled by every cab in the current wear period. | A cab rides 1 → 9: its counter grows by 8; the others do not change. | `test_n_wear_01_*` |
| N-WEAR-02 | The relative spread (max − min) / max of the passenger cabs' counters shall not exceed 2 % at any month end of the period. | One simulated month of traffic: the `WEAR_MONTH_END` record shows a spread ≤ 2 %. | `test_n_wear_02_*`, `ui/wear_run.py` |
| N-WEAR-03 | The same spread shall not exceed 5 % at the end of the six-month period. | The `WEAR_COUNTERS_RESET` record shows a spread ≤ 5 %. | `test_n_wear_03_*` |
| N-WEAR-04 | The counters shall restart from zero every `WEAR_RESET_MONTHS` (6) calendar months. | Six months after the period start every counter reads 0 and the reset is logged. | `test_n_wear_04_*` |
| F-DSP-31 (ours) | When distance and the idle tie-break leave several eligible cabs, the cab with the smallest counter wins; the lowest cab ID decides only between equal counters. | Cabs 1 and 3 idle at the same distance, cab 1 has travelled more: cab 3 is assigned. | `test_f_dsp_31_*` |
| F-DSP-32 (ours) | While the spread is too large, the eligible cab with the smallest counter at most `WEAR_DETOUR_LIMIT` floors farther than the nearest wins. The mode switches on at `WEAR_BALANCE_TRIGGER` and off at `WEAR_BALANCE_RELEASE`. | Spread 4 %, cab 3 one floor farther and least travelled: cab 3 is assigned. | `test_f_dsp_32_*` |

## The hierarchy as built

```
1. eligibility (rule 1, F-DSP-02/08/09/12)       never relaxed for wear
2. balancing mode on?  (spread >= TRIGGER, off at <= RELEASE,
                        never before WEAR_MIN_FLOORS)
      yes -> least travelled within nearest + WEAR_DETOUR_LIMIT    F-DSP-32
      no  -> nearest (F-DSP-04), idle (F-DSP-05),
             least travelled (F-DSP-31), lowest cab ID (F-DSP-06)
```

The note's idea is kept: the distance logic decides while the spread is
small, and the balance logic takes over when it is not. We changed three
things, each for a reason we found while prototyping:

1. **The switch happens before the limit, not at it.** Switching at 2 %
   means the limit is already broken when the correction starts. Balancing
   turns on at 1.5 % and off at 1.0 %. The gap stops the mode from
   flapping on every call.
2. **The balance logic has a bound.** Picking the least-worn cab anywhere
   in the shaft raised the average wait by 17 % in our prototype. With a
   limit of 4 extra floors the counters still converge and the wait is
   almost unchanged.
3. **The last tie-break uses wear.** Most of the imbalance comes from
   F-DSP-06: every tie goes to cab 1, for example when several idle cabs
   wait at the lobby. Using the counter before the cab ID removes most of
   the drift at no cost to waiting time, so the balancing mode rarely
   needs to act.

`WEAR_BALANCING_ENABLED = False` restores F-DSP-04 to F-DSP-06 exactly.

## Effect on the SRS

| SRS requirement | Effect |
|---|---|
| F-DSP-04, F-DSP-05 (Vital) | Hold whenever balancing mode is off. While it is on, a cab up to `WEAR_DETOUR_LIMIT` floors farther may be chosen, which breaks their acceptance criteria in those cases. A deliberate change, declared in the review report. |
| F-DSP-06 (Vital) | The lowest cab ID becomes the last tie-break, after the counters. Its acceptance criterion ("cabs 1 and 3 idle at the same distance: cab 1") holds when the counters are equal. |
| F-DSP-01, F-DSP-25 | Unaffected: wear only chooses among eligible cabs and never delays an assignment. |
| N-PERF-05 | See the evidence below: the average wait changes by well under a second. |

## Parameters (`ec/config.py`)

| Parameter | Default | Range | Meaning |
|---|---|---|---|
| `WEAR_BALANCING_ENABLED` | True | — | False: the SRS rule only |
| `WEAR_BALANCE_TRIGGER` | 0.015 | 0.001 – 0.019 | spread that turns balancing on; must be below 2 % |
| `WEAR_BALANCE_RELEASE` | 0.010 | 0 – 0.019, below the trigger | spread that turns it off |
| `WEAR_MIN_FLOORS` | 200 | ≥ 0 | no balancing before the busiest cab has travelled this far |
| `WEAR_DETOUR_LIMIT` | 4 | 0 – building height | extra floors a balancing choice may cost |
| `WEAR_RESET_MONTHS` | 6 | 1 – 12 | length of the wear period |

## Where it lives

- `ec/wear.py` measures: counters, month ends, the reset, storage.
- `ec/dispatcher.py` decides: `select_cab(..., travelled, detour_limit)`
  and the on/off mode in `Dispatcher._wear_picture`.
- `ec/controller.py` wires it: the wear meter hears every Floor Sensor
  report before the cab, and the dispatcher reads its counters. The
  controller gains an optional `wear_path` so the counters survive a
  restart.
- `ui/wear_run.py` runs the long simulations below.

## Evidence

`python3 -m ui.wear_run`, seeded, Table 3.7 timing. "Residential" sends
45 % of passengers up from the lobby, 45 % down to it and 10 % between
floors at 120 calls an hour. "Normal" is the Table 3.7 normal profile:
random floors, one call every 20 s.

| Run | Balancing | Floors cab 1 / 2 / 3 / 4 | Spread | Average wait | 95th pct |
|---|---|---|---|---|---|
| Residential, 2 days | off | 24205 / 21254 / 19359 / 17004 | 29.75 % | 12.6 s | 39 s |
| Residential, 2 days | on | 20568 / 20494 / 20504 / 20501 | 0.36 % | 12.7 s | 39 s |
| Normal, 2 days | off | 27567 / 26823 / 26732 / 26425 | 4.14 % | 19.7 s | 52 s |
| Normal, 2 days | on | 27058 / 27079 / 27024 / 27012 | 0.25 % | 20.1 s | 53 s |

The SRS rule alone breaks N-WEAR-02 under both profiles. With balancing
the spread stays far inside the limit and waiting time moves by less
than half a second.

A six-month run (N-WEAR-03) would take about 25 hours of real time and
was not done. Since the six-month spread is computed over the same
cumulative counters that the month-end checks already keep below 2 %, it
cannot exceed 5 % unless a single month does (item 45).
