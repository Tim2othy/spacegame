"""The player's arsenal: An autocannon that never runs out, weapons that do, and an EMP pulse.

`WeaponSystem` gives every player a `PlayerArsenal`. Weapons are found as pickups, see powerups.py.
"""

from __future__ import annotations

import math
import random
from typing import TYPE_CHECKING

import pygame
from pygame import Color
from pygame.math import Vector2 as Vec2

from events import Message, ProjectileHit, ShotFired
from physics import Pos, PosVel, RotationState, ThrustState
from projectiles import Bullet, Rocket
from ship import GUNBARREL_LENGTH, Arsenal, BulletEnemy, PlayerShip, Ship
from sounds import play_in
from systems import System

if TYPE_CHECKING:
    from camera import Camera
    from ship import EnemyAI
    from universe import Universe

WHITE = Color("white")

# Status effects, i.e. keys of Ship.status_effects
STUNNED = "stunned"
OVERDRIVE = "overdrive"
DAMAGE_BOOST = "damage boost"
TIME_WARP = "time warp"

OVERDRIVE_FIRE_RATE = 2.0
DAMAGE_BOOST_FACTOR = 1.6
TIME_WARP_FIRE_RATE = 1.8
"""While time is slowed down, the player shoots faster, which makes up for most of the slowdown."""

PULSE_COLOR = Color(110, 230, 255)
PULSE_COOLDOWN = 12.0
PULSE_PARRY_REFUND = 0.4
"""The fraction of the cooldown that's skipped if the pulse reflected something."""
PULSE_RADIUS = 650.0
PULSE_PARRY_RADIUS = 220.0
"""Projectiles that the pulse meets this close to the player are thrown back, instead of just wiped out."""
PULSE_SECONDS = 0.45
PULSE_STUN = 2.2
PULSE_BOSS_STUN = 0.7
PULSE_PUSH = 140.0
PULSE_DAMAGE = 8.0
PULSE_SHIELD_DAMAGE = 60.0

_GLOW_MAX_PIXELS = 110
_GLOW_CACHE_SIZE = 200
_glow_cache: dict[tuple[int, int, int, int], pygame.Surface] = {}
_flicker = random.Random()


# ---------------------------------------------------------------------------------------------------------------------
# Helpers


def draw_glow(camera: Camera, color: Color, pos: Pos, radius: float, min_pixels: float = 3.0) -> None:
    """Draw a soft, additively blended light. Only use this with a handful of different colors, they're cached."""
    pixels = min(_GLOW_MAX_PIXELS, max(min_pixels, radius * camera._zoom))  # noqa: SLF001
    center = camera._world_to_surface(pos)  # noqa: SLF001
    surface = camera._surface  # noqa: SLF001
    if not (-pixels < center.x < surface.get_width() + pixels and -pixels < center.y < surface.get_height() + pixels):
        return
    # Round to few different sizes
    pixels = round(1.15 ** round(math.log(pixels, 1.15)))
    key = (color.r, color.g, color.b, pixels)
    glow = _glow_cache.get(key)
    if glow is None:
        if len(_glow_cache) >= _GLOW_CACHE_SIZE:
            _glow_cache.clear()
        glow = pygame.Surface((2 * pixels, 2 * pixels))
        for r in range(pixels, 0, -1):
            strength = (1 - r / (pixels + 1)) ** 2
            pygame.draw.circle(glow, Color("black").lerp(color, strength), (pixels, pixels), r)
        _glow_cache[key] = glow
    surface.blit(glow, (center.x - pixels, center.y - pixels), special_flags=pygame.BLEND_RGB_ADD)


def draw_beam(camera: Camera, color: Color, start: Pos, end: Pos, width: float, min_pixels: int = 1) -> None:
    """Draw a worldspace-line that stays visible, no matter how far the camera is zoomed out."""
    clipped = camera._surface_rect.clipline(camera._world_to_surface(start), camera._world_to_surface(end))  # noqa: SLF001
    if clipped:
        pixels = max(min_pixels, round(width * camera._zoom))  # noqa: SLF001
        pygame.draw.line(camera._surface, color, clipped[0], clipped[1], pixels)  # noqa: SLF001


def draw_lightning(camera: Camera, color: Color, start: Pos, end: Pos, width: float = 5.0) -> None:
    """Draw a flickering bolt of lightning."""
    a = camera._world_to_surface(start)  # noqa: SLF001
    b = camera._world_to_surface(end)  # noqa: SLF001
    length = (b - a).length()
    if length < 1 or not camera._surface_rect.inflate(60, 60).clipline(a, b):  # noqa: SLF001
        return
    count = max(2, min(14, int(length / 14)))
    normal = Vec2(a.y - b.y, b.x - a.x) / length
    jitter = min(22.0, 3 + length * 0.09)
    points = [a, *(a.lerp(b, i / count) + normal * _flicker.uniform(-jitter, jitter) for i in range(1, count)), b]
    pixels = max(2, round(width * camera._zoom))  # noqa: SLF001
    pygame.draw.lines(camera._surface, color, closed=False, points=points, width=pixels + 1)  # noqa: SLF001
    pygame.draw.aalines(camera._surface, WHITE, closed=False, points=points)  # noqa: SLF001


def lead_direction(shooter: PosVel, target: PosVel, speed: float) -> Vec2:
    """Return the (normalized) direction to shoot in from `shooter`, to hit `target` with a projectile of `speed`."""
    delta = target.pos_relative_to(shooter)
    vel = target.vel_relative_to(shooter)
    a = vel.length_squared() - speed**2
    b = 2 * delta.dot(vel)
    c = delta.length_squared()
    if c == 0:
        return Vec2(1, 0)
    discriminant = b**2 - 4 * a * c
    if a != 0 and discriminant >= 0:
        root = math.sqrt(discriminant)
        times = [t for t in ((-b + root) / (2 * a), (-b - root) / (2 * a)) if t > 0]
        if times:
            aim = delta + vel * min(times)
            if aim.length_squared() > 0:
                return aim.normalize()
    return delta.normalize()


def hostiles_near(universe: Universe, ship: Ship, center: Pos, radius: float) -> list[BulletEnemy]:
    """Return all noticeable enemies of `ship` within `radius` of `center`, closest first."""
    found = [
        (distance, i, other)
        for i, other in enumerate(universe.ai_ships)
        if other.health > 0
        and other.targetable
        and (distance := other.distance_squared_to(center)) < (radius + other.radius) ** 2
        and ship.is_hostile_to(other)
    ]
    found.sort()
    return [other for _, _, other in found]


