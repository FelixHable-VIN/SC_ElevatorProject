"""Door state machine for one cab — SRS 3.2.5 and Figure 5.

Implements F-DR-01 to F-DR-11, the door-operation timeout of F-FLT-02,
and the HOLD / SERVICE deviations of F-MOD-14 and F-MOD-24.

Three design decisions worth knowing:

1. **The door controller holds no movement authority.** It answers
   :meth:`is_ready_to_move` and nothing more; the cab logic asks. The
   interlock is therefore one-directional — the doors can block the cab,
   the cab can never override the doors (N-SAF-01, N-SAF-06).

2. **Every blocking condition of F-DR-02 is its own named method**, so
   the code can be read side by side with the requirement.

3. **The operating mode is passed in, not owned here.** Otherwise two
   places would know whether a cab is in HOLD.

Two points where the SRS is ambiguous and we had to decide. Both are
recorded in ``docs/open-questions.md``:

* **Obstruction while the doors are fully open.** F-DR-06 covers only an
  obstruction during closing. The Figure 5 table says the OPEN state
  reacts with "timer restarted *or* held" — two behaviours in one cell.
  *We hold PERIOD TIME while the doorway is obstructed and restart it
  when the doorway clears*, so the doors do not close the instant the
  obstruction is removed.

* **A new obstruction during nudging.** Section 3.2.5 says it "stops the
  doors"; the Figure 5 table says Nudging -> Opening. *We follow Figure
  5 and reopen*, because merely stopping would leave a half-closed door
  that nothing reopens.
"""

from __future__ import annotations

from typing import Callable, Optional

from .clock import PRIORITY_SAFETY, EventHandle, SimulationClock
from .config import Config
from .equipment import ElevatorEquipment
from .signals import DoorState, DoorwayState, FaultKind, OperatingMode

MESSAGE_OVERLOAD = "OVERLOAD"                       # F-DR-09
MESSAGE_OBSTRUCTION = "please clear the doorway"    # F-DR-07


