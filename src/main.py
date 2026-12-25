"""Staging-grounds for the game."""

from __future__ import annotations

import asyncio
import json
import os
import platform
import random
import sys
from dataclasses import dataclass, fields
from enum import Enum, auto
from pathlib import Path
from typing import TYPE_CHECKING

import pygame
from pygame import Color, Rect, Surface

import sounds
from camera import Camera
from hud import DIM_COLOR, SCORE_COLOR, TEXT_COLOR, WARNING_COLOR, TextRenderer, key_name
from physics import RotationState, ThrustState
from profiler import global_profiler
from ship import ShipInputAbsolute, ShipInputTank
from universe import GameMode, Universe, UniverseOptions

if TYPE_CHECKING:
    from collections.abc import Sequence

    from events import GameStats
    from ship import PlayerShip, ShipInput

SCREEN_SIZE = pygame.math.Vector2(1700, 1000)
STEP_SECONDS = 0.01
MAX_FRAME_SECONDS = 0.05  # If the computer is too slow, the game slows down instead of simulating in huge steps
MAX_FPS = 120
MENU_FPS = 60
IS_WEB = sys.platform == "emscripten"

ENDING_SECONDS = 2.0
"""How long the game goes on, in slow motion, after it's been won or lost."""
ENDING_TIME_SCALE = 0.3
INPUT_LOCK_SECONDS = 0.7
"""How long the end screen ignores keys. The player was probably still pressing some when the game ended."""

BRIEFING_SECONDS = 5.0
"""How long a game waits for the first key at most, so that new players can read what to do."""

BACKGROUND_COLOR = Color(5, 7, 14)
SELECTED_COLOR = Color(120, 220, 255)
VICTORY_COLOR = Color(120, 255, 170)
PLAYER_COLORS = (Color(130, 255, 180), Color(255, 205, 90))
"""The first one is also the color of players in the hud. Enemies are red or purple, and allies are blue."""
CONFIRM_KEYS = (pygame.K_RETURN, pygame.K_KP_ENTER, pygame.K_SPACE)

OPTION_TEXTS = {
    "mode": ("Game mode", ""),
    "small": ("Small solar system", "A smaller star with fewer and smaller planets, so everything is closer together."),
    "splitscreen": ("Two players", "Splitscreen for two players on one keyboard. Each gets half of the screen."),
    "invincible": ("Invincible", "You can't die. Good for looking around, but your score won't be remembered."),
    "use_dvorak": ("Dvorak keys", "Use keys that lie well on a Dvorak keyboard. Has no effect with two players."),
    "use_tank_controls": (
        "Tank controls",
        "On: Two keys turn the ship, two are for its engines. Off: Press the direction you want to fly to.",
    ),
    "hazards": ("Hazards", "Asteroids, black holes, wormholes, nebulae to hide in, and solar flares to hide from."),
    "sound": ("Sound", "Pew pew. (In space, only you can hear it.)"),
}
"""Name and description of each of the fields of `UniverseOptions`."""

MODE_DESCRIPTIONS = {
    GameMode.CLASSIC: "The original: One gunner, one rocketeer and one missileer. Destroy all of them.",
    GameMode.SURVIVAL: "Enemies come in waves that keep getting stronger. How long can you last?",
    GameMode.BATTLE: "Two fleets, one solar system. Help your side to win the battle.",
    GameMode.SPECTATE: "Lean back and watch others blow each other up.",
}

BRIEFINGS = {
    GameMode.CLASSIC: "Destroy all three enemies. Arrows at the edge of the screen point at them.",
    GameMode.SURVIVAL: "Survive wave after wave. Arrows at the edge of the screen point at your enemies.",
    GameMode.BATTLE: "Blue ships are on your side. Destroy the others!",
}
"""What's shown at the start of a game."""

ACTION_LABELS = {
    # The left thruster is on the ship's left side, so it turns the ship to the right.
    "thruster_L": "Turn right",
    "thruster_R": "Turn left",
    "thruster_forward": "Fly forward",
    "thruster_backward": "Fly backward",
    "north": "Fly up",
    "west": "Fly left",
    "south": "Fly down",
    "east": "Fly right",
    "shoot": "Shoot",
    "release_flares": "Flares (distract missiles)",
    "boost": "Boost",
    "cycle_weapon": "Next weapon",
    "special": "EMP (stuns, stops bullets)",
}
"""What the fields of the ship-inputs do."""