def closest_hostile(universe: Universe, ship: Ship, center: Pos, radius: float) -> BulletEnemy | None:
    """Return the closest noticeable enemy of `ship` within `radius` of `center`."""
    hostiles = hostiles_near(universe, ship, center, radius)
    return hostiles[0] if hostiles else None


# ---------------------------------------------------------------------------------------------------------------------
# Projectiles


class Pellet(Bullet):
    """One of the many small bullets of a scattergun. Doesn't fly far."""

    DAMAGE = 15.0
    LIFETIME = 0.55
    RADIUS = 4.0

    def __init__(self, relative_to: PosVel, relative_pos: Vec2, relative_vel: Vec2, color: Color) -> None:
        """Create a new pellet, which is bigger than a normal bullet."""
        super().__init__(relative_to, relative_pos, relative_vel, color)
        self.radius = self.RADIUS

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a short streak."""
        draw_beam(camera, color or self.color, self, Pos(self, -0.018 * self.relative_vel), 4, min_pixels=2)


class RailSlug(Bullet):
    """Extremely fast, and pierces everything but planets."""

    DAMAGE = 160.0
    LIFETIME = 0.9
    PIERCING = True

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a glowing dart. Its trail is a `RailTrail`."""
        draw_glow(camera, color or self.color, self, 40, min_pixels=10)


class SwarmRocket(Rocket):
    """A small, agile rocket that finds itself a new target if its old one is gone."""

    DAMAGE = 24
    BLAST_RADIUS = 110.0
    FUSE_RANGE = 60.0
    """Explodes when it's about to fly past its target this closely."""
    LIFETIME = 5.0
    THRUST = 14000.0
    ROTATION_THRUST = 20000.0
    HOMING_DURATION = LIFETIME
    CYCLE_DURATION = HOMING_DURATION
    SEEK_RANGE = 3500.0
    TRAIL_LENGTH = 9
    TRAIL_INTERVAL = 0.035

    def __init__(
        self, relative_to: PosVel, relative_pos: Vec2, relative_vel: Vec2, color: Color, target_ship: Ship | None
    ) -> None:
        """Create a new rocket, flying straight ahead until it has a target."""
        # ProjectileAI only looks at the target once we step it, which we only do if there is one.
        super().__init__(relative_to, relative_pos, relative_vel, color, target_ship)  # type: ignore[arg-type]
        self.angle = math.degrees(math.atan2(relative_vel.y, relative_vel.x))
        self.forward = self.get_faced_direction()
        self.seek_timer = random.uniform(0.1, 0.2)
        # The smoke trail moves along with the ship that launched the rocket
        self.trail_frame = PosVel(relative_to, Vec2(0, 0), Vec2(0, 0))
        self.trail: list[Vec2] = []
        self.trail_timer = 0.0

    def step(self, dt: float) -> None:
        """Home in on the target, if there is one."""
        self.trail_frame.step(dt)
        self.trail_timer -= dt
        if self.trail_timer <= 0:
            self.trail_timer = self.TRAIL_INTERVAL
            self.trail.append(self.pos_relative_to(self.trail_frame))
            del self.trail[: -self.TRAIL_LENGTH]
        if self.target is not None and self.target.health > 0:
            super().step(dt)
        else:
            self.rotation_state = RotationState.NONE
            self.thrust_state = ThrustState.FORWARD if self.age < 1 else ThrustState.NONE
            Bullet.step(self, dt)

    def on_step(self, universe: Universe, dt: float) -> None:
        """Explode next to the target, and look for a new one every now and then, if necessary."""
        if self.target is not None and self.target.health > 0:
            delta = self.target.pos_relative_to(self)
            is_close = delta.length_squared() < (self.FUSE_RANGE + self.target.radius) ** 2
            if is_close and delta.dot(self.target.vel_relative_to(self)) > 0:
                self.lifetime = 0
        self.seek_timer -= dt
        if self.seek_timer <= 0:
            self.seek_timer = 0.2
            if (self.target is None or self.target.health <= 0) and self.owner is not None:
                self.target = closest_hostile(universe, self.owner, self, self.SEEK_RANGE)  # type: ignore[assignment]

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a dart with a flame and a smoke trail."""
        end: Pos = self
        for i, offset in enumerate(reversed(self.trail)):
            start = Pos(self.trail_frame, offset)
            brightness = 1 - i / self.TRAIL_LENGTH
            draw_beam(camera, Color("black").lerp(Color(200, 110, 60), 0.75 * brightness), end, start, 5 * brightness)
            end = start
        flame = Pos(self, -self.forward * _flicker.uniform(18, 34))
        draw_beam(camera, Color("orange"), self, flame, 5, min_pixels=2)
        draw_beam(camera, color or self.color, Pos(self, self.forward * 9), Pos(self, -self.forward * 5), 6, 3)


class Mine(Bullet):
    """Waits for an enemy, then creeps up to it, then explodes."""

    DAMAGE = 75.0
    BLAST_RADIUS = 260.0
    LIFETIME = 40.0
    ARMING_SECONDS = 0.6
    SENSE_RANGE = 650.0
    TRIGGER_RANGE = 110.0
    FUSE = 0.12
    ACCELERATION = 700.0
    MAX_SPEED = 450.0

    def __init__(self, relative_to: PosVel, relative_pos: Vec2, relative_vel: Vec2, color: Color) -> None:
        """Create a new, unarmed mine."""
        super().__init__(relative_to, relative_pos, relative_vel, color)
        self.prey: Ship | None = None
        self.sense_timer = self.ARMING_SECONDS + random.uniform(0, 0.1)

    def on_step(self, universe: Universe, dt: float) -> None:
        """Sense, chase and trigger."""
        self.sense_timer -= dt
        if self.sense_timer <= 0 and self.owner is not None:
            self.sense_timer = 0.1
            self.prey = closest_hostile(universe, self.owner, self, self.SENSE_RANGE)
        if self.prey is None:
            return
        delta = self.prey.pos_relative_to(self)
        distance = delta.length() - self.prey.radius
        if distance < self.TRIGGER_RANGE:
            self.lifetime = min(self.lifetime, self.FUSE)
        if distance > 0:
            wanted_change = delta.normalize() * self.MAX_SPEED + self.prey.vel_relative_to(self)
            if wanted_change.length_squared() > 1:
                wanted_change.clamp_magnitude_ip(self.ACCELERATION * dt)
                self._add_vel(wanted_change)

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a spiky ball, blinking faster if it noticed something."""
        color = color or self.color
        blinks_per_second = 8 if self.prey else 1.5
        for i in range(3):
            spike = Vec2(13, 0).rotate(60 * i + 40 * self.age)
            draw_beam(camera, Color(150, 150, 160), Pos(self, spike), Pos(self, -spike), 3, min_pixels=1)
        camera.draw_circle(Color(90, 90, 105), self, max(8, 3 / camera._zoom))  # noqa: SLF001
        if self.age * blinks_per_second % 1 < 0.5:
            draw_glow(camera, color, self, 34 if self.prey else 24, min_pixels=8)


