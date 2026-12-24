import math
import random

import pygame
import pytest
from pygame import Color
from pygame.math import Vector2 as Vec2

import hazards
from camera import Camera
from events import Message
from hazards import (
    Asteroid,
    BlackHole,
    Comet,
    Derelict,
    FuelCanister,
    HazardBody,
    HazardSystem,
    Nebula,
    SolarFlare,
    Wormhole,
)
from physics import PosVel
from ship import BulletEnemy, EnemyConfig, PlayerConfig, PlayerShip
from universe import PlanetConfig, Universe, UniverseOptions


def empty_universe(star_size: float | None = None) -> tuple[Universe, PlayerShip, HazardSystem]:
    """Create a universe with a hazard-system that doesn't spawn anything by itself."""
    universe = Universe(star_size, 1000)
    distance = 3 * (star_size or 1000)
    player = universe.add_player(PlayerConfig(relative_pos=Vec2(distance, 0)))
    system = HazardSystem(universe)
    universe.bodies.clear()
    system._housekeeping_timer = math.inf
    system._event_timer = math.inf
    universe.add_system(system)
    return universe, player, system


def step(universe: Universe, seconds: float) -> None:
    for _ in range(round(seconds * 100)):
        universe.step(0.01)


def place(relative_to: PosVel, x: float, y: float, vel: Vec2 | None = None) -> PosVel:
    return PosVel(relative_to, Vec2(x, y), vel or Vec2(0, 0))


def add_enemy(universe: Universe, player: PlayerShip, pos: Vec2) -> BulletEnemy:
    enemy = universe.add_enemy(EnemyConfig(relative_pos=pos, target_ship=player), BulletEnemy, relative_to=player)
    enemy.retarget_timer = 0
    return enemy


@pytest.mark.parametrize("seed", range(20))
def test_asteroid_pieces_conserve_momentum(seed: int) -> None:
    random.seed(seed)
    universe, player, _ = empty_universe()
    asteroid = Asteroid(player, Vec2(500, 0), Vec2(30, 40), 90)
    pieces = asteroid.pieces()
    assert len(pieces) >= 2
    assert sum(piece.mass for piece in pieces) <= asteroid.mass
    momentum = sum((piece.vel_relative_to(asteroid) * piece.mass for piece in pieces), Vec2(0, 0))
    assert momentum.length() / asteroid.mass < 1e-6
    for piece in pieces:
        assert piece.distance_to(asteroid) + piece.radius <= asteroid.radius + 1e-6

    universe.add_body(asteroid)
    asteroid.suffer_damage(1000)
    universe.step(0.01)
    assert asteroid not in universe.bodies
    assert len(universe.bodies) >= 2


def test_small_asteroids_do_not_split() -> None:
    _, player, _ = empty_universe()
    assert Asteroid(player, Vec2(500, 0), Vec2(0, 0), 15).pieces() == []


def test_canisters_cause_chain_reaction() -> None:
    universe, player, system = empty_universe()
    system._spawn_canisters(place(player, 3000, 0), 5)
    first, second = universe.bodies[:2]
    away = first.pos_relative_to(second).normalize()
    enemy = add_enemy(universe, player, first.pos_relative_to(player) + away * 220)
    first.suffer_damage(100, player)
    step(universe, 0.1)
    assert len(universe.bodies) == 5
    step(universe, 1.5)
    assert universe.bodies == []
    assert enemy.health < enemy.MAX_HEALTH
    assert enemy.last_attacker is player


def test_derelict_warns_before_exploding() -> None:
    universe, player, _ = empty_universe()
    derelict = Derelict(player, Vec2(400, 0), Vec2(0, 0))
    universe.add_body(derelict)
    derelict.suffer_damage(derelict.HEALTH - 10)
    step(universe, hazards.MELTDOWN_SECONDS - 0.5)
    assert derelict in universe.bodies
    assert player.health == player.MAX_HEALTH
    step(universe, 1)
    assert derelict not in universe.bodies
    assert player.health < player.MAX_HEALTH


