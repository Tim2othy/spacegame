"""The main menu."""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pygame
from pygame import Color, Rect, Surface
from pygame.math import Vector2 as Vec2

import graphics as g
from ship import ARROW_KEYS, DVORAK_KEYS

if TYPE_CHECKING:
    from world import GameOptions


@dataclass(frozen=True)
class MenuItem:
    """A toggleable option."""

    field: str
    label: str
    on_text: str
    off_text: str
    description: str


MENU_ITEMS = [
    MenuItem("career", "Mode", "Career", "Skirmish",
             "Career: fly contracts between stations, earn credits, upgrade. Skirmish: destroy every hostile."),
    MenuItem("auto_aim", "Fire control", "Auto-aim turret", "Manual",
             "Auto: turrets calculate the lead and fire on their own, you fly and dodge. Manual: aim by turning."),
    MenuItem(
        "small", "System size", "Small", "Large", "Small systems are quick; large ones make fuel planning matter."
    ),
    MenuItem("splitscreen", "Players", "2 (splitscreen)", "1", "Player 2 uses WASD + space."),
    MenuItem("use_tank_controls", "Steering", "Tank: rotate + thrust", "Absolute: press a direction",
             "Absolute steering turns the ship toward the pressed direction, then burns."),
    MenuItem("use_dvorak", "Keyboard (player 1)", "Dvorak", "QWERTY / arrows", "Which keys player 1 uses."),
    MenuItem("invincible", "Invincible", "On", "Off", "For practice."),
]  # fmt: skip


def _draw_backdrop(screen: Surface, starfield: g.Starfield | None, t: float) -> None:
    w, h = screen.get_size()
    if starfield is not None:
        starfield.draw(screen, Vec2(t * 60, t * 18))
    else:
        screen.fill(g.SPACE_BLACK)
    # A star in the corner and a big planet rising at the bottom
    star = (int(w * 0.12), int(h * 0.16))
    sprite = g.glow_sprite((255, 200, 110), 700)
    screen.blit(sprite, (star[0] - 350, star[1] - 350), special_flags=pygame.BLEND_RGB_ADD)
    pygame.draw.circle(screen, (255, 236, 200), star, 34)
    center = Vec2(w * 0.78, h * 1.55)
    radius = h * 0.85
    pygame.draw.circle(screen, (18, 26, 44), center, radius)
    light = (Vec2(star) - center).normalize()
    side = light.rotate(90)
    points = [center + light * math.cos(a) * radius + side * math.sin(a) * radius
              for a in (math.radians(-90 + 180 * i / 40) for i in range(41))]  # fmt: skip
    pygame.draw.polygon(screen, (52, 82, 120), points)
    pygame.draw.circle(screen, (90, 150, 210), center, radius, 2)


def _layout(screen: Surface) -> tuple[Rect, list[Rect], Rect]:
    """Return the settings panel, one clickable rect per option row, and the launch button."""
    w, h = screen.get_size()
    panel = Rect(w / 2 - 380, h * 0.27, 760, 60 + 46 * len(MENU_ITEMS) + 60)
    rows = [Rect(panel.x + 10, panel.y + 34 + 46 * i, panel.width - 20, 36) for i in range(len(MENU_ITEMS))]
    launch = Rect(0, 0, 260, 52)
    launch.midtop = (panel.centerx, panel.bottom + 64)
    return panel, rows, launch


def _toggle(options: GameOptions, index: int) -> None:
    item = MENU_ITEMS[index]
    setattr(options, item.field, not getattr(options, item.field))


def _handle_menu_event(
    screen: Surface, event: pygame.event.Event, options: GameOptions, selection: int
) -> tuple[int, bool]:
    """Apply one mouse/keyboard event to the menu. Returns (new selection, whether to launch)."""
    if event.type in {pygame.MOUSEMOTION, pygame.MOUSEBUTTONDOWN}:
        _, rows, launch_button = _layout(screen)
        hovered = next((i for i, row in enumerate(rows) if row.collidepoint(event.pos)), None)
        if hovered is not None:
            selection = hovered
        if event.type == pygame.MOUSEBUTTONDOWN and event.button in {1, 3}:
            if launch_button.collidepoint(event.pos):
                return selection, True
            if hovered is not None:
                _toggle(options, hovered)
    elif event.type == pygame.KEYDOWN:
        if event.key in {pygame.K_RETURN, pygame.K_KP_ENTER, pygame.K_SPACE}:
            return selection, True
        if event.key in {pygame.K_UP, pygame.K_DOWN, pygame.K_w, pygame.K_s}:
            direction = -1 if event.key in {pygame.K_UP, pygame.K_w} else 1
            selection = (selection + direction) % len(MENU_ITEMS)
        elif event.key in {pygame.K_LEFT, pygame.K_RIGHT, pygame.K_a, pygame.K_d}:
            _toggle(options, selection)
    return selection, False


