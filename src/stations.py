"""Friendly stations: docking, refuelling, repairs, defense turrets, and tugs that catch you.

The tug is what makes "burn everything and let them catch you" work: hail a station and it
launches a tug that matches your velocity (however fast you're going), docks with you and
transfers fuel. Hail again while it's attached and it tows you home instead.
"""

from __future__ import annotations

import math
import random
from enum import Enum, auto
from typing import TYPE_CHECKING

from pygame import Color
from pygame.math import Vector2 as Vec2

from autopilot import rendezvous_acceleration, steer
from physics import GRAVITATIONAL_CONSTANT, Disk, Pos, RotationState, ThrustState
from projectiles import Bullet
from ship import BULLET_RELEASE_SPEED, Ship, ShipConfig
from weapons import Turret

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from camera import Camera
    from missions import Contract

STATION_COLOR = Color(120, 235, 170)
STATION_DARK = Color(40, 70, 70)
TUG_COLOR = Color(120, 230, 160)
STATION_BULLET_COLOR = Color(150, 255, 190)

STATION_RADIUS = 60.0
COMM_RANGE = 60_000.0  # Hail range for tugs
DOCK_SPEED = 40.0  # Max relative speed for docking
DOCK_MARGIN = 45.0  # Docking works within this distance of the station's surface
DEFENSE_RANGE = 5000.0
STATION_TURRET_COOLDOWN = 0.2
STATION_TURRET_SPREAD = 0.5
REFUEL_RATE = 2500.0  # delta-v per second while docked
STATION_REPAIR_RATE = 30.0  # hull per second while docked

TUG_SIZE = 11.0
TUG_ACCEL = 330.0  # A bit stronger than the player's engine (~250)
TUG_FUEL = 24_000.0
TUG_TRANSFER_RATE = 1500.0  # delta-v per second
TUG_COOLDOWN = 8.0
TUG_DOCK_DISTANCE = 18.0
TUG_DOCK_SPEED = 30.0
TUG_RESERVE = 1500.0  # Fuel the tug keeps on top of what it needs to stop relative to its station
TUG_TOW_FACTOR = 0.6  # Towing a ship makes the tug accelerate slower
TUG_IDLE_TIME = 8.0  # How long a tug waits (after refuelling) for a tow request


def orbit_state(host: Disk, radius: float, phase: float, direction: int) -> tuple[Vec2, Vec2]:
    """Position and velocity (relative to `host`) of a circular orbit at `phase` degrees."""
    speed = math.sqrt(GRAVITATIONAL_CONSTANT * host.mass / radius)
    radial = Vec2(1, 0).rotate(phase)
    return radial * radius, radial.rotate(90 * direction) * speed


def sphere_mass(radius: float) -> float:
    """Mass of a Disk with this radius (Disks weigh as if they were spheres)."""
    return radius**3 * math.pi * 4 / 3


