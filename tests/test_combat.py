import random

import pytest
from pygame.math import Vector2 as Vec2

from ship import (
    HEALTH,
    BulletEnemy,
    EnemyConfig,
    MissileEnemy,
    PlayerConfig,
    RocketEnemy,
)
from universe import PlanetConfig, Universe
from weapons import FireControl

ENEMY_TYPES = [BulletEnemy, RocketEnemy, MissileEnemy]
FIRE_CONTROLS = [FireControl.MANUAL, FireControl.AUTO]


@pytest.fixture(autouse=True)
def _seed() -> None:
    random.seed(1234)


@pytest.mark.parametrize("enemy_type", ENEMY_TYPES)
def test_bullet_paths(monkeypatch: pytest.MonkeyPatch, enemy_type: type[BulletEnemy]) -> None:
    monkeypatch.setattr(Universe, "apply_gravity", lambda _self, _dt: None)
    monkeypatch.setattr(BulletEnemy, "step", lambda _self, _dt: None)

    universe = Universe(1, 100)
    player = universe.add_player(PlayerConfig(relative_pos=Vec2(-500, 0)))
    (enemy_up, enemy_right, enemy_down) = (
        universe.add_enemy(EnemyConfig(relative_pos=vec, target_ship=player), enemy_type, relative_to=player)
        for vec in (Vec2(0, 500), Vec2(1000, 0), Vec2(0, -500))
    )

    _planet = universe.add_planet(PlanetConfig(relative_pos=Vec2(0, 250), radius=1), relative_to=player)

    bullet_up = player.new_bullet(Vec2(0, 50), Vec2(0, 100))
    bullet_right = player.new_bullet(Vec2(50, 0), Vec2(100, 0))
    bullet_down = player.new_bullet(Vec2(0, -50), Vec2(0, -100))

    player.projectiles.extend([bullet_up, bullet_right, bullet_down])

    # Enemies can hit each other: shoot the enemy on the right with an enemy bullet.
    enemy_shooter = universe.add_enemy(
        EnemyConfig(relative_pos=Vec2(700, 700), target_ship=player), BulletEnemy, relative_to=player
    )
    enemy_up.projectiles.append(
        enemy_shooter.new_bullet(enemy_right.pos_relative_to(enemy_shooter) - Vec2(1, 0), Vec2(0.1, 0)),
    )

    for _ in range(1000):  # 10 seconds
        universe.step(0.01)

    assert len(player.projectiles) == 0, "All player-bullets should have hit something"
    assert enemy_up.health == HEALTH, "The enemy on the top should be unharmed (the planet is in the way)"
    assert enemy_right.health < HEALTH, "The enemy on the right should have been hit by an enemy bullet"
    assert enemy_down.health < HEALTH, "The enemy on the bottom should be harmed"


def test_fast_bullets_do_not_tunnel(monkeypatch: pytest.MonkeyPatch) -> None:
    """A bullet that moves many times its target's size per step must still hit (swept collision)."""
    monkeypatch.setattr(Universe, "apply_gravity", lambda _self, _dt: None)
    monkeypatch.setattr(BulletEnemy, "step", lambda _self, _dt: None)
    universe = Universe(None, 100)
    player = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0)))
    enemy = universe.add_enemy(EnemyConfig(relative_pos=Vec2(3000, 0), target_ship=player), BulletEnemy)
    player.projectiles.append(player.new_bullet(Vec2(30, 0), Vec2(10_000, 0)))  # 100 units per step
    for _ in range(100):
        universe.step(0.01)
    assert enemy.health < HEALTH


@pytest.mark.parametrize("enemy_type", ENEMY_TYPES)
@pytest.mark.parametrize("fire_control", FIRE_CONTROLS)
@pytest.mark.parametrize("enemy_starting_pos", [Vec2(0, 600), Vec2(-400, 500)])
def test_enemy_hostility(enemy_type: type[BulletEnemy], fire_control: FireControl, enemy_starting_pos: Vec2) -> None:
    """Any enemy will eventually find and hit the player."""
    universe = Universe(None, 100)
    player = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0)))
    universe.add_enemy(
        EnemyConfig(relative_pos=enemy_starting_pos, target_ship=player, fire_control=fire_control), enemy_type
    )
    for _ in range(60 * 100):
        universe.step(0.01)
        if player.health < HEALTH:
            break
    assert player.health < HEALTH, "The player should have been hit by the enemy"


