"""Pickups dropped by destroyed ships."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pygame
from pygame import Color
from pygame.math import Vector2 as Vec2

from events import Message, PickupCollected, ShipDestroyed
from physics import FUEL, Disk, Pos, PosVel, RotationState, ThrustState
from projectiles import Rocket
from ship import PlayerShip, Ship, ShipConfig
from systems import System
from weapons import (
    DAMAGE_BOOST,
    FOUND_WEAPONS,
    OVERDRIVE,
    TIME_WARP,
    DroneBullet,
    PlayerArsenal,
    SingularityCannon,
    Weapon,
    closest_hostile,
    draw_beam,
    draw_glow,
    lead_direction,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from camera import Camera
    from universe import Universe

WINGMAN = "wingman"
"""A status effect, like the ones in weapons.py."""

# Drops
DROP_CHANCE_PER_SCORE = 1 / 220
"""An enemy with a SCORE_VALUE of 100 thus has a 45% chance to drop something, …"""
DROP_CHANCE_PITY = 0.25
"""… and every enemy that didn't drop anything makes the next drop this much more likely."""
BOSS_DROPS = 7
MAX_PICKUPS = 40

# Pickups
PICKUP_LIFETIME = 28.0
PICKUP_BLINK_SECONDS = 7.0
PICKUP_RADIUS = 14.0
COLLECT_DISTANCE = 26.0
"""Between the player's edge, and the pickup's center."""
MAGNET_RANGE = 480.0
MAGNET_SPEED = 900.0
TRACTOR_RANGE = 2600.0
TRACTOR_STRENGTH = 0.35
"""Further away than the magnet reaches, pickups still slowly adapt to the player's velocity, so they're catchable."""
ARROW_COUNT = 3

# What pickups do
REPAIR_HEALTH = 45.0
SHIELD_INCREASE = 35.0
MAX_PLAYER_SHIELD = 105.0
EXTRA_FUEL = 150.0
AMMO_FRACTION = 0.6
OVERDRIVE_SECONDS = 10.0
DAMAGE_BOOST_SECONDS = 12.0
TIME_WARP_SECONDS = 4.0
TIME_WARP_SCALE = 0.4375
"""Such an odd number, so that we recognize it as ours, see `PowerupSystem._update_time_scale`."""
TIME_WARP_EXTRA_THRUST = 1.2

# Wingman drones
WINGMAN_SECONDS = 25.0
MAX_DRONES = 3
DRONE_ORBIT_RADIUS = 58.0
DRONE_ORBIT_SPEED = 110.0
DRONE_COOLDOWN = 0.28
DRONE_RANGE = 1600.0
DRONE_BULLET_SPEED = 2300.0
DRONE_COLOR = Color(120, 255, 170)

# Decoys
DECOY_SECONDS = 9.0
DECOY_SPEED = 260.0
DECOY_TAUNT_RANGE = 3500.0
DECOY_BLAST_RADIUS = 300.0
DECOY_DAMAGE = 45.0
DECOY_COLOR = Color(120, 170, 255)


type Icon = list[list[tuple[float, float]]]
"""Polygons within [-1, 1]². Two points make a line."""


def _circle(radius: float, corners: int = 14, x: float = 0, y: float = 0) -> list[tuple[float, float]]:
    return [
        (x + radius * math.cos(math.tau * i / corners), y + radius * math.sin(math.tau * i / corners))
        for i in range(corners)
    ]


def _star(points: int, inner: float) -> list[tuple[float, float]]:
    return [
        (r * math.sin(math.pi * i / points), -r * math.cos(math.pi * i / points))
        for i in range(2 * points)
        for r in [inner if i % 2 else 1.0]
    ]


