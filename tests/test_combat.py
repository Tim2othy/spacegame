import pygame
import pytest
from pygame.math import Vector2 as Vec2

from camera import Camera
from events import ShipBounced, ShipDestroyed
from ship import HEALTH, BulletEnemy, EnemyConfig, MissileEnemy, PlayerConfig, RocketEnemy
from universe import GameMode, PlanetConfig, Universe, UniverseOptions


@pytest.mark.parametrize("enemy_type", [BulletEnemy, RocketEnemy, MissileEnemy])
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

    # Also try shooting the enemy on the right with enemy bullets
    # (hopefully works because enemies can now hit each other)
    # We need an enemy here that's always a BulletEnemy as Rockets and Missiles fly
    # towards the player so won't hit the other Enemy Ships
    enemy_shooter = universe.add_enemy(
        EnemyConfig(relative_pos=Vec2(700, 700), target_ship=player), BulletEnemy, relative_to=player
    )

    enemy_up.projectiles.extend(
        [
            enemy_shooter.new_bullet(enemy_right.pos_relative_to(enemy_shooter) - Vec2(1, 0), Vec2(0.1, 0)),
        ]
    )

    for ship in universe.ships:
        for projectile in ship.projectiles:
            projectile.lifetime = 20

    # 10 seconds
    for _ in range(1000):
        universe.step(0.01)

    assert len(player.projectiles) == 0, "All player-bullets should have hit something"
    assert enemy_up.health == HEALTH, "The enemy on the top should be unharmed"
    assert enemy_right.health < HEALTH, "The enemy on the right should have been hit by an enemy bullet"
    assert enemy_down.health < HEALTH, "The enemy on the bottom should be harmed"


@pytest.mark.parametrize("enemy_type", [BulletEnemy, RocketEnemy, MissileEnemy])
@pytest.mark.parametrize("enemy_starting_pos", [Vec2(0, 600), Vec2(-400, 500)])
def test_enemy_hostility(enemy_type: type[BulletEnemy], enemy_starting_pos: Vec2) -> None:
    """Verify that any enemy will eventually find and hit the player."""
    universe = Universe(None, 100)
    player = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0)))
    _enemy = universe.add_enemy(EnemyConfig(relative_pos=enemy_starting_pos, target_ship=player), enemy_type)

    starting_health = player.health

    for _ in range(80 * 100):
        universe.step(0.01)
        if player.health < starting_health:
            break

    assert player.health < starting_health, "The player should have been hit by the enemy"


def test_enemy_retreat_behavior() -> None:
    """Test that a BulletEnemy moves away from player when in retreat mode."""
    universe = Universe(None, 100)
    player = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0)))
    enemy: BulletEnemy = universe.add_enemy(EnemyConfig(relative_pos=Vec2(250, 0), target_ship=player), BulletEnemy)

    # Run simulation for a few seconds
    for _ in range(10):
        distance_squared_0 = player.distance_squared_to(enemy)
        for _ in range(100):
            enemy.health = 20.0  # Keep its health low, so it wants to retreat
            universe.step(0.01)

        distance_squared_1 = player.distance_squared_to(enemy)
        assert distance_squared_0 < distance_squared_1, "Enemy should move away from player in retreat mode"


@pytest.mark.parametrize("enemy_vel", [Vec2(0, 0), Vec2(-20, 30), Vec2(40, -10)])
@pytest.mark.parametrize("player_vel", [Vec2(0, 0), Vec2(0, 50), Vec2(-30, 20)])
def test_aim_behaviour(player_vel: Vec2, enemy_vel: Vec2) -> None:
    """Test that a BulletEnemy will hit a moving player with various relative velocities."""
    universe = Universe(None, 100)
    player = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0)))
    enemy: BulletEnemy = universe.add_enemy(EnemyConfig(relative_pos=Vec2(250, 0), target_ship=player), BulletEnemy)

    player._add_vel(player_vel)
    enemy._add_vel(enemy_vel)

    for _ in range(200):
        universe.step(0.01)
    assert player.health != HEALTH, "Enemy should have hit the player"


def test_low_health_search() -> None:
    """Test whether a low health BulletEnemy eventually finds a distant player."""
    universe = Universe(None, 100)
    player = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0)))
    enemy: BulletEnemy = universe.add_enemy(EnemyConfig(relative_pos=Vec2(250, 0), target_ship=player), BulletEnemy)
    enemy.health -= 60.0

    for _ in range(500 * 100):
        universe.step(0.01)
        if player.health < HEALTH:
            break

    assert (
        player.health < HEALTH
    ), f"Enemy should have eventually found and damaged player. At the end the distance was {player.distance_to(enemy)}"


