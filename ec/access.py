"""Floor access control — SRS 3.2.9 and 3.5.4.

Implements F-ACC-01 to F-ACC-13, N-SEC-02 and N-SEC-03. The full design
note (dependencies, components, concepts, decisions) is
``docs/wp4-access-control.md``; the decisions themselves are items 9-20
of ``docs/open-questions.md``.

Three design choices worth knowing:

1. **Access control only answers questions and shows card messages.** It
   never commands doors, movement, lamps or the Pending Queue. The cab
   asks :meth:`AccessControl.is_selectable` and handles a "no" itself
   (F-CAB-02). That is also why a check can never stop passengers from
   leaving a cab (F-ACC-10): there is no command it could withhold.

2. **One timer per card** (open question 12). Each valid read unlocks
   that card's floors for CARD UNLOCK TIME; a floor is selectable while
   at least one card permitting it is inside its window (F-ACC-08).

3. **Fail secure** (DEC-32). Without a valid CREDENTIAL TABLE only PUBLIC
   FLOORS are selectable; staff cards keep working because the STAFF
   CREDENTIAL LIST is a separate deployment-time parameter.

Time comes only from :class:`~ec.clock.SimulationClock`: ``now_datetime()``
for validity periods and record timestamps (DEC-26), ``at()`` for the
unlock and message timers.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Callable, Dict, FrozenSet, List, Optional, Set

from .clock import EventHandle, SimulationClock
from .config import Config
from .equipment import ElevatorEquipment
from .signals import floor_index

MESSAGE_SELECT_FLOOR = "Select your floor"                  # F-ACC-03
MESSAGE_CARD_NOT_ACCEPTED = "Card not accepted"             # F-ACC-04
MESSAGE_CARD_SERVICE_UNAVAILABLE = "Card service unavailable"   # F-ACC-12
MESSAGE_TIME = 3.0      # F-ACC-04; also used for F-ACC-12 (question 16)

#: Fields every CREDENTIAL TABLE row must carry (question 9, item 10).
TABLE_FIELDS = ("id", "type", "status", "floors", "valid_from", "valid_until")

# A Mifare UID: 4 bytes (8 hex digits) or 7 bytes (14 hex digits).
_MIFARE_UID = re.compile(r"(?:[0-9A-F]{8}|[0-9A-F]{14})")


class CredentialTableError(ValueError):
    """The CREDENTIAL TABLE is missing, malformed or fails its checksum."""


class CredentialType(Enum):
    """Table 5: resident, guest, delivery."""

    RESIDENT = "RESIDENT"
    GUEST = "GUEST"
    DELIVERY = "DELIVERY"


class CardStatus(Enum):
    """Card states in the table's ``status`` column (question 10)."""

    ACTIVE = "ACTIVE"
    SUSPENDED = "SUSPENDED"
    REVOKED = "REVOKED"


class CheckResult(Enum):
    """Outcome of one credential check, as recorded under F-ACC-11."""

    ACCEPTED = "ACCEPTED"              # valid table credential
    STAFF = "STAFF"                    # on the STAFF CREDENTIAL LIST
    UNKNOWN = "UNKNOWN"                # not listed, or not a Mifare UID
    SUSPENDED = "SUSPENDED"
    REVOKED = "REVOKED"
    INVALID_STATUS = "INVALID_STATUS"  # status value not in CardStatus
    EXPIRED = "EXPIRED"                # outside its validity period
    UNAVAILABLE = "UNAVAILABLE"        # no valid CREDENTIAL TABLE

    @property
    def unlocks(self) -> bool:
        return self in (CheckResult.ACCEPTED, CheckResult.STAFF)


class ReloadResult(Enum):
    """Outcome of a staff reload of the CREDENTIAL TABLE (question 20e)."""

    APPLIED = "APPLIED"                # staff card and valid table: now in use
    NOT_STAFF = "NOT_STAFF"            # card not on the STAFF CREDENTIAL LIST
    INVALID_TABLE = "INVALID_TABLE"    # staff card, but the table is invalid


@dataclass(frozen=True)
class Credential:
    """One parsed CREDENTIAL TABLE row. Floors are Floor Indices."""

    id: str
    type: CredentialType
    status: str                 # raw value; judged at check time
    floors: FrozenSet[int]
    valid_from: datetime
    valid_until: datetime

    def valid_at(self, moment: datetime) -> bool:
        """Half-open validity period (question 11)."""
        return self.valid_from <= moment < self.valid_until


@dataclass(frozen=True)
class CheckRecord:
    """F-ACC-11: the identifier, cab, result and time — nothing else."""

    credential_id: str
    cab_id: int
    result: CheckResult
    timestamp: datetime


# ----------------------------------------------------------------------
# CREDENTIAL TABLE: format, checksum, parsing (question 9)
# ----------------------------------------------------------------------

