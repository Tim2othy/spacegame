"""Dangerous things that aren't ships, like asteroids, black holes and solar flares.

There are three kinds of hazards:
- `HazardBody`: Destructible things in `universe.bodies`, i.e. asteroids, comets, fuel canisters and derelict stations.
- `Phenomenon`: Things nobody can shoot at, i.e. nebulae, black holes and wormholes.
- `SolarFlare`: Erupts from the star.

The `HazardSystem` places them around the players, just out of view, and forgets about the ones left behind.
"""

from __future__ import annotations

import math
import random
from itertools import pairwise
from typing import TYPE_CHECKING, cast
from weakref import WeakKeyDictionary

import pygame
from pygame import Color
from pygame.math import Vector2 as Vec2

from events import Message, ShipSpawned, ShotFired
from physics import GRAVITATIONAL_CONSTANT, Body, Disk, Pos, PosVel
from systems import System
from weapons import SwarmRocket

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

    from camera import Camera
    from projectiles import Bullet
    from ship import PlayerShip, Ship
    from universe import Universe

BLACK = Color("black")
WHITE = Color("white")

# Where things are placed, relative to a player
MAX_HAZARD_BODIES = 34
BODIES_PER_PLAYER = 13
BODIES_PER_PLAYER_IN_BELT = 20
MAX_NEBULAE = 3
MIN_SPAWN_DISTANCE = 2500.0
MAX_SPAWN_DISTANCE = 6000.0
DESPAWN_DISTANCE = 10000.0
START_CLEARANCE = 1800.0
SHIP_CLEARANCE = 600.0
HOUSEKEEPING_INTERVAL = 0.5
BELT_RADII = (4.5, 9.0, 18.0)  # relative to the star's radius
BELT_WIDTH = 0.12  # relative to the belt's radius
FADE_IN_SECONDS = 1.5

# Asteroids
MIN_SPLIT_RADIUS = 24.0
MIN_ASTEROID_RADIUS = 12.0
ASTEROID_COLORS = (Color(134, 118, 100), Color(120, 112, 112), Color(146, 112, 88), Color(104, 108, 122))

# Fuel canisters and derelict stations
CANISTER_BLAST_RADIUS = 280.0
CANISTER_DAMAGE = 40.0
MELTDOWN_SECONDS = 4.0
DERELICT_BLAST_RADIUS = 650.0
DERELICT_DAMAGE = 70.0

# Comets
COMET_COLOR = Color(170, 225, 255)
COMET_SPEED = 750.0
COMET_BLAST_RADIUS = 380.0
COMET_DAMAGE = 35.0
COMET_TAIL_LENGTH = 1500.0

# Nebulae
NEBULA_COLORS = (Color(70, 26, 92), Color(22, 58, 96), Color(92, 34, 54), Color(20, 78, 70))
NEBULA_REVEAL_DISTANCE = 900.0
NEBULA_REVEAL_SECONDS = 1.5
"""How long shooting gives away the position of a ship that's hiding in a nebula."""

# Black holes
BLACK_HOLE_REACH = 3000.0
BLACK_HOLE_STRENGTH = 6e7  # Its gravitational constant times mass
BLACK_HOLE_HORIZON = 80.0
BLACK_HOLE_DANGER_RADIUS = 550.0  # Here, its gravity is about 80% as strong as a normal ship's thrusters
BLACK_HOLE_DAMAGE = 60.0
BLACK_HOLE_SECONDS = 60.0

# Wormholes
WORMHOLE_RADIUS = 130.0
WORMHOLE_SECONDS = 70.0
WORMHOLE_MIN_EXIT_SPEED = 80.0
WORMHOLE_COLOR = Color(90, 230, 255)

# Solar flares
FLARE_WARNING_SECONDS = 7.0
FLARE_HALF_ANGLE = 20.0
FLARE_DAMAGE = 38.0  # Right next to the star
FLARE_PUSH = 120.0
FLARE_COLOR = Color(255, 150, 50)
COVER_RADIUS = 80.0  # Bodies at least this big also give cover
SHADOW_COLOR = Color(70, 130, 190)

# Pacing of rare events
FIRST_EVENT_SECONDS = (18.0, 28.0)
EVENT_GAP_SECONDS = (22.0, 38.0)

# AI-ships dodging hazards
EVASION_INTERVAL = 0.1
EVASION_HORIZON = 2.0  # How many seconds they look ahead
EVASION_MARGIN = 50.0
EVASION_THRUST = 0.9  # relative to the ship's main thruster


class _HiddenType(int):
    """Falsy, but distinguishable from the `False` someone else (e.g. a cloaking device) set `targetable` to."""


_HIDDEN = cast("bool", _HiddenType(0))


# ---------------------------------------------------------------- Drawing --------------------


class _GlowCache:
    """Soft, additively blended circles. Creating those is slow, so sizes get rounded and reused."""

    SIZE_STEP = 1.09
    MAX_SPRITES = 64
    MAX_RADIUS = 450

    def __init__(self) -> None:
        self._textures: dict[tuple[int, int, int], pygame.Surface] = {}
        self._sprites: dict[tuple[tuple[int, int, int], int], pygame.Surface] = {}

    def _texture(self, color: tuple[int, int, int]) -> pygame.Surface:
        if color not in self._textures:
            if len(self._textures) >= self.MAX_SPRITES:
                self._textures.clear()
            size = 64
            texture = pygame.Surface((2 * size, 2 * size))
            for radius in range(size, 0, -1):
                strength = (1 - (radius / size) ** 2) ** 2
                pygame.draw.circle(texture, [int(c * strength) for c in color], (size, size), radius)
            self._textures[color] = texture
        return self._textures[color]

    def draw(self, camera: Camera, color: Color, center: Pos, radius: float, brightness: float = 1.0) -> None:
        """Draw a glow with worldspace-`radius`."""
        radius_px = min(self.MAX_RADIUS, radius * _zoom(camera))
        if radius_px < 1 or not _is_visible(camera, center, radius):
            return
        # Few brightness-steps, so that sprites can be reused
        level = round(max(0.0, min(1.0, brightness)) * 16) / 16
        if level == 0:
            return
        rgb = (int(color.r * level), int(color.g * level), int(color.b * level))
        step = round(math.log(radius_px, self.SIZE_STEP))
        key = (rgb, step)
        sprite = self._sprites.pop(key, None)
        if sprite is None:
            size = max(2, round(2 * self.SIZE_STEP**step))
            sprite = pygame.transform.smoothscale(self._texture(rgb), (size, size))
            if len(self._sprites) >= self.MAX_SPRITES:
                del self._sprites[next(iter(self._sprites))]  # The least recently used one
        self._sprites[key] = sprite
        position = _to_surface(camera, center) - Vec2(sprite.get_size()) / 2
        _surface(camera).blit(sprite, position, special_flags=pygame.BLEND_RGB_ADD)


_glows = _GlowCache()


def _surface(camera: Camera) -> pygame.Surface:
    return camera._surface  # noqa: SLF001


def _zoom(camera: Camera) -> float:
    return camera._zoom  # noqa: SLF001


def _to_surface(camera: Camera, pos: Pos) -> Vec2:
    return camera._world_to_surface(pos)  # noqa: SLF001


def _view_radius(camera: Camera) -> float:
    """Return the worldspace-distance from the center of the screen to its corners."""
    return Vec2(_surface(camera).get_size()).length() / (2 * _zoom(camera))


def _is_visible(camera: Camera, center: Pos, radius: float) -> bool:
    x, y = _to_surface(camera, center)
    width, height = _surface(camera).get_size()
    reach = radius * _zoom(camera) + 2
    return -reach < x < width + reach and -reach < y < height + reach


def _dim(color: Color, brightness: float) -> Color:
    """Return `color`, darkened. `brightness` is in [0, 1]."""
    return BLACK.lerp(color, max(0.0, min(1.0, brightness)))


def _polar(length: float, angle: float) -> Vec2:
    vec = Vec2(0, 0)
    vec.from_polar((length, angle))
    return vec


def _angle_between(a: float, b: float) -> float:
    """Return the absolute difference between two angles in degrees.

    >>> _angle_between(350, 10)
    20
    """
    return abs((a - b + 180) % 360 - 180)


