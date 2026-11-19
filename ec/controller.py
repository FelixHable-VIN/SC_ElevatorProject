"""The Group Elevator Controller: wiring, signal routing, Turn ON / OFF (WP-6).

Implements F-SYS-01 to F-SYS-08 (Turn ON / Turn OFF), the F-EM-06 gate in
front of every mode change (F-MOD, N-SEC-01), and the routing that lets
the other modules work as one system. It holds **no elevator logic of its
own**: every decision is taken by the module that owns it, and this class
only decides *who hears what, in which order*.

Who owns what
-------------
================  ==============================================
``safety.py``     every move and door command (the guard), faults,
                  latches, staff reset of a cab, availability
``conditions.py`` Table 3.5 precedence, fire recall decisions,
                  overload, the alarm bell, the F-EM-06 gate
``cab.py``        Pending Queue, travel, doors, displays, the cab
                  message arbiter, the recall trip, parking at OFF
``dispatcher.py`` which cab serves which Elevator Request
``access.py``     credentials and permitted floors
``wear.py``       floors travelled per cab (measures only, N-WEAR)
``eventlog.py``   the append-only record of all of the above
================  ==============================================

The three routing rules
-----------------------
1. **Safety first, conditions second, then the cab.** Every equipment
   signal reaches ``safety.py`` before any other module, so no decision is
   taken on a safety picture the monitor has not seen (N-SAF-06).
2. **One cab message arbiter.** ``safety.py``, ``conditions.py``,
   ``doors.py`` and ``access.py`` all write cab messages; each is routed
   into the owning cab's priority list (question 41), never straight to
   the display.
3. **Staff inputs pass the gates.** A mode change goes through
   ``conditions.request_staff_mode`` (F-EM-06) before ``cab.set_mode``;
   a staff reset goes to ``safety.py`` and then ``conditions.py``.

The controller depends only on :class:`ElevatorEquipment` and
:class:`EquipmentObserver` and never imports the simulator (N-CON-08).
"""

from __future__ import annotations

import copy
from typing import Dict, List, Optional, Union
from pathlib import Path

from .access import AccessControl, ReloadResult, normalise_id
from .cab import Cab
from .clock import SimulationClock
from .conditions import (
    ABNORMAL_LOAD,
    MESSAGE_FIRE_RECALL_BLOCKED,
    MESSAGE_OVERLOAD,
    ConditionsController,
)
from .config import Config, ConfigurationError
from .dispatcher import Dispatcher
from .equipment import ElevatorEquipment, EquipmentObserver
from .eventlog import EventLog
from .safety import ConditionKind, SafetyMonitor
from .signals import (
    CabStatus,
    Direction,
    DoorwayState,
    FaultKind,
    OperatingMode,
    PowerEvent,
    SignalName,
)
from .wear import WearMeter

CONFIGURATION_ERROR = "CONFIGURATION ERROR"       # F-SYS-01


