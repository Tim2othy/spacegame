"""Shared look-and-feel: palette, fonts, cached glow sprites, the parallax starfield and HUD primitives."""

from __future__ import annotations

import math
import random
import sys
from collections import OrderedDict

import pygame
from pygame import Color, Rect, Surface
from pygame.math import Vector2 as Vec2

# ---------------------------------------------------------------------------
# Palette
# ---------------------------------------------------------------------------
SPACE_BLACK = Color(3, 5, 11)
HUD_CYAN = Color(90, 220, 255)
HUD_CYAN_DIM = Color(45, 110, 140)
HUD_TEXT = Color(205, 235, 255)
HUD_MUTED = Color(115, 145, 170)
HUD_GOOD = Color(110, 240, 160)
HUD_WARN = Color(255, 200, 80)
HUD_BAD = Color(255, 90, 80)
HUD_GOLD = Color(255, 210, 110)
FRIENDLY = Color(110, 240, 160)
HOSTILE = Color(255, 95, 85)
NEUTRAL = Color(170, 190, 210)
ORBIT_LINE = Color(22, 38, 58)
TRAJECTORY = Color(70, 170, 220)
PANEL_BG = (6, 14, 26, 185)
PANEL_BORDER = Color(50, 130, 170)

# ---------------------------------------------------------------------------
# Fonts
# ---------------------------------------------------------------------------
_FONT_NAMES = "consolas,dejavusansmono,menlo,lucidaconsole,couriernew"
_font_cache: dict[tuple[int, bool], pygame.font.Font] = {}


def font(size: int, *, bold: bool = False) -> pygame.font.Font:
    """Return a (cached) monospace font, falling back to pygame's default font."""
    key = (size, bold)
    if key not in _font_cache:
        if not pygame.font.get_init():
            pygame.font.init()
        result = None
        if sys.platform != "emscripten":
            try:
                result = pygame.font.SysFont(_FONT_NAMES, size, bold=bold)
            except (OSError, RuntimeError, ValueError):
                result = None
        if result is None:
            result = pygame.font.Font(None, int(size * 1.4))
            result.set_bold(bold)
        _font_cache[key] = result
    return _font_cache[key]


_text_cache: OrderedDict[tuple[str, int, bool, tuple[int, int, int]], Surface] = OrderedDict()


def render_text(text: str, size: int, color: Color, *, bold: bool = False) -> Surface:
    """Render text, caching the result (HUD text rarely changes between frames)."""
    key = (text, size, bold, (color.r, color.g, color.b))
    surf = _text_cache.get(key)
    if surf is None:
        surf = font(size, bold=bold).render(text, antialias=True, color=color)
        _text_cache[key] = surf
        if len(_text_cache) > 600:  # noqa: PLR2004
            _text_cache.popitem(last=False)
    else:
        _text_cache.move_to_end(key)
    return surf


def blit_text(  # noqa: PLR0913
    surface: Surface,
    text: str,
    pos: Vec2 | tuple[float, float],
    size: int = 16,
    color: Color = HUD_TEXT,
    *,
    bold: bool = False,
    anchor: str = "topleft",
) -> Rect:
    """Draw text on `surface`. `anchor` is a pygame.Rect attribute name, e.g. 'center' or 'topright'."""
    rendered = render_text(text, size, color, bold=bold)
    rect = rendered.get_rect(**{anchor: (round(pos[0]), round(pos[1]))})
    surface.blit(rendered, rect)
    return rect


# ---------------------------------------------------------------------------
# Glow sprites (additive radial gradients)
# ---------------------------------------------------------------------------
_GLOW_BASE_SIZE = 128
_glow_base_cache: dict[tuple[int, int, int], Surface] = {}
_glow_cache: OrderedDict[tuple[tuple[int, int, int], int], Surface] = OrderedDict()


def _glow_base(rgb: tuple[int, int, int]) -> Surface:
    base = _glow_base_cache.get(rgb)
    if base is None:
        size = _GLOW_BASE_SIZE
        base = Surface((size, size))
        base.fill((0, 0, 0))
        steps = 48
        for i in range(steps, 0, -1):
            frac = i / steps
            intensity = (1 - frac) ** 2.4
            pygame.draw.circle(
                base, tuple(min(255, int(c * intensity)) for c in rgb), (size / 2, size / 2), frac * size / 2
            )
        _glow_base_cache[rgb] = base
    return base


