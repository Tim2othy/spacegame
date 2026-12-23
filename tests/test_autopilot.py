import math

import pytest
from pygame.math import Vector2 as Vec2

from autopilot import intercept_time, lead_point, match_velocity_acceleration, rendezvous_acceleration, steer
from physics import PosVel
from ship import Ship, ShipConfig, ThrustState

ORIGIN = PosVel._new_origin_and_only_use_this_if_you_really_know_what_you_are_doing()


@pytest.mark.parametrize("rel_pos", [Vec2(1000, 0), Vec2(-300, 800), Vec2(50, 50)])
@pytest.mark.parametrize("rel_vel", [Vec2(0, 0), Vec2(0, 300), Vec2(-200, -150), Vec2(900, 0)])
def test_lead_point_hits(rel_pos: Vec2, rel_vel: Vec2) -> None:
    speed = 2500.0
    solution = lead_point(rel_pos, rel_vel, speed)
    assert solution is not None
    aim, t = solution
    bullet = aim.normalize() * speed * t
    target = rel_pos + rel_vel * t
    assert (bullet - target).length() < 1e-6


def test_no_solution_when_target_outruns_projectile() -> None:
    assert intercept_time(Vec2(100, 0), Vec2(3000, 0), 2500) is None


def simulate_point_mass(rel_pos: Vec2, rel_vel: Vec2, max_accel: float, standoff: float, seconds: float) -> Vec2:
    """Chase a target with ideal (instantly pointing) thrust. Returns final (rel_pos, rel_vel)."""
    dt = 1 / 120
    pos, vel = Vec2(0, 0), Vec2(0, 0)
    target_pos, target_vel = Vec2(rel_pos), Vec2(rel_vel)
    for _ in range(int(seconds / dt)):
        accel = rendezvous_acceleration(target_pos - pos, target_vel - vel, max_accel, standoff=standoff)
        vel += accel * dt
        pos += vel * dt
        target_pos += target_vel * dt
    return target_pos - pos, target_vel - vel


@pytest.mark.parametrize("rel_vel", [Vec2(0, 0), Vec2(800, 0), Vec2(-1500, 400)])
def test_rendezvous_converges(rel_vel: Vec2) -> None:
    final_pos, final_vel = simulate_point_mass(Vec2(20_000, 5_000), rel_vel, 300, standoff=50, seconds=200)
    assert final_vel.length() < 2
    assert abs(final_pos.length() - 50) < 10


def test_rendezvous_never_exceeds_max_accel() -> None:
    accel = rendezvous_acceleration(Vec2(1e6, 0), Vec2(-5000, 0), 300)
    assert accel.length() <= 300 + 1e-9


def test_match_velocity_points_along_relative_velocity() -> None:
    accel = match_velocity_acceleration(Vec2(0, -100), 250)
    assert accel.angle_to(Vec2(0, -1)) == pytest.approx(0)
    assert accel.length() == pytest.approx(250)


def test_steer_turns_then_burns() -> None:
    ship = Ship(ORIGIN, ShipConfig(relative_pos=Vec2(0, 0)))
    ship.angle = 0  # facing +x
    steer(ship, Vec2(0, 100), deadband=1, allow_reverse=False)
    assert ship.thrust_state == ThrustState.NONE, "Should not burn while pointing 90 degrees off"
    steer(ship, Vec2(100, 0), deadband=1)
    assert ship.thrust_state == ThrustState.FORWARD
    steer(ship, Vec2(-100, 0), deadband=1)
    assert ship.thrust_state == ThrustState.BACKWARD, "Reverse thrust when the goal is behind us"


def test_quarter_fuel_budget() -> None:
    """The design rule of thumb: with a quarter of the tank to speed up and a quarter to stop, you can make it there
    and back. Checks that the fuel model is consistent with that: delta-v used equals acceleration * burn time.
    """
    ship = Ship(ORIGIN, ShipConfig(relative_pos=Vec2(0, 0)))
    ship.angle = 0
    start = ship.fuel
    burn = ship.max_fuel / 4 / ship.max_acceleration()
    steps = round(burn * 120)
    ship.thrust_state = ThrustState.FORWARD
    for _ in range(steps):
        ship.step(1 / 120)
    ship.thrust_state = ThrustState.NONE
    used = start - ship.fuel
    speed = ship.vel_relative_to(ORIGIN).length()
    assert used == pytest.approx(ship.max_fuel / 4, rel=0.02)
    assert speed == pytest.approx(used, rel=0.02), "Fuel is delta-v: speed gained equals fuel used"
    assert math.isfinite(speed)