class ElevatorController(EquipmentObserver):
    """The whole EC. Attach it to the equipment as its observer."""

    def __init__(
        self,
        clock: SimulationClock,
        equipment: ElevatorEquipment,
        config: Optional[Config] = None,
        *,
        credential_table: object = None,
        log_path: Optional[Union[str, Path]] = None,
        export_log: bool = True,
        wear_path: Optional[Union[str, Path]] = None,
    ) -> None:
        self.clock = clock
        self.equipment = equipment
        self.config = config or Config()
        # Own copy: the sender may reuse its dict (PR #13 review).
        self.credential_table = copy.deepcopy(credential_table)

        #: Turned ON by the staff key (F-SYS-01). The EC starts OFF.
        self.on = False
        self.configuration_error: Optional[str] = None
        self.cabs: Dict[int, Cab] = {}

        self.log = EventLog(clock, equipment, self.config,
                            path=log_path, export=export_log)

        self.access = AccessControl(
            clock, equipment, self.config,
            record=self.log.record_access_check,
            show_message=lambda c, text: self.cabs[c].set_access_message(c, text),
        )
        self.monitor = SafetyMonitor(
            clock, equipment, self.config,
            is_staff=self.access.is_staff,
            record=self.log.sink("safety"),
            on_availability_change=self._availability_changed,
            cancel_floor_stops=lambda c, reason: self.cabs[c].cancel_floor_stops(c, reason),
            open_doors_for_release=lambda c: self.cabs[c].doors.open_for_service(),
            on_conditions_cleared=self._conditions_cleared,
            inhibitor=lambda c: self.conditions.inhibitor(c),
            show_message=lambda c, text: self.cabs[c].set_message("safety", text),
        )
        # Floors travelled per cab; survives a restart with a path (N-WEAR).
        self.wear = WearMeter(clock, self.config, path=wear_path,
                              on_event=self.log.on_event("wear"))
        self.dispatcher = Dispatcher(
            clock, equipment, self.config,
            on_event=self.log.on_event("dispatcher"),
            travelled=self.wear.distances,                   # F-DSP-31/32
        )
        for cab_id in self.config.ALL_CAB_IDS:
            self.cabs[cab_id] = Cab(
                cab_id, clock, equipment, self.config,
                access_control=self.access,
                safety=self.monitor,
                dispatcher=self.dispatcher,
                on_event=self.log.on_event("cab", cab_id),
            )
        self.conditions = ConditionsController(
            clock, self.monitor.guard, self.config,
            cab_available=self.monitor.is_available,
            suspend_ordinary=self._fire_suspends_ordinary,
            cancel_ordinary_requests=self._fire_cancels_requests,
            recall_cab=lambda c, floor: self.cabs[c].recall(floor),
            # F-FIR-05: "open the doors and keep the cab unavailable". A cab
            # already at the recall floor is parked through the same recall
            # call, so its doors stay open and it leaves ordinary service.
            open_doors=lambda c: self.cabs[c].recall(self.config.FIRE_RECALL_FLOOR),
            report_fault=self.monitor.report_fault,
            abnormal_load_latched=lambda c: self.monitor.fault_latched(c, ABNORMAL_LOAD),
            mode_of=lambda c: self.cabs[c].mode,
            show_message=self._conditions_message,
            is_staff=self.access.is_staff,
            record=self.log.sink("conditions"),
        )

        # OFF until the staff key says otherwise (F-SYS-01, N-SEC-01).
        self.dispatcher.suspend("system OFF")
        self.conditions.set_turned_off(True)
        for cab_id in self.config.ALL_CAB_IDS:
            self.access.set_card_reader_enabled(cab_id, False)

    # ==================================================================
    # Turn ON / Turn OFF (F-SYS-01 to F-SYS-08)
    # ==================================================================

    def turn_on(self) -> bool:
        """F-SYS-01 to F-SYS-03. Returns False on a configuration error."""
        if self.on:
            return True
        try:
            self.config.validate()                          # F-SYS-01
        except ConfigurationError as error:
            self.configuration_error = str(error)
            self.log.append("CONFIGURATION_ERROR", str(error), source="controller")
            self._show_on_every_display(CONFIGURATION_ERROR)
            return False
        self.configuration_error = None
        self.access.load_table(self.credential_table)        # F-SYS-01, F-ACC-12
        self.on = True
        self.conditions.set_turned_off(False)
        self.log.append("SYSTEM_ON", "Turn ON", source="controller")
        for cab in self.cabs.values():                       # F-SYS-02, F-MOD-01
            cab.turn_on()
        if not self._fire_handling_active():
            self.dispatcher.resume("Turn ON")                # F-SYS-03
        self._update_card_readers()
        return True

    def turn_off(self) -> None:
        """F-SYS-04 to F-SYS-06, F-SYS-08: orderly shutdown, nothing restored."""
        if not self.on:
            return
        self.on = False
        self.conditions.set_turned_off(True)
        self.dispatcher.suspend("Turn OFF")                  # F-SYS-04
        for cab in self.cabs.values():                       # F-SYS-04, -06, -08
            cab.turn_off()
        cancelled = self.dispatcher.cancel_all("Turn OFF")   # F-SYS-05, F-SYS-07
        self._update_card_readers()
        self.log.append("SYSTEM_OFF",                        # F-SYS-05
                        f"Turn OFF; {cancelled} Elevator Request(s) cancelled",
                        source="controller")

    # ==================================================================
    # signals from the equipment — safety first, conditions second
    # ==================================================================

    def on_status_tick(self, status: CabStatus) -> None:
        self.monitor.on_status_tick(status)
        self.conditions.on_status_tick(status)
        self.wear.on_status_tick(status)
        self.cabs[status.cab_id].on_status_tick(status)

    def on_floor_reached(self, cab_id: int, floor: int, at: float = 0.0) -> None:
        """The wear meter counts before the cab hears it: the cab reports
        its new state to the dispatcher at once, and the dispatcher must
        decide on the counters including this floor (N-WEAR-01)."""
        self.monitor.on_floor_reached(cab_id, floor, at)
        self.conditions.on_floor_reached(cab_id, floor, at)
        self.wear.on_floor_reached(cab_id, floor, at)
        self.cabs[cab_id].on_floor_reached(cab_id, floor, at)

    def on_slowdown_point(self, cab_id: int, floor: int, direction: Direction,
                          at: float = 0.0) -> None:
        self.cabs[cab_id].on_slowdown_point(cab_id, floor, direction, at)

    def on_stopped(self, cab_id: int, floor: Optional[int], in_door_zone: bool,
                   at: float = 0.0) -> None:
        self.monitor.on_stopped(cab_id, floor, in_door_zone, at)
        self.conditions.on_stopped(cab_id, floor, in_door_zone, at)
        self.cabs[cab_id].on_stopped(cab_id, floor, in_door_zone, at)

    def on_motion_started(self, cab_id: int, direction: Direction, at: float = 0.0) -> None:
        self.monitor.on_motion_started(cab_id, direction, at)
        self.conditions.on_motion_started(cab_id, direction, at)
        self.cabs[cab_id].on_motion_started(cab_id, direction, at)

    def on_doors_fully_open(self, cab_id: int, at: float = 0.0) -> None:
        self.monitor.on_doors_fully_open(cab_id, at)
        self.cabs[cab_id].on_doors_fully_open(cab_id, at)

    def on_doors_closed_and_locked(self, cab_id: int, at: float = 0.0) -> None:
        self.monitor.on_doors_closed_and_locked(cab_id, at)
        self.cabs[cab_id].on_doors_closed_and_locked(cab_id, at)

    def on_doorway(self, cab_id: int, state: DoorwayState, at: float = 0.0) -> None:
        self.cabs[cab_id].on_doorway(cab_id, state, at)

    def on_load(self, cab_id: int, kg: float, valid: bool, at: float = 0.0) -> None:
        self.monitor.on_load(cab_id, kg, valid, at)
        self.conditions.on_load(cab_id, kg, valid, at)
        self.cabs[cab_id].on_load(cab_id, kg, valid, at)

    def on_fault(self, cab_id: int, kind: FaultKind, detail: str, at: float = 0.0) -> None:
        self.monitor.on_fault(cab_id, kind, detail, at)
        self.cabs[cab_id].on_fault(cab_id, kind, detail, at)

    def on_signal_validity(self, cab_id: int, signal: SignalName, valid: bool,
                           at: float = 0.0) -> None:
        self.monitor.on_signal_validity(cab_id, signal, valid, at)
        self.cabs[cab_id].on_signal_validity(cab_id, signal, valid, at)

    def on_emergency_stop(self, cab_id: int, active: bool, at: float = 0.0) -> None:
        self.monitor.on_emergency_stop(cab_id, active, at)
        self.cabs[cab_id].on_emergency_stop(cab_id, active, at)

    def on_power_event(self, event: PowerEvent, at: float = 0.0) -> None:
        """F-INT-10. Evacuation itself is a declared gap (work log D-7).

        Building-wide: every cab hears it before the dispatcher picks a
        cab for a waiting request (F-DSP-04, open question 43).
        """
        with self.dispatcher.holding_evaluation():
            self.monitor.on_power_event(event, at)
            self.conditions.on_power_event(event, at)
            for cab in self.cabs.values():
                cab.on_power_event(event, at)

    def on_fire_alarm(self, active: bool, at: float = 0.0) -> None:
        """F-INT-09. conditions.py decides; its callbacks below act."""
        with self.dispatcher.holding_evaluation():           # question 43
            self.conditions.on_fire_alarm(active, at)
            self._update_card_readers()

    # ==================================================================
    # passenger inputs
    # ==================================================================

    def on_elevator_request_button(self, floor: int, direction: Direction,
                                   pressed: bool, at: float = 0.0) -> None:
        """F-INT-01. While OFF or in fire handling the dispatcher refuses it."""
        self.dispatcher.on_elevator_request_button(floor, direction, pressed)

    def on_floor_request_button(self, cab_id: int, floor: int, pressed: bool,
                                at: float = 0.0) -> None:
        """F-INT-02. Refused while OFF (F-SYS-04) or in fire handling (F-FIR-01)."""
        if pressed and (not self.on or self._fire_handling_active()):
            reason = "system OFF" if not self.on else "fire alarm"
            self.log.append("FLOOR_STOP_REJECTED", f"cab {cab_id}: floor {floor} ({reason})",
                            cab_id, "controller")
            return
        self.cabs[cab_id].on_floor_request_button(cab_id, floor, pressed, at)

    def on_open_door_button(self, cab_id: int, pressed: bool, at: float = 0.0) -> None:
        """F-DR-03; still works for a parked cab after Turn OFF (F-SYS-08)."""
        self.cabs[cab_id].on_open_door_button(cab_id, pressed, at)

    def on_close_door_button(self, cab_id: int, pressed: bool, at: float = 0.0) -> None:
        self.cabs[cab_id].on_close_door_button(cab_id, pressed, at)

    def on_alarm_button(self, cab_id: int, pressed: bool, at: float = 0.0) -> None:
        """F-ALM-01: the bell belongs to conditions.py; works in every state."""
        self.conditions.on_alarm_button(cab_id, pressed, at)

    def on_card_presented(self, cab_id: int, credential_id: str, at: float = 0.0) -> None:
        self.cabs[cab_id].on_card_presented(cab_id, credential_id, at)

    # ==================================================================
    # staff inputs (key-operated, N-SEC-01)
    # ==================================================================

    def on_power_key(self, on: bool, at: float = 0.0) -> None:
        with self.dispatcher.holding_evaluation():           # question 43
            if on:
                self.turn_on()
            else:
                self.turn_off()

    def on_mode_key(self, cab_id: int, mode: OperatingMode, at: float = 0.0) -> None:
        """F-EM-06: accepted only when no rank 1 to 4 condition is in force;
        a rejected request is recorded by conditions.py and never queued."""
        if not self.conditions.request_staff_mode(cab_id, mode):
            return
        self.cabs[cab_id].set_mode(mode)
        self._update_card_readers()

    def on_staff_reset(self, cab_id: Optional[int], credential_id: str,
                       at: float = 0.0) -> None:
        """Cab latches in safety.py first, then the fire override (F-FIR-08).

        A building reset releases every recalled cab at once (question 43).
        """
        with self.dispatcher.holding_evaluation():
            self.monitor.on_staff_reset(cab_id, credential_id, at)
            self.conditions.on_staff_reset(cab_id, credential_id, at)

    def on_credential_table_reload(self, table: dict, credential_id: str,
                                   at: float = 0.0) -> None:
        """F-ACC-09, DEC-32, question 20e. access.py decides (staff card,
        valid table) and alerts on a refusal; the controller records the
        outcome and keeps a copy of the applied table for the next Turn ON.
        Accepted while OFF as well (D-25): N-SEC-01 covers state and mode
        changes, not data loads, and the staff card still authorizes it."""
        result = self.access.reload_table(table, credential_id)
        cid = normalise_id(credential_id) if credential_id else ""
        detail = f"credential {cid or '-'}"
        if result is ReloadResult.APPLIED:
            self.credential_table = copy.deepcopy(table)
            self.log.append("CREDENTIAL_TABLE_RELOADED", detail, source="controller")
        else:
            self.log.append("CREDENTIAL_TABLE_RELOAD_REJECTED",
                            f"{detail}: {result.value}", source="controller")

    # ==================================================================
    # callbacks the modules call back into
    # ==================================================================

    def _availability_changed(self, cab_id: int, available: bool) -> None:
        """safety.py: a cab became (un)available (F-FLT-03, F-FIR-03 retry)."""
        if cab_id in self.cabs:
            self.dispatcher.on_cab_state_changed(cab_id)
        self.conditions.on_cab_availability(cab_id, available)

    def _conditions_cleared(self, cab_id: int, kinds: List[ConditionKind]) -> None:
        """safety.py: a staff reset cleared latches (F-FLT-08)."""
        if ConditionKind.DOOR_FAULT in kinds:
            self.cabs[cab_id].doors.reset_fault()

    def _fire_suspends_ordinary(self, active: bool, reason: str) -> None:
        """conditions.py: F-FIR-01 on alarm, F-FIR-08 on release."""
        if active:
            self.dispatcher.suspend(reason)
            return
        for cab in self.cabs.values():
            cab.end_recall()
        if self.on:                     # review M3: Turn OFF keeps it suspended
            self.dispatcher.resume(reason)
        self._update_card_readers()

    def _fire_cancels_requests(self, reason: str) -> None:
        """conditions.py: F-FIR-02, every pending request, every cab."""
        self.dispatcher.cancel_all(reason)
        for cab_id, cab in self.cabs.items():
            cab.cancel_floor_stops(cab_id, reason)

    def _conditions_message(self, cab_id: int, text: str) -> None:
        """conditions.py writes one message; route it by what it is."""
        cab = self.cabs[cab_id]
        cab.set_message("conditions", text if text == MESSAGE_OVERLOAD else "")
        cab.set_message("fire_blocked", text if text == MESSAGE_FIRE_RECALL_BLOCKED else "")

    # ==================================================================
    # helpers
    # ==================================================================

    def _fire_handling_active(self) -> bool:
        return self.conditions.fire_alarm_active or self.conditions.fire_override

    def _update_card_readers(self) -> None:
        """F-ACC-10, question 17: off for SERVICE, fire recall and OFF."""
        fire = self._fire_handling_active()
        for cab_id, cab in self.cabs.items():
            enabled = (self.on and not fire and not cab.recalling
                       and cab.mode is not OperatingMode.SERVICE)
            self.access.set_card_reader_enabled(cab_id, enabled)

    def _show_on_every_display(self, text: str) -> None:
        for cab_id in self.config.ALL_CAB_IDS:
            self.equipment.set_cab_position_display(cab_id, text)
            self.equipment.set_cab_message(cab_id, text)
            for floor in self.config.ALL_FLOORS:
                self.equipment.set_floor_display(floor, cab_id, text)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        state = "ON" if self.on else "OFF"
        return f"<ElevatorController {state} {self.conditions!r}>"
