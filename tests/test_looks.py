"""Tests for how the integrated game looks and explains itself: camera, hud, and the main loop."""

import asyncio
import os
from collections import defaultdict
from collections.abc import Iterator
from itertools import pairwise
from pathlib import Path
from typing import Any

import pygame
import pytest
from pygame import Color
from pygame.math import Vector2 as Vec2

import hud as hud_module
import main
import sounds
from camera import Camera
from director import BattleDirector, NoArsenal, SpectateDirector
from events import Message, PickupCollected, ShotFired
from hud import CONTROLS_FADE_SECONDS, CONTROLS_SECONDS, MAX_FEED_MESSAGES, HudSystem, TextRenderer, key_hints, key_name
from main import Game
from pirates import RADIO_COLOR
from projectiles import Bullet
from ship import (
    BulletEnemy,
    EnemyConfig,
    PlayerConfig,
    PlayerShip,
    ShipInputAbsolute,
    ShipInputTank,
    ThrustState,
)
from universe import GameMode, Universe, UniverseOptions


@pytest.fixture(autouse=True)
def _headless(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setitem(os.environ, "SDL_VIDEODRIVER", "dummy")
    monkeypatch.setitem(os.environ, "SDL_AUDIODRIVER", "dummy")
    pygame.display.init()
    pygame.font.init()
    yield
    pygame.quit()


class Boss(BulletEnemy):
    NAME = 'Dread Admiral Quasar "Unpaid Parking" Rackham (deceased)'
    IS_BOSS = True


def make(size: tuple[int, int] = (1700, 1000)) -> tuple[Universe, PlayerShip, HudSystem, Camera]:
    universe = Universe(300, 1000)
    player = universe.add_player(PlayerConfig(relative_pos=Vec2(5000, 0)))
    hud = HudSystem(universe)
    universe.add_system(hud)
    return universe, player, hud, Camera(pygame.Surface(size), player, 0.5)


def add_enemy(universe: Universe, pos: Vec2, kind: type[BulletEnemy] = BulletEnemy) -> BulletEnemy:
    player = universe.player_ships[0]
    return universe.add_enemy(EnemyConfig(relative_pos=pos, target_ship=player), kind, relative_to=player)


def draw_texts(
    monkeypatch: pytest.MonkeyPatch, hud: HudSystem, camera: Camera, player: PlayerShip
) -> list[tuple[str, pygame.Rect]]:
    """Draw the hud, and return all texts and where they are."""
    texts = []
    original = TextRenderer.draw

    def draw(self: TextRenderer, surface: pygame.Surface, text: str, *args: Any, **kwargs: Any) -> pygame.Rect:  # noqa: ANN401
        rect = original(self, surface, text, *args, **kwargs)
        texts.append((text, rect))
        return rect

    with monkeypatch.context() as patch:
        patch.setattr(TextRenderer, "draw", draw)
        hud.draw_hud(camera, player)
    return texts


# Camera


@pytest.mark.parametrize("size", [(1700, 1000), (850, 1000)])
@pytest.mark.parametrize("distance", [300, 1000, 5000, 50_000])
def test_ships_are_never_tiny(size: tuple[int, int], distance: float) -> None:
    universe, _player, _hud, camera = make(size)
    enemy = add_enemy(universe, Vec2(distance, 0))
    camera.subjects = [enemy]
    camera.target = enemy
    camera.nearest_object = enemy
    camera.step()
    assert 0.3 < camera.zoom <= 0.9


@pytest.mark.parametrize("size", [(1700, 1000), (850, 1000)])
@pytest.mark.parametrize("angle", [0, 45, 90, 200])
@pytest.mark.parametrize("distance", [300, 800, 1250])
def test_close_target_is_visible_despite_distractions(size: tuple[int, int], angle: float, distance: float) -> None:
    universe, player, _hud, camera = make(size)
    enemy = add_enemy(universe, Vec2(distance, 0).rotate(angle))
    # Something very close would otherwise make the camera zoom in
    buddy = add_enemy(universe, Vec2(-60, 0).rotate(angle))
    camera.subjects = [enemy, buddy]
    camera.target = enemy
    camera.step()
    assert camera.sees(enemy)
    assert camera.sees(player)


def test_camera_does_not_jump_when_the_target_gets_too_far_away() -> None:
    universe, _player, _hud, camera = make()
    camera.step()
    zooms = []
    for distance in range(500, 5000, 20):
        camera.target = add_enemy(universe, Vec2(0, distance))
        camera.step(1000)
        zooms.append(camera.zoom)
    assert all(0.9 < a / b < 1.1 for a, b in pairwise(zooms))
    assert min(zooms) == pytest.approx(0.4, rel=0.01)
    assert zooms[-1] == pytest.approx(0.5), "It's too far away to matter"


# Hud


def test_arrows_do_not_overlap(monkeypatch: pytest.MonkeyPatch) -> None:
    universe, player, hud, camera = make((850, 1000))
    for i in range(4):
        add_enemy(universe, Vec2(8000 + 200 * i, 100 * i))
    add_enemy(universe, Vec2(8000, -3000))
    for i in range(3):
        ally = add_enemy(universe, Vec2(9000, 100 * i))
        ally.faction = player.faction
    camera.step()
    texts = [(text, rect) for text, rect in draw_texts(monkeypatch, hud, camera, player) if text.endswith("k")]
    assert any(text.startswith("4x ") for text, _ in texts), "Close arrows are merged"
    assert len(texts) >= 3
    for i, (_, rect) in enumerate(texts):
        assert rect.collidelist([other for _, other in texts[i + 1 :]]) == -1


def test_arrows_flash_when_shot_at() -> None:
    universe, player, hud, camera = make()
    enemy = add_enemy(universe, Vec2(9000, 0))
    camera.step()
    drawn = []
    original = hud._draw_indicator
    hud._draw_indicator = lambda view, indicator: (drawn.append(indicator), original(view, indicator))  # type: ignore[method-assign, assignment, func-returns-value]
    hud.draw_hud(camera, player)
    universe.events.emit(ShotFired(enemy, Bullet(enemy, Vec2(0, 0), Vec2(0, 0), Color("red"))))
    hud.draw_hud(camera, player)
    assert [indicator.flashing for indicator in drawn] == [False, True]


@pytest.mark.parametrize("size", [(1700, 1000), (850, 1000)])
def test_long_texts_stay_in_their_place(monkeypatch: pytest.MonkeyPatch, size: tuple[int, int]) -> None:
    universe, player, hud, camera = make(size)
    add_enemy(universe, Vec2(900, 0), Boss)
    universe.stats.objective = "Destroy the extraordinarily annoying flagship: 59s  |  Reserve ships: 2"
    universe.events.emit(Message(f"Pirate flagship approaching: {Boss.NAME}!", big=True))
    universe.events.emit(Message("A long message about something that's not that important " * 3))
    camera.step()
    texts = draw_texts(monkeypatch, hud, camera, player)
    screen = pygame.Rect((0, 0), size)
    assert all(screen.contains(rect) for _, rect in texts)
    boss_name = next(rect for text, rect in texts if text == Boss.NAME.upper())
    score_right = 0.28 * size[0] + 14
    minimap_left = size[0] - 14 - 210 * (1 if size[0] > 1200 else 0.8)
    assert score_right < boss_name.left < boss_name.right < minimap_left


def test_pickups_are_shown_at_the_ship_instead_of_in_the_feed(monkeypatch: pytest.MonkeyPatch) -> None:
    universe, player, hud, camera = make()
    other = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 5000)))
    for name in "ABCDEF":
        universe.events.emit(PickupCollected(player, name, Color("green")))
        universe.events.emit(Message(f"Got {name}", Color("green"), 2.0))
    universe.events.emit(PickupCollected(player, "Loot", Color("green")))
    universe.events.emit(Message("Unrelated", Color("red")))
    assert [shown.text() for shown in hud._feed] == ["Unrelated"]
    camera.step()
    texts = [text for text, _ in draw_texts(monkeypatch, hud, camera, player)]
    assert "Got F" in texts
    assert "Got A" not in texts, "Not too many at once"
    other_camera = Camera(pygame.Surface((1700, 1000)), other, 0.5)
    other_camera.step()
    assert "Got F" not in [text for text, _ in draw_texts(monkeypatch, hud, other_camera, other)]


