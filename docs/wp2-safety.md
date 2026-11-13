# WP-2 Safety guard, faults, sensors: design note

Branch: `stage-4-safety`
Implements N-SAF-01 … N-SAF-08 and the safety share of N-SAF-09,
F-FLT-01 … F-FLT-09, F-SEN-01 … F-SEN-05 (SRS 3.2.8.5, 3.2.8.7, 3.5.3).
Status: implemented, 57 tests in `tests/test_safety.py`, full suite green.

---

## Files

| File | Purpose |
|---|---|
| `ec/safety.py` | `SafetyMonitor` (safety state, latches, reset) and `GuardedEquipment` (the only path for move and door commands). |
| `tests/test_safety.py` | One test per acceptance criterion, plus `test_decision_qNN_*` for every decision. |
| `docs/open-questions.md` items 27–36 | The SRS gaps behind each decision, with the test that verifies it. |
| `ec/signals.py` | **Changed:** `SignalName.DOORWAY` added (question 33). |
| `ec/simulator.py` | **Changed, one line:** reports the Door Way Sensor validity. |
| `ec/doors.py` | **Changed:** `reset_fault()` added, so a staff reset can clear F-FLT-02. |

## How it works

```
 cab.py / doors.py        move_up(), open_doors(), close_doors() ...
        │
        ▼
 monitor.guard  (GuardedEquipment) ──asks──► SafetyMonitor
        │ only if allowed                     (live signals + latches per cab)
        ▼                                           ▲
 equipment (simulator or hardware) ───signals───────┘
```

- **The guard.** `GuardedEquipment` has the same interface as the
  equipment. Before every move, open and close it asks the monitor. A
  refused command is dropped and recorded with every reason that failed.
  `stop` and `slow_down` always pass. Cab and door code only ever receive
  `monitor.guard`, so nothing can get around it (N-SAF-06).
- **Live signals only.** The monitor builds each cab's state from status
  reports and signals. Nothing is known at start, so nothing moves until
  the first report (N-SAF-08). A report missing for more than 0.5 s is a
  sensor fault (F-SEN-01).
- **Latches.** Emergency Stop, equipment, door and stopping faults, and
  sensor failures each become a `LatchedCondition` with a
  `trigger_active` flag. Latching stops the cab, sends the staff alert,
  shows OUT OF SERVICE, cancels the cab's floor stops and makes the cab
  unavailable, so the dispatcher reassigns its hall calls.
- **Recovery.** A staff reset at the cab with a staff card clears only the
  conditions whose trigger is gone, and only while every signal is valid
  (F-FLT-06, N-SAF-07). After a door or stopping fault the doors are
  cycled once before release (F-FLT-09).

### Requirement → code → test

| Req. | Where in `ec/safety.py` | Test(s) |
|---|---|---|
| N-SAF-01 | `move_blocked_reason` and one `_…` check per prerequisite | `test_n_saf_01_*` (8) |
| N-SAF-02 | `open_blocked_reason`, `_not_at_landing` | `test_n_saf_02_*` |
| N-SAF-03, 05 | `_direction_change_unconfirmed`, `on_stopped` | `test_n_saf_03_*`, `test_n_saf_05_*` |
| N-SAF-04 | `_open_in_progress`, `_note_door_command` | `test_n_saf_04_*` |
| N-SAF-06 | `GuardedEquipment` (modes are never consulted) | `test_n_saf_06_*` |
| N-SAF-07 | `on_staff_reset`, `_signals_problem` | `test_n_saf_07_*` |
| N-SAF-08 | `_no_current_signals` | `test_n_saf_08_*` |
| N-SAF-09 | latches block movement; precedence table is WP-5 | `test_n_saf_09_*` |
| F-FLT-01 | `on_fault`, `on_emergency_stop`, `_latch`, `_withdraw_movement` | `test_f_flt_01_*` |
| F-FLT-02 | `report_fault` (detected in `doors.py`), `_door_fault_latched` | `test_f_flt_02_*` |
| F-FLT-03 | `on_availability_change` → dispatcher | `test_f_flt_03_*` |
| F-FLT-04 | `cancel_floor_stops` → cab.py | `test_f_flt_04_*` |
| F-FLT-05 | `_not_at_landing`, `_refresh` (message, release) | `test_f_flt_05_*` |
| F-FLT-06 | `_trigger_active`, `on_staff_reset` | `test_f_flt_06_*` |
| F-FLT-07 | `_latch` (alert), `_refresh` (displays) | `test_f_flt_07_*` |
| F-FLT-08 | `on_staff_reset` with `is_staff` | `test_f_flt_08_*` |
| F-FLT-09 | `_advance_door_check`, `_door_check_step` | `test_f_flt_09_*` |
| F-SEN-01 | `_explicitly_invalid`, `_contradiction`, `_arm_watchdog` | `test_f_sen_01_*` |
| F-SEN-02 | `on_signal_validity` → `_latch` → stop | `test_f_sen_02_*` |
| F-SEN-03 | `_doorway_sensor_invalid`, release reopening | `test_f_sen_03_*` |
| F-SEN-04 | `_load_not_acceptable`, `on_load` | `test_f_sen_04_*` |
| F-SEN-05 | latches clear only in `on_staff_reset` | `test_f_sen_05_*` |

