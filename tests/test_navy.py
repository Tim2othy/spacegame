import random
from collections import Counter

import pygame
import pytest
from pygame.math import Vector2 as Vec2

from camera import Camera
from events import Message, ProjectileHit, ShipDestroyed
from navy import (
    NAVY_THREAT,
    Corvette,
    Cruiser,
    Frigate,
    MerchantShip,
    NavyFighter,
    Squad,
    Wingman,
    choose_squad,
    is_shot_clear,
    spawn_convoy,
    spawn_navy_squad,
    spawn_squad,
    spawn_wingman,
)
from physics import PosVel
from projectiles import Rocket
from ship import BulletEnemy, EnemyConfig, Faction, PlayerConfig, PlayerShip, RocketEnemy
from universe import Universe


@pytest.fixture(autouse=True)
def _seed() -> None:
    random.seed(1)


def new_universe(star_size: float | None = None) -> tuple[Universe, PlayerShip]:
    universe = Universe(star_size, 1000)
    return universe, universe.add_player(PlayerConfig(relative_pos=Vec2(20000, 0), relative_vel=Vec2(300, -200)))


def run(universe: Universe, seconds: float) -> None:
    for _ in range(round(seconds * 100)):
        universe.step(0.01)


def spawn_raiders(universe: Universe, player: PlayerShip, types: list[type[BulletEnemy]], pos: Vec2) -> None:
    for i, ship_type in enumerate(types):
        config = EnemyConfig(relative_pos=pos + Vec2(0, 250 * (i - len(types) / 2)), target_ship=player)
        universe.add_enemy(config, ship_type, relative_to=player)


@pytest.mark.parametrize("threat", [0, 1, 2, 5, 13, 28, 60])
def test_squad_is_worth_its_threat(threat: int) -> None:
    for _ in range(20):
        ships = choose_squad(threat)
        assert ships
        assert sum(NAVY_THREAT[ship_type] for ship_type in ships) <= max(2, threat)
        assert sum(NAVY_THREAT[ship_type] for ship_type in ships) >= threat - 1


def test_nobody_attacks_the_player_in_peace() -> None:
    universe, player = new_universe()
    ships = spawn_navy_squad(universe, player, Vec2(500, 500), 40)
    spawn_wingman(universe, player)
    spawn_convoy(universe, player, Vec2(-1500, 0), 3, escorts=2)
    destroyed: list[ShipDestroyed] = []
    universe.events.subscribe(ShipDestroyed, destroyed.append)
    for _ in range(3000):
        universe.step(0.01)
        assert not any(ship.projectiles for ship in universe.ships)
    assert not destroyed
    assert player.health == player.MAX_HEALTH
    assert all(ship.health == ship.MAX_HEALTH for ship in universe.ai_ships)
    assert all(ship.faction == Faction.NAVY for ship in ships)


def test_wingmen_keep_formation_with_moving_player() -> None:
    universe, player = new_universe()
    wingmen = [spawn_wingman(universe, player) for _ in range(3)]
    run(universe, 5)
    player._add_vel(Vec2(500, 300))
    run(universe, 15)
    assert len({id(wingman.squad) for wingman in wingmen}) == 1
    for wingman in wingmen:
        assert (player.pos_relative_to(wingman) + wingman.squad.slot(wingman)).length() < 100


def test_wingman_helps_player() -> None:
    universe, player = new_universe()
    player.health = float("inf")
    spawn_wingman(universe, player)
    spawn_raiders(universe, player, [BulletEnemy], Vec2(2500, 0))
    messages: list[Message] = []
    universe.events.subscribe(Message, messages.append)
    run(universe, 25)
    assert not universe.enemies_of_players()


def test_wingman_prefers_what_the_player_shoots_at() -> None:
    universe, player = new_universe()
    wingman = spawn_wingman(universe, player)
    spawn_raiders(universe, player, [BulletEnemy], Vec2(0, 1000))
    spawn_raiders(universe, player, [BulletEnemy], Vec2(1800, 0))
    (close, far) = universe.enemies_of_players()
    wingman.retarget(universe.ships)
    assert wingman.target is close
    player.shooting = True  # Facing to the right
    wingman.retarget(universe.ships)
    assert wingman.target is far


def test_shots_are_held_for_friends() -> None:
    universe, player = new_universe()
    shooter = PosVel(player, Vec2(-1000, 0), Vec2(0, 0))
    assert not is_shot_clear(shooter, Vec2(1, 0), 2500, 3000, [player], 5000)
    assert is_shot_clear(shooter, Vec2(-1, 0), 2500, 3000, [player], 5000)
    assert is_shot_clear(shooter, Vec2(0, 1), 2500, 3000, [player], 5000)
    # The player is going to fly into the line of fire
    player._add_vel(Vec2(0, 250))
    assert is_shot_clear(PosVel(player, Vec2(-1000, 0), Vec2(0, -250)), Vec2(1, 0), 2500, 3000, [player], 5000)
    assert not is_shot_clear(PosVel(player, Vec2(-1000, 100), Vec2(0, -250)), Vec2(1, 0), 2500, 3000, [player], 5000)


def test_targets_are_distributed() -> None:
    universe, player = new_universe()
    spawn_squad(universe, player, Vec2(0, 0), [NavyFighter] * 4, Squad())
    spawn_raiders(universe, player, [BulletEnemy] * 4, Vec2(3000, 0))
    fighters = [ship for ship in universe.ai_ships if isinstance(ship, NavyFighter)]
    for fighter in fighters:
        fighter.retarget(universe.ships)
    assert len({id(fighter.target) for fighter in fighters}) == 4