def test_search_behaviour() -> None:
    """Test that an enemy moves towards a player when in search mode."""
    universe = Universe(None, 100)
    player = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0)))
    enemy: BulletEnemy = universe.add_enemy(EnemyConfig(relative_pos=Vec2(5000, 0), target_ship=player), BulletEnemy)

    distance_0 = player.distance_to(enemy)

    for _ in range(1000):
        universe.step(0.01)

    distance_1 = player.distance_to(enemy)
    assert (
        distance_0 > distance_1 * 2
    ), f"Enemy should move towards player in search mode. But {distance_0} wasn't larger than {distance_1} * 2"


def test_enemy_healing() -> None:
    """Test that an enemy ship will heal when damaged and away from the player."""
    universe = Universe(None, 100)
    player = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0)))
    enemy = universe.add_enemy(EnemyConfig(relative_pos=Vec2(10000, 10000), target_ship=player), BulletEnemy)
    starting_health = 5.0
    health_threshold = 9.0
    enemy.health = starting_health

    for _ in range(100 * 200):
        universe.step(0.01)
        if enemy.health > health_threshold:
            break

    assert (
        enemy.health > health_threshold
    ), f"Enemy health is {enemy.health}, but should have increased to at least {health_threshold}."


def test_fast_bullets_dont_skip_ships(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bullets fly further than a ship's diameter every step, but should still never pass through."""
    monkeypatch.setattr(BulletEnemy, "step", lambda _self, _dt: None)
    for offset in range(25):
        universe = Universe(None, 100)
        player = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0)))
        enemy = universe.add_enemy(EnemyConfig(relative_pos=Vec2(1000 + offset, 0), target_ship=player), BulletEnemy)
        player.launch(player.new_bullet(Vec2(50, 0), Vec2(2500, 0)))
        for _ in range(100):
            universe.step(0.01)
        assert enemy.health < HEALTH, f"The bullet passed through the enemy at offset {offset}"


def test_kill_is_credited_and_projectiles_survive() -> None:
    universe = Universe(None, 100)
    player = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0)))
    enemy = universe.add_enemy(EnemyConfig(relative_pos=Vec2(3000, 0), target_ship=player), BulletEnemy)
    enemy.launch(enemy.new_bullet(Vec2(0, 50), Vec2(0, 10)))
    events: list[ShipDestroyed] = []
    universe.events.subscribe(ShipDestroyed, events.append)
    enemy.suffer_damage(1000, player)
    universe.step(0.01)
    assert [(e.ship, e.killer) for e in events] == [(enemy, player)]
    assert universe.ai_ships == []
    assert len(universe._orphaned_projectiles) >= 1


@pytest.mark.parametrize("mode", list(GameMode))
def test_every_mode_runs(mode: GameMode) -> None:
    """Smoke-test every game-mode, including drawing."""
    pygame.font.init()
    universe, players = Universe.from_options(UniverseOptions(mode=mode, small=True, invincible=True, sound=False))
    camera = Camera(pygame.Surface((400, 300)), players[0], 0.5)
    for i in range(1500):
        universe.step(0.01)
        if i % 50 == 0:
            camera.start_drawing_new_frame()
            camera.nearest_object = universe.find_nearest_object_to(players[0])
            camera.step()
            universe.draw(camera)
            universe.draw(camera, minimap=True)
            universe.draw_text(camera, players[0], 60)
            universe.draw_hud(camera, players[0])


def test_enemy_avoids_planet() -> None:
    """An enemy that's about to crash into a planet should turn away in time."""
    universe = Universe(None, 1000)
    player = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0)))
    config = EnemyConfig(relative_pos=Vec2(9000, 0), relative_vel=Vec2(-300, 0), target_ship=player)
    enemy = universe.add_enemy(config, BulletEnemy)
    planet = universe.add_planet(PlanetConfig(relative_pos=Vec2(7500, 0), radius=200))
    bounces: list[ShipBounced] = []
    universe.events.subscribe(ShipBounced, bounces.append)
    for _ in range(1500):
        universe.step(0.01)
    assert enemy.distance_to(planet) > planet.radius
    assert not bounces, "The enemy crashed"


def test_big_ships_survive_slow_crashes() -> None:
    def crash_damage(size: float, speed: float) -> float:
        universe = Universe(None, 1000)
        player = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0), relative_vel=Vec2(speed, 0), size=size))
        universe.add_planet(PlanetConfig(relative_pos=Vec2(500, 0), radius=300))
        for _ in range(300):
            universe.step(0.01)
        return HEALTH - player.health

    assert crash_damage(60, 150) == 0
    assert crash_damage(10, 600) > 5
    assert crash_damage(60, 600) == pytest.approx(crash_damage(10, 600), rel=0.5)
