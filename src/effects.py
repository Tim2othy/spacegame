"""Eye candy: starfield, explosions, shockwaves, engine-trails, …

Everything here is purely cosmetic, except for slow-motion (`universe.time_scale`) when a boss dies.

Nearly all effects are records that never change after having been created: Their look is a function
of their age, so they only cost something while they're being drawn. Their positions and velocities are stored
relative to `universe.origin`, i.e. the star. As they inherit the velocity of whatever created them,
that's just bookkeeping, not an absolute frame of reference.
"""

from __future__ import annotations

import math
import random
from collections import deque
from itertools import chain
from typing import TYPE_CHECKING, NamedTuple
from weakref import WeakKeyDictionary

import pygame
from pygame import Color
from pygame.math import Vector2 as Vec2

from camera import glows
from events import (
    BodyDestroyed,
    Boosted,
    Explosion,
    PickupCollected,
    ProjectileHit,
    ShipBounced,
    ShipDestroyed,
    ShipSpawned,
    ShotFired,
)
from physics import FUEL_USAGE, Disk, PosVel, RotationState, ThrustState
from profiler import global_profiler
from projectiles import Bullet, Flare, Rocket
from ship import Faction, PlayerShip, Ship
from systems import System

if TYPE_CHECKING:
    from collections.abc import Iterable

    from camera import Camera
    from universe import Planet, Star, Universe

type Rgb = tuple[int, int, int]

# Limits, so that huge battles stay fast
MAX_PUFFS = 500
MAX_TRAIL_PUFFS = 900
MAX_SPARKS = 400
MAX_CHUNKS = 100
MAX_RINGS = 40
MAX_FLASHES = 60

STAGES = 16  # Every glow's color is one of this many steps from birth to death
WHITE = (255, 255, 255)
FIRE = [(230, 200, 140), (235, 175, 80), (225, 115, 35), (170, 55, 15), (70, 20, 12), (0, 0, 0)]
FLASH = [(240, 235, 225), (225, 200, 160), (140, 100, 60), (0, 0, 0)]
EMBERS = [(255, 170, 60), (200, 70, 20), (70, 25, 15), (0, 0, 0)]
SHIELD_COLOR = (90, 190, 255)
PLASMA_COLORS = {
    Faction.PLAYER: (255, 170, 70),
    Faction.NAVY: (70, 150, 255),
    Faction.RAIDER: (255, 75, 40),
    Faction.PIRATE: (200, 70, 255),
}

# Engine-trails
TRAIL_STEPS = 4  # Emit a puff every this many steps
TRAIL_LIFE = 0.55
ROCKET_TRAIL_LIFE = 0.4
EXHAUST_SPEED = 260.0

SHIELD_FLARE_SECONDS = 0.45
SHIELD_RADIUS = 2.3  # relative to the ship's radius
BURNING_HEALTH = 0.4  # Ships with less than this (relative) health burn

# Boss deaths
WRECK_SECONDS = 1.8
WRECK_STAGE_SECONDS = 0.14
FREEZE_SECONDS = 0.1
FREEZE_FACTOR = 0.1
SLOW_SECONDS = 0.7
SLOW_FACTOR = 0.4
SLOW_RAMP_SECONDS = 0.6
SLOW_MOTION_RANGE = 6000.0

# Screen shake
SHAKE_REACH = 900.0

# Background. Every layer consists of a repeating tile full of stars.
# (depth, size of a tile in units, number of stars per tile, brightness). At large depths, a layer barely moves or scales
STAR_LAYERS = [(40.0, 40000.0, 100, 0.45), (16.0, 16000.0, 55, 0.7), (6.0, 8000.0, 20, 1.0)]
STAR_TINTS = [(255, 255, 255), (190, 210, 255), (255, 225, 180), (255, 190, 170), (170, 200, 255)]
STAR_TILE_PIXELS = 800  # If a tile is smaller on screen than that, it shows fewer stars
DUST_DEPTH = 0.8
DUST_TILE = 4500.0
DUST_PER_TILE = 16
NEBULA_WIDTH, NEBULA_HEIGHT = 2048, 1200
NEBULA_SHRINK = 4  # It is generated at a lower resolution
NEBULA_SCALE = 0.012
NEBULA_COLORS = [(20, 9, 38), (8, 17, 40), (32, 8, 26), (5, 25, 28)]
MAX_NEBULA_SECONDS = 0.003  # The nebula gets disabled on computers that take longer than that to draw it


def _mix(a: Rgb, b: Rgb, amount: float) -> Rgb:
    """Interpolate from `a` to `b`."""
    return (
        int(a[0] + (b[0] - a[0]) * amount),
        int(a[1] + (b[1] - a[1]) * amount),
        int(a[2] + (b[2] - a[2]) * amount),
    )


def _rgb(color: Color) -> Rgb:
    return (color.r, color.g, color.b)


class Ramp:
    """The colors that a glow goes through during its life."""

    def __init__(self, colors: list[Rgb]) -> None:
        """Interpolate between `colors`."""
        self.keys: list[int] = []
        for stage in range(STAGES):
            position = stage / STAGES * (len(colors) - 1)
            ix = int(position)
            a, b = colors[ix], colors[ix + 1]
            self.keys.append(glows.color_key([a[i] + (b[i] - a[i]) * (position - ix) for i in range(3)]))

    @staticmethod
    def fading(color: Rgb, *, hot: float = 0.0) -> Ramp:
        """Fade from `color` to black. If `hot` > 0, it starts out closer to white."""
        return Ramp([_mix(color, WHITE, hot), color, _mix(color, (0, 0, 0), 0.6), (0, 0, 0)])


FIRE_RAMP = Ramp(FIRE)
FLASH_RAMP = Ramp(FLASH)
EMBER_RAMP = Ramp(EMBERS)
TRAIL_RAMPS = {faction: Ramp.fading(color, hot=0.5) for faction, color in PLASMA_COLORS.items()}
ROCKET_RAMP = Ramp([(255, 200, 120), (190, 90, 40), (60, 45, 45), (0, 0, 0)])


class Puff(NamedTuple):
    """A glowing blob that changes its size and color."""

    born: float
    life: float
    x: float
    y: float
    vx: float
    """The velocity it inherits forever. (There's no air in space.)"""
    vy: float
    spread_x: float
    """How far it eventually moves on its own."""
    spread_y: float
    start_radius: float
    end_radius: float
    ramp: Ramp


class Spark(NamedTuple):
    """A quick, bright line."""

    born: float
    life: float
    x: float
    y: float
    vx: float
    vy: float
    own_vx: float
    """The part of its velocity that it doesn't inherit, i.e. the direction of the line."""
    own_vy: float
    color: Rgb


