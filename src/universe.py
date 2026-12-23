"""A collection of celestial objects, forming a Universe."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from itertools import chain
from typing import TYPE_CHECKING, TypeVar

import pygame
from pygame import Color
from pygame.math import Vector2 as Vec2

import graphics
from crew import CrewState, FloatingCrew
from physics import GRAVITATIONAL_CONSTANT, Disk, Particle, Pos, PosVel
from profiler import global_profiler
from projectiles import PROJECTILE_LIFETIME, Missile, Rocket
from ship import BulletEnemy, EnemyConfig, PlayerConfig, PlayerShip
from stations import (
    REFUEL_RATE,
    STATION_REPAIR_RATE,
    Station,
    Tug,
    TugState,
    can_dock,
    dock,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

    from camera import Camera
    from missions import Pickup
    from projectiles import Bullet
    from ship import Ship

GENERAL_PLANET_RADIUS_PMR = 1.55  # Makes Planets smaller
SIGMA_PLANET_RADIUS = 0.24
ORBIT_CORRELATION_FACTOR = 0.05
ORBIT_GAP = 1.15  # Minimum spacing between neighbouring orbits, relative to the sum of the planets' radii
STATION_FRAME_RANGE = 4000.0  # Near a station, speeds are shown relative to it
CREW_RESCUE_DISTANCE = 25.0
CREW_RESCUE_SPEED = 40.0
DOCK_SLOT_ANGLES = (0.0, 40.0, -40.0, 80.0, -80.0)  # Where docked ships sit, relative to "away from the planet"
CREW_RESCUE_MIN_AGE = 1.5  # Someone who was just thrown off can't be "rescued" in the same instant
KILL_BOUNTY = 60
OWN_BULLET_GRACE = 0.5  # Seconds before a ship can be hit by its own bullets

PLANET_NAMES = [
    "Aster", "Brin", "Calyx", "Doro", "Eos", "Fenn", "Gael", "Hesper", "Ixion", "Jorvik", "Kael", "Lumen",
    "Maro", "Nox", "Orrin", "Pell", "Quill", "Rho", "Sable", "Tarn", "Umber", "Vale", "Wyn", "Xeno",
    "Yarrow", "Zephyr", "Cinder", "Halcyon", "Ember", "Tethys",
]  # fmt: skip


class Star(Disk):
    """A stationary disk."""

    def __init__(self, relative_to: PosVel, relative_pos: Vec2, radius: float) -> None:
        """Create a new star."""
        star_color = Color(random.randint(235, 255), random.randint(170, 230), random.randint(60, 140))
        super().__init__(relative_to, relative_pos, Vec2(0, 0), radius, star_color)
        self.name = "the star"

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw the star with a corona."""
        base = color or self.color
        camera.draw_glow(base.lerp(Color("black"), 0.35), self, self.radius * 3.0)
        camera.draw_glow(base, self, self.radius * 1.45)
        camera.draw_circle(base.lerp(Color("white"), 0.35), self, self.radius)
        camera.draw_circle(base.lerp(Color("white"), 0.75), self, self.radius * 0.82)


@dataclass(kw_only=True)
class PlanetConfig:
    """Configuration for a planet.

    Attributes:
        relative_pos (Vec2): Relative position of the planet
        relative_vel (Vec2): Relative velocity of the planet
        radius (float): Radius of the planet

    """

    relative_pos: Vec2
    relative_vel: Vec2 = field(default_factory=lambda: Vec2(0, 0))
    radius: float


class Planet(Disk):
    """A planet. It moves (orbits), and attracts things that come close."""

    def __init__(self, relative_to: PosVel, config: PlanetConfig) -> None:
        """Create a new Planet."""
        color = Color(0, 0, 0)
        color.hsva = (random.uniform(0, 360), random.uniform(20, 65), random.uniform(55, 90), 100)
        super().__init__(relative_to, config.relative_pos, config.relative_vel, config.radius, color)
        self.atmosphere = self.color.lerp(Color(120, 180, 255), 0.5)
        self.light: Pos | None = None  # The star, for shading

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw the planet lit from the star's direction."""
        base = color or self.color
        r = self.radius
        camera.draw_glow(self.atmosphere.lerp(Color("black"), 0.75), self, r * 1.3)
        if self.light is None:
            camera.draw_circle(base, self, r)
            return
        to_light = self.light.pos_relative_to(self)
        to_light = to_light.normalize() if to_light != Vec2(0, 0) else Vec2(1, 0)
        side = to_light.rotate(90)
        camera.draw_circle(base.lerp(graphics.SPACE_BLACK, 0.78), self, r)
        n = 18
        angles = [math.radians(-90 + 180 * i / n) for i in range(n + 1)]
        # Soft terminator: a thin half-ellipse on the night side
        camera.draw_polygon(
            base.lerp(graphics.SPACE_BLACK, 0.5),
            [Pos(self, -to_light * math.cos(a) * r * 0.22 + side * math.sin(a) * r) for a in angles],
        )
        # Day side
        camera.draw_polygon(base, [Pos(self, to_light * math.cos(a) * r + side * math.sin(a) * r) for a in angles])
        camera.draw_circle(base.lerp(Color("white"), 0.12), Pos(self, to_light * r * 0.45), r * 0.4)
        camera.draw_circle(self.atmosphere, self, r, max(1, round(r * camera.zoom * 0.025)))