class Station(Disk):
    """A friendly station on a (kinematic) circular orbit around a planet or star."""

    def __init__(  # noqa: PLR0913
        self,
        host: Disk,
        *,
        orbit_radius: float,
        phase: float,
        name: str,
        direction: int = 1,
        is_home: bool = False,
    ) -> None:
        """Create a station orbiting `host`."""
        pos, vel = orbit_state(host, orbit_radius, phase, direction)
        super().__init__(host, pos, vel, STATION_RADIUS, STATION_COLOR)
        self.mass = math.inf  # Stations don't get pushed around by collisions
        self.host = host
        self.orbit_radius = orbit_radius
        self.phase = phase
        self.direction = direction
        self.angular_speed = math.degrees(
            math.sqrt(GRAVITATIONAL_CONSTANT * host.mass / orbit_radius**3)
        ) * direction
        self.name = name
        self.is_home = is_home

        self.tug: Tug | None = None
        self.tug_cooldown: float = 0.0
        self.turret = Turret(slew_rate=200)
        self.projectiles: list[Bullet] = []
        self.gun_cooldown: float = 0.0
        self.offers: list[Contract] = []
        self.spin = random.uniform(8, 14) * random.choice([-1, 1])
        self._blink = random.random()

    @property
    def dock_radius(self) -> float:
        """Distance from the center within which ships can dock."""
        return self.radius + DOCK_MARGIN

    def in_comm_range(self, other: Pos) -> bool:
        """Whether `other` can hail this station."""
        return self.distance_squared_to(other) < COMM_RANGE**2

    def step(self, dt: float, hostiles: Iterable[Ship] = ()) -> None:  # type: ignore[override]
        """Follow the orbit, run the defense turret."""
        self.phase += self.angular_speed * dt
        pos, vel = orbit_state(self.host, self.orbit_radius, self.phase, self.direction)
        self._snap_to(self.host, pos, vel)
        self.angle += self.spin * dt
        self._blink = (self._blink + dt) % 1.5
        self.tug_cooldown = max(0.0, self.tug_cooldown - dt)

        for projectile in self.projectiles:
            projectile.step(dt)

        target = None
        best = DEFENSE_RANGE**2
        for ship in hostiles:
            dist = self.distance_squared_to(ship)
            if dist < best:
                target, best = ship, dist
        self.turret.track(self, target, BULLET_RELEASE_SPEED, dt)
        self.gun_cooldown -= dt
        if self.turret.has_solution and self.gun_cooldown <= 0:
            direction = self.turret.direction().rotate(random.gauss(0, STATION_TURRET_SPREAD))
            self.projectiles.append(
                Bullet(self, direction * (self.radius + 8), direction * BULLET_RELEASE_SPEED, STATION_BULLET_COLOR)
            )
            self.gun_cooldown = STATION_TURRET_COOLDOWN
        self.gun_cooldown = max(self.gun_cooldown, -1.0)

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a rotating ring station."""
        s = camera.cosmetic_scale(self.radius, 10)
        r = self.radius * s
        base = color or self.color
        camera.draw_glow(base.lerp(Color("black"), 0.6), self, r * 2.2)
        ring_width = max(2, round(r * 0.16 * camera.zoom))
        for i in range(4):
            spoke = Vec2(r, 0).rotate(self.angle + i * 90)
            camera.draw_segment(STATION_DARK.lerp(base, 0.4), self, Pos(self, spoke), max(1, ring_width // 2))
        camera.draw_circle(STATION_DARK.lerp(base, 0.5), self, r, ring_width)
        for i in range(4):
            direction = Vec2(1, 0).rotate(self.angle + 45 + i * 90)
            tangent = direction.rotate(90)
            center = direction * r
            module = [
                Pos(self, center + direction * r * 0.14 + tangent * r * 0.22),
                Pos(self, center + direction * r * 0.14 - tangent * r * 0.22),
                Pos(self, center - direction * r * 0.14 - tangent * r * 0.22),
                Pos(self, center - direction * r * 0.14 + tangent * r * 0.22),
            ]
            camera.draw_polygon(base.lerp(Color("white"), 0.15) if i % 2 else base, module)
        camera.draw_circle(base.lerp(Color("white"), 0.3), self, r * 0.28)
        if self._blink < 0.2:  # noqa: PLR2004
            for i, light in enumerate((Color(255, 80, 80), Color(80, 255, 120))):
                camera.draw_glow(light, Pos(self, Vec2(r * 1.1, 0).rotate(self.angle + 180 * i)), r * 0.35)
        for projectile in self.projectiles:
            projectile.draw(camera)


def dock(ship: Ship, station: Station) -> None:
    """Attach `ship` to `station`."""
    offset = ship.pos_relative_to(station)
    if offset == Vec2(0, 0):
        offset = Vec2(1, 0)
    offset.scale_to_length(station.radius + ship.radius + 6)
    ship.docked_to = station
    ship.dock_offset = offset
    ship.thrust_state = ThrustState.NONE
    ship.crew.recall()


def can_dock(ship: Ship, station: Station) -> bool:
    """Whether `ship` is close and slow enough (relative to `station`) to dock."""
    return (
        ship.distance_squared_to(station) < (station.dock_radius + ship.radius) ** 2
        and ship.vel_relative_to(station).length_squared() < DOCK_SPEED**2
    )


class TugState(Enum):
    """What a tug is doing."""

    OUTBOUND = auto()  # Flying to its client, matching velocity
    SERVICING = auto()  # Attached to its client, transferring fuel
    TOWING = auto()  # Towing its client to the station
    RETURNING = auto()  # Flying back to the station
    DONE = auto()  # Back home; the universe removes it


class Tug(Ship):
    """A station's tug: catches a ship at any speed, refuels it, and can tow it home."""

    _SHIP_COLOR = TUG_COLOR
    _PROJECTILE_COLOR = None
    MAX_FUEL = TUG_FUEL
    THRUST = TUG_ACCEL * sphere_mass(TUG_SIZE)
    ROTATION_THRUST = Ship.ROTATION_THRUST * (TUG_SIZE / 10) ** 5 * 1.3

    def __init__(self, station: Station, client: Ship, say: Callable[[str], None] | None = None) -> None:
        """Launch a tug from `station` toward `client`."""
        direction = client.pos_relative_to(station)
        direction = direction.normalize() if direction != Vec2(0, 0) else Vec2(1, 0)
        super().__init__(station, ShipConfig(relative_pos=direction * (station.radius + 25), size=TUG_SIZE, crew=2))
        self.angle = math.degrees(math.atan2(direction.y, direction.x))
        self.station = station
        self.client = client
        self.state = TugState.OUTBOUND
        self.name = f"{station.name} tug"
        self.transfer_done = False
        self.tow_requested = False
        self._idle = 0.0
        self._say = say or (lambda _msg: None)

    def reserve(self) -> float:
        """Fuel the tug keeps for itself: enough to stop relative to its station, plus margin."""
        return self.vel_relative_to(self.station).length() + TUG_RESERVE

    def request_tow(self) -> bool:
        """Ask the tug to tow its client home. Only possible while attached."""
        if self.state == TugState.SERVICING:
            self.tow_requested = True
            return True
        return False

    def _contact_distance(self) -> float:
        return self.radius + self.client.radius + 4

    def _release(self, message: str | None = None) -> None:
        if self.docked_to is self.client:
            self.docked_to = None
        if self.client.docked_to is self:
            self.client.docked_to = None
        self.thrust_multiplier = 1.0
        self.state = TugState.RETURNING
        if message:
            self._say(message)

    def step(self, dt: float) -> None:
        """Run the tug's autopilot, then physics."""
        match self.state:
            case TugState.OUTBOUND:
                self._outbound()
            case TugState.SERVICING:
                self._service(dt)
            case TugState.TOWING:
                self._tow()
            case TugState.RETURNING:
                self._return()
            case TugState.DONE:
                self.thrust_state = ThrustState.NONE
        super().step(dt)

    def _client_gone(self) -> bool:
        return not self.client.alive or isinstance(self.client.docked_to, Station)

    def _outbound(self) -> None:
        if self._client_gone():
            self._release(f"{self.name}: no longer needed, returning.")
            return
        rel_pos = self.client.pos_relative_to(self)
        rel_vel = self.client.vel_relative_to(self)
        contact = self._contact_distance()
        if rel_pos.length() < contact + TUG_DOCK_DISTANCE and rel_vel.length() < TUG_DOCK_SPEED:
            self.state = TugState.SERVICING
            self.docked_to = self.client
            self.dock_offset = -rel_pos.normalize() * contact if rel_pos != Vec2(0, 0) else Vec2(contact, 0)
            self.thrust_state = ThrustState.NONE
            self._say(f"{self.name}: docked, transferring fuel.")
            return
        accel = rendezvous_acceleration(rel_pos, rel_vel, self.max_acceleration(), standoff=contact, gain=0.45)
        steer(self, accel, deadband=4.0)

    def _service(self, dt: float) -> None:
        self.thrust_state = ThrustState.NONE
        self.rotation_state = RotationState.NONE
        if self._client_gone() or self.client.engine_acceleration > 0:
            self._release(f"{self.name}: released.")
            return
        transfer = min(
            TUG_TRANSFER_RATE * dt, self.client.max_fuel - self.client.fuel, max(0.0, self.fuel - self.reserve())
        )
        self.client.fuel += transfer
        self.fuel -= transfer
        if transfer <= 0:
            if not self.transfer_done:
                self.transfer_done = True
                self._say(f"{self.name}: refuelling complete. Hail again for a tow to {self.station.name}.")
            self._idle += dt
        if self.tow_requested:
            self.docked_to = None
            self.client.docked_to = self
            self.client.dock_offset = self.client.pos_relative_to(self)
            self.state = TugState.TOWING
            self.thrust_multiplier = TUG_TOW_FACTOR
            self._say(f"{self.name}: tow engaged, heading for {self.station.name}. Thrust to release.")
        elif self._idle > TUG_IDLE_TIME:
            self._release(f"{self.name}: returning to {self.station.name}.")

    def _tow(self) -> None:
        if not self.client.alive or self.client.docked_to is not self:
            self._release(f"{self.name}: tow released.")
            return
        rel_pos = self.station.pos_relative_to(self)
        rel_vel = self.station.vel_relative_to(self)
        standoff = self.station.radius + 2 * self.client.radius + self.radius + 20
        if rel_pos.length() < standoff + 40 and rel_vel.length() < TUG_DOCK_SPEED:
            self.client.docked_to = None
            dock(self.client, self.station)
            self._release(f"{self.name}: you're docked at {self.station.name}.")
            return
        accel = rendezvous_acceleration(rel_pos, rel_vel, self.max_acceleration(), standoff=standoff, gain=0.4)
        steer(self, accel, deadband=4.0)

    def _return(self) -> None:
        rel_pos = self.station.pos_relative_to(self)
        rel_vel = self.station.vel_relative_to(self)
        standoff = self.station.radius + self.radius + 10
        if rel_pos.length() < standoff + 30 and rel_vel.length() < DOCK_SPEED:
            self.state = TugState.DONE
            self.thrust_state = ThrustState.NONE
            return
        accel = rendezvous_acceleration(rel_pos, rel_vel, self.max_acceleration(), standoff=standoff, gain=0.45)
        steer(self, accel, deadband=4.0)

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw the tug with a docking clamp."""
        super().draw(camera, color)
        if self.state in {TugState.SERVICING, TugState.TOWING}:
            camera.draw_segment(Color(200, 255, 220), self, self.client, 2)