def test_wormhole_preserves_relative_velocity() -> None:
    universe, player, system = empty_universe()
    entrance, exit_ = Wormhole.pair(place(player, 400, 0), place(player, 0, 5000, Vec2(70, -30)))
    entrance.age = exit_.age = 10
    system.phenomena += [entrance, exit_]
    player._add_vel(Vec2(300, 20))
    bullet = player.new_bullet(Vec2(20, 0), Vec2(500, 0))
    player.launch(bullet)
    bullet_vel = bullet.vel_relative_to(entrance)
    vel = player.vel_relative_to(entrance)
    step(universe, 1.6)
    assert (player.vel_relative_to(exit_) - vel).length() < 1e-6
    assert (bullet.vel_relative_to(exit_) - bullet_vel).length() < 1e-6
    assert player.distance_to(exit_) < 1000
    assert player.distance_to(entrance) > 4000


def test_black_hole_attracts_and_does_not_break_invincible_players() -> None:
    universe, player, system = empty_universe()
    player.health = math.inf
    hole = BlackHole(place(player, 400, 0))
    system.phenomena.append(hole)
    assert hole.acceleration_of(player) == Vec2(0, 0), "It should not be dangerous when it has just appeared"
    step(universe, 6)
    assert player.health == math.inf
    assert math.isfinite(player.distance_to(hole))
    assert hole.distance_to(player) > 100, "The player should have been thrown out"


def test_black_hole_is_escapable_outside_of_danger_radius() -> None:
    _, player, _ = empty_universe()
    hole = BlackHole(place(player, hazards.BLACK_HOLE_DANGER_RADIUS, 0))
    hole.age = 10
    assert 0 < hole.acceleration_of(player).length() < player.THRUST / player.mass


def test_nebula_hides_and_reveals() -> None:
    universe, player, system = empty_universe()
    enemy = add_enemy(universe, player, Vec2(3000, 0))
    nebula = Nebula(place(player, 0, 0), 1000)
    system.phenomena.append(nebula)
    system._hide_ships()
    assert not player.targetable
    assert enemy.targetable

    # Shooting gives away the position
    player.launch(player.new_bullet(Vec2(0, 40), Vec2(0, 1000)))
    player.shots_fired.clear()
    system._last_shots[player] = universe.time
    system._hide_ships()
    assert player.targetable
    system._last_shots.clear()

    # So does being close
    system._hide_ships()
    assert not player.targetable
    enemy._shift(Vec2(-2500, 0))
    system._hide_ships()
    assert player.targetable
    enemy._shift(Vec2(2500, 0))
    system._hide_ships()
    assert not player.targetable

    system.phenomena.clear()
    system._hide_ships()
    assert player.targetable is True


def test_nebula_does_not_uncloak_ships() -> None:
    _, player, system = empty_universe()
    system.phenomena.append(Nebula(place(player, 0, 0), 1000))
    # Cloaked before entering the nebula
    player.targetable = False
    system._hide_ships()
    assert player.targetable is False
    # Uncloaked and cloaked again while in there
    player.targetable = True
    system._hide_ships()
    assert not player.targetable
    player.targetable = False
    system.phenomena.clear()
    system._hide_ships()
    assert player.targetable is False


@pytest.mark.parametrize("covered", [True, False])
def test_solar_flare(covered: bool) -> None:  # noqa: FBT001
    universe, player, system = empty_universe(300)
    messages: list[Message] = []
    universe.events.subscribe(Message, messages.append)
    if covered:
        universe.add_planet(PlanetConfig(relative_pos=Vec2(-200, 0), radius=60), relative_to=player)
    assert system.start_flare()
    assert messages[0].big
    flare = system.flare
    assert flare is not None
    assert flare.is_in_path(player)
    step(universe, hazards.FLARE_WARNING_SECONDS - 0.1)
    assert player.health == player.MAX_HEALTH
    step(universe, 1.5)
    assert (player.health == player.MAX_HEALTH) == covered
    step(universe, 10)
    assert player.health > player.MAX_HEALTH - hazards.FLARE_DAMAGE, "It should only hit once"
    assert system.flare is None


def test_flare_only_goes_one_way() -> None:
    universe, player, _ = empty_universe(300)
    assert universe.star is not None
    assert not SolarFlare(universe.star, 180).is_in_path(player)
    assert SolarFlare(universe.star, 10).is_in_path(player)


