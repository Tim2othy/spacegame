import math
import random

import pytest
from pygame.math import Vector2 as Vec2

import director as director_module
from director import (
    BATTLE_ENCOUNTERS,
    SURVIVAL_ENCOUNTERS,
    THEMES,
    BattleDirector,
    ClassicDirector,
    Defection,
    Director,
    Encounter,
    Rival,
    SpectateDirector,
    SurvivalDirector,
    recruit,
    ship_pool,
    threat_of,
)
from events import Message, ShipDestroyed, ShotFired
from physics import Pos
from ship import BulletEnemy, EnemyConfig, Faction, PlayerShip, are_hostile
from universe import GameMode, Universe, UniverseOptions


def create(mode: GameMode, seed: int = 0, *, splitscreen: bool = False, small: bool = True) -> tuple[Universe, Director]:
    random.seed(seed)
    options = UniverseOptions(mode=mode, small=small, splitscreen=splitscreen, hazards=False, sound=False)
    universe, _ = Universe.from_options(options)
    director = next(system for system in universe.systems if isinstance(system, Director))
    return universe, director


def survival(seed: int = 0, *, splitscreen: bool = False) -> tuple[Universe, SurvivalDirector]:
    universe, director = create(GameMode.SURVIVAL, seed, splitscreen=splitscreen)
    assert isinstance(director, SurvivalDirector)
    return universe, director


def battle(seed: int = 0) -> tuple[Universe, BattleDirector]:
    universe, director = create(GameMode.BATTLE, seed)
    assert isinstance(director, BattleDirector)
    return universe, director


def make_invincible(universe: Universe) -> None:
    for player in universe.player_ships:
        player.health = math.inf


def run(universe: Universe, seconds: float) -> None:
    for _ in range(round(seconds * 100)):
        universe.step(0.01)


def tick(universe: Universe, director: Director, seconds: float) -> None:
    """Run only the director. Much faster than running everything."""
    for _ in range(round(seconds * 10)):
        universe.time += 0.1
        universe._remove_destroyed()
        director.step(0.1)


def destroy_hostiles(universe: Universe, killer: PlayerShip | None = None) -> None:
    for ship in universe.enemies_of_players():
        ship.last_attacker = killer
        ship.health = 0


def test_classic_is_unchanged() -> None:
    universe, director = create(GameMode.CLASSIC)
    assert type(director) is ClassicDirector
    assert len(universe.ai_ships) == 3
    assert universe.player_ships[0].MAX_SHIELD == PlayerShip.MAX_SHIELD
    destroy_hostiles(universe, universe.player_ships[0])
    run(universe, 0.02)
    assert universe.stats.outcome == "victory"
    assert universe.stats.kills == 3


@pytest.mark.parametrize("budget", [0.5, 1, 5, 20])
def test_recruit_respects_budget(budget: float) -> None:
    pool = ship_pool(Faction.RAIDER)
    for _ in range(50):
        ships = recruit(pool, budget)
        assert ships
        assert len(ships) == 1 or sum(pool[ship] for ship in ships) <= budget


@pytest.mark.parametrize("small", [True, False])
def test_spots_are_free(small: bool) -> None:  # noqa: FBT001
    universe, director = create(GameMode.SURVIVAL, small=small)
    assert isinstance(director, SurvivalDirector)
    player = universe.player_ships[0]
    assert universe.star is not None
    for _ in range(100):
        spot = Pos(player, director.find_spot(player, 2600, 4200))
        assert 2600 * 0.99 <= spot.distance_to(player) <= 4200 * 2
        for disk in [universe.star, *universe.planets]:
            assert spot.distance_to(disk) > disk.radius


def test_survival_waves_and_bosses() -> None:
    universe, director = survival(1)
    make_invincible(universe)
    messages: list[Message] = []
    universe.events.subscribe(Message, messages.append)
    player = universe.player_ships[0]
    boss_waves = set()
    for _ in range(1200):
        tick(universe, director, 0.5)
        if director.boss is not None:
            assert director.boss.IS_BOSS
            boss_waves.add(universe.stats.wave)
        destroy_hostiles(universe, player)
        if universe.stats.wave > 12:
            break
    assert universe.stats.wave > 12
    assert boss_waves == {5, 10}
    assert director.reserves == 2 + 2, "Every boss should give a reserve ship"
    assert universe.stats.score > 10_000
    assert universe.stats.outcome is None
    texts = [message.text for message in messages]
    assert "SURVIVE" in texts, "Messages at the beginning shouldn't get lost"
    assert "WAVE 3" in texts
    assert "BOSS WAVE 5" in texts