def test_chatter_does_not_displace_information() -> None:
    universe, _player, hud, _camera = make()
    for i in range(3):
        universe.events.emit(Message(f"Captain {i}: Arrr", RADIO_COLOR))
    assert [shown.text() for shown in hud._feed] == ["Captain 2: Arrr"]
    important = [f"Important {i}" for i in range(MAX_FEED_MESSAGES)]
    for text in important:
        universe.events.emit(Message(text))
    universe.events.emit(Message("Captain 3: Arrr", RADIO_COLOR))
    assert [shown.text() for shown in hud._feed] == important


def test_announcements_do_not_repeat_each_other() -> None:
    universe, _player, hud, _camera = make()
    for text in ("Flagship approaching: Bob!", "Bob", "WAVE 1", "WAVE 10"):
        universe.events.emit(Message(text, big=True))
    assert [shown.text() for shown in hud._announcements] == ["Flagship approaching: Bob!", "WAVE 10"]


def test_special_ability_is_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    options = UniverseOptions(small=True, sound=False, use_dvorak=False)
    universe, players = Universe.from_options(options)
    hud = next(system for system in universe.systems if isinstance(system, HudSystem))
    camera = Camera(pygame.Surface((1700, 1000)), players[0], 0.5)
    camera.step()
    texts = [text for text, _ in draw_texts(monkeypatch, hud, camera, players[0])]
    assert "EMP" in texts
    assert "[V]" in texts