GENERAL_CONTROLS = [("Pause", "P / Escape"), ("Show fps", "F3"), ("Mute", "F4")]


class QuitGame(Exception):  # noqa: N818
    """The player closed the window."""


class Choice(Enum):
    """What to do next, after the game was paused or ended."""

    RESUME = auto()
    RESTART = auto()
    MENU = auto()


@dataclass
class DialogEntry:
    """Something to choose in a dialog."""

    label: str
    choice: Choice
    shortcuts: tuple[int, ...]


def ship_inputs(options: UniverseOptions) -> list[ShipInput]:
    """Return the controls every player will have, see `Universe.from_options`."""
    input_type = ShipInputTank if options.use_tank_controls else ShipInputAbsolute
    if options.splitscreen:
        return [input_type.arrows(), input_type.wasd()]
    return [input_type.dvorak() if options.use_dvorak else input_type.arrows()]


def describe_controls(ship_input: ShipInput) -> list[tuple[str, str]]:
    """Return pairs of an action and the key for it."""
    return [
        (ACTION_LABELS.get(f.name, f.name.replace("_", " ").capitalize()), key_name(getattr(ship_input, f.name)))
        for f in fields(ship_input)  # type: ignore[arg-type]
        if not f.name.startswith("_")
    ]


def option_label(value: bool | Enum) -> str:
    """Return how an option's value is displayed in the menu."""
    if isinstance(value, Enum):
        return str(value.value)
    return "On" if value else "Off"


def option_name(name: str) -> str:
    """Return how an option is called in the menu."""
    return OPTION_TEXTS[name][0] if name in OPTION_TEXTS else name.replace("_", " ").capitalize()


def option_description(options: UniverseOptions, name: str) -> str:
    """Return a sentence about an option, given what's currently selected."""
    if name == "mode":
        return MODE_DESCRIPTIONS.get(options.mode, "")
    return OPTION_TEXTS.get(name, ("", ""))[1]


def change_option(options: UniverseOptions, name: str, step: int) -> None:
    """Switch the option to its next or previous value."""
    old_value = getattr(options, name)
    if isinstance(old_value, Enum):
        values = list(type(old_value))
        setattr(options, name, values[(values.index(old_value) + step) % len(values)])
    else:
        setattr(options, name, not old_value)


def default_scores_path() -> Path | None:
    """Return where to remember scores, or None if that's not possible."""
    if IS_WEB:
        return None
    try:
        if sys.platform == "win32":
            config = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
        elif sys.platform == "darwin":
            config = Path.home() / "Library" / "Application Support"
        else:
            config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    except RuntimeError:  # There's no home directory
        return None
    return config / "spacegame" / "scores.json"


class BestScores:
    """The best score for each game mode, stored in a file if possible."""

    def __init__(self, path: Path | None) -> None:
        """Load the scores. If `path` is None or unusable, they are only kept in memory."""
        self._path = path
        self._scores: dict[str, int] = {}
        if path is None:
            return
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(loaded, dict):
            self._scores = {mode: score for mode, score in loaded.items() if type(score) is int}

    def best(self, mode: GameMode) -> int:
        """Return the best score so far."""
        return self._scores.get(mode.name, 0)

    def record(self, mode: GameMode, score: int) -> bool:
        """Remember the score, if it's a new record. Return whether it is one."""
        if score <= self.best(mode):
            return False
        self._scores[mode.name] = score
        if self._path is not None:
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                self._path.write_text(json.dumps(self._scores), encoding="utf-8")
            except OSError:
                pass  # Playing is more important than remembering scores.
        return True