def glow_sprite(rgb: tuple[int, int, int], diameter: int) -> Surface:
    """Return a glow sprite of roughly `diameter` pixels, meant for BLEND_RGB_ADD blitting."""
    diameter = max(2, diameter)
    # Quantize sizes (6% steps) so the cache stays useful while zooming.
    quantized = max(2, round(1.06 ** round(math.log(diameter) / math.log(1.06))))
    key = (rgb, quantized)
    sprite = _glow_cache.get(key)
    if sprite is None:
        sprite = pygame.transform.smoothscale(_glow_base(rgb), (quantized, quantized))
        _glow_cache[key] = sprite
        if len(_glow_cache) > 160:  # noqa: PLR2004
            _glow_cache.popitem(last=False)
    else:
        _glow_cache.move_to_end(key)
    return sprite


# ---------------------------------------------------------------------------
# Starfield
# ---------------------------------------------------------------------------
class Starfield:
    """A tiling, multi-layer parallax star background with a faint nebula."""

    def __init__(self, seed: int = 7) -> None:
        """Pre-render all layers (takes a moment, do this once)."""
        rng = random.Random(seed)
        self.nebula = _make_nebula(rng, 1024)
        # (tile, parallax factor relative to the foreground)
        self.layers: list[tuple[Surface, float]] = [
            (_make_star_tile(rng, 512, 90, (40, 110), big_chance=0.0), 0.03),
            (_make_star_tile(rng, 512, 55, (80, 170), big_chance=0.04), 0.07),
            (_make_star_tile(rng, 512, 22, (140, 255), big_chance=0.18), 0.14),
        ]
        self.nebula_factor = 0.012

    def draw(self, surface: Surface, offset: Vec2) -> None:
        """Fill `surface` with the background. `offset` is the accumulated foreground motion in pixels."""
        _tile(surface, self.nebula, offset * self.nebula_factor)
        for tile, factor in self.layers:
            _tile(surface, tile, offset * factor)


def _tile(surface: Surface, tile: Surface, offset: Vec2) -> None:
    tw, th = tile.get_size()
    sw, sh = surface.get_size()
    start_x = -(offset.x % tw)
    start_y = -(offset.y % th)
    y = start_y
    while y < sh:
        x = start_x
        while x < sw:
            surface.blit(tile, (x, y))
            x += tw
        y += th