class RipperDisc(Bullet):
    """A saw blade that jumps from enemy to enemy, and bounces off of planets."""

    DAMAGE = 30.0
    LIFETIME = 3.0
    PIERCING = True
    SPEED = 1900.0
    JUMPS = 5
    JUMP_RANGE = 1100.0

    def __init__(self, relative_to: PosVel, relative_pos: Vec2, relative_vel: Vec2, color: Color) -> None:
        """Create a new disc."""
        super().__init__(relative_to, relative_pos, relative_vel, color)
        self.radius = 6.0
        self.jumps_left = self.JUMPS

    def on_step(self, universe: Universe, dt: float) -> None:
        """Bounce off of planets and the star, right before touching them."""
        obstacles = list(universe._nearby_planets(self))  # noqa: SLF001
        if universe.star is not None:
            obstacles.append(universe.star)  # type: ignore[arg-type]
        for obstacle in obstacles:
            delta = self.pos_relative_to(obstacle)
            vel = self.vel_relative_to(obstacle)
            reach = obstacle.radius + self.radius + vel.length() * dt * 1.5
            if delta.length_squared() < reach**2 and vel.dot(delta) < 0:
                normal = delta.normalize()
                bounce = -2 * vel.dot(normal) * normal
                self._add_vel(bounce)
                self.relative_vel = vel + bounce
                self.already_hit = {id(self.owner)}
                universe.create_particles_on_disk(obstacle, self, 4, self.color, 250)
                # Otherwise, the collision check would extrapolate the new velocity to before the bounce
                self.age = 0

    def on_hit(self, universe: Universe, ship: Ship) -> None:
        """Jump to the next enemy."""
        self.jumps_left -= 1
        if self.jumps_left <= 0 or self.owner is None:
            self.lifetime = 0
            return
        self.already_hit = {id(self.owner), id(ship)}
        victims = [s for s in hostiles_near(universe, self.owner, self, self.JUMP_RANGE) if s is not ship]
        if not victims:
            return
        # Aim in the frame of the ship we just hit
        aim_frame = PosVel(ship, self.pos_relative_to(ship), Vec2(0, 0))
        new_vel = lead_direction(aim_frame, victims[0], self.SPEED) * self.SPEED
        self._add_vel(new_vel - self.vel_relative_to(ship))
        self.relative_vel = new_vel
        self.lifetime = max(self.lifetime, 1.0)

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a spinning blade with a short trail."""
        color = color or self.color
        draw_beam(camera, color.lerp(Color("black"), 0.5), self, Pos(self, -0.02 * self.relative_vel), 6, 2)
        size = max(11, 4 / camera._zoom)  # noqa: SLF001
        points = [Pos(self, Vec2(size if i % 2 else size / 2, 0).rotate(45 * i + 900 * self.age)) for i in range(8)]
        camera.draw_polygon(color, points)


class SingularityShell(Bullet):
    """Opens a `Singularity` wherever it stops existing, for whatever reason."""

    DAMAGE = 5.0
    LIFETIME = 1.2
    FUSE_RANGE = 220.0

    def __init__(self, relative_to: PosVel, relative_pos: Vec2, relative_vel: Vec2, color: Color) -> None:
        """Create a new shell."""
        super().__init__(relative_to, relative_pos, relative_vel, color)
        self.launch_frame = PosVel(relative_to, Vec2(0, 0), Vec2(0, 0))

    def on_step(self, universe: Universe, dt: float) -> None:  # noqa: ARG002
        """Open once we're between enemies."""
        if self.owner is not None and self.age > 0.1 and hostiles_near(universe, self.owner, self, self.FUSE_RANGE):
            self.lifetime = 0

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a dark ball with a bright halo."""
        draw_glow(camera, color or self.color, self, 45, min_pixels=12)
        camera.draw_circle(Color("black"), self, max(7, 3 / camera._zoom))  # noqa: SLF001


class ArcBolt(Bullet):
    """Never actually flies, only exists to tell everyone about lightning via `ShotFired` and `ProjectileHit`."""

    DAMAGE = 15.0


class ParriedShot(Bullet):
    """An enemy's projectile, on its way back."""

    LIFETIME = 3.0

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a bright streak."""
        draw_beam(camera, color or self.color, self, Pos(self, -0.02 * self.relative_vel), 6, min_pixels=2)


class DroneBullet(Bullet):
    """A small bullet, shot by a wingman drone."""

    DAMAGE = 9.0
    LIFETIME = 1.2

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a thin streak."""
        draw_beam(camera, color or self.color, self, Pos(self, -0.01 * self.relative_vel), 3, min_pixels=1)


# ---------------------------------------------------------------------------------------------------------------------
# Things in space that aren't projectiles


class Effect:
    """Something temporary managed by the `WeaponSystem`."""

    def step(self, universe: Universe, dt: float) -> bool:
        """Do something, and return whether the effect continues."""
        raise NotImplementedError

    def draw(self, camera: Camera) -> None:
        """Draw the effect."""


class Lightning(Effect):
    """A bolt of lightning between two positions."""

    def __init__(self, start: Pos, end: Pos, color: Color, seconds: float = 0.1) -> None:
        """Create a new bolt. It follows `start` and `end`, if they move."""
        self.start, self.end, self.color, self.seconds = start, end, color, seconds

    def step(self, universe: Universe, dt: float) -> bool:  # noqa: ARG002
        """Disappear after a while."""
        self.seconds -= dt
        return self.seconds > 0

    def draw(self, camera: Camera) -> None:
        """Draw the bolt."""
        draw_lightning(camera, self.color, self.start, self.end)