# Controls


@pytest.mark.parametrize("input_type", [ShipInputTank, ShipInputAbsolute])
def test_key_hints_disappear_once_used(
    monkeypatch: pytest.MonkeyPatch, input_type: type[ShipInputTank | ShipInputAbsolute]
) -> None:
    universe, player, hud, camera = make()
    player.ship_input = input_type.wasd()
    labels = {hint.label for hint in key_hints(player)}
    assert {"Fly", "Shoot", "Boost", "EMP", "Flares"} <= labels
    camera.step()
    shown = {text for text, _ in draw_texts(monkeypatch, hud, camera, player)}
    assert labels <= shown
    assert "Space" in shown

    player.shooting = True
    hud.step(0.01)
    player.shooting = False
    hud.step(CONTROLS_FADE_SECONDS)
    shown = {text for text, _ in draw_texts(monkeypatch, hud, camera, player)}
    assert "Shoot" not in shown
    assert "Boost" in shown

    universe.time = CONTROLS_SECONDS
    assert "Boost" not in {text for text, _ in draw_texts(monkeypatch, hud, camera, player)}


@pytest.mark.parametrize(
    ("ship_input", "label", "names"),
    [
        (ShipInputTank.arrows(), "Turn", ["Left", "Right"]),
        (ShipInputTank.arrows(), "Shoot", ["Enter"]),
        (ShipInputAbsolute.arrows(), "Fly", ["Left", "Up", "Down", "Right"]),
    ],
)
def test_key_hints_show_the_real_keys(
    ship_input: ShipInputTank | ShipInputAbsolute, label: str, names: list[str]
) -> None:
    _universe, player, _hud, _camera = make()
    player.ship_input = ship_input
    assert [key_name(key) for hint in key_hints(player) if hint.label == label for key in hint.keys] == names


# Spectating


def test_spectators_see_the_battle(monkeypatch: pytest.MonkeyPatch) -> None:
    options = UniverseOptions(mode=GameMode.SPECTATE, small=True, sound=False)
    universe, (player,) = Universe.from_options(options)
    camera = Camera(pygame.Surface((1700, 1000)), player, 0.5)
    for _ in range(700):
        universe.step(0.01)
    hud = next(system for system in universe.systems if isinstance(system, HudSystem))
    director = next(system for system in universe.systems if isinstance(system, SpectateDirector))
    assert isinstance(player.arsenal, NoArsenal)
    victim = universe.ai_ships[0]
    killer = next(ship for ship in universe.ai_ships if ship.is_hostile_to(victim))
    victim.last_attacker = killer
    victim.health = 0
    universe.step(0.01)
    camera.step()
    texts = [text for text, _ in draw_texts(monkeypatch, hud, camera, player)]
    for unwanted in ("HULL", "FUEL", "BOOST", "FLARES", "EMP", "Shoot"):
        assert unwanted not in texts
    for side in director.sides:
        assert any(text.startswith(side.name.upper()) for text in texts)
    assert any(f"destroyed {victim.NAME}" in shown.text().replace("  ", " ") for shown in hud._feed)


