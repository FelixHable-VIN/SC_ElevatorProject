# How we work on this repository

Short rules so six people can work on one state machine without
destroying each other's work.

## Branches

- `main` is always green: the test suite passes on it, every time.
- Nobody pushes to `main` directly. Every change arrives as a pull request.
- One branch per stage or requirement block, named after it:
  `stage-2-doors`, `stage-5-dispatching`, `fix/f-dr-06-reopen`.

## Pull requests

- One PR = one stage or one coherent block of requirements. Not "a week of work".
- The PR description lists the requirement IDs it implements, e.g.
  `Implements F-DR-01 … F-DR-11`.
- Every requirement implemented in the PR has at least one test named
  after it (see below).
- One other team member reviews and approves before merge. The reviewer
  checks the tests against the SRS wording, not only the code.
- CI must be green. A red build is never merged.

## Test naming

The test name carries the requirement ID. This is how we build the
Phase 3 traceability evidence without extra work later:

```python
def test_f_dr_01_doors_stay_open_for_period_time(self):
    ...
```

Rule of thumb: every acceptance criterion in SRS Section 3 becomes one
test. If a criterion cannot be tested, that is a finding to report, not a
reason to skip it.

## Two rules that must not be broken

1. No real clock anywhere outside `ec/clock.py`.
2. The controller never imports `ec/simulator.py`.

Both are easy to violate by accident and expensive to repair later.

## Division of work

Stage 1 is built by one person. From Stage 2 onwards the work splits
along module boundaries, so that two people rarely edit the same file:

| Area | Files |
|---|---|
| Doors | `ec/doors.py` |
| Single-cab movement | `ec/cab.py` |
| Dispatching | `ec/dispatcher.py` |
| Access control | `ec/access.py` |
| Emergencies | `ec/conditions.py` |
| Event log | `ec/eventlog.py` |
| UI | `ui/` |

If two people must touch the same file, agree who goes first. Merge
conflicts in a state machine are worse than waiting an hour.

## Open questions to Group 1

Collected in `docs/open-questions.md`. Anything ambiguous in the SRS goes
there with its requirement ID — not into a private assumption in the code.