# ---------------------------------------------------------------- Bodies --------------------


class HazardBody(Body):
    """A destructible hazard. Fades in, and flashes when hit."""

    def __init__(
        self, relative_to: PosVel, relative_pos: Vec2, relative_vel: Vec2, radius: float, color: Color
    ) -> None:
        """Create a new hazard with a random orientation."""
        super().__init__(relative_to, relative_pos, relative_vel, radius, color)
        self.angle = random.uniform(0, 360)
        self.age: float = 0.0
        self.flash: float = 0.0
        self._sun: Pos | None = None

    def suffer_damage(self, damage: float, attacker: Ship | None = None) -> None:
        """Lose health and flash."""
        super().suffer_damage(damage, attacker)
        if damage > 0:
            self.flash = 0.12

    def on_step(self, universe: Universe, dt: float) -> None:
        """Keep track of time."""
        self.age += dt
        self.flash = max(0.0, self.flash - dt)
        self._sun = universe.star

    def _shade(self, color: Color) -> Color:
        """Apply fading and flashing to a color."""
        if self.flash > 0:
            color = color.lerp(WHITE, min(1.0, self.flash * 6))
        return color if self.age >= FADE_IN_SECONDS else _dim(color, self.age / FADE_IN_SECONDS)

    def _draw_if_tiny(self, camera: Camera, color: Color) -> bool:
        """Return whether there's no point in drawing details, because `self` is tiny or invisible."""
        if not _is_visible(camera, self, self.radius * 1.3):
            return True
        radius_px = self.radius * _zoom(camera)
        if radius_px < 2.5:  # noqa: PLR2004
            pygame.draw.circle(_surface(camera), self._shade(color), _to_surface(camera, self), max(1.0, radius_px))
            return True
        return False

    def _draw_shape(self, camera: Camera, color: Color, points: Iterable[tuple[float, float]]) -> None:
        """Draw a polygon. `points` are relative to self's radius and rotate with it. Assumes that `self` is visible."""
        center = _to_surface(camera, self)
        scale = self.radius * _zoom(camera)
        angle = math.radians(self.angle)
        cos, sin = math.cos(angle) * scale, math.sin(angle) * scale
        pygame.draw.polygon(
            _surface(camera),
            self._shade(color),
            [(center.x + x * cos - y * sin, center.y + x * sin + y * cos) for x, y in points],
        )


class Asteroid(HazardBody):
    """A spinning rock. Good cover, unless someone shoots it to pieces."""

    def __init__(
        self,
        relative_to: PosVel,
        relative_pos: Vec2,
        relative_vel: Vec2,
        radius: float,
        color: Color | None = None,
    ) -> None:
        """Create an asteroid with a random shape."""
        super().__init__(relative_to, relative_pos, relative_vel, radius, color or random.choice(ASTEROID_COLORS))
        self.health = 10 + radius * 1.3
        self.angular_velocity = random.gauss(0, 900 / (radius + 10))
        corners = 7 + int(min(6, radius / 14))
        self._shape: list[tuple[float, float]] = []
        for i in range(corners):
            corner = _polar(random.uniform(0.82, 1.12), 360 * (i + random.uniform(-0.3, 0.3)) / corners)
            self._shape.append((corner.x, corner.y))
        self._craters = [
            (_polar(random.uniform(0.1, 0.6), random.uniform(0, 360)), random.uniform(0.08, 0.2))
            for _ in range(int(min(5, radius / 16)))
        ]

    def pieces(self) -> list[Asteroid]:
        """Return the smaller asteroids this one splits into. Their total momentum relative to `self` is zero."""
        if self.radius < MIN_SPLIT_RADIUS:
            return []
        count = random.choice((2, 2, 3))
        # Lose some of the mass as dust, which keeps self's velocity.
        shares = [random.uniform(0.7, 1.3) for _ in range(count)]
        radii = [self.radius * (0.75 * share / sum(shares)) ** (1 / 3) for share in shares]
        radii = [radius for radius in radii if radius >= MIN_ASTEROID_RADIUS]
        if not radii:
            return []
        start_angle = random.uniform(0, 360)
        speed = random.uniform(40, 90)
        directions = [_polar(1, start_angle + 360 * i / len(radii)) for i in range(len(radii))]
        velocities = [direction * speed for direction in directions]
        total_mass = sum(radius**3 for radius in radii)
        excess = sum((vel * radius**3 for vel, radius in zip(velocities, radii, strict=True)), Vec2(0, 0)) / total_mass
        # Every piece stays inside of what used to be self, so it can't end up inside of a ship.
        return [
            Asteroid(self, direction * (self.radius - radius), vel - excess, radius, self.color)
            for direction, vel, radius in zip(directions, velocities, radii, strict=True)
        ]

    def on_destroyed(self, universe: Universe) -> None:
        """Split into pieces."""
        universe.create_particle_cloud(self, 12, self.color, 60 + self.radius)
        room = MAX_HAZARD_BODIES - sum(isinstance(body, HazardBody) for body in universe.bodies)
        pieces = self.pieces()
        if len(pieces) <= room:
            for piece in pieces:
                piece.age = FADE_IN_SECONDS
                universe.add_body(piece)

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw an irregular polygon, lit by the star."""
        color = color or self.color
        if self._draw_if_tiny(camera, color):
            return
        self._draw_shape(camera, _dim(color, 0.5), self._shape)
        light = Vec2(0, 0)
        if self._sun is not None:
            light = self._sun.pos_relative_to(self)
            light = light.normalize().rotate(-self.angle) * 0.13 if light != Vec2(0, 0) else light
        self._draw_shape(camera, color, [(0.8 * x + light.x, 0.8 * y + light.y) for x, y in self._shape])
        zoom = _zoom(camera)
        if self.radius * zoom > 7:  # noqa: PLR2004
            crater_color = self._shade(_dim(color, 0.62))
            for pos, size in self._craters:
                center = _to_surface(camera, self) + pos.rotate(self.angle) * self.radius * zoom
                pygame.draw.circle(_surface(camera), crater_color, center, size * self.radius * zoom)


class FuelCanister(HazardBody):
    """Lost cargo. Explodes when it gets hit, and takes everything nearby with it."""

    HEALTH = 8.0
    FUSE_SECONDS = 0.18
    """Short delay before exploding, so that chain-reactions look like some."""

    def __init__(self, relative_to: PosVel, relative_pos: Vec2, relative_vel: Vec2) -> None:
        """Create a new fuel canister."""
        super().__init__(relative_to, relative_pos, relative_vel, 16.0, Color(205, 60, 40))
        self.angular_velocity = random.uniform(-60, 60)
        self.fuse: float | None = None

    def suffer_damage(self, damage: float, attacker: Ship | None = None) -> None:
        """Light the fuse if there's too much damage."""
        super().suffer_damage(damage, attacker)
        if self.health <= 0 and self.fuse is None:
            self.fuse = self.FUSE_SECONDS
        if self.fuse is not None:
            self.health = self.HEALTH

    def on_step(self, universe: Universe, dt: float) -> None:
        """Burn the fuse."""
        super().on_step(universe, dt)
        if self.fuse is not None:
            self.fuse -= dt
            if self.fuse <= 0:
                self.health = 0

    def on_destroyed(self, universe: Universe) -> None:
        """Explode."""
        universe.explode(
            self,
            CANISTER_BLAST_RADIUS,
            CANISTER_DAMAGE,
            self.last_attacker,
            color=Color(255, 120, 40),
            hurts_owner=True,
        )

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a red barrel with a blinking light."""
        color = color or self.color
        blinking = self.fuse is not None or self.age % 1.0 < 0.15  # noqa: PLR2004
        if self._draw_if_tiny(camera, Color("yellow") if blinking else color):
            return
        self._draw_shape(camera, color, [(-1.1, -0.7), (1.1, -0.7), (1.1, 0.7), (-1.1, 0.7)])
        self._draw_shape(camera, Color(240, 200, 60), [(-0.35, -0.7), (0.1, -0.7), (0.35, 0.7), (-0.1, 0.7)])
        self._draw_shape(camera, _dim(color, 0.5), [(1.1, -0.4), (1.4, -0.3), (1.4, 0.3), (1.1, 0.4)])
        if blinking:
            _glows.draw(camera, Color(255, 90, 50), self, self.radius * 4)


class Derelict(HazardBody):
    """An abandoned station. If it gets damaged too much, its reactor melts down."""

    HEALTH = 260.0
    UNSTABLE_HEALTH = 150.0

    def __init__(self, relative_to: PosVel, relative_pos: Vec2, relative_vel: Vec2) -> None:
        """Create a new, still intact derelict station."""
        super().__init__(relative_to, relative_pos, relative_vel, 85.0, Color(120, 128, 140))
        self.angular_velocity = random.choice((-1, 1)) * random.uniform(4, 9)
        self.meltdown_timer: float | None = None
        """Seconds until the explosion. None while the reactor is fine."""
        self._missing_panel = random.randrange(4)

    def on_step(self, universe: Universe, dt: float) -> None:
        """Count down to the explosion, if there is going to be one."""
        super().on_step(universe, dt)
        if self.meltdown_timer is None:
            if self.health < self.UNSTABLE_HEALTH:
                self.meltdown_timer = MELTDOWN_SECONDS
        else:
            self.meltdown_timer -= dt
            if self.meltdown_timer <= 0:
                self.health = 0

    def on_destroyed(self, universe: Universe) -> None:
        """Explode."""
        color = Color(140, 200, 255)
        attacker = self.last_attacker
        universe.explode(self, DERELICT_BLAST_RADIUS, DERELICT_DAMAGE, attacker, color=color, hurts_owner=True)
        universe.create_particle_cloud(self, 40, self.color, 250)

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a hub with four arms, some of which are broken, and the blast radius if it's about to explode."""
        color = color or self.color
        if self.meltdown_timer is not None:
            urgency = 1 - self.meltdown_timer / MELTDOWN_SECONDS
            pulse = 0.5 + 0.5 * math.sin(self.age * (10 + 25 * urgency))
            camera.draw_ring(_dim(Color(255, 70, 50), 0.4 + 0.6 * pulse), self, DERELICT_BLAST_RADIUS)
            camera.draw_ring(_dim(Color(255, 70, 50), 0.6), self, max(1.0, DERELICT_BLAST_RADIUS * urgency))
            _glows.draw(camera, Color(120, 180, 255), self, self.radius * (1.5 + 2 * urgency), 0.4 + 0.6 * pulse)
        if self._draw_if_tiny(camera, color):
            return
        panel_color = Color(38, 62, 110)
        for arm in range(4):
            cos, sin = ((1, 0), (0, 1), (-1, 0), (0, -1))[arm]

            def turned(
                points: Sequence[tuple[float, float]], cos: int = cos, sin: int = sin
            ) -> list[tuple[float, float]]:
                return [(x * cos - y * sin, x * sin + y * cos) for x, y in points]

            broken = arm == self._missing_panel
            length = 0.62 if broken else 1.0
            self._draw_shape(camera, _dim(color, 0.6), turned([(0, -0.07), (length, -0.07), (length, 0.07), (0, 0.07)]))
            if broken:
                self._draw_shape(camera, panel_color, turned([(0.5, -0.35), (0.72, -0.2), (0.6, -0.05), (0.45, -0.08)]))
            else:
                self._draw_shape(camera, panel_color, turned([(0.62, -0.42), (1, -0.42), (1, 0.42), (0.62, 0.42)]))
                self._draw_shape(
                    camera, _dim(color, 0.6), turned([(0.79, -0.42), (0.83, -0.42), (0.83, 0.42), (0.79, 0.42)])
                )
        octagon = [(0.42 * math.cos(math.radians(a)), 0.42 * math.sin(math.radians(a))) for a in range(0, 360, 45)]
        self._draw_shape(camera, color, octagon)
        self._draw_shape(camera, _dim(color, 0.5), [(0.6 * x, 0.6 * y) for x, y in octagon])
        core = Color(140, 200, 255) if self.meltdown_timer is None else Color(255, 90, 70)
        brightness = 0.35 if self.meltdown_timer is None and self.age % 3 > 0.3 else 1.0  # noqa: PLR2004
        self._draw_shape(camera, _dim(core, brightness), [(0.3 * x, 0.3 * y) for x, y in octagon])


