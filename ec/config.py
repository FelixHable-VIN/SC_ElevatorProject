"""Deployment-time parameters (SRS Table 6, section 3.4.3).

All values are written in CAPITALS in the SRS and are loaded at Turn ON
(N-CON-07). A missing or out-of-range parameter must prevent passenger
service and produce "CONFIGURATION ERROR" (F-SYS-01) — that is what
:class:`ConfigurationError` is for.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from typing import Dict, List, Optional, Tuple

from .signals import OperatingMode


class ConfigurationError(ValueError):
    """Raised when a parameter is missing or outside its valid range.

    The EC turns this into the "CONFIGURATION ERROR" display of F-SYS-01.
    """


# parameter name -> (minimum, maximum) inclusive; None means unbounded
_RANGES: Dict[str, Tuple[Optional[float], Optional[float]]] = {
    "FLOORS_COUNT": (2, None),
    "ELEVATORS_COUNT": (1, None),
    "MAXIMUM_WEIGHT": (1, None),
    "MAXIMUM_PASSENGERS": (1, None),
    "IDLE_PARKING_TIME": (60, 1800),          # 1-30 min
    "CANCEL_HOLD_TIME": (1, 3),
    "FULL_LOAD_FRACTION": (0.60, 0.90),       # 60-90 % of MAXIMUM WEIGHT
    "EMPTY_LOAD_THRESHOLD": (10, 40),
    "LEVELING_TIMEOUT": (2, 5),
    "LONG_WAIT_TIME": (60, 300),
    "PERIOD_TIME": (5, 20),
    "DOOR_MINIMUM_OPEN_TIME": (3, 5),
    "OBSTRUCTION_TIME_LIMIT": (20, 60),
    "HOLD_TIMEOUT": (300, 3600),              # 5-60 min
    "CARD_UNLOCK_TIME": (5, 30),
    "BACKUP_CAB_LIMIT": (1, 5),
    "EVENT_RESPONSE_TIME": (0, 0.5),
    "DOOR_OPERATION_TIMEOUT": (5, 30),
    "SENSOR_SIGNAL_TIMEOUT": (0, 0.5),
    "REASSIGNMENT_TIME": (0, 2),
    "LOG_RETENTION_DAYS": (30, None),
    "LOG_EXPORT_INTERVAL": (300, 86400),      # 5 min - 24 h
    # wear balancing (not in Table 6; docs/nfr-wear-balancing.md)
    "WEAR_BALANCE_TRIGGER": (0.001, 0.019),   # below the 2 % limit (q48)
    "WEAR_BALANCE_RELEASE": (0.0, 0.019),
    "WEAR_MIN_FLOORS": (0, None),
    "WEAR_DETOUR_LIMIT": (0, None),           # and within the building
    "WEAR_RESET_MONTHS": (1, 12),
}


@dataclass(frozen=True)
class Config:
    """Baseline values of SRS Table 6.

    Times are in seconds, weights in kilograms, floors are Floor Indices.
    """

    # --- building / deployment (3.4.1) ---
    FLOORS_COUNT: int = 25                    # B1, 1-24 (N-CON-01)
    ELEVATORS_COUNT: int = 5                  # cabs 1-4 passenger, 5 goods
    PASSENGER_CAB_IDS: Tuple[int, ...] = (1, 2, 3, 4)
    GOODS_CAB_ID: int = 5                     # DEC-02
    BOTTOM_FLOOR: int = 0                     # B1 (N-CON-02)
    TOP_FLOOR: int = 24                       # (N-CON-02)
    MAXIMUM_WEIGHT: float = 1000.0            # kg, per cab (N-CON-03)
    MAXIMUM_PASSENGERS: int = 12              # rated capacity only (DEC-22)

    # --- dispatching ---
    DEFAULT_MODE: OperatingMode = OperatingMode.AUTO          # F-MOD-01
    DEFAULT_REQUEST_ELEVATOR: str = "LOWEST_CAB_ID"           # F-DSP-06
    RUSH_HOUR_WINDOWS: Tuple[Tuple[str, str], ...] = (("06:00", "08:00"),
                                                      ("17:00", "19:00"))
    RUSH_HOUR_WEEKDAYS: Tuple[int, ...] = (0, 1, 2, 3, 4)     # Mon-Fri
    HOLIDAY_CALENDAR: Tuple[str, ...] = ()                    # F-DSP-29
    IDLE_PARKING_TIME: float = 300.0                          # F-DSP-30
    CANCEL_HOLD_TIME: float = 2.0                             # DEC-28
    FULL_LOAD_FRACTION: float = 0.80                          # F-DSP-12
    EMPTY_LOAD_THRESHOLD: float = 15.0                        # F-CAB-09
    LONG_WAIT_TIME: float = 120.0                             # N-PERF-07
    REASSIGNMENT_TIME: float = 2.0                            # DEC-19

    # --- doors (DEC-08) ---
    PERIOD_TIME: float = 5.0                                  # F-DR-01
    DOOR_MINIMUM_OPEN_TIME: float = 3.0                       # F-DR-05
    OBSTRUCTION_TIME_LIMIT: float = 20.0                      # F-DR-07
    DOOR_OPERATION_TIMEOUT: float = 10.0                      # DEC-17
    NUDGING_SUPPORTED: bool = True                            # F-DR-08, DEC-09

    # --- modes / faults ---
    HOLD_TIMEOUT: float = 900.0                               # F-MOD-18
    LEVELING_TIMEOUT: float = 3.0                             # DEC-35
    EVENT_RESPONSE_TIME: float = 0.2                          # DEC-14
    SENSOR_SIGNAL_TIMEOUT: float = 0.5                        # DEC-18

    # --- access control (DEC-07) ---
    PUBLIC_FLOORS: Tuple[int, ...] = (0, 1)                   # B1 and 1
    CARD_UNLOCK_TIME: float = 10.0                            # F-ACC-03

    # --- emergencies ---
    FIRE_RECALL_FLOOR: int = 1                                # DEC-15
    BACKUP_CAB_LIMIT: int = 1                                 # DEC-16

    # --- logging ---
    LOG_RETENTION_DAYS: int = 90                              # N-SEC-05
    LOG_EXPORT_INTERVAL: float = 3600.0                       # N-SEC-05

    # --- staff ---
    STAFF_CREDENTIAL_LIST: Tuple[str, ...] = ()               # F-ACC-13

    # --- wear balancing (new NFR, docs/nfr-wear-balancing.md) ---
    #: False restores the SRS rule exactly: nearest, idle, lowest cab ID.
    WEAR_BALANCING_ENABLED: bool = True                       # F-DSP-31/32
    WEAR_BALANCE_TRIGGER: float = 0.015                       # F-DSP-32
    WEAR_BALANCE_RELEASE: float = 0.010                       # F-DSP-32
    WEAR_MIN_FLOORS: int = 200                                # F-DSP-32, q48
    WEAR_DETOUR_LIMIT: int = 4                                # F-DSP-32
    WEAR_RESET_MONTHS: int = 6                                # N-WEAR-04

    @property
    def FULL_LOAD_THRESHOLD(self) -> float:
        """Absolute Full threshold in kg (3.2.2.1, baseline 800 kg)."""
        return self.MAXIMUM_WEIGHT * self.FULL_LOAD_FRACTION

    @property
    def ALL_CAB_IDS(self) -> Tuple[int, ...]:
        return tuple(range(1, self.ELEVATORS_COUNT + 1))

    @property
    def ALL_FLOORS(self) -> Tuple[int, ...]:
        return tuple(range(self.BOTTOM_FLOOR, self.TOP_FLOOR + 1))

    # ----- validation (F-SYS-01) ---------------------------------------

    def validate(self) -> None:
        """Check every parameter against Table 6. Raises ConfigurationError."""
        problems: List[str] = []

        for name, (low, high) in _RANGES.items():
            value = getattr(self, name, None)
            if value is None:
                problems.append(f"{name} is missing")
                continue
            if low is not None and value < low:
                problems.append(f"{name}={value} below minimum {low}")
            if high is not None and value > high:
                problems.append(f"{name}={value} above maximum {high}")

        if self.TOP_FLOOR - self.BOTTOM_FLOOR + 1 != self.FLOORS_COUNT:
            problems.append(
                f"FLOORS_COUNT={self.FLOORS_COUNT} does not match "
                f"BOTTOM_FLOOR={self.BOTTOM_FLOOR}..TOP_FLOOR={self.TOP_FLOOR}"
            )
        if len(self.PASSENGER_CAB_IDS) + 1 != self.ELEVATORS_COUNT:
            problems.append(
                "PASSENGER_CAB_IDS plus the goods cab must equal ELEVATORS_COUNT"
            )
        if self.GOODS_CAB_ID in self.PASSENGER_CAB_IDS:
            problems.append("GOODS_CAB_ID must not be a passenger cab")
        for floor in self.PUBLIC_FLOORS:
            if not self.BOTTOM_FLOOR <= floor <= self.TOP_FLOOR:
                problems.append(f"PUBLIC_FLOORS contains unknown floor {floor}")
        if not self.BOTTOM_FLOOR <= self.FIRE_RECALL_FLOOR <= self.TOP_FLOOR:
            problems.append("FIRE_RECALL_FLOOR is outside the building")
        if self.BACKUP_CAB_LIMIT > self.ELEVATORS_COUNT:
            problems.append("BACKUP_CAB_LIMIT exceeds ELEVATORS_COUNT")
        if self.DOOR_MINIMUM_OPEN_TIME > self.PERIOD_TIME:
            problems.append(
                "DOOR_MINIMUM_OPEN_TIME must not exceed PERIOD_TIME"
            )
        if self.WEAR_BALANCE_RELEASE >= self.WEAR_BALANCE_TRIGGER:
            problems.append(
                "WEAR_BALANCE_RELEASE must be below WEAR_BALANCE_TRIGGER"
            )
        if self.WEAR_DETOUR_LIMIT > self.TOP_FLOOR - self.BOTTOM_FLOOR:
            problems.append("WEAR_DETOUR_LIMIT exceeds the height of the building")

        if problems:
            raise ConfigurationError("CONFIGURATION ERROR: " + "; ".join(problems))

    @classmethod
    def load(cls, overrides: Optional[Dict[str, object]] = None) -> "Config":
        """Build a validated Config from the baseline plus ``overrides``.

        This is what Turn ON calls (F-SYS-01, N-CON-07).
        """
        known = {f.name for f in fields(cls)}
        data = dict(overrides or {})
        unknown = set(data) - known
        if unknown:
            raise ConfigurationError(
                "CONFIGURATION ERROR: unknown parameter(s): "
                + ", ".join(sorted(unknown))
            )
        config = cls(**data)  # type: ignore[arg-type]
        config.validate()
        return config
