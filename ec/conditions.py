"""Overriding conditions: precedence, fire recall, overload, alarm (WP-5).

Implements F-EM-01 to F-EM-06 with the precedence of Table 3.5,
F-FIR-01 to F-FIR-08, F-OVL-01 to F-OVL-04 and F-ALM-01 to F-ALM-02.

Fire, power loss and faults are **not** operating modes. AUTO, SERVICE
and HOLD remain the only three (3.2.7). These are conditions that
override, and Table 3.5 says in which order. This module holds that
table in one place, as one filter in front of the ordinary logic, rather
than as special cases scattered through the other modules.

Who owns what
-------------
Rank 1 is shared. ``safety.py`` owns the latched part — Emergency Stop,
equipment, door, stopping and sensor faults — and refuses to move a cab
whose measured load is above MAXIMUM WEIGHT. This module owns overload
as a *condition*: when it starts and ends, what it blocks, and the
latched abnormal-load condition of F-OVL-03.

Rank 2 (fire) is ours. Rank 3 (power) is recognised but its handling is
out of scope for Phase 2 (work log D-7); the rank is kept so that
``governing_rank`` stays truthful and F-PWR can be added without
rework. Ranks 4 and 5 are fed in by the controller (WP-6), which owns
Turn OFF and the mode key.

This module decides; it does not drive. Cancelling requests, travelling
to the recall floor and opening doors are callbacks supplied at
construction, in the same style as ``safety.py``. Nothing here imports
``cab.py``, so recall logic is testable before that module exists.

Wiring, done by the controller (WP-6)::

    conditions = ConditionsController(
        clock, monitor.guard, config,
        cab_available=monitor.is_available,             # rank 1, safety.py
        suspend_ordinary=...,                           # cab.py + dispatcher
        cancel_ordinary_requests=...,                   # F-FIR-02
        recall_cab=lambda c, f: cabs[c].recall(f),      # F-FIR-03, cab.py
        open_doors=lambda c: cabs[c].doors.open_for_service(),
        report_fault=monitor.report_fault,              # F-OVL-03 latch
        abnormal_load_latched=lambda c: monitor.fault_latched(c, ABNORMAL_LOAD),
        mode_of=lambda c: cabs[c].mode,                 # cab.py owns the mode
        is_staff=access.is_staff,                       # F-FIR-08
        record=eventlog.append,
    )
    monitor_inhibitor = conditions.inhibitor            # pass to SafetyMonitor
    # and from SafetyMonitor's on_availability_change:
    conditions.on_cab_availability(cab_id, available)   # F-FIR-03 retry

Every :class:`EquipmentObserver` signal must reach ``safety.py`` first
and this module second, so that a decision here is never taken on a
safety picture the monitor has not seen yet.

Rank 1 is read from both modules: this module's own overload state,
``cab_available`` (every latch, fault and invalid signal in
``safety.py``) and power. The abnormal load latch of F-OVL-03 is held
once, in ``safety.py``, and read back through ``abnormal_load_latched``
(question 38). Without that hook — unit tests, or no safety monitor —
this module keeps the latch itself.

Where the SRS left room we decided, and recorded the question in
``docs/open-questions.md`` (questions 37 to 41).
"""

from __future__ import annotations

from enum import IntEnum
from typing import Callable, Dict, List, Optional

from .clock import SimulationClock
from .config import Config
from .equipment import ElevatorEquipment, EquipmentObserver
from .safety import SafetyRecord
from .signals import (
    CabStatus,
    Direction,
    DoorwayState,
    FaultKind,
    MotionState,
    OperatingMode,
    PowerEvent,
    SignalName,
    floor_label,
)

MESSAGE_FIRE_RECALL_BLOCKED = "FIRE RECALL BLOCKED"      # F-FIR-07
MESSAGE_OVERLOAD = "OVERLOAD"                            # F-DR-09, F-CAB-26

#: The ``source`` under which the F-OVL-03 latch is reported to safety.py.
ABNORMAL_LOAD = "ABNORMAL_LOAD"


