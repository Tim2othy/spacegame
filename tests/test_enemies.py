import math
import random
from collections.abc import Callable

import pygame
import pytest
from pygame.math import Vector2 as Vec2

from camera import Camera
from enemies import (
    ENEMY_THREAT,
    Bulwark,
    Carrier,
    Kamikaze,
    Mender,
    Mine,
    Minelayer,
    Phantom,
    PhantomState,
    Sniper,
    SniperState,
    Splitter,
    SplitterMedium,
    SplitterSmall,
    SwarmDrone,
    spawn_drone_pack,
)
from events import ShipDestroyed
from ship import HEALTH, BulletEnemy, EnemyConfig, PlayerConfig, PlayerShip, RocketEnemy
from universe import Universe

NEW_TYPES = [Kamikaze, SwarmDrone, Mender, Minelayer, Sniper, Bulwark, Phantom, Splitter, Carrier]
Control = Callable[[PlayerShip, float], None]


@pytest.fixture(autouse=True)
def _seed() -> None:
    random.seed(1)


def new_universe() -> tuple[Universe, PlayerShip]:
    universe = Universe(None, 100)
    return universe, universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0)))


def add[T: BulletEnemy](universe: Universe, enemy_type: type[T], pos: Vec2) -> T:
    player = universe.player_ships[0]
    return universe.add_enemy(EnemyConfig(relative_pos=pos, target_ship=player), enemy_type, relative_to=player)


def run(universe: Universe, seconds: float, control: Control | None = None) -> None:
    for i in range(round(seconds * 100)):
        if control:
            control(universe.player_ships[0], i / 100)
        universe.step(0.01)


def accelerate(player: PlayerShip, _time: float) -> None:
    player.angle = 90
    player._add_vel(Vec2(0, 250) * 0.01)


def zigzag(player: PlayerShip, time: float) -> None:
    player._add_vel(Vec2(0, 250 if time % 1.4 < 0.7 else -250).rotate(50 * time) * 0.01)


@pytest.mark.parametrize("enemy_type", NEW_TYPES)
def test_every_type_hurts_and_draws(enemy_type: type[BulletEnemy]) -> None:
    assert enemy_type in ENEMY_THREAT
    universe, player = new_universe()
    player.health = 10000
    enemy = add(universe, enemy_type, Vec2(1500, 300))
    camera = Camera(pygame.Surface((300, 200)), player, 0.5)
    for _ in range(80):
        run(universe, 0.5, accelerate if enemy_type is Minelayer else None)
        camera.nearest_object = enemy
        camera.step()
        universe.draw(camera)
    assert player.health < 10000
    assert math.isfinite(player.distance_to(enemy))


def test_kamikaze_hits_only_those_who_dont_dodge() -> None:
    def fly(*, boost: bool) -> tuple[float, int]:
        universe, player = new_universe()
        kamikaze = add(universe, Kamikaze, Vec2(1500, 0))
        for _ in range(450):
            if boost and kamikaze.distance_to(player) < 400:
                player._add_vel(Vec2(0, 600))
                boost = False
            universe.step(0.01)
        return player.health, len(universe.ai_ships)

    health, left = fly(boost=False)
    assert health < HEALTH - 25
    assert left == 0
    health, left = fly(boost=True)
    assert health == HEALTH
    assert left == 1


def test_kamikaze_chain_reaction_is_credited_to_the_shooter() -> None:
    universe, player = new_universe()
    kamikazes = [add(universe, Kamikaze, Vec2(3000 + 50 * i, 0)) for i in range(4)]
    destroyed: list[ShipDestroyed] = []
    universe.events.subscribe(ShipDestroyed, destroyed.append)
    kamikazes[0].suffer_damage(100, player)
    universe.step(0.01)
    assert len(destroyed) == 4
    assert all(event.killer is player for event in destroyed)


@pytest.mark.parametrize(("control", "min_hits", "max_hits"), [(None, 3, 4), (accelerate, 2, 4), (zigzag, 0, 1)])
def test_sniper_hits_predictable_targets(control: Control | None, min_hits: int, max_hits: int) -> None:
    universe, player = new_universe()
    player.health = 10000
    player._add_vel(Vec2(0, 200))
    sniper = add(universe, Sniper, Vec2(2500, 0))
    sniper.state_timer = 1.0
    run(universe, 18, control)
    hits = round((10000 - player.health) / 38)
    assert min_hits <= hits <= max_hits


def test_sniper_doesnt_move_its_laser_after_locking() -> None:
    universe, _player = new_universe()
    sniper = add(universe, Sniper, Vec2(2000, 0))
    while sniper.state != SniperState.LOCKED:
        universe.step(0.01)
    direction = Vec2(sniper.aim_direction)
    run(universe, Sniper.LOCK_TIME - 0.05, accelerate)
    assert sniper.state == SniperState.LOCKED
    assert sniper.aim_direction == direction


def test_drones_bring_their_pack_and_stay_together() -> None:
    universe, player = new_universe()
    player.health = 10000
    add(universe, SwarmDrone, Vec2(3000, 0))
    run(universe, 2.5)
    assert len(universe.ai_ships) == SwarmDrone.PACK_SIZE
    for drone in universe.ai_ships:
        distances = sorted(drone.distance_to(other) for other in universe.ai_ships)
        assert distances[1] > drone.radius * 2
        assert distances[-1] < 500


