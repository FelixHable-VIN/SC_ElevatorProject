# SC_ElevatorProject — context for Claude Code

We are implementing Group 1's SRS (Group Elevator Controller) as a software simulation.

## Always loaded
@CONTRIBUTING.md
@docs/build-plan.md

## The full spec (not auto-loaded, too long)
- `docs/srs-group1.txt` is the complete Group 1 SRS as plain text (from `docs/Group No. 1 SRS.pdf`).
- Before implementing or testing any requirement, grep `docs/srs-group1.txt` for its ID
  (e.g. `F-CAB-02`, `N-SEC-03`) and read the requirement, its acceptance criterion,
  and every use case or DEC entry that cites it.
- Anything ambiguous or contradictory goes into `docs/open-questions.md` with its
  requirement ID. Stop and ask; never resolve it with a private assumption in code.
