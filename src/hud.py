"""Heads-up display: bars, messages, boss-health, score, minimap."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from itertools import chain
from typing import TYPE_CHECKING

import pygame
from pygame import Color, Rect, Surface
from pygame.math import Vector2 as Vec2

from events import Message, ProjectileHit, ShipDestroyed
from physics import FUEL, PosVel
from profiler import global_profiler
from projectiles import Rocket
from ship import BOOST_COOLDOWN, FLARE_RATE_OF_FIRE, Faction, PlayerShip
from systems import System

if TYPE_CHECKING:
    from camera import Camera
    from ship import Ship
    from universe import Universe

FACTION_COLORS = {
    Faction.PLAYER: Color(120, 255, 170),
    Faction.NAVY: Color(90, 170, 255),
    Faction.RAIDER: Color(255, 95, 70),
    Faction.PIRATE: Color(220, 110, 255),
}
"""How ships of a faction are marked everywhere in the hud."""

WHITE = Color("white")
TEXT_COLOR = Color(225, 232, 240)
DIM_COLOR = Color(150, 160, 175)
SCORE_COLOR = Color(255, 215, 90)
WARNING_COLOR = Color(255, 70, 50)
SHIELD_COLOR = Color(80, 190, 255)
FUEL_COLOR = Color(255, 170, 60)
BOOST_COLOR = Color(190, 140, 255)
FLARE_BAR_COLOR = Color(255, 235, 110)
BAR_BACKGROUND = Color(30, 34, 42)
REPAIRABLE_COLOR = Color(45, 95, 60)
GHOST_COLOR = Color(255, 240, 200)
PANEL_COLOR = Color(8, 12, 20, 150)
PANEL_BORDER_COLOR = Color(70, 90, 115, 200)

NARROW_WIDTH = 1200
"""Surfaces narrower than this (i.e. in splitscreen) get a smaller hud."""
MARGIN = 14
MAX_FEED_MESSAGES = 6
MAX_BIG_MESSAGES = 3
FADE_SECONDS = 0.6
MAX_BOSS_BARS = 3
LOW_HEALTH = 0.35
LOW_FUEL = 0.15
GHOST_SPEED = 0.02
"""How quickly (per frame) the bright part of a bar, showing recent damage, catches up."""

MAX_HOSTILE_INDICATORS = 5
MAX_ALLY_INDICATORS = 2
MAX_MISSILE_INDICATORS = 4
INDICATOR_AXES = (0.43, 0.4)
"""Half the width and height of the ellipse that indicators are drawn on, relative to the surface."""
MISSILE_WARNING_DISTANCE = 6000.0
MISSILE_DANGER_DISTANCE = 2500.0
HIT_INDICATOR_SECONDS = 0.7
POPUP_SECONDS = 1.2

MINIMAP_SIZE = 210
MINIMAP_PLANET_COLOR = Color(85, 92, 105)
MINIMAP_MIN_RADIUS = 9000.0
MINIMAP_MAX_RADIUS = 30000.0
VIGNETTE_THICKNESS = 0.16
"""Relative to the surface's smaller side."""
VIGNETTE_LEVELS = 5