def test_spawn_drone_pack_is_exact() -> None:
    universe, player = new_universe()
    assert len(spawn_drone_pack(universe, player, Vec2(2000, 0), 4)) == 4
    run(universe, 1)
    assert len(universe.ai_ships) == 4


def test_mines_explode_near_enemies_and_chain() -> None:
    universe, player = new_universe()
    layer = add(universe, Minelayer, Vec2(50000, 0))
    near, far, unrelated = (
        Mine(player, pos, Vec2(0, 0), layer) for pos in (Vec2(100, 0), Vec2(220, 0), Vec2(5000, 0))
    )
    for mine in (near, far, unrelated):
        universe.add_body(mine)
    run(universe, Mine.ARMING_TIME - 0.05)
    assert near.fuse is None, "Mines take some time to arm"
    run(universe, 1)
    assert universe.bodies == [unrelated]
    assert player.health < HEALTH


def test_minelayer_limits_its_mines() -> None:
    universe, player = new_universe()
    player.health = 10000
    add(universe, Minelayer, Vec2(800, 0))
    run(universe, 25)
    assert 3 <= len(universe.bodies) <= Minelayer.MAX_MINES


@pytest.mark.parametrize("offset", range(0, 25, 4))
def test_bulwark_has_to_be_flanked(monkeypatch: pytest.MonkeyPatch, offset: int) -> None:
    monkeypatch.setattr(Bulwark, "step", lambda _self, _dt: None)
    for pos, is_blocked in ((Vec2(400 + offset, 0), True), (Vec2(-400 - offset, 0), False), (Vec2(0, 400), False)):
        universe, player = new_universe()
        bulwark = add(universe, Bulwark, -pos)
        assert bulwark.forward == Vec2(1, 0)
        bullet = player.new_bullet(-pos.normalize() * 30, -pos.normalize() * 2500)
        player.launch(bullet)
        run(universe, 0.3)
        assert (bulwark.health == bulwark.MAX_HEALTH) == is_blocked
        if is_blocked:
            assert bullet.vel_relative_to(bulwark).x > 0, "The bullet should have bounced off"


def test_rockets_overload_a_bulwarks_shield(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Bulwark, "step", lambda _self, _dt: None)
    universe, player = new_universe()
    bulwark = add(universe, Bulwark, Vec2(-300, 0))
    rocketeer = add(universe, RocketEnemy, Vec2(5000, 0))
    rocketeer.target = bulwark
    rocket = rocketeer.new_bullet(player.pos_relative_to(rocketeer) + Vec2(-40, 0), Vec2(-800, 0))
    player.launch(rocket)
    run(universe, 0.6)
    assert bulwark.overload_timer > 0
    assert bulwark.health < bulwark.MAX_HEALTH


def test_phantom_cycle() -> None:
    universe, player = new_universe()
    player.health = 10000
    phantom = add(universe, Phantom, Vec2(1500, 0))
    assert not phantom.targetable
    states = [phantom.state]
    for _ in range(2000):
        universe.step(0.01)
        if phantom.state != states[-1]:
            states.append(phantom.state)
            if phantom.state == PhantomState.REVEALING:
                assert phantom.distance_to(player) < 800
                assert player.health == 10000 or len(states) > 2, "It should reveal itself before attacking"
        assert phantom.targetable == (phantom.state != PhantomState.STALKING)
    assert states[:4] == [
        PhantomState.STALKING,
        PhantomState.REVEALING,
        PhantomState.ATTACKING,
        PhantomState.STALKING,
    ]
    phantom.switch(PhantomState.STALKING, 10)
    phantom.suffer_damage(5)
    assert phantom.targetable, "Being hit should break the cloak"


def test_splitter_splits() -> None:
    universe, player = new_universe()
    add(universe, Splitter, Vec2(3000, 0))
    counts = []
    while universe.ai_ships:
        counts.append((type(universe.ai_ships[0]), len(universe.ai_ships)))
        for ship in universe.ai_ships:
            ship.suffer_damage(1000, player)
        universe.step(0.01)
    assert counts == [(Splitter, 1), (SplitterMedium, 3), (SplitterSmall, 6)]


def test_carrier_launches_drones_until_destroyed() -> None:
    universe, player = new_universe()
    player.health = 10000
    carrier = add(universe, Carrier, Vec2(2500, 0))
    kills: list[ShipDestroyed] = []
    run(universe, 25)
    assert Carrier.DRONES_PER_LAUNCH <= len(universe.ai_ships) - 1 <= Carrier.MAX_DRONES
    universe.events.subscribe(ShipDestroyed, kills.append)
    carrier.suffer_damage(1000, player)
    run(universe, 3)
    assert universe.ai_ships == []
    # Drones can also shoot each other by accident.
    assert sum(event.killer is player for event in kills) >= len(kills) - 2 >= 2


def test_mender_repairs_others() -> None:
    universe, _player = new_universe()
    patient = add(universe, Bulwark, Vec2(3000, 0))
    mender = add(universe, Mender, Vec2(3300, 0))
    patient.health = 30
    patient.max_repair_health = 40
    run(universe, 3)
    assert mender.is_repairing
    assert patient.health > 60
    run(universe, 5)
    assert patient.health == patient.MAX_HEALTH
    assert not mender.is_repairing