ICONS: dict[str, Icon] = {
    "Repair": [[(-0.3, -1), (0.3, -1), (0.3, 1), (-0.3, 1)], [(-1, -0.3), (1, -0.3), (1, 0.3), (-1, 0.3)]],
    "Shield": [[(-0.85, -0.8), (0, -1), (0.85, -0.8), (0.75, 0.25), (0, 1), (-0.75, 0.25)]],
    "Ammo": [
        [(x - 0.22, 0.9), (x - 0.22, -0.4), (x, -0.95), (x + 0.22, -0.4), (x + 0.22, 0.9)] for x in (-0.65, 0, 0.65)
    ],
    "Fuel": [[(0, -1), (0.65, 0.2), (0.5, 0.75), (0, 1), (-0.5, 0.75), (-0.65, 0.2)]],
    "Overdrive": [
        [(x - 0.45, -0.8), (x + 0.4, 0), (x - 0.45, 0.8), (x - 0.45, 0.25), (x - 0.2, 0), (x - 0.45, -0.25)]
        for x in (-0.4, 0.4)
    ],
    "Damage Boost": [_star(8, 0.45)],
    "Time Warp": [[(-0.75, -1), (0.75, -1), (0, 0)], [(-0.75, 1), (0.75, 1), (0, 0)]],
    "Decoy": [[(1, 0), (-0.8, 0.8), (-0.35, 0)], [(1, 0), (-0.8, -0.8), (-0.35, 0)]],
    "Wingman": [[(0, -1), (0.4, 0), (0, 0.3), (-0.4, 0)], _circle(0.3, 8, -0.7, 0.6), _circle(0.3, 8, 0.7, 0.6)],
    "Scattergun": [
        _circle(0.2, 8, *pos) for pos in ((-0.8, 0), (-0.1, -0.35), (-0.1, 0.35), (0.7, -0.75), (0.7, 0), (0.7, 0.75))
    ],
    "Railgun": [[(-1, -0.15), (0.3, -0.15), (0.3, -0.55), (1, 0), (0.3, 0.55), (0.3, 0.15), (-1, 0.15)]],
    "Swarm": [
        [(x, y - 0.5), (x + 0.3, y + 0.45), (x - 0.3, y + 0.45)] for x, y in ((0, -0.45), (-0.6, 0.45), (0.6, 0.45))
    ],
    "Arc Caster": [[(0.35, -1), (-0.6, 0.15), (-0.05, 0.15), (-0.35, 1), (0.6, -0.2), (0.05, -0.2)]],
    "Mines": [_circle(0.55), [(-1, 0), (1, 0)], [(-0.5, -0.87), (0.5, 0.87)], [(-0.5, 0.87), (0.5, -0.87)]],
    "Ripper": [_star(6, 0.6)],
    "Singularity": [_circle(0.4), [*_circle(1, 20), (1, 0), *reversed(_circle(0.75, 20)), (0.75, 0)]],
}


@dataclass(frozen=True)
class PickupKind:
    """What a pickup looks like and does."""

    name: str
    color: Color
    message: str
    weight: float
    """How often it's dropped, compared to the others."""
    collect: Callable[[PowerupSystem, PlayerShip], None]
    weapon: type[Weapon] | None = None

    def __hash__(self) -> int:
        """Hash by name, which is unique, because colors aren't hashable."""
        return hash(self.name)


def _repair(_system: PowerupSystem, player: PlayerShip) -> None:
    player.max_repair_health = min(player.MAX_HEALTH, player.max_repair_health + REPAIR_HEALTH)
    # Don't take away an invincible player's infinite health
    if player.health < player.MAX_HEALTH:
        player.health = min(player.MAX_HEALTH, player.health + REPAIR_HEALTH)


def _shield(_system: PowerupSystem, player: PlayerShip) -> None:
    player.MAX_SHIELD = max(player.MAX_SHIELD, min(MAX_PLAYER_SHIELD, player.MAX_SHIELD + SHIELD_INCREASE))
    player.shield = player.MAX_SHIELD


def _fuel(_system: PowerupSystem, player: PlayerShip) -> None:
    player.fuel = max(player.fuel, min(FUEL, player.fuel + EXTRA_FUEL))
    player.boost_cooldown_timer = 0


def _ammo(_system: PowerupSystem, player: PlayerShip) -> None:
    if isinstance(player.arsenal, PlayerArsenal):
        player.arsenal.add_ammo(AMMO_FRACTION)
        player.arsenal.special_cooldown = 0


