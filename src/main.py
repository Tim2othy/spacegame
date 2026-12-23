"""Staging-grounds for the game: window, menu, and the main loop."""

from __future__ import annotations

import asyncio
import platform
import sys

import pygame

import graphics
from camera import SCREEN_SIZE
from game import Game
from menu import show_menu
from profiler import global_profiler
from world import GameOptions

FPS = 60
PHYSICS_DT = 1 / 120  # Physics runs at a fixed rate, independent of the frame rate
MAX_FRAME_TIME = 0.1  # If a frame takes longer (e.g. window dragged), the game slows down instead of exploding


def init_screen() -> pygame.Surface:
    """Initialize pygame and open the window."""
    pygame.display.init()
    pygame.font.init()
    pygame.display.set_caption("Space Game")
    return pygame.display.set_mode(SCREEN_SIZE)


async def run_game(game: Game) -> bool:
    """Run one game until it's finished. Returns False if the window was closed."""
    clock = pygame.time.Clock()
    accumulator = 0.0
    while not game.finished:
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                return False
            game.handle_event(event)

        frame_time = min(clock.tick(FPS) / 1000, MAX_FRAME_TIME)
        accumulator += frame_time
        while accumulator >= PHYSICS_DT:
            game.update(PHYSICS_DT)
            accumulator -= PHYSICS_DT

        game.draw(frame_time, clock.get_fps())
        pygame.display.flip()
        await asyncio.sleep(0)
    return True


async def main() -> None:
    """Run the game."""
    screen = init_screen()
    starfield = graphics.Starfield()
    options = GameOptions()

    while True:
        chosen = await show_menu(screen, options, starfield)
        if chosen is None:
            break
        options = chosen
        if not await run_game(Game(screen, options, starfield)):
            break

    profiler_stats = global_profiler.stats_to_str()
    print(profiler_stats)  # noqa: T201
    if sys.platform == "emscripten":
        platform.console.log(profiler_stats)

    pygame.quit()
    sys.exit()


if __name__ == "__main__":
    asyncio.run(main())
