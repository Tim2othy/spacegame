import random

import pytest
from pygame.math import Vector2 as Vec2

from crew import AIRLOCK_TIME, CrewState, CrewSystem
from ship import PlayerConfig, ThrustState
from universe import Universe

DT = 0.01


@pytest.fixture(autouse=True)
def _seed() -> None:
    random.seed(7)


def run_crew(crew: CrewSystem, seconds: float, accel: float = 0.0, spin: float = 0.0) -> list:
    thrown = []
    for _ in range(round(seconds / DT)):
        thrown += crew.update(DT, accel, spin, jolted=False)
    return thrown


def test_airlock_cycles_one_at_a_time() -> None:
    crew = CrewSystem(4)
    crew.toggle_eva()
    run_crew(crew, AIRLOCK_TIME + 0.1)
    assert crew.count(CrewState.EVA) == 1
    run_crew(crew, 2 * AIRLOCK_TIME)
    assert crew.count(CrewState.EVA) == 3
    assert crew.inside == 1, "One crew member stays at the controls"


def test_bringing_everyone_in_takes_time() -> None:
    """Recalling three crew takes 3 airlock cycles: the dilemma of 'dodge now or bring them in first'."""
    crew = CrewSystem(4)
    crew.toggle_eva()
    run_crew(crew, 4 * AIRLOCK_TIME)
    crew.recall()
    run_crew(crew, 2 * AIRLOCK_TIME + 0.1)
    assert not crew.everyone_inside
    run_crew(crew, AIRLOCK_TIME)
    assert crew.everyone_inside


def test_coasting_keeps_crew_on_hull() -> None:
    crew = CrewSystem(3)
    crew.toggle_eva()
    run_crew(crew, 3 * AIRLOCK_TIME)
    assert run_crew(crew, 30, accel=0) == []


def test_hard_burn_throws_crew_off() -> None:
    crew = CrewSystem(3)
    crew.toggle_eva()
    run_crew(crew, 3 * AIRLOCK_TIME)
    thrown = run_crew(crew, 3, accel=250)
    assert thrown, "A full burn with crew on the hull should throw someone off"
    assert all(m.state == CrewState.ADRIFT for m in thrown)
    assert not crew.eva_ordered, "Crew overboard recalls everyone else"


def test_short_tap_is_survivable() -> None:
    crew = CrewSystem(3)
    crew.toggle_eva()
    run_crew(crew, 3 * AIRLOCK_TIME)
    assert run_crew(crew, 0.15, accel=250) == []


def test_repair_only_when_engine_off() -> None:
    universe = Universe(None, 100)
    ship = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0)))
    ship.health = 50
    ship.max_repair_health = 80
    ship.thrust_state = ThrustState.FORWARD
    for _ in range(300):
        universe.step(DT)
    assert ship.health == 50
    ship.thrust_state = ThrustState.NONE
    for _ in range(500):
        universe.step(DT)
    assert ship.health > 50


def test_eva_repairs_faster_and_restores_structure() -> None:
    def repaired(eva: bool) -> tuple[float, float]:  # noqa: FBT001
        universe = Universe(None, 100)
        ship = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0)))
        ship.health, ship.max_repair_health = 40, 60
        if eva:
            ship.crew.toggle_eva()
        for _ in range(2000):
            universe.step(DT)
        return ship.health, ship.max_repair_health

    inside_health, inside_limit = repaired(eva=False)
    eva_health, eva_limit = repaired(eva=True)
    assert eva_health > inside_health
    assert inside_limit == 60, "Crew inside can't fix structural damage"
    assert eva_limit > 60


def test_thrown_crew_can_be_rescued() -> None:
    universe = Universe(None, 100)
    ship = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0)))
    ship.crew.toggle_eva()
    for _ in range(round(2 * AIRLOCK_TIME / DT)):
        universe.step(DT)
    assert ship.crew.outside > 0
    ship.thrust_state = ThrustState.FORWARD
    while not universe.floating_crew:
        universe.step(DT)
    ship.thrust_state = ThrustState.NONE
    floating = universe.floating_crew[0]
    assert floating.member.state == CrewState.ADRIFT

    # Fly back: put the ship right next to them, at their velocity.
    ship._snap_to(floating, Vec2(15, 0), Vec2(0, 0))
    for _ in range(300):
        universe.step(DT)
    assert floating not in universe.floating_crew
    assert floating.member.state != CrewState.ADRIFT


def test_adrift_crew_run_out_of_air() -> None:
    universe = Universe(None, 100)
    ship = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0)))
    ship.crew.toggle_eva()
    for _ in range(round(2 * AIRLOCK_TIME / DT)):
        universe.step(DT)
    ship.thrust_state = ThrustState.FORWARD
    while not universe.floating_crew:
        universe.step(DT)
    member = universe.floating_crew[0].member
    universe.floating_crew[0].life_support = 0.05
    for _ in range(100):
        universe.step(DT)
    assert member.state == CrewState.DEAD
