"""Recorder trace -> plain JSON data the replay viewer reads.

The viewer must be able to rebuild the whole picture from the trace
alone, so the export keeps every entry the picture needs and its
simulated time. Three kinds of entry are dropped, because the viewer can
derive them and they would multiply the file size:

* ``set_floor_display`` — every position change is repeated once per
  landing (25 calls per cab per floor); ``set_cab_position_display``
  carries the same text once.
* ``on_status_tick`` — the heartbeat; the recorder skips it already.
* ``export_event_log`` — the log's periodic export to the building
  office; the records themselves are already in the trace as ``EC``
  entries.
"""

from __future__ import annotations

import dataclasses
import json
from enum import Enum
from typing import Any, Dict, List

from ec.signals import floor_label

from .demo_system import DemoSystem
from .scenarios import Scenario

#: Entries the viewer derives itself (see module docstring).
DROPPED = {"set_floor_display", "on_status_tick", "export_event_log"}

#: Trace format version, bumped when the viewer must change with it.
FORMAT = 2

#: Weight one passenger adds to a cab. The Load Sensor reports kilograms,
#: never a headcount, so the viewer divides by this to say "about three
#: people" when nothing better is known. Mirrors ``ui.passengers.PERSON_KG``.
PERSON_KG = 75.0


def plain(value: Any) -> Any:
    """Enums, dataclasses and tuples as JSON-friendly values."""
    if isinstance(value, Enum):
        return value.value
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {k: plain(v) for k, v in dataclasses.asdict(value).items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, float):
        return round(value, 3)
    if value is None or isinstance(value, (bool, int, str)):
        return value
    return str(value)


def export_entries(system: DemoSystem, start: int = 0) -> List[Dict[str, Any]]:
    """Recorder entries from index ``start`` on, as plain dictionaries."""
    entries: List[Dict[str, Any]] = []
    for entry in system.recorder.entries[start:]:
        if entry.name in DROPPED:
            continue
        entries.append({
            "t": round(entry.time, 3),
            "dir": entry.direction,
            "name": entry.name,
            "args": plain(entry.args),
        })
    return entries


def export_header(system: DemoSystem, key: str, title: str, covers: str,
                  summary: str) -> Dict[str, Any]:
    """Everything about a trace except its entries."""
    config = system.config
    return {
        "format": FORMAT,
        "key": key,
        "title": title,
        "covers": covers,
        "summary": summary,
        "duration": round(system.now, 3),
        "start": system.clock.start_datetime.isoformat(),
        "floors": [
            {"index": f, "label": floor_label(f)} for f in config.ALL_FLOORS
        ],
        "cabs": list(config.ALL_CAB_IDS),
        "goods_cab": config.GOODS_CAB_ID,
        "max_weight": config.MAXIMUM_WEIGHT,
        "full_load": config.FULL_LOAD_THRESHOLD,
        "person_kg": PERSON_KG,
        "start_floors": {str(k): v for k, v in sorted(system.start_floors.items())},
    }


def export(system: DemoSystem, scenario: Scenario) -> Dict[str, Any]:
    """One recorded scenario as a dictionary the viewer understands."""
    trace = export_header(system, scenario.key, scenario.title, scenario.covers,
                          scenario.summary)
    trace["entries"] = export_entries(system)
    return trace


def to_json(traces: List[Dict[str, Any]]) -> str:
    """Compact JSON, safe to embed inside a ``<script>`` element."""
    text = json.dumps(traces, ensure_ascii=False, separators=(",", ":"))
    return text.replace("</", "<\\/")