class RailTrail(Effect):
    """The glowing trail of a rail slug."""

    SECONDS = 0.45

    def __init__(self, shooter: Ship, slug: RailSlug) -> None:
        """Create a trail from where the slug is now, to wherever it will go."""
        self.start = PosVel(slug, Vec2(0, 0), shooter.vel_relative_to(slug))
        self.shooter, self.slug = shooter, slug
        self.end: PosVel = slug
        self.flying = True
        self.width = 3 + 8 * slug.DAMAGE / RailSlug.DAMAGE
        self.seconds = self.SECONDS

    def step(self, universe: Universe, dt: float) -> bool:  # noqa: ARG002
        """Drift, and fade away."""
        self.start.step(dt)
        if self.flying and self.slug not in self.shooter.projectiles:
            self.flying = False
            self.end = PosVel(self.slug, Vec2(0, 0), self.start.vel_relative_to(self.slug))
        elif not self.flying:
            self.end.step(dt)
        self.seconds -= dt
        return self.seconds > 0

    def draw(self, camera: Camera) -> None:
        """Draw the beam, getting thinner and darker."""
        strength = self.seconds / self.SECONDS
        color = Color("black").lerp(self.slug.color, strength)
        draw_beam(camera, color, self.start, self.end, self.width * 2 * strength, min_pixels=2)
        draw_beam(camera, Color("black").lerp(WHITE, strength), self.start, self.end, self.width * 0.6 * strength)


class Singularity(Effect):
    """Pulls everything in, swallows projectiles, and then explodes."""

    SECONDS = 2.6
    RADIUS = 900.0
    PULL = 1300.0
    PROJECTILE_PULL = 9000.0
    DRAG = 1.6
    """How quickly ships lose their velocity relative to the singularity. Without it, they'd slingshot out."""
    SWALLOW_RADIUS = 60.0
    BLAST_RADIUS = 480.0
    DAMAGE = 130.0
    DAMAGE_PER_PROJECTILE = 3.0
    MAX_BONUS_DAMAGE = 60.0
    OWNER_PULL = 0.18
    """Weak enough that the owner can just about escape by thrusting away."""
    COLOR = Color(170, 90, 255)

    def __init__(self, center: PosVel, owner: Ship, damage_factor: float) -> None:
        """Create a singularity at `center`, moving along with it."""
        self.center = PosVel(center, Vec2(0, 0), Vec2(0, 0))
        self.owner = owner
        self.damage_factor = damage_factor
        self.swallowed = 0
        self.age = 0.0

    def step(self, universe: Universe, dt: float) -> bool:
        """Pull, swallow, and finally explode."""
        self.center.step(dt)
        self.age += dt
        if self.age >= self.SECONDS:
            bonus = min(self.MAX_BONUS_DAMAGE, self.swallowed * self.DAMAGE_PER_PROJECTILE)
            damage = (self.DAMAGE + bonus) * self.damage_factor
            universe.explode(self.center, self.BLAST_RADIUS, damage, self.owner, color=self.COLOR)
            return False

        for target in (*universe.ships, *universe.bodies):
            delta = self.center.pos_relative_to(target)
            distance = delta.length()
            if not 1 < distance < self.RADIUS:
                continue
            # Big things are hard to move
            pull = min(1.0, 15 / target.radius)
            if target is self.owner:
                pull *= self.OWNER_PULL
            strength = pull * min(1.0, 1.4 * (1 - distance / self.RADIUS)) * min(1.0, distance / 40)
            change = delta * (self.PULL * strength / distance)
            if target is not self.owner:
                change += self.center.vel_relative_to(target) * (self.DRAG * strength)
            target._add_vel(change * dt)  # noqa: SLF001

        for ship in universe.ships:
            ship.projectiles = self._pull_projectiles(ship.projectiles, dt)
        universe._orphaned_projectiles = self._pull_projectiles(universe._orphaned_projectiles, dt)  # noqa: SLF001
        return True

    def _pull_projectiles(self, projectiles: list[Bullet], dt: float) -> list[Bullet]:
        """Pull projectiles towards the center. Return the ones that weren't swallowed."""
        survivors = []
        radius_squared, swallow_squared = self.RADIUS**2, self.SWALLOW_RADIUS**2
        for projectile in projectiles:
            delta = self.center.pos_relative_to(projectile)
            distance_squared = delta.length_squared()
            if distance_squared < radius_squared:
                if distance_squared < swallow_squared:
                    self.swallowed += 1
                    continue
                distance = math.sqrt(distance_squared)
                change = delta * (self.PROJECTILE_PULL * (1 - distance / self.RADIUS) * dt / distance)
                projectile._add_vel(change)  # noqa: SLF001
                projectile.relative_vel = projectile.relative_vel + change
            survivors.append(projectile)
        return survivors

    def draw(self, camera: Camera) -> None:
        """Draw a black hole with an accretion disk, spinning up until it explodes."""
        progress = self.age / self.SECONDS
        zoom = camera._zoom  # noqa: SLF001
        draw_glow(camera, self.COLOR, self.center, 330 + 50 * math.sin(20 * self.age), min_pixels=30)
        spin = 200 * self.age + 500 * self.age**2
        # Matter spiralling inwards
        for arm in range(5):
            points = []
            for i in range(9):
                distance = 80 + (self.RADIUS * 0.55 * (1 - 0.6 * progress)) * (i / 8) ** 1.5
                offset = Vec2(distance, 0).rotate(72 * arm + spin * 0.5 - 14 * i)
                points.append(camera._world_to_surface(Pos(self.center, offset)))  # noqa: SLF001
            color = self.COLOR if arm % 2 else Color(255, 170, 90)
            pygame.draw.lines(camera._surface, color, closed=False, points=points, width=max(1, round(5 * zoom)))  # noqa: SLF001
        # A ring that closes in shows when it'll explode
        ring = self.SWALLOW_RADIUS + (self.BLAST_RADIUS - self.SWALLOW_RADIUS) * (1 - progress)
        camera.draw_circle(Color(255, 120, 200), self.center, ring, width=max(1, round(3 * zoom)))
        core = max(self.SWALLOW_RADIUS * (0.8 + 0.1 * math.sin(30 * self.age)), 5 / zoom)
        camera.draw_circle(WHITE, self.center, core * 1.12)
        camera.draw_circle(Color("black"), self.center, core)