def test_ai_ships_dodge_asteroids() -> None:
    universe, player, _ = empty_universe()
    enemy = add_enemy(universe, player, Vec2(20000, 0))
    asteroid = Asteroid(enemy, Vec2(0, 1500), Vec2(0, -700), 60)
    universe.add_body(asteroid)
    step(universe, 4)
    assert enemy.health == enemy.MAX_HEALTH
    assert asteroid.pos_relative_to(enemy).y < 0, "It should have passed by"


@pytest.mark.parametrize("star_size", [None, 300, 3000])
@pytest.mark.parametrize("num_players", [0, 1, 2])
def test_population_is_bounded_and_never_spawns_nearby(star_size: float | None, num_players: int) -> None:
    random.seed(num_players)
    universe = Universe(star_size, 1000)
    for i in range(num_players):
        pos = 2 * Vec2((star_size or 0) + 100 + 100 * i, (star_size or 0) + 100)
        player = universe.add_player(PlayerConfig(relative_pos=pos))
        player.health = math.inf
    universe.add_planets(10)
    system = HazardSystem(universe)
    system._event_timer = 0.5
    universe.add_system(system)
    known: set[int] = set()
    keep_alive = []
    for i in range(1500):
        for thing in [*universe.bodies, *system.phenomena]:
            if id(thing) in known:
                continue
            known.add(id(thing))
            keep_alive.append(thing)
            if thing.age >= hazards.FADE_IN_SECONDS:
                continue  # A piece of an asteroid that a player crashed into
            assert all(thing.distance_to(p) - thing.radius > 900 for p in universe.player_ships)
            assert not any(thing.intersects_disk(planet) for planet in universe.planets)
        assert len(universe.bodies) <= hazards.MAX_HAZARD_BODIES
        for player in universe.player_ships:
            player._add_vel(Vec2(3, 1))
        universe.step(0.01)
        if i % 300 == 0:
            system._event_timer = 0
    assert bool(universe.bodies) == (num_players > 0)


def test_far_away_things_get_removed_but_not_other_systems_bodies() -> None:
    universe, player, system = empty_universe()
    far = Asteroid(player, Vec2(50000, 0), Vec2(0, 0), 30)
    other = hazards.Body(player, Vec2(50000, 0), Vec2(0, 0), 30)
    universe.add_body(far)
    universe.add_body(other)
    system._housekeeping()
    assert far not in universe.bodies
    assert other in universe.bodies


@pytest.mark.parametrize("zoom", [0.01, 0.1, 0.7])
@pytest.mark.parametrize("star_size", [None, 300])
def test_drawing_everything(zoom: float, star_size: float | None) -> None:
    pygame.font.init()
    universe, player, system = empty_universe(star_size)
    camera = Camera(pygame.Surface((400, 300)), player, zoom)
    camera._zoom = zoom
    for i, body_type in enumerate((FuelCanister, Derelict, Comet)):
        universe.add_body(body_type(player, Vec2(200, 100 * i), Vec2(10, 0)))
    universe.bodies[1].suffer_damage(200)
    universe.add_body(Asteroid(player, Vec2(-200, 0), Vec2(0, 0), 100, Color("gray")))
    system.phenomena += [
        Nebula(place(player, 0, 0), 1000),
        BlackHole(place(player, 900, 0)),
        *Wormhole.pair(place(player, 0, 700), place(player, 0, -700)),
    ]
    system.start_flare()
    for _ in range(12):
        step(universe, 1)
        camera.step()
        camera._zoom = zoom
        for minimap in (False, True):
            universe.draw(camera, minimap=minimap)
        universe.draw_hud(camera, player)


def test_full_game_with_two_players() -> None:
    universe, players = Universe.from_options(UniverseOptions(splitscreen=True, small=True))
    system = next(system for system in universe.systems if isinstance(system, HazardSystem))
    assert any(isinstance(body, HazardBody) for body in universe.bodies)
    for start in (system.start_comet, system.start_black_hole, system.start_wormholes, system.start_flare):
        start()
        step(universe, 2)
    assert len(players) == 2