async def show_menu(screen: Surface, options: GameOptions, starfield: g.Starfield | None = None) -> GameOptions | None:
    """Display the main menu until the player presses Enter. Returns None if the window was closed."""
    selection = 0
    clock = pygame.time.Clock()
    t = 0.0
    while True:
        t += clock.tick(60) / 1000
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                return None
            selection, launch = _handle_menu_event(screen, event, options, selection)
            if launch:
                return options
        _draw_menu(screen, options, selection, starfield, t)
        pygame.display.flip()
        await asyncio.sleep(0)


def _draw_menu(screen: Surface, options: GameOptions, selection: int, starfield: g.Starfield | None, t: float) -> None:
    w, h = screen.get_size()
    _draw_backdrop(screen, starfield, t)

    g.blit_text(screen, "SPACE GAME", (w / 2, h * 0.13), 76, g.HUD_CYAN, bold=True, anchor="center")
    g.blit_text(screen, "no friction  //  fuel is delta-v  //  everything is relative", (w / 2, h * 0.13 + 58), 18,
                g.HUD_MUTED, anchor="center")  # fmt: skip

    panel, rows, launch = _layout(screen)
    g.draw_panel(screen, panel, "MISSION SETUP")
    for i, (item, row) in enumerate(zip(MENU_ITEMS, rows, strict=True)):
        selected = i == selection
        value = item.on_text if getattr(options, item.field) else item.off_text
        label_color = g.HUD_TEXT if selected else g.HUD_MUTED
        value_color = g.HUD_GOLD if selected else g.HUD_TEXT
        if selected:
            pygame.draw.rect(screen, (20, 50, 70), row)
            pygame.draw.rect(screen, g.HUD_CYAN, (row.x, row.y, 3, row.height))
        g.blit_text(screen, item.label, (panel.x + 34, row.y + 8), 20, label_color, bold=selected)
        g.blit_text(screen, f"<  {value}  >", (panel.right - 34, row.y + 8), 20, value_color, anchor="topright")
    desc_lines = g.wrap_text(MENU_ITEMS[selection].description, 84)
    for i, line in enumerate(desc_lines):
        y = panel.bottom - 22 - 20 * (len(desc_lines) - i)
        g.blit_text(screen, line, (panel.centerx, y), 15, g.HUD_MUTED, anchor="midtop")

    keys = (DVORAK_KEYS if options.use_dvorak else ARROW_KEYS).describe()
    controls = (
        f"P1: move {'arrow keys' if keys['up'] == 'UP' else keys['up'] + keys['left'] + keys['down'] + keys['right']}  "
        f"fire {keys['fire']}  flares {keys['flares']}"
        f"  boost {keys['boost']}  EVA {keys['eva']}  hail tug {keys['hail']}  match velocity {keys['autopilot']}"
        f"  target {keys['target']}"
    )
    g.blit_text(screen, controls, (w / 2, panel.bottom + 26), 15, g.HUD_TEXT, anchor="midtop")
    pulse = 0.6 + 0.4 * math.sin(t * 3)
    hovered = launch.collidepoint(pygame.mouse.get_pos())
    pygame.draw.rect(screen, (24, 70, 92) if hovered else (14, 36, 50), launch)
    pygame.draw.rect(screen, Color(g.HUD_CYAN).lerp(g.SPACE_BLACK, 0.5 - 0.5 * pulse), launch, 2)
    g.blit_text(screen, "LAUNCH", launch.center, 26, g.HUD_TEXT if hovered else g.HUD_CYAN, bold=True, anchor="center")
    g.blit_text(screen, "Click or use the arrow keys to change settings.   ENTER or click LAUNCH to start.",
                (w / 2, h - 44), 18, g.HUD_MUTED, anchor="center")  # fmt: skip