class Rank(IntEnum):
    """Table 3.5. A lower number overrides every higher one."""

    MOVEMENT_INHIBITED = 1     # E-Stop, invalid signal, fault, overload, no power
    FIRE = 2                   # Fire Alarm
    POWER = 3                  # main power loss and backup operation
    TURNED_OFF = 4             # Turn OFF
    STAFF_MODE = 5             # SERVICE, HOLD, AUTO requested by staff
    ORDINARY = 6               # dispatching, rush hour, lobby parking


class ConditionsController(EquipmentObserver):
    """The six ranks of Table 3.5, fire recall, overload and the alarm bell."""

    def __init__(
        self,
        clock: SimulationClock,
        equipment: ElevatorEquipment,
        config: Optional[Config] = None,
        *,
        cab_available: Optional[Callable[[int], bool]] = None,
        suspend_ordinary: Optional[Callable[[bool, str], None]] = None,
        cancel_ordinary_requests: Optional[Callable[[str], None]] = None,
        recall_cab: Optional[Callable[[int, int], None]] = None,
        open_doors: Optional[Callable[[int], object]] = None,
        report_fault: Optional[Callable[..., None]] = None,
        abnormal_load_latched: Optional[Callable[[int], bool]] = None,
        mode_of: Optional[Callable[[int], OperatingMode]] = None,
        show_message: Optional[Callable[[int, str], None]] = None,
        is_staff: Optional[Callable[[str], bool]] = None,
        record: Optional[Callable[[SafetyRecord], None]] = None,
    ) -> None:
        self.clock = clock
        self.equipment = equipment
        self.config = config or Config()

        # Without a safety view every cab looks healthy; the controller
        # always supplies one. The defaults keep unit tests short.
        self._cab_available = cab_available or (lambda cab_id: True)

        self._suspend_ordinary = suspend_ordinary or (lambda active, reason: None)
        self._cancel_ordinary_requests = cancel_ordinary_requests or (
            lambda reason: None
        )
        self._recall_cab = recall_cab or (lambda cab_id, floor: None)
        self._open_doors = open_doors or (lambda cab_id: None)
        self._report_fault = report_fault or (
            lambda cab_id, kind, detail, **extra: None
        )
        # B3 / question 38: one latch, held by safety.py, read back here.
        self._abnormal_load_latched = abnormal_load_latched
        # cab.py owns the operating mode; without it this module keeps one.
        self._mode_of = mode_of
        # The cab message display has one arbiter (cab.py, question 41).
        self._show_message = show_message or self.equipment.set_cab_message
        # Fail secure: without a staff check no reset is ever authorised.
        self._is_staff = is_staff or (lambda credential_id: False)
        self._record_sink = record or (lambda rec: None)

        # --- rank 2: fire -------------------------------------------
        self.fire_alarm_active: bool = False
        #: F-FIR-08: survives the alarm clearing, until a staff reset.
        self.fire_override: bool = False
        self._recall_ordered: Dict[int, bool] = {}
        self._recall_done: Dict[int, bool] = {}
        self._recall_blocked: Dict[int, bool] = {}

        # --- rank 3: power (recognised, handling deferred) -----------
        self.main_power: bool = True
        self.backup_power: bool = False

        # --- rank 4: Turn OFF ---------------------------------------
        self.turned_off: bool = False

        # --- rank 5: staff modes ------------------------------------
        self._mode: Dict[int, OperatingMode] = {
            cab_id: self.config.DEFAULT_MODE for cab_id in self.config.ALL_CAB_IDS
        }

        # --- rank 1 share: overload ---------------------------------
        self._overloaded: Dict[int, bool] = {}
        #: F-OVL-03, only when no ``abnormal_load_latched`` hook is given.
        self._abnormal_load: Dict[int, bool] = {}
        self._moving: Dict[int, bool] = {}
        self._floor: Dict[int, Optional[int]] = {}
        self._in_door_zone: Dict[int, bool] = {}
        self._message: Dict[int, str] = {}

        self.records: List[SafetyRecord] = []
        for cab_id in self.config.ALL_CAB_IDS:
            self._recall_ordered[cab_id] = False
            self._recall_done[cab_id] = False
            self._recall_blocked[cab_id] = False
            self._overloaded[cab_id] = False
            self._abnormal_load[cab_id] = False
            self._moving[cab_id] = False
            self._floor[cab_id] = None
            self._in_door_zone[cab_id] = False
            self._message[cab_id] = ""

    # ==================================================================
    # what other modules ask
    # ==================================================================

    def governing_rank(self, cab_id: int) -> Rank:
        """The highest-precedence condition in force for this cab (Table 3.5).

        Each condition is held on its own (F-EM-01); this reads them, it
        never clears them.
        """
        self._check_cab(cab_id)
        if self.rank1_reason(cab_id) is not None:
            return Rank.MOVEMENT_INHIBITED
        if self.fire_alarm_active or self.fire_override:
            return Rank.FIRE
        if not self.main_power:
            return Rank.POWER
        if self.turned_off:
            return Rank.TURNED_OFF
        if self.mode(cab_id) is not OperatingMode.AUTO:
            return Rank.STAFF_MODE
        return Rank.ORDINARY

    def rank1_reason(self, cab_id: int) -> Optional[str]:
        """Every rank-1 condition of Table 3.5 in force for this cab, or None.

        Own overload state, everything ``safety.py`` holds (latches,
        faults, invalid or missing signals: ``cab_available``), and no
        power at all. Main power lost with backup power on is rank 3.
        """
        self._check_cab(cab_id)
        mine = self._movement_inhibited(cab_id)
        if mine is not None:
            return mine
        if not (self.main_power or self.backup_power):
            return "insufficient power"
        if not self._cab_available(cab_id):
            return "cab is unavailable (fault or invalid safety signals)"
        return None

    def ordinary_service_allowed(self, cab_id: int) -> bool:
        """True only at rank 6 — the recovery rule under Table 3.5."""
        return self.governing_rank(cab_id) is Rank.ORDINARY

    def staff_mode_allowed(self, cab_id: int) -> bool:
        """F-EM-06, rank 5: a mode request applies only below rank 4."""
        return self.governing_rank(cab_id) >= Rank.STAFF_MODE

    def inhibitor(self, cab_id: int) -> Optional[str]:
        """The hook ``SafetyMonitor`` calls for conditions it does not hold.

        Overload and the latched abnormal-load condition of F-OVL-03.
        Fire is deliberately absent: recall needs the cab to *move*.
        """
        return self._movement_inhibited(cab_id)

    def is_overloaded(self, cab_id: int) -> bool:
        """F-OVL-01: strictly greater than MAXIMUM WEIGHT."""
        self._check_cab(cab_id)
        return self._overloaded[cab_id]

    def close_blocked_reason(self, cab_id: int) -> Optional[str]:
        """F-OVL-02: an overloaded cab closes for nobody, fire recall included."""
        self._check_cab(cab_id)
        if self._overloaded[cab_id]:
            return "cab overloaded (F-OVL-02)"
        if self.abnormal_load(cab_id):
            return "abnormal load condition latched (F-OVL-03)"
        return None

    def abnormal_load(self, cab_id: int) -> bool:
        """F-OVL-03: the latched abnormal load condition, wherever it is held."""
        if self._abnormal_load_latched is not None:
            return bool(self._abnormal_load_latched(cab_id))
        return self._abnormal_load.get(cab_id, False)

    def recall_target(self, cab_id: int) -> Optional[int]:
        """FIRE RECALL FLOOR while fire handling is in force, else None."""
        self._check_cab(cab_id)
        if not (self.fire_alarm_active or self.fire_override):
            return None
        return self.config.FIRE_RECALL_FLOOR

    def recall_blocked(self, cab_id: int) -> bool:
        """F-FIR-07: a cab that cannot perform recall."""
        self._check_cab(cab_id)
        return self._recall_blocked[cab_id]

    # ==================================================================
    # rank 1 share: overload
    # ==================================================================

    def _movement_inhibited(self, cab_id: int) -> Optional[str]:
        """The rank-1 conditions this module holds."""
        if self.abnormal_load(cab_id):
            return "abnormal load condition, staff reset required (F-OVL-03)"
        if self._overloaded.get(cab_id):
            return "load above MAXIMUM WEIGHT (F-OVL-02)"
        return None

    def on_load(self, cab_id: int, kg: float, valid: bool, at: float = 0.0) -> None:
        """F-OVL-01 and F-OVL-03.

        An invalid reading is never read as an acceptable load; that
        check belongs to N-SAF-01 and F-SEN-04 in ``safety.py``, so here
        an invalid reading simply leaves the overload state unchanged.
        """
        self._check_cab(cab_id)
        if not valid:
            return
        overloaded = kg > self.config.MAXIMUM_WEIGHT          # F-OVL-01
        if overloaded == self._overloaded[cab_id]:
            return
        self._overloaded[cab_id] = overloaded

        if overloaded and self._moving[cab_id]:
            # F-OVL-03: not an ordinary overload. Stop, inhibit, latch.
            self.equipment.stop(cab_id)
            if self._abnormal_load_latched is None:
                self._abnormal_load[cab_id] = True
            detail = (
                f"cab {cab_id}: overload reported while moving "
                f"({kg:.0f} kg > MAXIMUM WEIGHT); travel inhibited until "
                "the condition is resolved and staff reset (F-OVL-03)"
            )
            self._record("ABNORMAL_LOAD", cab_id, detail)
            # safety.py keeps the one latch and the staff-reset machinery
            # (question 38: the SRS fault taxonomy has no load fault). The
            # trigger keeps it latched for as long as the cab is overloaded.
            self._report_fault(
                cab_id, FaultKind.EQUIPMENT_FAULT, detail,
                source=ABNORMAL_LOAD,
                trigger=lambda: self._overloaded[cab_id],
            )
        elif overloaded:
            self._record("OVERLOAD", cab_id,
                         f"cab {cab_id}: overloaded at "
                         f"{self._where(cab_id)} ({kg:.0f} kg)")
        else:
            # F-OVL-04: the door behaviour of F-DR-09 resumes only if
            # nothing else prevents it. doors.py owns the door side; we
            # only stop claiming the cab is overloaded.
            self._record("OVERLOAD_CLEARED", cab_id,
                         f"cab {cab_id}: load back within MAXIMUM WEIGHT "
                         f"({kg:.0f} kg)")
        self._reevaluate_recall(cab_id)
        self._refresh(cab_id)

    # ==================================================================
    # rank 2: fire
    # ==================================================================

    def on_fire_alarm(self, active: bool, at: float = 0.0) -> None:
        """F-FIR-01 to F-FIR-03, F-FIR-08 (F-INT-09 delivers the signal)."""
        if active == self.fire_alarm_active:
            return
        self.fire_alarm_active = active

        if active:
            self.fire_override = True
            self._record("FIRE_ALARM", None, "fire alarm active; ordinary "
                                             "service suspended (F-FIR-01)")
            # F-FIR-01: no new ordinary requests are accepted or assigned.
            self._suspend_ordinary(True, "fire alarm (F-FIR-01)")
            # F-FIR-02: pending requests are cancelled, not served.
            self._cancel_ordinary_requests("fire alarm (F-FIR-02)")
            for cab_id in self.config.ALL_CAB_IDS:
                self._recall_ordered[cab_id] = False
                self._recall_done[cab_id] = False
                self._start_recall(cab_id)
        else:
            self._record("FIRE_ALARM_CLEARED", None,
                         "fire alarm cleared; the fire override stays in "
                         "force until an authorized staff reset (F-FIR-08)")
        for cab_id in self.config.ALL_CAB_IDS:
            self._refresh(cab_id)

    def _start_recall(self, cab_id: int) -> None:
        """F-FIR-03 to F-FIR-05, F-FIR-07."""
        blocked = self._recall_blocked_reason(cab_id)
        if blocked is not None:
            # F-FIR-07: show it, keep the condition, do not bypass it.
            self._recall_blocked[cab_id] = True
            self._record("FIRE_RECALL_BLOCKED", cab_id,
                         f"cab {cab_id}: {blocked}")
            return

        self._recall_blocked[cab_id] = False
        target = self.config.FIRE_RECALL_FLOOR

        if self._at_recall_floor(cab_id):
            # UC-12 V1: already there, only the doors open.
            self._arrive_at_recall_floor(cab_id)
            return

        self._recall_ordered[cab_id] = True
        self._record("FIRE_RECALL", cab_id,
                     f"cab {cab_id}: recall to {floor_label(target)} "
                     "without intermediate stops (F-FIR-03)")
        # F-FIR-04 (stop before reversing) and F-FIR-06 (no credential
        # needed) are properties of the travel itself: N-SAF-05 already
        # forbids a reversal before confirmed stopped status, and recall
        # never passes through the floor-access check.
        self._recall_cab(cab_id, target)

    def _recall_blocked_reason(self, cab_id: int) -> Optional[str]:
        """F-FIR-07: fault, overload or insufficient power — nothing else.

        Open doors and travel in the other direction are not reasons:
        closing the doors and stopping before a reversal (F-FIR-04) are
        part of the recall trip that ``cab.py`` performs.
        """
        return self.rank1_reason(cab_id)

    def _reevaluate_recall(self, cab_id: int) -> None:
        """F-FIR-03 and F-FIR-07 for as long as fire handling lasts.

        A blocked cab that has become healthy is recalled now; a cab that
        loses its health before arriving becomes FIRE RECALL BLOCKED.
        """
        if not (self.fire_alarm_active or self.fire_override):
            return
        if self._recall_done[cab_id]:
            return
        reason = self._recall_blocked_reason(cab_id)
        if reason is None and self._recall_blocked[cab_id]:
            self._start_recall(cab_id)
        elif reason is not None and not self._recall_blocked[cab_id]:
            self._recall_blocked[cab_id] = True
            self._recall_ordered[cab_id] = False
            self._record("FIRE_RECALL_BLOCKED", cab_id, f"cab {cab_id}: {reason}")

    def on_cab_availability(self, cab_id: int, available: bool) -> None:
        """Called by the controller from SafetyMonitor's availability hook."""
        self._check_cab(cab_id)
        self._reevaluate_recall(cab_id)
        self._refresh(cab_id)

    def _at_recall_floor(self, cab_id: int) -> bool:
        return (
            self._floor[cab_id] == self.config.FIRE_RECALL_FLOOR
            and self._in_door_zone[cab_id]
            and not self._moving[cab_id]
        )

    def _arrive_at_recall_floor(self, cab_id: int) -> None:
        """F-FIR-05: doors open, cab stays unavailable for ordinary service."""
        if self._recall_done[cab_id]:
            return
        self._recall_done[cab_id] = True
        self._recall_ordered[cab_id] = False
        self._record("FIRE_RECALL_ARRIVED", cab_id,
                     f"cab {cab_id}: at {floor_label(self.config.FIRE_RECALL_FLOOR)}; "
                     "doors open, passenger requests stay disabled (F-FIR-05)")
        self._open_doors(cab_id)

    # ==================================================================
    # rank 3 and 4
    # ==================================================================

    def on_power_event(self, event: PowerEvent, at: float = 0.0) -> None:
        """F-INT-10. Rank 3 is recognised; F-PWR handling is out of scope.

        Evacuation (F-PWR-01 to F-PWR-09) is a declared gap for Phase 2
        (work log D-7). Keeping the rank truthful means a cab without
        power is not reported as being in ordinary service.
        """
        if event is PowerEvent.MAIN_POWER_LOST:
            self.main_power = False
        elif event is PowerEvent.BACKUP_POWER_ON:
            self.backup_power = True
        elif event is PowerEvent.MAIN_POWER_RESTORED:
            self.main_power = True
            self.backup_power = False
        self._record("POWER", None, event.value)
        for cab_id in self.config.ALL_CAB_IDS:
            self._reevaluate_recall(cab_id)
            self._refresh(cab_id)

    def set_turned_off(self, turned_off: bool) -> None:
        """Rank 4, set by the controller (WP-6) on Turn ON / Turn OFF.

        F-SYS-06: Turn OFF does not interrupt an active fire recall,
        which is why fire sits above it in :meth:`governing_rank`. When
        the fire override is released while the system is OFF, the
        ``suspend_ordinary(False, ...)`` callback still fires; the
        controller keeps ordinary service off while it is OFF.
        """
        if turned_off == self.turned_off:
            return
        self.turned_off = turned_off
        self._record("TURNED_OFF" if turned_off else "TURNED_ON", None,
                     f"system {'OFF' if turned_off else 'ON'} (rank 4)")

    # ==================================================================
    # rank 5: staff modes
    # ==================================================================

    def request_staff_mode(self, cab_id: int, mode: OperatingMode) -> bool:
        """F-EM-06: accept or reject outright. A rejected request is never queued.

        Returns True when the controller may apply the mode.
        """
        self._check_cab(cab_id)
        if not self.staff_mode_allowed(cab_id):
            rank = self.governing_rank(cab_id)
            self._record("STAFF_MODE_REJECTED", cab_id,
                         f"cab {cab_id}: {mode.value} rejected, rank {int(rank)} "
                         f"({rank.name}) is in force; not queued (F-EM-06)")
            return False
        if self._mode_of is None:
            self._mode[cab_id] = mode
        self._record("STAFF_MODE", cab_id, f"cab {cab_id}: {mode.value} accepted")
        return True

    def mode(self, cab_id: int) -> OperatingMode:
        """The cab's operating mode: from ``cab.py`` when wired, else our own."""
        self._check_cab(cab_id)
        if self._mode_of is not None:
            return self._mode_of(cab_id)
        return self._mode[cab_id]

    def on_mode_key(self, cab_id: int, mode: OperatingMode, at: float = 0.0) -> None:
        """The staff key-switch (N-SEC-01). Goes through the F-EM-06 gate."""
        self.request_staff_mode(cab_id, mode)

    # ==================================================================
    # passenger alarm
    # ==================================================================

    def on_alarm_button(self, cab_id: int, pressed: bool, at: float = 0.0) -> None:
        """F-ALM-01, F-ALM-02, F-CAB-27.

        The bell works in every mode and during emergency handling, for
        as long as the EC and the bell are powered. It authorises
        nothing: no movement, no door release, no fault cleared.
        """
        self._check_cab(cab_id)
        if pressed and not (self.main_power or self.backup_power):
            return                      # F-ALM-01: "whenever ... are powered"
        # A release always goes out, so a bell that was ringing when the
        # power dropped is not left on when it returns.
        self.equipment.set_alarm_bell(cab_id, pressed)
        if pressed:
            self._record("ALARM_BELL", cab_id,
                         f"cab {cab_id}: Ring Bell Request at "
                         f"{self._where(cab_id)} (F-CAB-27)")
        # F-ALM-03 (the assistance message off a landing) is already
        # raised by safety.py, which holds the fault; it is not repeated
        # here so that one module owns one message.

    # ==================================================================
    # recovery
    # ==================================================================

    def on_staff_reset(
        self, cab_id: Optional[int], credential_id: str, at: float = 0.0
    ) -> None:
        """F-FIR-08: release the fire override; F-OVL-03: clear abnormal load.

        Cab-level latches held by ``safety.py`` are cleared by its own
        handler; the controller delivers the signal to both. Nothing is
        released while its trigger is still present (N-SAF-07).
        """
        credential = (credential_id or "").strip()
        if not credential or not self._is_staff(credential):
            # A rejected reset at a cab is recorded by safety.py; only the
            # system-level reset is ours to record (one event, one record).
            if cab_id is None:
                self._record("STAFF_RESET_REJECTED", None,
                             f"reset without a valid staff card "
                             f"(credential {credential or '-'})")
            return

        if cab_id is None:
            self._release_fire_override(credential)
            for other in self.config.ALL_CAB_IDS:
                self._reevaluate_recall(other)
                self._refresh(other)
            return

        self._check_cab(cab_id)
        # With safety.py wired the abnormal load latch is cleared by its
        # own reset handler, which the controller calls first.
        if self._abnormal_load_latched is None and self._abnormal_load[cab_id]:
            if self._overloaded[cab_id]:
                self._record("STAFF_RESET_KEPT", cab_id,
                             f"cab {cab_id}: abnormal load still present, "
                             "condition stays latched (F-OVL-03, N-SAF-07)")
            else:
                self._abnormal_load[cab_id] = False
                self._record("ABNORMAL_LOAD_CLEARED", cab_id,
                             f"cab {cab_id}: cleared by {credential} (F-OVL-03)")
        self._release_fire_override(credential)
        for other in self.config.ALL_CAB_IDS:
            self._reevaluate_recall(other)
        self._refresh(cab_id)

    def _release_fire_override(self, credential: str) -> None:
        """F-FIR-08: only after the alarm has cleared."""
        if not self.fire_override:
            return
        if self.fire_alarm_active:
            self._record("FIRE_RESET_KEPT", None,
                         f"reset by {credential} while the fire alarm is still "
                         "active; ordinary service stays suspended (F-FIR-08)")
            return
        self.fire_override = False
        for cab_id in self.config.ALL_CAB_IDS:
            self._recall_ordered[cab_id] = False
            self._recall_done[cab_id] = False
            self._recall_blocked[cab_id] = False
        self._record("FIRE_RESET", None,
                     f"fire override released by {credential}; cabs with "
                     "another unresolved condition stay unavailable (F-FIR-08)")
        self._suspend_ordinary(False, "fire override released (F-FIR-08)")

    # ==================================================================
    # equipment signals we only observe
    # ==================================================================

    def on_motion_started(
        self, cab_id: int, direction: Direction, at: float = 0.0
    ) -> None:
        self._check_cab(cab_id)
        self._moving[cab_id] = True
        self._in_door_zone[cab_id] = False

    def on_floor_reached(self, cab_id: int, floor: int, at: float = 0.0) -> None:
        self._check_cab(cab_id)
        self._floor[cab_id] = floor

    def on_stopped(
        self,
        cab_id: int,
        floor: Optional[int],
        in_door_zone: bool,
        at: float = 0.0,
    ) -> None:
        self._check_cab(cab_id)
        self._moving[cab_id] = False
        self._in_door_zone[cab_id] = in_door_zone
        if floor is not None:
            self._floor[cab_id] = floor
        if (
            (self.fire_alarm_active or self.fire_override)
            and self._at_recall_floor(cab_id)
        ):
            self._arrive_at_recall_floor(cab_id)        # F-FIR-05
        self._refresh(cab_id)

    def on_status_tick(self, status: CabStatus) -> None:
        """Keep position and motion fresh between explicit signals."""
        cab_id = status.cab_id
        if cab_id not in self._moving:
            return
        self._moving[cab_id] = status.motion is not MotionState.STOPPED
        self._in_door_zone[cab_id] = status.in_door_zone
        if status.floor_valid:
            self._floor[cab_id] = status.floor

    # ==================================================================
    # displays
    # ==================================================================

    def _refresh(self, cab_id: int) -> None:
        """The one message this module owns (F-CAB-26, question 41)."""
        wanted = ""
        if self._overloaded[cab_id] or self.abnormal_load(cab_id):
            wanted = MESSAGE_OVERLOAD                    # F-CAB-26 precedence
        elif self._recall_blocked[cab_id] and (
            self.fire_alarm_active or self.fire_override
        ):
            wanted = MESSAGE_FIRE_RECALL_BLOCKED         # F-FIR-07
        if wanted != self._message[cab_id]:
            self._message[cab_id] = wanted
            self._show_message(cab_id, wanted)

    # ==================================================================
    # helpers
    # ==================================================================

    def _where(self, cab_id: int) -> str:
        floor = self._floor[cab_id]
        if floor is None:
            return "an unknown position"
        if self._moving[cab_id]:
            return f"{floor_label(floor)} (moving)"
        if not self._in_door_zone[cab_id]:
            return f"{floor_label(floor)} (between floors)"
        return floor_label(floor)

    def _record(self, kind: str, cab_id: Optional[int], detail: str) -> None:
        """F-EM-05: identifier, affected cab or system scope, timestamp."""
        rec = SafetyRecord(self.clock.now, kind, cab_id, detail)
        self.records.append(rec)
        self._record_sink(rec)

    def _check_cab(self, cab_id: int) -> None:
        if cab_id not in self._overloaded:
            raise ValueError(f"unknown cab {cab_id}")

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        state = []
        if self.fire_alarm_active:
            state.append("FIRE")
        elif self.fire_override:
            state.append("fire-override")
        if not self.main_power:
            state.append("no-main-power")
        if self.turned_off:
            state.append("OFF")
        overloaded = [c for c, v in self._overloaded.items() if v]
        if overloaded:
            state.append(f"overloaded={overloaded}")
        return f"<ConditionsController {' '.join(state) or 'clear'}>"