def _timed(name: str, seconds: float) -> Callable[[PowerupSystem, PlayerShip], None]:
    def collect(_system: PowerupSystem, player: PlayerShip) -> None:
        player.status_effects[name] = max(seconds, player.status_effects.get(name, 0))

    return collect


def _decoy(system: PowerupSystem, player: PlayerShip) -> None:
    system.decoys.append(Decoy(player))


def _wingman(system: PowerupSystem, player: PlayerShip) -> None:
    system.add_drone(player)


def _weapon(weapon_type: type[Weapon]) -> PickupKind:
    def collect(_system: PowerupSystem, player: PlayerShip) -> None:
        if isinstance(player.arsenal, PlayerArsenal):
            player.arsenal.add_weapon(weapon_type)

    weight = 0.6 if weapon_type is SingularityCannon else 1.0
    return PickupKind(weapon_type.NAME, weapon_type.COLOR, f"{weapon_type.NAME}!", weight, collect, weapon_type)


REPAIR = PickupKind("Repair", Color(80, 255, 100), "Repaired", 2.0, _repair)
SHIELD = PickupKind("Shield", Color(80, 160, 255), "Shield up", 2.0, _shield)
AMMO = PickupKind("Ammo", Color(255, 230, 140), "Ammo + EMP ready", 1.5, _ammo)
UTILITY_KINDS: tuple[PickupKind, ...] = (
    REPAIR,
    SHIELD,
    AMMO,
    PickupKind("Fuel", Color(255, 150, 40), "Fuel + boost ready", 0.8, _fuel),
    PickupKind("Overdrive", Color(255, 190, 30), "OVERDRIVE!", 1.3, _timed(OVERDRIVE, OVERDRIVE_SECONDS)),
    PickupKind("Damage Boost", Color(255, 60, 50), "DAMAGE BOOST!", 1.3, _timed(DAMAGE_BOOST, DAMAGE_BOOST_SECONDS)),
    PickupKind("Time Warp", Color(120, 240, 255), "TIME WARP!", 0.8, _timed(TIME_WARP, TIME_WARP_SECONDS)),
    PickupKind("Decoy", DECOY_COLOR, "Decoy launched", 0.9, _decoy),
    PickupKind("Wingman", DRONE_COLOR, "Wingman drone!", 1.1, _wingman),
)
WEAPON_KINDS: tuple[PickupKind, ...] = tuple(_weapon(weapon_type) for weapon_type in FOUND_WEAPONS)
ALL_KINDS: dict[str, PickupKind] = {kind.name: kind for kind in (*UTILITY_KINDS, *WEAPON_KINDS)}
"""Everything that can be passed to `spawn_pickup`, by name."""


class Pickup(Disk):
    """Something useful, floating in space."""

    def __init__(self, relative_to: PosVel, relative_pos: Vec2, relative_vel: Vec2, kind: PickupKind) -> None:
        """Create a new pickup."""
        super().__init__(relative_to, relative_pos, relative_vel, PICKUP_RADIUS, kind.color)
        self.kind = kind
        self.lifetime = PICKUP_LIFETIME
        self.phase = random.uniform(0, math.tau)

    def attract(self, player: PlayerShip, dt: float) -> None:
        """Move towards a player if it's close, or at least match its velocity a bit."""
        delta = player.pos_relative_to(self)
        distance = delta.length()
        vel = player.vel_relative_to(self)
        if 0 < distance < MAGNET_RANGE:
            speed = min(MAGNET_SPEED, 150 + 3 * distance)
            self._add_vel((vel + delta * (speed / distance)) * min(1.0, 6 * dt))
        elif distance < TRACTOR_RANGE:
            self._add_vel(vel * TRACTOR_STRENGTH * dt)

    def is_visible(self) -> bool:
        """Whether it isn't in the "off"-part of blinking."""
        blinks_per_second = 3 if self.lifetime > PICKUP_BLINK_SECONDS / 2 else 7
        return self.lifetime > PICKUP_BLINK_SECONDS or self.lifetime * blinks_per_second % 1 < 0.6  # noqa: PLR2004

    def draw(self, camera: Camera, color: Color | None = None) -> None:  # noqa: ARG002
        """Draw a glowing ring around an icon. Always big enough to recognize."""
        if not self.is_visible():
            return
        pulse = 1 + 0.12 * math.sin(5 * self.lifetime + self.phase)
        draw_glow(camera, self.kind.color, self, 52 * pulse, min_pixels=26 * pulse)
        icon = _icon_surface(self.kind, max(11, round(self.radius * camera._zoom)))  # noqa: SLF001
        center = camera._world_to_surface(self)  # noqa: SLF001
        camera._surface.blit(icon, icon.get_rect(center=(round(center.x), round(center.y))))  # noqa: SLF001


