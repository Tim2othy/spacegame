import math
import random

import pygame
import pytest
from pygame.math import Vector2 as Vec2

from camera import Camera
from events import Message, PickupCollected
from physics import RotationState, ThrustState
from powerups import ALL_KINDS, BOSS_DROPS, ICONS, TIME_WARP_SCALE, PowerupSystem, spawn_pickup
from projectiles import Bullet, Rocket
from ship import HEALTH, BulletEnemy, EnemyConfig, PlayerConfig, PlayerShip, Ship
from universe import PlanetConfig, Universe
from weapons import (
    DAMAGE_BOOST,
    FOUND_WEAPONS,
    OVERDRIVE,
    PULSE_COOLDOWN,
    STUNNED,
    TIME_WARP,
    ArcCaster,
    MineLayer,
    ParriedShot,
    PlayerArsenal,
    Railgun,
    Ripper,
    RipperDisc,
    Scattergun,
    SingularityCannon,
    SwarmLauncher,
    Weapon,
    WeaponSystem,
)


class Dummy(BulletEnemy):
    """Just floats around."""

    def step(self, dt: float) -> None:
        Ship.step(self, dt)


class DummyBoss(Dummy):
    IS_BOSS = True
    SIZE = 50
    MAX_HEALTH = 1000


@pytest.fixture(autouse=True)
def _seed() -> None:
    random.seed(1)


def new_universe() -> tuple[Universe, PlayerShip, PlayerArsenal, PowerupSystem]:
    universe = Universe(None, 1000)
    player = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0), relative_vel=Vec2(300, -200)))
    universe.add_system(WeaponSystem(universe))
    powerups = PowerupSystem(universe)
    universe.add_system(powerups)
    assert isinstance(player.arsenal, PlayerArsenal)
    return universe, player, player.arsenal, powerups


def add_dummy(universe: Universe, pos: Vec2, kind: type[BulletEnemy] = Dummy) -> BulletEnemy:
    player = universe.player_ships[0]
    return universe.add_enemy(EnemyConfig(relative_pos=pos, target_ship=player), kind, relative_to=player)


def run(universe: Universe, seconds: float) -> None:
    for _ in range(round(seconds * 100)):
        universe.step(0.01)


def test_autocannon_is_the_default_gun() -> None:
    with_arsenal, armed, _, _ = new_universe()
    without = Universe(None, 1000)
    unarmed = without.add_player(PlayerConfig(relative_pos=Vec2(0, 0), relative_vel=Vec2(300, -200)))
    for i in range(300):
        for universe, player in ((with_arsenal, armed), (without, unarmed)):
            player.shooting = i % 100 < 70
            player.rotation_state = RotationState.LEFT if i < 50 else RotationState.NONE
            player.thrust_state = ThrustState.FORWARD
            universe.step(0.01)
    assert len(armed.projectiles) == len(unarmed.projectiles) > 0
    for a, b in zip(armed.projectiles, unarmed.projectiles, strict=True):
        assert type(a) is type(b) is Bullet
        assert a.DAMAGE == b.DAMAGE
        assert (a.pos_relative_to(armed) - b.pos_relative_to(unarmed)).length() < 1e-6
        assert (a.vel_relative_to(armed) - b.vel_relative_to(unarmed)).length() < 1e-6


@pytest.mark.parametrize(
    ("weapon", "distance", "max_seconds"),
    [
        (Scattergun, 250, 1.5),
        (Railgun, 3000, 2.0),
        (SwarmLauncher, 900, 3.0),
        (ArcCaster, 700, 1.5),
        (MineLayer, 450, 4.0),
        (Ripper, 900, 2.5),
        (SingularityCannon, 700, 7.0),
    ],
)
def test_weapon_kills(weapon: type[Weapon], distance: float, max_seconds: float) -> None:
    universe, player, arsenal, _ = new_universe()
    enemy = add_dummy(universe, Vec2(distance, 0))
    arsenal.add_weapon(weapon)
    assert arsenal.label() == f"{weapon.NAME} {weapon.AMMO}"
    if weapon is MineLayer:
        player.angle = 180
    seconds = 0.0
    while enemy.health > 0 and seconds < max_seconds:
        player.shooting = True
        universe.step(0.01)
        seconds += 0.01
    assert enemy.health <= 0
    assert type(arsenal.current) is weapon, "It should have ammo left"
    assert enemy.last_attacker is player
    assert player.health == HEALTH, "The player's own weapons shouldn't hurt them"