class Pulse(Effect):
    """An expanding EMP: Throws back or wipes out projectiles, and stuns enemies."""

    def __init__(self, system: WeaponSystem, arsenal: PlayerArsenal) -> None:
        """Create a pulse around the arsenal's player."""
        self.system, self.arsenal, self.player = system, arsenal, arsenal.player
        self.age = 0.0
        self.parried = 0
        self.wiped = 0
        self.reached: set[int] = set()

    @property
    def radius(self) -> float:
        """How far the pulse has gotten. It slows down towards the end."""
        return PULSE_RADIUS * (1 - (1 - min(1.0, self.age / PULSE_SECONDS)) ** 2)

    def step(self, universe: Universe, dt: float) -> bool:
        """Expand, and affect whatever has been reached."""
        self.age += dt
        radius = self.radius
        for ship in universe.ai_ships:
            if ship.is_hostile_to(self.player):
                ship.projectiles = self._catch(ship.projectiles, radius)
                if id(ship) not in self.reached and ship.distance_to(self.player) < radius + ship.radius:
                    self.reached.add(id(ship))
                    self._hit(ship)
        universe._orphaned_projectiles = self._catch(universe._orphaned_projectiles, radius)  # noqa: SLF001

        if self.age < PULSE_SECONDS:
            return True
        if self.parried:
            self.arsenal.special_cooldown *= 1 - PULSE_PARRY_REFUND
            universe.events.emit(Message(f"Parried {self.parried}!", PULSE_COLOR, 1.5))
        return False

    def _catch(self, projectiles: list[Bullet], radius: float) -> list[Bullet]:
        """Destroy or throw back projectiles in reach. Return the ones that got away."""
        survivors = []
        for projectile in projectiles:
            distance_squared = projectile.distance_squared_to(self.player)
            is_enemy = projectile.owner is None or projectile.owner.is_hostile_to(self.player)
            if distance_squared > radius**2 or not is_enemy:
                survivors.append(projectile)
                continue
            if distance_squared < PULSE_PARRY_RADIUS**2:
                self.parried += 1
                self._parry(projectile)
            else:
                self.wiped += 1
                self.system.universe.create_particle_cloud(projectile, 2, PULSE_COLOR, 60)
        return survivors

    def _parry(self, projectile: Bullet) -> None:
        """Send a projectile back to its owner."""
        universe = self.system.universe
        target: Ship | None = projectile.owner
        if target is None or target.health <= 0:
            target = closest_hostile(universe, self.player, projectile, 4000)
        pos = projectile.pos_relative_to(self.player)
        frame = PosVel(self.player, pos, Vec2(0, 0))
        if target is not None:
            direction = lead_direction(frame, target, 2500)
        else:
            direction = pos.normalize() if pos.length_squared() > 0 else Vec2(1, 0)
        shot = ParriedShot(self.player, pos, direction * 2500, PULSE_COLOR)
        shot.DAMAGE = min(60, 1.5 * projectile.DAMAGE)
        self.arsenal.fire(shot)

    def _hit(self, ship: BulletEnemy) -> None:
        """Stun and push an enemy."""
        if ship.shield > 0:
            ship.shield = max(0.0, ship.shield - PULSE_SHIELD_DAMAGE)
        ship.suffer_damage(PULSE_DAMAGE, self.player)
        self.system.stun(ship, PULSE_BOSS_STUN if ship.IS_BOSS else PULSE_STUN)
        delta = ship.pos_relative_to(self.player)
        if delta.length_squared() > 0:
            ship._add_vel(delta.normalize() * PULSE_PUSH * min(1.0, 15 / ship.radius))  # noqa: SLF001
        self.system.effects.append(Lightning(self.player, ship, PULSE_COLOR, 0.2))

    def draw(self, camera: Camera) -> None:
        """Draw the expanding ring, and sparks along it."""
        radius = self.radius
        zoom = camera._zoom  # noqa: SLF001
        strength = 1 - self.age / PULSE_SECONDS
        color = Color(20, 60, 90).lerp(PULSE_COLOR, strength)
        camera.draw_circle(color, self.player, radius, width=max(2, round(26 * strength * zoom)))
        camera.draw_circle(WHITE.lerp(color, 1 - strength), self.player, radius, width=max(1, round(5 * zoom)))
        start = _flicker.uniform(0, 360)
        for i in range(7):
            angle = start + 360 * i / 7
            a = Pos(self.player, Vec2(radius, 0).rotate(angle))
            b = Pos(self.player, Vec2(radius * 0.97, 0).rotate(angle + 28))
            draw_lightning(camera, PULSE_COLOR, a, b, 3)


# ---------------------------------------------------------------------------------------------------------------------
# Weapons


class Weapon:
    """A weapon with limited ammo."""

    NAME = "Weapon"
    COLOR = WHITE
    AMMO: int | None = None
    """How many shots a pickup contains. One can carry twice as much. None means infinite."""
    COOLDOWN = 1.0
    RECOIL = 0.0
    """How much slower the player gets with every shot. Newton!"""

    def __init__(self) -> None:
        """Create a loaded weapon."""
        self.ammo = self.AMMO
        self.timer = 0.0

    def add_ammo(self, amount: int) -> None:
        """Add ammo, up to the maximum."""
        if self.ammo is not None and self.AMMO is not None:
            self.ammo = min(2 * self.AMMO, self.ammo + amount)

    def handle(self, arsenal: PlayerArsenal, dt: float, *, shooting: bool) -> None:
        """Run the weapon for `dt` seconds, while it's selected."""
        self.timer = max(-dt if shooting else 0.0, self.timer - dt)
        if shooting and self.timer <= 0:
            self.timer += self.COOLDOWN
            if self.fire(arsenal):
                self.use_ammo(arsenal.player, self.RECOIL)

    def fire(self, arsenal: PlayerArsenal) -> bool:
        """Fire once, and return whether that used up ammo."""
        raise NotImplementedError

    def use_ammo(self, player: PlayerShip, recoil: float) -> None:
        """Use up one shot and push the player back."""
        if self.ammo is not None:
            self.ammo -= 1
        player._add_vel(-player.forward * recoil)  # noqa: SLF001

    def deselect(self) -> None:
        """Forget about whatever was going on, because the player switched to another weapon."""

    def draw(self, camera: Camera, player: PlayerShip) -> None:
        """Draw things like a laser sight, while the weapon is selected."""

    def label(self) -> str:
        """Return a description like "Railgun 12"."""
        return self.NAME if self.ammo is None else f"{self.NAME} {self.ammo}"


