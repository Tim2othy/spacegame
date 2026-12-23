import random

import pytest
from pygame.math import Vector2 as Vec2

from missions import Career, Contract, ContractKind, ContractState, Pickup, PickupKind
from ship import PlayerConfig, ThrustState
from stations import Station, TugState
from universe import Universe

DT = 1 / 120


@pytest.fixture(autouse=True)
def _seed() -> None:
    random.seed(11)


def make_universe() -> tuple[Universe, Station, Station]:
    universe = Universe(300, 1000)
    home = universe.add_station(Station(universe.star, orbit_radius=20_000, phase=0, name="Home", is_home=True))
    away = universe.add_station(Station(universe.star, orbit_radius=40_000, phase=90, name="Away"))
    return universe, home, away


def run_until(universe: Universe, condition, seconds: float) -> bool:  # noqa: ANN001
    for _ in range(round(seconds / DT)):
        universe.step(DT)
        if condition():
            return True
    return False


def test_docking_refuels_and_repairs() -> None:
    universe, home, _ = make_universe()
    ship = universe.add_player(PlayerConfig(relative_pos=Vec2(home.radius + 30, 0)), relative_to=home)
    ship.fuel, ship.health, ship.max_repair_health = 10, 30, 50
    assert run_until(universe, lambda: ship.docked_to is home, 1)
    run_until(universe, lambda: False, 5)
    assert ship.fuel == ship.max_fuel
    assert ship.health > 80
    assert ship.max_repair_health > 50, "Stations also fix structural damage"


def test_fast_ships_cannot_dock() -> None:
    universe, home, _ = make_universe()
    ship = universe.add_player(
        PlayerConfig(relative_pos=Vec2(home.radius + 60, -400), relative_vel=Vec2(0, 300)), relative_to=home
    )
    run_until(universe, lambda: False, 3)
    assert ship.docked_to is None


def test_docked_ship_moves_with_station() -> None:
    universe, home, _ = make_universe()
    ship = universe.add_player(PlayerConfig(relative_pos=Vec2(home.radius + 30, 0)), relative_to=home)
    run_until(universe, lambda: False, 20)
    assert ship.docked_to is home
    assert ship.vel_relative_to(home).length() < 1e-6
    assert ship.distance_to(home) < home.radius + 40


@pytest.mark.parametrize("speed", [600.0, 2500.0])
def test_tug_catches_refuels_and_tows(speed: float) -> None:
    """The friendly-home case: burn out, coast, get caught at any speed, refuelled, and towed home."""
    universe, home, _ = make_universe()
    ship = universe.add_player(
        PlayerConfig(relative_pos=Vec2(0, 3000), relative_vel=Vec2(speed, 0)), relative_to=home
    )
    ship.fuel = 0
    universe.request_tug(ship)
    tug = universe.tug_for(ship)
    assert tug is not None

    assert run_until(universe, lambda: tug.state == TugState.SERVICING, 120), "The tug should catch up"
    assert ship.vel_relative_to(tug).length() < 1e-6, "Attached: the tug matched our velocity"
    assert run_until(universe, lambda: tug.transfer_done, 30)
    assert ship.fuel > 1000

    universe.request_tug(ship)  # Hail again: tow
    universe.step(DT)
    assert tug.state == TugState.TOWING
    assert run_until(universe, lambda: ship.docked_to is home, 240), "The tug should bring us home"


def test_thrusting_releases_tug() -> None:
    universe, home, _ = make_universe()
    ship = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 2000)), relative_to=home)
    ship.fuel = 0
    universe.request_tug(ship)
    tug = universe.tug_for(ship)
    assert tug is not None
    assert run_until(universe, lambda: tug.state == TugState.SERVICING, 60)
    ship.fuel = 100
    ship.thrust_state = ThrustState.FORWARD
    assert run_until(universe, lambda: tug.state == TugState.RETURNING, 1)


def test_courier_contract_pays_on_delivery() -> None:
    universe, home, away = make_universe()
    ship = universe.add_player(PlayerConfig(relative_pos=Vec2(away.radius + 30, 0)), relative_to=away)
    career = Career(ship, credits_=0)
    ship.career = career
    contract = Contract(ContractKind.COURIER, home, "Courier", reward=100, bonus=50, bonus_time=60, destination=away)
    career.accept(contract)
    assert run_until(universe, lambda: ship.docked_to is away, 2)
    assert contract.state == ContractState.COMPLETE
    assert career.credits == 150, "Delivered within the bonus time"


def test_courier_wrong_station_does_not_count() -> None:
    _, home, away = make_universe()
    universe = Universe(None, 100)
    ship = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0)))
    career = Career(ship, credits_=0)
    career.accept(Contract(ContractKind.COURIER, home, "Courier", reward=100, destination=away))
    assert career.on_docked(home) == []
    assert career.contract is not None


def test_salvage_needs_matched_velocity() -> None:
    universe, home, _ = make_universe()
    ship = universe.add_player(PlayerConfig(relative_pos=Vec2(5000, 0)), relative_to=home)
    career = Career(ship, credits_=0)
    ship.career = career
    crate = universe.add_pickup(Pickup(ship, Vec2(20, 0), Vec2(200, 0), PickupKind.CARGO, "Cargo"))
    contract = Contract(ContractKind.SALVAGE, home, "Salvage", reward=80, pickup=crate)
    career.accept(contract)
    career.update(DT)
    assert not contract.cargo_aboard, "Too fast to grab"
    crate._snap_to(ship, Vec2(20, 0), Vec2(5, 0))
    career.update(DT)
    assert contract.cargo_aboard


def test_shop_upgrades() -> None:
    universe = Universe(None, 100)
    ship = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0)))
    career = Career(ship, credits_=1000)
    tank, accel = ship.max_fuel, ship.max_acceleration()
    career.buy(0)
    career.buy(1)
    assert ship.max_fuel == tank + 1000
    assert ship.max_acceleration() == pytest.approx(accel * 1.15)
    assert career.credits < 1000
    assert "Not enough" in Career(ship, credits_=0).buy(0)