def test_railgun_pierces_and_kicks() -> None:
    universe, player, arsenal, _ = new_universe()
    enemies = [add_dummy(universe, Vec2(x, 0)) for x in (500, 800, 1100)]
    observer = add_dummy(universe, Vec2(0, 5000))
    arsenal.add_weapon(Railgun)
    player.shooting = True
    run(universe, 0.75)
    assert all(enemy.health == HEALTH for enemy in enemies)
    player.shooting = False
    run(universe, 0.3)
    assert all(enemy.health <= 0 for enemy in enemies)
    assert player.vel_relative_to(observer).x < -100
    assert arsenal.label() == "Railgun 9"


def test_short_railgun_charge_is_free() -> None:
    universe, player, arsenal, _ = new_universe()
    arsenal.add_weapon(Railgun)
    player.shooting = True
    run(universe, 0.1)
    player.shooting = False
    run(universe, 0.1)
    assert arsenal.label() == "Railgun 10"
    assert not player.projectiles


def test_lightning_chains() -> None:
    universe, player, arsenal, _ = new_universe()
    enemies = [add_dummy(universe, Vec2(600 + 100 * i, 400 * i)) for i in range(3)]
    far_away = add_dummy(universe, Vec2(3000, 0))
    arsenal.add_weapon(ArcCaster)
    player.shooting = True
    run(universe, 0.02)
    assert enemies[0].health < enemies[1].health < enemies[2].health < HEALTH
    assert far_away.health == HEALTH


def test_lightning_without_target_is_free() -> None:
    universe, player, arsenal, _ = new_universe()
    add_dummy(universe, Vec2(-300, 0))
    arsenal.add_weapon(ArcCaster)
    player.shooting = True
    run(universe, 1)
    assert arsenal.current.ammo == ArcCaster.AMMO


def test_singularity_pulls_ships_and_swallows_bullets() -> None:
    universe, player, arsenal, _ = new_universe()
    enemies = [add_dummy(universe, Vec2(1000, y)) for y in (-400, 400)]
    for x in range(700, 1400, 50):
        enemies[0].launch(Bullet(player, Vec2(x, 100), Vec2(0, 0), enemies[0].projectile_color))
        enemies[0].projectiles[-1].owner = enemies[0]
    arsenal.add_weapon(SingularityCannon)
    player.shooting = True
    run(universe, 0.02)
    player.shooting = False
    run(universe, 2.8)
    assert enemies[0].distance_to(enemies[1]) < 500
    assert len(enemies[0].projectiles) < 7


def test_ripper_bounces_off_planets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Universe, "apply_gravity", lambda _self, _dt: None)
    universe, player, arsenal, _ = new_universe()
    universe.add_planet(PlanetConfig(relative_pos=Vec2(600, 0), radius=100), relative_to=player)
    arsenal.add_weapon(Ripper)
    player.shooting = True
    run(universe, 0.02)
    player.shooting = False
    (disc,) = player.projectiles
    assert disc.vel_relative_to(player).x > 1000
    run(universe, 0.4)
    assert player.projectiles == [disc]
    assert disc.vel_relative_to(player).x < -1000


def test_ripper_jumps() -> None:
    universe, player, arsenal, _ = new_universe()
    enemies = [add_dummy(universe, pos) for pos in (Vec2(500, 0), Vec2(600, 500), Vec2(1000, 300))]
    arsenal.add_weapon(Ripper)
    player.shooting = True
    run(universe, 0.02)
    player.shooting = False
    run(universe, 1.5)
    total_damage = sum(HEALTH - enemy.health for enemy in enemies)
    assert all(enemy.health < HEALTH for enemy in enemies)
    assert total_damage >= (RipperDisc.JUMPS - 1) * RipperDisc.DAMAGE