class Comet(HazardBody):
    """A fast ball of ice, with a tail pointing away from the star. Shatters violently."""

    HEALTH = 90.0

    def __init__(self, relative_to: PosVel, relative_pos: Vec2, relative_vel: Vec2) -> None:
        """Create a new comet."""
        super().__init__(relative_to, relative_pos, relative_vel, 48.0, COMET_COLOR)
        self.angular_velocity = random.choice((-1, 1)) * random.uniform(30, 60)
        self._shape = [
            (corner.x, corner.y) for corner in (_polar(random.uniform(0.85, 1.1), 360 * i / 9) for i in range(9))
        ]
        self._streaks = [(random.uniform(-0.09, 0.09), random.uniform(0.4, 1.0)) for _ in range(9)]
        self._backwards = -relative_vel.normalize() if relative_vel != Vec2(0, 0) else Vec2(1, 0)

    def tail_direction(self) -> Vec2:
        """Return the direction of the tail, which is caused by the star's radiation."""
        if self._sun is None:
            return self._backwards
        away = self.pos_relative_to(self._sun)
        # Real comets have two tails. This one's is somewhere in the middle, because that looks fast.
        direction = (away.normalize() if away != Vec2(0, 0) else Vec2(0, 0)) + self._backwards
        return direction.normalize() if direction.length() > 0.2 else self._backwards  # noqa: PLR2004

    def on_destroyed(self, universe: Universe) -> None:
        """Shatter."""
        universe.explode(
            self, COMET_BLAST_RADIUS, COMET_DAMAGE, self.last_attacker, color=COMET_COLOR, hurts_owner=True
        )
        universe.create_particle_cloud(self, 50, WHITE, 300)

    def draw_tail(self, camera: Camera) -> None:
        """Draw the tail. Belongs behind everything else."""
        if not _is_visible(camera, self, COMET_TAIL_LENGTH * 1.2):
            return
        direction = self.tail_direction()
        sideways = Vec2(-direction.y, direction.x)
        brightness = min(1.0, self.age / FADE_IN_SECONDS)
        for i, (spread, length) in enumerate(self._streaks):
            flicker = 0.75 + 0.25 * math.sin(self.age * 9 + 2.4 * i)
            end = Pos(self, (direction + sideways * spread) * COMET_TAIL_LENGTH * length * flicker)
            start = Pos(self, sideways * spread * 6 * self.radius)
            camera.draw_hairline(_dim(COMET_COLOR, 0.35 * brightness * length), start, end)
        for i in range(9):
            progress = i / 9
            pos = Pos(self, direction * COMET_TAIL_LENGTH * progress * 0.9)
            _glows.draw(camera, Color(50, 105, 150), pos, 110 + 190 * progress, brightness * (1 - progress) ** 1.5)

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw the core. `HazardSystem` draws the tail."""
        color = color or self.color
        if self._draw_if_tiny(camera, color):
            return
        _glows.draw(camera, Color(90, 140, 180), self, self.radius * 2.6, 0.9)
        self._draw_shape(camera, color, self._shape)
        self._draw_shape(camera, Color(225, 245, 255), [(0.6 * x - 0.1, 0.6 * y - 0.1) for x, y in self._shape])


# ---------------------------------------------------------------- Phenomena --------------------


class Phenomenon(Disk):
    """Something intangible in space that affects what's nearby. Falls around the star like everything else."""

    FADE_SECONDS = 2.0

    def __init__(self, anchor: PosVel, radius: float, color: Color, seconds: float) -> None:
        """Create a phenomenon at `anchor` (moving like it), that exists for some `seconds`."""
        super().__init__(anchor, Vec2(0, 0), Vec2(0, 0), radius, color)
        self.age: float = 0.0
        self.remaining: float = seconds

    @property
    def intensity(self) -> float:
        """How visible it is, in [0, 1]. Less than 1 when it has just appeared or is about to vanish."""
        return max(0.0, min(1.0, self.age / self.FADE_SECONDS, self.remaining / self.FADE_SECONDS))

    def vanish(self) -> None:
        """Start to disappear."""
        self.remaining = min(self.remaining, self.FADE_SECONDS)

    def step_in(self, universe: Universe, dt: float) -> None:
        """Move, and age."""
        universe.apply_gravity_to(self, dt)
        self.step(dt)
        self.age += dt
        self.remaining -= dt

    def draw_background(self, camera: Camera) -> None:
        """Draw what belongs behind the ships."""

    def draw_minimap(self, camera: Camera) -> None:
        """Draw a symbol on the minimap."""
        radius = max(3.0 / _zoom(camera), self.radius)
        camera.draw_circle(_dim(self.color, self.intensity), self, radius, width=1)


