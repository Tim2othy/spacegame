from __future__ import annotations

import random

import pygame
import pytest
from pygame.math import Vector2 as Vec2

from camera import Camera
from events import Message, PickupCollected, ShipDestroyed
from pirates import (
    BOARDED,
    HARPOONED,
    PIRATE_BOSSES,
    PIRATE_THREAT,
    Boarder,
    Broadside,
    Cannonball,
    CorsairCaptain,
    GhostCaptain,
    Harpooner,
    Phantom,
    PirateBoss,
    PirateFlagship,
    PirateShip,
    PirateSkiff,
    Smuggler,
    TreasureChest,
    plan_raid,
    spawn_pirate_raid,
)
from ship import BulletEnemy, EnemyConfig, Faction, PlayerConfig, PlayerShip
from universe import PlanetConfig, Universe

ALL_PIRATES: list[type[BulletEnemy]] = [*PIRATE_THREAT, *PIRATE_BOSSES, Phantom]


@pytest.fixture(autouse=True)
def _seed() -> None:
    random.seed(7)


def make_universe() -> tuple[Universe, PlayerShip, list[str]]:
    """Create an empty universe with a player, and collect all messages."""
    universe = Universe(None, 1000)
    player = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0)))
    messages: list[str] = []
    universe.events.subscribe(Message, lambda message: messages.append(message.text))
    return universe, player, messages


def spawn[T: BulletEnemy](universe: Universe, ship_type: type[T], pos: Vec2) -> T:
    player = universe.player_ships[0]
    return universe.add_enemy(EnemyConfig(relative_pos=pos, target_ship=player), ship_type, relative_to=player)


def run(universe: Universe, seconds: float) -> None:
    for _ in range(round(seconds * 100)):
        universe.step(0.01)


@pytest.mark.parametrize("ship_type", ALL_PIRATES)
def test_pirates_fight_without_hurting_themselves(ship_type: type[PirateShip]) -> None:
    universe, player, _ = make_universe()
    player.health = 1e6
    ship = spawn(universe, ship_type, Vec2(700, 200))
    surface = pygame.Surface((300, 300))
    own_hits = []
    original = ship.suffer_damage

    def suffer_damage(damage: float, attacker: object = None) -> None:
        own_hits.append(attacker is ship)
        original(damage, attacker)

    ship.suffer_damage = suffer_damage  # type: ignore[method-assign]
    for i in range(20):
        run(universe, 1)
        for zoom in (0.01, 0.5):
            universe.draw(Camera(surface, ship if i % 2 else player, zoom), minimap=zoom < 0.1)
    assert ship.health > 0.9 * ship.MAX_HEALTH
    if ship_type is not GhostCaptain:  # Its portals can be behind it, but it's immune to its own projectiles
        assert not any(own_hits), "Its own projectiles should be released outside of its hull"
    if ship_type is not Smuggler:
        assert player.health < 1e6, "It should have hit a player that doesn't even move"


@pytest.mark.parametrize("ship_type", PIRATE_BOSSES)
def test_boss_goes_through_all_phases(ship_type: type[PirateBoss]) -> None:
    universe, player, messages = make_universe()
    player.health = 1e6
    boss = spawn(universe, ship_type, Vec2(800, 0))
    run(universe, 1)
    assert boss.NAME in messages
    phases = len(ship_type.PHASE_THRESHOLDS) + 1
    for phase in range(1, phases + 1):
        assert boss.phase == phase
        run(universe, 12)
        boss.health = min(boss.health, (*ship_type.PHASE_THRESHOLDS, 0.0)[phase - 1] * boss.MAX_HEALTH - 1)
        run(universe, 0.02)
    assert boss not in universe.ai_ships
    assert any(isinstance(body, TreasureChest) for body in universe.bodies)


def test_bosses_survive_bumping_into_planets() -> None:
    universe, player, _ = make_universe()
    boss = spawn(universe, PirateFlagship, Vec2(0, 1500))
    universe.add_planet(PlanetConfig(relative_pos=boss.pos_relative_to(player) + Vec2(480, 0), radius=400))
    boss.add_impulse(Vec2(500, 0) * boss.mass)
    run(universe, 0.5)
    assert boss.health > 0.8 * boss.MAX_HEALTH


def test_ram_hurts_but_does_not_kill() -> None:
    universe, player, _ = make_universe()
    boss = spawn(universe, PirateFlagship, Vec2(500, 0))
    boss.turrets = []
    boss.follow(boss.charge(universe))
    run(universe, 1.2)
    assert boss.telegraph == "charge", "There should be a warning"
    assert player.health == player.MAX_HEALTH
    run(universe, 1.8)
    assert player.health == pytest.approx(player.MAX_HEALTH - boss.CHARGE_DAMAGE)
    assert player.vel_relative_to(universe.origin).x < -300, "The player should get shoved away"


def test_ram_can_be_dodged() -> None:
    universe, player, _ = make_universe()
    boss = spawn(universe, PirateFlagship, Vec2(700, 0))
    boss.turrets = []
    boss.follow(boss.charge(universe))
    run(universe, 0.9)
    player.add_impulse(Vec2(0, 350) * player.mass)
    run(universe, 2.0)
    assert player.health == player.MAX_HEALTH


def test_harpoon_drags_until_boost() -> None:
    universe, player, messages = make_universe()
    harpooner = spawn(universe, Harpooner, Vec2(600, 0))
    harpooner.hook(universe, player)
    assert harpooner.captive is player
    run(universe, 1)
    assert HARPOONED in player.status_effects
    assert player.vel_relative_to(universe.origin).x > 100, "The player should be dragged"
    player.boost = True
    run(universe, 0.03)
    assert harpooner.captive is None
    assert "Cable snapped!" in messages
    run(universe, 0.2)
    assert HARPOONED not in player.status_effects