class Backdrop:
    """Stars, slowly drifting behind the menu."""

    def __init__(self, size: tuple[int, int]) -> None:
        """Create random stars."""
        self._size = size
        depths = sorted(random.uniform(0.15, 1.0) for _ in range(220))
        self._stars = [(random.uniform(0, size[0]), random.uniform(0, size[1]), depth) for depth in depths]

    def draw(self, screen: Surface, seconds: float) -> None:
        """Draw the stars and a planet."""
        screen.fill(BACKGROUND_COLOR)
        width, height = self._size
        for x, y, depth in self._stars:
            brightness = int(40 + 170 * depth)
            size = 2 if depth > 0.7 else 1  # noqa: PLR2004
            pos = ((x - seconds * 25 * depth) % width, y, size, size)
            screen.fill((brightness, brightness, min(255, brightness + 25)), pos)
        center = (int(width * 0.04), int(height * 1.12))
        for i in range(8):
            shade = 0.25 + 0.09 * i
            pygame.draw.circle(screen, Color(int(70 * shade), int(110 * shade), int(170 * shade)), center, 420 - 12 * i)


class Game:
    """The window, and everything that stays the same between games."""

    def __init__(self, scores_path: Path | None) -> None:
        """Open the window."""
        pygame.display.init()
        pygame.font.init()
        pygame.display.set_caption("Space Game")
        self.screen = pygame.display.set_mode(SCREEN_SIZE)
        self.clock = pygame.time.Clock()
        self.text = TextRenderer()
        self.options = UniverseOptions()
        self.scores = BestScores(scores_path)
        self.show_fps = False
        self.universe: Universe | None = None
        """The universe that's currently being played in."""
        self._shade = Surface(self.screen.get_size())
        self._backdrop = Backdrop(self.screen.get_size())

    async def run(self) -> None:
        """Alternate between menu and games, until the player closes the window."""
        try:
            while True:
                await self.show_menu()
                choice = await self.play(briefing=True)
                while choice == Choice.RESTART:
                    choice = await self.play()
        except QuitGame:
            pass

    def _pressed_keys(self) -> list[int]:
        """Return newly pressed keys. Raises QuitGame if the window was closed."""
        keys = []
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                raise QuitGame
            if event.type == pygame.KEYDOWN:
                if event.key == pygame.K_F3:
                    self.show_fps = not self.show_fps
                elif event.key == pygame.K_F4:
                    sounds.toggle_mute()
                else:
                    keys.append(event.key)
        return keys

    def _play_ui_sound(self, name: str) -> None:
        if self.options.sound:
            sounds.play_ui(name)

    # Menu

    async def show_menu(self) -> None:
        """Display the main menu until the player starts the game. Updates `self.options`."""
        names = [f.name for f in fields(self.options)]
        selected = 0
        seconds = 0.0
        while True:
            seconds += self.clock.tick(MENU_FPS) / 1000
            for key in self._pressed_keys():
                if key in CONFIRM_KEYS:
                    self._play_ui_sound("select")
                    return
                self._play_ui_sound("move")
                if key in (pygame.K_UP, pygame.K_DOWN):
                    selected = (selected + (1 if key == pygame.K_DOWN else -1)) % len(names)
                elif key in (pygame.K_LEFT, pygame.K_RIGHT):
                    change_option(self.options, names[selected], 1 if key == pygame.K_RIGHT else -1)
            self._draw_menu(names, selected, seconds)
            pygame.display.flip()
            await asyncio.sleep(0)

    def _draw_menu(self, names: Sequence[str], selected: int, seconds: float) -> None:
        screen, text = self.screen, self.text
        self._backdrop.draw(screen, seconds)
        width, height = SCREEN_SIZE
        text.draw(screen, "SPACE GAME", (width / 2, 70), 130, TEXT_COLOR, anchor="midtop")

        left, top, row_height = 170, 270, 52
        for i, name in enumerate(names):
            y = top + i * row_height
            color = DIM_COLOR
            if i == selected:
                color = SELECTED_COLOR
                pygame.draw.rect(screen, Color(22, 36, 56), Rect(left - 24, y - 11, 720, 46), border_radius=6)
            text.draw(screen, option_name(name), (left, y), 38, color)
            value = option_label(getattr(self.options, name))
            text.draw(screen, f"<  {value}  >" if i == selected else value, (left + 550, y), 38, color, anchor="midtop")

        y = top + len(names) * row_height + 24
        for line in text.wrap(option_description(self.options, names[selected]), 30, 690):
            y = text.draw(screen, line, (left, y), 30, TEXT_COLOR).bottom + 4
        best = self.scores.best(self.options.mode)
        if best > 0:
            best_text = f"Best score in {option_label(self.options.mode)}: {best:,}"
            text.draw(screen, best_text, (left, y + 14), 30, SCORE_COLOR)

        self._draw_controls(990, 262)

        start_color = SELECTED_COLOR.lerp(TEXT_COLOR, abs(seconds % 2 - 1))
        text.draw(screen, "Press Enter to start", (width / 2, height - 100), 52, start_color, anchor="midtop")
        hint = "Up / Down: select      Left / Right: change"
        text.draw(screen, hint, (width / 2, height - 48), 26, DIM_COLOR, anchor="midtop")

    def _draw_controls(self, left: int, top: int) -> None:
        """Draw an overview of all players' keys."""
        all_controls = [describe_controls(ship_input) for ship_input in ship_inputs(self.options)]
        columns = 340 if len(all_controls) == 1 else 270
        self.text.draw(self.screen, "CONTROLS", (left, top), 34, TEXT_COLOR)
        key_columns = [left + columns + i * 130 for i in range(len(all_controls))]
        y = top + 44
        if len(all_controls) > 1:
            for i, x in enumerate(key_columns):
                self.text.draw(self.screen, f"Player {i + 1}", (x, top + 6), 26, DIM_COLOR)
        for row in zip(*all_controls, strict=True):
            self.text.draw(self.screen, row[0][0], (left, y), 30, DIM_COLOR, max_width=columns - 16)
            for x, (_, key) in zip(key_columns, row, strict=True):
                self.text.draw(self.screen, key, (x, y), 30, SELECTED_COLOR)
            y += 36
        y += 12
        for action, key in GENERAL_CONTROLS:
            self.text.draw(self.screen, action, (left, y), 30, DIM_COLOR)
            self.text.draw(self.screen, key, (key_columns[0], y), 30, SELECTED_COLOR)
            y += 36

    # Playing

    def _create_cameras(self, players: list[PlayerShip]) -> list[tuple[PlayerShip, Camera]]:
        """Split the screen between all players."""
        width = SCREEN_SIZE.x / len(players)
        return [
            (player, Camera(self.screen.subsurface(((i * width, 0), (width, SCREEN_SIZE.y))), player, 1.0 / 2.0))
            for i, player in enumerate(players)
        ]

    async def play(self, *, briefing: bool = False) -> Choice:
        """Play one game, and return what to do afterwards."""
        self.screen.fill(BACKGROUND_COLOR)
        self.text.draw(self.screen, "Launching...", tuple(SCREEN_SIZE / 2), 52, DIM_COLOR, anchor="center")
        pygame.display.flip()
        await asyncio.sleep(0)

        universe, players = Universe.from_options(self.options)
        self.universe = universe
        prepare_players(players)
        for ship in universe.ai_ships:
            ship.forward = ship.get_faced_direction()  # Otherwise, they'd have no direction during the briefing
        cameras = self._create_cameras(players)
        unsimulated_seconds = 0.0
        outcome: str | None = None
        ending_seconds = 0.0
        if briefing and self.options.mode in BRIEFINGS:
            await self._show_briefing(universe, cameras)
        self.clock.tick()

        while True:
            for key in self._pressed_keys():
                if key in (pygame.K_p, pygame.K_ESCAPE) and outcome is None:
                    choice = await self._pause()
                    if choice != Choice.RESUME:
                        sounds.stop_all()
                        return choice
                    self.clock.tick()

            dt = min(self.clock.tick(MAX_FPS) / 1_000, MAX_FRAME_SECONDS)
            time_scale = universe.time_scale
            if outcome is not None:
                time_scale = min(time_scale, 1.0) * ENDING_TIME_SCALE
                ending_seconds += dt
                if ending_seconds >= ENDING_SECONDS:
                    sounds.stop_all()
                    self._draw_game(universe, cameras, hud=False)
                    return await self._show_end_screen(outcome, universe.stats, universe.time)

            unsimulated_seconds += dt * time_scale
            while unsimulated_seconds >= STEP_SECONDS:
                unsimulated_seconds -= STEP_SECONDS
                control_players(players, pygame.key.get_pressed())
                universe.step(STEP_SECONDS)
            if outcome is None:
                outcome = universe.stats.outcome
                if outcome is None and all(player.health <= 0 for player in players):
                    outcome = "defeat"

            self._draw_game(universe, cameras)
            pygame.display.flip()
            await asyncio.sleep(0)

    async def _show_briefing(self, universe: Universe, cameras: list[tuple[PlayerShip, Camera]]) -> None:
        """Wait before the game starts, until the player presses a key or had enough time to read."""
        seconds = 0.0
        self.clock.tick()
        while seconds < BRIEFING_SECONDS and not self._pressed_keys():
            seconds += self.clock.tick(MENU_FPS) / 1000
            self._draw_game(universe, cameras)
            center = SCREEN_SIZE.x / 2
            title = option_label(self.options.mode).upper()
            y = self.text.draw(self.screen, title, (center, 190), 90, SCORE_COLOR, anchor="midtop").bottom + 8
            text = BRIEFINGS[self.options.mode]
            y = self.text.draw(self.screen, text, (center, y), 34, TEXT_COLOR, anchor="midtop").bottom + 14
            self.text.draw(self.screen, "Press any key", (center, y), 26, DIM_COLOR, anchor="midtop")
            pygame.display.flip()
            await asyncio.sleep(0)

    def _draw_game(self, universe: Universe, cameras: list[tuple[PlayerShip, Camera]], *, hud: bool = True) -> None:
        for player, camera in cameras:
            camera.start_drawing_new_frame()
            camera.nearest_object = universe.find_nearest_object_to(player)
            camera.step()
            universe.draw(camera)
            if hud:
                universe.draw_hud(camera, player)
        for i in range(1, len(cameras)):
            x = round(i * SCREEN_SIZE.x / len(cameras))
            self.screen.fill(DIM_COLOR, (x - 1, 0, 2, SCREEN_SIZE.y))
        if self.show_fps and hud:
            fps_text = f"{self.clock.get_fps():.0f} fps"
            self.text.draw(self.screen, fps_text, (14, SCREEN_SIZE.y / 2), 26, TEXT_COLOR)

    async def _pause(self) -> Choice:
        """Show the pause screen."""
        mixer = active_mixer()
        if mixer:
            mixer.pause()
        entries = [
            DialogEntry("Resume", Choice.RESUME, (pygame.K_p, pygame.K_ESCAPE)),
            DialogEntry("Restart", Choice.RESTART, (pygame.K_r,)),
            DialogEntry("Menu", Choice.MENU, (pygame.K_m,)),
        ]
        choice = await self._show_dialog("PAUSED", TEXT_COLOR, [], entries, show_controls=True)
        if mixer:
            mixer.unpause()
        return choice

    async def _show_end_screen(self, outcome: str, stats: GameStats, seconds: float) -> Choice:
        """Show how the game went."""
        mode = self.options.mode
        previous_best = self.scores.best(mode)
        # Being invincible is cheating.
        is_record = not self.options.invincible and self.scores.record(mode, stats.score)
        lines = [(f"Score  {stats.score:,}", 60, SCORE_COLOR)]
        if is_record:
            lines.append(("New best score!", 40, VICTORY_COLOR))
        elif previous_best > 0:
            lines.append((f"Best score  {previous_best:,}", 34, DIM_COLOR))
        details = [f"Kills  {stats.kills}"]
        if stats.wave > 0:
            details.append(f"Wave  {stats.wave}")
        details.append(f"Time  {int(seconds) // 60}:{int(seconds) % 60:02}")
        lines.append(("        ".join(details), 40, TEXT_COLOR))

        if mode == GameMode.SPECTATE:
            title, color = "BATTLE OVER", TEXT_COLOR
        elif outcome == "victory":
            title, color = "VICTORY", VICTORY_COLOR
        else:
            title, color = "DEFEAT", WARNING_COLOR
        entries = [
            DialogEntry("Play again", Choice.RESTART, (pygame.K_r,)),
            DialogEntry("Menu", Choice.MENU, (pygame.K_m, pygame.K_ESCAPE)),
        ]
        return await self._show_dialog(title, color, lines, entries, lock_seconds=INPUT_LOCK_SECONDS)

    async def _show_dialog(  # noqa: PLR0913
        self,
        title: str,
        title_color: Color,
        lines: list[tuple[str, int, Color]],
        entries: list[DialogEntry],
        *,
        lock_seconds: float = 0.0,
        show_controls: bool = False,
    ) -> Choice:
        """Let the player choose one of `entries`, on top of what's currently on screen.

        `lines` are texts with their size and color. All keys are ignored for the first `lock_seconds`.
        """
        self._shade.blit(self.screen, (0, 0))
        self._shade.fill((70, 75, 90), special_flags=pygame.BLEND_RGB_MULT)
        selected = 0
        seconds = 0.0
        self.clock.tick()
        while True:
            seconds += self.clock.tick(MENU_FPS) / 1000
            for key in self._pressed_keys():
                if seconds < lock_seconds:
                    continue
                if key in CONFIRM_KEYS:
                    self._play_ui_sound("select")
                    return entries[selected].choice
                if key in (pygame.K_UP, pygame.K_DOWN):
                    self._play_ui_sound("move")
                    selected = (selected + (1 if key == pygame.K_DOWN else -1)) % len(entries)
                for entry in entries:
                    if key in entry.shortcuts:
                        return entry.choice

            self.screen.blit(self._shade, (0, 0))
            center = SCREEN_SIZE.x / 2
            y = self.text.draw(self.screen, title, (center, 130), 150, title_color, anchor="midtop").bottom + 20
            for line, size, color in lines:
                y = self.text.draw(self.screen, line, (center, y), size, color, anchor="midtop").bottom + 16
            y += 24
            y = self._draw_entries(entries, selected, y, locked=seconds < lock_seconds)
            if show_controls:
                self._draw_controls(round(center) - 230, y + 30)
            pygame.display.flip()
            await asyncio.sleep(0)

    def _draw_entries(self, entries: list[DialogEntry], selected: int, y: int, *, locked: bool) -> int:
        """Draw what can be chosen, from `y` downwards. Return where it ends."""
        center = SCREEN_SIZE.x / 2
        for i, entry in enumerate(entries):
            color = SELECTED_COLOR if i == selected else DIM_COLOR
            if locked:
                color = color.lerp(Color("black"), 0.5)
            if i == selected:
                highlight = Rect(center - 200, y - 9, 400, 50)
                pygame.draw.rect(self.screen, Color(22, 36, 56), highlight, border_radius=6)
            label = f"{entry.label}  [{key_name(entry.shortcuts[0])}]"
            self.text.draw(self.screen, label, (center, y), 44, color, anchor="midtop")
            y += 58
        return y