## How to inject a fault or input by hand

All through the simulator's test-control interface (`ec/simulator.py`):

| To test | Call |
|---|---|
| Emergency Stop on / off | `sim.set_emergency_stop(cab, True)` / `False` |
| Equipment, door or stopping fault | `sim.inject_fault(cab, FaultKind.DOOR_FAULT)`; repair with `sim.clear_fault(cab)` |
| Invalid sensor | `sim.set_signal_valid(cab, SignalName.DOOR_LOCK, False)` (also `FLOOR_POSITION`, `STOPPED_STATUS`, `LOAD`, `DOORWAY`) |
| Signals that stop updating | build the simulator with `heartbeat=False` and send `monitor.on_status_tick(sim.status(cab))` by hand |
| Contradictory signals | `monitor.on_status_tick(dataclasses.replace(sim.status(cab), motion=MotionState.MOVING, door_state=DoorState.OPEN))` |
| Cab stuck between floors | `sim.place_cab_between_floors(cab, floor)` |
| Overload | `sim.set_load(cab, 1100.0)` |
| Power loss | `sim.send_power_event(PowerEvent.MAIN_POWER_LOST)` |
| Staff reset | `sim.staff_reset(cab, "STAFF-01")` with `Config(STAFF_CREDENTIAL_LIST=("STAFF-01",))`; `""` = key only |

Then check `monitor.is_available(cab)`, `monitor.latched(cab)`,
`monitor.records` and the simulator's `displays` and `staff_alerts`.

## What other packages must connect

| Package | What to do |
|---|---|
| WP-1 `cab.py` | Send every move through `monitor.guard`. Report `in_service = monitor.is_available(cab)`. Provide the `cancel_floor_stops(cab, reason)` hook: cancel the Floor Stop Requests, switch their lamps off, record it (F-FLT-04). Rewrite the displays when the cab becomes available again. |
| WP-5 `conditions.py` | Pass extra movement-inhibiting conditions through `inhibitor`. Read latches with `latched()`; do not hold a second copy (question 27). A latched condition of its own with a cause that can persist (F-OVL-03 abnormal load) is reported once with `report_fault(cab, kind, detail, source="ABNORMAL_LOAD", trigger=lambda: overloaded)` and read back with `fault_latched(cab, "ABNORMAL_LOAD")`; a staff reset then keeps it while `trigger()` is True. |
| WP-6 controller | Route every equipment signal to the monitor **before** any other module. Pass `is_staff=access.is_staff`, `record=` the event log, `open_doors_for_release=doors[c].open_for_service`, and `on_conditions_cleared` calling `doors[c].reset_fault()`. Build doors with `monitor.guard` and `on_fault=monitor.report_fault`. |

## Known limitations

- A door command the guard refuses is never confirmed, so `doors.py`
  records a door fault after DOOR OPERATION TIMEOUT. That is safe, but it
  can add a second latch, for example 15 s after an invalid Door Way
  Sensor. The same staff reset clears both.
- Power-failure evacuation, BACKUP CAB LIMIT and the system-level reset
  after fire or power events are outside WP-2 (questions 30 and 31).
