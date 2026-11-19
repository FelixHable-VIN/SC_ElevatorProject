# Wear balancing — a new non-functional requirement

Not part of the Group 1 SRS. It reached the team as a note for a new
NFR. This page holds its wording, the IDs we gave it, how we read it, how
it is built and the evidence for it, including what is not yet verified.
The interpretations we had to choose are items 44 to 49 of
`docs/open-questions.md`.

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
| N-WEAR-02 | The relative spread (max − min) / max of the passenger cabs' counters shall not exceed 2 % at any month end of the period. | One simulated month of traffic: the `WEAR_MONTH_END` record shows a spread ≤ 2 %. | No automated test. Manual 31-day run of `ui/wear_run.py`, see Evidence. |
| N-WEAR-03 | The same spread shall not exceed 5 % at the end of the six-month period. | The `WEAR_COUNTERS_RESET` record shows a spread ≤ 5 %. | **Unverified.** No test and no six-month run. |
| N-WEAR-04 | The counters shall restart from zero every `WEAR_RESET_MONTHS` (6) calendar months. | Six months after the period start every counter reads 0 and the reset is logged. | `test_n_wear_04_*` |
| F-DSP-31 (ours) | When several eligible cabs are at the same smallest distance, the cab with the smallest counter wins. The idle cab (F-DSP-05) and then the lowest cab ID (F-DSP-06) decide only between equal counters. | Cab 2 serving and idle cab 3 at the same distance, cab 3 has travelled more: cab 2 is assigned. Cabs 1 and 3 idle at the same distance, cab 1 has travelled more: cab 3 is assigned. | `test_f_dsp_31_*` |
| F-DSP-32 (ours) | While the spread between the passenger cabs in service is too large, the eligible cab with the smallest counter at most `WEAR_DETOUR_LIMIT` floors farther than the nearest wins. The mode switches on at `WEAR_BALANCE_TRIGGER` and off at `WEAR_BALANCE_RELEASE`. | Spread 4 %, cab 3 one floor farther and least travelled: cab 3 is assigned. | `test_f_dsp_32_*` |

## The hierarchy as built