class Autocannon(Weapon):
    """The ship's normal gun. Never runs out, and remains the best way to focus down a single target."""

    NAME = "Autocannon"

    def handle(self, arsenal: PlayerArsenal, dt: float, *, shooting: bool) -> None:  # noqa: ARG002
        """Do exactly what a ship without an arsenal does."""
        Ship.handle_shooting(arsenal.player, dt)


class Scattergun(Weapon):
    """Devastating, if one dares to get close."""

    NAME = "Scattergun"
    COLOR = Color(255, 200, 80)
    AMMO = 18
    COOLDOWN = 0.55
    RECOIL = 40.0
    PELLETS = 14
    SPREAD = 3.8
    SPEED = 2300.0

    def fire(self, arsenal: PlayerArsenal) -> bool:
        """Fire many pellets at once."""
        for _ in range(self.PELLETS):
            direction = arsenal.player.forward.rotate(random.gauss(0, self.SPREAD))
            speed = self.SPEED * random.uniform(0.85, 1.1)
            arsenal.fire(Pellet(arsenal.player, arsenal.muzzle, arsenal.muzzle_vel + direction * speed, self.COLOR))
        return True


class Railgun(Weapon):
    """Hold to charge, release to fire. Pierces everything, and kicks like a mule."""

    NAME = "Railgun"
    COLOR = Color(90, 200, 255)
    AMMO = 10
    COOLDOWN = 0.25
    RECOIL = 200.0
    SPEED = 9000.0
    CHARGE_SECONDS = 0.7
    OVERCHARGE_SECONDS = 0.6
    """Fires on its own if fully charged for this long, so just holding the key works, too."""
    MIN_CHARGE = 0.35

    def __init__(self) -> None:
        """Create an uncharged railgun."""
        super().__init__()
        self.charging_seconds = 0.0

    @property
    def charge(self) -> float:
        """How far it's charged, between 0 and 1."""
        return min(1.0, self.charging_seconds / self.CHARGE_SECONDS)

    def handle(self, arsenal: PlayerArsenal, dt: float, *, shooting: bool) -> None:
        """Charge or fire."""
        self.timer = max(0.0, self.timer - dt)
        if shooting and self.timer <= 0:
            self.charging_seconds += dt
            if self.charging_seconds < self.CHARGE_SECONDS + self.OVERCHARGE_SECONDS:
                return
        if self.charge >= self.MIN_CHARGE:
            self.fire(arsenal)
            self.use_ammo(arsenal.player, self.RECOIL * self.charge)
            self.timer = self.COOLDOWN
        self.charging_seconds = 0.0

    def fire(self, arsenal: PlayerArsenal) -> bool:
        """Fire a slug as strong as the charge."""
        player = arsenal.player
        slug = RailSlug(player, arsenal.muzzle, player.forward * self.SPEED, self.COLOR)
        slug.DAMAGE = RailSlug.DAMAGE * self.charge**1.5
        arsenal.fire(slug)
        arsenal.system.effects.append(RailTrail(player, slug))
        return True

    def deselect(self) -> None:
        """Lose the charge."""
        self.charging_seconds = 0.0

    def draw(self, camera: Camera, player: PlayerShip) -> None:
        """Draw the charge at the gunbarrel, and a laser sight."""
        if self.charge <= 0:
            return
        muzzle = Pos(player, player.forward * player.radius * GUNBARREL_LENGTH)
        is_full = self.charge >= 1
        sight_color = Color(20, 40, 60).lerp(WHITE if is_full else self.COLOR, 0.8 * self.charge)
        camera.draw_hairline(sight_color, muzzle, Pos(player, player.forward * 6000))
        size = 20 + 60 * self.charge + (_flicker.uniform(0, 25) if is_full else 0)
        draw_glow(camera, self.COLOR, muzzle, size, min_pixels=4 + 14 * self.charge)
        for side in (-1, 1):
            gap = Vec2(-player.forward.y, player.forward.x) * side * (26 - 20 * self.charge)
            rail_start = Pos(player, gap + player.forward * 8)
            draw_beam(camera, self.COLOR, rail_start, Pos(player, gap + player.forward * 45), 3, min_pixels=1)


