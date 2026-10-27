"""Printed example of the Stage 1 harness.

Runs a short scenario against the simulator with no controller attached,
and prints the resulting trace. This is what a controller will later have
to produce on its own.

    python3 demo.py
"""

from ec import Config, EquipmentSimulator, Recorder, SimulationClock
from ec.equipment import EquipmentObserver
from ec.signals import Direction, FaultKind


def main() -> None:
    clock = SimulationClock()
    recorder = Recorder(clock)
    simulator = EquipmentSimulator(clock, Config(), heartbeat=False)
    simulator.set_observer(recorder.wrap_observer(EquipmentObserver()))
    equipment = recorder.wrap_equipment(simulator)

    print("Scenario: cab 1 travels from B1 to floor 3, stops, opens, closes.\n")

    # A passenger presses UP at floor 3 (no controller listens yet).
    simulator.press_elevator_button(3, Direction.UP)

    equipment.move_up(1)
    clock.advance(5.2)          # slowdown point of floor 3 is at 5.2 s
    equipment.slow_down(1)
    clock.advance(10.0)         # arrival, levelling, stopped in door zone

    equipment.open_doors(1)
    clock.advance(2.0)
    clock.advance(Config().PERIOD_TIME)
    equipment.close_doors(1)
    clock.advance(3.0)

    print(recorder.dump())

    status = simulator.status(1)
    print(
        f"\nFinal state of cab 1 at t={clock.now:.1f}s: "
        f"floor={status.floor}, motion={status.motion.value}, "
        f"doors={status.door_state.value}, door_zone={status.in_door_zone}"
    )

    print("\nSame scenario, but with a fault injected mid-travel:\n")
    clock2 = SimulationClock()
    recorder2 = Recorder(clock2)
    sim2 = EquipmentSimulator(clock2, Config(), heartbeat=False)
    sim2.set_observer(recorder2.wrap_observer(EquipmentObserver()))
    eq2 = recorder2.wrap_equipment(sim2)

    eq2.move_up(2)
    clock2.advance(3.0)
    sim2.inject_fault(2, FaultKind.EQUIPMENT_FAULT, "drive temperature")
    eq2.move_up(2)              # the equipment must refuse this
    clock2.advance(5.0)

    print(recorder2.dump())
    s2 = sim2.status(2)
    print(
        f"\nFinal state of cab 2: floor={s2.floor}, "
        f"in_door_zone={s2.in_door_zone}, fault={s2.fault.value}"
    )


if __name__ == "__main__":
    main()
