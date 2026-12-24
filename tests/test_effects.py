import random

import pygame
import pytest
from pygame import Color
from pygame.math import Vector2 as Vec2

from camera import Camera
from effects import WRECK_SECONDS, EffectSystem
from events import Boosted, Explosion, PickupCollected
from physics import Body
from projectiles import Bullet
from ship import BulletEnemy, EnemyConfig, PlayerConfig, PlayerShip
from universe import Universe


class Boss(BulletEnemy):
    IS_BOSS = True
    SIZE = 40
    MAX_SHIELD = 50


def make(star: float | None = 300) -> tuple[Universe, PlayerShip, EffectSystem, Camera]:
    universe = Universe(star, 1000)
    player = universe.add_player(PlayerConfig(relative_pos=Vec2(3000, 0), relative_vel=Vec2(400, -900)))
    effects = EffectSystem(universe)
    universe.add_system(effects)
    camera = Camera(pygame.Surface((600, 400)), player, 0.5)
    return universe, player, effects, camera


def add_enemy(universe: Universe, player: PlayerShip, pos: Vec2, kind: type[BulletEnemy] = BulletEnemy) -> BulletEnemy:
    return universe.add_enemy(EnemyConfig(relative_pos=pos, target_ship=player), kind, relative_to=player)


def draw(universe: Universe, camera: Camera) -> None:
    camera.start_drawing_new_frame()
    camera.nearest_object = universe.find_nearest_object_to(camera.tracking)
    camera.step(1 / 60)
    universe.draw(camera)


@pytest.mark.parametrize("star", [300, None])
def test_all_effects_run_and_end(star: float | None) -> None:
    universe, player, effects, camera = make(star)
    player.health = float("inf")
    draw(universe, camera)
    enemy = add_enemy(universe, player, Vec2(300, 0))
    boss = add_enemy(universe, player, Vec2(0, 300), Boss)
    body = Body(player, Vec2(-300, 0), Vec2(0, 0), 40)
    universe.add_body(body)
    draw(universe, camera)

    for ship in (player, enemy, boss):
        universe.events.emit(Boosted(ship))
    universe.events.emit(PickupCollected(player, "Test", Color("green")))
    bullet = Bullet(boss, Vec2(0, 90), Vec2(0, -2500), Color("red"))
    player.launch(bullet)
    for i in range(20):
        universe.step(0.01)
        if i % 2 == 0:
            draw(universe, camera)
    assert effects._states[id(boss)].flare_time > 0, "The shield should flare"

    enemy.health = boss.health = body.health = 0
    universe.step(0.01)
    assert effects._chunks
    assert effects._rings
    assert effects._puffs
    assert effects._wrecks
    for i in range(600):
        universe.step(0.01)
        if i % 10 == 0:
            draw(universe, camera)
    assert not (effects._chunks or effects._rings or effects._puffs or effects._wrecks or effects._sparks)
    assert universe.time_scale == 1.0


def test_effects_inherit_velocity() -> None:
    universe, player, effects, camera = make(None)
    draw(universe, camera)
    universe.events.emit(Explosion(player, 80))
    ring = effects._rings[0]
    assert Vec2(ring.vx, ring.vy) == player.vel_relative_to(universe.origin)


def test_nobody_watching_means_no_effects() -> None:
    universe, player, effects, camera = make()
    draw(universe, camera)
    far_away = add_enemy(universe, player, Vec2(500_000, 0))
    far_away.health = 0
    universe.step(0.01)
    assert not effects._puffs
    assert not effects._chunks


def test_effects_do_not_influence_the_simulation() -> None:
    def run(*, with_effects: bool) -> list[Vec2]:
        random.seed(1)
        universe, player, _, camera = make()
        if not with_effects:
            universe = Universe(300, 1000)
            player = universe.add_player(PlayerConfig(relative_pos=Vec2(3000, 0), relative_vel=Vec2(400, -900)))
        random.seed(2)
        for i in range(4):
            add_enemy(universe, player, Vec2(400 + 100 * i, 100 * i))
        for i in range(500):
            universe.step(0.01)
            if with_effects and i % 10 == 0:
                draw(universe, camera)
        return [ship.pos_relative_to(universe.origin) for ship in universe.ships]

    assert run(with_effects=True) == run(with_effects=False)


def kill_boss(universe: Universe, player: PlayerShip) -> None:
    boss = add_enemy(universe, player, Vec2(500, 0), Boss)
    boss.health = 0
    universe.step(0.01)


