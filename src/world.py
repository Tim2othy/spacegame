"""Building a game world from options, and the Director that keeps it interesting (contracts, pirates)."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pygame.math import Vector2 as Vec2

import graphics
from missions import Career, Contract, ContractKind, Pickup, PickupKind, self_sufficient_time
from physics import GRAVITATIONAL_CONSTANT
from ship import (
    PLAYER_TWO_COLOR,
    BulletEnemy,
    EnemyConfig,
    MissileEnemy,
    PlayerConfig,
    PlayerShip,
    RocketEnemy,
    ShipInputAbsolute,
    ShipInputTank,
)
from stations import STATION_RADIUS, Station, dock
from universe import Universe
from weapons import FireControl

if TYPE_CHECKING:
    from physics import Disk, PosVel

STATION_NAMES = ["Haven", "Kepler Outpost", "Tycho Depot"]
STATION_CLEARANCE = 120  # Gap between a station's hull and its planet's surface
PIRATE_SENSOR_RANGE = 9000  # How far pirates notice you (times the system's scale)
NEST_MIN_DISTANCE = 1.3 * PIRATE_SENSOR_RANGE  # Pirate nests start out of sensor range of home
STATION_DISTANCES = [14_000, 45_000, 100_000]  # Desired distance from the star (scaled down in small systems)
OFFERS_PER_STATION = 3
MAX_ENEMIES = 6


@dataclass
class GameOptions:
    """Options chosen in the menu.

    Attributes:
        career (bool): Career (stations, contracts, credits) or skirmish (destroy all enemies)
        auto_aim (bool): AUTO fire control (turrets aim and fire themselves) or MANUAL (aim the ship)
        small (bool): Whether the star system should be small
        splitscreen (bool): Whether there should be one or two players
        use_tank_controls (bool): Tank controls (rotate + thrust) or absolute controls (press a direction)
        use_dvorak (bool): Dvorak keyboard layout for player one
        invincible (bool): Whether players should be invincible

    """

    career: bool = True
    auto_aim: bool = True
    small: bool = False
    splitscreen: bool = False
    use_tank_controls: bool = True
    use_dvorak: bool = False
    invincible: bool = False

    @property
    def fire_control(self) -> FireControl:
        """Fire control mode for every ship."""
        return FireControl.AUTO if self.auto_aim else FireControl.MANUAL


def circular_orbit(around: Disk, radius: float, phase: float, direction: int = 1) -> tuple[Vec2, Vec2]:
    """Relative position and velocity of a circular orbit around `around`."""
    speed = math.sqrt(GRAVITATIONAL_CONSTANT * around.mass / radius)
    radial = Vec2(1, 0).rotate(phase)
    return radial * radius, radial.rotate(90 * direction) * speed


class Director:
    """Offers contracts, spawns what they need, and sends the occasional pirate ambush."""

    def __init__(self, universe: Universe, players: list[PlayerShip], options: GameOptions) -> None:
        """Create a director for a freshly built world."""
        self.universe = universe
        self.players = players
        self.options = options
        self.scale = 0.4 if options.small else 1.0
        self.ambush_timer = random.uniform(120, 200)
        self.victory = False

    # -- helpers ---------------------------------------------------------------
    def _neutral_planets(self) -> list[Disk]:
        hosts = {s.host for s in self.universe.stations}
        return [p for p in self.universe.planets if p not in hosts]

    def _spawn_enemy(
        self,
        anchor: PosVel,
        offset: Vec2,
        target: PlayerShip,
        enemy_type: type[BulletEnemy] | None = None,
        sensor_range: float | None = None,
    ) -> BulletEnemy:
        enemy_type = enemy_type or random.choices([BulletEnemy, RocketEnemy, MissileEnemy], [0.5, 0.3, 0.2])[0]
        config = EnemyConfig(
            relative_pos=offset,
            target_ship=target,
            anchor=anchor,
            sensor_range=sensor_range if sensor_range is not None else PIRATE_SENSOR_RANGE * self.scale,
            fire_control=self.options.fire_control,
        )
        return self.universe.add_enemy(config, enemy_type, relative_to=anchor)

    def _site_position(self, site: Disk) -> tuple[Vec2, Vec2]:
        """Return a spot co-orbiting with `site` (relative to the star), a few planet-radii ahead or behind it."""
        star = self.universe.star
        assert star is not None  # noqa: S101
        rel = site.pos_relative_to(star)
        radius = rel.length()
        along = (site.radius * 4 + 200) * random.choice([-1, 1])
        phase = math.degrees(math.atan2(rel.y, rel.x)) + math.degrees(along / radius)
        direction = 1 if rel.cross(site.vel_relative_to(star)) > 0 else -1
        return circular_orbit(star, radius, phase, direction)

    # -- contracts ---------------------------------------------------------------
    def _reference_ship(self) -> PlayerShip:
        return self.players[0]

    def generate_offer(self, station: Station) -> Contract:
        """Create a random contract offered at `station`."""
        others = [s for s in self.universe.stations if s is not station]
        neutral = self._neutral_planets()
        kinds = [ContractKind.SALVAGE, ContractKind.RESCUE, ContractKind.BOUNTY]
        weights = [0.32, 0.18, 0.2]
        if others:
            kinds.append(ContractKind.COURIER)
            weights.append(0.3)
        kind = random.choices(kinds, weights)[0]
        ship = self._reference_ship()
        dv, accel = ship.max_fuel, ship.max_acceleration()

        if kind == ContractKind.COURIER:
            destination = random.choice(others)
            distance = station.distance_to(destination)
            # The express bonus is out of reach if you brake yourself; let a tug catch you.
            bonus_time = self_sufficient_time(distance, dv * 0.85, accel) * 0.8 + 6
            reward = round(60 + distance / (400 * self.scale), -1)
            return Contract(
                kind, station, f"Courier to {destination.name}", int(reward), int(reward * 0.6), bonus_time,
                destination=destination,
            )  # fmt: skip

        # Neutral site: prefer planets not too far away
        neutral.sort(key=lambda p: p.distance_to(station))
        site = random.choice(neutral[: max(3, len(neutral) // 2)])
        distance = station.distance_to(site)
        if kind == ContractKind.BOUNTY:
            count = random.choice([1, 1, 2])
            reward = round(100 + 80 * count + distance / (600 * self.scale), -1)
            title = f"Bounty: {count} pirate{'s' * (count > 1)} near {site.name}"
            return Contract(kind, station, title, int(reward), site=site, site_name=site.name)

        # Salvage / rescue: you have to stop at the site yourself (nobody catches you there).
        round_trip = 2 * self_sufficient_time(distance, dv * 0.5, accel)
        reward = round(80 + distance / (300 * self.scale), -1)
        if kind == ContractKind.RESCUE:
            return Contract(
                kind, station, f"Rescue pilot near {site.name}", int(reward * 1.4), site=site, site_name=site.name
            )
        return Contract(
            kind, station, f"Salvage near {site.name}", int(reward), int(reward * 0.5), round_trip * 0.8 + 12,
            site=site, site_name=site.name,
        )  # fmt: skip

    def refresh_offers(self) -> None:
        """Make sure every station has a full list of offers."""
        for station in self.universe.stations:
            while len(station.offers) < OFFERS_PER_STATION:
                station.offers.append(self.generate_offer(station))

    def accept(self, player: PlayerShip, station: Station, index: int) -> str:
        """`player` accepts offer `index` at `station`. Returns a message."""
        career = player.career
        if career is None or not 0 <= index < len(station.offers):
            return ""
        if career.contract is not None:
            return "Finish (or abandon with 0) your current contract first."
        contract = station.offers.pop(index)
        if contract.kind in {ContractKind.SALVAGE, ContractKind.RESCUE}:
            assert contract.site is not None  # noqa: S101
            pos, vel = self._site_position(contract.site)
            star = self.universe.star
            assert star is not None  # noqa: S101
            kind = PickupKind.SURVIVOR if contract.kind == ContractKind.RESCUE else PickupKind.CARGO
            name = "Escape pod" if kind == PickupKind.SURVIVOR else "Cargo"
            contract.pickup = self.universe.add_pickup(Pickup(star, pos, vel, kind, name))
            if random.random() < (0.3 if kind == PickupKind.SURVIVOR else 0.5):
                guard_offset = Vec2(0, 0)
                guard_offset.from_polar((random.uniform(1200, 2000) * self.scale, random.uniform(0, 360)))
                self._spawn_enemy(contract.pickup, guard_offset, player, sensor_range=7000 * self.scale)
        elif contract.kind == ContractKind.BOUNTY:
            assert contract.site is not None  # noqa: S101
            count = 2 if "2 pirates" in contract.title else 1
            for _ in range(count):
                offset = Vec2(0, 0)
                distance = contract.site.radius + random.uniform(900, 1500) * self.scale
                offset.from_polar((distance, random.uniform(0, 360)))
                contract.targets.append(self._spawn_enemy(contract.site, offset, player))
        career.accept(contract)
        self.refresh_offers()
        return f"Contract accepted: {contract.title}"

    # -- per-step ------------------------------------------------------------------
    def update(self, dt: float) -> None:
        """Ambushes in career mode; victory check in skirmish mode."""
        if not self.options.career:
            if not self.universe.enemy_ships and not self.victory:
                self.victory = True
                self.universe.say("All hostiles destroyed. Sector clear!", graphics.HUD_GOOD)
            return
        self.refresh_offers()
        player = next((p for p in self.players if p.alive), None)
        if player is None:
            return
        safe = any(s.distance_to(player) < 12_000 * self.scale for s in self.universe.stations)
        if safe or len(self.universe.enemy_ships) >= MAX_ENEMIES:
            return
        self.ambush_timer -= dt
        if self.ambush_timer <= 0:
            self.ambush_timer = random.uniform(130, 220)
            offset = Vec2(0, 0)
            offset.from_polar((8000 * self.scale, random.uniform(0, 360)))
            enemy = self._spawn_enemy(player, offset, player, sensor_range=16_000 * self.scale)
            enemy.ai.anchor = None
            self.universe.say(f"Contact! A pirate {enemy.name} is closing in.", graphics.HUD_BAD)


def build_world(options: GameOptions) -> tuple[Universe, list[PlayerShip], Director]:
    """Create a universe, the players and a director from `options`."""
    star_size = 300 if options.small else 3000
    num_planets = 9 if options.small else 14
    scale = 0.4 if options.small else 1.0

    universe = Universe(star_size, 1000)
    universe.add_planets(num_planets)
    planets = universe.planets
    star = universe.star
    assert star is not None  # noqa: S101

    # Stations: home in the inner system, outposts further out. Long trips between friendly stations are
    # where "burn everything, let the tug catch you" pays off.
    stations: list[Station] = []
    for i, (name, distance) in enumerate(zip(STATION_NAMES, STATION_DISTANCES, strict=False)):
        free = [p for p in planets if p not in {s.host for s in stations}]
        host = min(free, key=lambda p: abs(p.distance_to(star) - distance * star_size / 3000))
        orbit_radius = max(host.radius * 1.7, host.radius + STATION_RADIUS + STATION_CLEARANCE)
        station = Station(host, orbit_radius=orbit_radius, phase=random.uniform(0, 360), name=name, is_home=i == 0)
        stations.append(universe.add_station(station))
    home = stations[0]

    # Players start docked at home
    input_class = ShipInputTank if options.use_tank_controls else ShipInputAbsolute
    player_input = input_class.dvorak() if options.use_dvorak else input_class.arrows()
    configs = [PlayerConfig(relative_pos=Vec2(0, 0), ship_input=player_input, fire_control=options.fire_control)]
    if options.splitscreen:
        configs[0].name = "Player 1"
        configs.append(
            PlayerConfig(
                relative_pos=Vec2(0, 0),
                ship_input=input_class.wasd(),
                fire_control=options.fire_control,
                color=PLAYER_TWO_COLOR,
                name="Player 2",
            )
        )
    players = []
    for i, config in enumerate(configs):
        config.relative_pos = Vec2(home.radius + 20, 0).rotate(90 + 180 * i)
        player = universe.add_player(config, relative_to=home)
        player.angle = 90 + 180 * i
        dock(player, home)
        player.undock_cooldown = 0.0  # Pressing forward flies off right away
        player.invincible = options.invincible
        player.career = Career(player)
        players.append(player)
    universe.apply_attachments()  # Sit on the station's outer side, facing open space

    director = Director(universe, players, options)

    if options.career:
        # A couple of pirate nests at neutral planets, far enough from home that you don't start under fire
        neutral = sorted(director._neutral_planets(), key=lambda p: p.distance_to(home))  # noqa: SLF001
        far = [p for p in neutral if p.distance_to(home) > NEST_MIN_DISTANCE * scale] or neutral[-1:]
        for site in far[:2]:
            for _ in range(random.choice([1, 2])):
                offset = Vec2(0, 0)
                offset.from_polar((site.radius + random.uniform(900, 1600) * scale, random.uniform(0, 360)))
                director._spawn_enemy(site, offset, random.choice(players))  # noqa: SLF001
        director.refresh_offers()
        universe.say(f"Welcome to {home.name}. Click a contract to accept it, or just fly off.", graphics.HUD_CYAN)
    else:
        enemy_types: list[type[BulletEnemy]] = [BulletEnemy, RocketEnemy, MissileEnemy]
        if not options.small:
            enemy_types.append(random.choices([BulletEnemy, RocketEnemy, MissileEnemy], [0.4, 0.3, 0.3])[0])
        for enemy_type in enemy_types:
            offset = Vec2(0, 0)
            offset.from_polar((random.uniform(6000, 14000) * scale, random.uniform(0, 360)))
            director._spawn_enemy(home, offset, random.choice(players), enemy_type, sensor_range=math.inf)  # noqa: SLF001
        universe.say("Skirmish: destroy all hostiles. Haven's tugs will still catch you.", graphics.HUD_CYAN)

    return universe, players, director
