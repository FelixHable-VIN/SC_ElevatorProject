"""Record every demo scenario and write the replay viewer.

    python3 -m ui.build_replay                 # all scenarios -> ui/out/replay.html
    python3 -m ui.build_replay journey         # one scenario
    python3 -m ui.build_replay --json out.json # also write the raw trace

The output is one self-contained HTML file: the viewer from
``ui/replay_template.html`` with the traces embedded, so it opens by
double-click with no server and no network. Same scenarios, same file,
every time: the clock is simulated (rule 1), so builds are reproducible.
"""

from __future__ import annotations

import argparse
import pathlib
import sys
from typing import List, Optional

from .scenarios import BY_KEY, SCENARIOS
from .trace_export import export, to_json

HERE = pathlib.Path(__file__).resolve().parent
TEMPLATE = HERE / "replay_template.html"
DEFAULT_OUT = HERE / "out" / "replay.html"
PLACEHOLDER = "/*__TRACES__*/[]"
LIVE_PLACEHOLDER = "/*__LIVE__*/false"


def build(keys: Optional[List[str]] = None) -> List[dict]:
    """Run the chosen scenarios (all by default) and export their traces."""
    chosen = [BY_KEY[k] for k in keys] if keys else SCENARIOS
    return [export(scenario.build(), scenario) for scenario in chosen]


def render_page(traces: List[dict], live: bool = False) -> str:
    """The viewer page with ``traces`` embedded; ``live`` for ``ui.live``."""
    template = TEMPLATE.read_text(encoding="utf-8")
    for marker in (PLACEHOLDER, LIVE_PLACEHOLDER):
        if marker not in template:
            raise RuntimeError(f"{TEMPLATE.name} has lost its {marker} placeholder")
    page = template.replace(LIVE_PLACEHOLDER, "true" if live else "false")
    return page.replace(PLACEHOLDER, to_json(traces))


def render(traces: List[dict]) -> str:
    """The self-contained replay page."""
    return render_page(traces, live=False)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("scenarios", nargs="*",
                        help=f"scenario keys: {', '.join(BY_KEY)} (default: all)")
    parser.add_argument("-o", "--out", type=pathlib.Path, default=DEFAULT_OUT)
    parser.add_argument("--json", type=pathlib.Path, help="also write the traces as JSON")
    args = parser.parse_args(argv)
    unknown = [k for k in args.scenarios if k not in BY_KEY]
    if unknown:
        parser.error(f"unknown scenario(s): {', '.join(unknown)}")

    traces = build(args.scenarios or None)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(render(traces), encoding="utf-8")
    if args.json:
        args.json.write_text(to_json(traces), encoding="utf-8")
    for trace in traces:
        print(f"{trace['key']:<10} {trace['duration']:6.1f} s  {len(trace['entries']):5d} entries")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