class TextRenderer:
    """Renders text with a shadow, and remembers the results, because rendering is slow."""

    MAX_ENTRIES = 400

    def __init__(self) -> None:
        """Create a renderer. Fonts are loaded once they're needed."""
        self._fonts: dict[int, pygame.font.Font] = {}
        self._texts: dict[tuple[str, int, tuple[int, ...]], Surface] = {}

    def font(self, size: int) -> pygame.font.Font:
        """Return the default font."""
        if size not in self._fonts:
            if not pygame.font.get_init():
                pygame.font.init()
            self._fonts[size] = pygame.font.Font(None, size)
        return self._fonts[size]

    def render(self, text: str, size: int, color: Color) -> Surface:
        """Return a surface showing `text`. Don't modify it."""
        key = (text, size, tuple(color))
        rendered = self._texts.pop(key, None)
        if rendered is None:
            font = self.font(size)
            shadow = font.render(text, antialias=True, color=Color("black"))
            offset = max(1, size // 24)
            rendered = Surface((shadow.get_width() + offset, shadow.get_height() + offset), pygame.SRCALPHA)
            rendered.blit(shadow, (offset, offset))
            rendered.blit(font.render(text, antialias=True, color=color), (0, 0))
            if len(self._texts) >= self.MAX_ENTRIES:
                del self._texts[next(iter(self._texts))]
        # Dicts are ordered, so the least recently used text is always the first one.
        self._texts[key] = rendered
        return rendered

    def render_fitting(self, text: str, size: int, color: Color, max_width: float) -> Surface:
        """Like `render`, but choose a smaller font if necessary."""
        width = self.font(size).size(text)[0]
        if width > max_width:
            size = max(14, int(size * max_width / width))
        return self.render(text, size, color)

    def wrap(self, text: str, size: int, max_width: float) -> list[str]:
        """Split `text` into lines that are at most `max_width` wide, if its words allow that."""
        font = self.font(size)
        lines: list[str] = []
        for word in text.split():
            if lines and font.size(f"{lines[-1]} {word}")[0] <= max_width:
                lines[-1] += f" {word}"
            else:
                lines.append(word)
        return lines

    def draw(  # noqa: PLR0913
        self,
        surface: Surface,
        text: str,
        pos: tuple[float, float],
        size: int,
        color: Color = TEXT_COLOR,
        *,
        anchor: str = "topleft",
        alpha: float = 1.0,
        max_width: float = math.inf,
    ) -> Rect:
        """Draw `text` so that its `anchor` (an attribute of Rect) is at `pos`. Return the covered area."""
        rendered = self.render_fitting(text, size, color, max_width)
        rect = rendered.get_rect(**{anchor: pos})
        if alpha < 1:
            rendered.set_alpha(int(255 * max(0.0, alpha)))
            surface.blit(rendered, rect)
            rendered.set_alpha(255)
        else:
            surface.blit(rendered, rect)
        return rect


def key_name(key: int) -> str:
    """Return how to display a pygame-key."""
    name = pygame.key.name(key)
    return name.upper() if len(name) == 1 else name.capitalize()


def health_color(fraction: float) -> Color:
    """Return green for full health, and red for no health."""
    fraction = max(0.0, min(1.0, fraction))
    if fraction > 0.5:  # noqa: PLR2004
        return Color(240, 210, 70).lerp(Color(80, 220, 120), 2 * fraction - 1)
    return Color(235, 60, 50).lerp(Color(240, 210, 70), 2 * fraction)


def fraction_of(value: float, maximum: float) -> float:
    """Return value / maximum, clamped to [0, 1]. Works for infinite values.

    >>> fraction_of(float("inf"), 100)
    1.0
    >>> fraction_of(-20, 100)
    0.0
    """
    if maximum <= 0:
        return 0.0
    return max(0.0, min(1.0, value / maximum)) if math.isfinite(value) else 1.0


def ellipse_point(point: Vec2, size: Vec2) -> Vec2 | None:
    """Return where to point at `point`, on an ellipse inside of a surface with `size`.

    An ellipse stays out of the corners, where the rest of the hud is.
    Returns None if `point` is inside of the surface.

    >>> ellipse_point(Vec2(50, 50), Vec2(100, 100)) is None
    True
    >>> ellipse_point(Vec2(500, 50), Vec2(100, 100))
    Vector2(93, 50)
    """
    if 0 <= point.x <= size.x and 0 <= point.y <= size.y:
        return None
    delta = point - size / 2
    return size / 2 + delta / math.hypot(delta.x / (size.x * INDICATOR_AXES[0]), delta.y / (size.y * INDICATOR_AXES[1]))


def draw_bar(  # noqa: PLR0913
    surface: Surface,
    rect: Rect,
    fraction: float,
    color: Color,
    *,
    ghost: float = 0.0,
    repairable: float = 0.0,
) -> None:
    """Draw a horizontal bar. `ghost` is where it was recently, `repairable` is where it can get to by itself."""
    surface.fill(BAR_BACKGROUND, rect)
    for part, part_color in ((repairable, REPAIRABLE_COLOR), (ghost, GHOST_COLOR), (fraction, color)):
        width = round(rect.width * part)
        if part > 0 and width > 0:
            surface.fill(part_color, (rect.left, rect.top, width, rect.height))
    # Cheap shading
    surface.fill(color.lerp(WHITE, 0.45), (rect.left, rect.top, round(rect.width * fraction), max(1, rect.height // 6)))


def create_vignette(size: tuple[int, int], strength: float) -> list[tuple[Surface, tuple[int, int]]]:
    """Return images of a red glow at the edges of a surface, and where to add them. They leave out the empty middle."""
    width, height = size
    thickness = max(1, int(min(width, height) * VIGNETTE_THICKNESS))
    # Calculate it at a low resolution and scale it up.
    small = Surface((max(2, width // 10), max(2, height // 10)), depth=32)
    for x in range(small.get_width()):
        for y in range(small.get_height()):
            glow_x = max(0.0, 1 - min(x, small.get_width() - 1 - x) * 10 / thickness) ** 2
            glow_y = max(0.0, 1 - min(y, small.get_height() - 1 - y) * 10 / thickness) ** 2
            small.set_at((x, y), Color(int(190 * strength * (1 - (1 - glow_x) * (1 - glow_y))), 0, 0))
    full = pygame.transform.smoothscale(small, size)
    inner_height = max(0, height - 2 * thickness)
    areas = (
        (0, 0, width, thickness),
        (0, height - thickness, width, thickness),
        (0, thickness, thickness, inner_height),
        (width - thickness, thickness, thickness, inner_height),
    )
    return [(full.subsurface(area).copy(), area[:2]) for area in areas]


@dataclass
class _ShownMessage:
    """A message that's currently displayed."""

    message: Message
    age: float = 0.0
    count: int = 1

    def alpha(self) -> float:
        """Return how visible the message is."""
        return max(0.0, min(1.0, 5 * self.age + 0.2, (self.message.seconds - self.age) / FADE_SECONDS))

    def text(self) -> str:
        """Return the message's text, and how often it was repeated."""
        return self.message.text if self.count == 1 else f"{self.message.text} (x{self.count})"


@dataclass
class _Popup:
    """Text floating at some place in space."""

    pos: PosVel
    text: str
    age: float = 0.0


@dataclass
class _Hit:
    """The direction a player was just hit from."""

    player: Ship
    direction: Vec2
    age: float = 0.0


@dataclass
class _View:
    """Things to remember for each camera."""

    surface: Surface
    size: Vec2
    scale: float
    minimap: Camera
    minimap_radius: float = MINIMAP_MIN_RADIUS
    ghosts: dict[object, float] = field(default_factory=dict)
    """Where bars were recently, to show how much damage was dealt."""
    status_durations: dict[str, float] = field(default_factory=dict)
    vignettes: dict[int, list[tuple[Surface, tuple[int, int]]]] = field(default_factory=dict)

    def px(self, pixels: float) -> int:
        """Scale a length to the surface's size."""
        return round(pixels * self.scale)


class HudSystem(System):
    """Heads-up display: bars, messages, boss-health, score."""

    def __init__(self, universe: Universe) -> None:
        """Create the hud, and listen for messages."""
        super().__init__(universe)
        self.text = TextRenderer()
        self._feed: list[_ShownMessage] = []
        self._announcements: list[_ShownMessage] = []
        self._popups: list[_Popup] = []
        self._hits: list[_Hit] = []
        self._last_score = universe.stats.score
        self._views: dict[int, _View] = {}
        self._panels: dict[tuple[int, int], Surface] = {}
        universe.events.subscribe(Message, self._on_message)
        universe.events.subscribe(ShipDestroyed, self._on_ship_destroyed)
        universe.events.subscribe(ProjectileHit, self._on_projectile_hit)

    # Events and time

    def _on_message(self, message: Message) -> None:
        messages, limit = (
            (self._announcements, MAX_BIG_MESSAGES) if message.big else (self._feed, MAX_FEED_MESSAGES)
        )
        for shown in messages:
            if shown.message.text == message.text:
                shown.message = message
                shown.age = min(shown.age, 0.2)
                shown.count += 0 if message.big else 1
                return
        messages.append(_ShownMessage(message))
        del messages[:-limit]

    def _on_ship_destroyed(self, event: ShipDestroyed) -> None:
        # The director runs before the hud, so the score already includes this ship.
        points = self.universe.stats.score - self._last_score
        self._last_score = self.universe.stats.score
        if points > 0 and not isinstance(event.ship, PlayerShip):
            self._popups.append(_Popup(PosVel(event.ship, Vec2(0, 0), Vec2(0, 0)), f"+{points}"))

    def _on_projectile_hit(self, event: ProjectileHit) -> None:
        if not isinstance(event.ship, PlayerShip):
            return
        source = event.projectile.owner or event.projectile
        direction = source.pos_relative_to(event.ship)
        if direction != Vec2(0, 0):
            self._hits = [hit for hit in self._hits if hit.player is not event.ship or hit.age > 0.1][-6:]  # noqa: PLR2004
            self._hits.append(_Hit(event.ship, direction.normalize()))

    def step(self, dt: float) -> None:
        """Let messages grow old."""
        self._last_score = self.universe.stats.score
        for item in chain(self._feed, self._announcements, self._popups, self._hits):
            item.age += dt
        self._feed = [shown for shown in self._feed if shown.age < shown.message.seconds]
        self._announcements = [shown for shown in self._announcements if shown.age < shown.message.seconds]
        if self._popups:
            for popup in self._popups:
                popup.pos.step(dt)
            self._popups = [popup for popup in self._popups if popup.age < POPUP_SECONDS]
        if self._hits:
            self._hits = [hit for hit in self._hits if hit.age < HIT_INDICATOR_SECONDS]

    # Drawing

    def _view(self, camera: Camera, player: PlayerShip) -> _View:
        """Return what's remembered for `camera`."""
        surface: Surface = camera._surface  # noqa: SLF001
        view = self._views.get(id(camera))
        if view is None or view.surface is not surface:
            from camera import Camera

            size = Vec2(surface.get_size())
            scale = 1.0 if size.x >= NARROW_WIDTH else 0.8
            map_size = min(round(MINIMAP_SIZE * scale), *surface.get_size())
            map_rect = Rect(surface.get_width() - map_size, 0, map_size, map_size)
            if map_size + MARGIN <= min(size):
                map_rect.move_ip(-MARGIN, MARGIN)
            view = _View(surface, size, scale, Camera(surface.subsurface(map_rect), player, 0.01))
            self._views[id(camera)] = view
        return view

    @global_profiler.profile_method
    def draw_hud(self, camera: Camera, player: PlayerShip) -> None:
        """Draw everything on top of the view of the `camera` following `player`."""
        view = self._view(camera, player)
        missiles = self._incoming_missiles(player)
        self._draw_vignette(view, player)
        self._draw_ship_bars(view, camera, player)
        self._draw_popups(view, camera)
        self._draw_hits(view, camera, player)
        self._draw_minimap(view, camera, player, missiles)
        self._draw_score(view)
        self._draw_boss_bars(view)
        self._draw_ship_panel(view, player)
        self._draw_indicators(view, camera, player, missiles)
        self._draw_missile_warning(view, player, missiles)
        self._draw_messages(view, player)

    def _is_noticeable(self, ship: Ship, player: PlayerShip) -> bool:
        """Return whether the hud may tell `player` about `ship`. It doesn't give away cloaked enemies."""
        return ship is not player and ship.health > 0 and (ship.targetable or not ship.is_hostile_to(player))

    def _incoming_missiles(self, player: PlayerShip) -> list[Rocket]:
        """Return the homing projectiles chasing `player`, closest first."""
        orphans = self.universe._orphaned_projectiles  # noqa: SLF001
        found = [
            projectile
            for projectile in chain(orphans, *(ship.projectiles for ship in self.universe.ships if ship is not player))
            if isinstance(projectile, Rocket)
            and projectile.target is player
            and projectile.distance_squared_to(player) < MISSILE_WARNING_DISTANCE**2
        ]
        found.sort(key=player.distance_squared_to)
        return found

    def _blink(self, frequency: float) -> bool:
        return self.universe.time * frequency % 1 < 0.6  # noqa: PLR2004

    def _panel(self, surface: Surface, rect: Rect) -> None:
        """Draw a translucent background."""
        panel = self._panels.get(rect.size)
        if panel is None:
            if len(self._panels) > 40:  # noqa: PLR2004
                self._panels.clear()
            panel = Surface(rect.size, pygame.SRCALPHA)
            pygame.draw.rect(panel, PANEL_COLOR, panel.get_rect(), border_radius=6)
            pygame.draw.rect(panel, PANEL_BORDER_COLOR, panel.get_rect(), width=1, border_radius=6)
            self._panels[rect.size] = panel
        surface.blit(panel, rect)

    @staticmethod
    def _ghost(view: _View, key: object, fraction: float) -> float:
        """Return where a bar was recently, slowly approaching its current `fraction`."""
        ghost = max(fraction, view.ghosts.get(key, fraction) - GHOST_SPEED)
        view.ghosts[key] = ghost
        return ghost

    def _draw_vignette(self, view: _View, player: PlayerShip) -> None:
        """Make the screen's edges glow red if `player` is in trouble."""
        fraction = fraction_of(player.health, player.MAX_HEALTH)
        if fraction >= LOW_HEALTH:
            return
        pulse = 0.75 + 0.25 * math.sin(self.universe.time * 6)
        strength = pulse * min(1.0, 0.35 + (LOW_HEALTH - fraction) / LOW_HEALTH)
        level = max(1, round(strength * VIGNETTE_LEVELS))
        if level not in view.vignettes:
            view.vignettes[level] = create_vignette(view.surface.get_size(), level / VIGNETTE_LEVELS)
        for part, pos in view.vignettes[level]:
            # This is several times faster than using transparency.
            view.surface.blit(part, pos, special_flags=pygame.BLEND_RGB_ADD)

    def _draw_ship_bars(self, view: _View, camera: Camera, player: PlayerShip) -> None:
        """Draw small bars above damaged ships, and mark the closest enemy."""
        zoom: float = camera._zoom  # noqa: SLF001
        for ship in self.universe.ships:
            if not self._is_noticeable(ship, player):
                continue
            pos: Vec2 = camera._world_to_surface(ship)  # noqa: SLF001
            if not (0 <= pos.x <= view.size.x and 0 <= pos.y <= view.size.y):
                continue
            color = FACTION_COLORS[ship.faction]
            radius = max(7.0, ship.radius * 3 * zoom)
            if ship is player.closest_enemy:
                self._draw_brackets(view.surface, color, pos, radius + 4)
                name_pos = (pos.x, pos.y + radius + 8)
                self.text.draw(view.surface, ship.NAME, name_pos, view.px(20), color, anchor="midtop", alpha=0.85)
            damaged = ship.health < ship.MAX_HEALTH or ship.shield < ship.MAX_SHIELD
            if not damaged or ship.IS_BOSS:
                continue
            width = round(max(26, min(90, 2 * radius)))
            rect = Rect(round(pos.x) - width // 2, round(pos.y - radius) - 12, width, 4)
            view.surface.fill(Color("black"), rect.inflate(2, 2))
            draw_bar(view.surface, rect, fraction_of(ship.health, ship.MAX_HEALTH), color)
            if ship.MAX_SHIELD > 0:
                rect.move_ip(0, -4)
                rect.height = 3
                draw_bar(view.surface, rect, fraction_of(ship.shield, ship.MAX_SHIELD), SHIELD_COLOR)

    @staticmethod
    def _draw_brackets(surface: Surface, color: Color, center: Vec2, radius: float) -> None:
        """Draw the four corners of a square."""
        length = max(3.0, radius * 0.4)
        for x in (-1, 1):
            for y in (-1, 1):
                corner = center + Vec2(x, y) * radius
                points = [corner - Vec2(x * length, 0), corner, corner - Vec2(0, y * length)]
                pygame.draw.lines(surface, color, closed=False, points=points)

    def _draw_popups(self, view: _View, camera: Camera) -> None:
        """Draw the points gained where ships got destroyed."""
        for popup in self._popups:
            pos: Vec2 = camera._world_to_surface(popup.pos)  # noqa: SLF001
            if view.surface.get_rect().collidepoint(pos):
                anchor_pos = (pos.x, pos.y - 20 - 40 * popup.age)
                alpha = min(1.0, 2 * (POPUP_SECONDS - popup.age))
                self.text.draw(
                    view.surface, popup.text, anchor_pos, view.px(34), SCORE_COLOR, anchor="center", alpha=alpha
                )

    def _draw_hits(self, view: _View, camera: Camera, player: PlayerShip) -> None:
        """Show where the player was just hit from."""
        center: Vec2 = camera._world_to_surface(player)  # noqa: SLF001
        for hit in self._hits:
            if hit.player is not player:
                continue
            strength = 1 - hit.age / HIT_INDICATOR_SECONDS
            distance = view.px(95)
            points = [center + hit.direction.rotate(5 * i) * distance for i in range(-4, 5)]
            points += [center + hit.direction.rotate(5 * i) * (distance + 10 * strength) for i in range(4, -5, -1)]
            pygame.draw.polygon(view.surface, Color(60, 0, 0).lerp(WARNING_COLOR, strength), points)

    def _draw_score(self, view: _View) -> None:
        """Draw score, combo, wave, and the objective."""
        stats = self.universe.stats
        x, y = MARGIN + 8, MARGIN + 6
        max_width = view.size.x * 0.28 - 16

        parts = [f"Wave {stats.wave}"] if stats.wave > 0 else []
        parts += [f"Kills {stats.kills}", f"Enemies {len(self.universe.enemies_of_players())}"]
        # text, size, color
        rows = [("   ".join(parts), view.px(26), TEXT_COLOR)]
        rows += [(line, view.px(24), DIM_COLOR) for line in self.text.wrap(stats.objective, view.px(24), max_width)]
        score = self.text.render(f"{stats.score:,}", view.px(52), SCORE_COLOR)
        texts = [self.text.render_fitting(text, size, color, max_width) for text, size, color in rows]

        width = max(view.px(210), *(text.get_width() for text in texts)) + 16
        height = score.get_height() + sum(text.get_height() + 2 for text in texts) + 8
        # Rounded, so that it doesn't need a new surface for every number
        self._panel(view.surface, Rect(MARGIN, MARGIN, math.ceil(width / 20) * 20, height))

        rect = view.surface.blit(score, (x, y))
        if stats.combo > 1:
            combo_color = SCORE_COLOR.lerp(WARNING_COLOR, min(1.0, stats.combo / 10))
            combo_pos = (rect.right + 10, rect.bottom - view.px(8))
            self.text.draw(
                view.surface, f"x{stats.combo} combo", combo_pos, view.px(30), combo_color, anchor="bottomleft"
            )
        y = rect.bottom
        for text in texts:
            view.surface.blit(text, (x, y))
            y += text.get_height() + 2

    def _draw_boss_bars(self, view: _View) -> None:
        """Draw the health of bosses at the top."""
        players = self.universe.player_ships
        bosses = [
            ship
            for ship in self.universe.ai_ships
            if ship.IS_BOSS and ship.health > 0 and players and ship.is_hostile_to(players[0])
        ]
        # Between score and minimap, preferably in the middle
        width = round(min(640, view.size.x * 0.42))
        leftmost, rightmost = view.size.x * 0.31, view.size.x - 2 * MARGIN - view.px(MINIMAP_SIZE)
        center = max(leftmost + width / 2, min(rightmost - width / 2, view.size.x / 2))
        y = MARGIN
        for boss in bosses[:MAX_BOSS_BARS]:
            left = round(center - width / 2)
            color = FACTION_COLORS[boss.faction]
            title = self.text.draw(
                view.surface, boss.NAME.upper(), (center, y), view.px(28), color, anchor="midtop"
            )
            rect = Rect(left, title.bottom + 2, width, view.px(16))
            view.surface.fill(Color("black"), rect.inflate(4, 4))
            fraction = fraction_of(boss.health, boss.MAX_HEALTH)
            draw_bar(view.surface, rect, fraction, color, ghost=self._ghost(view, id(boss), fraction))
            if boss.MAX_SHIELD > 0:
                shield_rect = Rect(left, rect.bottom + 2, width, view.px(6))
                draw_bar(view.surface, shield_rect, fraction_of(boss.shield, boss.MAX_SHIELD), SHIELD_COLOR)
                rect.union_ip(shield_rect)
            pygame.draw.rect(view.surface, color.lerp(Color("black"), 0.3), rect.inflate(4, 4), width=1)
            y = rect.bottom + 8

    def _draw_ship_panel(self, view: _View, player: PlayerShip) -> None:
        """Draw the player's bars, weapon and status effects in the bottom left corner."""
        max_health = player.MAX_HEALTH
        health = fraction_of(player.health, max_health)
        invincible = math.isinf(player.health)
        fuel = fraction_of(player.fuel, FUEL)
        keys = player.ship_input

        # label, fraction, color, ghost, repairable, value, key
        rows: list[tuple[str, float, Color, float, float, str, int | None]] = []
        max_shield = max(player.MAX_SHIELD, player.shield)
        if max_shield > 0:
            shield = fraction_of(player.shield, max_shield)
            ghost = self._ghost(view, "shield", shield)
            rows.append(("SHIELD", shield, SHIELD_COLOR, ghost, 0.0, f"{max(0, player.shield):.0f}", None))
        repairable = 0.0 if invincible else fraction_of(player.max_repair_health, max_health)
        health_text = "INF" if invincible else f"{max(0, math.ceil(player.health))}"
        ghost = self._ghost(view, "health", health)
        rows.append(("HULL", health, health_color(health), ghost, repairable, health_text, None))
        fuel_color = WARNING_COLOR if fuel < LOW_FUEL and self._blink(3) else FUEL_COLOR
        rows.append(("FUEL", fuel, fuel_color, 0.0, 0.0, f"{100 * fuel:.0f}%", None))
        for label, timer, cooldown, color, key in (
            ("BOOST", player.boost_cooldown_timer, BOOST_COOLDOWN, BOOST_COLOR, "boost"),
            ("FLARES", player.flare_cooldown_timer, FLARE_RATE_OF_FIRE, FLARE_BAR_COLOR, "release_flares"),
        ):
            ready = 1 - fraction_of(timer, cooldown)
            bar_color = color if ready >= 1 else color.lerp(BAR_BACKGROUND, 0.5)
            rows.append((label, ready, bar_color, 0.0, 0.0, "" if ready < 1 else "ready", getattr(keys, key, None)))

        row_height = view.px(24)
        width = view.px(330)
        panel = Rect(MARGIN, 0, width, row_height * (len(rows) + 1) + view.px(22))
        panel.bottom = round(view.size.y) - MARGIN
        self._panel(view.surface, panel)

        font_size = view.px(22)
        x, y = panel.left + view.px(12), panel.top + view.px(10)
        weapon = player.arsenal.label() if player.arsenal is not None else "Cannon"
        weapon_width = panel.width - view.px(24)
        self.text.draw(view.surface, weapon, (x, y), view.px(26), WHITE, max_width=weapon_width)
        y += row_height + view.px(2)
        bar_width = view.px(150)
        for label, fraction, color, ghost, repairable, value, key in rows:
            self.text.draw(view.surface, label, (x, y), font_size, DIM_COLOR)
            rect = Rect(x + view.px(74), y + 1, bar_width, view.px(13))
            draw_bar(view.surface, rect, fraction, color, ghost=ghost, repairable=repairable)
            text_x = rect.right + view.px(8)
            self.text.draw(view.surface, value, (text_x, y), font_size, TEXT_COLOR)
            if key is not None:
                self.text.draw(
                    view.surface,
                    f"[{key_name(key)}]",
                    (panel.right - view.px(10), y),
                    font_size,
                    DIM_COLOR,
                    anchor="topright",
                )
            y += row_height

        self._draw_status_effects(view, player, panel)

    def _draw_status_effects(self, view: _View, player: PlayerShip, panel: Rect) -> None:
        """List the player's temporary effects above `panel`."""
        durations = view.status_durations
        for name in [name for name in durations if name not in player.status_effects]:
            del durations[name]
        y = panel.top - 6
        for name, seconds in player.status_effects.items():
            durations[name] = max(seconds, durations.get(name, 0.0))
            rect = Rect(panel.left, 0, view.px(200), view.px(26))
            rect.bottom = y
            self._panel(view.surface, rect)
            bar = Rect(rect.left + 4, rect.bottom - 4, rect.width - 8, 2)
            draw_bar(view.surface, bar, fraction_of(seconds, durations[name]), SHIELD_COLOR)
            label = name.replace("_", " ").capitalize()
            size = view.px(21)
            self.text.draw(view.surface, label, (rect.left + 8, rect.top + 4), size, max_width=rect.width * 0.7)
            time_text = f"{seconds:.1f}s" if math.isfinite(seconds) else ""
            self.text.draw(view.surface, time_text, (rect.right - 8, rect.top + 4), size, DIM_COLOR, anchor="topright")
            y = rect.top - 4

    def _draw_indicators(
        self, view: _View, camera: Camera, player: PlayerShip, missiles: list[Rocket]
    ) -> None:
        """Point at important things that aren't on screen."""
        hostiles: list[tuple[float, Ship]] = []
        allies: list[tuple[float, Ship]] = []
        for ship in self.universe.ships:
            if self._is_noticeable(ship, player):
                group = hostiles if ship.is_hostile_to(player) else allies
                group.append((ship.distance_squared_to(player), ship))
        hostiles.sort(key=lambda pair: (not pair[1].IS_BOSS, pair[0]))
        allies.sort(key=lambda pair: (not isinstance(pair[1], PlayerShip), pair[0]))

        for group, limit in ((allies, MAX_ALLY_INDICATORS), (hostiles, MAX_HOSTILE_INDICATORS)):
            shown = 0
            for distance_squared, ship in group:
                if shown >= limit:
                    break
                size = 15 if ship.IS_BOSS else 10
                color = FACTION_COLORS[ship.faction]
                shown += self._draw_indicator(view, camera, ship, color, size, math.sqrt(distance_squared))

        for missile in missiles[:MAX_MISSILE_INDICATORS]:
            color = WARNING_COLOR if self._blink(5) else WHITE
            if not self._draw_indicator(view, camera, missile, color, 7, None):
                pos: Vec2 = camera._world_to_surface(missile)  # noqa: SLF001
                pygame.draw.circle(view.surface, color, pos, view.px(12), width=1)

    def _draw_indicator(  # noqa: PLR0913
        self, view: _View, camera: Camera, target: PosVel, color: Color, size: float, distance: float | None
    ) -> bool:
        """Draw an arrow close to the surface's edge if `target` is outside of it, and return whether it is."""
        pos: Vec2 = camera._world_to_surface(target)  # noqa: SLF001
        tip = ellipse_point(pos, view.size)
        if tip is None:
            return False
        direction = (pos - view.size / 2).normalize()
        sideways = Vec2(-direction.y, direction.x)
        size = size * view.scale
        base = tip - direction * size * 1.2
        points = [tip + direction * size, base + sideways * size, base + direction * size * 0.5, base - sideways * size]
        pygame.draw.polygon(view.surface, color, points)
        pygame.draw.polygon(view.surface, Color("black"), points, width=1)
        if distance is not None:
            label_pos = tip - direction * (size * 1.5 + 16)
            self.text.draw(
                view.surface, f"{distance / 1000:.1f}k", tuple(label_pos), view.px(18), color, anchor="center"
            )
        return True

    def _draw_missile_warning(self, view: _View, player: PlayerShip, missiles: list[Rocket]) -> None:
        """Tell the player to use flares."""
        if player.health <= 0 or not missiles or not self._blink(3):
            return
        if missiles[0].distance_squared_to(player) > MISSILE_DANGER_DISTANCE**2:
            return
        text = "MISSILE" if len(missiles) == 1 else f"{len(missiles)} MISSILES"
        key = getattr(player.ship_input, "release_flares", None)
        if key is not None and player.flare_cooldown_timer <= 0:
            text += f"  -  flares [{key_name(key)}]"
        pos = (view.size.x / 2, view.size.y * 0.7)
        self.text.draw(view.surface, text, pos, view.px(30), WARNING_COLOR, anchor="center")

    def _draw_messages(self, view: _View, player: PlayerShip) -> None:
        """Draw the feed in the bottom right corner, and announcements in the middle."""
        y = view.size.y - MARGIN
        max_width = view.size.x * 0.42
        size = view.px(26)
        for shown in reversed(self._feed):
            for line in reversed(self.text.wrap(shown.text(), size, max_width)):
                pos = (view.size.x - MARGIN, y)
                color = shown.message.color
                rect = self.text.draw(
                    view.surface, line, pos, size, color, anchor="bottomright", alpha=shown.alpha(), max_width=max_width
                )
                y = rect.top - 3

        y = view.size.y * 0.24
        max_width = view.size.x * 0.9
        if player.health <= 0:
            pos = (view.size.x / 2, y)
            text = "SHIP DESTROYED"
            y = self.text.draw(
                view.surface, text, pos, view.px(72), WARNING_COLOR, anchor="midtop", max_width=max_width
            ).bottom
        for shown in self._announcements:
            pos = (view.size.x / 2, y - 12 * max(0.0, 1 - 6 * shown.age))
            text, color = shown.text(), shown.message.color
            rect = self.text.draw(
                view.surface, text, pos, view.px(72), color, anchor="midtop", alpha=shown.alpha(), max_width=max_width
            )
            y = rect.bottom + 4

    @global_profiler.profile_method
    def _draw_minimap(self, view: _View, camera: Camera, player: PlayerShip, missiles: list[Rocket]) -> None:  # noqa: C901
        """Draw the player's surroundings. Zooms out until the closest enemy is visible."""
        universe = self.universe
        minimap = view.minimap
        surface: Surface = minimap._surface  # noqa: SLF001
        size = Vec2(surface.get_size())

        radius = MINIMAP_MIN_RADIUS
        if player.closest_enemy is not None:
            radius = max(radius, 1.15 * player.closest_enemy.distance_to(player))
        view.minimap_radius += 0.05 * (min(radius, MINIMAP_MAX_RADIUS) - view.minimap_radius)
        zoom = size.x / (2 * view.minimap_radius)
        minimap._zoom = zoom  # noqa: SLF001
        minimap._shift(player.pos_relative_to(minimap) - size / (2 * zoom))  # noqa: SLF001

        surface.fill(Color(6, 10, 18))
        for system in universe.systems:
            system.draw_background(minimap, minimap=True)

        def circle(color: Color, center: Vec2, radius: float) -> None:
            if -radius <= center.x <= size.x + radius and -radius <= center.y <= size.y + radius:
                pygame.draw.circle(surface, color, center, radius)

        def to_map(pos: PosVel) -> Vec2:
            return pos.pos_relative_to(player) * zoom + size / 2

        if universe.star is not None:
            circle(universe.star.color, to_map(universe.star), max(3.0, universe.star.radius * zoom))
        for planet in universe.planets:
            # Grayish, so that they can't be confused with ships
            circle(planet.color.lerp(MINIMAP_PLANET_COLOR, 0.8), to_map(planet), max(2.0, planet.radius * zoom))
        for body in universe.bodies:
            surface.fill(body.color, (*to_map(body), 2, 2))
        for system in universe.systems:
            system.draw(minimap, minimap=True)

        # What's visible on the main screen
        view_size = view.size / camera._zoom * zoom  # noqa: SLF001
        pygame.draw.rect(surface, Color(50, 65, 85), Rect(size / 2 - view_size / 2, view_size), width=1)

        for missile in missiles:
            surface.fill(WARNING_COLOR if self._blink(5) else WHITE, (*to_map(missile), 2, 2))
        for ship in sorted(universe.ships, key=lambda ship: ship.IS_BOSS):
            if not self._is_noticeable(ship, player):
                continue
            pos = to_map(ship)
            color = FACTION_COLORS[ship.faction]
            clamped = Vec2(max(4.0, min(size.x - 5, pos.x)), max(4.0, min(size.y - 5, pos.y)))
            if clamped != pos:
                surface.fill(color.lerp(Color("black"), 0.25), (clamped.x - 1, clamped.y - 1, 3, 3))
            else:
                pygame.draw.circle(surface, color, pos, 5 if ship.IS_BOSS else 3)
                if ship.IS_BOSS:
                    pygame.draw.circle(surface, WHITE, pos, 7, width=1)

        forward = player.get_faced_direction()
        sideways = Vec2(-forward.y, forward.x)
        center = size / 2
        points = [center + forward * 6, center - forward * 4 + sideways * 4, center - forward * 4 - sideways * 4]
        pygame.draw.polygon(surface, FACTION_COLORS[Faction.PLAYER], points)
        pygame.draw.rect(surface, PANEL_BORDER_COLOR, surface.get_rect(), width=2)
