"""Read-only text view of the building.

This module is a *debugging aid*, not part of the EC. It asks the
equipment for its status and turns that into text. It holds no state,
makes no decisions, issues no commands and never touches the clock —
which is exactly why it cannot grow into a second implementation of the
controller.

Output is pure ASCII on purpose: the Windows console mangles box-drawing
characters under its default code page.

    from ec.render import render, render_line
    print(render(simulator))
    print(render_line(simulator))

Legend of a cab marker:

    [#]  doors closed and locked      ^  travelling up
    [ ]  doors fully open             v  travelling down
    [=]  doors opening or closing     -  stopped
    [!]  cab has an active fault      ?  position signal invalid
"""

from __future__ import annotations

from typing import TYPE_CHECKING, List, Optional, Sequence

from .signals import CabStatus, Direction, DoorState, DoorwayState, MotionState

if TYPE_CHECKING:  # pragma: no cover - import for type checkers only
    from .simulator import EquipmentSimulator

CELL_WIDTH = 6
LABEL_WIDTH = 6

DOOR_CODE = {
    DoorState.OPEN: "OPEN",
    DoorState.CLOSED: "CLSD",
    DoorState.OPENING: "OPNG",
    DoorState.CLOSING: "CLSG",
    DoorState.NUDGING: "NUDG",
    DoorState.UNKNOWN: "UNKN",
}

MOTION_CODE = {
    MotionState.STOPPED: "STOP",
    MotionState.MOVING: "MOVE",
    MotionState.LEVELLING: "LEVL",
}

DOOR_BOX = {
    DoorState.CLOSED: "[#]",
    DoorState.OPEN: "[ ]",
    DoorState.OPENING: "[=]",
    DoorState.CLOSING: "[=]",
    DoorState.NUDGING: "[=]",
    DoorState.UNKNOWN: "[?]",
}

ARROW = {Direction.UP: "^", Direction.DOWN: "v", Direction.NONE: "-"}


def _floor_label(index: int, bottom: int) -> str:
    """B1 for the bottom floor, the plain number otherwise (DEC-01)."""
    return "B1" if index == bottom else str(index)


def _cab_marker(status: CabStatus) -> str:
    """Four characters describing one cab: door box plus motion arrow."""
    if status.fault is not None:
        box = "[!]"
    else:
        box = DOOR_BOX.get(status.door_state, "[?]")

    if not status.floor_valid:
        arrow = "?"
    elif status.motion is MotionState.STOPPED:
        arrow = "-"
    else:
        arrow = ARROW.get(status.direction, "-")

    return box + arrow


def _row_cells(
    statuses: Sequence[CabStatus], floor: int
) -> List[str]:
    """One grid row: the marker of every cab standing on ``floor``."""
    cells = []
    for status in statuses:
        if status.floor_valid and status.floor == floor:
            cells.append(_cab_marker(status).ljust(CELL_WIDTH))
        else:
            cells.append(" " * CELL_WIDTH)
    return cells


def _occupied_floors(statuses: Sequence[CabStatus]) -> List[int]:
    return sorted({s.floor for s in statuses if s.floor_valid and s.floor is not None})


def render(
    simulator: "EquipmentSimulator",
    compact: bool = False,
    show_datetime: bool = False,
) -> str:
    """Full text view of all cabs and their signals.

    ``compact`` prints only the floors that actually hold a cab, plus the
    terminal floors, with ``...`` standing for the floors left out. On a
    25-floor building that turns 25 lines into about 6.
    """
    config = simulator.config
    cab_ids = list(config.ALL_CAB_IDS)
    statuses = [simulator.status(cab_id) for cab_id in cab_ids]

    lines: List[str] = []

    header = f"t={simulator.clock.now:8.1f}s"
    if show_datetime:
        header += f"  ({simulator.clock.now_datetime():%Y-%m-%d %H:%M:%S})"
    lines.append(header)

    title = "Floor".ljust(LABEL_WIDTH) + "|"
    for cab_id in cab_ids:
        title += f" Cab{cab_id}".ljust(CELL_WIDTH)
    lines.append(title)
    lines.append("-" * len(title))

    floors = list(range(config.TOP_FLOOR, config.BOTTOM_FLOOR - 1, -1))
    if compact:
        keep = set(_occupied_floors(statuses))
        keep.add(config.TOP_FLOOR)
        keep.add(config.BOTTOM_FLOOR)
        shown = [f for f in floors if f in keep]
    else:
        shown = floors

    previous: Optional[int] = None
    for floor in shown:
        if previous is not None and previous - floor > 1:
            lines.append("  ...".ljust(LABEL_WIDTH) + "|")
        label = _floor_label(floor, config.BOTTOM_FLOOR).rjust(LABEL_WIDTH - 1)
        lines.append(f"{label} |" + "".join(_row_cells(statuses, floor)))
        previous = floor

    lines.append("-" * len(title))

    def footer(name: str, values: Sequence[str]) -> str:
        row = name.ljust(LABEL_WIDTH) + "|"
        for value in values:
            row += value.rjust(CELL_WIDTH - 1) + " "
        return row.rstrip()

    lines.append(footer("Motion", [MOTION_CODE[s.motion] for s in statuses]))
    lines.append(footer("Door", [DOOR_CODE[s.door_state] for s in statuses]))
    lines.append(footer("Zone", ["yes" if s.in_door_zone else "no" for s in statuses]))
    lines.append(
        footer(
            "Way",
            ["OBST" if s.doorway is DoorwayState.OBSTRUCTED else "free"
             for s in statuses],
        )
    )
    lines.append(
        footer(
            "Load",
            [f"{s.load_kg:.0f}" if s.load_valid else "n/a" for s in statuses],
        )
    )
    lines.append(
        footer("Fault", [s.fault.value[:5] if s.fault else "-" for s in statuses])
    )

    return "\n".join(lines)


def render_line(simulator: "EquipmentSimulator") -> str:
    """One-line summary, for printing on every tick of a long run.

    Example::

        t=     9.0s | 1:3- OPEN | 2:B1^ CLSD | 3:B1- CLSD | ...
    """
    config = simulator.config
    parts = [f"t={simulator.clock.now:8.1f}s"]
    for cab_id in config.ALL_CAB_IDS:
        status = simulator.status(cab_id)
        if status.floor_valid and status.floor is not None:
            where = _floor_label(status.floor, config.BOTTOM_FLOOR)
        else:
            where = "??"
        if status.motion is MotionState.STOPPED:
            arrow = "-"
        else:
            arrow = ARROW.get(status.direction, "-")
        flag = "!" if status.fault is not None else ""
        parts.append(f"{cab_id}:{where}{arrow} {DOOR_CODE[status.door_state]}{flag}")
    return " | ".join(parts)


def print_state(
    simulator: "EquipmentSimulator",
    compact: bool = False,
    show_datetime: bool = False,
) -> None:
    """Convenience wrapper around :func:`render`."""
    print(render(simulator, compact=compact, show_datetime=show_datetime))


def watch(
    simulator: "EquipmentSimulator",
    seconds: float,
    step: float = 1.0,
) -> None:
    """Advance the clock in ``step`` increments, printing one line each.

    A debugging convenience: it only calls ``clock.advance``; it never
    owns time itself.
    """
    if step <= 0:
        raise ValueError("step must be positive")
    elapsed = 0.0
    print(render_line(simulator))
    while elapsed < seconds:
        simulator.clock.advance(step)
        elapsed += step
        print(render_line(simulator))