def prepare_players(players: list[PlayerShip]) -> None:
    """Make players easy to recognize and to tell apart, even before their first step."""
    for player, color in zip(players, PLAYER_COLORS, strict=False):
        player.color = Color(color)
        player.forward = player.get_faced_direction()


def control_players(players: list[PlayerShip], keys: pygame.key.ScancodeWrapper) -> None:
    """Let the players control their ships, unless they were destroyed."""
    for player in players:
        if player.health > 0:
            player.handle_input(keys)
            continue
        player.rotation_state = RotationState.NONE
        player.thrust_state = ThrustState.NONE
        player.shooting = player.releasing_flares = player.boost = player.cycle_weapon = player.special = False
        # Wrecks don't repair themselves.
        player.max_repair_health = min(player.max_repair_health, player.health)


def active_mixer():  # noqa: ANN201
    """Return pygame's mixer if it's being used. It might not even exist on some platforms."""
    return pygame.mixer if pygame.mixer and pygame.mixer.get_init() else None


async def main() -> None:
    """Run the game."""
    await Game(default_scores_path()).run()

    profiler_stats = global_profiler.stats_to_str()
    print(profiler_stats)  # noqa: T201
    if sys.platform == "emscripten":
        platform.console.log(profiler_stats)

    pygame.quit()
    sys.exit()


if __name__ == "__main__":
    asyncio.run(main())