class Chunk(NamedTuple):
    """A tumbling piece of debris."""

    born: float
    life: float
    x: float
    y: float
    vx: float
    vy: float
    spin: float
    corners: list[Vec2]
    color: Rgb


class Ring(NamedTuple):
    """An expanding shockwave."""

    born: float
    life: float
    x: float
    y: float
    vx: float
    vy: float
    start_radius: float
    end_radius: float
    width: float
    color: Rgb


class Shake(NamedTuple):
    """Something that shakes nearby cameras."""

    number: int
    x: float
    y: float
    strength: float
    reach: float
    ship: Ship | None
    """If set, this only shakes the camera following that ship."""


class Wreck:
    """A boss that is currently blowing up. It keeps drifting, but isn't part of the universe anymore."""

    def __init__(self, ship: Ship, born: float) -> None:
        """Start to blow up `ship`."""
        self.ship = ship
        self.born = born
        self.next_stage = born


class ShipState:
    """What a ship was like during the previous step."""

    __slots__ = ("boost_cooldown", "flare_color", "flare_time", "health", "hit_angle", "last_muzzle_flash", "shield")

    def __init__(self, ship: Ship) -> None:
        """Remember `ship`'s current state."""
        self.shield: float = ship.shield
        self.health: float = ship.health
        self.boost_cooldown: float = ship.boost_cooldown_timer
        self.flare_time: float = -math.inf
        self.hit_angle: float | None = None
        self.last_muzzle_flash: float = -math.inf


class CameraState:
    """What a camera has seen so far."""

    def __init__(self, last_shake: int) -> None:
        """Create a new state that ignores everything that shook the universe before."""
        self.last_shake = last_shake
        self.x: float = 0.0
        self.y: float = 0.0
        self.reach: float = 0.0


