"""Trace recorder — the missing F-INT-13 "output record".

N-PERF-01 requires proof that no response exceeded its limit, measured
"from receipt of the input to issue of the output". That proof needs a
timestamped trace of both. This recorder produces it.

It wraps the equipment (to capture commands going out) and the observer
chain (to capture signals coming in), so it sits transparently between
the controller and the simulator:

    recorder = Recorder(clock)
    equipment = recorder.wrap_equipment(simulator)
    controller = Controller(equipment, ...)
    simulator.set_observer(recorder.wrap_observer(controller))
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from typing import Any, Callable, List, Optional

from .clock import SimulationClock
from .equipment import ElevatorEquipment, EquipmentObserver


@dataclass(frozen=True)
class TraceEntry:
    time: float
    direction: str          # "IN" (signal to EC) or "OUT" (command from EC)
    name: str
    args: tuple
    kwargs: dict

    def __str__(self) -> str:  # pragma: no cover - debugging aid
        arrow = "->" if self.direction == "OUT" else "<-"
        shown = ", ".join(repr(a) for a in self.args)
        return f"{self.time:9.3f} {arrow} {self.name}({shown})"


class _Proxy:
    """Forwards every call to ``target`` and records it."""

    def __init__(self, target: Any, recorder: "Recorder", direction: str) -> None:
        object.__setattr__(self, "_target", target)
        object.__setattr__(self, "_recorder", recorder)
        object.__setattr__(self, "_direction", direction)

    def __getattr__(self, name: str) -> Any:
        attr = getattr(object.__getattribute__(self, "_target"), name)
        if not callable(attr) or name.startswith("_"):
            return attr
        recorder = object.__getattribute__(self, "_recorder")
        direction = object.__getattribute__(self, "_direction")

        def wrapper(*args: Any, **kwargs: Any) -> Any:
            recorder.record(direction, name, args, kwargs)
            return attr(*args, **kwargs)

        return wrapper


class Recorder:
    """Timestamped trace of everything crossing the EC boundary."""

    #: Signals that fire several times per second and would drown the trace.
    NOISY = {"on_status_tick"}

    def __init__(self, clock: SimulationClock, skip_noisy: bool = True) -> None:
        self.clock = clock
        self.entries: List[TraceEntry] = []
        self.skip_noisy = skip_noisy

    def record(self, direction: str, name: str, args: tuple, kwargs: dict) -> None:
        if self.skip_noisy and name in self.NOISY:
            return
        self.entries.append(
            TraceEntry(self.clock.now, direction, name, args, dict(kwargs))
        )

    def wrap_equipment(self, equipment: ElevatorEquipment) -> ElevatorEquipment:
        return _Proxy(equipment, self, "OUT")  # type: ignore[return-value]

    def wrap_observer(self, observer: EquipmentObserver) -> EquipmentObserver:
        return _Proxy(observer, self, "IN")  # type: ignore[return-value]

    # ----- querying -----------------------------------------------------

    def find(
        self,
        name: Optional[str] = None,
        direction: Optional[str] = None,
        after: float = -1.0,
        where: Optional[Callable[[TraceEntry], bool]] = None,
    ) -> List[TraceEntry]:
        result = []
        for entry in self.entries:
            if name is not None and entry.name != name:
                continue
            if direction is not None and entry.direction != direction:
                continue
            if entry.time <= after:
                continue
            if where is not None and not where(entry):
                continue
            result.append(entry)
        return result

    def first(self, name: str, after: float = -1.0, **kw: Any) -> Optional[TraceEntry]:
        hits = self.find(name=name, after=after, **kw)
        return hits[0] if hits else None

    def response_time(
        self,
        input_name: str,
        output_name: str,
        after: float = -1.0,
    ) -> Optional[float]:
        """Seconds from the first ``input_name`` to the first ``output_name``
        that follows it. Returns None if either is missing."""
        trigger = self.first(input_name, after=after)
        if trigger is None:
            return None
        response = self.first(output_name, after=trigger.time - 1e-9)
        if response is None:
            return None
        return response.time - trigger.time

    # ----- output -------------------------------------------------------

    def dump(self, limit: Optional[int] = None) -> str:
        entries = self.entries if limit is None else self.entries[:limit]
        return "\n".join(str(e) for e in entries)

    def to_csv(self, path: str) -> None:
        with open(path, "w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["time", "direction", "name", "args"])
            for entry in self.entries:
                writer.writerow(
                    [f"{entry.time:.3f}", entry.direction, entry.name,
                     "; ".join(repr(a) for a in entry.args)]
                )

    def clear(self) -> None:
        self.entries.clear()