class DoorController:
    """The doors of one cab. Inner and outer doors move together."""

    def __init__(
        self,
        cab_id: int,
        clock: SimulationClock,
        equipment: ElevatorEquipment,
        config: Optional[Config] = None,
        on_event: Optional[Callable[[str, str], None]] = None,
        on_fault: Optional[Callable[[int, FaultKind, str], None]] = None,
        on_closed: Optional[Callable[[int], None]] = None,
        on_closing: Optional[Callable[[int], None]] = None,
        show_message: Optional[Callable[[int, str], None]] = None,
    ) -> None:
        self.cab_id = cab_id
        self.clock = clock
        self.equipment = equipment
        self.config = config or Config()

        # Stage 8 wires the event log here; stage 6 the fault handling.
        self._on_event = on_event or (lambda kind, detail: None)
        self._on_fault = on_fault or (lambda cab, kind, detail: None)
        self._on_closed = on_closed or (lambda cab: None)
        self._on_closing = on_closing or (lambda cab: None)
        self._show_message = show_message or (
            lambda cab, message: self.equipment.set_cab_message(cab, message)
        )

        self.state: DoorState = DoorState.CLOSED
        self.mode: OperatingMode = self.config.DEFAULT_MODE

        self._stationary_in_door_zone: bool = True
        self._obstructed: bool = False
        self._overloaded: bool = False
        self._open_button_held: bool = False
        self._min_open_elapsed: bool = False
        self._close_requested_early: bool = False
        self._obstruction_warning: bool = False
        self._nudging_attempted: bool = False
        self._faulted: bool = False

        self._period_timer: Optional[EventHandle] = None
        self._min_open_timer: Optional[EventHandle] = None
        self._obstruction_timer: Optional[EventHandle] = None
        self._operation_timer: Optional[EventHandle] = None

    # ==================================================================
    # what the cab logic asks and commands
    # ==================================================================

    def is_ready_to_move(self) -> bool:
        """F-DR-11 / F-CAB-10: doors confirmed closed and locked.

        Only the door interlock. Load, position and emergency interlocks
        are added by the movement guard in stage 4.
        """
        return self.state is DoorState.CLOSED and not self._faulted

    def open_for_service(self) -> bool:
        """F-DR-01: the cab has stopped at a floor it is serving.

        Returns False when F-DR-10 forbids opening.
        """
        return self._command_open()

    def request_close(self) -> bool:
        """Close on the cab logic's initiative, subject to all blockers."""
        return self._try_close()

    def close_for_travel(self) -> bool:
        """Close for an explicitly requested HOLD trip (F-MOD-15).

        HOLD normally suppresses automatic PERIOD TIME closing. A staff
        destination request is the one exception; obstruction, overload
        and a held Open Door button still prevent departure.
        """
        return self._try_close(ignore_mode=True)

    def set_mode(self, mode: OperatingMode) -> None:
        """F-MOD-03, F-MOD-14, F-MOD-24: PERIOD TIME applies in AUTO only."""
        if mode is self.mode:
            return
        self.mode = mode
        if self.state is not DoorState.OPEN:
            return
        if mode is OperatingMode.AUTO:
            self._start_period_timer()      # F-MOD-03: normal cycle resumes
        else:
            self._cancel(self._period_timer)
            self._period_timer = None

    def reset_fault(self) -> None:
        """F-FLT-08: an authorized staff reset has cleared the door fault.

        Called by the safety module (``ec/safety.py``) once its reset rules
        are met. Automatic door operation may resume; the doors are not
        moved here (F-FLT-09 runs the check cycle).
        """
        self._faulted = False

    def set_cab_stationary_in_door_zone(self, value: bool) -> None:
        """Door-zone confirmation from the equipment (DEC-21, N-SAF-02)."""
        self._stationary_in_door_zone = value

    # ==================================================================
    # signals from the equipment
    # ==================================================================

    def on_doors_fully_open(self) -> None:
        """F-DR-01: PERIOD TIME is counted from this signal."""
        self.state = DoorState.OPEN
        self._cancel_operation_timer()
        self._nudging_attempted = False
        self._min_open_elapsed = False
        self._close_requested_early = False

        self._min_open_timer = self.clock.at(
            self.config.DOOR_MINIMUM_OPEN_TIME,
            self._on_min_open_elapsed,
            label=f"cab{self.cab_id}-min-open",
        )
        self._start_period_timer()

    def on_doors_closed_and_locked(self) -> None:
        """F-DR-11: the cab may now be considered ready to move."""
        self.state = DoorState.CLOSED
        self._cancel_operation_timer()
        self._cancel_all_open_timers()
        self._nudging_attempted = False
        self._on_closed(self.cab_id)

    def on_doorway(self, doorway: DoorwayState) -> None:
        """Door Way Sensor (F-DR-06, F-DR-07, F-DR-08)."""
        obstructed = doorway is DoorwayState.OBSTRUCTED
        was_obstructed = self._obstructed
        self._obstructed = obstructed

        if obstructed and not was_obstructed:
            self._on_obstruction_started()
        elif not obstructed and was_obstructed:
            self._on_obstruction_cleared()

    def on_load(self, kg: float, valid: bool = True) -> None:
        """F-DR-09 with the threshold rule of F-OVL-01 (strictly greater)."""
        overloaded = valid and kg > self.config.MAXIMUM_WEIGHT
        if overloaded == self._overloaded:
            return
        self._overloaded = overloaded
        if overloaded:
            self._on_overload_started()
        else:
            self._on_overload_cleared()

    # ==================================================================
    # passenger buttons
    # ==================================================================

    def on_open_button(self, pressed: bool) -> None:
        """F-DR-03 and F-DR-04."""
        if not self._stationary_in_door_zone:
            return                                   # F-DR-04
        self._open_button_held = pressed

        if pressed:
            if self.state in (DoorState.CLOSED, DoorState.CLOSING,
                              DoorState.NUDGING):
                self._command_open()                 # F-DR-03
            elif self.state is DoorState.OPEN:
                # Held open: suspend PERIOD TIME until the button is let go.
                self._cancel(self._period_timer)
                self._period_timer = None
        else:
            if self.state is DoorState.OPEN:
                # Not specified by the SRS; we grant the full dwell again
                # so the passenger gets the documented PERIOD TIME.
                self._start_period_timer()

    def on_close_button(self, pressed: bool) -> None:
        """F-DR-05 (Desirable). AUTO only — F-MOD-24 ignores it in SERVICE,
        and in HOLD the doors wait for a Floor Stop Request (F-MOD-14)."""
        if not pressed:
            return
        if self.mode is not OperatingMode.AUTO:
            return
        if self.state is not DoorState.OPEN:
            return
        if self._min_open_elapsed:
            self._try_close()
        else:
            self._close_requested_early = True

    # ==================================================================
    # blocking conditions of F-DR-02, one method each
    # ==================================================================

    def _blocked_by_mode(self) -> bool:
        """F-MOD-14, F-MOD-24: no automatic close in HOLD or SERVICE."""
        return self.mode in (OperatingMode.HOLD, OperatingMode.SERVICE)

    def _blocked_by_obstruction(self) -> bool:
        """F-DR-02, F-DR-06."""
        return self._obstructed

    def _blocked_by_overload(self) -> bool:
        """F-DR-02, F-DR-09."""
        return self._overloaded

    def _blocked_by_open_request(self) -> bool:
        """F-DR-02, F-DR-03: holding the button keeps the doors open."""
        return self._open_button_held

    def _close_blocked_reason(self) -> Optional[str]:
        if self._blocked_by_mode():
            return f"cab is in {self.mode.value}"
        if self._blocked_by_obstruction():
            return "doorway obstructed"
        if self._blocked_by_overload():
            return "cab overloaded"
        if self._blocked_by_open_request():
            return "Open Door button held"
        return None

    # ==================================================================
    # internal transitions
    # ==================================================================

    def _command_open(self) -> bool:
        """Issue an open command, subject to F-DR-10 / N-SAF-02."""
        if self._faulted:
            return False
        if not self._stationary_in_door_zone:
            return False                             # F-DR-10
        if self.state is DoorState.OPEN:
            self._start_period_timer()               # UC-06 V1
            return True
        if self.state is DoorState.OPENING:
            return True
        self.state = DoorState.OPENING
        self.equipment.open_doors(self.cab_id)
        self._start_operation_timer("open")
        return True

    def _try_close(self, *, ignore_mode: bool = False) -> bool:
        """F-DR-02: close unless a blocking condition applies."""
        if self._faulted:
            return False
        if self.state is not DoorState.OPEN:
            return False
        blocked = self._close_blocked_reason()
        if ignore_mode and blocked == f"cab is in {self.mode.value}":
            blocked = None
        if blocked is not None:
            return False
        self._on_closing(self.cab_id)
        self.state = DoorState.CLOSING
        self._cancel_all_open_timers()
        self.equipment.close_doors(self.cab_id)
        self._start_operation_timer("close")
        return True

    def _on_min_open_elapsed(self) -> None:
        """DOOR MINIMUM OPEN TIME reached (F-DR-05)."""
        self._min_open_timer = None
        self._min_open_elapsed = True
        if self._close_requested_early:
            self._close_requested_early = False
            self._try_close()

    def _on_period_time_expired(self) -> None:
        """F-DR-02: the normal end of the dwell."""
        self._period_timer = None
        self._try_close()

    # ----- obstruction ------------------------------------------------

    def _on_obstruction_started(self) -> None:
        if self.state in (DoorState.CLOSING, DoorState.NUDGING):
            # F-DR-06: reopen (within 0.2 s; we issue it at once).
            # For NUDGING this is the Figure 5 reading of F-DR-08.
            self._command_open()
        elif self.state is DoorState.OPEN:
            # Decision (a): hold PERIOD TIME while the doorway is blocked.
            self._cancel(self._period_timer)
            self._period_timer = None

        if self._obstruction_timer is None:
            self._obstruction_timer = self.clock.at(
                self.config.OBSTRUCTION_TIME_LIMIT,
                self._on_obstruction_time_limit,
                label=f"cab{self.cab_id}-obstruction",
            )

    def _on_obstruction_cleared(self) -> None:
        self._cancel(self._obstruction_timer)
        self._obstruction_timer = None
        if self._obstruction_warning:
            self._obstruction_warning = False
            self._refresh_buzzer_and_message()
        if self.state is DoorState.OPEN:
            self._start_period_timer()               # decision (a)

    def _on_obstruction_time_limit(self) -> None:
        """F-DR-07 and F-DR-08."""
        self._obstruction_timer = None
        self._obstruction_warning = True
        self._refresh_buzzer_and_message()
        self._on_event(
            "DOOR_OBSTRUCTION",
            f"cab {self.cab_id}: doorway obstructed for "
            f"{self.config.OBSTRUCTION_TIME_LIMIT:.0f} s",
        )
        if (
            self.config.NUDGING_SUPPORTED
            and not self._nudging_attempted
            and self.state in (DoorState.OPEN, DoorState.OPENING)
            and not self._blocked_by_mode()
            and not self._blocked_by_overload()
        ):
            self._nudging_attempted = True
            self._cancel_all_open_timers()
            self._on_closing(self.cab_id)
            self.state = DoorState.NUDGING
            self.equipment.close_doors_nudging(self.cab_id)
            self._start_operation_timer("nudge")

    # ----- overload ---------------------------------------------------

    def _on_overload_started(self) -> None:
        """F-DR-09: keep the doors open, buzzer, OVERLOAD message."""
        self._refresh_buzzer_and_message()
        self._cancel(self._period_timer)
        self._period_timer = None
        if self.state in (DoorState.CLOSING, DoorState.NUDGING):
            self._command_open()

    def _on_overload_cleared(self) -> None:
        """F-DR-09: stop the buzzer, clear the message, restart PERIOD TIME."""
        self._refresh_buzzer_and_message()
        if self.state is DoorState.OPEN:
            self._start_period_timer()

    def _refresh_buzzer_and_message(self) -> None:
        """F-CAB-26: OVERLOAD takes precedence over the doorway message."""
        self.equipment.set_buzzer(
            self.cab_id, self._overloaded or self._obstruction_warning
        )
        if self._overloaded:
            self._show_message(self.cab_id, MESSAGE_OVERLOAD)
        elif self._obstruction_warning:
            self._show_message(self.cab_id, MESSAGE_OBSTRUCTION)
        else:
            self._show_message(self.cab_id, "")

    # ----- timers -----------------------------------------------------

    def _start_period_timer(self) -> None:
        """F-DR-01. Suppressed in HOLD/SERVICE and while blocked."""
        self._cancel(self._period_timer)
        self._period_timer = None
        if self.state is not DoorState.OPEN:
            return
        if (
            self._blocked_by_mode()
            or self._blocked_by_obstruction()
            or self._blocked_by_overload()
            or self._blocked_by_open_request()
        ):
            return
        self._period_timer = self.clock.at(
            self.config.PERIOD_TIME,
            self._on_period_time_expired,
            label=f"cab{self.cab_id}-period",
        )

    def _start_operation_timer(self, operation: str) -> None:
        """F-FLT-02: DOOR OPERATION TIMEOUT for an open or close command."""
        self._cancel_operation_timer()
        self._operation_timer = self.clock.at(
            self.config.DOOR_OPERATION_TIMEOUT,
            lambda: self._on_operation_timeout(operation),
            label=f"cab{self.cab_id}-door-{operation}-timeout",
            priority=PRIORITY_SAFETY,
        )

    def _on_operation_timeout(self, operation: str) -> None:
        """F-FLT-02: record a door fault and cease automatic retries."""
        self._operation_timer = None
        self._faulted = True
        self._cancel_all_open_timers()
        detail = (
            f"cab {self.cab_id}: door {operation} not confirmed within "
            f"DOOR OPERATION TIMEOUT ({self.config.DOOR_OPERATION_TIMEOUT:.0f} s)"
        )
        self._on_event("DOOR_FAULT", detail)
        self._on_fault(self.cab_id, FaultKind.DOOR_FAULT, detail)

    def _cancel_operation_timer(self) -> None:
        self._cancel(self._operation_timer)
        self._operation_timer = None

    def _cancel_all_open_timers(self) -> None:
        for handle in (self._period_timer, self._min_open_timer):
            self._cancel(handle)
        self._period_timer = None
        self._min_open_timer = None

    @staticmethod
    def _cancel(handle: Optional[EventHandle]) -> None:
        if handle is not None:
            handle.cancel()

    # ------------------------------------------------------------------

    @property
    def faulted(self) -> bool:
        """True once F-FLT-02 has fired. Cleared by :meth:`reset_fault`."""
        return self._faulted

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"<DoorController cab={self.cab_id} {self.state.value} "
            f"mode={self.mode.value}"
            f"{' OBSTRUCTED' if self._obstructed else ''}"
            f"{' OVERLOAD' if self._overloaded else ''}"
            f"{' FAULTED' if self._faulted else ''}>"
        )