class Backdrop:
    """The (deterministic) nebula and stars. Shared between all universes."""

    def __init__(self) -> None:
        """Generate the sky."""
        rng = random.Random(42)
        self.star_layers = [
            (depth, tile, self._generate_stars(rng, number, brightness))
            for depth, tile, number, brightness in STAR_LAYERS
        ]
        self.dust = [(rng.random(), rng.random()) for _ in range(DUST_PER_TILE)]
        self.nebula: pygame.Surface | None = self._generate_nebula(rng)
        self._star_sprites: dict[tuple[int, int, bool], pygame.Surface] = {}
        self.nebula_seconds = 0.0

    @staticmethod
    def _generate_stars(
        rng: random.Random, number: int, brightness: float
    ) -> list[tuple[pygame.Surface, float, float]]:
        """Return sprites and their position inside of a tile, from the brightest to the darkest one."""
        stars = []
        for _ in range(number):
            magnitude = brightness * rng.uniform(0.25, 1.0) ** 1.5
            tint = rng.choice(STAR_TINTS)
            color = _mix((0, 0, 0), tint, magnitude)
            if magnitude > 0.6:  # noqa: PLR2004
                sprite = pygame.Surface((11, 11))
                pygame.draw.line(sprite, _mix((0, 0, 0), color, 0.3), (2, 5), (8, 5))
                pygame.draw.line(sprite, _mix((0, 0, 0), color, 0.3), (5, 2), (5, 8))
                glow = glows.get(glows.color_key(color, 0.45), 5)
                sprite.blit(
                    glow, (5 - glow.get_width() // 2, 5 - glow.get_height() // 2), special_flags=pygame.BLEND_RGB_ADD
                )
                sprite.fill(color, (5, 5, 2, 2))
            else:
                size = 2 if magnitude > 0.35 else 1  # noqa: PLR2004
                sprite = pygame.Surface((size, size))
                sprite.fill(color)
            stars.append((magnitude, sprite, rng.random(), rng.random()))
        stars.sort(key=lambda star: -star[0])
        return [star[1:] for star in stars]

    @staticmethod
    def _generate_nebula(rng: random.Random) -> pygame.Surface:
        """Create a seamlessly repeating image of subtly colored clouds."""
        width, height = NEBULA_WIDTH // NEBULA_SHRINK, NEBULA_HEIGHT // NEBULA_SHRINK
        surface = pygame.Surface((width, height))
        for _ in range(11):
            center_x, center_y = rng.uniform(0, width), rng.uniform(0, height)
            color = rng.choice(NEBULA_COLORS)
            angle = rng.uniform(0, 360)
            for _ in range(9):
                # Elongated clouds, consisting of blobs
                offset = Vec2(rng.gauss(0, 65), rng.gauss(0, 20)).rotate(angle)
                diameter = rng.randint(50, 160)
                blob = pygame.transform.smoothscale(glows.get(0xFFF, 64), (diameter, diameter))
                blob.fill(_mix((0, 0, 0), color, rng.uniform(0.25, 1.0)), special_flags=pygame.BLEND_RGB_MULT)
                x = (center_x + offset.x) % width - diameter / 2
                y = (center_y + offset.y) % height - diameter / 2
                for shift_x in (-width, 0, width):
                    for shift_y in (-height, 0, height):
                        surface.blit(blob, (x + shift_x, y + shift_y), special_flags=pygame.BLEND_RGB_ADD)
        return pygame.transform.smoothscale(surface, (NEBULA_WIDTH, NEBULA_HEIGHT))


class EffectSystem(System):
    """Eye candy: starfield, explosions, shockwaves, engine-trails, …"""

    _backdrop: Backdrop | None = None

    def __init__(self, universe: Universe) -> None:
        """React to whatever happens in `universe`."""
        super().__init__(universe)
        # Don't use the global rng, so that eye candy doesn't influence the simulation.
        self._rng = random.Random(7)

        self._puffs: list[Puff] = []
        self._trail: deque[Puff] = deque(maxlen=MAX_TRAIL_PUFFS)
        self._flashes: list[Puff] = []
        """Muzzle flashes."""
        self._sparks: list[Spark] = []
        self._chunks: list[Chunk] = []
        self._rings: list[Ring] = []
        self._wrecks: list[Wreck] = []

        self._states: dict[int, ShipState] = {}
        self._steps = 0
        self._shakes: deque[Shake] = deque(maxlen=64)
        self._shake_number = 0
        self._cameras: WeakKeyDictionary[Camera, CameraState] = WeakKeyDictionary()
        self._craters: WeakKeyDictionary[Disk, list[tuple[Vec2, float]]] = WeakKeyDictionary()
        self._ramps: dict[Rgb, Ramp] = {}

        # Slow-motion
        self._slow_seconds: float | None = None
        """Real seconds since the start of the current slow-motion."""
        self._normal_time_scale = 1.0
        self._written_time_scale: float | None = None

        events = universe.events
        events.subscribe(Explosion, self.on_explosion)
        events.subscribe(ShipDestroyed, self.on_ship_destroyed)
        events.subscribe(ShipSpawned, self.on_ship_spawned)
        events.subscribe(ShipBounced, self.on_ship_bounced)
        events.subscribe(BodyDestroyed, self.on_body_destroyed)
        events.subscribe(ProjectileHit, self.on_projectile_hit)
        events.subscribe(ShotFired, self.on_shot_fired)
        events.subscribe(Boosted, self.on_boosted)
        events.subscribe(PickupCollected, self.on_pickup_collected)

    # ---- Helpers ----

    def _place(self, obj: PosVel) -> tuple[float, float, float, float]:
        """Return the position and velocity of `obj` relative to the origin, as (x, y, vx, vy)."""
        origin = self.universe.origin
        pos, vel = obj.pos_relative_to(origin), obj.vel_relative_to(origin)
        return pos.x, pos.y, vel.x, vel.y

    def _is_watched(self, x: float, y: float, margin: float = 0.0) -> bool:
        """Return whether some camera is close enough that effects at this position are worth it."""
        return any(
            abs(x - state.x) < state.reach + margin and abs(y - state.y) < state.reach + margin
            for state in self._cameras.values()
        )

    def _ramp(self, color: Rgb) -> Ramp:
        """Return a cached ramp that starts out hot and then fades from `color` to black."""
        # Round, in case somebody continuously changes their color
        color = (color[0] & 0xF0, color[1] & 0xF0, color[2] & 0xF0)
        ramp = self._ramps.get(color)
        if ramp is None:
            ramp = self._ramps[color] = Ramp.fading(color, hot=0.6)
        return ramp

    def _shake(self, x: float, y: float, strength: float, reach: float, ship: Ship | None = None) -> None:
        self._shake_number += 1
        self._shakes.append(Shake(self._shake_number, x, y, strength, reach, ship))

    def _state(self, ship: Ship) -> ShipState:
        state = self._states.get(id(ship))
        if state is None:
            state = self._states[id(ship)] = ShipState(ship)
        return state

    def _direction(self) -> tuple[float, float]:
        angle = self._rng.uniform(0, math.tau)
        return math.cos(angle), math.sin(angle)

    # ---- Creating effects ----

    def add_ring(self, source: PosVel, start: float, end: float, life: float, color: Rgb, width: float = 5.0) -> None:
        """Add a shockwave growing from radius `start` to `end`."""
        self._rings.append(Ring(self.universe.time, life, *self._place(source), start, end, width, color))

    def add_sparks(
        self, source: PosVel, offset: Vec2, n: int, speed: float, color: Rgb, direction: Vec2 | None = None
    ) -> None:
        """Add `n` sparks flying away from `offset`, relative to `source`. Optionally only towards `direction`."""
        rng = self._rng
        x, y, vx, vy = self._place(source)
        for _ in range(min(n, MAX_SPARKS - len(self._sparks))):
            if direction is None:
                dx, dy = self._direction()
            else:
                spread = direction.rotate(rng.gauss(0, 35))
                dx, dy = spread.x, spread.y
            own_speed = speed * rng.uniform(0.25, 1.0)
            own_vx, own_vy = dx * own_speed, dy * own_speed
            life = rng.uniform(0.15, 0.5)
            self._sparks.append(
                Spark(self.universe.time, life, x + offset.x, y + offset.y, vx, vy, own_vx, own_vy, color)
            )

    def add_debris(self, source: Disk, n: int, speed: float, color: Rgb) -> None:
        """Break `source` into `n` tumbling chunks."""
        rng = self._rng
        x, y, vx, vy = self._place(source)
        for _ in range(min(n, MAX_CHUNKS - len(self._chunks))):
            dx, dy = self._direction()
            distance = source.radius * rng.uniform(0.1, 0.8)
            own_speed = speed * rng.uniform(0.2, 1.0)
            size = source.radius * rng.uniform(0.2, 0.55)
            corners = [
                Vec2(size * rng.uniform(0.5, 1.2), 0).rotate(angle + rng.uniform(-25, 25))
                for angle in (0, 90, 180, 270)
            ]
            self._chunks.append(
                Chunk(
                    self.universe.time,
                    rng.uniform(1.2, 3.0),
                    x + dx * distance,
                    y + dy * distance,
                    vx + dx * own_speed,
                    vy + dy * own_speed,
                    rng.uniform(-400, 400),
                    corners,
                    _mix(color, (60, 60, 65), rng.uniform(0.2, 0.7)),
                )
            )

    def add_explosion(self, source: PosVel, radius: float, color: Rgb) -> None:
        """Add a flash, a fireball, a shockwave and sparks. The shockwave shows the exact `radius`."""
        x, y, vx, vy = self._place(source)
        self._shake(x, y, min(0.8, 0.22 * (radius / 80) ** 0.6), SHAKE_REACH + 3 * radius)
        if not self._is_watched(x, y, 3 * radius):
            return
        now = self.universe.time
        rng = self._rng
        # Bigger explosions take longer, which makes them look bigger
        slowness = max(0.6, min(2.2, (radius / 80) ** 0.35))
        self.add_ring(source, radius * 0.15, radius, 0.38 * slowness, _mix(color, WHITE, 0.45), radius * 0.09)
        self._puffs.append(Puff(now, 0.16 * slowness, x, y, vx, vy, 0, 0, radius * 1.4, radius * 0.7, FLASH_RAMP))
        crowded = len(self._puffs) > MAX_PUFFS // 2
        colored = self._ramp(color)
        for i in range(4 if crowded else 11):
            dx, dy = self._direction()
            spread = radius * rng.uniform(0.15, 0.75)
            start = radius * rng.uniform(0.18, 0.3)
            end = start * rng.uniform(1.3, 2.2)
            life = slowness * rng.uniform(0.35, 0.95)
            ramp = colored if i % 3 == 0 else FIRE_RAMP
            near, far = spread * 0.35, spread * 0.65
            self._puffs.append(
                Puff(now, life, x + dx * near, y + dy * near, vx, vy, dx * far, dy * far, start, end, ramp)
            )
        self.add_sparks(source, Vec2(0, 0), 5 if crowded else 14, radius * 5, (255, 220, 150))

    # ---- Reacting to events ----

    def on_explosion(self, event: Explosion) -> None:
        """Draw an explosion."""
        source = event.source
        if isinstance(source, Ship) and source.IS_BOSS and source.health <= 0:
            return  # Bosses blow up later, see `_step_wrecks`
        self.add_explosion(source, event.radius, _rgb(event.color))

    def on_ship_destroyed(self, event: ShipDestroyed) -> None:
        """Break the ship apart. Its explosion has already been handled by `on_explosion`."""
        ship = event.ship
        self._states.pop(id(ship), None)
        x, y, _, _ = self._place(ship)
        if ship.IS_BOSS or isinstance(ship, PlayerShip):
            self._start_slow_motion(ship)
        if ship.IS_BOSS:
            ship.thrust_state = ThrustState.NONE
            ship.rotation_state = RotationState.NONE
            self._wrecks.append(Wreck(ship, self.universe.time))
        elif self._is_watched(x, y, ship.radius * 20):
            self.add_ring(ship, ship.radius, ship.radius * 15, 0.7, _mix(_rgb(ship.color), (0, 0, 0), 0.3), 2)
            self.add_debris(ship, 7 + int(ship.radius / 5), 140, _rgb(ship.color))

    def on_ship_spawned(self, event: ShipSpawned) -> None:
        """Show that a ship has just warped in."""
        ship = event.ship
        x, y, vx, vy = self._place(ship)
        if self.universe.time < 0.5 or not self._is_watched(x, y):  # noqa: PLR2004
            return
        color = PLASMA_COLORS[ship.faction]
        self.add_ring(ship, ship.radius * 7, ship.radius, 0.35, _mix(color, WHITE, 0.3), 3)
        self._puffs.append(
            Puff(self.universe.time, 0.5, x, y, vx, vy, 0, 0, ship.radius * 9, ship.radius * 2, self._ramp(color))
        )

    def on_ship_bounced(self, event: ShipBounced) -> None:
        """Let sparks fly where the ship touches whatever it bounced off of."""
        ship = event.ship
        delta = event.other.pos_relative_to(ship)
        x, y, _, _ = self._place(ship)
        if delta == Vec2(0, 0) or not self._is_watched(x, y):
            return
        normal = delta.normalize()
        # (Ships resting on a planet bounce all the time)
        n = 10 if event.damage > 0 else 1
        self.add_sparks(ship, normal * ship.radius, n, 350, (255, 210, 130), -normal)

    def on_body_destroyed(self, event: BodyDestroyed) -> None:
        """Break asteroids etc. into pieces."""
        body = event.body
        x, y, vx, vy = self._place(body)
        if not self._is_watched(x, y, body.radius * 5):
            return
        color = _rgb(body.color)
        self.add_debris(body, 6 + int(min(12, body.radius / 8)), 90 + body.radius, color)
        dust = self._ramp(_mix(color, (0, 0, 0), 0.5))
        for _ in range(5):
            dx, dy = self._direction()
            spread = body.radius * self._rng.uniform(0.5, 1.8)
            life = self._rng.uniform(0.5, 1.1)
            size = body.radius * self._rng.uniform(0.5, 0.9)
            self._puffs.append(
                Puff(self.universe.time, life, x, y, vx, vy, dx * spread, dy * spread, size, size * 2, dust)
            )

    def on_projectile_hit(self, event: ProjectileHit) -> None:
        """Let sparks fly where the ship was hit."""
        ship, projectile = event.ship, event.projectile
        x, y, vx, vy = self._place(ship)
        if not self._is_watched(x, y):
            return
        delta = projectile.pos_relative_to(ship)
        incoming = projectile.vel_relative_to(ship)
        # Fast projectiles already are inside of the ship, or even behind it. Go back to where they came from.
        outwards = -incoming if incoming != Vec2(0, 0) else delta
        if outwards == Vec2(0, 0):
            return
        outwards = outwards.normalize()
        state = self._state(ship)
        state.hit_angle = math.atan2(outwards.y, outwards.x)
        shielded = ship.shield > 0
        radius = ship.radius * (SHIELD_RADIUS * 0.93 if shielded else 1.0)
        color = SHIELD_COLOR if shielded else _mix(_rgb(projectile.color), WHITE, 0.5)
        offset = outwards * radius
        self.add_sparks(ship, offset, 7, 500, color, outwards)
        ramp = self._ramp(color)
        self._puffs.append(Puff(self.universe.time, 0.14, x + offset.x, y + offset.y, vx, vy, 0, 0, 22, 8, ramp))

    def on_shot_fired(self, event: ShotFired) -> None:
        """Add a muzzle flash."""
        ship, projectile = event.ship, event.projectile
        now = self.universe.time
        if isinstance(projectile, Flare) or len(self._flashes) >= MAX_FLASHES:
            return
        state = self._state(ship)
        if now - state.last_muzzle_flash < 0.04:  # noqa: PLR2004
            return
        x, y, _, _ = self._place(projectile)
        if not self._is_watched(x, y):
            return
        state.last_muzzle_flash = now
        _, _, vx, vy = self._place(ship)
        size = max(14.0, ship.radius * 1.6)
        ramp = self._ramp(_rgb(projectile.color))
        self._flashes.append(Puff(now, 0.06, x, y, vx, vy, 0, 0, size, size * 0.5, ramp))

    def on_boosted(self, event: Boosted) -> None:
        """Add a burst behind the boosting ship."""
        ship = event.ship
        self._state(ship).boost_cooldown = ship.boost_cooldown_timer  # Don't notice this boost again
        x, y, vx, vy = self._place(ship)
        self._shake(x, y, 0.35, 0, ship)
        if not self._is_watched(x, y):
            return
        forward = ship.get_faced_direction()
        color = PLASMA_COLORS[ship.faction]
        behind = PosVel(ship, -forward * ship.radius * 1.5, -forward * 450)
        self.add_ring(behind, ship.radius * 0.5, ship.radius * 5, 0.4, _mix(color, WHITE, 0.4), 4)
        self.add_sparks(ship, -forward * ship.radius * 1.5, 16, 900, _mix(color, WHITE, 0.5), -forward)
        ramp = self._ramp(color)
        for _ in range(12):
            spread = -forward.rotate(self._rng.gauss(0, 14)) * self._rng.uniform(30, 260)
            self._puffs.append(
                Puff(
                    self.universe.time,
                    self._rng.uniform(0.3, 0.7),
                    x - forward.x * ship.radius,
                    y - forward.y * ship.radius,
                    vx - forward.x * 300,
                    vy - forward.y * 300,
                    spread.x,
                    spread.y,
                    ship.radius * 1.8,
                    ship.radius * 0.6,
                    ramp,
                )
            )

    def on_pickup_collected(self, event: PickupCollected) -> None:
        """Let the player sparkle."""
        color = _rgb(event.color)
        self.add_ring(event.player, 60, 12, 0.35, color, 4)
        self.add_ring(event.player, 10, 90, 0.5, _mix(color, WHITE, 0.4), 3)
        self.add_sparks(event.player, Vec2(0, 0), 14, 260, color)

    # ---- Slow-motion ----

    def _start_slow_motion(self, ship: Ship) -> None:
        """Slow down time for a moment, if some player is close enough to notice why."""
        for player in self.universe.player_ships:
            if player is ship or (player.health > 0 and player.distance_to(ship) < SLOW_MOTION_RANGE):
                self._slow_seconds = 0.0
                return

    def _step_slow_motion(self, dt: float) -> None:
        """Slow `universe.time_scale` down by some factor, while respecting whatever others have set it to."""
        if self._slow_seconds is None:
            return
        universe = self.universe
        if self._written_time_scale != universe.time_scale:
            # We've just started, or somebody else changed it.
            self._normal_time_scale = universe.time_scale
        # `dt` seconds inside of the universe take longer in the real world.
        self._slow_seconds += dt / max(0.01, universe.time_scale)

        seconds = self._slow_seconds
        if seconds < FREEZE_SECONDS:
            factor = FREEZE_FACTOR
        elif seconds < FREEZE_SECONDS + SLOW_SECONDS:
            factor = SLOW_FACTOR
        else:
            progress = (seconds - FREEZE_SECONDS - SLOW_SECONDS) / SLOW_RAMP_SECONDS
            factor = min(1.0, SLOW_FACTOR + (1 - SLOW_FACTOR) * progress)
        universe.time_scale = self._written_time_scale = self._normal_time_scale * factor
        if factor == 1.0:
            self._slow_seconds = None
            self._written_time_scale = None

    # ---- Logic ----

    @global_profiler.profile_method
    def step(self, dt: float) -> None:
        """Look for things that changed, and remove effects that have ended."""
        universe = self.universe
        now = universe.time
        self._steps += 1
        phase = self._steps % TRAIL_STEPS

        for i, ship in enumerate(universe.ships):
            state = self._states.get(id(ship))
            if state is None:
                state = self._states[id(ship)] = ShipState(ship)
            health, shield = ship.health, ship.shield
            lost = state.health + state.shield - health - shield
            if lost > 0:
                if shield < state.shield:
                    self._on_shield_damaged(ship, state)
                if isinstance(ship, PlayerShip):
                    self._shake(0, 0, min(0.6, 0.12 + lost / 60), 0, ship)
            state.health, state.shield = health, shield
            if ship.boost_cooldown_timer > state.boost_cooldown + 0.5:
                self.on_boosted(Boosted(ship))
            state.boost_cooldown = ship.boost_cooldown_timer
            if i % TRAIL_STEPS == phase:
                self._emit_trails(ship)

        self._step_wrecks(dt)
        self._step_slow_motion(dt)

        trail = self._trail
        while trail and trail[0].born + TRAIL_LIFE < now:
            trail.popleft()
        if self._steps % 5 == 0:
            self._puffs = [p for p in self._puffs[-MAX_PUFFS:] if p.born + p.life > now]
            self._flashes = [p for p in self._flashes if p.born + p.life > now]
            self._sparks = [s for s in self._sparks if s.born + s.life > now]
            self._rings = [r for r in self._rings[-MAX_RINGS:] if r.born + r.life > now]
            self._chunks = [c for c in self._chunks if c.born + c.life > now]
        if self._steps % 500 == 0:
            alive = {id(ship) for ship in universe.ships}
            self._states = {key: state for key, state in self._states.items() if key in alive}

    def _on_shield_damaged(self, ship: Ship, state: ShipState) -> None:
        now = self.universe.time
        state.flare_time = now
        if ship.shield <= 0:
            # The shield just collapsed
            self.add_ring(ship, ship.radius * SHIELD_RADIUS, ship.radius * 6, 0.4, SHIELD_COLOR, 4)
            self.add_sparks(ship, Vec2(0, 0), 18, ship.radius * 45, SHIELD_COLOR)

    def _emit_trails(self, ship: Ship) -> None:
        """Emit puffs behind `ship` and its rockets."""
        x, y, vx, vy = self._place(ship)
        if not self._is_watched(x, y):
            return
        now = self.universe.time
        rng = self._rng
        radius = ship.radius
        visible = ship.targetable or isinstance(ship, PlayerShip)  # Don't reveal cloaked ships
        if visible and ship.thrust_state != ThrustState.NONE and ship.fuel > FUEL_USAGE * 2:
            sign = -1 if ship.thrust_state == ThrustState.FORWARD else 1
            forward = ship.forward
            speed = sign * EXHAUST_SPEED * rng.uniform(0.85, 1.15) * math.sqrt(radius / 10)
            sideways = rng.uniform(-18, 18)
            size = radius * (0.85 if sign < 0 else 0.5)
            self._trail.append(
                Puff(
                    now,
                    TRAIL_LIFE,
                    x + sign * forward.x * radius * 1.3,
                    y + sign * forward.y * radius * 1.3,
                    vx + forward.x * speed - forward.y * sideways,
                    vy + forward.y * speed + forward.x * sideways,
                    0,
                    0,
                    size,
                    size * 0.35,
                    TRAIL_RAMPS[ship.faction],
                )
            )
        if visible and ship.health < ship.MAX_HEALTH * BURNING_HEALTH and rng.random() < 0.4:  # noqa: PLR2004
            dx, dy = self._direction()
            self._puffs.append(
                Puff(
                    now,
                    rng.uniform(0.5, 1.0),
                    x + dx * radius * 0.6,
                    y + dy * radius * 0.6,
                    vx,
                    vy,
                    dx * radius * 3,
                    dy * radius * 3,
                    radius * 0.8,
                    radius * 1.6,
                    EMBER_RAMP,
                )
            )
        for projectile in ship.projectiles:
            if isinstance(projectile, Rocket):
                x, y, vx, vy = self._place(projectile)
                forward = projectile.forward
                self._trail.append(
                    Puff(
                        now,
                        ROCKET_TRAIL_LIFE,
                        x - forward.x * 5,
                        y - forward.y * 5,
                        vx - forward.x * 150,
                        vy - forward.y * 150,
                        0,
                        0,
                        5,
                        9,
                        ROCKET_RAMP,
                    )
                )

    def _step_wrecks(self, dt: float) -> None:
        """Slowly blow up dead bosses."""
        now = self.universe.time
        rng = self._rng
        for wreck in list(self._wrecks):
            ship = wreck.ship
            Disk.step(ship, dt)  # Only physics, no AI
            ship.forward = ship.get_faced_direction()
            progress = (now - wreck.born) / WRECK_SECONDS
            color = _rgb(ship.color)
            if progress >= 1:
                self._wrecks.remove(wreck)
                radius = ship.radius * 9
                # A real event, so that others (e.g. sounds) can react to it, too
                self.universe.events.emit(Explosion(PosVel(ship, Vec2(0, 0), Vec2(0, 0)), radius, Color(ship.color)))
                x, y, vx, vy = self._place(ship)
                self._shake(x, y, 0.7, 5000)
                self._puffs.append(Puff(now, 0.5, x, y, vx, vy, 0, 0, radius * 1.8, radius * 0.8, FLASH_RAMP))
                self.add_ring(ship, ship.radius, radius * 1.7, 1.0, _mix(color, WHITE, 0.6), radius * 0.05)
                self.add_ring(ship, ship.radius, radius * 2.6, 1.7, _mix(color, WHITE, 0.2), radius * 0.02)
                self.add_debris(ship, 24, 260, color)
                self.add_sparks(ship, Vec2(0, 0), 60, radius * 5, _mix(color, WHITE, 0.5))
            elif now >= wreck.next_stage:
                wreck.next_stage = now + WRECK_STAGE_SECONDS * (1.3 - progress)
                offset = Vec2(ship.radius * rng.uniform(0, 0.9), 0).rotate(rng.uniform(0, 360))
                radius = ship.radius * rng.uniform(1.0, 1.8 + progress)
                explosion = PosVel(ship, offset, offset)
                self.universe.events.emit(Explosion(explosion, radius, Color("orange")))
                self.add_debris(ship, 2, 200, color)

    # ---- Drawing ----

    @global_profiler.profile_method
    def draw_background(self, camera: Camera, *, minimap: bool) -> None:
        """Draw the sky, and everything that's behind ships and planets."""
        if minimap:
            return
        self._update_camera(camera)
        zoom = camera.zoom
        shift = self.universe.origin.pos_relative_to(camera)

        self._draw_sky(camera, shift)
        self._draw_halos(camera)
        self._draw_rings(camera, shift)
        self._draw_puffs(camera, shift, self._trail, min_radius=0.9 if zoom > 0.1 else 1.3)  # noqa: PLR2004

    def _update_camera(self, camera: Camera) -> None:
        """Tell `camera` what to look at, and shake it."""
        state = self._cameras.get(camera)
        if state is None:
            state = self._cameras[camera] = CameraState(self._shake_number)
        tracking = camera.tracking
        pos = tracking.pos_relative_to(self.universe.origin)
        state.x, state.y = pos.x, pos.y
        # Leave a generous margin, because the camera might zoom out soon
        state.reach = 0.9 * max(camera.size) / camera.zoom + 500

        camera.subjects = [ship for ship in self.universe.ai_ships if ship.targetable]
        camera.subjects += [wreck.ship for wreck in self._wrecks]
        enemy = tracking.closest_enemy if isinstance(tracking, PlayerShip) else None
        camera.target = enemy if enemy is not None and enemy.health > 0 and enemy.targetable else None

        for shake in self._shakes:
            if shake.number <= state.last_shake:
                continue
            if shake.ship is None:
                distance = math.hypot(shake.x - state.x, shake.y - state.y)
                camera.add_trauma(shake.strength / (1 + (distance / shake.reach) ** 2) ** 2)
            elif shake.ship is tracking:
                camera.add_trauma(shake.strength)
        state.last_shake = self._shake_number

    def _draw_sky(self, camera: Camera, shift: Vec2) -> None:
        """Draw the nebula, stars, and dust, with a parallax-effect.

        The sky doesn't belong to an absolute frame of reference, but to the star's.

        Zooming in is like flying the camera closer to the plane that the game takes place in, at height 1/zoom. So
        something `depth` below that plane has the scale 1 / (1/zoom + depth). At high depths, that's nearly constant.
        """
        surface = camera._surface  # noqa: SLF001
        if EffectSystem._backdrop is None:
            EffectSystem._backdrop = Backdrop()
        backdrop = EffectSystem._backdrop
        zoom = camera.zoom
        half = camera.size / 2
        width, height = surface.get_size()
        # The point that the camera looks at, relative to the star
        look_at = half / zoom - shift

        self._draw_nebula(surface, backdrop, look_at)

        blits: list[tuple[pygame.Surface, tuple[float, float]]] = []
        for depth, tile, stars in backdrop.star_layers:
            scale = 1 / (1 / zoom + depth)
            size = tile * scale
            visible = stars[: int(len(stars) * min(1.0, (size / STAR_TILE_PIXELS) ** 2))]
            for x in _tile_starts(half.x - look_at.x * scale, size, width):
                for y in _tile_starts(half.y - look_at.y * scale, size, height):
                    blits += [(sprite, (x + fx * size, y + fy * size)) for sprite, fx, fy in visible]
        surface.fblits(blits, pygame.BLEND_RGB_ADD)

        # Dust, which is streaky because of motion blur
        scale = 1 / (1 / zoom + DUST_DEPTH)
        velocity = camera.tracking.vel_relative_to(self.universe.origin)
        self._draw_dust(surface, backdrop, half - look_at * scale, DUST_TILE * scale, velocity * scale * 0.03)

    @staticmethod
    def _draw_nebula(surface: pygame.Surface, backdrop: Backdrop, look_at: Vec2) -> None:
        if backdrop.nebula is None:
            return
        start = pygame.time.get_ticks()
        left = int(-(look_at.x * NEBULA_SCALE) % NEBULA_WIDTH) - NEBULA_WIDTH
        top = int(-(look_at.y * NEBULA_SCALE) % NEBULA_HEIGHT) - NEBULA_HEIGHT
        tiles = [
            (backdrop.nebula, (x, y))
            for x in range(left, surface.get_width(), NEBULA_WIDTH)
            for y in range(top, surface.get_height(), NEBULA_HEIGHT)
        ]
        surface.fblits(tiles, pygame.BLEND_RGB_ADD)
        seconds = (pygame.time.get_ticks() - start) / 1000
        backdrop.nebula_seconds += (seconds - backdrop.nebula_seconds) * 0.02
        if backdrop.nebula_seconds > MAX_NEBULA_SECONDS:
            backdrop.nebula = None

    @staticmethod
    def _draw_dust(surface: pygame.Surface, backdrop: Backdrop, offset: Vec2, size: float, streak: Vec2) -> None:
        width, height = surface.get_size()
        specks = backdrop.dust[: int(DUST_PER_TILE * min(1.0, (size / STAR_TILE_PIXELS) ** 2))]
        for tile_x in _tile_starts(offset.x, size, width):
            for tile_y in _tile_starts(offset.y, size, height):
                for fx, fy in specks:
                    x, y = tile_x + fx * size, tile_y + fy * size
                    if 0 < x < width and 0 < y < height:
                        pygame.draw.line(surface, (62, 68, 88), (x, y), (x + streak.x, y + streak.y))

    def _draw_halos(self, camera: Camera) -> None:
        """Draw the star's corona, and the planets' atmospheres."""
        zoom = camera.zoom
        star = self.universe.star
        for planet in self.universe.planets:
            if camera.sees(planet, planet.radius * 1.5):
                camera.draw_glow(planet.color, planet, planet.radius * 1.6, 1.0)
        if star is None or not camera.sees(star, star.radius * 1.6):
            return
        # A single glow would be gigantic. Instead, place many glows along the edge.
        glow_radius = min(star.radius * 0.6, 300 / zoom)
        n = max(12, int(math.tau * star.radius / (glow_radius * 0.5)))
        time = self.universe.time
        for i in range(n):
            angle = math.tau * i / n + 0.01 * time
            flicker = 0.85 + 0.15 * math.sin(i * 2.4 + 0.7 * time)
            pos = PosVel(star, Vec2(math.cos(angle), math.sin(angle)) * star.radius * 0.99, Vec2(0, 0))
            camera.draw_glow(star.color, pos, glow_radius * flicker, 0.4)

    def _draw_rings(self, camera: Camera, shift: Vec2) -> None:
        surface = camera._surface  # noqa: SLF001
        zoom = camera.zoom
        now = self.universe.time
        for ring in self._rings:
            age = now - ring.born
            if not 0 <= age < ring.life:
                continue
            progress = age / ring.life
            eased = 1 - (1 - progress) ** 2.5
            radius = (ring.start_radius + (ring.end_radius - ring.start_radius) * eased) * zoom
            x = (ring.x + ring.vx * age + shift.x) * zoom
            y = (ring.y + ring.vy * age + shift.y) * zoom
            if (
                not 1 < radius < 4000  # noqa: PLR2004
                or not -radius < x < camera.size.x + radius
                or not -radius < y < camera.size.y + radius
            ):
                continue
            brightness = (1 - progress) ** 1.2
            width = max(1, int(ring.width * zoom * (1 - progress)))
            # Three circles look like a soft edge
            for grow, shade in ((width + 1, 0.3), (0, 1.0), (-width - 1, 0.4)):
                color = _mix((0, 0, 0), ring.color, brightness * shade)
                # (Very dark rings would be darker than the nebula)
                if radius + grow > 1 and max(color) > 35:  # noqa: PLR2004
                    pygame.draw.circle(surface, color, (x, y), radius + grow, width + 1)

    def _draw_puffs(self, camera: Camera, shift: Vec2, puffs: Iterable[Puff], min_radius: float = 1.0) -> None:
        """Draw glows. This is the hottest loop in here."""
        now = self.universe.time
        zoom = camera.zoom
        shift_x, shift_y = shift
        width, height = camera.size
        get = glows.get
        blits = []
        for born, life, x, y, vx, vy, spread_x, spread_y, start_radius, end_radius, ramp in puffs:
            age = now - born
            progress = age / life
            if not 0 <= progress < 1:
                continue
            slowing = progress * (2 - progress)
            radius = (start_radius + (end_radius - start_radius) * progress) * zoom
            if radius < min_radius:  # noqa: PLR1730 (this is faster)
                radius = min_radius
            px = (x + vx * age + spread_x * slowing + shift_x) * zoom
            py = (y + vy * age + spread_y * slowing + shift_y) * zoom
            if -radius < px < width + radius and -radius < py < height + radius:
                key = ramp.keys[int(progress * STAGES)]
                if key:
                    sprite = get(key, radius)
                    half = sprite.get_width() / 2
                    blits.append((sprite, (px - half, py - half)))
        camera._surface.fblits(blits, pygame.BLEND_RGB_ADD)  # noqa: SLF001

    @global_profiler.profile_method
    def draw(self, camera: Camera, *, minimap: bool) -> None:
        """Draw everything that's in front of ships and planets."""
        if minimap:
            return
        shift = self.universe.origin.pos_relative_to(camera)
        for planet in self.universe.planets:
            if camera.sees(planet, planet.radius):
                self._draw_planet_surface(camera, planet)
        star = self.universe.star
        if star is not None and camera.sees(star, star.radius):
            self._draw_star_surface(camera, star)

        for wreck in self._wrecks:
            heat = 0.5 + 0.5 * math.sin(self.universe.time * 40)
            color = Color(70, 60, 60).lerp(Color("orange"), heat * 0.6)
            wreck.ship.draw(camera, color)

        # (Fading sparks are dark, so they have to be behind everything that glows)
        self._draw_chunks(camera, shift)
        self._draw_sparks(camera, shift)
        self._draw_projectile_glows(camera, shift)
        self._draw_ship_glows(camera)
        self._draw_puffs(camera, shift, self._puffs)
        self._draw_puffs(camera, shift, self._flashes, min_radius=3)

    def _draw_planet_surface(self, camera: Camera, planet: Planet) -> None:
        """Draw craters, and the planet's shadowy side, facing away from the star."""
        surface = camera._surface  # noqa: SLF001
        zoom = camera.zoom
        radius = planet.radius * zoom
        if radius < 4:  # noqa: PLR2004
            return
        center = planet.pos_relative_to(camera) * zoom
        color = _rgb(planet.color)

        craters = self._craters.get(planet)
        if craters is None:
            rng = random.Random(int(planet.radius * 1e6))
            craters = self._craters[planet] = []
            for _ in range(rng.randint(4, 8)):
                size = rng.uniform(0.07, 0.24)
                craters.append((Vec2(rng.uniform(0, 0.92 - size), 0).rotate(rng.uniform(0, 360)), size))
        crater_color = _mix(color, (0, 0, 0), 0.16)
        for offset, size in craters:
            pygame.draw.circle(surface, crater_color, center + offset.rotate(planet.angle) * radius, size * radius)

        if self.universe.star is None:
            return
        away = planet.pos_relative_to(self.universe.star)
        if away == Vec2(0, 0):
            return
        away = away.normalize() * radius
        side = Vec2(-away.y, away.x)
        for terminator, darkness in ((-0.15, 0.18), (0.2, 0.4), (0.5, 0.6), (0.78, 0.76)):
            limb = [center + away * x + side * y for x, y in _HALF_CIRCLE]
            limb += [center + away * (x * terminator) + side * y for x, y in reversed(_HALF_CIRCLE)]
            pygame.draw.polygon(surface, _mix(color, (4, 4, 14), darkness), limb)

    def _draw_star_surface(self, camera: Camera, star: Star) -> None:
        """Make the star's center brighter than its edge."""
        color = _rgb(star.color)
        for size, whiteness in ((0.97, 0.15), (0.92, 0.3), (0.84, 0.45), (0.72, 0.6)):
            camera.draw_circle(Color(*_mix(color, WHITE, whiteness)), star, star.radius * size)

    def _draw_chunks(self, camera: Camera, shift: Vec2) -> None:
        surface = camera._surface  # noqa: SLF001
        zoom = camera.zoom
        now = self.universe.time
        width, height = camera.size
        for chunk in self._chunks:
            age = now - chunk.born
            x = (chunk.x + chunk.vx * age + shift.x) * zoom
            y = (chunk.y + chunk.vy * age + shift.y) * zoom
            if not (0 < x < width and 0 < y < height):
                continue
            progress = age / chunk.life
            # Red-hot at first, then cooling down
            color = _mix(chunk.color, (255, 150, 50), max(0.0, 0.8 - 2.5 * progress))
            color = _mix(color, (0, 0, 0), max(0.0, min(1.0, 2 * progress - 1)))
            center = Vec2(x, y)
            angle = chunk.spin * age
            pygame.draw.polygon(surface, color, [center + corner.rotate(angle) * zoom for corner in chunk.corners])

    def _draw_sparks(self, camera: Camera, shift: Vec2) -> None:
        surface = camera._surface  # noqa: SLF001
        zoom = camera.zoom
        now = self.universe.time
        width, height = camera.size
        shift_x, shift_y = shift
        for born, life, x, y, vx, vy, own_vx, own_vy, color in self._sparks:
            age = now - born
            progress = age / life
            if not 0 <= progress < 1:
                continue
            travelled = life * progress * (1 - progress / 2)
            px = (x + vx * age + own_vx * travelled + shift_x) * zoom
            py = (y + vy * age + own_vy * travelled + shift_y) * zoom
            if 0 < px < width and 0 < py < height:
                length = 0.035 * (1 - progress) * zoom
                pygame.draw.line(
                    surface,
                    _mix(color, (0, 0, 0), progress * 0.8),
                    (px, py),
                    (px - own_vx * length, py - own_vy * length),
                    2 if zoom > 0.35 else 1,  # noqa: PLR2004
                )

    def _draw_projectile_glows(self, camera: Camera, shift: Vec2) -> None:
        """Make projectiles easier to see: They glow, and leave streaks."""
        universe = self.universe
        origin = universe.origin
        surface = camera._surface  # noqa: SLF001
        zoom = camera.zoom
        width, height = camera.size
        shift_x, shift_y = shift
        tracking = camera.tracking
        radius = max(3.0, 14 * zoom)
        blits = []
        keys: dict[int, int] = {}
        for projectile in chain(universe._orphaned_projectiles, *(ship.projectiles for ship in universe.ships)):  # noqa: SLF001
            x, y = projectile.pos_relative_to(origin)
            x = (x + shift_x) * zoom
            y = (y + shift_y) * zoom
            if not (0 < x < width and 0 < y < height):
                continue
            color = projectile.color
            color_id = int(color)
            key = keys.get(color_id)
            if key is None:
                key = keys[color_id] = glows.color_key(color, 0.7)
            if key:
                sprite = glows.get(key, radius)
                half = sprite.get_width() / 2
                blits.append((sprite, (x - half, y - half)))
            if type(projectile) is Bullet:
                # Motion blur, as seen by the camera
                blur_x, blur_y = projectile.vel_relative_to(tracking) * (0.014 * zoom)
                pygame.draw.line(surface, color, (x, y), (x - blur_x, y - blur_y))
        surface.fblits(blits, pygame.BLEND_RGB_ADD)

    def _draw_ship_glows(self, camera: Camera) -> None:
        """Draw active engines and shields. If zoomed out a lot, also make tiny ships visible."""
        now = self.universe.time
        zoom = camera.zoom
        for ship in self.universe.ships:
            radius = ship.radius
            if not (ship.targetable or isinstance(ship, PlayerShip)) or not camera.sees(ship, radius * 4):
                continue
            if radius * zoom < 3:  # noqa: PLR2004
                camera.draw_glow(ship.color, ship, radius, 0.8, min_pixels=7)
            if ship.thrust_state == ThrustState.FORWARD and ship.fuel > FUEL_USAGE * 2:
                flicker = 0.8 + 0.2 * math.sin(now * 90 + radius)
                nozzle = PosVel(ship, ship.forward * (-1.4 * radius), Vec2(0, 0))
                camera.draw_glow(Color(*PLASMA_COLORS[ship.faction]), nozzle, radius * 1.7 * flicker, 0.9)
            state = self._states.get(id(ship))
            if state is not None and (ship.shield > 0 or now - state.flare_time < SHIELD_FLARE_SECONDS):
                self._draw_shield(camera, ship, state)

    def _draw_shield(self, camera: Camera, ship: Ship, state: ShipState) -> None:
        """Draw a bubble that is barely visible, except for when it was hit recently."""
        zoom = camera.zoom
        flare = max(0.0, 1 - (self.universe.time - state.flare_time) / SHIELD_FLARE_SECONDS)
        charge = min(1.0, ship.shield / ship.MAX_SHIELD) if ship.MAX_SHIELD > 0 else 1.0
        key = glows.color_key(_mix(SHIELD_COLOR, WHITE, flare * 0.4), min(1.0, 0.12 + 0.22 * charge + 0.75 * flare))
        radius = ship.radius * SHIELD_RADIUS
        if radius * zoom < 4:  # noqa: PLR2004
            return
        sprite = glows.get(key, radius * zoom, bubble=True)
        center = ship.pos_relative_to(camera) * zoom
        camera._surface.blit(  # noqa: SLF001
            sprite, center - Vec2(sprite.get_size()) / 2, special_flags=pygame.BLEND_RGB_ADD
        )
        if flare > 0 and state.hit_angle is not None:
            impact = Vec2(math.cos(state.hit_angle), math.sin(state.hit_angle)) * radius * 0.9
            camera.draw_glow(Color(*SHIELD_COLOR), PosVel(ship, impact, Vec2(0, 0)), radius * 0.9, flare)


_HALF_CIRCLE = [(math.cos(math.pi * (i / 16 - 0.5)), math.sin(math.pi * (i / 16 - 0.5))) for i in range(17)]
"""From (0, -1) to (0, 1), via (1, 0)."""


def _tile_starts(offset: float, size: float, screen_size: float) -> list[float]:
    """Return where to place tiles so that they cover the screen and one of them starts at `offset`.

    >>> _tile_starts(5, 10, 22)
    [-5, 5, 15]
    """
    start = offset % size - size
    return [start + i * size for i in range(math.ceil((screen_size - start) / size))]