def test_survival_never_waits_for_the_last_enemy() -> None:
    universe, director = survival(2)
    make_invincible(universe)
    while not (director.breather == 0 and not director.squads and len(universe.ai_ships) == 1):
        tick(universe, director, 0.2)
        for ship in universe.ai_ships[1:]:
            ship.health = 0
    tick(universe, director, 30)
    assert universe.stats.wave >= 2, "The next wave should start, even if a single enemy survives"


def test_budget_rises_in_waves() -> None:
    _, director = survival()
    budgets = [director.wave_budget(wave) for wave in range(1, 21)]
    assert budgets[3] < budgets[2], "There should be a relaxed wave before the boss"
    assert all(later > earlier for earlier, later in zip(budgets, budgets[5:], strict=False))


def test_every_theme_can_be_planned() -> None:
    universe, director = survival()
    universe.stats.wave = 8
    for theme in THEMES:
        squads = director.plan(theme, 30)
        assert all(squad.types for squad in squads)
        assert {squad.faction for squad in squads} == set(theme.factions)


def test_reserve_ships() -> None:
    universe, director = survival()
    destroyed: list[ShipDestroyed] = []
    universe.events.subscribe(ShipDestroyed, destroyed.append)
    player = universe.player_ships[-1]
    run(universe, 0.05)
    reserves = director.reserves
    for i in range(reserves):
        player.suffer_damage(10_000)
        universe.step(0.01)
        assert player.health == player.MAX_HEALTH
        assert director.reserves == reserves - i - 1
        player.suffer_damage(150)
        universe.step(0.01)
        assert player.health == player.MAX_HEALTH, "The new ship should be protected for a moment"
        run(universe, 3.1)
    assert universe.stats.outcome is None
    player.suffer_damage(10_000)
    universe.step(0.01)
    assert universe.stats.outcome == "defeat"
    assert len([event for event in destroyed if event.ship is player]) == reserves + 1


def test_defeat_needs_all_players_to_die() -> None:
    universe, director = survival(splitscreen=True)
    run(universe, 0.05)
    first, second = universe.player_ships
    director.reserves = 0
    first.suffer_damage(10_000)
    run(universe, 5)
    assert first.health <= 0, "Breathers shouldn't bring back the dead"
    assert universe.stats.outcome is None
    director.reserves = 1
    universe.step(0.01)
    assert first.health == first.MAX_HEALTH, "A new reserve ship should bring back the fallen player"
    run(universe, 3.1)
    for player in (first, second):
        player.suffer_damage(10_000)
    universe.step(0.01)
    assert universe.stats.outcome == "defeat"


def test_hints_are_shown_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(BulletEnemy, "HINT", "Dodge!", raising=False)
    universe, director = survival()
    messages: list[Message] = []
    universe.events.subscribe(Message, messages.append)
    player = universe.player_ships[0]
    for _ in range(3):
        director.spawn([BulletEnemy], player, Vec2(3000, 0))
    make_invincible(universe)
    tick(universe, director, 3)
    assert [message.text for message in messages if "Dodge!" in message.text] == ["Gunner: Dodge!"]


def test_combo_multiplies_and_decays() -> None:
    universe, director = survival()
    run(universe, 0.05)
    player = universe.player_ships[0]
    scores = []
    for _ in range(4):
        config = EnemyConfig(relative_pos=Vec2(3000, 0), target_ship=player)
        enemy = universe.add_enemy(config, BulletEnemy, relative_to=player)
        score = universe.stats.score
        enemy.suffer_damage(1000, player)
        universe._remove_destroyed()
        scores.append(universe.stats.score - score)
    assert universe.stats.combo == 4
    assert scores == [100, 100, 150, 150]
    tick(universe, director, 3)
    assert universe.stats.combo == 4
    tick(universe, director, 5)
    assert universe.stats.combo < 4


