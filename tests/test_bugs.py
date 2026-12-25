"""Regression tests for bugs that only show up once all parts of the game come together."""

import math
import random

import pygame
import pytest
from pygame import Color
from pygame.math import Vector2 as Vec2

from enemies import Sniper
from hazards import Asteroid, BlackHole, HazardSystem, Wormhole
from navy import Cruiser, NavyFighter
from physics import PosVel
from pirates import Boarder
from projectiles import Bullet, Missile
from ship import BulletEnemy, EnemyConfig, Faction, MissileEnemy, PlayerConfig, PlayerShip, RocketEnemy, Ship
from universe import PlanetConfig, Universe
from weapons import STUNNED, SwarmRocket, WeaponSystem


@pytest.fixture(autouse=True)
def seed() -> None:
    random.seed(0)


def at(target: Ship, x: float = 0, y: float = 0) -> EnemyConfig:
    return EnemyConfig(relative_pos=Vec2(x, y), target_ship=target)


def empty_universe(star_size: float | None = None) -> tuple[Universe, PlayerShip]:
    universe = Universe(star_size, 1000)
    return universe, universe.add_player(PlayerConfig(relative_pos=Vec2(20000, 0)))


def add_hazards(universe: Universe) -> HazardSystem:
    """Add a `HazardSystem` that does nothing on its own."""
    hazards = HazardSystem(universe)
    universe.add_system(hazards)
    universe.bodies.clear()
    hazards._event_timer = hazards._housekeeping_timer = math.inf
    return hazards


def open_wormhole(hazards: HazardSystem, at: PosVel, offset: Vec2, exit_offset: Vec2) -> tuple[Wormhole, Wormhole]:
    mouths = Wormhole.pair(PosVel(at, offset, Vec2(0, 0)), PosVel(at, exit_offset, Vec2(0, 0)))
    for mouth in mouths:
        mouth.age = 10
    hazards.phenomena += mouths
    return mouths


# ---------------------------------------------------------------- Zero-vectors


@pytest.mark.parametrize("enemy_type", [BulletEnemy, RocketEnemy, MissileEnemy])
@pytest.mark.parametrize("sees_target", [True, False])
def test_enemy_exactly_on_top_of_its_target(enemy_type: type[BulletEnemy], sees_target: bool) -> None:  # noqa: FBT001
    """Normalizing the zero-vector raises a ValueError."""
    universe, player = empty_universe()
    enemy = universe.add_enemy(at(player), enemy_type, relative_to=player)
    enemy.ai.action_timer = 5
    enemy.ai.can_see_target = sees_target
    enemy.ai.step(0.01)
    universe.step(0.01)


@pytest.mark.parametrize("is_dead", [True, False])
def test_rocket_without_anywhere_to_go(is_dead: bool) -> None:  # noqa: FBT001
    """`desired_direction` didn't exist until the rocket started homing, which raised an AttributeError."""
    _, player = empty_universe()
    player.health = 0 if is_dead else 100
    rocket = Missile(player, Vec2(500, 0) if is_dead else Vec2(0, 0), Vec2(0, 0), Color("red"), player)
    rocket.step(0.01)


# ---------------------------------------------------------------- Dead ships


def test_rockets_dont_chase_dead_ships() -> None:
    """Destroyed ships stop moving, i.e. seen from everyone else, they zip away at orbital speed."""
    universe, player = empty_universe()
    player._add_vel(Vec2(0, 600))
    enemy = universe.add_enemy(at(player, 3000), BulletEnemy, relative_to=player)
    missile = Missile(player, Vec2(500, 0), Vec2(800, 0), Color("red"), enemy)
    player.launch(missile)
    for _ in range(20):
        universe.step(0.01)
    enemy.health = 0
    universe.step(0.01)
    direction = missile.ai.desired_direction
    for _ in range(200):
        universe.step(0.01)
    assert missile.ai.desired_direction == direction


def test_nobody_bumps_into_destroyed_players() -> None:
    """In splitscreen, there was an invisible wall where the first player had been destroyed."""
    universe, player = empty_universe()
    survivor = universe.add_player(PlayerConfig(relative_pos=Vec2(200, 0)), relative_to=player)
    player.health = 0
    asteroid = Asteroid(player, Vec2(0, 100), Vec2(0, -100), 20)
    universe.add_body(asteroid)
    survivor._add_vel(Vec2(-500, 0))
    before = survivor.vel_relative_to(universe.origin)
    for _ in range(150):
        universe.step(0.01)
    assert survivor.vel_relative_to(universe.origin).distance_to(before) < 50
    assert survivor.pos_relative_to(player).x < -200
    assert asteroid.pos_relative_to(player).y < 0


def test_destroyed_players_stay_destroyed() -> None:
    """They repaired themselves, and couldn't be destroyed a second time. Until then, only `main` prevented that."""
    universe, player = empty_universe()
    player.health = 0
    player.shooting = True
    for _ in range(1000):
        universe.step(0.01)
        assert player.projectiles == []
    assert player.health <= 0


# ---------------------------------------------------------------- Stunned ships


