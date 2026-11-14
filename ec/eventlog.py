"""Append-only event log with a hash chain, export and staff alerts (WP-6).

Implements N-SEC-04 (append-only, sequence number and hash of the
previous record, a verification check that detects any change, deletion
or reordering), N-SEC-05 (keep records, export new ones every LOG EXPORT
INTERVAL, keep and retry on a failed export and send a staff alert) and
N-REL-05 (records kept in non-volatile storage and still verifiable after
Turn OFF, power loss or restart). F-EM-05 and F-SYS-05 are the main
writers: every condition's activation, clearance and reset, and the
shutdown, arrive here.

Every module already reports what it does through a small callback. The
log offers one adapter per callback shape, so nothing else has to change:

* :meth:`EventLog.record` takes a ``SafetyRecord`` (``safety.py``,
  ``conditions.py``): ``time``, ``kind``, ``cab_id``, ``detail``.
* :meth:`EventLog.on_event` returns an ``on_event(kind, detail)``
  callback for ``cab.py``, ``doors.py`` and ``dispatcher.py``.
* :meth:`EventLog.record_access_check` takes an access ``CheckRecord``
  and stores only what F-ACC-11 allows: credential id, cab, result, time.

Decisions where the SRS leaves room are question 42 in
``docs/open-questions.md``: records are never deleted, so the retention
period is met by keeping everything; a failed export is retried after
EXPORT RETRY INTERVAL and alerts once per run of failures.

No real clock: timestamps come from :class:`SimulationClock`. File
storage is optional; without a path the log lives in memory only.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple, Union

from .clock import EventHandle, SimulationClock
from .config import Config
from .equipment import ElevatorEquipment

#: ``prev_hash`` of the first record.
GENESIS_HASH = "0" * 64

#: How soon a failed export is tried again (question 42). The shortest
#: export interval Table 6 allows.
EXPORT_RETRY_INTERVAL = 300.0


@dataclass(frozen=True)
class LogRecord:
    """One stored event. Frozen: no EC function can change it (N-SEC-04)."""

    seq: int
    time: float                 # simulated seconds since start
    stamp: str                  # simulated date and time, ISO 8601
    kind: str
    cab_id: Optional[int]       # None means system scope (F-EM-05)
    source: str                 # which module reported it
    detail: str
    prev_hash: str
    hash: str

    def body(self) -> dict:
        """Everything the hash covers: all fields except ``hash`` itself."""
        data = asdict(self)
        del data["hash"]
        return data

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, ensure_ascii=False)


def record_hash(body: dict) -> str:
    """SHA-256 over the canonical JSON form of a record body."""
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def verify_records(records: Sequence[LogRecord]) -> List[str]:
    """The N-SEC-04 check. Returns one line per problem; empty means intact.

    A changed record fails its own hash, a deleted or reordered record
    breaks the sequence numbers and the link to the previous hash.
    """
    problems: List[str] = []
    previous = GENESIS_HASH
    for index, rec in enumerate(records):
        expected_seq = index + 1
        if rec.seq != expected_seq:
            problems.append(
                f"record {expected_seq}: sequence number is {rec.seq} "
                "(record deleted, inserted or reordered)")
        if rec.prev_hash != previous:
            problems.append(
                f"record {rec.seq}: does not follow the record before it")
        if record_hash(rec.body()) != rec.hash:
            problems.append(f"record {rec.seq}: content was altered")
        previous = rec.hash
    return problems


class EventLog:
    """The EC's event log. One instance for the whole controller."""

    def __init__(
        self,
        clock: SimulationClock,
        equipment: ElevatorEquipment,
        config: Optional[Config] = None,
        *,
        path: Optional[Union[str, Path]] = None,
        export: bool = True,
    ) -> None:
        self.clock = clock
        self.equipment = equipment
        self.config = config or Config()
        self._path = Path(path) if path is not None else None

        self._records: List[LogRecord] = []
        self._exported = 0                 # records[:_exported] reached the office
        self._export_failing = False
        self._retry: Optional[EventHandle] = None
        #: Problems found when the stored log was loaded (N-REL-05).
        self.load_problems: List[str] = []

        if self._path is not None and self._path.exists():
            self._load()
        if export:
            self.clock.every(self.config.LOG_EXPORT_INTERVAL, self.export_now,
                             label="event-log-export")

    # ==================================================================
    # reading
    # ==================================================================

    @property
    def records(self) -> Tuple[LogRecord, ...]:
        """All records, oldest first. A tuple: callers cannot edit the log."""
        return tuple(self._records)

    def __len__(self) -> int:
        return len(self._records)

    def find(self, kind: Optional[str] = None,
             cab_id: Optional[int] = None) -> List[LogRecord]:
        return [r for r in self._records
                if (kind is None or r.kind == kind)
                and (cab_id is None or r.cab_id == cab_id)]

    def verify(self) -> List[str]:
        """N-SEC-04 over the log in memory and, if stored, the file as well."""
        problems = verify_records(self._records)
        if self._path is not None and self._path.exists():
            stored, unreadable = self._read_file()
            problems.extend(f"stored copy: {p}"
                            for p in unreadable + verify_records(stored))
        return problems

    # ==================================================================
    # writing — the only way in is append (N-SEC-04)
    # ==================================================================

    def append(self, kind: str, detail: str = "", cab_id: Optional[int] = None,
               source: str = "ec") -> LogRecord:
        previous = self._records[-1].hash if self._records else GENESIS_HASH
        body = {
            "seq": len(self._records) + 1,
            "time": round(self.clock.now, 6),
            "stamp": self.clock.now_datetime().isoformat(sep=" "),
            "kind": kind,
            "cab_id": cab_id,
            "source": source,
            "detail": detail,
            "prev_hash": previous,
        }
        rec = LogRecord(hash=record_hash(body), **body)
        self._records.append(rec)
        if self._path is not None:
            with self._path.open("a", encoding="utf-8") as stored:
                stored.write(rec.to_json() + "\n")
        return rec

    # --- adapters for the callbacks the modules already have ----------

    def record(self, rec: object, source: str = "safety") -> LogRecord:
        """Sink for a ``SafetyRecord`` (safety.py, conditions.py)."""
        return self.append(getattr(rec, "kind"), getattr(rec, "detail", ""),
                           getattr(rec, "cab_id", None), source)

    def sink(self, source: str) -> Callable[[object], LogRecord]:
        """A ``record=`` callback that tags each record with ``source``."""
        return lambda rec: self.record(rec, source)

    def on_event(self, source: str,
                 cab_id: Optional[int] = None) -> Callable[[str, str], None]:
        """An ``on_event(kind, detail)`` callback for cab, doors, dispatcher."""
        def write(kind: str, detail: str) -> None:
            self.append(kind, detail, cab_id, source)
        return write

    def record_access_check(self, check: object) -> LogRecord:
        """F-ACC-11: credential id, cab, result and time — nothing else."""
        result = getattr(check, "result")
        result_text = getattr(result, "value", str(result))
        return self.append(
            "CARD_CHECK",
            f"credential {getattr(check, 'credential_id')}: {result_text}",
            getattr(check, "cab_id"), "access")

    # ==================================================================
    # export to the Building Management Office (N-SEC-05)
    # ==================================================================

    def export_now(self) -> bool:
        """Send every record not yet exported. Keeps them if it fails."""
        if self._retry is not None:
            self._retry.cancel()
            self._retry = None
        pending = self._records[self._exported:]
        if not pending:
            return True
        upto = len(self._records)
        if self.equipment.export_event_log(list(pending)):
            self._exported = upto
            if self._export_failing:
                self._export_failing = False
                self.append("LOG_EXPORT_RESTORED",
                            f"{len(pending)} record(s) exported after a failure")
            return True
        self.append("LOG_EXPORT_FAILED",
                    f"{len(pending)} record(s) kept for the next attempt")
        if not self._export_failing:
            self._export_failing = True
            self.equipment.send_staff_alert(
                f"{self.clock.now_datetime().isoformat(sep=' ')} event log "
                "export failed; records are kept and the export is retried")
        self._retry = self.clock.at(EXPORT_RETRY_INTERVAL, self.export_now,
                                    label="event-log-export-retry")
        return False

    @property
    def unexported(self) -> int:
        return len(self._records) - self._exported

    # ==================================================================
    # non-volatile storage (N-REL-05)
    # ==================================================================

    def _read_file(self) -> Tuple[List[LogRecord], List[str]]:
        """The stored records, and one problem per line that is not a record.

        A line cut short by a power loss during a write, or edited by hand,
        is reported and skipped rather than stopping the EC from starting;
        the gap it leaves then also fails the chain check (N-SEC-04).
        """
        assert self._path is not None
        records: List[LogRecord] = []
        unreadable: List[str] = []
        with self._path.open(encoding="utf-8", errors="replace") as stored:
            for number, line in enumerate(stored, start=1):
                if not line.strip():
                    continue
                try:
                    records.append(LogRecord(**json.loads(line)))
                except (ValueError, TypeError):
                    unreadable.append(
                        f"line {number}: not a readable record (truncated or altered)")
        return records, unreadable

    def _ends_with_newline(self) -> bool:
        assert self._path is not None
        with self._path.open("rb") as raw:
            raw.seek(0, 2)
            if raw.tell() == 0:
                return True
            raw.seek(-1, 2)
            return raw.read(1) == b"\n"

    def _load(self) -> None:
        """Restart: continue the stored chain; report it if it was tampered."""
        self._records, unreadable = self._read_file()
        if not self._ends_with_newline():
            # A write cut short: start the next record on a line of its own,
            # or it would be glued to the broken one and be lost with it.
            with self._path.open("a", encoding="utf-8") as stored:
                stored.write("\n")
        # Whether the last records reached the office before the outage is
        # unknown, so all are offered again; the office copy keys on seq.
        self._exported = 0
        self.load_problems = unreadable + verify_records(self._records)
        if self.load_problems:
            self.equipment.send_staff_alert(
                "event log failed its integrity check at start: "
                + "; ".join(self.load_problems[:3]))