def test_friendly_fire_is_punished() -> None:
    universe, _ = survival()
    player = universe.player_ships[0]
    universe.stats.score = 1000
    config = EnemyConfig(relative_pos=Vec2(3000, 0), target_ship=player)
    ally = universe.add_enemy(config, BulletEnemy, relative_to=player)
    ally.faction = Faction.NAVY
    ally.suffer_damage(1000, player)
    universe._remove_destroyed()
    assert universe.stats.score == 800
    assert universe.stats.kills == 0


def test_stragglers_come_back() -> None:
    universe, director = survival()
    run(universe, 0.05)
    player = universe.player_ships[0]
    config = EnemyConfig(relative_pos=Vec2(90_000, 0), relative_vel=Vec2(3000, 0), target_ship=player)
    far = universe.add_enemy(config, BulletEnemy, relative_to=player)
    config = EnemyConfig(relative_pos=Vec2(0, 5500), relative_vel=Vec2(0, 1000), target_ship=player)
    fleeing = universe.add_enemy(config, BulletEnemy, relative_to=player)
    tick(universe, director, 0.4)
    assert far.distance_to(player) < 8500
    assert far.vel_relative_to(player).length() < 500
    tick(universe, director, 3)
    assert fleeing.vel_relative_to(player).dot(fleeing.pos_relative_to(player)) < 0, "It should be pulled back"


def test_removed_ships_dont_count_as_destroyed() -> None:
    universe, director = survival()
    run(universe, 4.5)
    destroyed: list[ShipDestroyed] = []
    universe.events.subscribe(ShipDestroyed, destroyed.append)
    ship = universe.ai_ships[0]
    director.remove(ship)
    run(universe, 0.1)
    assert ship not in universe.ai_ships
    assert not destroyed


@pytest.mark.parametrize("destroy", [True, False])
@pytest.mark.parametrize("encounter_type", SURVIVAL_ENCOUNTERS)
def test_survival_encounters(encounter_type: type[Encounter], destroy: bool) -> None:  # noqa: FBT001
    """Every encounter should end on its own, no matter whether everything gets destroyed."""
    universe, director = survival(4, splitscreen=True)
    make_invincible(universe)
    run(universe, 4.2)
    universe.stats.wave = 6
    director.event_timer = math.inf
    encounter = director.start_encounter(encounter_type)
    if encounter_type is Rival:
        assert isinstance(encounter, Rival)
        encounter.fight = 1
    for i in range(20):
        encounter.objective()
        encounter.markers()
        run(universe, 0.3)
        tick(universe, director, 4.7)
        if destroy and i == 1:
            for ship in list(universe.ai_ships):
                ship.suffer_damage(1e6, universe.player_ships[0])
            for body in universe.bodies:
                body.suffer_damage(1e6)
        if encounter.done:
            break
    assert encounter.done
    assert encounter not in director.encounters or director.encounters == [encounter]


def test_rival_returns() -> None:
    universe, director = survival(5)
    make_invincible(universe)
    run(universe, 4.2)
    universe.stats.wave = 3
    director.event_timer = math.inf
    for fight in (1, 2, 3):
        assert Rival.is_possible(director)
        encounter = director.start_encounter(Rival)
        assert isinstance(encounter, Rival)
        assert encounter.rival.NAME == director.rival_name
        encounter.rival.health = 1
        encounter.step(0.1)
        assert encounter.done == (fight < 3)
        assert not Rival.is_possible(director)
        universe.stats.wave += 3
    encounter.rival.suffer_damage(1000, universe.player_ships[0])
    universe._remove_destroyed()
    assert encounter.done
    assert not Rival.is_possible(director)


@pytest.mark.parametrize("encounter_type", BATTLE_ENCOUNTERS)
def test_battle_encounters(encounter_type: type[Encounter]) -> None:
    universe, director = battle(6)
    make_invincible(universe)
    run(universe, 0.1)
    director.event_timer = math.inf
    if encounter_type is Defection:
        director.foe.tickets = 0
        assert Defection.is_possible(director)
    before = len(director.fleet(director.ally))
    encounter = director.start_encounter(encounter_type)
    if encounter_type is Defection:
        assert len(director.fleet(director.ally)) == before + 2
    for _ in range(100):
        encounter.objective()
        encounter.markers()
        for side in director.sides:
            side.tickets = 50
        tick(universe, director, 1)
        if encounter.done:
            break
    assert encounter.done
    assert universe.stats.outcome is None