_icon_cache: dict[tuple[str, int], pygame.Surface] = {}


def _icon_surface(kind: PickupKind, radius: int) -> pygame.Surface:
    """Return an image of a pickup's icon in a circle, `radius` pixels big."""
    key = (kind.name, radius)
    if key not in _icon_cache:
        scale = 4  # Draw it bigger than necessary, then smoothly scale down
        big = radius * scale
        surface = pygame.Surface((2 * big, 2 * big), pygame.SRCALPHA)
        # Weapons have a square frame, everything else is round.
        if kind.weapon:
            frame = pygame.Rect(big * 0.08, big * 0.08, big * 1.84, big * 1.84)
            pygame.draw.rect(surface, Color("black").lerp(kind.color, 0.22), frame, border_radius=big // 3)
            pygame.draw.rect(surface, kind.color, frame, width=big // 7, border_radius=big // 3)
        else:
            pygame.draw.circle(surface, Color("black").lerp(kind.color, 0.22), (big, big), big)
            pygame.draw.circle(surface, kind.color, (big, big), big, width=big // 7)
        color = kind.color.lerp(Color("white"), 0.6)
        for polygon in ICONS[kind.name]:
            points = [(big * (1 + 0.55 * x), big * (1 + 0.55 * y)) for x, y in polygon]
            if len(points) == 2:
                pygame.draw.line(surface, color, points[0], points[1], big // 8)
            else:
                pygame.draw.polygon(surface, color, points)
        _icon_cache[key] = pygame.transform.smoothscale(surface, (2 * radius, 2 * radius))
    return _icon_cache[key]


class Decoy(Ship):
    """A hologram that enemies believe to be the player. It isn't part of the universe's ships: Shots pass through."""

    NAME = "Decoy"
    FACTION = PlayerShip.FACTION
    _SHIP_COLOR = DECOY_COLOR

    def __init__(self, player: PlayerShip) -> None:
        """Launch a decoy to where the player is facing."""
        super().__init__(player, ShipConfig(Vec2(0, 0), player.forward * DECOY_SPEED, player.radius))
        self.player = player
        self.angle = player.angle
        self.lifetime = DECOY_SECONDS
        self.taunt_timer = 0.0

    def run(self, universe: Universe, dt: float) -> bool:
        """Fly, distract enemies, and finally explode. Returns whether the decoy continues to exist."""
        self.step(dt)
        self.lifetime -= dt
        if self.lifetime <= 0:
            self.health = 0  # Makes everyone look for another target immediately
            universe.explode(self, DECOY_BLAST_RADIUS, DECOY_DAMAGE, self.player, color=self.color)
            return False
        self.taunt_timer -= dt
        if self.taunt_timer <= 0:
            self.taunt_timer = 0.25
            self._taunt(universe)
        return True

    def _taunt(self, universe: Universe) -> None:
        for enemy in universe.ai_ships:
            if not enemy.is_hostile_to(self):
                continue
            if enemy.distance_squared_to(self) < DECOY_TAUNT_RANGE**2 and (
                enemy.target is self or isinstance(enemy.target, PlayerShip)
            ):
                enemy.target = self
                enemy.retarget_timer = max(enemy.retarget_timer, 0.5)
            for projectile in enemy.projectiles:
                if isinstance(projectile, Rocket) and isinstance(projectile.target, PlayerShip):
                    projectile.target = self

    def draw(self, camera: Camera, color: Color | None = None) -> None:  # noqa: ARG002
        """Draw a flickering copy of a ship."""
        flicker = 0.55 + 0.25 * math.sin(40 * self.lifetime) * math.sin(7 * self.lifetime)
        super().draw(camera, Color("black").lerp(self.color, flicker))
        ring = self.radius * (2.4 + 0.5 * math.sin(6 * self.lifetime))
        camera.draw_circle(self.color, self, ring, width=1)


class PowerupSystem(System):
    """Pickups dropped by destroyed ships, and what they do once collected."""

    def __init__(self, universe: Universe) -> None:
        """Create the system without any pickups."""
        super().__init__(universe)
        self.pickups: list[Pickup] = []
        self.decoys: list[Decoy] = []
        self._drones: dict[int, int] = {}
        """Number of drones, by id of the player."""
        self._drone_timers: dict[int, float] = {}
        self._pity = 0.0
        self._dropped_weapon_before = False
        universe.events.subscribe(ShipDestroyed, self.on_ship_destroyed)

    # Dropping

    def on_ship_destroyed(self, event: ShipDestroyed) -> None:
        """Maybe drop something."""
        ship = event.ship
        if isinstance(ship, PlayerShip):
            return
        if ship.IS_BOSS:
            weapons = random.sample(WEAPON_KINDS, 2)
            kinds = [REPAIR, SHIELD, *weapons, *(self.random_kind() for _ in range(BOSS_DROPS - 4))]
            for i, kind in enumerate(kinds):
                direction = Vec2(1, 0).rotate(360 * i / len(kinds) + random.uniform(-15, 15))
                self.spawn(ship, direction * ship.radius, direction * random.uniform(50, 130), kind)
            return
        chance = ship.SCORE_VALUE * DROP_CHANCE_PER_SCORE + self._pity
        if random.random() >= chance:
            self._pity += DROP_CHANCE_PITY
            return
        self._pity = 0
        # Elite enemies drop two
        for _ in range(2 if chance >= 2 else 1):
            self.spawn(ship, Vec2(0, 0), Vec2(random.uniform(20, 60), 0).rotate(random.uniform(0, 360)))

    def random_kind(self) -> PickupKind:
        """Choose something that a player might need."""
        if not self._dropped_weapon_before:
            # The first one is always a weapon, to show that they exist
            return random.choice(WEAPON_KINDS)
        players = [player for player in self.universe.player_ships if player.health > 0]
        found_weapons = sum(
            len(player.arsenal.weapons) - 1 for player in players if isinstance(player.arsenal, PlayerArsenal)
        )
        kinds = [*UTILITY_KINDS, *WEAPON_KINDS]
        weights = [kind.weight for kind in kinds]
        for i, kind in enumerate(kinds):
            if kind is REPAIR:
                hurt = max((1 - player.health / player.MAX_HEALTH for player in players), default=0)
                weights[i] *= 0.3 + 3 * max(0.0, min(1.0, hurt))
            elif kind is AMMO and not found_weapons:
                weights[i] = 0
            elif kind.weapon and not found_weapons:
                weights[i] *= 1.8
        return random.choices(kinds, weights)[0]

    def spawn(
        self, relative_to: PosVel, relative_pos: Vec2, relative_vel: Vec2, kind: PickupKind | None = None
    ) -> Pickup:
        """Create a pickup. Its kind is random, unless specified."""
        kind = kind or self.random_kind()
        self._dropped_weapon_before = self._dropped_weapon_before or kind.weapon is not None
        pickup = Pickup(relative_to, relative_pos, relative_vel, kind)
        self.pickups.append(pickup)
        self.pickups = self.pickups[-MAX_PICKUPS:]
        return pickup

    # Collecting

    def collect(self, player: PlayerShip, kind: PickupKind) -> None:
        """Give `player` what a pickup contains."""
        kind.collect(self, player)
        message = kind.message
        arsenal = player.arsenal
        if kind.weapon and isinstance(arsenal, PlayerArsenal) and type(arsenal.current) is not kind.weapon:
            message += f" [{pygame.key.name(player.ship_input.cycle_weapon)}] to switch"  # type: ignore[attr-defined]
        self.universe.events.emit(PickupCollected(player, kind.name, kind.color))
        self.universe.events.emit(Message(message, kind.color, 2.0))
        self.universe.create_particle_cloud(player, 12, kind.color, 120)

    def add_drone(self, player: PlayerShip) -> None:
        """Give `player` another drone, and more time with the ones they have."""
        count = self._drones.get(id(player), 0) if WINGMAN in player.status_effects else 0
        self._drones[id(player)] = min(MAX_DRONES, count + 1)
        player.status_effects[WINGMAN] = WINGMAN_SECONDS

    def step(self, dt: float) -> None:
        """Move and collect pickups, and run decoys, drones and time warps."""
        players = [player for player in self.universe.player_ships if player.health > 0]
        self._step_pickups(players, dt)
        self.decoys = [decoy for decoy in self.decoys if decoy.run(self.universe, dt)]
        for player in players:
            if WINGMAN in player.status_effects:
                self._step_drones(player, dt)
            if TIME_WARP in player.status_effects:
                self._help_in_time_warp(player, dt)
        self._update_time_scale(is_warping=any(TIME_WARP in player.status_effects for player in players))

    def _step_pickups(self, players: list[PlayerShip], dt: float) -> None:
        remaining = []
        for pickup in self.pickups:
            pickup.step(dt)
            pickup.lifetime -= dt
            if players:
                player = min(players, key=pickup.distance_squared_to)
                pickup.attract(player, dt)
                if pickup.distance_to(player) < player.radius + COLLECT_DISTANCE:
                    self.collect(player, pickup.kind)
                    continue
            if pickup.lifetime > 0:
                remaining.append(pickup)
        self.pickups = remaining

    # Time warp

    def _update_time_scale(self, *, is_warping: bool) -> None:
        """Slow down time while warping, and reliably undo that.

        Others may change the time scale, too, e.g. for short slow motions. They might even remember our time scale,
        and restore it when we're already done. That's why we don't remember anything, but instead compare to our
        very specific value in every step.
        """
        universe = self.universe
        if is_warping:
            universe.time_scale = min(universe.time_scale, TIME_WARP_SCALE)
        elif universe.time_scale == TIME_WARP_SCALE:
            universe.time_scale = 1.0

    @staticmethod
    def _help_in_time_warp(player: PlayerShip, dt: float) -> None:
        """Make the player more agile, so that only the others feel slow."""
        if player.thrust_state != ThrustState.NONE and player.fuel > 0:
            direction = 1 if player.thrust_state == ThrustState.FORWARD else -1
            player.apply_force(player.forward * player.THRUST * direction * TIME_WARP_EXTRA_THRUST, dt)
        if player.rotation_state != RotationState.NONE and player.fuel > 0:
            direction = 1 if player.rotation_state == RotationState.LEFT else -1
            player.apply_angular_force(player.ROTATION_THRUST * direction * TIME_WARP_EXTRA_THRUST, dt)

    # Drones

    def _drone_positions(self, player: PlayerShip) -> list[Vec2]:
        """Return where the drones are, relative to their player."""
        count = self._drones.get(id(player), 1)
        angle = DRONE_ORBIT_SPEED * self.universe.time
        return [Vec2(DRONE_ORBIT_RADIUS, 0).rotate(angle + 360 * i / count) for i in range(count)]

    def _step_drones(self, player: PlayerShip, dt: float) -> None:
        """Let the drones shoot at whatever is closest."""
        timer = self._drone_timers.get(id(player), 0) - dt
        if timer <= 0:
            timer = DRONE_COOLDOWN
            target = closest_hostile(self.universe, player, player, DRONE_RANGE)
            if target is not None:
                for pos in self._drone_positions(player):
                    direction = lead_direction(PosVel(player, pos, Vec2(0, 0)), target, DRONE_BULLET_SPEED)
                    direction = direction.rotate(random.gauss(0, 0.8))
                    bullet = DroneBullet(player, pos, direction * DRONE_BULLET_SPEED, DRONE_COLOR)
                    if isinstance(player.arsenal, PlayerArsenal):
                        player.arsenal.fire(bullet)
                    else:
                        player.launch(bullet)
        self._drone_timers[id(player)] = timer

    # Drawing

    def draw(self, camera: Camera, *, minimap: bool) -> None:
        """Draw pickups, decoys, drones, and time warps."""
        if minimap:
            for pickup in self.pickups:
                if pickup.is_visible():
                    camera.draw_circle(pickup.kind.color, pickup, 1.5 / camera._zoom)  # noqa: SLF001
            return
        for pickup in self.pickups:
            pickup.draw(camera)
        for decoy in self.decoys:
            decoy.draw(camera)
        for player in self.universe.player_ships:
            if WINGMAN in player.status_effects:
                self._draw_drones(camera, player)
            if TIME_WARP in player.status_effects:
                self._draw_time_warp(camera, player)

    def _draw_drones(self, camera: Camera, player: PlayerShip) -> None:
        for pos in self._drone_positions(player):
            center = Pos(player, pos)
            forward = player.forward
            right = Vec2(-forward.y, forward.x)
            draw_glow(camera, DRONE_COLOR, center, 26, min_pixels=8)
            size = max(8.0, 3 / camera._zoom)  # noqa: SLF001
            points = [forward * 1.4, right - forward * 0.8, -forward * 0.3, -right - forward * 0.8]
            camera.draw_polygon(DRONE_COLOR, [Pos(center, size * point) for point in points])

    def _draw_time_warp(self, camera: Camera, player: PlayerShip) -> None:
        """Draw rings collapsing towards the player, like a clock running down."""
        remaining = player.status_effects[TIME_WARP]
        color = ALL_KINDS["Time Warp"].color
        for i in range(3):
            progress = (remaining * 0.8 + i / 3) % 1
            ring_color = Color("black").lerp(color, 0.65 * (1 - progress))
            camera.draw_circle(ring_color, player, 60 + 640 * progress, width=2)
        hand = Vec2(0, -60).rotate(-360 * remaining / TIME_WARP_SECONDS)
        draw_beam(camera, color, Pos(player, hand * 0.55), Pos(player, hand), 3, min_pixels=2)

    def draw_hud(self, camera: Camera, player: PlayerShip) -> None:
        """Draw arrows towards the closest pickups outside of the screen."""
        if player.health <= 0:
            return
        visible = camera._surface_rect  # noqa: SLF001
        offscreen = [p for p in self.pickups if not visible.collidepoint(camera._world_to_surface(p))]  # noqa: SLF001
        offscreen.sort(key=player.distance_squared_to)
        for pickup in offscreen[:ARROW_COUNT]:
            if pickup.is_visible():
                direction = pickup.pos_relative_to(player).normalize()
                center = camera._world_to_surface(player) + direction * 75  # noqa: SLF001
                right = Vec2(-direction.y, direction.x)
                back = center - 5 * direction
                points = [center + 11 * direction, back + 6 * right, back - 6 * right]
                pygame.draw.polygon(camera._surface, pickup.kind.color, points)  # noqa: SLF001


def spawn_pickup(
    universe: Universe, relative_to: PosVel, relative_pos: Vec2, relative_vel: Vec2, name: str | None = None
) -> None:
    """Create a pickup, e.g. as a reward, or as the content of a crate. `name` is a key of `ALL_KINDS`, or random.

    Does nothing if the universe has no `PowerupSystem`.
    """
    for system in universe.systems:
        if isinstance(system, PowerupSystem):
            system.spawn(relative_to, relative_pos, relative_vel, ALL_KINDS[name] if name else None)