@pytest.mark.parametrize("ship_type", [Cruiser, NavyFighter, Sniper, BulletEnemy])
def test_stunned_ships_do_nothing(ship_type: type[BulletEnemy]) -> None:
    """Turrets kept on shooting, and additional thrusters stayed on."""
    universe, player = empty_universe()
    weapons = WeaponSystem(universe)
    universe.add_system(weapons)
    player.health = math.inf
    ship = universe.add_enemy(at(player, 700), ship_type, relative_to=player)
    ship.faction = Faction.RAIDER
    for _ in range(200):
        universe.step(0.01)
    weapons.stun(ship, 2)
    ship.projectiles.clear()
    velocity = ship.vel_relative_to(universe.origin)
    for _ in range(150):
        universe.step(0.01)
        assert STUNNED in ship.status_effects
        assert ship.projectiles == []
    assert ship.vel_relative_to(universe.origin).distance_to(velocity) < 1
    for _ in range(600):
        universe.step(0.01)
        if ship.projectiles:
            break
    assert ship.projectiles, "It should have recovered"


# ---------------------------------------------------------------- Wormholes


def test_wormholes_collapse_on_both_ends() -> None:
    """If only the mouth next to the star collapsed, the other one led to wherever it had been, forever."""
    universe, _ = empty_universe(300)
    hazards = add_hazards(universe)
    near, far = open_wormhole(hazards, universe.origin, Vec2(500, 0), Vec2(9000, 0))
    hazards._vanish_near_planets()
    assert near.remaining == far.remaining <= Wormhole.FADE_SECONDS


def test_boarders_follow_through_wormholes() -> None:
    """They tried to catch up with 100000 u/s, smashing into whatever was in between."""
    universe, player = empty_universe()
    hazards = add_hazards(universe)
    player.health = math.inf
    boarder = universe.add_enemy(at(player, 0, 30), Boarder, relative_to=player)
    boarder.host = player
    boarder.mode = "latched"
    boarder.latch_direction = Vec2(0, 1)
    entrance, exit_ = open_wormhole(hazards, player, Vec2(300, 0), Vec2(6000, 0))
    player._add_vel(Vec2(200, 0))
    boarder._add_vel(Vec2(200, 0))
    for _ in range(200):
        universe.step(0.01)
        assert boarder.distance_to(player) < 200
        assert boarder.vel_relative_to(player).length() < 1000
    assert player.distance_to(exit_) < player.distance_to(entrance)


def test_black_holes_dont_rip_off_boarders() -> None:
    """Like with wormholes, only the host matters."""
    universe, player = empty_universe()
    hazards = add_hazards(universe)
    player.health = math.inf
    boarder = universe.add_enemy(at(player, 0, 30), Boarder, relative_to=player)
    boarder.host = player
    health = boarder.health
    hole = BlackHole(PosVel(player, Vec2(0, 30), Vec2(0, 0)))
    hole.age = 10
    hazards.phenomena.append(hole)
    assert hole.swallows(boarder)
    hazards._affect_ships_and_bodies(0.01)
    assert boarder.health == health


def test_smoke_trails_dont_cross_wormholes() -> None:
    universe, player = empty_universe()
    hazards = add_hazards(universe)
    open_wormhole(hazards, player, Vec2(300, 0), Vec2(6000, 0))
    rocket = SwarmRocket(player, Vec2(50, 0), Vec2(600, 0), Color("red"), None)
    player.launch(rocket)
    for _ in range(100):
        universe.step(0.01)
        assert all(a.distance_to(b) < 500 for a, b in zip(rocket.trail, rocket.trail[1:], strict=False))
    assert rocket.distance_to(player) > 5000


# ---------------------------------------------------------------- Caches in the universe


def test_nearby_planets_are_up_to_date() -> None:
    """The result is cached, but planets move and get added."""
    universe, player = empty_universe(300)
    for i in range(12):
        config = PlanetConfig(
            relative_pos=Vec2(3000 + 1500 * i, 0).rotate(77 * i), relative_vel=Vec2(900, 0).rotate(131 * i), radius=50
        )
        universe.add_planet(config)
    changes = 0
    previous: set[int] = set()
    for step in range(1500):
        universe.step(0.01)
        if step == 700:
            universe.add_planet(PlanetConfig(relative_pos=Vec2(200, 0), radius=20), relative_to=player)
        for pos in (player, *universe.planets):
            x, y = universe._pobj_to_planet_chunk(pos)
            expected = {
                id(planet)
                for planet in universe.planets
                if max(abs(a - b) for a, b in zip(universe._pobj_to_planet_chunk(planet), (x, y), strict=True)) <= 1
            }
            assert {id(planet) for planet in universe._nearby_planets(pos)} == expected
        now = {id(planet) for planet in universe._nearby_planets(universe.planets[0])}
        changes += now != previous
        previous = now
    assert changes > 1, "This test should cover planets that change their chunk"


@pytest.mark.parametrize("planet_speed", [0, 1500])
def test_projectiles_hit_moving_planets(planet_speed: float) -> None:
    """The grid for looking up planets isn't rebuilt in every step."""
    universe, player = empty_universe()
    planet = universe.add_planet(
        PlanetConfig(relative_pos=Vec2(3000, 0), relative_vel=Vec2(0, planet_speed), radius=100), relative_to=player
    )
    for step in range(200):
        universe.step(0.01)
        # Shoot from right next to the surface, at a different time of the grid's life in each iteration
        if step % 7 == 0:
            bullet = Bullet(planet, Vec2(0, 125), Vec2(0, -900), Color("red"))
            universe._orphaned_projectiles.append(bullet)
            for _ in range(5):
                universe.step(0.01)
            assert bullet not in universe._orphaned_projectiles


def test_projectiles_hit_the_star() -> None:
    universe, _ = empty_universe(300)
    bullet = Bullet(universe.origin, Vec2(0, 340), Vec2(0, -900), Color("red"))
    universe._orphaned_projectiles.append(bullet)
    for _ in range(8):
        universe.step(0.01)
    assert universe._orphaned_projectiles == []