def test_cycling_is_edge_triggered_and_empty_weapons_disappear() -> None:
    universe, player, arsenal, _ = new_universe()
    arsenal.add_weapon(Scattergun)
    arsenal.add_weapon(Ripper)
    assert type(arsenal.current) is Scattergun, "Picking up another weapon shouldn't switch in the middle of a fight"
    player.cycle_weapon = True
    run(universe, 0.5)
    assert type(arsenal.current) is Ripper
    player.cycle_weapon = False
    run(universe, 0.02)
    player.cycle_weapon = True
    run(universe, 0.5)
    assert arsenal.label() == "Autocannon"

    arsenal.select(1)
    player.cycle_weapon = False
    player.shooting = True
    arsenal.current.ammo = 1
    run(universe, 0.02)
    assert arsenal.label() == "Autocannon"
    assert [type(weapon) for weapon in arsenal.weapons[1:]] == [Ripper]


def test_ammo_is_capped() -> None:
    _, _, arsenal, _ = new_universe()
    for _ in range(5):
        arsenal.add_weapon(Railgun)
    assert arsenal.label() == f"Railgun {2 * Railgun.AMMO}"
    arsenal.add_ammo(1)
    assert arsenal.label() == f"Railgun {2 * Railgun.AMMO}"
    assert arsenal.weapons[0].ammo is None


def test_pulse_parries_wipes_and_stuns() -> None:
    universe, player, arsenal, _ = new_universe()
    enemy = add_dummy(universe, Vec2(500, 0), BulletEnemy)
    outsider = add_dummy(universe, Vec2(0, 1500))
    for pos in (Vec2(0, 100), Vec2(-150, 0), Vec2(0, -400), Vec2(0, -2000)):
        bullet = Bullet(player, pos, Vec2(0, 0), enemy.projectile_color)
        enemy.launch(bullet)
    player.special = True
    run(universe, 0.5)
    assert len([p for p in enemy.projectiles if p.distance_to(player) < 1000]) == 0
    assert any(p.distance_to(player) > 1500 for p in enemy.projectiles), "Far away bullets shouldn't be affected"
    assert STUNNED in enemy.status_effects
    assert STUNNED not in outsider.status_effects
    assert enemy.health < HEALTH
    assert 0 < arsenal.special_charge < 1

    angular_velocity = enemy.angular_velocity
    player.special = False
    run(universe, 0.5)
    assert not enemy.shooting
    assert enemy.angular_velocity == angular_velocity
    run(universe, 2)
    assert STUNNED not in enemy.status_effects
    assert enemy.angular_velocity != angular_velocity, "The AI should be back"


def test_parried_shots_hit_their_owner() -> None:
    universe, player, _, _ = new_universe()
    enemy = add_dummy(universe, Vec2(0, 1500))
    enemy.launch(Bullet(player, Vec2(100, 0), Vec2(-10, 0), enemy.projectile_color))
    player.special = True
    run(universe, 0.2)
    assert [type(p) for p in player.projectiles] == [ParriedShot]
    run(universe, 1)
    assert enemy.health < HEALTH


def test_special_needs_to_recharge_and_be_released() -> None:
    universe, player, arsenal, _ = new_universe()
    player.special = True
    run(universe, PULSE_COOLDOWN + 1)
    assert arsenal.special_charge == 1, "Holding the key shouldn't immediately use it again"
    player.special = False
    run(universe, 0.02)
    player.special = True
    run(universe, 0.02)
    assert arsenal.special_charge < 0.1


def test_damage_boost_and_overdrive() -> None:
    def shots(*effects: str) -> list[Bullet]:
        universe, player, _, _ = new_universe()
        player.status_effects = dict.fromkeys(effects, 100.0)
        player.shooting = True
        run(universe, 2)
        return player.projectiles

    normal = shots()
    assert abs(len(shots(OVERDRIVE)) - 2 * len(normal)) <= 1
    assert shots(DAMAGE_BOOST)[0].DAMAGE > 1.3 * normal[0].DAMAGE
    assert Bullet.DAMAGE == normal[0].DAMAGE


def test_time_warp_restores_time_scale() -> None:
    universe, player, _, powerups = new_universe()
    powerups.collect(player, ALL_KINDS["Time Warp"])
    run(universe, 1)
    assert universe.time_scale == TIME_WARP_SCALE
    universe.time_scale = 0.1  # Someone else wants it even slower
    run(universe, 0.1)
    assert universe.time_scale == 0.1
    universe.time_scale = 1.0
    run(universe, 0.1)
    assert universe.time_scale == TIME_WARP_SCALE
    run(universe, 5)
    assert TIME_WARP not in player.status_effects
    assert universe.time_scale == 1
    universe.time_scale = TIME_WARP_SCALE  # Someone else restores what they had remembered
    run(universe, 0.01)
    assert universe.time_scale == 1
    universe.time_scale = 0.3
    run(universe, 0.1)
    assert universe.time_scale == 0.3, "We shouldn't touch what isn't ours"