def test_boss_kill_slows_time_down() -> None:
    universe, player, _, _ = make()
    kill_boss(universe, player)
    assert universe.time_scale < 0.5
    real_seconds = 0.0
    while universe.time_scale != 1:
        real_seconds += 0.01 / universe.time_scale
        universe.step(0.01)
        assert 0 < universe.time_scale <= 1
    assert 1 < real_seconds < 2


def test_slow_motion_respects_others() -> None:
    # Somebody else's slow-motion is active during the whole time
    universe, player, _, _ = make()
    universe.time_scale = 0.5
    kill_boss(universe, player)
    assert universe.time_scale < 0.25
    for _ in range(300):
        universe.step(0.01)
    assert universe.time_scale == 0.5

    # Somebody else's slow-motion ends during ours
    universe, player, _, _ = make()
    universe.time_scale = 0.5
    kill_boss(universe, player)
    universe.time_scale = 1.0
    for _ in range(300):
        universe.step(0.01)
        assert universe.time_scale <= 1.0
    assert universe.time_scale == 1.0


def test_boss_explodes_in_stages() -> None:
    universe, player, effects, camera = make()
    draw(universe, camera)
    explosions: list[Explosion] = []
    universe.events.subscribe(Explosion, explosions.append)
    kill_boss(universe, player)
    for _ in range(int(WRECK_SECONDS * 100) + 10):
        universe.step(0.01)
    assert len(explosions) > 8
    assert not effects._wrecks
    assert explosions[-1].radius == max(explosion.radius for explosion in explosions)


def test_shaking() -> None:
    universe, player, _, camera = make()
    other_camera = Camera(pygame.Surface((600, 400)), add_enemy(universe, player, Vec2(100_000, 0)), 0.5)
    minimap = Camera(pygame.Surface((200, 200)), player, 0.01)
    for cam in (camera, other_camera):
        draw(universe, cam)
    universe.step(0.01)
    player.suffer_damage(20)
    universe.step(0.01)
    for cam in (camera, other_camera):
        draw(universe, cam)
    universe.draw(minimap, minimap=True)
    trauma = camera.trauma
    assert trauma > 0.2
    assert other_camera.trauma < 0.01
    assert minimap.trauma == 0
    draw(universe, camera)
    assert camera.trauma < trauma, "Damage should only be noticed once"
    for _ in range(120):
        camera.step(0.01)
    assert camera.trauma == 0


def test_minimap_zoom_is_constant() -> None:
    _, player, _, _ = make()
    minimap = Camera(pygame.Surface((200, 200)), player, 0.01)
    for _ in range(100):
        minimap.step(0.02)
    assert minimap.zoom == pytest.approx(0.01)


def test_camera_is_independent_of_frame_rate() -> None:
    universe, player, _, _ = make()
    near = add_enemy(universe, player, Vec2(300, 0))
    far = add_enemy(universe, player, Vec2(2500, 300))
    zooms = []
    for fps in (20, 120):
        camera = Camera(pygame.Surface((600, 400)), player, 0.5)
        camera.subjects = [near]
        camera.step(0.01)
        camera.subjects = [near, far]
        for _ in range(fps // 2):
            camera.step(1 / fps)
        zooms.append(camera.zoom)
        # The player always stays close to the center
        assert (player.pos_relative_to(camera) * camera.zoom - Vec2(300, 200)).length() < 100
    assert zooms[0] == pytest.approx(zooms[1], rel=0.01)


def test_camera_does_not_jump_when_the_nearest_object_changes() -> None:
    universe, player, _, camera = make()
    a = add_enemy(universe, player, Vec2(1000, 0))
    b = add_enemy(universe, player, Vec2(0, 2000))
    camera.subjects = [a, b]
    camera.nearest_object = a
    camera.step(0.01)
    previous = camera.zoom
    for i in range(100):
        camera.nearest_object = (a, b)[i % 2]
        camera.step(0.01)
        assert camera.zoom == pytest.approx(previous, rel=0.005)
        previous = camera.zoom


def test_draw_pixel_and_glow() -> None:
    _, player, _, _ = make()
    surface = pygame.Surface((100, 100))
    camera = Camera(surface, player, 1.0)
    camera.step()
    camera.draw_pixel(Color(200, 100, 0), 0.5, player)
    assert surface.get_at((50, 50)) == Color(100, 50, 0)
    camera.start_drawing_new_frame()
    camera.draw_glow(Color("red"), player, 20)
    assert surface.get_at((50, 50)).r > 150
    assert surface.get_at((50, 50)).g == 0
    assert surface.get_at((85, 50)) == Color("black")