```
1. eligibility (rule 1, F-DSP-02/08/09/12)       never relaxed for wear
2. balancing mode on?  (spread >= TRIGGER, off at <= RELEASE,
                        never before WEAR_MIN_FLOORS; both over the
                        passenger cabs in service only, question 49)
      yes -> least travelled within nearest + WEAR_DETOUR_LIMIT    F-DSP-32
             (ties: nearest, idle, lowest cab ID)
      no  -> nearest (F-DSP-04), least travelled (F-DSP-31),
             idle (F-DSP-05), lowest cab ID (F-DSP-06)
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
3. **Wear breaks every distance tie.** Most of the imbalance comes from
   F-DSP-06: every tie goes to cab 1, for example when several idle cabs
   wait at the lobby. When two or more cabs are at the same distance, the
   counter decides first, before the idle rule (F-DSP-05) and the cab ID
   (F-DSP-06). This removes most of the drift without sending any cab
   farther, so the balancing mode rarely needs to act. The first version
   put the counter after the idle rule; the order was changed in review
   on 18 Nov (question 48).

`WEAR_BALANCING_ENABLED = False` restores F-DSP-04 to F-DSP-06 exactly.

Two more rules cover a passenger cab that is out of service for a long
time (question 49):

- **The mode is decided from the cabs in service.** A cab that stands
  still stops its counter; counted in the mode decision, it would keep
  balancing on for as long as it is out. The on/off decision therefore
  uses only the passenger cabs whose view is `in_service`, and with fewer
  than two of them balancing is off. The ranking still uses the real
  counters, so a returning cab is caught up within the 4-floor bound.
- **A breach reaches staff.** The month-end and period-end records still
  cover all four passenger cabs. When the spread at a month end is above
  2 %, or at the period end above 5 %, `wear.py` writes
  `WEAR_LIMIT_EXCEEDED` and the event log sends it as a staff alert.

## Effect on the SRS

| SRS requirement | Effect |
|---|---|
| F-DSP-04 (Vital) | Holds whenever balancing mode is off. While it is on, a cab up to `WEAR_DETOUR_LIMIT` floors farther may be chosen, which breaks its acceptance criterion in those cases. |
| F-DSP-05 (Vital) | Changed at all times, not only while balancing is on: at the same distance the cab with the smaller counter wins, idle or not. The idle cab wins only between equal counters. Its acceptance criterion (Example 2: "idle cab 3 is chosen over cab 2 at the same distance") fails whenever cab 3 has travelled more than cab 2. |
| F-DSP-06 (Vital) | Changed at all times: the lowest cab ID decides only between equal counters and equal idle status. Its acceptance criterion ("cabs 1 and 3 idle at the same distance: cab 1 is assigned") fails whenever cab 1 has travelled more than cab 3. Counters are rarely equal, so in practice the counter, not the cab ID, decides almost every such tie. |
| All three | Deliberate changes, made for this NFR. They must be declared in section 3 of the review report (`docs/srs-review.md`). `WEAR_BALANCING_ENABLED = False` restores all three exactly. |
| F-DSP-01, F-DSP-25 | Unaffected: wear only chooses among eligible cabs and never delays an assignment. |
| N-PERF-05 | See the evidence below: the average wait changes by well under a second. |
| Table 5, staff alerts | A new reason for an alert: a wear limit broken at a month end or the period end. Ours, for this NFR; declared in section 3 of the review report. |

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

- `ec/wear.py` measures: counters, month ends, the reset, storage, and
  a `WEAR_LIMIT_EXCEEDED` record when a limit is broken.
- `ec/dispatcher.py` decides: `select_cab(..., travelled, detour_limit)`
  and the on/off mode in `Dispatcher._wear_picture`, from the cabs in
  service.
- `ec/eventlog.py` sends every `WEAR_LIMIT_EXCEEDED` record as a staff
  alert (`STAFF_ALERT_KINDS`).
- `ec/controller.py` wires it: the wear meter hears every Floor Sensor
  report before the cab, and the dispatcher reads its counters. The
  controller gains an optional `wear_path` so the counters survive a
  restart.
- `ui/wear_run.py` runs the long simulations below.
- `ui/wear_watch.py` shows it in the live console: counters, spread and
  mode, and for every assignment which rule chose the cab. It asks
  `select_cab` what the SRS rule alone would have chosen at that moment.
  The live console can start three weeks into a period with uneven
  counters (`UNEVEN_WEAR`, loaded through `wear_path`), with balancing on
  or off; replay scenario *Wear balancing* tells the same story.

## Evidence

`python3 -m ui.wear_run`, seeded, Table 3.7 timing. "Residential" sends
45 % of passengers up from the lobby, 45 % down to it and 10 % between
floors at 120 calls an hour. "Normal" is the Table 3.7 normal profile:
random floors, one call every 20 s.

| Run | Balancing | Floors cab 1 / 2 / 3 / 4 | Spread | Average wait | 95th pct |
|---|---|---|---|---|---|
| Residential, 2 days | off | 24205 / 21254 / 19359 / 17004 | 29.75 % | 12.6 s | 39 s |
| Residential, 2 days | on | 20442 / 20439 / 20447 / 20434 | 0.06 % | 12.7 s | 39 s |
| Normal, 2 days | off | 27567 / 26823 / 26732 / 26425 | 4.14 % | 19.7 s | 52 s |
| Normal, 2 days | on | 26993 / 26919 / 27013 / 26984 | 0.35 % | 20.2 s | 54 s |
| Residential, 31 days | on | 317253 / 317254 / 317255 / 317272 | 0.01 % | 12.8 s | 41 s |
| Normal, 31 days | on | 420525 / 420440 / 420342 / 420822 | 0.11 % | 20.3 s | 55 s |

The month-end records the wear meter wrote in the 31-day runs
(N-WEAR-02):

```
2026-12-17 10:00:00.5  WEAR_MONTH_END  month 1 of 6: cab 1 306641, cab 2 306666, cab 3 306656, cab 4 306614 floors; spread 0.02%   (residential)
2026-12-17 10:00:00.5  WEAR_MONTH_END  month 1 of 6: cab 1 406653, cab 2 406764, cab 3 406671, cab 4 406657 floors; spread 0.03%   (normal)
```

All rows were measured with the tie order agreed in review on 18 Nov
(counter before the idle rule). The SRS rule alone breaks N-WEAR-02 under
both profiles. With balancing the month-end spread is under 0.1 %. The
worst daily sample over the month was 1.05 %, on day 1 of the normal run;
after day 2 no daily sample was above 0.4 %. The average wait moves by
less than a second and stays well inside N-PERF-05 (35 s average, 90 s for
95 %). The balancing mode switched 68 and 66 times, all within the first
two days. After that the tie-break of F-DSP-31 alone keeps the counters
together. No passenger gave up in either run.

## What is not verified

- **No unit test checks either limit.** The tests named after question 45
  check that the spread is written at each month end and at the period
  end, not that it stays within 2 % or 5 %. CONTRIBUTING asks for one test
  per acceptance criterion; for N-WEAR-02 and N-WEAR-03 that is not
  practical, because each needs weeks of simulated traffic, and we report
  it here as a finding instead.
- **N-WEAR-02 rests on a manual run.** The evidence is one seeded 31-day
  run per traffic profile, above. CI does not repeat it, so any change to
  dispatching makes it stale until the runs are done again.
- **N-WEAR-03 is unverified.** No six-month run has been done (it takes
  several hours of real time) and no test covers it. We expect the 5 %
  limit to hold, because it applies to the same cumulative spread as the
  2 % limit, but that is an expectation, not a measurement.
- **Every cab stays in service in these runs.** A passenger cab out of
  service for days stops its counter, and the others pull ahead. Balancing
  then switches off rather than chasing a gap it cannot close, so the limit
  can still be broken; when it is, staff now get an alert at that month
  end or period end (question 49). Once the cab returns it is caught up
  within the 4-floor bound. No long run with a cab out of service has been
  done, so how quickly it catches up is not measured.