def _make_star_tile(
    rng: random.Random, size: int, count: int, brightness: tuple[int, int], big_chance: float
) -> Surface:
    tile = Surface((size, size))
    tile.fill((0, 0, 0))
    tints = [(1.0, 1.0, 1.0), (0.75, 0.85, 1.0), (1.0, 0.92, 0.75), (1.0, 0.75, 0.7), (0.8, 1.0, 1.0)]
    for _ in range(count):
        x, y = rng.randrange(size), rng.randrange(size)
        b = rng.randint(*brightness)
        tint = rng.choice(tints)
        color = tuple(min(255, int(b * t)) for t in tint)
        tile.set_at((x, y), color)
        if rng.random() < big_chance:
            half = tuple(c // 3 for c in color)
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                tile.set_at(((x + dx) % size, (y + dy) % size), half)
    tile.set_colorkey((0, 0, 0), pygame.RLEACCEL)
    return tile


def _make_nebula(rng: random.Random, size: int) -> Surface:
    """Faint, seamlessly tiling clouds made of overlapping soft glows (wrapped around the tile edges)."""
    nebula = Surface((size, size))
    nebula.fill(SPACE_BLACK)
    palette = [(26, 12, 46), (10, 22, 48), (6, 32, 42), (36, 10, 30), (14, 16, 36)]
    for _ in range(38):
        diameter = rng.randint(size // 5, size // 2)
        sprite = glow_sprite(rng.choice(palette), diameter)
        x, y = rng.uniform(0, size), rng.uniform(0, size)
        for dx in (-size, 0, size):
            for dy in (-size, 0, size):
                nebula.blit(
                    sprite, (x + dx - diameter / 2, y + dy - diameter / 2), special_flags=pygame.BLEND_RGB_ADD
                )
    return nebula


# ---------------------------------------------------------------------------
# HUD primitives
# ---------------------------------------------------------------------------
_panel_cache: dict[tuple[int, int], Surface] = {}


def panel_background(size: tuple[int, int]) -> Surface:
    """Return a (cached) translucent dark background with clipped corners."""
    key = (int(size[0]), int(size[1]))
    bg = _panel_cache.get(key)
    if bg is None:
        bg = Surface(key, pygame.SRCALPHA)
        w, h = key
        c = min(10, w // 4, h // 4)
        shape = [(c, 0), (w - 1, 0), (w - 1, h - 1 - c), (w - 1 - c, h - 1), (0, h - 1), (0, c)]
        pygame.draw.polygon(bg, PANEL_BG, shape)
        _panel_cache[key] = bg
    return bg


def draw_panel(surface: Surface, rect: Rect, title: str | None = None, *, accent: Color = PANEL_BORDER) -> None:
    """Draw a translucent sci-fi panel with clipped corners and an optional title tab."""
    surface.blit(panel_background(rect.size), rect.topleft)
    c = 10
    x, y, w, h = rect.x, rect.y, rect.width, rect.height
    right, bottom = x + w - 1, y + h - 1
    outline = [(x + c, y), (right, y), (right, bottom - c), (right - c, bottom), (x, bottom), (x, y + c)]
    pygame.draw.lines(surface, accent.lerp(SPACE_BLACK, 0.35), True, outline, 1)  # noqa: FBT003
    pygame.draw.line(surface, accent, (x + c, y), (x + min(w - 1, c + 46), y), 2)
    if title:
        blit_text(surface, title, (x + c + 4, y + 5), 13, accent, bold=True)


def draw_bar(  # noqa: PLR0913
    surface: Surface,
    rect: Rect,
    fraction: float,
    color: Color,
    *,
    limit: float | None = None,
    segments: int = 24,
) -> None:
    """Draw a segmented bar. `limit` marks a cap (e.g. how far internal repairs can go)."""
    fraction = max(0.0, min(1.0, fraction))
    gap = 2
    seg_w = (rect.width - gap * (segments - 1)) / segments
    for i in range(segments):
        x = rect.x + i * (seg_w + gap)
        seg = Rect(round(x), rect.y, max(1, round(seg_w)), rect.height)
        seg_mid = (i + 0.5) / segments
        if seg_mid <= fraction:
            pygame.draw.rect(surface, color, seg)
        elif limit is not None and seg_mid > limit:
            pygame.draw.rect(surface, HUD_BAD.lerp(SPACE_BLACK, 0.7), seg)
        else:
            pygame.draw.rect(surface, color.lerp(SPACE_BLACK, 0.8), seg)
    if limit is not None and limit < 1:
        lx = rect.x + rect.width * max(0.0, limit)
        pygame.draw.line(surface, HUD_BAD, (lx, rect.y - 3), (lx, rect.bottom + 2), 2)


def draw_brackets(surface: Surface, center: Vec2, half: float, color: Color, length: float = 6) -> None:
    """Draw four corner brackets around `center` (target lock style)."""
    for sx in (-1, 1):
        for sy in (-1, 1):
            corner = center + Vec2(sx * half, sy * half)
            pygame.draw.line(surface, color, corner, corner - Vec2(sx * length, 0), 2)
            pygame.draw.line(surface, color, corner, corner - Vec2(0, sy * length), 2)


def format_distance(distance: float) -> str:
    """Format a worldspace-distance compactly.

    >>> format_distance(950)
    '950'
    >>> format_distance(12345)
    '12.3k'
    """
    if distance < 10_000:  # noqa: PLR2004
        return f"{distance:.0f}"
    if distance < 1_000_000:  # noqa: PLR2004
        return f"{distance / 1000:.1f}k"
    return f"{distance / 1_000_000:.2f}M"


def format_time(seconds: float) -> str:
    """Format seconds as m:ss.

    >>> format_time(75.4)
    '1:15'
    """
    seconds = max(0, int(seconds))
    return f"{seconds // 60}:{seconds % 60:02d}"


def wrap_text(text: str, width: int) -> list[str]:
    """Greedy word wrap.

    >>> wrap_text("one two three four", 9)
    ['one two', 'three', 'four']
    """
    lines: list[str] = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}".strip()
        if len(candidate) > width and current:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines
