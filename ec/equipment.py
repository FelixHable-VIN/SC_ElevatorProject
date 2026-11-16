"""The boundary between the EC software and everything outside it.

Two abstract classes, one per direction:

* :class:`ElevatorEquipment` — commands the EC issues outwards
  (Table 4, "Output from EC").
* :class:`EquipmentObserver` — signals the EC receives inwards
  (Table 4 "Input to EC", plus the external-system signals of 3.1.4).

The EC never imports the simulator. It only ever sees these two classes,
so the same controller runs against the simulator today and against a
graphical front end or real hardware later (N-CON-08).

All methods of :class:`EquipmentObserver` have a no-op default, so a test
can subclass it and override only what it cares about.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional

from .signals import (
    CabStatus,
    Direction,
    DoorwayState,
    FaultKind,
    OperatingMode,
    PowerEvent,
    SignalName,
)


class ElevatorEquipment(ABC):
    """Commands from the EC to the outside world (Table 4)."""

    # --- movement equipment ---

    @abstractmethod
    def move_up(self, cab_id: int) -> None:
        """Start or continue upward travel (F-CAB-10)."""

    @abstractmethod
    def move_down(self, cab_id: int) -> None:
        """Start or continue downward travel (F-CAB-10)."""

    @abstractmethod
    def slow_down(self, cab_id: int) -> None:
        """Begin deceleration for a stop at the next floor (F-CAB-13)."""

    @abstractmethod
    def stop(self, cab_id: int) -> None:
        """Stop the cab (F-CAB-13, F-FLT-01)."""

    # --- door equipment ---

    @abstractmethod
    def open_doors(self, cab_id: int) -> None:
        """Open inner and outer doors (F-DR-01); only in a door zone."""

    @abstractmethod
    def close_doors(self, cab_id: int) -> None:
        """Close inner and outer doors (F-DR-02)."""

    @abstractmethod
    def close_doors_nudging(self, cab_id: int) -> None:
        """Close at reduced speed after a long obstruction (F-DR-08)."""

    # --- displays and indicators (3.2.6) ---

    @abstractmethod
    def set_cab_position_display(self, cab_id: int, text: str) -> None:
        """Floor and direction, or the mode name (F-CAB-20, F-CAB-25)."""

    @abstractmethod
    def set_cab_message(self, cab_id: int, message: str) -> None:
        """Passenger message, "" clears it (F-CAB-26)."""

    @abstractmethod
    def set_floor_display(self, floor: int, cab_id: int, text: str) -> None:
        """Landing display for one cab (F-CAB-21)."""

    @abstractmethod
    def set_arrival_indicator(
        self, floor: int, cab_id: int, direction: Direction, lit: bool
    ) -> None:
        """Arrival lantern at a landing (F-CAB-23)."""

    @abstractmethod
    def set_floor_button_lamp(self, cab_id: int, floor: int, lit: bool) -> None:
        """Lamp of a floor request button inside a cab (F-CAB-22)."""

    @abstractmethod
    def set_elevator_request_lamp(
        self, floor: int, direction: Direction, lit: bool
    ) -> None:
        """Lamp of an Elevator Request button at a landing (3.2.1)."""

    @abstractmethod
    def set_assigned_cab_indicator(
        self, floor: int, direction: Direction, cab_id: Optional[int]
    ) -> None:
        """Show which cab serves this request; None clears (F-DSP-24)."""

    # --- audible outputs ---

    @abstractmethod
    def set_buzzer(self, cab_id: int, on: bool) -> None:
        """Cab buzzer (F-DR-07, F-DR-09, F-MOD-18)."""

    @abstractmethod
    def set_alarm_bell(self, cab_id: int, on: bool) -> None:
        """Alarm Bell (F-CAB-27)."""

    @abstractmethod
    def play_arrival_chime(self, cab_id: int, floor: int, times: int) -> None:
        """Once for up, twice for down (F-CAB-23)."""

    @abstractmethod
    def announce_floor(self, cab_id: int, floor: int) -> None:
        """Voice announcement, Vietnamese and English (F-CAB-24)."""

    @abstractmethod
    def play_card_tone(self, cab_id: int, accepted: bool) -> None:
        """Short acceptance tone at the Card Reader (F-ACC-03)."""

    # --- outputs to the Building Management Office (3.1.3) ---

    @abstractmethod
    def send_staff_alert(self, message: str) -> None:
        """Cab, condition and time (F-FLT-07, N-PERF-07, N-SEC-05)."""

    @abstractmethod
    def export_event_log(self, records: list) -> bool:
        """Export new records; False means the export failed (N-SEC-05)."""


class EquipmentObserver(ABC):
    """Signals from the outside world into the EC.

    Every method has a no-op default so subclasses override selectively.
    """

    # --- Floor Sensor (Table 4) ---

    def on_floor_reached(self, cab_id: int, floor: int, at: float) -> None:
        """Cab's position changed to ``floor`` (F-CAB-17)."""

    def on_slowdown_point(
        self, cab_id: int, floor: int, direction: Direction, at: float
    ) -> None:
        """Last point at which a stop at ``floor`` is still possible."""

    # --- stopped status / door zone (DEC-21) ---

    def on_stopped(
        self, cab_id: int, floor: Optional[int], in_door_zone: bool, at: float
    ) -> None:
        """Cab is stationary; ``in_door_zone`` gates any door opening."""

    def on_motion_started(self, cab_id: int, direction: Direction, at: float) -> None:
        """Cab has begun to move."""

    # --- door equipment ---

    def on_doors_fully_open(self, cab_id: int, at: float) -> None:
        """F-DR-01 starts PERIOD TIME from this signal."""

    def on_doors_closed_and_locked(self, cab_id: int, at: float) -> None:
        """The precondition for any move command (F-DR-11, F-CAB-10)."""

    def on_doorway(self, cab_id: int, state: DoorwayState, at: float) -> None:
        """Door Way Sensor: CLEAR or OBSTRUCTED (F-DR-06)."""

    # --- Load Sensor ---

    def on_load(self, cab_id: int, kg: float, valid: bool, at: float) -> None:
        """Measured cab load (F-DR-09, F-OVL-01, 3.2.2.1 Full)."""

    # --- periodic heartbeat of all refreshed signals (DEC-18) ---

    def on_status_tick(self, status: CabStatus) -> None:
        """Refresh of the periodically updated signals (F-SEN-01)."""

    # --- faults and validity ---

    def on_fault(self, cab_id: int, kind: FaultKind, detail: str, at: float) -> None:
        """Equipment fault or Emergency Stop (F-FLT-01, F-FLT-02)."""

    def on_signal_validity(
        self, cab_id: int, signal: SignalName, valid: bool, at: float
    ) -> None:
        """A safety signal became invalid or valid again (F-SEN-01)."""

    # --- passenger inputs ---

    def on_elevator_request_button(
        self, floor: int, direction: Direction, pressed: bool, at: float
    ) -> None:
        """UP/DOWN button at a landing (F-INT-01). ``pressed`` False = released."""

    def on_floor_request_button(
        self, cab_id: int, floor: int, pressed: bool, at: float
    ) -> None:
        """Destination button inside a cab (F-INT-02)."""

    def on_open_door_button(self, cab_id: int, pressed: bool, at: float) -> None:
        """Open Door Request (F-DR-03)."""

    def on_close_door_button(self, cab_id: int, pressed: bool, at: float) -> None:
        """Close Door Request (F-DR-05)."""

    def on_alarm_button(self, cab_id: int, pressed: bool, at: float) -> None:
        """Ring Bell Request (F-CAB-27)."""

    def on_emergency_stop(self, cab_id: int, active: bool, at: float) -> None:
        """Latching Emergency Stop control (DEC-20)."""

    def on_card_presented(self, cab_id: int, credential_id: str, at: float) -> None:
        """Card Reader inside a cab (F-ACC-02)."""

    # --- staff inputs (key-operated, N-SEC-01) ---

    def on_power_key(self, on: bool, at: float) -> None:
        """Turn ON / Turn OFF (F-SYS-01, F-SYS-04)."""

    def on_mode_key(self, cab_id: int, mode: OperatingMode, at: float) -> None:
        """Set Mode to AUTO / SERVICE / HOLD (F-MOD-03, F-MOD-10, F-MOD-20)."""

    def on_staff_reset(self, cab_id: Optional[int], credential_id: str, at: float) -> None:
        """Authorized staff reset; cab_id None means all cabs (DEC-20)."""

    def on_credential_table_reload(self, table: dict, credential_id: str, at: float) -> None:
        """Staff reload of the CREDENTIAL TABLE (F-ACC-09, DEC-32).

        ``credential_id`` is the staff card that authorizes the reload
        (open question 20e); the EC applies the table only for a card on
        the STAFF CREDENTIAL LIST.
        """

    # --- external systems (3.1.4) ---

    def on_fire_alarm(self, active: bool, at: float) -> None:
        """Fire Alarm signal (F-INT-09)."""

    def on_power_event(self, event: PowerEvent, at: float) -> None:
        """Electricity System event (F-INT-10)."""