class Nebula(Phenomenon):
    """A cloud of gas. AIs only notice ships in there if they get close, or if the ships shoot."""

    def __init__(self, anchor: PosVel, radius: float) -> None:
        """Create a nebula with a random color and shape."""
        super().__init__(anchor, radius, random.choice(NEBULA_COLORS), math.inf)
        other_color = random.choice(NEBULA_COLORS)
        self._puffs: list[tuple[Vec2, float, Color, float]] = [(Vec2(0, 0), radius * 0.6, self.color, 0.7)]
        for i in range(7):
            size = radius * random.uniform(0.42, 0.58)
            offset = _polar(random.uniform(0.6, 0.95) * (radius - size * 0.6), 51 * i + random.uniform(-15, 15))
            color = self.color.lerp(other_color, random.choice((0.0, 0.3, 0.8)))
            self._puffs.append((offset, size, color, random.uniform(0.6, 1.0)))

    def contains(self, pos: Pos) -> bool:
        """Return whether something at `pos` is hidden."""
        return self.distance_squared_to(pos) < (self.radius * 0.85) ** 2

    def draw_background(self, camera: Camera) -> None:
        """Draw slowly swirling puffs of gas."""
        if not _is_visible(camera, self, self.radius * 1.2):
            return
        for offset, size, color, brightness in self._puffs:
            _glows.draw(camera, color, Pos(self, offset.rotate(self.age * 1.5)), size, brightness * self.intensity)

    def draw_minimap(self, camera: Camera) -> None:
        """Draw a cloud on the minimap."""
        camera.draw_circle(_dim(self.color, 0.8), self, self.radius)


class BlackHole(Phenomenon):
    """Attracts everything, bends trajectories, and chews up what gets too close."""

    def __init__(self, anchor: PosVel) -> None:
        """Create a black hole that evaporates after a while."""
        super().__init__(anchor, BLACK_HOLE_HORIZON, Color(255, 150, 70), BLACK_HOLE_SECONDS)

    def acceleration_of(self, pos: Pos) -> Vec2:
        """Return the gravitational acceleration at `pos`, which is zero outside of the black hole's reach."""
        delta = self.pos_relative_to(pos)
        distance_squared = delta.length_squared()
        if not 0 < distance_squared < BLACK_HOLE_REACH**2:
            return Vec2(0, 0)
        strength = 1 / max(distance_squared, BLACK_HOLE_HORIZON**2) - 1 / BLACK_HOLE_REACH**2
        return delta * (BLACK_HOLE_STRENGTH * self.intensity * strength / math.sqrt(distance_squared))

    def swallows(self, pos: Pos) -> bool:
        """Return whether something at `pos` is beyond the event horizon."""
        return self.intensity > 0.5 and self.distance_squared_to(pos) < self.radius**2  # noqa: PLR2004

    def draw_background(self, camera: Camera) -> None:
        """Draw the accretion disk and a warning-ring."""
        if not _is_visible(camera, self, BLACK_HOLE_DANGER_RADIUS * 1.2):
            return
        _glows.draw(camera, Color(150, 62, 20), self, self.radius * 5.5, self.intensity)
        # Spiral arms
        for arm in range(4):
            points = [
                _to_surface(
                    camera,
                    Pos(self, _polar(self.radius * (1.1 + 0.3 * i), arm * 90 + 230 * self.age - 18 * i)),
                )
                for i in range(16)
            ]
            for i, (start, end) in enumerate(pairwise(points)):
                pygame.draw.line(_surface(camera), _dim(self.color, self.intensity * (0.8 - i * 0.048)), start, end, 2)
        # Don't cross this line
        ring_color = _dim(Color(255, 70, 60), self.intensity * (0.6 + 0.25 * math.sin(self.age * 4)))
        for dash in range(24):
            angle = dash * 15 - self.age * 12
            start = Pos(self, _polar(BLACK_HOLE_DANGER_RADIUS, angle))
            camera.draw_hairline(ring_color, start, Pos(self, _polar(BLACK_HOLE_DANGER_RADIUS, angle + 8)))

    def draw_front(self, camera: Camera) -> None:
        """Draw the event horizon, in front of whatever is falling in."""
        if self.intensity == 0:
            return
        radius = self.radius * self.intensity
        camera.draw_circle(BLACK, self, radius)
        width = max(2, int(radius * 0.09 * _zoom(camera)))
        camera.draw_circle(Color(255, 225, 180), self, radius * 1.06, width=width)


class Wormhole(Phenomenon):
    """One of two mouths. Whatever enters one leaves the other one, just as fast relative to it."""

    def __init__(self, anchor: PosVel) -> None:
        """Create a mouth that doesn't lead anywhere until `other` is set."""
        super().__init__(anchor, WORMHOLE_RADIUS, WORMHOLE_COLOR, WORMHOLE_SECONDS)
        self.other: Wormhole = self

    @staticmethod
    def pair(first: PosVel, second: PosVel) -> tuple[Wormhole, Wormhole]:
        """Create two connected mouths."""
        a, b = Wormhole(first), Wormhole(second)
        a.other, b.other = b, a
        return a, b

    def teleport_if_inside(self, disk: Disk) -> bool:
        """Move `disk` to the other mouth if it's inside of this one, and return whether that happened."""
        if self.intensity < 0.5 or self.distance_squared_to(disk) >= self.radius**2:  # noqa: PLR2004
            return False
        vel = disk.vel_relative_to(self)
        direction = vel.normalize() if vel != Vec2(0, 0) else self.other.pos_relative_to(self).normalize()
        exit_vel = direction * max(WORMHOLE_MIN_EXIT_SPEED, vel.length())
        # Come out on the far side, already leaving. Otherwise, it would immediately get teleported back.
        exit_pos = direction * (self.other.radius + disk.radius + 5)
        disk._shift(self.other.pos_relative_to(disk) + exit_pos)  # noqa: SLF001
        disk._add_vel(self.other.vel_relative_to(disk) + exit_vel)  # noqa: SLF001
        return True

    def draw_background(self, camera: Camera) -> None:
        """Draw a tunnel of rings, and which direction it leads to."""
        if not _is_visible(camera, self, self.radius * 2):
            return
        # Flicker before collapsing
        flicker = 1.0 if self.remaining > 8 else 0.65 + 0.35 * math.sin(self.age * 25)  # noqa: PLR2004
        brightness = self.intensity * flicker
        _glows.draw(camera, Color(20, 85, 110), self, self.radius * 2, brightness)
        for ring in range(5):
            depth = (ring / 5 + self.age * 0.35) % 1  # Rings fall inwards
            radius = self.radius * self.intensity * (1 - depth) ** 1.4
            camera.draw_circle(
                _dim(self.color, brightness * min(1.0, depth * 4)), self, radius, width=max(1, int(4 * _zoom(camera)))
            )
        for arm in range(3):
            points = [
                _to_surface(camera, Pos(self, _polar(self.radius * i / 8, arm * 120 + self.age * 90 + 22 * i)))
                for i in range(9)
            ]
            color = _dim(Color(200, 250, 255), brightness * 0.8)
            pygame.draw.lines(_surface(camera), color, closed=False, points=points)
        camera.draw_circle(
            _dim(self.color, brightness), self, self.radius * self.intensity, width=max(2, int(9 * _zoom(camera)))
        )
        direction = self.other.pos_relative_to(self)
        if direction != Vec2(0, 0):
            pointer = Pos(self, direction.normalize() * self.radius * 1.25)
            camera.draw_arrow(_dim(self.color, brightness), pointer, direction, 45)


