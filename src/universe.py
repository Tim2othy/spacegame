"""A collection of celestial objects, forming a Universe."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from enum import Enum
from itertools import chain
from typing import TYPE_CHECKING, TypeVar

import pygame
from pygame import Color
from pygame.math import Vector2 as Vec2

from director import create_director
from effects import EffectSystem
from events import (
    BodyDestroyed,
    Boosted,
    EventBus,
    Explosion,
    GameStats,
    ProjectileHit,
    ShipBounced,
    ShipDestroyed,
    ShipSpawned,
    ShotFired,
)
from hazards import HazardSystem
from hud import HudSystem
from physics import GRAVITATIONAL_CONSTANT, Body, Disk, Particle, Pos, PosVel, SpatialGrid
from powerups import PowerupSystem
from profiler import global_profiler
from projectiles import Rocket
from ship import (
    RETARGET_INTERVAL,
    BulletEnemy,
    EnemyConfig,
    PlayerConfig,
    PlayerShip,
    Ship,
    ShipInputAbsolute,
    ShipInputTank,
)
from sounds import SoundSystem
from weapons import WeaponSystem

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from camera import Camera
    from projectiles import Bullet
    from systems import System

GENERAL_PLANET_RADIUS_PMR = 1.55  # Makes Planets smaller
SIGMA_PLANET_RADIUS = 0.24
ORBIT_CORRELATION_FACTOR = 0.05
ORBIT_CLEARANCE = 1.5  # How many of its radii a planet stays away from its neighbors' orbits
GRID_COLOR = Color("darkgreen")
RADIAL_LINE_SPACING = 1500
MAX_PARTICLES = 800
PROJECTILE_DRAW_MARGIN = 400.0  # In worldspace. Some projectiles draw long tracers
INTERCEPTION_RADIUS = 10.0
BOUNCE_LEEWAY = 50.0
EXPLOSION_PUSH = 150.0
PLANET_GRID_SECONDS = 0.05
"""How often to rebuild the grid for collisions between planets and projectiles."""
PLANET_GRID_LEEWAY = 100.0
"""How far planets may move in that time."""
MAX_CACHED_CHUNKS = 2000


class Star(Disk):
    """A stationary disk."""

    def __init__(self, relative_to: PosVel, relative_pos: Vec2, radius: float) -> None:
        """Create a new star."""
        star_color = Color(random.randint(200, 255), random.randint(150, 255), random.randint(0, 150))
        super().__init__(relative_to, relative_pos, Vec2(0, 0), radius, star_color)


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
    """A disk that doesn't exert gravitational force, and isn't stationary."""

    def __init__(self, relative_to: PosVel, config: PlanetConfig) -> None:
        """Create a new Planet."""
        color = Color(random.randint(50, 255), random.randint(50, 255), random.randint(50, 255))
        super().__init__(relative_to, config.relative_pos, config.relative_vel, config.radius, color)


type PlanetChunk = tuple[int, int]


class GameMode(Enum):
    """What kind of game to play. The values are shown in the menu."""

    CLASSIC = "Classic"
    SURVIVAL = "Survival"
    BATTLE = "Fleet battle"
    SPECTATE = "Spectate battle"


@dataclass
class UniverseOptions:
    """Options for creating pre-made universes.

    Attributes:
        small (bool): Whether the universe should be small
        splitscreen (bool): Whether there should be one or two players
        invincible (bool): Whether players should be invincible
        mode (GameMode): What kind of game to play
        hazards (bool): Whether there are asteroids, black holes, etc.
        sound (bool): Whether to play sounds

    """

    mode: GameMode = GameMode.SURVIVAL
    small: bool = False
    splitscreen: bool = False
    invincible: bool = False
    use_dvorak: bool = True
    use_tank_controls: bool = True
    hazards: bool = True
    sound: bool = True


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

        def pobj_to_planet_chunk(pos: Pos) -> PlanetChunk:
            pos_in_universe = pos.pos_relative_to(self.__star) / max_nonstar_size
            return (math.floor(pos_in_universe.x), math.floor(pos_in_universe.y))

        self._pobj_to_planet_chunk: Callable[[Pos], PlanetChunk] = pobj_to_planet_chunk
        self._planet_chunks: dict[PlanetChunk, list[Planet]] = {}
        self._nearby_chunks: dict[PlanetChunk, list[Planet]] = {}
        """Cache of all planets in a chunk or next to it. Emptied whenever a planet changes its chunk."""
        self._planet_grid: SpatialGrid[Disk] | None = None
        self._planet_grid_seconds: float = 0.0

        self._particles: list[Particle] = []
        self._orphaned_projectiles: list[Bullet] = []
        """Projectiles whose ship was destroyed."""

        self._destroyed_players: set[int] = set()

        self.bodies: list[Body] = []
        self.events = EventBus()
        self.stats = GameStats()
        self.time: float = 0.0
        self.time_scale: float = 1.0
        """The main loop runs the universe this much faster. Meant for short slow-motion effects."""
        self.systems: list[System] = []

    @property
    def star(self) -> Star | None:
        """The star at the center, if there is one."""
        return self.__star if isinstance(self.__star, Star) else None

    @property
    def origin(self) -> PosVel:
        """The center of the universe, for placing things relative to. Exists even if there's no star."""
        return self.__star

    @property
    def player_ships(self) -> list[PlayerShip]:
        """All player-ships."""
        return self._player_ships

    @property
    def ai_ships(self) -> list[BulletEnemy]:
        """All AI-ships, including the ones allied to the player."""
        return self._enemy_ships

    @property
    def ships(self) -> list[Ship]:
        """All ships."""
        return [*self._player_ships, *self._enemy_ships]

    @property
    def planets(self) -> list[Planet]:
        """All planets."""
        return list(chain(*self._planet_chunks.values()))

    def enemies_of_players(self) -> list[BulletEnemy]:
        """Return all AI-ships that are hostile to the player(s)."""
        if not self._player_ships:
            return []
        return [ship for ship in self._enemy_ships if ship.is_hostile_to(self._player_ships[0])]

    def add_system(self, system: System) -> None:
        """Add a system, which will be stepped and drawn from now on."""
        self.systems.append(system)

    def add_body(self, body: Body) -> None:
        """Add a destructible body."""
        self.bodies.append(body)

    @staticmethod
    def from_options(options: UniverseOptions) -> tuple[Universe, list[PlayerShip]]:
        """Create a universe from `options`."""
        star_size = 300 if options.small else 3000
        num_planets = 20 if options.small else 30

        # (This is a class-variable)
        ShipInput = ShipInputTank if options.use_tank_controls else ShipInputAbsolute

        universe = Universe(star_size, 1000)
        # The keys of dvorak() and wasd() overlap.
        use_dvorak = options.use_dvorak and not options.splitscreen
        player_input = ShipInput.dvorak() if use_dvorak else ShipInput.arrows()
        player_pos = 2 * Vec2(star_size + 100, star_size + 100)
        player_ships = [universe.add_player(PlayerConfig(relative_pos=player_pos, ship_input=player_input))]

        if options.splitscreen:
            second_config = PlayerConfig(relative_pos=Vec2(100, 0), ship_input=ShipInput.wasd())
            # TODO: fix color for second player color=Color("darkred")
            second_player = universe.add_player(second_config, relative_to=player_ships[0])
            player_ships.append(second_player)

        if options.invincible:
            for player in player_ships:
                player.health = float("inf")

        universe.add_planets(num_planets)

        universe.add_system(EffectSystem(universe))
        universe.add_system(WeaponSystem(universe))
        universe.add_system(PowerupSystem(universe))
        if options.hazards:
            universe.add_system(HazardSystem(universe))
        universe.add_system(create_director(universe, options.mode.value))
        if options.sound:
            universe.add_system(SoundSystem(universe))
        universe.add_system(HudSystem(universe))

        return universe, player_ships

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
        self.events.emit(ShipSpawned(ship))
        return ship

    def add_planet(self, planet_config: PlanetConfig, *, relative_to: None | PosVel = None) -> Planet:
        """Add a planet from its config. Returns (a reference to) the created planet.

        If relative_to is None, the planet is created relative to the universe's star.
        Raises a ValueError if the planet's radius exceeds the max_nonstar_size.
        """
        if planet_config.radius * 2 > self.max_nonstar_size:
            raise ValueError
        planet = Planet(relative_to or self.__star, planet_config)
        chunk = self._pobj_to_planet_chunk(planet)
        self._planet_chunks.setdefault(chunk, []).append(planet)
        self._nearby_chunks.clear()
        self._planet_grid = None
        return planet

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
        1. Starts with a minimum semi-major axis (just beyond the star).
        2. For each planet, picks a new slightly larger semi-major axis
        3. Generate the random variables for each planet
        4. Calculate correct vel_planet and pos_planet based on these random variables to ensure a stable orbit
        5. Add Planet
        """
        if not isinstance(self.__star, Star):
            return []
        disk = self.__star
        planets = []
        current_min_a = disk.radius * 2
        specific_radius_pmr = math.log(disk.radius) - GENERAL_PLANET_RADIUS_PMR

        for _ in range(num_planets):
            # random variables
            eccentricity = random.betavariate(1, 15)
            # Even this planet's periastron, a * (1-e), has to be further away than the previous planet's apastron.
            semi_major_axis = current_min_a / (1 - eccentricity) * random.uniform(1.0, 1.15)
            radius_mu = specific_radius_pmr + ORBIT_CORRELATION_FACTOR * math.log(semi_major_axis)
            radius_planet = min(random.lognormvariate(radius_mu, SIGMA_PLANET_RADIUS), self.max_nonstar_size / 2)
            semi_major_axis += ORBIT_CLEARANCE * radius_planet / (1 - eccentricity)
            true_anomaly = random.uniform(0, 2 * math.pi)
            orbit_direction = random.uniform(0, 2 * math.pi)
            planet_angle = random.choice([90, 270])

            # pos_planet
            r_initial = (semi_major_axis * (1 - eccentricity**2)) / (1 + eccentricity * math.cos(true_anomaly))
            radial_vector = Vec2(1, 0).rotate(math.degrees(true_anomaly + orbit_direction))
            pos_planet = radial_vector * r_initial

            # velocity_planet
            total_specific_energy = -GRAVITATIONAL_CONSTANT * disk.mass / (2 * semi_major_axis)
            orbital_velocity = (2 * (GRAVITATIONAL_CONSTANT * disk.mass / r_initial + total_specific_energy)) ** 0.5
            tangential_vector = radial_vector.rotate(planet_angle)
            vel_planet = tangential_vector * orbital_velocity

            planet_config = PlanetConfig(relative_pos=pos_planet, relative_vel=vel_planet, radius=radius_planet)
            planets.append(self.add_planet(planet_config, relative_to=disk))

            # Update current_min_a to just beyond this planet's apastron to avoid overlapping orbits:.
            r_a = semi_major_axis * (1 + eccentricity)
            current_min_a = r_a + ORBIT_CLEARANCE * radius_planet
        return planets

    def _nearby_planets(self, pos: Pos) -> Sequence[Planet]:
        center = self._pobj_to_planet_chunk(pos)
        nearby = self._nearby_chunks.get(center)
        if nearby is None:
            if len(self._nearby_chunks) >= MAX_CACHED_CHUNKS:
                self._nearby_chunks.clear()
            (x, y) = center
            chunks = [(x + i, y + j) for i in range(-1, 2) for j in range(-1, 2)]
            nearby = [planet for chunk in chunks for planet in self._planet_chunks.get(chunk, ())]
            self._nearby_chunks[center] = nearby
        return nearby

    def find_nearest_object_to(self, pos: Pos) -> PosVel | None:
        """Find the nearest object (planet, enemy ship, or star) to the given position."""
        min_dist = float("inf")
        nearest = None

        # Cloaked ships don't count, as the camera's zoom would give them away.
        visible_ships = (ship for ship in self._enemy_ships if ship.targetable)
        for item in chain(self._nearby_planets(pos), visible_ships):
            dist = item.distance_squared_to(pos)
            if dist < min_dist:
                min_dist = dist
                nearest = item
        if isinstance(self.__star, Star):
            dist = self.__star.distance_squared_to(pos)
            if dist < min_dist:
                min_dist = dist
                nearest = self.__star

        return nearest

    def apply_gravity_to(self, pobj: Disk, dt: float) -> None:
        """Affect pobj by `self`'s entire gravity."""
        force_sum = Vec2(0, 0)

        if isinstance(self.__star, Star):
            force_sum += pobj.gravitational_force(self.__star)
        for disk in self._nearby_planets(pobj):
            force_sum += pobj.gravitational_force(disk)

        pobj.apply_force(force_sum, dt)

    @global_profiler.profile_method
    def apply_gravity(self, dt: float) -> None:
        """Apply gravity to all of `self`'s objects."""
        for pobj in chain(self._player_ships, self._enemy_ships, self.bodies, *self._planet_chunks.values()):
            self.apply_gravity_to(pobj, dt)

    @global_profiler.profile_method
    def apply_bounce(self) -> None:
        """Run all bounce-interactions within `self`."""
        ships: Sequence[Ship] = [*self._player_ships, *self._enemy_ships]
        # Destroyed players still exist, but they're invisible, so nobody should bump into them. They only bounce off of
        # planets and the star, as the camera is still following them.
        wrecks = {id(ship) for ship in ships if ship.health <= 0}

        # Bounce ships. They're sorted by their left edge, so once one ship starts to the right of where another ends,
        # all the ones after it do, too.
        body_grid: SpatialGrid[Body] = SpatialGrid(
            self.__star, 300, max((ship.radius for ship in ships), default=0) + BOUNCE_LEEWAY
        )
        for body in self.bodies:
            body_grid.insert(body)

        edges = [(ship.pos_relative_to(self.__star).x - ship.radius, ix, ship) for ix, ship in enumerate(ships)]
        edges.sort()
        for ix, (left_edge, _, ship) in enumerate(edges):
            for other_left_edge, _, other_ship in edges[ix + 1 :]:
                # Bouncing shifts ships a bit, hence the leeway
                if other_left_edge > left_edge + 2 * ship.radius + BOUNCE_LEEWAY:
                    break
                if wrecks and (id(ship) in wrecks or id(other_ship) in wrecks):
                    continue
                damage = ship.bounce_disks(other_ship)
                if damage is not None:
                    ship.suffer_crash(damage)
                    other_ship.suffer_crash(damage)
                    self.create_particles_on_disk(ship, other_ship, 25, other_ship.color, 100)
                    self.create_particles_on_disk(other_ship, ship, 25, ship.color, 100)
                    self.events.emit(ShipBounced(ship, other_ship, damage))
                    self.events.emit(ShipBounced(other_ship, ship, damage))

            for planet in self._nearby_planets(ship):
                damage = ship.bounce_disks(planet)
                if damage is not None:
                    ship.suffer_crash(damage)
                    self.create_particles_on_disk(planet, ship, 25, ship.color, 100)
                    self.events.emit(ShipBounced(ship, planet, damage))

            if isinstance(self.__star, Star):
                damage = ship.bounce_disks(self.__star)
                if damage is not None:
                    ship.suffer_crash(damage)
                    self.create_particles_on_disk(self.__star, ship, 25, ship.color, 100)
                    self.events.emit(ShipBounced(ship, self.__star, damage))

            for body in body_grid.near(ship) if id(ship) not in wrecks else ():
                damage = ship.bounce_disks(body)
                if damage is not None:
                    self.create_particles_on_disk(body, ship, 10, ship.color, 100)
                    ship.suffer_crash(damage)
                    body.suffer_damage(damage, ship)
                    self.events.emit(ShipBounced(ship, body, damage))

        # Bounce bodies
        for body in self.bodies:
            for planet in self._nearby_planets(body):
                body.bounce_disks(planet)
            if isinstance(self.__star, Star):
                body.bounce_disks(self.__star)

        # Bounce planets
        for planet in chain(*self._planet_chunks.values()):
            # TODO: Could this be optimised by not checking all pairs of planets?
            for disk in self._nearby_planets(planet):
                planet.bounce_disks(disk)
            if isinstance(self.__star, Star):
                planet.bounce_disks(self.__star)

    @global_profiler.profile_method
    def collide_bullets(self, dt: float) -> None:
        """Run bullet-collision checks for the last `dt` seconds, and damage ships as a result."""
        origin = self.__star
        # Planets are slow and cover many cells, so don't start from scratch every time.
        self._planet_grid_seconds += dt
        if self._planet_grid is None or self._planet_grid_seconds > PLANET_GRID_SECONDS:
            self._planet_grid_seconds = 0.0
            self._planet_grid = SpatialGrid(origin, 500, 150 + PLANET_GRID_LEEWAY)
            for planet in chain(*self._planet_chunks.values()):
                self._planet_grid.insert(planet)
        planet_grid = self._planet_grid
        star = self.star
        star_reach_squared = (star.radius + 150) ** 2 if star is not None else 0.0
        target_grid: SpatialGrid[Ship | Body] = SpatialGrid(origin, 250, 150)
        for target in chain(self.ships, self.bodies):
            target_grid.insert(target)

        # Rockets and Missiles get destroyed by other projectiles, e.g. flares.
        projectile_grid: SpatialGrid[Bullet] = SpatialGrid(origin, 30, 0)
        owners = [*self.ships, None]
        homing = [p for ship in self.ships for p in ship.projectiles if isinstance(p, Rocket)]
        homing += [p for p in self._orphaned_projectiles if isinstance(p, Rocket)]
        if homing:
            for projectile in chain(self._orphaned_projectiles, *(ship.projectiles for ship in self.ships)):
                projectile_grid.insert_center(projectile)

        def projectile_check(projectile: Bullet) -> bool:
            """Check for collision and return whether the projectile should stay alive."""
            # Don't look at where the projectile would have been before it was fired: Inside of its owner.
            sweep = min(dt, projectile.age)
            if projectile.is_expired():
                projectile.on_expired(self)
                if projectile.BLAST_RADIUS > 0:
                    self.explode(projectile, projectile.BLAST_RADIUS, projectile.DAMAGE, projectile.owner)
                return False
            planets = planet_grid.near(projectile)
            if star is not None and star.distance_squared_to(projectile) < star_reach_squared:
                planets = (*planets, star)
            for planet in planets:
                if planet.swept_intersects_disk(projectile, sweep):
                    self.create_particles_on_disk(planet, projectile, 5, projectile.color, 250)
                    if projectile.BLAST_RADIUS > 0:
                        self.explode(projectile, projectile.BLAST_RADIUS, projectile.DAMAGE, projectile.owner)
                    return False
            for target in target_grid.near(projectile):
                if (
                    target.health <= 0
                    or id(target) in projectile.already_hit
                    or not target.swept_intersects_disk(projectile, sweep)
                ):
                    continue
                projectile.already_hit.add(id(target))
                if projectile.BLAST_RADIUS > 0:
                    self.explode(projectile, projectile.BLAST_RADIUS, projectile.DAMAGE, projectile.owner)
                else:
                    target.suffer_damage(projectile.DAMAGE, projectile.owner)
                if isinstance(target, Ship):
                    self.create_particle_cloud(target, 15, target.color, 150)
                    projectile.on_hit(self, target)
                    self.events.emit(ProjectileHit(target, projectile))
                else:
                    self.create_particles_on_disk(target, projectile, 5, projectile.color, 250)
                if not projectile.PIERCING:
                    return False
            if isinstance(projectile, Rocket) and any(
                other.distance_squared_to(projectile) < INTERCEPTION_RADIUS**2
                for other in projectile_grid.around(projectile)
                if other is not projectile and (other.owner is not projectile.owner or not isinstance(other, Rocket))
            ):
                self.create_particle_cloud(projectile, 25, projectile.color, 200)
                return False

            return True

        for owner in owners:
            if owner is None:
                self._orphaned_projectiles = [p for p in self._orphaned_projectiles if projectile_check(p)]
            else:
                owner.projectiles = [p for p in owner.projectiles if projectile_check(p)]

    def explode(
        self,
        source: PosVel,
        radius: float,
        damage: float,
        owner: Ship | None = None,
        *,
        color: Color | None = None,
        hurts_owner: bool = False,
    ) -> None:
        """Damage every ship and body within `radius` of `source`, less so further away, and push them outwards.

        Emits an `Explosion`-event. Use `damage=0` for purely cosmetic explosions.
        """
        self.events.emit(Explosion(source, radius, color or Color("orange")))
        self.create_particle_cloud(source, 30, color or Color("orange"), radius)
        if damage <= 0:
            return
        for target in [*self.ships, *self.bodies]:
            if target is source or target.health <= 0 or (target is owner and not hurts_owner):
                continue
            delta = target.pos_relative_to(source)
            distance = max(0.0, delta.length() - target.radius)
            if distance >= radius:
                continue
            strength = 1 - distance / radius
            target.suffer_damage(damage * max(0.25, strength), owner)
            if delta != Vec2(0, 0):
                target.add_impulse(delta.normalize() * strength * min(target.mass, 4200) * EXPLOSION_PUSH)

    def handle_input(self, keys: pygame.key.ScancodeWrapper) -> None:
        """Run input-logic for player-ships.

        `keys` is typically retreived using `pygame.key.get_pressed()`.
        """
        for player_ship in self._player_ships:
            player_ship.handle_input(keys)

    @global_profiler.profile_method
    def step(self, dt: float) -> None:
        """Run the universe-logic, also for the object `self` contains."""
        self.time += dt
        # Ship
        for player_ship in self._player_ships:
            player_ship.update_closest_enemy(self._enemy_ships)
        for ship in chain(self._player_ships, self._enemy_ships):
            ship.step(dt)
        for projectile in self._orphaned_projectiles:
            projectile.step(dt)
        for body in self.bodies:
            body.step(dt)

        # Copies, because on_step may add things
        for ship in self.ships:
            ship.on_step(self, dt)
            for projectile in list(ship.projectiles):
                projectile.on_step(self, dt)
            for projectile in ship.shots_fired:
                self.events.emit(ShotFired(ship, projectile))
            ship.shots_fired.clear()
            if ship.just_boosted:
                ship.just_boosted = False
                self.events.emit(Boosted(ship))
        for projectile in list(self._orphaned_projectiles):
            projectile.on_step(self, dt)
        for body in list(self.bodies):
            body.on_step(self, dt)

        for enemy in self._enemy_ships:
            enemy.retarget_timer -= dt
            if enemy.retarget_timer <= 0 or enemy.target.health <= 0:
                enemy.retarget_timer = RETARGET_INTERVAL
                enemy.retarget(self.ships)
            close_objects = self._nearby_planets(enemy)
            enemy.update_closest_object(close_objects, self.__star)

        # Planets
        new_planet_chunks: dict[PlanetChunk, list[Planet]] = {}
        for planets in self._planet_chunks.values():
            for planet in planets:
                planet.step(dt)
                new_chunk = self._pobj_to_planet_chunk(planet)
                new_planet_chunks.setdefault(new_chunk, []).append(planet)
        if new_planet_chunks != self._planet_chunks:
            self._planet_chunks = new_planet_chunks
            self._nearby_chunks.clear()

        self._particles = [p for p in self._particles[-MAX_PARTICLES:] if p.step_and_survives(dt)]

        # Physics
        self.apply_gravity(dt)
        self.apply_bounce()
        self.collide_bullets(dt)
        self._remove_destroyed()

        for system in self.systems:
            system.step(dt)

    def _remove_destroyed(self) -> None:
        """Remove everything without health, and tell everyone about it."""
        # Loop, because on_destroyed can destroy more things, e.g. via explosions.
        while dead_bodies := [body for body in self.bodies if body.health <= 0]:
            self.bodies = [body for body in self.bodies if body.health > 0]
            for body in dead_bodies:
                body.on_destroyed(self)
                self.events.emit(BodyDestroyed(body, body.last_attacker))
        while dead_ships := [ship for ship in self._enemy_ships if ship.health <= 0]:
            self._enemy_ships = [ship for ship in self._enemy_ships if ship.health > 0]
            for ship in dead_ships:
                self._destroy_ship(ship)
        for player in self._player_ships:
            if player.health <= 0 and id(player) not in self._destroyed_players:
                self._destroyed_players.add(id(player))
                self._destroy_ship(player)

    def _destroy_ship(self, ship: Ship) -> None:
        self._orphaned_projectiles += ship.projectiles
        ship.projectiles = []
        self.explode(ship, ship.radius * 8, 0, color=ship.color)
        ship.on_destroyed(self)
        self.events.emit(ShipDestroyed(ship, ship.last_attacker))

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
            random_lifetime = random.lognormvariate(1.5, 0.2)
            random_vel = Vec2(0, 0)
            random_vel.from_polar(
                (blast_vel * random.lognormvariate(0.3, 0.4), angle + random.normalvariate(0.0, 50.0))
            )
            self._particles.append(Particle(source, Vec2(0, 0), random_vel, color, random_lifetime))

    @global_profiler.profile_method
    def draw_background(self, camera: Camera) -> None:
        """Draw `self`'s parallaxing background on `camera`."""
        # TODO: Update this with respect to relativity.
        return
        # Store random_state. we're about to use random.seed() and want to use "normal" rng later.
        random_state = random.getstate()
        # TODO: Try caching star-chunks to their final on-screen locations.  # noqa: FIX002
        # If doing that, also optimise x_chunk_size for performance (via profiling) again.
        camera._surface.lock()  # noqa: SLF001
        camera_size = Vec2(camera._surface.get_size())  # noqa: SLF001
        x_chunk_size = 3500  # This value is profiling-optimised for non-cached star-chunks.
        y_chunk_size = x_chunk_size * camera_size.y / camera_size.x
        z_chunk_size = 1000
        z_chunk_min = 1  # star-depths are in [z_chunk_min*z_chunk_size, z_chunk_max*z_chunk_size)
        z_chunk_max = 5

        r"""
        In worldspace, we can imagine it like this (the y-dimension is not visible here):

                        camera                  worldspace_z = 0 * z_chunk_size
                          ╱╲
                         ╱  ╲
                        ╱    ╲
        ━━┯━━━━┯━━━━┯━━╱━┯p━━━╲━━━━┯━━━━┯━━━━┯━ worldspace_z = 1 * z_chunk_size
          │    │    │ ╱  │    │╲   │    │    │
          │    │    │╱   │    │ ╲  │    │    │
        ──┼────┼────╱────┼────┼──╲─┼────┼────┼─ worldspace_z = 2 * z_chunk_size
          │    │░░░╱│░░░░│░░░░│░░░╲│░░░░│    │
          │    │░░╱░│░░░░│░░░░│░░░░╲░░░░│    │
        ──┼────┼─╱──┼────┼────┼────┼╲───┼────┼─ worldspace_z = 3 * z_chunk_size
          │░░░░│╱░░░│░░░░│░░░░│░░░░│░╲░░│    │
          │░░░░╱░░░░│░░░░│░░░░│░░░░│░░╲░│    │
        ──┼───╱┼────┼────┼────┼────┼───╲┼────┼─ worldspace_z = 4 * z_chunk_size
          │  ╱ │    │    │    │    │    ╲    │


        (As this is a 2D-game, the z-dimension does not actually exist in worldspace, but
        it's helpful to imagine it)

        - p is the player-ship
        - The ━heavy━line━ (at worldspace_z = 1 * z_chunk_size) is the plane containing
          the player-ship, stars and planets
        - Here, z_chunk_min=2 and z_chunk_max=4.
        - The rectangular grid comprises the chunks. Each rectangle thus has height z_chunk_size,
          and width x_chunk_size.
        - The ░shaded░ rectangles are exactly the chunks that stars will be generated in.

        Given a fixed z, let's figure out how to generate all shaded chunks of that z-layer, i.e.
        all shaded chunks between z*z_chunk_size and (z+1)*z_chunk_size.
        For this, it suffices to figure out the x-position of where the camera's periphery (denoted
        by the two diagonal lines) crosses the (z+1)*z_chunk_size line, and round to the nearest chunk.

        For this, it suffices to know the points X1, X2 where the camera's periphery crosses the
        1*z_chunk_size line (so the plane containing the ship, stars, planet), because then
        the x-coordinates X1', X2' of the crossing-points with the (z+1)*z_chunk_size line are simply:
            X1' = camera_worldspace_center.x - (camera_worldspace_center.x - X1) * (z+1)
                = (z+1)*X1 - z*camera_worldspace_center.x
            X2' = camera_worldspace_center.x + (X2 - camera_worldspace_center.x) * (z+1)
                = (z+1)*X2 - z*camera_worldspace_center.x
        by the basic proportionality theorem.

        Figuring out X1, X2 is easy, though: They are simply the left and right
        worldspace-coordinates of the screen-edges.
        """  # noqa: RUF001

        # Topleft, bottomright
        camera_topleft_worldspace = camera.pos
        camera_bottomright_worldspace = camera.pos + camera_size / camera.zoom
        camera_center_worldspace = camera.pos + camera_size / (2 * camera.zoom)

        # Threshold for sampling poisson-stars. This is e^(-λ), where λ is the expected value of the
        # poisson-distribution. The poisson-distribution will determine the number of stars in one chunk,
        # so λ should be proportional to the volume of a chunk:
        poisson_threshold = math.exp(-1e-9 * x_chunk_size * y_chunk_size * z_chunk_size)

        # Iterate z-chunks back to front, so that stars in the front are drawn over stars in the back
        for z in range(z_chunk_max - 1, z_chunk_min - 1, -1):
            # Calculate X1', X2'
            x1 = (z + 1) * camera_topleft_worldspace.x - z * camera_center_worldspace.x
            x2 = (z + 1) * camera_bottomright_worldspace.x - z * camera_center_worldspace.x
            # Transfer them to chunks by dividing by x_chunk_size and rounding down.
            # We round down both because this only denotes the left edge of the chunk. The
            # Chunk will extend for one x_chunk_size further rightwards, and thus also include X2'.
            xstart = math.floor(x1 / x_chunk_size)
            xend = math.floor(x2 / x_chunk_size)
            # The +1 in the range is because python's range-ends are exclusive.
            for x in range(xstart, xend + 1):
                # Same calculations for y
                y1 = (z + 1) * camera_topleft_worldspace.y - z * camera_center_worldspace.y
                y2 = (z + 1) * camera_bottomright_worldspace.y - z * camera_center_worldspace.y
                # Transfer them to chunks by dividing by x_chunk_size and rounding down.
                # We round down both because this only denotes the left edge of the chunk. The
                # Chunk will extend for one x_chunk_size further rightwards, and thus also include X2'.
                ystart = math.floor(y1 / y_chunk_size)
                yend = math.floor(y2 / y_chunk_size)
                for y in range(ystart, yend + 1):
                    # Set the seed so that stars are always in the same positions for a given chunk
                    random.seed(z + x * z_chunk_max + y * 1_000 * z_chunk_max)

                    star_depths: list[float] = []
                    # Number of stars follows a poisson-distribution
                    p = random.random()
                    while p > poisson_threshold:
                        p *= random.random()
                        star_depths.append((z + random.random()) * z_chunk_size)

                    for star_depth in star_depths:
                        star_worldspace_xy_unparallax = Vec2(
                            (x + random.random()) * x_chunk_size, (y + random.random()) * y_chunk_size
                        )

                        """
                        For the parallax:

                                        camera                  worldspace_z = 0 * z_chunk_size
                                          ╱╲
                                         ╱  ╲
                                        ╱    ╲
                        ━━┯━━━━┯━━━━┯━━╱┅┅┅┅┅┅╲━━━━┯━━━━┯━━━━┯━ worldspace_z = 1 * z_chunk_size
                          │    │    │ ╱  │    │╲   │    │    │
                          │    │    │╱   │    │ ╲  │    │    │
                        ──┼────┼────╱────┼────┼──╲─┼────┼────┼─
                          │    │   ╱│    │    │   ╲│    │    │
                          │    │  ╱ │    │    │    ╲    │    │
                        ──┼────┼─╱──┼────┼────┼────┼╲───┼────┼─
                          │    │╱   │    │    │    │ ╲  │    │
                          │    ╱════╪════╪════╪════╪══╲ │    │  star_depth
                        ──┼───╱┼────┼────┼────┼────┼───╲┼────┼─
                          │  ╱ │    │    │    │    │    ╲    │


                        If you consider the set of all possible stars at depth = star_depth (this set is
                        the ═doubly═struck═line═), we want those stars to be visible on screen, i.e. we
                        want that set to be mapped to the ┅dashed┅line┅. We can do that by shrinking it
                        by the factor star_depth/z_chunk_size (again by the proportionality theorem),
                        while fixing its center at the camera-center. So the if the star's unparallaxed
                        worldspace-position is X, then its parallaxed worldspace-position is:
                            X' = (X - camera_center_worldspace.x) / (z_chunk_size/star_depth)
                                  + camera_center_worldspace.x
                        """  # noqa: RUF001

                        star_depth_inverse = z_chunk_size / star_depth
                        parallax_scaling_factor = Vec2(star_depth_inverse, star_depth_inverse)
                        star_worldspace_xy = (
                            star_worldspace_xy_unparallax - camera_center_worldspace
                        ).elementwise() * parallax_scaling_factor + camera_center_worldspace
                        color = int(200 * (1 - star_depth / (z_chunk_max * z_chunk_size)))

                        camera.draw_pixel(Color(color, color, color), star_worldspace_xy)

        camera._surface.unlock()  # noqa: SLF001
        random.setstate(random_state)

    @global_profiler.profile_method
    def draw_text(self, camera: Camera, player: PlayerShip, fps: float) -> None:
        """Draw "debugging" text on `camera`."""
        font_size = 32
        font = pygame.font.Font(None, font_size)

        def texty(vertical_offset: int, text: str | None = None) -> int:
            if text is not None:
                camera.draw_text(text, Vec2(10, vertical_offset), font, Color("white"))
            return vertical_offset + font_size

        text_v = 10
        text_v = texty(text_v, f"{fps:.0f} fps")
        text_v = texty(text_v, f"Health: {player.health:.0f}")
        if player.max_repair_health - player.health > 1:
            text_v = texty(text_v, f"Repairable Damage: {player.max_repair_health - player.health:.0f}")
        text_v = texty(text_v, f"Fuel: {player.fuel:.0f}")
        """
        Useful for debugging purposes:
        if player.closest_enemy:
            direction = player.closest_enemy.pos_relative_to(player)
            text_v = texty(
                text_v, f"Closest Enemy at: {direction[0]:.0f},{direction[1]:.0f} distance is {direction.length():.0f}"
            )
            text_v = texty(text_v, f"Enemy State: {player.closest_enemy.ai.current_state}")
            text_v = texty(text_v, f"Enemy Health: {player.closest_enemy.health:.0f}")
            text_v = texty(text_v, f"Enemy Low Health: {player.closest_enemy.ai.low_health}")
        """
        enemy_count = len(self.enemies_of_players())
        text_v = texty(text_v, f"Enemies left: {enemy_count}")

    @global_profiler.profile_method
    def draw_grid(self, camera: Camera) -> None:
        """Draw a polar grid centered on the star."""
        for i in range(10):
            camera.draw_ring(GRID_COLOR, self.__star, RADIAL_LINE_SPACING * 2**i)

    @global_profiler.profile_method
    def draw(self, camera: Camera, *, minimap: bool = False) -> None:
        """Draw all of `self` on `camera`."""
        if not minimap:
            self.draw_background(camera)
            self.draw_grid(camera)
        for system in self.systems:
            system.draw_background(camera, minimap=minimap)

        living_players = (player for player in self._player_ships if player.health > 0)
        for obj in chain(*self._planet_chunks.values(), self.bodies, self._enemy_ships, living_players):
            obj.draw(camera)
        if not minimap:
            for projectile in chain(self._orphaned_projectiles, *(ship.projectiles for ship in self.ships)):
                if camera.sees(projectile, PROJECTILE_DRAW_MARGIN):
                    projectile.draw(camera)

        if isinstance(self.__star, Star):
            self.__star.draw(camera)

        if not minimap:
            for particle in self._particles:
                particle.draw(camera)
        for system in self.systems:
            system.draw(camera, minimap=minimap)

    @global_profiler.profile_method
    def draw_hud(self, camera: Camera, player: PlayerShip) -> None:
        """Draw every system's hud for the `camera` following `player`."""
        for system in self.systems:
            system.draw_hud(camera, player)