type PlanetChunk = tuple[int, int]


@dataclass
class Flash:
    """A short-lived glow, e.g. an explosion."""

    pos: PosVel
    radius: float
    color: Color
    lifetime: float
    age: float = 0.0


T = TypeVar("T", bound=BulletEnemy)


class Universe:
    """A collection of celestial objects, forming a Universe.

    Its width is size.x, its height is size.y.
    Coordinates are implicitly zero-based.
    """

    def __init__(self, star_size: float | None, max_nonstar_size: float) -> None:
        """Create a new universe that can have one star at the center.

        If star_size is None, the universe will have no star, otherwise it will have a star of size star_size.

        Assumes every planet and ship has an axis-aligned-bounding-box
        of size at most max_nonstar_size. For disks, that means their diameter must not
        exceed max_nonstar_size. If violated, collision-detection may ignore large objects.
        A smaller max_nonstar_size speeds up collision-detection, so choose the smallest value
        possible.

        If star_size is not None, raises a ValueError if it isn't finite and strictly positive.
        """
        self.max_nonstar_size = max_nonstar_size
        self.__star: PosVel | Star = PosVel._new_origin_and_only_use_this_if_you_really_know_what_you_are_doing()
        if star_size is not None:
            if not (math.isfinite(star_size) and star_size > 0):
                raise ValueError
            self.__star = Star(self.__star, Vec2(0, 0), star_size)

        self._player_ships: list[PlayerShip] = []
        self._enemy_ships: list[BulletEnemy] = []
        self._friendly_ships: list[Tug] = []
        self.stations: list[Station] = []
        self.pickups: list[Pickup] = []
        self.floating_crew: list[FloatingCrew] = []
        self.flashes: list[Flash] = []
        self.messages: list[tuple[str, Color]] = []
        self.time: float = 0.0

        def pobj_to_planet_chunk(pos: Pos) -> PlanetChunk:
            pos_in_universe = pos.pos_relative_to(self.__star) / max_nonstar_size
            return (math.floor(pos_in_universe.x), math.floor(pos_in_universe.y))

        self._pobj_to_planet_chunk: Callable[[Pos], PlanetChunk] = pobj_to_planet_chunk
        self._planet_chunks: dict[PlanetChunk, list[Planet]] = {}
        self._planet_list: list[Planet] = []

        self._particles: list[Particle] = []

    # -- accessors ------------------------------------------------------------
    @property
    def star(self) -> Star | None:
        """The universe's star, if it has one."""
        return self.__star if isinstance(self.__star, Star) else None

    @property
    def origin(self) -> PosVel:
        """The object everything is created relative to by default (the star, or an empty origin)."""
        return self.__star

    @property
    def planets(self) -> list[Planet]:
        """All planets."""
        return self._planet_list

    @property
    def player_ships(self) -> list[PlayerShip]:
        """All player ships (including destroyed ones)."""
        return self._player_ships

    @property
    def enemy_ships(self) -> list[BulletEnemy]:
        """All enemy ships."""
        return self._enemy_ships

    @property
    def friendly_ships(self) -> list[Tug]:
        """All friendly NPC ships (tugs)."""
        return self._friendly_ships

    def say(self, text: str, color: Color = graphics.HUD_TEXT) -> None:
        """Queue a message for the HUD."""
        self.messages.append((text, color))

    # -- adding things --------------------------------------------------------
    def add_player(self, ship_config: PlayerConfig, *, relative_to: None | PosVel = None) -> PlayerShip:
        """Add a player-ship from its config and return (a reference to) the created ship.

        If relative_to is None, the planet is created relative to the universe's star.
        """
        ship = PlayerShip(relative_to or self.__star, ship_config)
        self._player_ships.append(ship)
        return ship

    def add_enemy(self, ship_config: EnemyConfig, ship_type: type[T], *, relative_to: None | PosVel = None) -> T:
        """Add an enemy-ship from its config and return (a reference to) the created ship.

        If relative_to is None, the planet is created relative to the universe's star.
        """
        ship = ship_type(relative_to or self.__star, ship_config)
        self._enemy_ships.append(ship)
        return ship

    def add_planet(self, planet_config: PlanetConfig, *, relative_to: None | PosVel = None) -> Planet:
        """Add a planet from its config. Returns (a reference to) the created planet.

        If relative_to is None, the planet is created relative to the universe's star.
        Raises a ValueError if the planet's radius exceeds the max_nonstar_size.
        """
        if planet_config.radius * 2 > self.max_nonstar_size:
            raise ValueError
        planet = Planet(relative_to or self.__star, planet_config)
        planet.light = self.star
        taken = {p.name for p in self._planet_list}
        free = [n for n in PLANET_NAMES if n not in taken]
        planet.name = random.choice(free) if free else f"Planet {len(self._planet_list) + 1}"
        chunk = self._pobj_to_planet_chunk(planet)
        self._planet_chunks.setdefault(chunk, []).append(planet)
        self._planet_list.append(planet)
        return planet

    def add_station(self, station: Station) -> Station:
        """Add a (friendly) station."""
        self.stations.append(station)
        return station

    def add_pickup(self, pickup: Pickup) -> Pickup:
        """Add a pickup (cargo / escape pod)."""
        self.pickups.append(pickup)
        return pickup

    def add_planets(self, num_planets: int) -> list[Planet]:
        """Create num_planets orbiting a Disk, defaulting to the universe's star, with orbits that won't intersect.

        What the random variables do:
        - semi_major_axis - Determines the size of orbit of the planet
        - radius_planet   - Clear
        - eccentricity    - How elliptical the orbit is
        - true_anomaly    - Where along it's orbit it starts, as in near r_a or near r_p
        - orbit_direction - At what angle around the star it starts
        - planet_angle    - Does it go clockwise or anticlockwise

        What the function does:
        1. Starts with a minimum orbit radius (just beyond the star).
        2. For each planet, generates the random variables, then picks a semi-major axis such that
           the planet's periapsis clears the previous planet's apoapsis (orbits never cross)
        3. Calculate correct vel_planet and pos_planet based on these random variables to ensure a stable orbit
        4. Add Planet
        """
        if not isinstance(self.__star, Star):
            return []
        disk = self.__star
        planets = []
        current_min_r = disk.radius * 2
        specific_radius_pmr = math.log(disk.radius) - GENERAL_PLANET_RADIUS_PMR

        for _ in range(num_planets):
            # random variables
            eccentricity = random.betavariate(1, 15)
            radius_mu = specific_radius_pmr + ORBIT_CORRELATION_FACTOR * math.log(current_min_r)
            radius_planet = min(random.lognormvariate(radius_mu, SIGMA_PLANET_RADIUS), self.max_nonstar_size / 2)
            periapsis = (current_min_r + radius_planet * ORBIT_GAP) * random.uniform(1.0, 1.15)
            semi_major_axis = periapsis / (1 - eccentricity)
            true_anomaly = random.uniform(0, 2 * math.pi)
            orbit_direction = random.uniform(0, 2 * math.pi)
            planet_angle = random.choice([90, 270])

            # pos_planet
            r_initial = (semi_major_axis * (1 - eccentricity**2)) / (1 + eccentricity * math.cos(true_anomaly))
            radial_vector = Vec2(1, 0).rotate(math.degrees(true_anomaly + orbit_direction))
            pos_planet = radial_vector * r_initial

            # velocity_planet. The velocity is purely tangential, so r_initial becomes an apsis of the actual
            # orbit. The energy (and thus semi-major axis) is as intended, so the other apsis is 2a - r_initial,
            # and the actual orbit stays between a(1-e) and a(1+e): it can't cross its neighbours' orbits.
            total_specific_energy = -GRAVITATIONAL_CONSTANT * disk.mass / (2 * semi_major_axis)
            orbital_velocity = (2 * (GRAVITATIONAL_CONSTANT * disk.mass / r_initial + total_specific_energy)) ** 0.5
            tangential_vector = radial_vector.rotate(planet_angle)
            vel_planet = tangential_vector * orbital_velocity

            planet_config = PlanetConfig(relative_pos=pos_planet, relative_vel=vel_planet, radius=radius_planet)
            planets.append(self.add_planet(planet_config, relative_to=disk))

            # Next orbit starts beyond this planet's apoapsis
            r_a = semi_major_axis * (1 + eccentricity)
            current_min_r = r_a + radius_planet * ORBIT_GAP
        return planets

    # -- queries ----------------------------------------------------------------
    def _nearby_planets(self, pos: Pos) -> Iterator[Planet]:
        (x, y) = self._pobj_to_planet_chunk(pos)
        for i in range(-1, 2):
            for j in range(-1, 2):
                chunk = (x + i, y + j)
                yield from self._planet_chunks.get(chunk, [])

    def bodies(self) -> Iterator[Disk]:
        """All celestial bodies and stations."""
        if self.star is not None:
            yield self.star
        yield from self._planet_list
        yield from self.stations

    def nearest_body(self, pos: Pos) -> Disk | None:
        """Return the body (star, planet or station) whose surface is nearest to `pos`."""
        return min(self.bodies(), key=lambda body: body.surface_distance_to(pos), default=None)

    def find_nearest_object_to(self, pos: Pos) -> Disk | None:
        """Find the nearest object (planet, station, or star) to the given position (by surface distance)."""
        return self.nearest_body(pos)

    def dominant_body(self, pos: Pos) -> Disk | None:
        """Return the star or planet whose gravity at `pos` is strongest."""
        best, best_pull = None, -1.0
        for body in chain([self.star] if self.star is not None else [], self._planet_list):
            dist_squared = max(body.distance_squared_to(pos), body.radius**2)
            pull = body.mass / dist_squared
            if pull > best_pull:
                best, best_pull = body, pull
        return best

    def local_frame(self, pos: Pos) -> Disk | None:
        """Return the frame speeds are measured in: a nearby station, else the dominant body."""
        near_stations = [s for s in self.stations if s.surface_distance_to(pos) < STATION_FRAME_RANGE]
        if near_stations:
            return min(near_stations, key=lambda s: s.distance_squared_to(pos))
        return self.dominant_body(pos)

    def hostiles(self) -> list[BulletEnemy]:
        """Living enemy ships."""
        return [e for e in self._enemy_ships if e.alive]

    # -- physics ----------------------------------------------------------------
    def apply_gravity_to(self, pobj: Disk, dt: float) -> None:
        """Affect pobj by `self`'s entire gravity."""
        force_sum = Vec2(0, 0)

        if isinstance(self.__star, Star):
            force_sum += pobj.gravitational_force(self.__star)
            if isinstance(pobj, Planet):
                # Planets are "on rails" around the star, like in most space games: they are so heavy here
                # (up to ~10% of the star) that their mutual pulls would wreck the system within minutes.
                pobj.apply_force(force_sum, dt)
                return
        for disk in self._nearby_planets(pobj):
            force_sum += pobj.gravitational_force(disk)

        pobj.apply_force(force_sum, dt)

    @global_profiler.profile_method
    def apply_gravity(self, dt: float) -> None:
        """Apply gravity to all of `self`'s objects."""
        for pobj in chain(
            self._player_ships,
            self._enemy_ships,
            self._friendly_ships,
            self.pickups,
            self.floating_crew,
            *self._planet_chunks.values(),
        ):
            self.apply_gravity_to(pobj, dt)

    def _bounce_ship(self, ship: Ship, other: Disk, particles_on: Disk) -> None:
        damage = ship.bounce_disks(other)
        if damage is not None:
            dead = ship.suffer_damage(damage, shrapnel=False)
            self._report_crew_deaths(ship, dead)
            if damage > 0:
                ship.jolted = True
            self.create_particles_on_disk(particles_on, ship, 25, ship.color, 100)

    @global_profiler.profile_method
    def apply_bounce(self) -> None:
        """Run all bounce-interactions within `self`."""
        # Wrecks stay solid: a dead ship must not fall into a planet (where gravity would sling it away).
        ships: Sequence[Ship] = list(chain(self._player_ships, self._enemy_ships, self._friendly_ships))

        # Bounce ships
        for ix, ship in enumerate(ships):
            for other_ship in ships[ix + 1 :]:
                self._bounce_ship_pair(ship, other_ship)
            for body in chain(self._nearby_planets(ship), self.stations, self._star_list()):
                if ship.docked_to is not body:
                    self._bounce_ship(ship, body, body)

        # Bounce planets
        for planet in self._planet_list:
            # TODO: Could this be optimised by not checking all pairs of planets?
            for disk in self._nearby_planets(planet):
                planet.bounce_disks(disk)
            if isinstance(self.__star, Star):
                planet.bounce_disks(self.__star)

        # Loose objects bounce off planets too
        for loose in chain(self.pickups, self.floating_crew):
            for planet in self._nearby_planets(loose):
                loose.bounce_disks(planet)

    def _star_list(self) -> list[Star]:
        """Return the star in a list, or an empty list if there is no star."""
        return [self.__star] if isinstance(self.__star, Star) else []

    def _bounce_ship_pair(self, ship: Ship, other_ship: Ship) -> None:
        if ship.docked_to is other_ship or other_ship.docked_to is ship:
            return
        damage = ship.bounce_disks(other_ship)
        if damage is not None:
            ship.suffer_damage(damage, shrapnel=False)
            other_ship.suffer_damage(damage, shrapnel=False)
            if damage > 0:
                ship.jolted = other_ship.jolted = True
            self.create_particles_on_disk(ship, other_ship, 25, other_ship.color, 100)
            self.create_particles_on_disk(other_ship, ship, 25, ship.color, 100)

    def _report_crew_deaths(self, ship: Ship, dead: list) -> None:
        if dead and isinstance(ship, PlayerShip):
            names = ", ".join(m.name for m in dead)
            self.say(f"{names} killed by the impact while on EVA!", graphics.HUD_BAD)

    @global_profiler.profile_method
    def collide_bullets(self, dt: float = 0.0) -> None:  # noqa: C901
        """Run bullet-collision checks and damage ships as a result.

        Ships use a swept test, so fast bullets can't tunnel through them between two steps.
        """
        ships = [s for s in chain(self._player_ships, self._enemy_ships, self._friendly_ships) if s.alive]

        def projectile_check(projectile: Bullet, owner: PosVel) -> bool:  # noqa: C901
            """Check for collision and return whether the projectile should stay alive."""
            if projectile.is_expired() or (isinstance(self.__star, Star) and self.__star.intersects_disk(projectile)):
                return False
            for planet in self._nearby_planets(projectile):
                if planet.intersects_disk(projectile):
                    self.create_particles_on_disk(planet, projectile, 5, projectile.color, 250)
                    return False
            for station in self.stations:
                if station is not owner and station.swept_intersects_disk(projectile, dt):
                    self.create_particles_on_disk(station, projectile, 5, projectile.color, 150)
                    return False
            young = PROJECTILE_LIFETIME - projectile.lifetime < OWN_BULLET_GRACE
            for ship in ships:
                if ship is owner and young:
                    continue
                if ship.swept_intersects_disk(projectile, dt) if dt > 0 else ship.intersects_disk(projectile):
                    self.create_particle_cloud(ship, 60, ship.color, 150)
                    self.create_particle_cloud(projectile, 25, projectile.color, 300)
                    dead = ship.suffer_damage(projectile.DAMAGE)
                    ship.last_hit_by = owner
                    if dead and isinstance(ship, PlayerShip):
                        names = ", ".join(m.name for m in dead)
                        self.say(f"{names} killed by shrapnel while on EVA!", graphics.HUD_BAD)
                    return False
                if (isinstance(projectile, Missile | Rocket)) and any(
                    other_projectile.distance_squared_to(projectile) < 10**2
                    for other_projectile in ship.projectiles
                    if other_projectile is not projectile
                ):
                    self.create_particle_cloud(projectile, 50, projectile.color, 200)
                    return False

            return True

        for shooter in chain(self._player_ships, self._enemy_ships, self._friendly_ships, self.stations):
            shooter.projectiles = [p for p in shooter.projectiles if projectile_check(p, shooter)]

    # -- interaction ------------------------------------------------------------
    def handle_input(self, keys: pygame.key.ScancodeWrapper) -> None:
        """Run input-logic for player-ships.

        `keys` is typically retreived using `pygame.key.get_pressed()`.
        """
        for player_ship in self._player_ships:
            player_ship.handle_input(keys)

    def tug_for(self, ship: Ship) -> Tug | None:
        """Return the tug currently servicing `ship`, if any."""
        for tug in self._friendly_ships:
            if tug.client is ship and tug.state != TugState.DONE:
                return tug
        return None

    def request_tug(self, ship: Ship) -> None:
        """Hail the nearest friendly station: launch a tug to catch and refuel `ship`, or ask for a tow."""
        tug = self.tug_for(ship)
        if tug is not None:
            if tug.state == TugState.SERVICING:
                if tug.request_tow():
                    self.say(f"{tug.name}: copy, preparing tow.", graphics.FRIENDLY)
            elif tug.state == TugState.OUTBOUND:
                self.say(f"{tug.name}: on our way, {graphics.format_distance(tug.distance_to(ship))} out.")
            elif tug.state == TugState.TOWING:
                self.say(f"{tug.name}: already towing you. Thrust to release.")
            else:
                self.say(f"{tug.name}: returning to base, hail again in a moment.")
            return
        if isinstance(ship.docked_to, Station):
            self.say("You're docked. No tug needed.")
            return
        in_range = [s for s in self.stations if s.in_comm_range(ship)]
        if not in_range:
            self.say("No friendly station in comm range.", graphics.HUD_WARN)
            return
        available = [s for s in in_range if s.tug is None and s.tug_cooldown <= 0]
        if not available:
            self.say("All tugs in range are busy. Try again shortly.", graphics.HUD_WARN)
            return
        station = min(available, key=lambda s: s.distance_squared_to(ship))
        tug = Tug(station, ship, say=lambda msg: self.say(msg, graphics.FRIENDLY))
        station.tug = tug
        self._friendly_ships.append(tug)
        self.say(f"{station.name}: tug launched, matching your velocity. Hold steady.", graphics.FRIENDLY)

    def _undock(self, ship: PlayerShip) -> None:
        anchor = ship.docked_to
        ship.docked_to = None
        ship.undock_requested = False
        if anchor is not None:
            away = ship.pos_relative_to(anchor)
            if away != Vec2(0, 0):
                ship._add_vel(away.normalize() * 15)  # noqa: SLF001
        ship.dock_cooldown = 3.0

    def _update_docking(self, dt: float) -> None:
        for ship in self._player_ships:
            if not ship.alive:
                continue
            if ship.undock_requested and ship.docked_to is not None:
                self._undock(ship)
            ship.undock_requested = False
            ship.dock_cooldown = max(0.0, ship.dock_cooldown - dt)
            if ship.docked_to is None and ship.dock_cooldown <= 0:
                for station in self.stations:
                    if can_dock(ship, station):
                        dock(ship, station)
                        ship.autopilot = None
                        ship.undock_cooldown = 1.0
                        self.say(f"Docked at {station.name}. Refuelling and repairing.", graphics.FRIENDLY)
                        if ship.career is not None:
                            for msg in ship.career.on_docked(station):
                                self.say(msg, graphics.HUD_GOLD)
                        break
            if isinstance(ship.docked_to, Station):
                ship.fuel = min(ship.max_fuel, ship.fuel + REFUEL_RATE * dt)
                ship.max_repair_health = min(ship.max_health, ship.max_repair_health + STATION_REPAIR_RATE * dt)
                ship.health = min(ship.max_repair_health, ship.health + STATION_REPAIR_RATE * dt)

    def apply_attachments(self) -> None:
        """Rigidly attach docked/towed ships. Stations first, then things attached to ships."""
        attached = [s for s in chain(self._player_ships, self._friendly_ships) if s.docked_to is not None]
        attached.sort(key=lambda s: 0 if isinstance(s.docked_to, Station) else 1)
        slots: dict[Station, int] = {}
        for ship in attached:
            anchor = ship.docked_to
            if anchor is None:
                continue
            if isinstance(anchor, Station):
                # Docked ships sit on the station's outer side, nose pointing away from the planet it orbits,
                # so "forward" always undocks into open space.
                slot = slots.get(anchor, 0)
                slots[anchor] = slot + 1
                outward = anchor.pos_relative_to(anchor.host)
                outward = outward.normalize() if outward != Vec2(0, 0) else Vec2(1, 0)
                direction = outward.rotate(DOCK_SLOT_ANGLES[slot % len(DOCK_SLOT_ANGLES)])
                ship.dock_offset = direction * (anchor.radius + ship.radius + 6)
                ship.angle = math.degrees(math.atan2(direction.y, direction.x))
                ship.angular_velocity = 0.0
            ship._snap_to(anchor, ship.dock_offset, Vec2(0, 0))  # noqa: SLF001

    def _spawn_floating_crew(self) -> None:
        for ship in chain(self._player_ships, self._enemy_ships):
            for member in ship.thrown_crew:
                offset = Vec2(0, 0)
                offset.from_polar((ship.radius + 2, ship.angle + member.hull_angle))
                drift = Vec2(random.uniform(-8, 8), random.uniform(-8, 8))
                self.floating_crew.append(FloatingCrew(ship, offset, drift, member, ship))
                if isinstance(ship, PlayerShip):
                    msg = f"{member.name} was thrown off the hull! Match velocity to pick them up."
                    self.say(msg, graphics.HUD_BAD)
            ship.thrown_crew.clear()

    def _rescue_crew(self) -> None:
        survivors = []
        for floating in self.floating_crew:
            if not floating.alive:
                if isinstance(floating.owner, PlayerShip):
                    self.say(f"{floating.member.name}'s suit ran out of oxygen.", graphics.HUD_BAD)
                continue
            rescuer = next(
                (
                    s
                    for s in chain(self._player_ships, self._friendly_ships)
                    if s.alive
                    and floating.age > CREW_RESCUE_MIN_AGE
                    and s.surface_distance_to(floating) < CREW_RESCUE_DISTANCE
                    and floating.vel_relative_to(s).length_squared() < CREW_RESCUE_SPEED**2
                ),
                None,
            )
            if rescuer is None:
                survivors.append(floating)
                continue
            member = floating.member
            owner = floating.owner
            if rescuer is owner or isinstance(rescuer, Tug):
                member.state = CrewState.ENTERING
                member.timer = 1.0
                if rescuer is not owner and isinstance(owner, PlayerShip):
                    # The tug brings them home; they'll be back aboard when you next dock.
                    member.state = CrewState.INSIDE
                self.say(f"{member.name} is back aboard.", graphics.FRIENDLY)
            elif isinstance(rescuer, PlayerShip) and isinstance(owner, PlayerShip):
                owner.crew.members.remove(member)
                rescuer.crew.members.append(member)
                member.state = CrewState.ENTERING
                member.timer = 1.0
                self.say(f"{rescuer.name} picked up {member.name}.", graphics.FRIENDLY)
        self.floating_crew = survivors

    def explode(self, ship: Ship) -> None:
        """Blow up `ship` with particles and a flash."""
        self.create_particle_cloud(ship, 160, ship.color, 220)
        self.create_particle_cloud(ship, 90, Color(255, 170, 60), 380)
        for _ in range(14):
            vel = Vec2(0, 0)
            vel.from_polar((random.uniform(40, 220), random.uniform(0, 360)))
            self._particles.append(Particle(ship, Vec2(0, 0), vel, ship.color.lerp(Color("white"), 0.3), 4.0, 2.5))
        self.flashes.append(Flash(PosVel(ship, Vec2(0, 0), Vec2(0, 0)), ship.radius * 9, Color(255, 200, 120), 0.7))

    @global_profiler.profile_method
    def step(self, dt: float) -> None:  # noqa: C901, PLR0912, PLR0915
        """Run the universe-logic, also for the object `self` contains."""
        self.time += dt

        # Planets first: stations follow them
        new_planet_chunks: dict[PlanetChunk, list[Planet]] = {}
        for planet in self._planet_list:
            planet.step(dt)
            new_chunk = self._pobj_to_planet_chunk(planet)
            new_planet_chunks.setdefault(new_chunk, []).append(planet)
        self._planet_chunks = new_planet_chunks

        hostiles = self.hostiles()
        for station in self.stations:
            station.step(dt, hostiles)

        # Ships
        for player_ship in self._player_ships:
            player_ship.update_closest_enemy(hostiles)
        for ship in chain(self._player_ships, self._enemy_ships, self._friendly_ships):
            ship.step(dt)
        for enemy in self._enemy_ships:
            enemy.update_closest_object(self._nearby_planets(enemy), self.star)

        for loose in chain(self.pickups, self.floating_crew):
            loose.step(dt)
        self._particles = [p for p in self._particles if p.step_and_survives(dt)]
        for flash in self.flashes:
            flash.age += dt
            flash.pos.step(dt)
        self.flashes = [f for f in self.flashes if f.age < f.lifetime]

        # Physics
        self.apply_gravity(dt)
        self.apply_bounce()
        self.collide_bullets(dt)

        # Crew, docking, contracts
        self._spawn_floating_crew()
        self._rescue_crew()
        self._update_docking(dt)
        for player in self._player_ships:
            if player.career is not None and player.alive:
                for msg in player.career.update(dt):
                    self.say(msg, graphics.HUD_GOLD)
            if player.autopilot_done:
                player.autopilot_done = False
                self.say("Velocity matched.", graphics.HUD_CYAN)

        # Remove destroyed / finished things
        survivors = []
        for enemy in self._enemy_ships:
            if enemy.alive:
                survivors.append(enemy)
                continue
            self.explode(enemy)
            killer = enemy.last_hit_by
            if isinstance(killer, PlayerShip) and killer.career is not None:
                killer.career.credits += KILL_BOUNTY
                killer.career.earned += KILL_BOUNTY
                self.say(f"{enemy.name} destroyed. +{KILL_BOUNTY} cr", graphics.HUD_GOLD)
            else:
                self.say(f"{enemy.name} destroyed.", graphics.HUD_MUTED)
        self._enemy_ships = survivors

        remaining_tugs = []
        for tug in self._friendly_ships:
            if tug.state == TugState.DONE or not tug.alive:
                if not tug.alive:
                    self.explode(tug)
                    self.say(f"{tug.name} was destroyed!", graphics.HUD_BAD)
                    if tug.client.docked_to is tug:
                        tug.client.docked_to = None
                    tug.station.tug_cooldown = 60.0
                tug.station.tug = None
                tug.station.tug_cooldown = max(tug.station.tug_cooldown, 8.0)
            else:
                remaining_tugs.append(tug)
        self._friendly_ships = remaining_tugs

        self.pickups = [p for p in self.pickups if not p.collected]

        for player in self._player_ships:
            if not player.alive and not player.wrecked:
                player.wrecked = True
                player.docked_to = None
                self.explode(player)
                self.say(f"{player.name}'s ship was destroyed.", graphics.HUD_BAD)
            player.crew.remove_dead()

        self.apply_attachments()

    # -- effects ----------------------------------------------------------------
    def create_particles_on_disk(self, disk: Disk, projected_from: Pos, n: int, color: Color, blast_vel: float) -> None:
        """Create `n` particles on the disk's surface.

        `projected_from` is projected onto `disk`'s surface, with velocity randomly sampled to face
        away from `disk` with max-length `blast_vel` in addition to `disk`'s current velocity.
        Colors are randomly sampled from interpolation
        between `disk.color` and `color`.

        The particles' lifetime is randomly sampled from (0.5, 1.0).

        If pos is exactly on disk's center, nothing happens.
        """
        delta = projected_from.pos_relative_to(disk)
        if delta == Vec2(0, 0):
            return
        delta_normalized = delta.normalize()
        projected_relative_to_center = delta_normalized * disk.radius
        for _ in range(n):
            random_lifetime = random.uniform(0.5, 1.0)
            random_angle = random.uniform(-90.0, 90.0)
            random_vel = delta_normalized.rotate(random_angle) * blast_vel * random.random()
            random_color = disk.color.lerp(color, random.random())
            self._particles.append(
                Particle(disk, projected_relative_to_center, random_vel, random_color, random_lifetime)
            )

    def create_particle_cloud(self, source: PosVel, n: int, color: Color, blast_vel: float) -> None:
        """Create `n` particles forming a blast-cloud around pos.

        Particles' velocity are spherically sampled with length between 0 and blast_vel, added
        to `initial_vel`.

        The particles' lifetime is randomly sampled from (1.0, 2.0).
        """
        angle = random.random() * 360
        for _ in range(n):
            random_lifetime = random.lognormvariate(0.4, 0.3)
            random_vel = Vec2(0, 0)
            random_vel.from_polar(
                (blast_vel * random.lognormvariate(0.3, 0.4), angle + random.normalvariate(0.0, 80.0))
            )
            self._particles.append(Particle(source, Vec2(0, 0), random_vel, color, random_lifetime, 1.2))

    # -- drawing ----------------------------------------------------------------
    @global_profiler.profile_method
    def draw_orbits(self, camera: Camera) -> None:
        """Draw faint orbit circles of the planets around the star."""
        if self.star is None:
            return
        for planet in self._planet_list:
            camera.draw_circle(graphics.ORBIT_LINE, self.star, planet.distance_to(self.star), 1)

    @global_profiler.profile_method
    def draw(self, camera: Camera) -> None:
        """Draw all of `self` on `camera`."""
        self.draw_orbits(camera)
        if isinstance(self.__star, Star):
            self.__star.draw(camera)
        for obj in chain(self._planet_list, self.stations, self.pickups, self.floating_crew):
            obj.draw(camera)
        for ship in chain(self._friendly_ships, self._enemy_ships):
            ship.draw(camera)
        for player in self._player_ships:
            if player.alive:
                player.draw(camera)
            else:
                for projectile in player.projectiles:
                    projectile.draw(camera)
        for particle in self._particles:
            particle.draw(camera)
        for flash in self.flashes:
            fade = 1 - flash.age / flash.lifetime
            camera.draw_glow(flash.color, flash.pos, flash.radius * (0.5 + fade), min_px=10 * fade)