class SwarmLauncher(Weapon):
    """Launches a fan of homing rockets, spread out over all enemies ahead."""

    NAME = "Swarm"
    COLOR = Color(255, 130, 70)
    AMMO = 8
    COOLDOWN = 1.1
    RECOIL = 35.0
    ROCKETS = 6
    RANGE = 3500.0
    MAX_TARGETS = 4

    def fire(self, arsenal: PlayerArsenal) -> bool:
        """Launch a volley."""
        player = arsenal.player

        def priority(ship: Ship) -> float:
            delta = ship.pos_relative_to(player)
            return delta.length() * (1 + abs((player.forward.angle_to(delta) + 180) % 360 - 180) / 30)

        targets: list[Ship | None] = sorted(  # type: ignore[assignment]
            hostiles_near(arsenal.universe, player, player, self.RANGE), key=priority
        )[: self.MAX_TARGETS]
        for i in range(self.ROCKETS):
            side = 1 if i % 2 else -1
            direction = player.forward.rotate(side * (15 + 18 * (i // 2)) + random.uniform(-5, 5))
            vel = direction * random.uniform(450, 750)
            target = targets[i % len(targets)] if targets else None
            arsenal.fire(SwarmRocket(player, direction * player.radius * 2.2, vel, self.COLOR, target))
        return True


class ArcCaster(Weapon):
    """Lightning that jumps between enemies. Hits by itself, but only at short range."""

    NAME = "Arc Caster"
    COLOR = Color(150, 140, 255)
    AMMO = 60
    COOLDOWN = 0.12
    RANGE = 950.0
    CONE = 40.0
    JUMP_RANGE = 550.0
    JUMPS = 4
    JUMP_FALLOFF = 0.8

    def fire(self, arsenal: PlayerArsenal) -> bool:
        """Zap whatever is roughly ahead. Without a target, there's just a harmless spark."""
        player, universe = arsenal.player, arsenal.universe
        muzzle = PosVel(player, arsenal.muzzle, Vec2(0, 0))
        reachable = [
            ship
            for ship in hostiles_near(universe, player, player, self.RANGE)
            if abs((player.forward.angle_to(ship.pos_relative_to(player)) + 180) % 360 - 180) < self.CONE
        ]
        if not reachable:
            spark = player.forward.rotate(random.uniform(-25, 25)) * random.uniform(60, 130)
            arsenal.system.effects.append(Lightning(muzzle, Pos(player, arsenal.muzzle + spark), self.COLOR, 0.05))
            return False

        universe.events.emit(ShotFired(player, self._bolt(arsenal, 1)))
        source: Pos = Pos(player, arsenal.muzzle)
        victim: BulletEnemy | None = reachable[0]
        already_hit: set[int] = set()
        strength = 1.0
        while victim is not None and len(already_hit) <= self.JUMPS:
            already_hit.add(id(victim))
            bolt = self._bolt(arsenal, strength)
            arsenal.system.effects.append(Lightning(source, victim, self.COLOR))
            universe.create_particle_cloud(victim, 3, self.COLOR, 120)
            victim.suffer_damage(bolt.DAMAGE, player)
            universe.events.emit(ProjectileHit(victim, bolt))
            strength *= self.JUMP_FALLOFF
            source = victim
            candidates = hostiles_near(universe, player, victim, self.JUMP_RANGE)
            victim = next((ship for ship in candidates if id(ship) not in already_hit), None)
        return True

    def _bolt(self, arsenal: PlayerArsenal, strength: float) -> ArcBolt:
        bolt = ArcBolt(arsenal.player, arsenal.muzzle, arsenal.player.forward * 2500, self.COLOR)
        bolt.owner = arsenal.player
        bolt.DAMAGE = ArcBolt.DAMAGE * strength * arsenal.damage_factor
        return bolt


class MineLayer(Weapon):
    """Drops clusters of magnetic mines behind the ship. Bad news for anyone chasing us."""

    NAME = "Mines"
    COLOR = Color(255, 70, 70)
    AMMO = 6
    COOLDOWN = 0.7
    MINES = 3

    def fire(self, arsenal: PlayerArsenal) -> bool:
        """Drop some mines."""
        player = arsenal.player
        for i in range(self.MINES):
            direction = (-player.forward).rotate(40 * (i - 1) + random.uniform(-8, 8))
            pos = direction * player.radius * 2.5
            arsenal.fire(Mine(player, pos, direction * random.uniform(90, 140), self.COLOR))
        return True


class Ripper(Weapon):
    """Shoots saw blades that jump from enemy to enemy and bounce off of planets."""

    NAME = "Ripper"
    COLOR = Color(130, 255, 120)
    AMMO = 24
    COOLDOWN = 0.32
    RECOIL = 12.0

    def fire(self, arsenal: PlayerArsenal) -> bool:
        """Fire a disc."""
        player = arsenal.player
        vel = arsenal.muzzle_vel + player.forward * RipperDisc.SPEED
        arsenal.fire(RipperDisc(player, arsenal.muzzle, vel, self.COLOR))
        return True


class SingularityCannon(Weapon):
    """Opens a black hole that pulls enemies and bullets together, and then explodes."""

    NAME = "Singularity"
    COLOR = Singularity.COLOR
    AMMO = 3
    COOLDOWN = 3.2  # Long enough to see what the last one did, before the next one gets wasted
    RECOIL = 120.0
    SPEED = 1100.0

    def fire(self, arsenal: PlayerArsenal) -> bool:
        """Launch a shell."""
        player = arsenal.player
        shell = SingularityShell(player, arsenal.muzzle, player.forward * self.SPEED, self.COLOR)
        arsenal.fire(shell)
        arsenal.system.shells.append(shell)
        return True


FOUND_WEAPONS: tuple[type[Weapon], ...] = (
    Scattergun,
    Railgun,
    SwarmLauncher,
    ArcCaster,
    MineLayer,
    Ripper,
    SingularityCannon,
)
"""All weapons that can be found as pickups."""


class PlayerArsenal(Arsenal):
    """All weapons of a single player, and their special ability."""

    def __init__(self, system: WeaponSystem, player: PlayerShip) -> None:
        """Create an arsenal containing just the autocannon."""
        self.system = system
        self.universe = system.universe
        self.player = player
        self.weapons: list[Weapon] = [Autocannon()]
        self.index = 0
        self.special_cooldown = 0.0
        self._cycle_was_held = False
        self._special_was_held = False

    @property
    def current(self) -> Weapon:
        """The selected weapon."""
        return self.weapons[self.index]

    @property
    def damage_factor(self) -> float:
        """How much stronger the player's projectiles currently are."""
        return DAMAGE_BOOST_FACTOR if DAMAGE_BOOST in self.player.status_effects else 1.0

    @property
    def fire_rate(self) -> float:
        """How much faster than normal the player currently shoots."""
        effects = self.player.status_effects
        overdrive = OVERDRIVE_FIRE_RATE if OVERDRIVE in effects else 1.0
        return overdrive * (TIME_WARP_FIRE_RATE if TIME_WARP in effects else 1.0)

    @property
    def special_charge(self) -> float:
        """How far the special ability has recharged, between 0 and 1 (= ready)."""
        return 1 - max(0.0, self.special_cooldown) / PULSE_COOLDOWN

    @property
    def muzzle(self) -> Vec2:
        """The end of the gunbarrel, relative to the player."""
        return self.player.forward * self.player.radius * GUNBARREL_LENGTH

    @property
    def muzzle_vel(self) -> Vec2:
        """The gunbarrel's velocity relative to the player, because of the player's rotation."""
        return self.muzzle.rotate(90) * math.radians(self.player.angular_velocity)

    def label(self) -> str:
        """Return a description of the selected weapon, like "Railgun 12"."""
        return self.current.label()

    def add_weapon(self, weapon_type: type[Weapon]) -> None:
        """Add a weapon, or its ammo if it's already there. Selects it, if only the autocannon was in use."""
        for weapon in self.weapons:
            if type(weapon) is weapon_type:
                weapon.add_ammo(weapon_type.AMMO or 0)
                return
        self.weapons.append(weapon_type())
        if self.index == 0:
            self.select(len(self.weapons) - 1)

    def add_ammo(self, fraction: float) -> None:
        """Refill every weapon by a fraction of what a pickup contains."""
        for weapon in self.weapons:
            weapon.add_ammo(math.ceil((weapon.AMMO or 0) * fraction))

    def select(self, index: int) -> None:
        """Select a weapon."""
        self.current.deselect()
        self.index = index % len(self.weapons)

    def fire(self, projectile: Bullet) -> None:
        """Launch a projectile that can't hit the player, and that's affected by the player's powerups."""
        projectile.already_hit.add(id(self.player))
        projectile.DAMAGE *= self.damage_factor
        self.player.launch(projectile)

    def handle_shooting(self, player: PlayerShip, dt: float) -> None:
        """Do whatever the player wants to."""
        self.special_cooldown = max(0.0, self.special_cooldown - dt)
        # These are true for as long as the key is held
        if player.cycle_weapon and not self._cycle_was_held:
            self.select(self.index + 1)
        if player.special and not self._special_was_held and self.special_cooldown <= 0 and player.health > 0:
            self.special_cooldown = PULSE_COOLDOWN
            self.system.effects.append(Pulse(self.system, self))
            play_in(self.system.universe, "pulse", player)
        self._cycle_was_held = player.cycle_weapon
        self._special_was_held = player.special

        weapon = self.current
        shots_before = len(player.shots_fired)
        weapon.handle(self, dt * self.fire_rate, shooting=player.shooting and player.health > 0)
        if isinstance(weapon, Autocannon) and self.damage_factor != 1:
            for shot in player.shots_fired[shots_before:]:
                shot.DAMAGE *= self.damage_factor
                shot.color = Color("red")
        if weapon.ammo is not None and weapon.ammo <= 0:
            self.universe.events.emit(Message(f"{weapon.NAME} empty", weapon.COLOR, 1.5))
            self.select(0)
            self.weapons.remove(weapon)


def _do_nothing(_: object) -> None:
    """Replace methods of stunned ships and their AIs."""


class WeaponSystem(System):
    """Gives every player an arsenal, and manages everything that the weapons leave behind."""

    def __init__(self, universe: Universe) -> None:
        """Give every player an arsenal."""
        super().__init__(universe)
        self.effects: list[Effect] = []
        self.shells: list[SingularityShell] = []
        self._stunned: list[tuple[BulletEnemy, EnemyAI]] = []
        self._equip_players()

    def _equip_players(self) -> None:
        for player in self.universe.player_ships:
            if player.arsenal is None:
                player.arsenal = PlayerArsenal(self, player)

    def stun(self, ship: BulletEnemy, seconds: float) -> None:
        """Turn off a ship's AI. It just keeps drifting and spinning."""
        if STUNNED not in ship.status_effects:
            ship.ai.__dict__["step"] = _do_nothing
            # Some guns, like the navy's turrets, don't care about the AI. They jam.
            ship.__dict__["launch"] = _do_nothing
            self._stunned.append((ship, ship.ai))
            ship.angular_velocity += random.choice((-1, 1)) * random.uniform(120, 260) * min(1.0, 15 / ship.radius)
        ship.status_effects[STUNNED] = max(seconds, ship.status_effects.get(STUNNED, 0))
        self._keep_still(ship)

    @staticmethod
    def _keep_still(ship: Ship) -> None:
        ship.shooting = False
        ship.rotation_state = RotationState.NONE
        ship.thrust_state = ThrustState.NONE
        # The additional thrusters of `enemies.SpecialEnemy` (a vector) and `navy.FleetShip` (a number and a vector)
        controls = vars(ship)
        if "strafe" in controls:
            controls["strafe"] = type(controls["strafe"])()
        if "maneuver" in controls:
            controls["maneuver"] = None

    def step(self, dt: float) -> None:
        """Run all effects."""
        self._equip_players()

        still_stunned = []
        for ship, ai in self._stunned:
            if STUNNED in ship.status_effects and ship.health > 0:
                self._keep_still(ship)
                still_stunned.append((ship, ai))
            else:
                ai.__dict__.pop("step", None)
                ship.__dict__.pop("launch", None)
        self._stunned = still_stunned

        for shell in list(self.shells):
            owner = shell.owner
            if owner is None or shell not in owner.projectiles:
                self.shells.remove(shell)
                if owner is not None and owner.health > 0:
                    self._open_singularity(shell, owner)

        # Copy, because effects may add more effects
        effects, self.effects = self.effects, []
        survivors = [effect for effect in effects if effect.step(self.universe, dt)]
        self.effects = survivors + self.effects

    def _open_singularity(self, shell: SingularityShell, owner: Ship) -> None:
        """Open a singularity that moves along with whoever is nearby, or else how the player did when shooting."""
        companion = closest_hostile(self.universe, owner, shell, 900) or shell.launch_frame
        center = PosVel(shell, Vec2(0, 0), companion.vel_relative_to(shell))
        self.effects.append(Singularity(center, owner, shell.DAMAGE / SingularityShell.DAMAGE))

    def draw_background(self, camera: Camera, *, minimap: bool) -> None:
        """Draw a glow behind players with active powerups."""
        if minimap:
            return
        for player in self.universe.player_ships:
            if DAMAGE_BOOST in player.status_effects:
                draw_glow(camera, Color(255, 50, 40), player, 70, min_pixels=16)
            if OVERDRIVE in player.status_effects:
                draw_glow(camera, Color(255, 170, 30), Pos(player, player.forward * 18), 45, min_pixels=12)

    def draw(self, camera: Camera, *, minimap: bool) -> None:
        """Draw effects, stunned ships, and the players' weapons."""
        if minimap:
            return
        for effect in self.effects:
            effect.draw(camera)
        for ship, _ in self._stunned:
            a = Vec2(ship.radius * 1.8, 0).rotate(_flicker.uniform(0, 360))
            draw_lightning(camera, PULSE_COLOR, Pos(ship, a), Pos(ship, a.rotate(_flicker.uniform(90, 180))), 2)
        for player in self.universe.player_ships:
            if isinstance(player.arsenal, PlayerArsenal) and player.health > 0:
                player.arsenal.current.draw(camera, player)
                self._draw_special_charge(camera, player, player.arsenal.special_charge)

    @staticmethod
    def _draw_special_charge(camera: Camera, player: PlayerShip, charge: float) -> None:
        """Draw a thin arc around the player that closes while the pulse recharges."""
        if charge >= 1:
            return
        center = camera._world_to_surface(player)  # noqa: SLF001
        radius = max(14, 36 * camera._zoom)  # noqa: SLF001
        rect = pygame.Rect(center.x - radius, center.y - radius, 2 * radius, 2 * radius)
        start = math.pi / 2
        pygame.draw.arc(camera._surface, Color(50, 110, 130), rect, start, start + math.tau * charge, 2)  # noqa: SLF001
