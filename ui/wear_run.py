"""Long simulated run: floors travelled per cab and their spread (N-WEAR-02/03).

The wear limits are monthly and six-monthly, far too long for the unit
test suite. This script runs the whole EC with random passengers for as
many simulated days as asked and prints the evidence: floors per
passenger cab, the relative spread, waiting times, and every month-end
and reset record the wear meter wrote to the event log.

    python3 -m ui.wear_run                    # 2 days, residential traffic
    python3 -m ui.wear_run --days 31          # one month (about 25 min)
    python3 -m ui.wear_run --profile normal   # Table 3.7 normal profile
    python3 -m ui.wear_run --off              # SRS rule only, for comparison

Traffic is seeded, so a run gives the same numbers every time.
"""

from __future__ import annotations

import argparse
import random
import statistics
from typing import List, Tuple

from ec.config import Config
from ec.wear import relative_spread

from .demo_system import STAFF_CARD, DemoSystem
from .live import ANY_FLOOR_CARD, LIVE_CREDENTIALS, START_FLOORS, PASSENGER_STEP
from .passengers import Passengers


def trip(rng: random.Random, profile: str) -> Tuple[int, int]:
    """One passenger's origin and destination."""
    if profile == "normal":                      # Table 3.7: random floors
        origin, destination = rng.sample(range(0, 25), 2)
        return origin, destination
    roll = rng.random()                          # residential: via the lobby
    if roll < 0.45:
        return 1, rng.randint(2, 24)
    if roll < 0.90:
        return rng.randint(2, 24), 1
    origin, destination = rng.sample(range(0, 25), 2)
    return origin, destination


def run(days: float, profile: str, per_hour: float, seed: int, balancing: bool) -> None:
    rng = random.Random(seed)
    config = Config.load({"STAFF_CREDENTIAL_LIST": (STAFF_CARD,),
                          "WEAR_BALANCING_ENABLED": balancing})
    system = DemoSystem(START_FLOORS, LIVE_CREDENTIALS, config)
    people = Passengers(system, ANY_FLOOR_CARD)
    passenger_cabs = system.config.PASSENGER_CAB_IDS

    waits: List[float] = []
    gave_up = 0
    seen = set()
    end = system.now + days * 86400
    next_arrival = system.now + rng.expovariate(per_hour / 3600)
    next_report = system.now + 86400
    while system.now < end:
        system.run(PASSENGER_STEP)
        people.step()
        while system.now >= next_arrival:
            people.add(*trip(rng, profile))
            next_arrival += rng.expovariate(per_hour / 3600)
        for p in people.people:
            if p.id in seen:
                continue
            if p.state in ("boarding", "riding") or (p.state == "done" and p.boarded_at):
                seen.add(p.id)
                waits.append(p.boarded_at - p.since)
            elif p.state == "done":
                seen.add(p.id)
                gave_up += 1
        people.people = [p for p in people.people if p.done_at is None]
        system.recorder.entries.clear()          # keeps memory flat
        if system.now >= next_report:
            next_report += 86400
            floors = system.ec.wear.distances()
            spread = relative_spread(floors[c] for c in passenger_cabs)
            print(f"day {round(system.now / 86400):>3}: "
                  + "  ".join(f"cab {c} {floors[c]:>7}" for c in passenger_cabs)
                  + f"   spread {spread:6.2%}", flush=True)

    floors = system.ec.wear.distances()
    print()
    print(f"profile {profile}, {per_hour:g} calls/h, seed {seed}, "
          f"wear balancing {'on' if balancing else 'off'}, {days:g} days")
    print("floors travelled: "
          + ", ".join(f"cab {c} {floors[c]}" for c in passenger_cabs)
          + f"; goods cab {floors[system.config.GOODS_CAB_ID]}")
    print(f"spread (max - min) / max: {system.ec.wear.spread():.2%}")
    if waits:
        ordered = sorted(waits)
        p95 = ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))]
        print(f"passengers boarded {len(waits)}, gave up {gave_up}; wait average "
              f"{statistics.fmean(waits):.1f} s, 95th percentile {p95:.0f} s")
    log = system.ec.log
    switches = len(log.find("WEAR_BALANCING_ON")) + len(log.find("WEAR_BALANCING_OFF"))
    print(f"balancing mode switched {switches} times")
    for record in log.find("WEAR_MONTH_END") + log.find("WEAR_COUNTERS_RESET"):
        print(f"{record.stamp}  {record.kind}  {record.detail}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=float, default=2.0)
    parser.add_argument("--profile", choices=("residential", "normal"),
                        default="residential")
    parser.add_argument("--per-hour", type=float, default=None,
                        help="calls per hour (default 120; 180 for normal, Table 3.7)")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--off", action="store_true",
                        help="disable wear balancing (SRS rule F-DSP-04 to F-DSP-06 only)")
    args = parser.parse_args()
    per_hour = args.per_hour or (180.0 if args.profile == "normal" else 120.0)
    run(args.days, args.profile, per_hour, args.seed, not args.off)


if __name__ == "__main__":
    main()