@pytest.mark.parametrize("fire_control", FIRE_CONTROLS)
@pytest.mark.parametrize("enemy_vel", [Vec2(0, 0), Vec2(-20, 30), Vec2(40, -10)])
@pytest.mark.parametrize("player_vel", [Vec2(0, 0), Vec2(0, 50), Vec2(-30, 20)])
def test_aim_behaviour(fire_control: FireControl, player_vel: Vec2, enemy_vel: Vec2) -> None:
    """A healthy enemy that sees the player hits it, whatever the relative velocity."""
    universe = Universe(None, 100)
    player = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0)))
    enemy = universe.add_enemy(
        EnemyConfig(relative_pos=Vec2(250, 0), target_ship=player, fire_control=fire_control), BulletEnemy
    )
    player._add_vel(player_vel)
    enemy._add_vel(enemy_vel)
    for _ in range(400):
        universe.step(0.01)
    assert player.health < HEALTH, "Enemy should have hit the player"


def test_enemy_retreats_when_damaged() -> None:
    universe = Universe(None, 100)
    player = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0)))
    enemy = universe.add_enemy(EnemyConfig(relative_pos=Vec2(400, 0), target_ship=player), BulletEnemy)
    enemy.health = 20
    for _ in range(200):  # Let it turn around and start burning
        universe.step(0.01)
    distance_0 = player.distance_to(enemy)
    for _ in range(300):
        universe.step(0.01)
    assert player.distance_to(enemy) > distance_0, "A badly damaged enemy should back off"


def test_search_behaviour() -> None:
    """An enemy far away approaches the player and stops at its standoff distance."""
    universe = Universe(None, 100)
    player = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0)))
    player.invincible = True  # Otherwise the enemy wins and wanders off
    enemy = universe.add_enemy(EnemyConfig(relative_pos=Vec2(8000, 0), target_ship=player), BulletEnemy)
    for _ in range(6000):
        universe.step(0.01)
    assert player.distance_to(enemy) < 3000, "Enemy should have closed in"
    assert enemy.vel_relative_to(player).length() < 400, "Enemy should not fly past at full speed"


def test_enemy_guards_anchor_until_target_is_close() -> None:
    universe = Universe(None, 1000)
    player = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0)))
    nest = universe.add_planet(PlanetConfig(relative_pos=Vec2(20_000, 0), radius=200))
    enemy = universe.add_enemy(
        EnemyConfig(relative_pos=Vec2(1500, 0), target_ship=player, anchor=nest, sensor_range=6000),
        BulletEnemy,
        relative_to=nest,
    )
    for _ in range(1000):
        universe.step(0.01)
    assert not enemy.ai.engaged
    assert enemy.distance_to(nest) < 3000, "An enemy without a target stays near what it guards"


def test_enemy_healing() -> None:
    """An enemy ship heals when damaged and away from the player."""
    universe = Universe(None, 100)
    player = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0)))
    enemy = universe.add_enemy(EnemyConfig(relative_pos=Vec2(10000, 10000), target_ship=player), BulletEnemy)
    enemy.health = 5.0
    for _ in range(100 * 60):
        universe.step(0.01)
        if enemy.health > 9.0:
            break
    assert enemy.health > 9.0


def test_auto_turret_kills_enemy() -> None:
    universe = Universe(None, 100)
    player = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0), fire_control=FireControl.AUTO))
    player.invincible = True
    player.weapons_free = True
    enemy = universe.add_enemy(
        EnemyConfig(relative_pos=Vec2(1500, 600), relative_vel=Vec2(-60, 120), target_ship=player), BulletEnemy
    )
    for _ in range(20 * 100):
        player.update_closest_enemy([enemy])
        player.shooting = player.weapons_free
        universe.step(0.01)
        if not enemy.alive:
            break
    assert not enemy.alive, "The auto turret should destroy a nearby enemy within 20 seconds"


def test_turret_needs_crew_inside() -> None:
    universe = Universe(None, 100)
    player = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0), fire_control=FireControl.AUTO, crew=1))
    player.crew.toggle_eva()
    for _ in range(400):  # Lone crew member cycles out through the airlock
        universe.step(0.01)
    assert player.crew.inside == 0
    assert not player.can_fire_turret()
