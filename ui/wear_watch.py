"""Wear balancing, made visible: why each call went to the cab it did.

The dispatcher writes ``REQUEST_ASSIGNED ... to cab 3`` to the event log.
For the new rule (F-DSP-31, F-DSP-32, ``docs/nfr-wear-balancing.md``) the
interesting part is *why* cab 3: was it simply the nearest, did the wear
counters break a tie, or did balancing send a cab a few floors farther?

:class:`WearWatch` answers that at the moment of the decision. It hears
the record as it is written, reads the cab snapshots the dispatcher has
just used and asks the EC's own :func:`ec.dispatcher.select_cab` what the
plain SRS rule (F-DSP-04 to F-DSP-06) and the wear tie-break alone would
have chosen. It reads the dispatcher's private snapshots but changes
nothing, and the EC knows nothing about it.
"""

from __future__ import annotations

from typing import Dict, List, Optional

from ec.dispatcher import select_cab
from ec.signals import floor_distance, floor_label
from ec.wear import relative_spread

from .demo_system import DemoSystem

#: Decisions kept for the page, newest last.
KEEP = 6


class WearWatch:
    def __init__(self, system: DemoSystem) -> None:
        self.system = system
        self.decisions: List[Dict[str, object]] = []
        system.listeners.append(self._heard)

    # ------------------------------------------------------------------

    def status(self) -> Dict[str, object]:
        ec, config = self.system.ec, self.system.config
        floors = ec.wear.distances()
        # Question 49: balancing mode is decided over the passenger cabs in
        # service only, with the in_service flag eligibility uses. The
        # month-end limit still counts every passenger cab.
        in_service = [v.cab_id for v in ec.dispatcher._passenger_views() if v.in_service]
        deciding = [floors.get(c, 0) for c in in_service]
        return {
            "enabled": config.WEAR_BALANCING_ENABLED,
            "balancing": ec.dispatcher.wear_balancing,
            "floors": {str(c): floors.get(c, 0) for c in config.ALL_CAB_IDS},
            "passenger_cabs": list(config.PASSENGER_CAB_IDS),
            "in_service": in_service,
            "decision_spread": round(relative_spread(deciding), 5),
            "decision_max": max(deciding, default=0),
            "spread": round(ec.wear.spread(), 5),
            "limit": 0.02,                                   # N-WEAR-02
            "trigger": config.WEAR_BALANCE_TRIGGER,
            "release": config.WEAR_BALANCE_RELEASE,
            "min_floors": config.WEAR_MIN_FLOORS,
            "detour": config.WEAR_DETOUR_LIMIT,
            "period_start": ec.wear.period_start.date().isoformat(),
            "period_end": ec.wear.period_end.date().isoformat(),
            "decisions": list(self.decisions),
        }

    # ------------------------------------------------------------------

    def _heard(self, kind: str, detail: str, cab_id: Optional[int]) -> None:
        if kind != "REQUEST_ASSIGNED":
            return
        system = self.system
        entry = next((e for e in reversed(system.recorder.entries)
                      if e.name == "set_assigned_cab_indicator" and e.args[2] is not None),
                     None)
        if entry is None:
            return
        floor, direction, chosen = entry.args
        dispatcher = system.dispatcher
        call = (floor, direction)
        # What the dispatcher saw: this call is not yet anyone's.
        assignments = {c: [h for h in calls if h != call]
                       for c, calls in dispatcher._assignments().items()}
        views = dispatcher._passenger_views()
        threshold = system.config.FULL_LOAD_THRESHOLD
        travelled = {c: n for c, n in system.ec.wear.distances().items()
                     if c in system.config.PASSENGER_CAB_IDS}
        srs = select_cab(floor, direction, views, threshold, assignments)
        tie = select_cab(floor, direction, views, threshold, assignments,
                         travelled=travelled)
        away = {v.cab_id: floor_distance(v.floor, floor) for v in views}

        def cab(c: int) -> str:
            return (f"elevator {c} ({away.get(c, '?')} floor{'' if away.get(c) == 1 else 's'} "
                    f"away, {travelled.get(c, 0)} travelled)")

        if chosen != tie:
            rule, text = "F-DSP-32", (f"Balancing: {cab(chosen)} instead of the nearest, "
                                      f"{cab(tie)}.")
        elif chosen != srs:
            rule, text = "F-DSP-31", (f"Tie broken by wear: {cab(chosen)} rather than "
                                      f"{cab(srs)}, which has travelled more.")
        else:
            rule, text = "F-DSP-04", f"Nearest: {cab(chosen)}."
        self.decisions.append({
            "t": round(system.now, 1),
            "call": f"{direction.value} at {floor_label(floor)}",
            "cab": chosen, "rule": rule, "text": text,
        })
        del self.decisions[:-KEEP]