# ---------------------------------------------------------------- Solar flares --------------------


class SolarFlare:
    """A wave of plasma that sweeps through a sector around the star. Whatever is behind a planet is safe."""

    def __init__(self, star: Disk, direction: float) -> None:
        """Announce a flare towards `direction` (in degrees)."""
        self.star = star
        self.direction = direction
        self.warning: float = FLARE_WARNING_SECONDS
        self.reach: float = max(5000.0, star.radius * 8)
        self.speed: float = max(900.0, self.reach / 9)
        self.front: float = star.radius
        self.age: float = 0.0

    @property
    def is_over(self) -> bool:
        """Whether the wave has dissipated."""
        return self.front >= self.reach

    def is_in_path(self, pos: Pos) -> bool:
        """Return whether `pos` is somewhere the wave will get to, or has already been."""
        delta = pos.pos_relative_to(self.star)
        if not 0 < delta.length_squared() < self.reach**2:
            return False
        return _angle_between(delta.as_polar()[1], self.direction) < FLARE_HALF_ANGLE

    def seconds_until(self, pos: Pos) -> float:
        """Return how long it takes until the wave gets to `pos`. Negative if it already has."""
        return self.warning + (pos.distance_to(self.star) - self.front) / self.speed

    def cover_of(self, disk: Disk, covers: Iterable[Disk]) -> Disk | None:
        """Return which of the `covers` is between `disk` and the star, if any."""
        delta = disk.pos_relative_to(self.star)
        distance = delta.length()
        if distance == 0:
            return None
        direction = delta / distance
        for cover in covers:
            if cover is disk:
                continue
            cover_delta = cover.pos_relative_to(self.star)
            along = cover_delta.dot(direction)
            if 0 < along < distance and abs(cover_delta.cross(direction)) < cover.radius:
                return cover
        return None

    def damage_at(self, distance: float) -> float:
        """Return the damage at `distance` from the star's center. The wave gets weaker further away."""
        return FLARE_DAMAGE * max(0.0, 1 - 0.7 * distance / self.reach)

    def step(self, universe: Universe, dt: float) -> None:
        """Let the wave expand and burn the ships it passes."""
        self.age += dt
        if self.warning > 0:
            self.warning -= dt
            return
        previous_front = self.front
        self.front += self.speed * dt
        covers: list[Disk] | None = None
        for ship in universe.ships:
            distance = ship.distance_to(self.star)
            # A ship might be moving inwards, but at most by some 20 units per step.
            if not (previous_front - 20 < distance <= self.front) or not self.is_in_path(ship):
                continue
            if "Scorched" in ship.status_effects:
                continue
            if covers is None:
                covers = flare_covers(universe)
            if self.cover_of(ship, covers) is not None:
                continue
            ship.status_effects["Scorched"] = 1.0  # Also prevents getting hit twice
            ship.suffer_damage(self.damage_at(distance))
            outwards = ship.pos_relative_to(self.star).normalize()
            ship.add_impulse(outwards * FLARE_PUSH * ship.mass)
            universe.create_particle_cloud(ship, 15, FLARE_COLOR, 250)

    def draw(self, camera: Camera, planets: Sequence[Disk], *, minimap: bool) -> None:
        """Draw the sector during the warning, where it's safe, and the wave."""
        left, right = self.direction - FLARE_HALF_ANGLE, self.direction + FLARE_HALF_ANGLE
        pulse = 0.5 + 0.5 * math.sin(self.age * 7)
        fade = 1 - self.front / self.reach
        edge_color = _dim(Color(255, 80, 40), (0.45 + 0.4 * pulse) * (1.0 if self.warning > 0 else fade))
        for angle in (left, right):
            start = Pos(self.star, _polar(self.star.radius, angle))
            camera.draw_hairline(edge_color, start, Pos(self.star, _polar(self.reach, angle)))
        shadows = self._shadows(planets)
        if not minimap:
            self._draw_shadows(camera, shadows)
        if self.warning > 0:
            # The star is brewing something
            progress = 1 - self.warning / FLARE_WARNING_SECONDS
            for i in range(-2, 3):
                pos = Pos(self.star, _polar(self.star.radius * (0.97 + 0.05 * progress), self.direction + 8 * i))
                size = self.star.radius * (0.1 + 0.35 * progress) * (1 - 0.15 * abs(i))
                _glows.draw(camera, FLARE_COLOR, pos, size, 0.3 + 0.5 * progress + 0.2 * pulse)
            # Faint waves show where it's going to go
            ripple = self.star.radius + (self.age * 0.5 % 1) * (self.reach - self.star.radius)
            self._draw_arc(camera, _dim(Color(255, 80, 40), 0.35), ripple, 1, shadows)
            return
        thickness = 1 if minimap else max(3, int(46 * _zoom(camera)))
        for i, color in enumerate((WHITE, Color(255, 235, 130), FLARE_COLOR, Color(210, 70, 30), Color(120, 30, 20))):
            radius = self.front - i * 45
            if radius > self.star.radius:
                self._draw_arc(camera, _dim(color, 0.35 + 0.65 * fade), radius, thickness, shadows)

    def _shadows(self, planets: Iterable[Disk]) -> list[tuple[float, float, float]]:
        """Return (distance, angle, half_angle) of every shadow in the sector."""
        shadows = []
        for planet in planets:
            distance, angle = planet.pos_relative_to(self.star).as_polar()
            if planet.radius < distance < self.reach:
                half_angle = math.degrees(math.asin(planet.radius / distance))
                if _angle_between(angle, self.direction) < FLARE_HALF_ANGLE + half_angle:
                    shadows.append((distance, angle, half_angle))
        return shadows

    def _draw_shadows(self, camera: Camera, shadows: Iterable[tuple[float, float, float]]) -> None:
        color = _dim(SHADOW_COLOR, 0.8 * (1 - self.front / self.reach))
        for distance, angle, half_angle in shadows:
            length = min(self.reach, distance + 4000)
            for side in (-1, 0, 1):
                start = Pos(self.star, _polar(distance, angle + side * half_angle))
                end = Pos(self.star, _polar(length, angle + side * half_angle))
                camera.draw_hairline(color, start, end)

    def _draw_arc(
        self,
        camera: Camera,
        color: Color,
        radius: float,
        thickness: int,
        shadows: Sequence[tuple[float, float, float]],
    ) -> None:
        steps = 48
        line: list[Vec2] = []
        lines = [line]
        for i in range(steps + 1):
            angle = self.direction + FLARE_HALF_ANGLE * (2 * i / steps - 1)
            if any(distance < radius and _angle_between(angle, middle) < half for distance, middle, half in shadows):
                line = []
                lines.append(line)
            else:
                line.append(_to_surface(camera, Pos(self.star, _polar(radius, angle))))
        for points in lines:
            if len(points) > 1:
                pygame.draw.lines(_surface(camera), color, closed=False, points=points, width=thickness)


def flare_covers(universe: Universe) -> list[Disk]:
    """Return everything one can hide behind during a solar flare."""
    return [*universe.planets, *(body for body in universe.bodies if body.radius >= COVER_RADIUS)]


# ---------------------------------------------------------------- System --------------------


