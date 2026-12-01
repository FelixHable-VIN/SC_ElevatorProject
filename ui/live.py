"""Live console: drive the whole EC from a browser, any floor, any cab.

    python3 -m ui.live                  # opens http://127.0.0.1:8765/
    python3 -m ui.live --port 9000 --no-browser
    py -m ui.live                       # Windows

The page is the replay viewer in live mode. Every landing button, every
floor button in every cab, cards, load, doorway, Emergency Stop, faults,
sensor signals, mode keys, the system key, staff reset, the fire alarm and
power events can be operated at any moment, and the building can start
empty or from the end of any scripted scenario.

How it keeps the two project rules
----------------------------------
* **No real clock** (rule 1). This module never reads the time. The
  browser decides how much simulated time passes ("advance 0.05 s") and
  the server only calls ``SimulationClock.advance``. Pausing the page
  pauses the building, and the same inputs at the same simulated times
  give the same building.
* **The controller never imports the UI** (rule 2, N-CON-08). The server
  drives the simulator's test-control interface (F-INT-12/13), exactly as
  the tests and scenarios do; the EC cannot tell the difference.

The server listens on 127.0.0.1 only, accepts a fixed list of inputs
(:data:`ACTIONS`) with checked arguments, and never evaluates anything
the page sends. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import traceback
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
from typing import Any, Callable, Dict, List, Optional

from ec.config import Config
from ec.signals import (
    Direction,
    FaultKind,
    OperatingMode,
    PowerEvent,
    SignalName,
)

from .build_replay import render_page
from .demo_system import STAFF_CARD, UNEVEN_WEAR, DemoSystem, credential_table, resident
from .passengers import Passengers
from .scenarios import BY_KEY, CREDENTIALS, RESIDENT_9, RESIDENT_12, RESIDENT_16, SCENARIOS
from .trace_export import export_entries, export_header, plain
from .wear_watch import WearWatch

DEFAULT_PORT = 8765

#: The building an empty session starts with.
START_FLOORS = {1: 1, 2: 5, 3: 12, 4: 20, 5: 0}

#: Largest simulated step one request may ask for (seconds).
MAX_STEP = 5.0

#: Passengers look around this often while time passes (seconds).
PASSENGER_STEP = 0.25

#: The key card simple-mode passengers carry: a resident of every floor.
ANY_FLOOR_CARD = "0A11F100"

#: Largest request body accepted (bytes).
MAX_BODY = 64 * 1024

#: Cards offered in the page's card menu. Anything else can be typed.
CARDS = [
    {"id": ANY_FLOOR_CARD, "label": "Resident · every floor"},
    {"id": RESIDENT_12, "label": "Resident · floors 7, 12"},
    {"id": RESIDENT_9, "label": "Resident · floor 9"},
    {"id": RESIDENT_16, "label": "Resident · floor 16"},
    {"id": STAFF_CARD, "label": "Staff card"},
    {"id": "DEADBEEF", "label": "Unknown card"},
]

_HEX = set("0123456789ABCDEFabcdef")


#: Credentials of an empty live building: the scenario cards plus one
#: card for every floor, carried by simple-mode passengers.
LIVE_CREDENTIALS = list(CREDENTIALS) + [resident(ANY_FLOOR_CARD, range(0, 25))]


class InputError(ValueError):
    """An action the page sent is unknown or has a bad argument."""


# ======================================================================
# argument checks — everything from the page is untrusted
# ======================================================================

def _int(value: Any, low: int, high: int, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise InputError(f"{what} must be an integer from {low} to {high}")
    return value


def _bool(value: Any, what: str) -> bool:
    if not isinstance(value, bool):
        raise InputError(f"{what} must be true or false")
    return value


def _enum(enum: type, value: Any, what: str, allowed: Optional[set] = None):
    try:
        member = enum(value)
    except ValueError:
        raise InputError(f"unknown {what}: {value!r}") from None
    if allowed is not None and member not in allowed:
        raise InputError(f"{what} {value!r} is not offered here")
    return member


def _card(value: Any) -> str:
    if not isinstance(value, str) or not 4 <= len(value) <= 20 or set(value) - _HEX:
        raise InputError("a card id is 4 to 20 hexadecimal digits")
    return value.upper()


# ======================================================================
# one building
# ======================================================================

#: Floors travelled per cab at the start of a live building (N-WEAR-01).
WEAR_PRESETS: Dict[str, Optional[Dict[int, int]]] = {"new": None, "uneven": UNEVEN_WEAR}


class LiveSession:
    """One running building. Every method is called with the lock held."""

    _ids = count(1)

    def __init__(self, scenario: Optional[str] = None, *, wear: str = "new",
                 balancing: bool = True) -> None:
        self.id = next(self._ids)
        if wear not in WEAR_PRESETS:
            raise InputError(f"wear must be one of {', '.join(WEAR_PRESETS)}")
        if scenario:
            chosen = BY_KEY.get(scenario)
            if chosen is None:
                raise InputError(f"unknown scenario {scenario!r}")
            self.system = chosen.build()
            self.header = export_header(
                self.system, "live", f"Live · after “{chosen.title}”", chosen.covers,
                "The scripted scenario has run to its end; the building is yours now.")
        else:
            config = Config.load({"STAFF_CREDENTIAL_LIST": (STAFF_CARD,),
                                  "WEAR_BALANCING_ENABLED": balancing})
            self.system = DemoSystem(START_FLOORS, LIVE_CREDENTIALS, config,
                                     wear=WEAR_PRESETS[wear])
            self.header = export_header(
                self.system, "live", "Live building", "",
                "A 25-floor tower with five elevators, yours to play with. Nothing here is real time.")
        self.wear_preset = "new" if scenario else wear
        self.config = self.system.config
        if scenario:
            # The scenario built its own table; give simple-mode passengers
            # their card there too, through the same authorized reload.
            self.system.sim.reload_credential_table(credential_table(LIVE_CREDENTIALS), STAFF_CARD)
        self.people = Passengers(self.system, ANY_FLOOR_CARD)
        self.wear = WearWatch(self.system)

    # --- reading ---------------------------------------------------------

    def full(self) -> Dict[str, Any]:
        trace = dict(self.header)
        trace["duration"] = round(self.system.now, 3)
        trace["entries"] = export_entries(self.system)
        return {"session": self.id, "trace": trace, "next": len(self.system.recorder.entries),
                "status": self.status(), "cards": CARDS, "scenarios": [
                    {"key": s.key, "title": s.title, "covers": s.covers} for s in SCENARIOS]}

    def since(self, start: int) -> Dict[str, Any]:
        entries = self.system.recorder.entries
        start = max(0, min(start, len(entries)))
        return {"session": self.id, "now": round(self.system.now, 3),
                "entries": export_entries(self.system, start), "next": len(entries),
                "status": self.status()}

    def status(self) -> Dict[str, Any]:
        """What the control panel needs that the trace does not carry."""
        ec, sim = self.system.ec, self.system.sim
        riders = self.people.riders()
        cabs = {}
        for cab_id in self.config.ALL_CAB_IDS:
            st = sim.status(cab_id)
            cab = ec.cabs[cab_id]
            cabs[str(cab_id)] = {
                "mode": cab.mode.value,
                "available": ec.monitor.is_available(cab_id),
                "recalling": cab.recalling,
                "floor": st.floor,
                "motion": st.motion.value,
                "door": st.door_state.value,
                "doorway": st.doorway.value,
                "load": round(st.load_kg, 1),
                "riders": riders.get(cab_id, 0),
                "fault": st.fault.value if st.fault else None,
                "estop": sim.cab(cab_id).emergency_stop,
                "invalid": [s.value for s, ok in sim.cab(cab_id).valid.items() if not ok],
            }
        return {
            "now": round(self.system.now, 3),
            "on": ec.on,
            "fire_alarm": ec.conditions.fire_alarm_active,
            "fire_override": ec.conditions.fire_override,
            "main_power": sim.main_power,
            "backup_power": sim.backup_power,
            "cabs": cabs,
            "people": self.people.as_list(),
            "wear": {**self.wear.status(), "preset": self.wear_preset},
        }

    # --- writing ---------------------------------------------------------

    def advance(self, seconds: Any) -> None:
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
            raise InputError("dt must be a number")
        if not 0 <= seconds <= MAX_STEP:
            raise InputError(f"dt must be between 0 and {MAX_STEP} s")
        left = float(seconds)
        while left > 1e-9:
            piece = min(PASSENGER_STEP, left)
            self.system.run(piece)
            self.people.step()
            left -= piece

    def apply(self, action: Dict[str, Any]) -> None:
        if not isinstance(action, dict):
            raise InputError("an action is an object")
        name = action.get("do")
        handler = ACTIONS.get(name) if isinstance(name, str) else None
        if handler is None:
            raise InputError(f"unknown action {name!r}")
        handler(self, action)

    # --- helpers for ACTIONS --------------------------------------------

    def cab_id(self, action: Dict[str, Any]) -> int:
        ids = self.config.ALL_CAB_IDS
        return _int(action.get("cab"), min(ids), max(ids), "cab")

    def floor(self, action: Dict[str, Any]) -> int:
        floors = self.config.ALL_FLOORS
        return _int(action.get("floor"), min(floors), max(floors), "floor")


def _hall(s: LiveSession, a: Dict[str, Any]) -> None:
    floor = s.floor(a)
    direction = _enum(Direction, a.get("dir"), "direction", {Direction.UP, Direction.DOWN})
    top = max(s.config.ALL_FLOORS)
    if (direction is Direction.UP and floor == top) or (direction is Direction.DOWN and floor == 0):
        raise InputError("there is no such landing button")
    if _bool(a.get("pressed", True), "pressed"):
        s.system.sim.press_elevator_button(floor, direction)
    else:
        s.system.sim.release_elevator_button(floor, direction)


def _floor_button(s: LiveSession, a: Dict[str, Any]) -> None:
    cab, floor = s.cab_id(a), s.floor(a)
    if _bool(a.get("pressed", True), "pressed"):
        s.system.sim.press_floor_button(cab, floor)
    else:
        s.system.sim.release_floor_button(cab, floor)


def _held(method: str) -> Callable[[LiveSession, Dict[str, Any]], None]:
    def handler(s: LiveSession, a: Dict[str, Any]) -> None:
        getattr(s.system.sim, method)(s.cab_id(a), _bool(a.get("pressed", True), "pressed"))
    return handler


def _card_action(s: LiveSession, a: Dict[str, Any]) -> None:
    s.system.sim.present_card(s.cab_id(a), _card(a.get("card")))


def _load(s: LiveSession, a: Dict[str, Any]) -> None:
    kg = a.get("kg")
    if isinstance(kg, bool) or not isinstance(kg, (int, float)) or not 0 <= kg <= 3000:
        raise InputError("load must be from 0 to 3000 kg")
    s.system.sim.set_load(s.cab_id(a), float(kg))


def _doorway(s: LiveSession, a: Dict[str, Any]) -> None:
    s.system.sim.set_doorway(s.cab_id(a), _bool(a.get("obstructed"), "obstructed"))


def _estop(s: LiveSession, a: Dict[str, Any]) -> None:
    s.system.sim.set_emergency_stop(s.cab_id(a), _bool(a.get("active"), "active"))


#: Faults the page offers. PROTOCOL_VIOLATION is the simulator's report
#: of an illegal EC command; injecting it by hand would mean nothing.
OFFERED_FAULTS = {FaultKind.EQUIPMENT_FAULT, FaultKind.DOOR_FAULT,
                  FaultKind.STOPPING_FAULT, FaultKind.OVERRUN, FaultKind.EMERGENCY_STOP}


def _ride(s: LiveSession, a: Dict[str, Any]) -> None:
    floors = s.config.ALL_FLOORS
    origin = _int(a.get("from"), min(floors), max(floors), "from")
    destination = _int(a.get("to"), min(floors), max(floors), "to")
    if origin == destination:
        raise InputError("pick two different floors")
    if sum(p.state != "done" for p in s.people.people) >= 20:
        raise InputError("twenty people are already on their way; wait a little")
    s.people.add(origin, destination, _bool(a.get("card", True), "card"))


def _move(s: LiveSession, a: Dict[str, Any]) -> None:
    """Furniture in the goods elevator (UC-04): HOLD, pickup, destination."""
    floors = s.config.ALL_FLOORS
    origin = _int(a.get("from"), min(floors), max(floors), "from")
    destination = _int(a.get("to"), min(floors), max(floors), "to")
    if origin == destination:
        raise InputError("pick two different floors")
    if s.people.moving_furniture():
        raise InputError("the goods elevator is already moving furniture; wait for it")
    s.people.add_move(origin, destination)


def _fix(s: LiveSession, a: Dict[str, Any]) -> None:
    """Repair everything at one cab, then the staff reset it needs.

    The reset follows half a simulated second later, after the next
    status report, because the EC clears a latch only once its cause is
    gone (F-FLT-06).
    """
    cab = s.cab_id(a)
    sim = s.system.sim
    sim.clear_fault(cab)
    if sim.cab(cab).emergency_stop:
        sim.set_emergency_stop(cab, False)
    if sim.status(cab).doorway.value != "CLEAR":
        sim.set_doorway(cab, False)
    for signal, valid in list(sim.cab(cab).valid.items()):
        if not valid:
            sim.set_signal_valid(cab, signal, True)
    s.system.clock.at(0.5, lambda: sim.staff_reset(cab, STAFF_CARD), label="live-fix-reset")

    def key_back() -> None:                 # a key left in HOLD or SERVICE
        if s.system.cabs[cab].mode is not OperatingMode.AUTO:
            sim.turn_mode_key(cab, OperatingMode.AUTO)
    s.system.clock.at(1.0, key_back, label="live-fix-key")


def _fire_over(s: LiveSession, a: Dict[str, Any]) -> None:
    """The alarm clears, then staff reset the building (F-FIR-08)."""
    sim = s.system.sim
    if sim.fire_alarm_active:
        sim.set_fire_alarm(False)
    s.system.clock.at(0.5, lambda: sim.staff_reset(None, STAFF_CARD), label="live-fire-reset")


def _fault(s: LiveSession, a: Dict[str, Any]) -> None:
    kind = _enum(FaultKind, a.get("kind"), "fault", OFFERED_FAULTS)
    s.system.sim.inject_fault(s.cab_id(a), kind, "injected from the live console")


def _repair(s: LiveSession, a: Dict[str, Any]) -> None:
    s.system.sim.clear_fault(s.cab_id(a))


def _signal(s: LiveSession, a: Dict[str, Any]) -> None:
    signal = _enum(SignalName, a.get("signal"), "signal")
    s.system.sim.set_signal_valid(s.cab_id(a), signal, _bool(a.get("valid"), "valid"))


def _mode(s: LiveSession, a: Dict[str, Any]) -> None:
    s.system.sim.turn_mode_key(s.cab_id(a), _enum(OperatingMode, a.get("mode"), "mode"))


def _reset(s: LiveSession, a: Dict[str, Any]) -> None:
    cab = None if a.get("cab") is None else s.cab_id(a)
    s.system.sim.staff_reset(cab, _card(a.get("card", STAFF_CARD)))


def _power_key(s: LiveSession, a: Dict[str, Any]) -> None:
    s.system.sim.turn_power_key(_bool(a.get("on"), "on"))


def _fire(s: LiveSession, a: Dict[str, Any]) -> None:
    s.system.sim.set_fire_alarm(_bool(a.get("active"), "active"))


def _power(s: LiveSession, a: Dict[str, Any]) -> None:
    s.system.sim.send_power_event(_enum(PowerEvent, a.get("event"), "power event"))


#: Every input the page may send: the simulator's test-control interface.
ACTIONS: Dict[str, Callable[[LiveSession, Dict[str, Any]], None]] = {
    "ride": _ride,
    "move": _move,
    "fix": _fix,
    "fire_over": _fire_over,
    "hall": _hall,
    "floor": _floor_button,
    "open": _held("press_open_door"),
    "close": _held("press_close_door"),
    "alarm": _held("press_alarm"),
    "card": _card_action,
    "load": _load,
    "doorway": _doorway,
    "estop": _estop,
    "fault": _fault,
    "repair": _repair,
    "signal": _signal,
    "mode": _mode,
    "reset": _reset,
    "power_key": _power_key,
    "fire": _fire,
    "power": _power,
}


# ======================================================================
# the console: one session at a time, behind a lock
# ======================================================================

class Console:
    """The JSON API, independent of HTTP so the tests can call it directly."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.session = LiveSession()

    def reset(self, body: Dict[str, Any]) -> Dict[str, Any]:
        scenario = body.get("scenario")
        if scenario is not None and not isinstance(scenario, str):
            raise InputError("scenario must be a key")
        wear = body.get("wear", "new")
        if not isinstance(wear, str):
            raise InputError("wear must be a preset name")
        balancing = _bool(body.get("balancing", True), "balancing")
        with self.lock:
            self.session = LiveSession(scenario or None, wear=wear, balancing=balancing)
            return self.session.full()

    def state(self) -> Dict[str, Any]:
        with self.lock:
            return self.session.full()

    def step(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """Apply the page's queued inputs in order, then advance ``dt``.

        A stale page (another tab reset the building) gets the full trace
        again instead of entries that would not fit its picture.
        """
        actions = body.get("actions", [])
        if not isinstance(actions, list) or len(actions) > 50:
            raise InputError("actions must be a list of at most 50")
        with self.lock:
            session = self.session
            if body.get("session") != session.id:
                return {"stale": True, **session.full()}
            errors: List[str] = []
            for action in actions:
                try:
                    session.apply(action)
                except InputError as error:
                    errors.append(str(error))
            session.advance(body.get("dt", 0))
            start = body.get("since", 0)
            if isinstance(start, bool) or not isinstance(start, int):
                raise InputError("since must be an integer")
            reply = session.since(start)
            reply["errors"] = errors
            return reply


# ======================================================================
# HTTP
# ======================================================================

def make_handler(console: Console, page: str) -> type:
    page_bytes = page.encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        server_version = "EC-live/1"

        def log_message(self, format: str, *args: Any) -> None:   # quiet
            pass

        def _host_ok(self) -> bool:
            """Only answer pages served from this machine (DNS rebinding)."""
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
            return host in ("127.0.0.1", "localhost", "::1")

        def _send(self, status: int, body: bytes, kind: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, data: Dict[str, Any]) -> None:
            self._send(status, json.dumps(plain(data), separators=(",", ":")).encode(),
                       "application/json")

        def do_GET(self) -> None:
            if not self._host_ok():
                return self._send(HTTPStatus.FORBIDDEN, b"forbidden", "text/plain")
            if self.path in ("/", "/index.html"):
                return self._send(HTTPStatus.OK, page_bytes, "text/html; charset=utf-8")
            if self.path == "/api/state":
                return self._json(HTTPStatus.OK, console.state())
            self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain")

        def do_POST(self) -> None:
            if not self._host_ok():
                return self._send(HTTPStatus.FORBIDDEN, b"forbidden", "text/plain")
            routes = {"/api/step": console.step, "/api/reset": console.reset}
            route = routes.get(self.path)
            if route is None:
                return self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain")
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if not 0 <= length <= MAX_BODY:
                    raise InputError("request too large")
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise InputError("the body is a JSON object")
                self._json(HTTPStatus.OK, route(body))
            except (InputError, ValueError) as error:
                self._json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
            except Exception as error:      # a bug: say so instead of hanging up
                traceback.print_exc()
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {
                    "error": f"{type(error).__name__} inside the controller or the "
                             f"console. Details are in the terminal; press "
                             f"“Start over” and please report what you did.",
                    "internal": True})

    return Handler


def serve(port: int = DEFAULT_PORT, open_browser: bool = True) -> None:
    console = Console()
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(console, render_page([], live=True)))
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"Live console at {url}  (Ctrl+C to stop)")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        server.server_close()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--no-browser", action="store_true", help="do not open a browser")
    args = parser.parse_args(argv)
    try:
        serve(args.port, not args.no_browser)
    except OSError as error:
        print(f"cannot listen on 127.0.0.1:{args.port}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
