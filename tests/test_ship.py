from math import tau

from pygame.math import Vector2 as Vec2

from physics import PosVel
from ship import (
    PlayerConfig,
    PlayerShip,
    RotationState,
    Ship,
    ShipConfig,
    ShipInputAbsolute,
    ShipInputTank,
    ThrustState,
)

EPSILON = 1e-8

ORIGIN = PosVel._new_origin_and_only_use_this_if_you_really_know_what_you_are_doing()


class FakeKeys:
    def __init__(self, *pressed: int) -> None:
        self.pressed = set(pressed)

    def __getitem__(self, key: int) -> bool:
        return key in self.pressed


def test_shooting() -> None:
    bullet_count = 10
    ship = Ship(ORIGIN, ShipConfig(relative_pos=Vec2(0, 0)))
    ship._SHIP_GUN_COOLDOWN = 0.123
    ship._SHIP_GUN_SPREAD = 0.0
    ship.angle = tau / 8
    ship.step(0.01)
    ship.shooting = True
    ship.handle_shooting(bullet_count * ship._SHIP_GUN_COOLDOWN)

    assert len(ship.projectiles) == bullet_count, "Ship should have shot 10 bullets"

    assert all(
        abs(p.pos_relative_to(ship).angle_to(ship.get_faced_direction())) < EPSILON for p in ship.projectiles
    ), "Bullets should be shot in the direction of the ship"

    reference_delta = ship.projectiles[1].pos_relative_to(ship.projectiles[0])
    for i in range(2, len(ship.projectiles)):
        delta = ship.projectiles[i].pos_relative_to(ship.projectiles[i - 1])
        assert (reference_delta - delta).length_squared() < EPSILON, "Bullets should be evenly spaced"


def test_movement() -> None:
    ship = PlayerShip(ORIGIN, PlayerConfig(relative_pos=Vec2(0, 0), ship_input=ShipInputTank.arrows()))
    keys = ship.ship_input.bindings
    ship.handle_input(FakeKeys(keys.right))  # Clockwise on screen = growing angle
    ship.step(0.01)
    ship.handle_input(FakeKeys(keys.up))
    ship.step(0.01)
    assert ship.vel_relative_to(ORIGIN).x > 0, "Ship should be moving forward"
    assert ship.vel_relative_to(ORIGIN).y > 0, "Ship should be moving 'down' (y grows downward on screen)"


def test_ship_rotation() -> None:
    """Hold the turn key until the ship reaches ~70 degrees, then release.

    Tank controls brake the rotation symmetrically, so the ship should come to rest near 140 degrees.
    """
    ship = PlayerShip(ORIGIN, PlayerConfig(relative_pos=Vec2(0, 0), ship_input=ShipInputTank.arrows()))
    keys = ship.ship_input.bindings
    for _ in range(5000):
        ship.handle_input(FakeKeys(keys.right) if ship.angle < 70 else FakeKeys())
        ship.step(0.01)
        if abs(ship.angular_velocity) < 0.01 and ship.rotation_state == RotationState.NONE:
            break
    assert abs(ship.angle - 140) < 4.0, f"Final angle {ship.angle} should be close to 140"


def test_no_thrust_after_releasing_keys() -> None:
    """Absolute controls only burn while a direction is held (regression: they used to burn forever)."""
    ship = PlayerShip(ORIGIN, PlayerConfig(relative_pos=Vec2(0, 0), ship_input=ShipInputAbsolute.arrows()))
    keys = ship.ship_input.bindings
    for _ in range(200):
        ship.handle_input(FakeKeys(keys.down))
        ship.step(0.01)
    assert ship.thrust_state == ThrustState.FORWARD
    for _ in range(50):
        ship.handle_input(FakeKeys())
        ship.step(0.01)
    assert ship.thrust_state == ThrustState.NONE
    fuel = ship.fuel
    for _ in range(100):
        ship.handle_input(FakeKeys())
        ship.step(0.01)
    assert ship.fuel >= fuel - 1, "Coasting should not use main-engine fuel"