class HazardSystem(System):
    """Places hazards around the players, and lets them affect ships and projectiles."""

    def __init__(self, universe: Universe) -> None:
        """Place the first few hazards. The players should already exist."""
        super().__init__(universe)
        self.phenomena: list[Phenomenon] = []
        self.flare: SolarFlare | None = None

        self._orbit_direction = random.choice((90, -90))
        self._view_radii: dict[int, float] = {}
        """How far each player (by id) can see. Things should appear further away than that."""
        self._housekeeping_timer: float = 0.0
        self._event_timer: float = random.uniform(*FIRST_EVENT_SECONDS)
        self._upcoming_events: list[Callable[[], bool]] = []

        self._last_shots: WeakKeyDictionary[Ship, float] = WeakKeyDictionary()
        self._hidden_ships: list[Ship] = []
        self._evasion_timer: float = 0.0
        self._evasions: list[tuple[Ship, Vec2]] = []
        self._projectile_dt: float = 0.0
        self._hud_font: pygame.font.Font | None = None

        universe.events.subscribe(ShipSpawned, self._on_ship_spawned)
        universe.events.subscribe(ShotFired, self._on_shot_fired)

        for observer in self._observers():
            for _ in range(3):
                self._spawn_site(observer, START_CLEARANCE, START_CLEARANCE * 2)

    # Queries

    @property
    def black_holes(self) -> list[BlackHole]:
        """All black holes."""
        return [p for p in self.phenomena if isinstance(p, BlackHole)]

    @property
    def wormholes(self) -> list[Wormhole]:
        """All mouths of wormholes."""
        return [p for p in self.phenomena if isinstance(p, Wormhole)]

    @property
    def nebulae(self) -> list[Nebula]:
        """All nebulae."""
        return [p for p in self.phenomena if isinstance(p, Nebula)]

    def _bodies(self) -> list[HazardBody]:
        return [body for body in self.universe.bodies if isinstance(body, HazardBody)]

    def _observers(self) -> list[Ship]:
        """Return the ships that things should happen around: The players, or if there are none, some other ship."""
        players: list[Ship] = [player for player in self.universe.player_ships if player.health > 0]
        return players or self.universe.ships[:1]

    def _spawn_distance(self, observer: Ship) -> float:
        """Return how far away things have to be so that `observer` doesn't see them appear."""
        view_radius = self._view_radii.get(id(observer), 0.0)
        return max(MIN_SPAWN_DISTANCE, min(MAX_SPAWN_DISTANCE, view_radius * 1.1))

    # Placement

    def _orbital_velocity(self, observer: PosVel, offset: Vec2) -> Vec2:
        """Return the velocity of a circular orbit at `offset` from `observer`, relative to `observer`."""
        star = self.universe.star
        if star is None:
            return Vec2(0, 0)
        delta = observer.pos_relative_to(star) + offset
        if delta == Vec2(0, 0):
            return Vec2(0, 0)
        speed = math.sqrt(GRAVITATIONAL_CONSTANT * star.mass / delta.length())
        return delta.normalize().rotate(self._orbit_direction) * speed - observer.vel_relative_to(star)

    def _belt_near(self, distance: float, tolerance: float) -> float | None:
        """Return the radius of the asteroid belt that's at most `tolerance` away from `distance` from the star."""
        star = self.universe.star
        if star is None:
            return None
        belt = min((radius * star.radius for radius in BELT_RADII), key=lambda radius: abs(radius - distance))
        return belt if abs(belt - distance) < tolerance else None

    def _is_in_belt(self, pos: Pos) -> bool:
        star = self.universe.star
        if star is None:
            return False
        distance = pos.distance_to(star)
        return self._belt_near(distance, distance * BELT_WIDTH) is not None

    def _is_clear(self, pos: Pos, radius: float, player_clearance: float) -> bool:
        """Return whether there's nothing in the way of placing something with `radius` at `pos`."""
        universe = self.universe
        star = universe.star
        if star is not None and pos.distance_to(star) < star.radius * 1.2 + radius:
            return False
        if any(pos.distance_to(planet) < planet.radius + radius + 200 for planet in universe.planets):
            return False
        if any(pos.distance_to(player) < radius + player_clearance for player in universe.player_ships):
            return False
        if any(pos.distance_to(ship) < radius + ship.radius + SHIP_CLEARANCE for ship in universe.ai_ships):
            return False
        return not any(
            pos.distance_to(other) < radius + other.radius + 700
            for other in self.phenomena
            if not isinstance(other, Nebula)
        )

    def _find_place(
        self, observer: Ship, min_distance: float, max_distance: float, radius: float, *, follow: float = 0.6
    ) -> PosVel | None:
        """Find a free place ahead of `observer`, but not in view of any player.

        `follow` is how much the place moves like the observer (1) instead of like a planet (0).
        Slow encounters are more interesting than something zipping past at 500 u/s.
        """
        star = self.universe.star
        heading = -self._orbital_velocity(observer, Vec2(0, 0))
        for _ in range(8):
            angle = random.uniform(0, 360)
            if heading.length() > 80:  # noqa: PLR2004
                angle = heading.as_polar()[1] + random.gauss(0, 50)
            offset = _polar(random.uniform(min_distance, max_distance) + radius, angle)
            place_follow = follow
            if star is not None:
                delta = observer.pos_relative_to(star) + offset
                belt = self._belt_near(delta.length(), 2500)
                if belt is not None and delta != Vec2(0, 0) and random.random() < 0.7:  # noqa: PLR2004
                    delta.scale_to_length(belt * random.gauss(1, BELT_WIDTH / 3))
                    offset = delta - observer.pos_relative_to(star)
                    place_follow = follow / 2
            place = PosVel(observer, offset, self._orbital_velocity(observer, offset) * (1 - place_follow))
            if self._is_clear(place, radius, min_distance):
                return place
        return None

    def _spawn_site(self, observer: Ship, min_distance: float, max_distance: float) -> bool:
        """Place a group of bodies somewhere around `observer`. Returns whether there was a place for it."""
        radius = random.uniform(450, 850)
        place = self._find_place(observer, min_distance, max_distance, radius)
        if place is None:
            return False
        room = MAX_HAZARD_BODIES - len(self._bodies())
        kind = random.random()
        if self._is_in_belt(place) or kind < 0.62:  # noqa: PLR2004
            self._spawn_asteroids(place, radius, min(room, random.randint(6, 11)))
        elif kind < 0.82:  # noqa: PLR2004
            self._spawn_derelict(place, min(room, random.randint(4, 6)))
        else:
            self._spawn_canisters(place, min(room, random.randint(4, 6)))
        return True

    def _spawn_asteroids(self, place: PosVel, spread: float, count: int) -> None:
        placed: list[Asteroid] = []
        for i in range(count):
            if i == 0 and random.random() < 0.4:  # noqa: PLR2004
                radius = random.uniform(90, 130)
            else:
                low, high = random.choices(((14, 24), (26, 48), (55, 80)), weights=(4, 5, 2))[0]
                radius = random.uniform(low, high)
            for _ in range(5):
                offset = _polar(spread * math.sqrt(random.random()), random.uniform(0, 360))
                rock = Asteroid(place, offset, _polar(random.uniform(0, 18), random.uniform(0, 360)), radius)
                if all(rock.distance_to(other) > rock.radius + other.radius + 25 for other in placed):
                    placed.append(rock)
                    self.universe.add_body(rock)
                    break

    def _spawn_derelict(self, place: PosVel, count: int) -> None:
        if count < 1:
            return
        self.universe.add_body(Derelict(place, Vec2(0, 0), Vec2(0, 0)))
        start_angle = random.uniform(0, 360)
        for i in range(count - 1):
            offset = _polar(random.uniform(170, 380), start_angle + 360 * i / count)
            self.universe.add_body(FuelCanister(place, offset, _polar(random.uniform(0, 6), random.uniform(0, 360))))

    def _spawn_canisters(self, place: PosVel, count: int) -> None:
        """Spawn a lost cargo-train, in which one explosion triggers the next one."""
        direction = _polar(1, random.uniform(0, 360))
        for i in range(count):
            offset = direction * (i - count / 2) * 170 + _polar(random.uniform(0, 50), random.uniform(0, 360))
            self.universe.add_body(FuelCanister(place, offset, _polar(random.uniform(0, 5), random.uniform(0, 360))))

    def _on_ship_spawned(self, event: ShipSpawned) -> None:
        """Make space for new ships."""
        ship = event.ship
        for body in self._bodies():
            if body.distance_to(ship) < body.radius + ship.radius + 150:
                self.universe.bodies.remove(body)
        for phenomenon in self.phenomena:
            if isinstance(phenomenon, BlackHole) and phenomenon.distance_to(ship) < BLACK_HOLE_DANGER_RADIUS + 200:
                phenomenon.vanish()

    def _housekeeping(self) -> None:
        """Remove what's far away from every player, and add something new instead."""
        observers = self._observers()
        if not observers:
            return

        def is_far_away(disk: Disk) -> bool:
            return all(
                disk.distance_to(observer) - disk.radius
                > max(DESPAWN_DISTANCE, min(1.5 * DESPAWN_DISTANCE, self._view_radii.get(id(observer), 0.0)))
                for observer in observers
            )

        gone = {id(body) for body in self._bodies() if is_far_away(body)}
        if gone:
            self.universe.bodies = [body for body in self.universe.bodies if id(body) not in gone]
        # Wormholes might be far away, as long as the other end isn't.
        self.phenomena = [
            p
            for p in self.phenomena
            if p.remaining > 0 and not (is_far_away(p) and (not isinstance(p, Wormhole) or is_far_away(p.other)))
        ]
        self._vanish_near_planets()

        bodies = self._bodies()
        for observer in observers:
            nearby = sum(body.distance_to(observer) < DESPAWN_DISTANCE for body in bodies)
            wanted = BODIES_PER_PLAYER_IN_BELT if self._is_in_belt(observer) else BODIES_PER_PLAYER
            distance = self._spawn_distance(observer)
            if (
                nearby < wanted
                and len(bodies) < MAX_HAZARD_BODIES - 8
                and self._spawn_site(observer, distance, distance * 1.4)
            ):
                bodies = self._bodies()
            if (
                len(self.nebulae) < MAX_NEBULAE
                and not any(nebula.distance_to(observer) < DESPAWN_DISTANCE * 0.8 for nebula in self.nebulae)
                and random.random() < 0.1  # noqa: PLR2004
            ):
                radius = random.uniform(1000, 1600)
                place = self._find_place(observer, distance, distance * 1.4, radius)
                if place is not None:
                    self.phenomena.append(Nebula(place, radius))

    def _vanish_near_planets(self) -> None:
        """Let wormholes and black holes collapse before they touch a planet or the star."""
        star = self.universe.star
        planets = self.universe.planets if any(not isinstance(p, Nebula) for p in self.phenomena) else []
        for phenomenon in self.phenomena:
            if star is not None and phenomenon.distance_to(star) < star.radius + phenomenon.radius + 300:
                phenomenon.vanish()
            if not isinstance(phenomenon, Nebula) and any(
                phenomenon.distance_to(planet) < planet.radius + phenomenon.radius + 300 for planet in planets
            ):
                phenomenon.vanish()
        # A mouth that leads to one that doesn't exist anymore would drop ships somewhere inside of the star.
        for wormhole in self.wormholes:
            wormhole.other.remaining = min(wormhole.other.remaining, wormhole.remaining)

    # Rare events

    def _say(self, text: str, color: Color, *, big: bool = False) -> None:
        self.universe.events.emit(Message(text, color, 5.0, big))

    def _start_next_event(self) -> bool:
        """Start something rare. Every kind happens once before any of them repeats."""
        if not self._upcoming_events:
            self._upcoming_events = [self.start_comet, self.start_wormholes, self.start_black_hole, self.start_flare]
            random.shuffle(self._upcoming_events)
        return self._upcoming_events.pop()()

    def start_comet(self) -> bool:
        """Send a comet past a random player. Returns whether that worked."""
        observers = self._observers()
        if not observers:
            return False
        observer = random.choice(observers)
        distance = self._spawn_distance(observer)
        place = self._find_place(observer, distance, distance * 1.2, 100, follow=1)
        if place is None or len(self._bodies()) >= MAX_HAZARD_BODIES:
            return False
        delta = observer.pos_relative_to(place)
        # Miss the player by a bit
        sideways = delta.normalize().rotate(random.choice((-90, 90))) * random.uniform(500, 1000)
        self.universe.add_body(Comet(place, Vec2(0, 0), (delta + sideways).normalize() * COMET_SPEED))
        self._say("A comet is approaching", COMET_COLOR)
        return True

    def start_black_hole(self) -> bool:
        """Open a black hole near a random player. Returns whether that worked."""
        observers = self._observers()
        if not observers or self.black_holes:
            return False
        observer = random.choice(observers)
        distance = self._spawn_distance(observer)
        place = self._find_place(observer, distance, distance + 1000, BLACK_HOLE_DANGER_RADIUS)
        if place is None:
            return False
        self.phenomena.append(BlackHole(place))
        self._say("GRAVITATIONAL ANOMALY: Stay out of the black hole's red ring", Color(255, 150, 70))
        return True

    def start_wormholes(self) -> bool:
        """Open a wormhole ahead of a random player that leads somewhere interesting. Returns whether that worked."""
        observers = self._observers()
        if not observers or self.wormholes:
            return False
        observer = random.choice(observers)
        distance = self._spawn_distance(observer)
        entrance = self._find_place(observer, distance, distance + 800, WORMHOLE_RADIUS, follow=0.8)
        # Ideally, it's a shortcut to an unsuspecting enemy.
        enemies = [
            enemy
            for enemy in self.universe.ai_ships
            if enemy.is_hostile_to(observer) and enemy.distance_to(observer) > 5000  # noqa: PLR2004
        ]
        exit_ = None
        if enemies and random.random() < 0.6:  # noqa: PLR2004
            exit_ = self._find_place(random.choice(enemies), 1200, 2000, WORMHOLE_RADIUS, follow=0.8)
        if exit_ is None:
            exit_ = self._find_place(observer, distance + 3000, distance + 6000, WORMHOLE_RADIUS, follow=0.8)
        if entrance is None or exit_ is None or entrance.distance_to(exit_) < 2000:  # noqa: PLR2004
            return False
        self.phenomena += Wormhole.pair(entrance, exit_)
        self._say("A wormhole has opened nearby", WORMHOLE_COLOR)
        return True

    def start_flare(self) -> bool:
        """Let the star erupt towards a random player. Returns whether that worked."""
        star = self.universe.star
        if star is None or self.flare is not None:
            return False
        for observer in random.sample(self._observers(), len(self._observers())):
            flare = SolarFlare(star, observer.pos_relative_to(star).as_polar()[1])
            if observer.distance_to(star) < flare.reach * 0.85:
                self.flare = flare
                self._say("SOLAR FLARE! Hide behind a planet or get out of its way", FLARE_COLOR, big=True)
                return True
        return False

    # Effects on ships and projectiles

    def _on_shot_fired(self, event: ShotFired) -> None:
        if self.phenomena:
            self._last_shots[event.ship] = self.universe.time

    def _is_hidden(self, ship: Ship, ships: Iterable[Ship], nebulae: Iterable[Nebula]) -> bool:
        """Return whether AIs shouldn't notice `ship`."""
        if not any(nebula.contains(ship) for nebula in nebulae):
            return False
        if self.universe.time - self._last_shots.get(ship, -math.inf) < NEBULA_REVEAL_SECONDS:
            return False
        return not any(
            other.is_hostile_to(ship)
            and other.health > 0
            and other.distance_squared_to(ship) < NEBULA_REVEAL_DISTANCE**2
            for other in ships
        )

    def _hide_ships(self) -> None:
        """Hide ships in nebulae, and unhide the ones that aren't anymore.

        Never touches `targetable` if somebody else set it to False. That's what `_HIDDEN` is for.
        """
        nebulae = self.nebulae
        ships = self.universe.ships if nebulae else []
        hidden = [ship for ship in ships if self._is_hidden(ship, ships, nebulae)]
        hidden_ids = set(map(id, hidden))
        for ship in self._hidden_ships:
            if id(ship) not in hidden_ids:
                ship.status_effects.pop("Hidden", None)
                if ship.targetable is _HIDDEN:
                    ship.targetable = True
        for ship in hidden:
            ship.status_effects["Hidden"] = 0.5
            if ship.targetable:
                ship.targetable = _HIDDEN
        self._hidden_ships = hidden

    def _plan_evasions(self) -> None:  # noqa: C901
        """Decide which AI-ships have to dodge something, because their own AI doesn't know about hazards."""
        self._evasions = []
        bodies = self._bodies()
        holes = self.black_holes
        for ship in self.universe.ai_ships:
            soonest = EVASION_HORIZON
            direction: Vec2 | None = None
            for body in bodies:
                delta = body.pos_relative_to(ship)
                if delta.length_squared() > 2500**2:
                    continue
                vel = body.vel_relative_to(ship)
                speed_squared = vel.length_squared()
                if speed_squared < 60**2:
                    continue
                time = -delta.dot(vel) / speed_squared
                # When far apart, time is when the centers are closest. They touch earlier than that.
                if not 0 < time < soonest:
                    continue
                miss = delta + vel * time
                if miss.length() < body.radius + ship.radius + EVASION_MARGIN:
                    soonest = time
                    sideways = Vec2(-vel.y, vel.x)
                    direction = -sideways if sideways.dot(miss) > 0 else sideways
            for hole in holes:
                delta = hole.pos_relative_to(ship)
                if delta.length_squared() > (BLACK_HOLE_DANGER_RADIUS * 3) ** 2:
                    continue
                vel = hole.vel_relative_to(ship)
                time = max(0.0, min(4.0, -delta.dot(vel) / max(1.0, vel.length_squared())))
                if (delta + vel * time).length() < BLACK_HOLE_DANGER_RADIUS * 1.5:
                    # Run away, and turn a head-on fall into a flyby
                    sideways = Vec2(-delta.y, delta.x)
                    direction = -delta + (-sideways if sideways.dot(vel) > 0 else sideways)
            if direction is not None and direction != Vec2(0, 0):
                self._evasions.append((ship, direction.normalize()))

    def _affect_ships_and_bodies(self, dt: float) -> None:
        """Apply black holes and wormholes to everything that isn't a projectile."""
        universe = self.universe
        wormholes = self.wormholes
        # Ships that cling to another one (see `pirates.Boarder.host`) go wherever that one goes. Without this, they'd
        # try to keep up with somebody who's suddenly thousands of units away.
        hosts = [(ship, getattr(ship, "host", None)) for ship in universe.ships]
        riders = {id(ship): (ship, host) for ship, host in hosts if host is not None}
        for disk in [*universe.ships, *self._bodies()] if wormholes else []:
            if id(disk) in riders:
                continue
            before = PosVel(disk, Vec2(0, 0), Vec2(0, 0))
            if any(wormhole.teleport_if_inside(disk) for wormhole in wormholes):
                for wormhole in wormholes:
                    universe.create_particle_cloud(wormhole, 12, WORMHOLE_COLOR, 200)
                for rider, host in riders.values():
                    if host is disk:
                        rider._shift(disk.pos_relative_to(before))  # noqa: SLF001
                        rider._add_vel(disk.vel_relative_to(before))  # noqa: SLF001
        for hole in self.black_holes:
            for ship in universe.ships:
                ship._add_vel(hole.acceleration_of(ship) * dt)  # noqa: SLF001
                if hole.swallows(ship) and ship.health > 0 and id(ship) not in riders:
                    self._chew_up(hole, ship)
            swallowed = set()
            for body in self._bodies():
                body._add_vel(hole.acceleration_of(body) * dt)  # noqa: SLF001
                if hole.swallows(body):
                    swallowed.add(id(body))
                    universe.create_particle_cloud(hole, 10, body.color, 200)
            if swallowed:
                universe.bodies = [body for body in universe.bodies if id(body) not in swallowed]

    def _chew_up(self, hole: BlackHole, ship: Ship) -> None:
        """Damage a ship that fell into a black hole. If it survives, it gets thrown out."""
        ship.suffer_damage(BLACK_HOLE_DAMAGE)
        self.universe.create_particle_cloud(hole, 25, ship.color, 300)
        direction = _polar(1, random.uniform(0, 360))
        ship._shift(hole.pos_relative_to(ship) + direction * BLACK_HOLE_DANGER_RADIUS)  # noqa: SLF001
        ship._add_vel(hole.vel_relative_to(ship) + direction * 700)  # noqa: SLF001

    def _affect_projectiles(self, dt: float) -> None:
        """Let projectiles fly through wormholes and get bent by black holes."""
        holes = self.black_holes
        wormholes = self.wormholes
        if not holes and not wormholes:
            return
        projectiles: list[Bullet] = [*self.universe._orphaned_projectiles]  # noqa: SLF001
        for ship in self.universe.ships:
            projectiles += ship.projectiles
        for projectile in projectiles:
            for wormhole in wormholes:
                if wormhole.teleport_if_inside(projectile):
                    if isinstance(projectile, SwarmRocket):
                        projectile.trail.clear()  # It would be drawn across the whole screen
                    break
            for hole in holes:
                projectile._add_vel(hole.acceleration_of(projectile) * dt)  # noqa: SLF001
                if hole.swallows(projectile):
                    projectile.lifetime = 0

    # System

    def step(self, dt: float) -> None:
        """Move and apply all hazards."""
        universe = self.universe
        for phenomenon in self.phenomena:
            phenomenon.step_in(universe, dt)

        self._housekeeping_timer -= dt
        if self._housekeeping_timer <= 0:
            self._housekeeping_timer = HOUSEKEEPING_INTERVAL
            self._housekeeping()

        self._event_timer -= dt
        if self._event_timer <= 0:
            started = self._start_next_event()
            self._event_timer = random.uniform(*EVENT_GAP_SECONDS) if started else 2.0

        if self.flare is not None:
            self.flare.step(universe, dt)
            if self.flare.is_over:
                self.flare = None

        self._evasion_timer -= dt
        if self._evasion_timer <= 0:
            self._evasion_timer = EVASION_INTERVAL
            self._plan_evasions()
            self._hide_ships()
        for ship, direction in self._evasions:
            if ship.health > 0:
                ship.apply_force(direction * ship.THRUST * EVASION_THRUST, dt)

        self._affect_ships_and_bodies(dt)
        # Projectiles are many, and precision isn't needed.
        self._projectile_dt += dt
        if self._projectile_dt >= 0.015:  # noqa: PLR2004
            self._affect_projectiles(self._projectile_dt)
            self._projectile_dt = 0.0

    def draw_background(self, camera: Camera, *, minimap: bool) -> None:
        """Draw everything behind the ships."""
        self._draw_belts(camera, minimap=minimap)
        if minimap:
            return
        self._view_radii[id(camera._tracking)] = _view_radius(camera)  # noqa: SLF001
        for phenomenon in self.phenomena:
            phenomenon.draw_background(camera)
        for body in self.universe.bodies:
            if isinstance(body, Comet):
                body.draw_tail(camera)
        for ship, direction in self._evasions:
            # Side-thrusters
            backwards = -direction
            sideways = Vec2(-backwards.y, backwards.x) * 0.5
            points = [backwards + sideways, backwards - sideways, backwards * random.uniform(1.8, 2.6)]
            camera.draw_polygon(Color("orange"), [Pos(ship, point * ship.radius) for point in points])

    def _draw_belts(self, camera: Camera, *, minimap: bool) -> None:
        """Draw where the asteroid belts are."""
        star = self.universe.star
        if star is None:
            return
        for belt in BELT_RADII:
            radius = belt * star.radius
            for width in (0,) if minimap else (-1, 0, 1):
                camera.draw_ring(Color(58, 46, 34), star, radius * (1 + width * BELT_WIDTH / 2))

    def draw(self, camera: Camera, *, minimap: bool) -> None:
        """Draw everything in front of the ships."""
        if minimap:
            for phenomenon in self.phenomena:
                phenomenon.draw_minimap(camera)
        else:
            for hole in self.black_holes:
                hole.draw_front(camera)
        if self.flare is not None:
            self.flare.draw(camera, self.universe.planets, minimap=minimap)

    def draw_hud(self, camera: Camera, player: PlayerShip) -> None:
        """Tell the player whether the solar flare is going to hit them."""
        flare = self.flare
        if flare is None:
            return
        seconds = flare.seconds_until(player)
        if seconds < 0 or not flare.is_in_path(player):
            return
        if flare.cover_of(player, flare_covers(self.universe)) is not None:
            text, color = f"IN COVER ({seconds:.0f}s)", Color(120, 220, 140)
        else:
            text, color = f"SOLAR FLARE HITS IN {seconds:.0f}s - TAKE COVER", Color(255, 110, 60)
        if self._hud_font is None:
            self._hud_font = pygame.font.Font(None, 34)
        surface = _surface(camera)
        width, height = surface.get_size()
        rendered = self._hud_font.render(text, antialias=True, color=color)
        surface.blit(rendered, rendered.get_rect(center=(width / 2, height * 0.8)))
