# WP-1 — Cab Movement and Pending Queue

Implementation: `ec/cab.py`
Tests: `tests/test_cab.py`

## Scope

`Cab` implements the dispatcher contract (`CabView`, `assign_hall_call`,
`cancel_hall_call`) and the single-cab request/movement behaviour:

- F-CAB-01..04: register, validate, de-duplicate and handle current-floor requests.
- F-CAB-05: desirable long-press cancellation before the slowdown point.
- F-CAB-06..08: ignore inhibited inputs, retain behind-the-cab requests, clear a
  request when its stop begins opening.
- F-CAB-09: desirable nuisance-call cancellation when the cab is empty after a stop.
- F-CAB-10..18: closed-and-locked/load interlocks, collective operation,
  slowdown/stop, late-request handling, idle behaviour, sensor position updates
  and levelling timeout fault reporting.
- F-CAB-20..26: position/landing displays, floor lamps, arrival indicators,
  chime, voice announcement, mode display and message precedence.

F-CAB-19 (desirable automatic re-levelling after a stopping fault) is not
implemented. A failed levelling confirmation raises `STOPPING_FAULT` and leaves
the cab unavailable; this avoids attempting a movement that the current safety
monitor has already latched against. This limitation must remain visible in the
Phase 2 review report.

## Main objects

- `PendingQueue`: unique set of selected floor destinations.
- `Cab`: one cab's mode, position, load, motion, queue, assigned hall calls and
  movement policy.
- `DoorController`: one cab's door state machine. `Cab` creates it by default
  and provides callbacks for door closing, faults and message arbitration.

`Cab.view()` returns the `CabView` consumed by the dispatcher. A stopped cab
with no Floor Stop Requests reports `idle=True`; the dispatcher separately
considers the assigned hall calls it has given the cab.

## Collective operation

While travelling, a cab keeps its direction if a reachable request remains
ahead. Requests behind it stay queued. When no reachable stop remains ahead,
the cab reverses after a confirmed stop. A request arriving after its slowdown
point has passed is not served on that pass (F-CAB-14); the cab continues to a
safe next floor and returns for it. If the last moving request is cancelled,
the cab similarly completes to the next floor and becomes idle there.

An idle cab assigned a hall call may approach the pickup floor from either side.
After pickup it adopts the direction requested by the waiting passenger.

## Safety and observer wiring

Production wiring must pass `SafetyMonitor` to `Cab`; `Cab` then uses only
`monitor.guard` for movement and door commands. Equipment signals must be
routed to the safety monitor **first**, then to the cab (and any other
controller). The monitor's `cancel_floor_stops` callback can call
`cab.cancel_floor_stops(cab_id, reason)`.

Example wiring order:

```python
cab = Cab(cab_id, clock, equipment, config, safety=monitor)
access = AccessControl(
    clock, equipment, config,
    show_message=cab.set_access_message,
)
cab.access_control = access
cab.attach_dispatcher(dispatcher)
```

The system-level observer/router is responsible for forwarding every signal to
`monitor` before `cab`. The system-level controller is also responsible for
staff authorization before forwarding a mode-key request. Unit tests may omit
the safety monitor when testing the cab in isolation; deployed integration
must not.

## Message precedence

The cab arbitrates its own message sources in this order:

1. safety / assistance message (when routed through the cab message API),
2. `OVERLOAD`,
3. doorway obstruction,
4. `floor not permitted`,
5. card/access messages,
6. informational messages.

For the intended access-control integration, construct `AccessControl` with
`show_message=cab.set_access_message`. Door messages are wired by the default
`DoorController` created by `Cab`.

## Verification

Run the full suite from the repository root:

```bash
python -m unittest discover -s tests -t .
```

Current local result: **315 tests, 0 failures, 2 intentional skips**.