def test_time_warp_ends_with_death() -> None:
    universe, player, _, powerups = new_universe()
    powerups.collect(player, ALL_KINDS["Time Warp"])
    run(universe, 0.1)
    player.health = 0
    run(universe, 0.01)
    assert universe.time_scale == 1


@pytest.mark.parametrize("name", list(ALL_KINDS))
def test_every_pickup_can_be_collected(name: str) -> None:
    universe, player, _, powerups = new_universe()
    enemy = add_dummy(universe, Vec2(900, 200), BulletEnemy)
    enemy.health = 1e6
    collected: list[PickupCollected] = []
    messages: list[Message] = []
    universe.events.subscribe(PickupCollected, collected.append)
    universe.events.subscribe(Message, messages.append)
    spawn_pickup(universe, player, Vec2(300, 100), Vec2(150, -200), name)
    player.shooting = True
    camera = Camera(pygame.Surface((400, 300)), player, 0.5)
    for i in range(400):
        universe.step(0.01)
        player.health = HEALTH
        if i % 20 == 0:
            camera.start_drawing_new_frame()
            camera.step()
            universe.draw(camera)
            universe.draw(camera, minimap=True)
            universe.draw_hud(camera, player)
    assert [event.name for event in collected] == [name], "The magnet should have caught it"
    assert messages
    assert not powerups.pickups
    assert name in ICONS


def test_repair_and_shield() -> None:
    _, player, _, powerups = new_universe()
    player.health = 20
    player.max_repair_health = 50
    powerups.collect(player, ALL_KINDS["Repair"])
    assert 20 < player.health <= player.max_repair_health <= HEALTH
    for _ in range(10):
        powerups.collect(player, ALL_KINDS["Shield"])
    assert 50 < player.shield == player.MAX_SHIELD < 150
    assert PlayerShip.MAX_SHIELD == 0
    player.health = math.inf
    powerups.collect(player, ALL_KINDS["Repair"])
    assert player.health == math.inf


def test_pickups_expire() -> None:
    universe, player, _, powerups = new_universe()
    spawn_pickup(universe, player, Vec2(20000, 0), Vec2(0, 0))
    run(universe, 5)
    assert len(powerups.pickups) == 1
    run(universe, 30)
    assert not powerups.pickups


def test_drops() -> None:
    universe, player, _, powerups = new_universe()
    for i in range(30):
        add_dummy(universe, Vec2(9000, 500 * i)).suffer_damage(1000, player)
    universe.step(0.01)
    assert 8 <= len(powerups.pickups) <= 25
    assert powerups.pickups[0].kind.weapon, "The first drop should be a weapon"
    assert all(pickup.vel_relative_to(player).length() < 100 for pickup in powerups.pickups)

    powerups.pickups.clear()
    add_dummy(universe, Vec2(9000, 0), DummyBoss).suffer_damage(10000, player)
    universe.step(0.01)
    assert len(powerups.pickups) == BOSS_DROPS


def test_decoy_distracts() -> None:
    universe, player, _, powerups = new_universe()
    enemy = add_dummy(universe, Vec2(1000, 1000))
    rocket = Rocket(enemy, Vec2(0, -50), Vec2(0, 0), enemy.projectile_color, player)
    enemy.launch(rocket)
    powerups.collect(player, ALL_KINDS["Decoy"])
    run(universe, 1.5)
    (decoy,) = powerups.decoys
    assert enemy.target is decoy
    assert rocket.target is decoy
    run(universe, 8)
    assert not powerups.decoys
    assert enemy.target is player


def test_wingman_shoots() -> None:
    universe, player, _, powerups = new_universe()
    enemy = add_dummy(universe, Vec2(-600, 600))
    for _ in range(5):
        powerups.collect(player, ALL_KINDS["Wingman"])
    assert len(powerups._drone_positions(player)) == 3
    run(universe, 5)
    assert enemy.health <= 0
    assert enemy.last_attacker is player
