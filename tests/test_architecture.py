"""Architecture rules, enforced as tests.

CONTRIBUTING.md names two rules that are easy to break by accident and
expensive to repair later. A convention nobody checks is a convention
nobody keeps, so both are checked here and fail the build when broken.

Rule 1 (no real clock) is also checked inside ``tests/test_safety.py``
for the safety module. This file checks it for every module at once.
"""

import pathlib
import re
import unittest

EC = pathlib.Path(__file__).resolve().parent.parent / "ec"

#: Modules that are part of the EC. Everything else under ``ec/`` is
#: either the simulation substrate, the boundary itself, the simulator
#: or a debugging tool.
CONTROLLER_MODULES = (
    "access.py",
    "cab.py",
    "conditions.py",
    "controller.py",
    "dispatcher.py",
    "doors.py",
    "eventlog.py",
    "safety.py",
    "wear.py",
)

#: Real-clock calls. Permitted only in ``clock.py``, which is the one
#: place allowed to know what time it is.
REAL_CLOCK = (
    "time.time(",
    "time.monotonic(",
    "time.perf_counter(",
    "time.sleep(",
    "datetime.now(",
    "datetime.utcnow(",
    "date.today(",
)

CLOCK_EXEMPT = {"clock.py"}


def _source(path):
    """File contents with comment-only lines and docstring bodies kept.

    Keeping them is deliberate: a rule written in a comment but broken in
    code should still fail, and a mention of ``time.sleep()`` inside a
    docstring is rare enough to spell differently when it occurs.
    """
    return path.read_text(encoding="utf-8")


def _code_lines(path):
    """Lines that are not comments, so prose about a rule does not trip it."""
    for number, line in enumerate(_source(path).splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        yield number, line


class TestNoRealClock(unittest.TestCase):
    """Rule 1: no real clock anywhere outside ``ec/clock.py``.

    A 60-minute run (Table 3.7) must finish in milliseconds and give the
    same answer every time. One real-clock call anywhere breaks both.
    """

    def test_no_real_clock_outside_clock_module(self):
        offences = []
        for path in sorted(EC.glob("*.py")):
            if path.name in CLOCK_EXEMPT:
                continue
            for number, line in _code_lines(path):
                for call in REAL_CLOCK:
                    if call in line:
                        offences.append(f"{path.name}:{number}: {call}")
        self.assertEqual(
            offences, [],
            "Real-clock calls found outside ec/clock.py. Use the "
            "SimulationClock instead:\n  " + "\n  ".join(offences),
        )

    def test_the_clock_module_is_the_only_exemption(self):
        self.assertEqual(CLOCK_EXEMPT, {"clock.py"})


class TestControllerDoesNotImportSimulator(unittest.TestCase):
    """Rule 2: the EC depends on the boundary, never on an implementation.

    ``ElevatorEquipment`` and ``EquipmentObserver`` are the only contract.
    A controller module that imports the simulator cannot be run against
    a user interface or real hardware (N-CON-08).
    """

    IMPORTS_SIMULATOR = re.compile(
        r"^\s*(from\s+\.?simulator\s+import|import\s+.*\bsimulator\b)"
    )

    def test_no_controller_module_imports_the_simulator(self):
        offences = []
        for name in CONTROLLER_MODULES:
            path = EC / name
            if not path.exists():
                continue                      # not written yet
            for number, line in _code_lines(path):
                if self.IMPORTS_SIMULATOR.match(line):
                    offences.append(f"{name}:{number}: {line.strip()}")
        self.assertEqual(
            offences, [],
            "A controller module imports the simulator. Depend on "
            "ec/equipment.py instead:\n  " + "\n  ".join(offences),
        )

    def test_every_controller_module_that_exists_uses_the_boundary(self):
        """A controller module that commands equipment imports the contract."""
        missing = []
        for name in CONTROLLER_MODULES:
            path = EC / name
            if not path.exists():
                continue
            text = _source(path)
            if "ElevatorEquipment" in text or "EquipmentObserver" in text:
                self.assertIn(
                    "from .equipment import", text,
                    f"{name} names a boundary class without importing it",
                )
            elif "equipment" in text:
                missing.append(name)
        self.assertEqual(missing, [], f"unclear equipment use in {missing}")


class TestTestLayout(unittest.TestCase):
    """Tests live under ``tests/``; a stray copy under ``ec/`` never runs."""

    def test_no_test_modules_under_ec(self):
        strays = sorted(p.name for p in EC.glob("test_*.py"))
        self.assertEqual(
            strays, [],
            "Test modules under ec/ are not collected by "
            "'unittest discover -s tests' and will silently drift: "
            + ", ".join(strays),
        )


if __name__ == "__main__":
    unittest.main()