def test_harpoon_breaks_from_damage() -> None:
    universe, player, _ = make_universe()
    harpooner = spawn(universe, Harpooner, Vec2(600, 0))
    harpooner.hook(universe, player)
    harpooner.suffer_damage(harpooner.CABLE_HEALTH + 1, player)
    run(universe, 0.02)
    assert harpooner.captive is None


def test_boarder_steals_fuel_and_gives_it_back() -> None:
    universe, player, _ = make_universe()
    boarder = spawn(universe, Boarder, Vec2(400, 0))
    for _ in range(1000):
        universe.step(0.01)
        if boarder.host is player:
            break
    assert boarder.host is player
    fuel = player.fuel
    run(universe, 3)
    assert BOARDED in player.status_effects
    assert player.fuel < fuel - 20
    assert boarder.distance_to(player) < boarder.radius + player.radius + 10
    boarder.suffer_damage(1000, player)
    run(universe, 0.02)
    assert player.fuel > fuel - 5
    assert BOARDED not in player.status_effects


def test_boost_shakes_off_boarder() -> None:
    universe, player, _ = make_universe()
    boarder = spawn(universe, Boarder, Vec2(400, 0))
    while boarder.host is None and universe.time < 10:
        universe.step(0.01)
    player.boost = True
    run(universe, 0.03)
    assert boarder.host is None


def test_skiffs_attack_from_two_sides() -> None:
    universe, player, _ = make_universe()
    player.health = 1e6
    skiffs = [spawn(universe, PirateSkiff, Vec2(1200, 60 * i)) for i in range(2)]
    run(universe, 5)
    assert skiffs[0].wingman is skiffs[1]
    assert skiffs[1].wingman is skiffs[0]
    angle = skiffs[0].pos_relative_to(player).angle_to(skiffs[1].pos_relative_to(player))
    assert 100 < abs((angle + 180) % 360 - 180) <= 180


def test_galleon_fires_sideways() -> None:
    universe, _player, _ = make_universe()
    galleon = spawn(universe, Broadside, Vec2(700, 0))
    while not galleon.projectiles and universe.time < 20:
        universe.step(0.01)
    ball = galleon.projectiles[0]
    assert isinstance(ball, Cannonball)
    assert abs(ball.relative_vel.normalize().dot(galleon.get_faced_direction())) < 0.3


def test_smuggler_escapes_without_a_kill(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Smuggler, "ESCAPE_SECONDS", 1.0)
    universe, _, messages = make_universe()
    destroyed: list[ShipDestroyed] = []
    universe.events.subscribe(ShipDestroyed, destroyed.append)
    spawn(universe, Smuggler, Vec2(700, 0))
    run(universe, 9)
    assert not universe.ai_ships
    assert destroyed[0].killer is None
    assert not universe.bodies
    assert any("got away" in message for message in messages)


def test_ghost_vanishes_and_comes_back() -> None:
    universe, player, _ = make_universe()
    ghost = spawn(universe, GhostCaptain, Vec2(700, 0))
    before = ghost.pos_relative_to(player)
    ghost.follow(ghost.ambush(universe))
    run(universe, 1.5)
    assert not ghost.targetable
    run(universe, 2.5)
    assert ghost.targetable
    assert ghost.pos_relative_to(player).dot(before) < 0, "It should be on the other side now"


def test_loot_repairs_players() -> None:
    universe, player, _ = make_universe()
    player.health = 50
    collected: list[PickupCollected] = []
    universe.events.subscribe(PickupCollected, collected.append)
    universe.add_body(TreasureChest(player, Vec2(200, 0), Vec2(0, 0)))
    run(universe, 3)
    assert len(collected) == 1
    assert player.health > 60
    assert not universe.bodies


def test_loot_does_not_break_invincibility() -> None:
    universe, player, _ = make_universe()
    player.health = float("inf")
    universe.add_body(TreasureChest(player, Vec2(100, 0), Vec2(0, 0)))
    run(universe, 2)
    assert player.health == float("inf")


@pytest.mark.parametrize("threat", [0, 1, 2, 3, 5, 8, 13, 25, 60, 200])
def test_raid_spends_its_threat(threat: int) -> None:
    for _ in range(30):
        raid = plan_raid(threat)
        assert 1 <= len(raid) <= 14
        spent = sum(PIRATE_THREAT[ship_type] for ship_type in raid)
        assert spent <= max(1, threat)
        if threat <= 60:
            assert spent >= 0.75 * threat


def test_raid_arrives_from_one_side_and_not_inside_of_planets() -> None:
    universe, player, _ = make_universe()
    planet = universe.add_planet(PlanetConfig(relative_pos=Vec2(3000, 0), radius=400))
    raid = spawn_pirate_raid(universe, player, Vec2(3000, 0), 20)
    assert set(raid) == set(universe.ai_ships)
    for ship in raid:
        assert ship.faction == Faction.PIRATE
        assert not ship.intersects_disk(planet)
        assert ship.pos_relative_to(player).x > 1000
        assert ship.vel_relative_to(player).x < 0
    # They shouldn't crash into each other either
    run(universe, 1)
    assert all(ship.health > 0 for ship in raid)


def test_pirates_do_not_talk_all_the_time() -> None:
    universe, player, messages = make_universe()
    for i in range(20):
        spawn_pirate_raid(universe, player, Vec2(3000, 0).rotate(18 * i), 1)
    assert len(messages) == 1


def test_captain_has_a_harpoon() -> None:
    universe, player, _ = make_universe()
    captain = spawn(universe, CorsairCaptain, Vec2(600, 0))
    captain.follow(captain.harpoon(universe))
    run(universe, 1.6)
    assert captain.captive is player
