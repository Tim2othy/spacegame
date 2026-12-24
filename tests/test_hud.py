import asyncio
import os
from collections.abc import Callable, Coroutine, Iterator
from pathlib import Path
from typing import Any

import pygame
import pytest
from pygame import Color
from pygame.math import Vector2 as Vec2

import main
from camera import Camera
from events import Message, ProjectileHit
from hud import HudSystem, TextRenderer, create_vignette
from main import BestScores, Choice, Game, control_players, describe_controls, ship_inputs
from physics import RotationState
from pirates import PirateSkiff
from projectiles import Missile
from ship import Arsenal, BulletEnemy, EnemyConfig, PlayerConfig, PlayerShip, ShipInputTank
from universe import GameMode, Universe, UniverseOptions


@pytest.fixture(autouse=True)
def _headless(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setitem(os.environ, "SDL_VIDEODRIVER", "dummy")
    monkeypatch.setitem(os.environ, "SDL_AUDIODRIVER", "dummy")
    pygame.display.init()
    pygame.font.init()
    yield
    pygame.quit()


class PirateBoss(PirateSkiff):
    NAME = "Captain Test"
    IS_BOSS = True
    MAX_SHIELD = 50


class NamedArsenal(Arsenal):
    def handle_shooting(self, player: PlayerShip, dt: float) -> None:
        pass

    def label(self) -> str:
        return "Test Gun"


def make_battle(size: tuple[int, int] = (850, 1000)) -> tuple[Universe, PlayerShip, HudSystem, Camera]:
    universe = Universe(300, 1000)
    player = universe.add_player(PlayerConfig(relative_pos=Vec2(5000, 0)))
    hud = HudSystem(universe)
    universe.add_system(hud)
    return universe, player, hud, Camera(pygame.Surface(size), player, 0.5)


def shown_texts(monkeypatch: pytest.MonkeyPatch, hud: HudSystem, camera: Camera, player: PlayerShip) -> list[str]:
    texts = []
    original = TextRenderer.render

    def render(self: TextRenderer, text: str, size: int, color: Color) -> pygame.Surface:
        texts.append(text)
        return original(self, text, size, color)

    monkeypatch.setattr(TextRenderer, "render", render)
    camera.step()
    hud.draw_hud(camera, player)
    return texts


@pytest.mark.parametrize("size", [(1700, 1000), (850, 1000), (100, 80)])
@pytest.mark.parametrize("health", [100, 10, 0, -50, float("inf")])
def test_draws_a_busy_battle(size: tuple[int, int], health: float) -> None:
    universe, player, hud, camera = make_battle(size)
    universe.add_planets(5)
    for i, enemy_type in enumerate((BulletEnemy, PirateSkiff, PirateBoss)):
        config = EnemyConfig(relative_pos=Vec2(300 + 5000 * i, 100), target_ship=player)
        enemy = universe.add_enemy(config, enemy_type, relative_to=player)
        enemy.suffer_damage(20)
        missile = Missile(player, Vec2(-1000, 3000 * i), Vec2(0, 0), Color("red"), player)
        enemy.launch(missile)
        universe.events.emit(ProjectileHit(player, missile))
    player.health = health
    player.status_effects = {"cloak": 2.0, "forever": float("inf")}
    universe.stats.combo = 3
    universe.stats.objective = "Survive " * 20
    for big in (True, False):
        universe.events.emit(Message("Hello " * 40, big=big))
    camera.step()
    hud.draw_hud(camera, player)
    hud.step(0.01)
    hud.draw_hud(camera, player)


def test_shows_information(monkeypatch: pytest.MonkeyPatch) -> None:
    universe, player, hud, camera = make_battle()
    universe.add_enemy(EnemyConfig(relative_pos=Vec2(9000, 0), target_ship=player), PirateBoss, relative_to=player)
    universe.stats.score = 12345
    universe.stats.wave = 7
    universe.stats.objective = "Win"
    player.arsenal = NamedArsenal()
    player.status_effects["cloak"] = 2.0
    universe.events.emit(Message("Hi!"))
    texts = shown_texts(monkeypatch, hud, camera, player)
    for expected in ("12,345", "Win", "Test Gun", "Cloak", "2.0s", "Hi!", "9.0k"):
        assert expected in texts
    assert any("Wave 7" in text for text in texts)
    # Pirates may add a random nickname
    assert any(text.startswith("CAPTAIN TEST") for text in texts)


def test_does_not_reveal_cloaked_enemies(monkeypatch: pytest.MonkeyPatch) -> None:
    universe, player, hud, camera = make_battle()
    config = EnemyConfig(relative_pos=Vec2(9000, 0), target_ship=player)
    enemy = universe.add_enemy(config, BulletEnemy, relative_to=player)
    enemy.targetable = False
    assert "9.0k" not in shown_texts(monkeypatch, hud, camera, player)


def test_messages_expire_and_repetitions_are_merged() -> None:
    universe, _player, hud, _camera = make_battle()
    for _ in range(3):
        universe.events.emit(Message("Same", seconds=1))
    universe.events.emit(Message("Other", seconds=5))
    assert [shown.text() for shown in hud._feed] == ["Same (x3)", "Other"]
    for _ in range(130):
        hud.step(0.01)
    assert [shown.text() for shown in hud._feed] == ["Other"]


def test_text_cache_is_bounded() -> None:
    text = TextRenderer()
    for i in range(text.MAX_ENTRIES + 50):
        text.render(str(i), 20, Color("white"))
    assert len(text._texts) == text.MAX_ENTRIES


def test_vignette_leaves_the_middle_empty() -> None:
    parts = create_vignette((400, 300), 1.0)
    surface = pygame.Surface((400, 300))
    for part, pos in parts:
        surface.blit(part, pos, special_flags=pygame.BLEND_RGB_ADD)
    assert surface.get_at((200, 150))[:3] == (0, 0, 0)
    assert surface.get_at((0, 0)).r > 150


@pytest.mark.parametrize("splitscreen", [False, True])
@pytest.mark.parametrize("dvorak", [False, True])
@pytest.mark.parametrize("tank", [False, True])
def test_menu_shows_the_actual_controls(splitscreen: bool, dvorak: bool, tank: bool) -> None:  # noqa: FBT001
    options = UniverseOptions(
        splitscreen=splitscreen, use_dvorak=dvorak, use_tank_controls=tank, sound=False, mode=GameMode.CLASSIC
    )
    _universe, players = Universe.from_options(options)
    assert [player.ship_input for player in players] == ship_inputs(options)


def test_turn_labels() -> None:
    controls = dict(describe_controls(ShipInputTank.arrows()))
    assert controls["Turn right"] == "Right"
    assert controls["Turn left"] == "Left"
    # The y-axis points down, so positive angles are clockwise.
    _universe, player, _hud, _camera = make_battle()
    player.rotation_state = RotationState.LEFT
    player.step(0.01)
    assert player.angular_velocity > 0


def test_options_have_texts() -> None:
    options = UniverseOptions()
    for name in vars(options):
        assert name in main.OPTION_TEXTS
        assert main.option_description(options, name)
    for mode in GameMode:
        assert mode in main.MODE_DESCRIPTIONS


def test_best_scores(tmp_path: Path) -> None:
    path = tmp_path / "some" / "folder" / "scores.json"
    scores = BestScores(path)
    assert scores.record(GameMode.SURVIVAL, 100)
    assert not scores.record(GameMode.SURVIVAL, 50)
    assert BestScores(path).best(GameMode.SURVIVAL) == 100
    assert BestScores(path).best(GameMode.CLASSIC) == 0


@pytest.mark.parametrize("content", ["", "{", "[1]", '{"SURVIVAL": "many"}', "\x00"])
def test_broken_scores_file(tmp_path: Path, content: str) -> None:
    path = tmp_path / "scores.json"
    path.write_text(content)
    assert BestScores(path).best(GameMode.SURVIVAL) == 0


def test_unwritable_scores_file(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("")
    scores = BestScores(tmp_path / "file" / "scores.json")
    assert scores.record(GameMode.SURVIVAL, 100)
    assert scores.best(GameMode.SURVIVAL) == 100
    assert BestScores(None).record(GameMode.SURVIVAL, 1)


def test_wrecks_cannot_be_controlled_or_repaired() -> None:
    _universe, player, _hud, _camera = make_battle()
    player.health = -5
    player.shooting = True
    control_players([player], pygame.key.get_pressed())
    for _ in range(300):
        player.step(0.01)
    assert not player.projectiles
    assert player.health <= 0


def press(key: int) -> None:
    pygame.event.post(pygame.event.Event(pygame.KEYDOWN, key=key))


async def until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(20):
        while not condition():
            await asyncio.sleep(0)


def drive(game: Game, script: Callable[[], Coroutine[Any, Any, None]]) -> None:
    """Run `game` while `script` plays it. The script has to close the window."""

    async def both() -> None:
        async with asyncio.timeout(60), asyncio.TaskGroup() as group:
            group.create_task(game.run())
            group.create_task(script())

    asyncio.run(both())


def test_menu_game_pause_end_restart(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(main, "ENDING_SECONDS", 0.2)
    monkeypatch.setattr(main, "INPUT_LOCK_SECONDS", 0.2)
    game = Game(tmp_path / "scores.json")
    dialogs: list[str] = []
    original = game._show_dialog

    async def show_dialog(title: str, *args: Any, **kwargs: Any) -> Choice:  # noqa: ANN401
        dialogs.append(title)
        choice = await original(title, *args, **kwargs)
        dialogs.append(choice.name)
        return choice

    monkeypatch.setattr(game, "_show_dialog", show_dialog)

    async def next_universe(old: Universe | None) -> Universe:
        await until(lambda: game.universe is not old)
        assert game.universe is not None
        return game.universe

    async def script() -> None:
        # Down to "small", and turn it on
        press(pygame.K_DOWN)
        press(pygame.K_RIGHT)
        await until(lambda: game.options.small)
        game.options.sound = False
        game.options.mode = GameMode.CLASSIC
        press(pygame.K_RETURN)
        first = await next_universe(None)
        await until(lambda: first.time > 0.1)

        press(pygame.K_ESCAPE)
        await until(lambda: dialogs == ["PAUSED"])
        paused_at = first.time
        for _ in range(10):
            await asyncio.sleep(0)
        assert first.time == paused_at
        press(pygame.K_p)
        await until(lambda: first.time > paused_at)

        press(pygame.K_p)
        press(pygame.K_DOWN)
        await until(lambda: len(dialogs) == 3)
        press(pygame.K_DOWN)
        press(pygame.K_RETURN)
        second = await next_universe(first)
        assert dialogs[-1] == "RESTART"

        second.stats.score = 500
        second.player_ships[0].suffer_damage(10_000)
        await until(lambda: dialogs[-1] == "DEFEAT")
        press(pygame.K_RETURN)  # Too early
        for _ in range(3):
            await asyncio.sleep(0)
        assert dialogs[-1] == "DEFEAT"
        await asyncio.sleep(0)
        await until(lambda: dialogs[-1] != "DEFEAT" or press(pygame.K_r) is not None)
        third = await next_universe(second)
        assert game.scores.best(GameMode.CLASSIC) >= 500

        third.stats.outcome = "victory"
        await until(lambda: dialogs[-1] == "VICTORY")
        await until(lambda: dialogs[-1] != "VICTORY" or press(pygame.K_m) is not None)
        assert dialogs[-1] == "MENU"
        pygame.event.post(pygame.event.Event(pygame.QUIT))

    drive(game, script)