def test_battle_resolves_without_friendly_fire_deaths() -> None:
    friendly_kills = 0
    wins = 0
    for seed in range(3):
        random.seed(seed)
        universe, player = new_universe()
        player.targetable = False
        player.health = float("inf")
        deaths: list[ShipDestroyed] = []
        universe.events.subscribe(ShipDestroyed, deaths.append)
        squad = [Frigate, Corvette] + [NavyFighter] * 5
        spawn_squad(universe, player, Vec2(500, 0), squad, Squad(home=player))
        spawn_raiders(universe, player, [BulletEnemy] * 5 + [RocketEnemy] * 3, Vec2(5000, 0))
        for _ in range(6000):
            universe.step(0.01)
            hostile = len(universe.enemies_of_players())
            if hostile in (0, len(universe.ai_ships)):
                break
        assert hostile in (0, len(universe.ai_ships)), "The battle should be over"
        wins += hostile == 0
        friendly_kills += sum(
            e.ship.faction == Faction.NAVY and e.killer is not None and e.killer.faction == Faction.NAVY for e in deaths
        )
    assert wins >= 2
    assert friendly_kills <= 1


def test_corvette_shoots_down_rockets() -> None:
    hits: Counter[bool] = Counter()
    for with_corvette in (False, True):
        for seed in range(8):
            random.seed(seed)
            universe, player = new_universe()
            player.health = float("inf")

            def on_hit(event: ProjectileHit, with_corvette: bool = with_corvette) -> None:  # noqa: FBT001
                hits[with_corvette] += isinstance(event.projectile, Rocket)

            universe.events.subscribe(ProjectileHit, on_hit)
            if with_corvette:
                spawn_squad(universe, player, Vec2(0, 0), [Corvette], Squad(wards=[player]))
            spawn_raiders(universe, player, [RocketEnemy], Vec2(10000, 0))
            (raider,) = universe.enemies_of_players()
            start = player.pos_relative_to(raider) + Vec2(2500, 0).rotate(45 * seed)
            raider.launch(Rocket(raider, start, Vec2(-800, 0).rotate(45 * seed), raider.color, player))
            run(universe, 5)
    assert hits[False] >= 3
    assert hits[True] <= hits[False] / 2


def test_cruiser_turrets_dont_hit_the_cruiser() -> None:
    universe, player = new_universe()
    (cruiser,) = spawn_squad(universe, player, Vec2(0, 0), [Cruiser], Squad())
    player.targetable = False
    spawn_raiders(universe, player, [BulletEnemy], Vec2(-2500, 0))
    owners = set()
    universe.events.subscribe(ProjectileHit, lambda e: owners.add((type(e.projectile.owner), type(e.ship))))
    run(universe, 10)
    assert (Cruiser, BulletEnemy) in owners
    assert (Cruiser, Cruiser) not in owners
    assert cruiser.health > 0


def test_merchants_follow_course_and_flee() -> None:
    universe, player = new_universe()
    start = PosVel(player, Vec2(0, 5000), Vec2(0, 0))
    merchants = spawn_convoy(universe, player, Vec2(0, 5000), 3, course=Vec2(150, 0))
    assert all(isinstance(merchant, MerchantShip) for merchant in merchants)
    for _ in range(1500):
        universe.step(0.01)
        start.step(0.01)
    assert all(100 < merchant.vel_relative_to(start).x < 200 for merchant in merchants)
    assert merchants[0].pos_relative_to(start).x > 1000

    config = EnemyConfig(relative_pos=Vec2(2000, 0), target_ship=merchants[0])
    raider = universe.add_enemy(config, BulletEnemy, relative_to=merchants[0])
    raider._SHIP_GUN_COOLDOWN = 1e9
    raider.THRUST = 0
    run(universe, 8)
    assert merchants[0].vel_relative_to(raider).x < -50
    assert not merchants[0].projectiles


def test_big_ships_dont_fall_into_the_star() -> None:
    universe = Universe(3000, 1000)
    player = universe.add_player(PlayerConfig(relative_pos=Vec2(20000, 0)))
    ships = spawn_squad(universe, universe.origin, Vec2(7000, 0), [Cruiser, Frigate, MerchantShip], Squad(home=player))
    run(universe, 40)
    assert all(ship.health == ship.MAX_HEALTH for ship in ships)


def test_drawing() -> None:
    universe, player = new_universe()
    spawn_squad(universe, player, Vec2(0, 100), [Cruiser, Frigate, Corvette, NavyFighter, MerchantShip], Squad())
    spawn_wingman(universe, player)
    spawn_raiders(universe, player, [BulletEnemy, RocketEnemy], Vec2(2000, 0))
    player.health = float("inf")
    for zoom in (0.05, 0.3, 1.0):
        camera = Camera(pygame.Surface((400, 300)), player, zoom)
        for _ in range(4):
            run(universe, 0.5)
            camera.step()
            camera.start_drawing_new_frame()
            universe.draw(camera)
            universe.draw(camera, minimap=True)


def test_dead_wingman_is_replaced_in_formation() -> None:
    universe, player = new_universe()
    wingmen = [spawn_wingman(universe, player) for _ in range(2)]
    run(universe, 1)
    wingmen[0].suffer_damage(10000)
    run(universe, 1)
    assert wingmen[1].squad.members == [wingmen[1]]
    assert isinstance(wingmen[1], Wingman)