def test_battle_bar_replaces_the_text(monkeypatch: pytest.MonkeyPatch) -> None:
    options = UniverseOptions(mode=GameMode.BATTLE, small=True, sound=False)
    universe, (player,) = Universe.from_options(options)
    for _ in range(50):
        universe.step(0.01)
    hud = next(system for system in universe.systems if isinstance(system, HudSystem))
    director = next(system for system in universe.systems if isinstance(system, BattleDirector))
    assert director.objective() in universe.stats.objective
    camera = Camera(pygame.Surface((850, 1000)), player, 0.5)
    view = hud._view(camera, player)
    assert not hud._objective_rows(view, 300)
    camera.step()
    assert any(text.startswith("NAVY") for text, _ in draw_texts(monkeypatch, hud, camera, player))


# Main loop


def press(key: int) -> None:
    pygame.event.post(pygame.event.Event(pygame.KEYDOWN, key=key))


@pytest.mark.parametrize("mode", list(GameMode))
@pytest.mark.parametrize("splitscreen", [False, True])
def test_every_mode_can_be_played(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    mode: GameMode,
    splitscreen: bool,  # noqa: FBT001
) -> None:
    held: defaultdict[int, bool] = defaultdict(bool)
    monkeypatch.setattr(pygame.key, "get_pressed", lambda: held)
    monkeypatch.setattr(main, "BRIEFING_SECONDS", 1000)
    game = Game(tmp_path / "scores.json")
    game.options = UniverseOptions(
        mode=mode, small=True, splitscreen=splitscreen, sound=False, invincible=True, use_dvorak=False
    )

    async def frames(n: int) -> None:
        for _ in range(n):
            await asyncio.sleep(0)

    async def play() -> None:
        async with asyncio.timeout(30):
            was_muted = sounds.is_muted()
            press(pygame.K_F4)
            await frames(3)
            assert sounds.is_muted() != was_muted
            press(pygame.K_F4)
            press(pygame.K_RETURN)
            while game.universe is None:
                await frames(1)
            universe = game.universe
            await frames(3)
            if mode != GameMode.SPECTATE:
                assert universe.time == 0, "There's time to read what to do"
                press(pygame.K_SPACE)
            shots: list[ShotFired] = []
            universe.events.subscribe(ShotFired, shots.append)
            for player in universe.player_ships:
                held[player.ship_input.shoot] = held[player.ship_input.thruster_forward] = True  # type: ignore[attr-defined]
            while universe.time < 0.4:
                await frames(1)
            for player in universe.player_ships:
                is_flying = player.thrust_state == ThrustState.FORWARD
                assert is_flying == (mode != GameMode.SPECTATE)
                assert any(shot.ship is player for shot in shots) == (mode != GameMode.SPECTATE)
        pygame.event.post(pygame.event.Event(pygame.QUIT))

    async def both() -> None:
        async with asyncio.TaskGroup() as group:
            group.create_task(game.run())
            group.create_task(play())

    asyncio.run(both())


def test_briefings_fit_on_screen() -> None:
    font = TextRenderer().font(34)
    for mode, text in main.BRIEFINGS.items():
        assert mode in GameMode
        assert font.size(text)[0] < main.SCREEN_SIZE.x - 100


def test_players_look_different_from_each_other() -> None:
    _universe, players = Universe.from_options(UniverseOptions(splitscreen=True, sound=False))
    main.prepare_players(players)
    assert players[0].color != players[1].color
    assert all(player.forward.length() == pytest.approx(1) for player in players)
    assert players[0].color not in main.PLAYER_COLORS[1:]
    assert hud_module.FACTION_COLORS[players[0].faction].g > 200