@pytest.mark.parametrize("player_wins", [True, False])
def test_battle_has_an_end(player_wins: bool) -> None:  # noqa: FBT001
    universe, director = battle(7)
    make_invincible(universe)
    run(universe, 0.1)
    assert director.strength(director.ally) == pytest.approx(1, abs=0.05)
    loser = director.foe if player_wins else director.ally
    for _ in range(300):
        for ship in director.fleet(loser):
            ship.health = 0
        tick(universe, director, 1)
        if universe.stats.outcome is not None:
            break
    assert universe.stats.outcome == ("victory" if player_wins else "defeat")
    assert not director.fleet(loser)


def test_player_costs_tickets_in_battle() -> None:
    universe, director = battle(8)
    run(universe, 0.05)
    player = universe.player_ships[0]
    tickets = director.ally.tickets
    player.suffer_damage(10_000)
    universe.step(0.01)
    assert player.health == player.MAX_HEALTH
    assert director.ally.tickets == tickets - director.PLAYER_TICKETS
    director.ally.tickets = 0
    run(universe, 3.1)
    director.ally.tickets = 0
    player.suffer_damage(10_000)
    universe.step(0.01)
    assert universe.stats.outcome == "defeat"


@pytest.mark.parametrize("splitscreen", [False, True])
def test_spectators_only_watch(splitscreen: bool) -> None:  # noqa: FBT001
    universe, director = create(GameMode.SPECTATE, 9, splitscreen=splitscreen)
    assert isinstance(director, SpectateDirector)
    shots: list[ShotFired] = []
    universe.events.subscribe(ShotFired, shots.append)
    for i in range(20 * 100):
        for player in universe.player_ships:
            player.shooting = player.releasing_flares = player.boost = True
        universe.step(0.01)
        if i > 500 and i % 100 == 0:
            for player in universe.player_ships:
                assert min(player.distance_to(ship) for ship in universe.ai_ships) < 2500
    assert not any(isinstance(shot.ship, PlayerShip) for shot in shots)
    assert not any(isinstance(ship.target, PlayerShip) for ship in universe.ai_ships)
    assert all(player.health == math.inf for player in universe.player_ships)
    first, second = director.sides
    assert are_hostile(first.faction, second.faction)


def test_spectated_battles_restart() -> None:
    universe, director = create(GameMode.SPECTATE, 10)
    assert isinstance(director, SpectateDirector)
    for _ in range(400):
        if director.sides:
            for ship in director.fleet(director.foe):
                ship.health = 0
        tick(universe, director, 1)
        if sum(director.wins.values()) == 2:
            break
    assert sum(director.wins.values()) == 2
    assert "Wins" in universe.stats.objective
    assert universe.stats.outcome is None


def test_dedicated_bosses_are_used(monkeypatch: pytest.MonkeyPatch) -> None:
    class Boss(BulletEnemy):
        IS_BOSS = True
        MAX_HEALTH = 1000
        FACTION = Faction.PIRATE

    monkeypatch.setattr(director_module, "PIRATE_BOSSES", [Boss])
    universe, director = survival()
    run(universe, 0.05)
    player = universe.player_ships[0]
    first, _ = director.spawn_boss(player, Vec2(3000, 0), 0)
    assert type(first) is Boss
    assert first.health == 1000
    second, _ = director.spawn_boss(player, Vec2(3000, 500), 1)
    assert type(second) is Boss
    assert second.health > 1000
    assert threat_of(second) == director_module.BOSS_THREAT


@pytest.mark.parametrize("mode", [GameMode.SURVIVAL, GameMode.BATTLE])
def test_splitscreen_with_everything(mode: GameMode) -> None:
    universe, _ = create(mode, 11, splitscreen=True)
    make_invincible(universe)
    run(universe, 25)
    assert universe.ai_ships
    assert universe.stats.objective