def canonical_bytes(credentials: List[dict]) -> bytes:
    """The one byte form both sides hash: sorted keys, no spaces, UTF-8."""
    return json.dumps(
        credentials, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")


def compute_checksum(credentials: List[dict]) -> str:
    """SHA-256 over the canonical JSON of the rows, as 64 lowercase hex digits."""
    return hashlib.sha256(canonical_bytes(credentials)).hexdigest()


def is_mifare_uid(text: str) -> bool:
    """True for a Mifare UID written as 8 or 14 uppercase hex digits."""
    return isinstance(text, str) and _MIFARE_UID.fullmatch(text) is not None


def normalise_id(credential_id: object) -> str:
    """Reader input -> identifier form: surrounding spaces removed, upper case."""
    return str(credential_id).strip().upper()


def parse_credential_table(
    table: object, config: Optional[Config] = None,
) -> Dict[str, Credential]:
    """Validate a CREDENTIAL TABLE and return its credentials by identifier.

    Raises :class:`CredentialTableError` for anything that is not a valid
    table, which the caller treats as "no valid CREDENTIAL TABLE"
    (F-ACC-12).
    """
    config = config or Config()
    if not isinstance(table, dict):
        raise CredentialTableError("table is not a mapping")
    rows = table.get("credentials")
    checksum = table.get("checksum")
    if not isinstance(rows, list):
        raise CredentialTableError("no credentials list")
    if not isinstance(checksum, str):
        raise CredentialTableError("no checksum")
    if compute_checksum(rows) != checksum:
        raise CredentialTableError("checksum mismatch")

    parsed: Dict[str, Credential] = {}
    for position, raw in enumerate(rows):
        credential = _parse_row(raw, position, config)
        if credential.id in parsed:
            raise CredentialTableError(f"row {position}: duplicate id {credential.id}")
        parsed[credential.id] = credential
    return parsed


def _parse_row(raw: object, position: int, config: Config) -> Credential:
    where = f"row {position}"
    if not isinstance(raw, dict):
        raise CredentialTableError(f"{where}: not a mapping")
    missing = [name for name in TABLE_FIELDS if name not in raw]
    if missing:
        raise CredentialTableError(f"{where}: missing {', '.join(missing)}")

    cid = raw["id"]
    if not is_mifare_uid(cid):
        raise CredentialTableError(f"{where}: id is not a Mifare UID")
    try:
        ctype = CredentialType(raw["type"])
    except ValueError:
        raise CredentialTableError(f"{where}: unknown type {raw['type']!r}") from None
    if not isinstance(raw["status"], str):
        raise CredentialTableError(f"{where}: status is not text")

    floors = _parse_floors(raw["floors"], where, config)
    valid_from = _parse_time(raw["valid_from"], where)
    valid_until = _parse_time(raw["valid_until"], where)
    if valid_from >= valid_until:
        raise CredentialTableError(f"{where}: empty validity period")
    return Credential(cid, ctype, raw["status"], floors, valid_from, valid_until)


def _parse_floors(labels: object, where: str, config: Config) -> FrozenSet[int]:
    if not isinstance(labels, list):
        raise CredentialTableError(f"{where}: floors is not a list")
    floors: Set[int] = set()
    for label in labels:
        try:
            index = floor_index(label)
        except (AttributeError, ValueError):
            raise CredentialTableError(f"{where}: bad floor {label!r}") from None
        if not config.BOTTOM_FLOOR <= index <= config.TOP_FLOOR:
            raise CredentialTableError(f"{where}: floor {label!r} outside the building")
        floors.add(index)
    return frozenset(floors)


def _parse_time(text: object, where: str) -> datetime:
    """Naive local ISO 8601 (DEC-26: the EC runs on one local clock)."""
    try:
        moment = datetime.fromisoformat(text)          # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise CredentialTableError(f"{where}: bad date {text!r}") from None
    if moment.tzinfo is not None:
        raise CredentialTableError(f"{where}: dates must be local time")
    return moment


# ----------------------------------------------------------------------
# Access control for all cabs
# ----------------------------------------------------------------------

@dataclass
class _Unlock:
    floors: FrozenSet[int]
    handle: EventHandle


_STATUS_RESULT = {
    CardStatus.SUSPENDED.value: CheckResult.SUSPENDED,
    CardStatus.REVOKED.value: CheckResult.REVOKED,
}


class AccessControl:
    """Card Reader handling and floor-access checks for every cab.

    One instance serves the whole EC: the CREDENTIAL TABLE is shared,
    unlocks and messages are kept per cab.

    ``record`` receives one :class:`CheckRecord` per check (F-ACC-11);
    ``controller.py`` connects it to ``EventLog.record_access_check``.
    ``show_message`` writes a card message for a cab; ``controller.py``
    routes it into the cab's message precedence (``Cab.set_access_message``,
    F-CAB-26). It defaults to ``equipment.set_cab_message`` so the module
    also runs on its own.
    """

    def __init__(
        self,
        clock: SimulationClock,
        equipment: ElevatorEquipment,
        config: Optional[Config] = None,
        record: Optional[Callable[[CheckRecord], None]] = None,
        show_message: Optional[Callable[[int, str], None]] = None,
    ) -> None:
        self.clock = clock
        self.equipment = equipment
        self.config = config or Config()
        self._record = record or (lambda rec: None)
        self._show = show_message or (
            lambda cab_id, text: self.equipment.set_cab_message(cab_id, text)
        )

        self._staff: FrozenSet[str] = frozenset(
            normalise_id(cid) for cid in self.config.STAFF_CREDENTIAL_LIST
        )
        self._table: Optional[Dict[str, Credential]] = None
        self._unlocks: Dict[int, Dict[str, _Unlock]] = {}
        self._notices: Dict[int, tuple] = {}     # cab -> (text, EventHandle)
        self._shown: Dict[int, str] = {}         # what we last displayed
        self._disabled: Set[int] = set()

    # ----- CREDENTIAL TABLE (F-ACC-09, F-ACC-12) ------------------------

    @property
    def card_service_available(self) -> bool:
        """False while no valid CREDENTIAL TABLE is loaded (F-ACC-12)."""
        return self._table is not None

    def load_table(self, table: object) -> bool:
        """Turn ON (F-SYS-01). An invalid table fails secure with one alert."""
        for cab_id in list(self._unlocks):
            self._end_unlocks(cab_id)
        try:
            self._table = parse_credential_table(table, self.config)
        except CredentialTableError as problem:
            self._table = None
            self._alert(f"CREDENTIAL TABLE invalid at Turn ON ({problem}); "
                        "card service unavailable, only PUBLIC FLOORS selectable")
            return False
        return True

    def reload_table(self, table: object, credential_id: str) -> ReloadResult:
        """Staff reload (F-ACC-09), applied at once, no restart.

        Only a card on the STAFF CREDENTIAL LIST may reload (DEC-32,
        question 20e); any other card is refused and the current table
        stays in use. Running unlocks finish their time; an invalid table is
        rejected and the previous one stays in use (question 14). Every
        refusal sends one staff alert.

        Raises TypeError for a credential that is neither a string nor None,
        so a caller still using the old ``(table, at)`` form fails loudly
        instead of being refused as NOT_STAFF (PR #13 review).
        """
        if credential_id is not None and not isinstance(credential_id, str):
            raise TypeError("credential_id must be a str, got "
                            f"{type(credential_id).__name__}")
        cid = normalise_id(credential_id) if credential_id else ""
        if not cid or not self.is_staff(cid):
            self._alert(f"CREDENTIAL TABLE reload refused: credential "
                        f"{cid or '-'} is not a staff card; current table kept")
            return ReloadResult.NOT_STAFF
        try:
            self._table = parse_credential_table(table, self.config)
        except CredentialTableError as problem:
            self._alert(f"CREDENTIAL TABLE reload rejected ({problem}); "
                        "previous table kept")
            return ReloadResult.INVALID_TABLE
        return ReloadResult.APPLIED

    # ----- checks (F-ACC-02 to F-ACC-06, F-ACC-11, F-ACC-13) ------------

    def is_staff(self, credential_id: str) -> bool:
        """The single staff-card check of the EC (question 20c)."""
        return normalise_id(credential_id) in self._staff

    def present_card(self, cab_id: int, credential_id: str) -> Optional[CheckResult]:
        """A credential is presented at a cab's Card Reader.

        Runs synchronously, so the result exists at the instant of the read
        (F-ACC-02). Returns None when the reader is disabled (question 17).
        """
        if cab_id in self._disabled:
            return None
        cid = normalise_id(credential_id)
        now = self.clock.now_datetime()
        result, floors = self._evaluate(cid, now)
        self._record(CheckRecord(cid, cab_id, result, now))

        if result.unlocks:
            self._grant(cab_id, cid, floors)
            self.equipment.play_card_tone(cab_id, True)
        elif result is CheckResult.UNAVAILABLE:
            self._notify(cab_id, MESSAGE_CARD_SERVICE_UNAVAILABLE)
        else:
            self._notify(cab_id, MESSAGE_CARD_NOT_ACCEPTED)
        return result

    def _evaluate(self, cid: str, now: datetime):
        if cid in self._staff:                               # F-ACC-13
            return CheckResult.STAFF, frozenset(self.config.ALL_FLOORS)
        if self._table is None:                              # F-ACC-12
            return CheckResult.UNAVAILABLE, frozenset()
        credential = self._table.get(cid) if is_mifare_uid(cid) else None
        if credential is None:
            return CheckResult.UNKNOWN, frozenset()
        if credential.status != CardStatus.ACTIVE.value:     # question 10
            return _STATUS_RESULT.get(credential.status,
                                      CheckResult.INVALID_STATUS), frozenset()
        if not credential.valid_at(now):                     # F-ACC-06
            return CheckResult.EXPIRED, frozenset()
        return CheckResult.ACCEPTED, credential.floors

    # ----- selectable floors (F-ACC-01, -05, -08, N-SEC-02) -------------

    def is_selectable(self, cab_id: int, floor: int) -> bool:
        """Public floor, or unlocked in this cab by any card in its window."""
        return floor in self.config.PUBLIC_FLOORS or floor in self.unlocked_floors(cab_id)

    def unlocked_floors(self, cab_id: int) -> FrozenSet[int]:
        """Union of the floors of every live unlock in the cab (F-ACC-08)."""
        unlocked: Set[int] = set()
        for unlock in self._unlocks.get(cab_id, {}).values():
            unlocked |= unlock.floors
        return frozenset(unlocked)

    # ----- signals from the controller (F-ACC-07, F-ACC-10) -------------

    def on_doors_closing(self, cab_id: int) -> None:
        """The cab's doors begin to close: every unlock ends (F-ACC-07).

        Floors already registered stay registered — they live in the cab's
        Pending Queue, which access control never touches.
        """
        self._end_unlocks(cab_id)
        self._refresh_message(cab_id)

    def set_card_reader_enabled(self, cab_id: int, enabled: bool) -> None:
        """Switch a cab's Card Reader on or off (F-ACC-10, question 17).

        The controller disables it for SERVICE, fire recall, backup
        evacuation and OFF. Disabling ends the cab's unlocks and notices.
        """
        if enabled:
            self._disabled.discard(cab_id)
            return
        self._disabled.add(cab_id)
        self._end_unlocks(cab_id)
        self._clear_notice(cab_id)
        self._refresh_message(cab_id)

    # ----- unlock timers ------------------------------------------------

    def _grant(self, cab_id: int, cid: str, floors: FrozenSet[int]) -> None:
        cab_unlocks = self._unlocks.setdefault(cab_id, {})
        previous = cab_unlocks.get(cid)
        if previous is not None:
            previous.handle.cancel()             # same card: restart its timer
        handle = self.clock.at(
            self.config.CARD_UNLOCK_TIME,
            lambda: self._expire(cab_id, cid, handle),
            label=f"cab{cab_id} unlock {cid}",
        )
        cab_unlocks[cid] = _Unlock(floors, handle)
        self._refresh_message(cab_id)

    def _expire(self, cab_id: int, cid: str, handle: EventHandle) -> None:
        cab_unlocks = self._unlocks.get(cab_id, {})
        unlock = cab_unlocks.get(cid)
        if unlock is not None and unlock.handle is handle:
            del cab_unlocks[cid]
            self._refresh_message(cab_id)

    def _end_unlocks(self, cab_id: int) -> None:
        for unlock in self._unlocks.pop(cab_id, {}).values():
            unlock.handle.cancel()

    # ----- cab message display (F-ACC-03, -04, -12; question 16) --------

    def _notify(self, cab_id: int, text: str) -> None:
        """Show a rejection notice for MESSAGE_TIME seconds."""
        self._clear_notice(cab_id)
        handle = self.clock.at(
            MESSAGE_TIME, lambda: self._notice_over(cab_id, handle),
            label=f"cab{cab_id} card message",
        )
        self._notices[cab_id] = (text, handle)
        self._refresh_message(cab_id)

    def _notice_over(self, cab_id: int, handle: EventHandle) -> None:
        notice = self._notices.get(cab_id)
        if notice is not None and notice[1] is handle:
            del self._notices[cab_id]
            self._refresh_message(cab_id)

    def _clear_notice(self, cab_id: int) -> None:
        notice = self._notices.pop(cab_id, None)
        if notice is not None:
            notice[1].cancel()

    def _refresh_message(self, cab_id: int) -> None:
        """Notice first, then "Select your floor" while unlocked, else blank.

        Blanks the display only if access control put the text there, so a
        message from another module (e.g. OVERLOAD) is never erased.
        """
        if cab_id in self._notices:
            wanted = self._notices[cab_id][0]
        elif self._unlocks.get(cab_id):
            wanted = MESSAGE_SELECT_FLOOR
        else:
            wanted = ""
        if wanted == self._shown.get(cab_id, ""):
            return
        self._shown[cab_id] = wanted
        self._show(cab_id, wanted)

    # ----- staff alerts -------------------------------------------------

    def _alert(self, text: str) -> None:
        stamp = self.clock.now_datetime().isoformat(sep=" ")
        self.equipment.send_staff_alert(f"{stamp} access control: {text}")
