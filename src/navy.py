"""Ships allied to the player: The navy, wingmen, and merchants.

The parts are:
- `Squad`: Who flies together, in which formation, and where to.
- `FleetAI`: Flies a ship as part of a squad. Works for every faction, use it via `FleetShip`.
- `Turret`: A gun that aims on its own.
- The ships themselves, and functions spawning them.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, ClassVar
from weakref import WeakKeyDictionary

from pygame import Color
from pygame.math import Vector2 as Vec2

from events import Message
from physics import FUEL, FUEL_USAGE, GRAVITATIONAL_CONSTANT, Pos, PosVel, ThrustState
from projectiles import Bullet, Flare, Rocket
from ship import BulletEnemy, EnemyAI, EnemyConfig, Faction, PlayerShip, Ship

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

    from camera import Camera
    from physics import Disk
    from universe import Universe

NAVY_WHITE = Color(236, 243, 252)
NAVY_SHADE = Color(176, 192, 216)
NAVY_BLUE = Color(36, 104, 226)
NAVY_DEEP = Color(18, 44, 104)
NAVY_STEEL = Color(92, 108, 136)
NAVY_GLOW = Color(110, 205, 255)
NAVY_BOLT = Color(90, 170, 255)
NAVY_SHELL = Color(205, 235, 255)
WINGMAN_GOLD = Color(255, 205, 80)
HIT_COLOR = Color("red")

# How often things happen, in seconds. Ships are staggered randomly.
THINK_INTERVAL = 0.05
SENSE_INTERVAL = 0.2
RADAR_INTERVAL = 0.1
RADIO_SILENCE = 3.0

FUEL_BONUS = 0.01
"""Additional fuel generated per step, so that ships in formation don't run dry."""

# Fighting
CONTACT_RANGE = 4500.0
"""Formations are broken up once a hostile is this close…"""
DISENGAGE_RANGE = 5500.0
"""…and joined again if it's this far away."""
SQUAD_CONTACT_RANGE = 7000.0
"""Ships help squadmates against hostiles up to this far away."""
RESCUE_RANGE = 15000.0
RESCUE_ACCELERATION = 200.0
GUN_RANGE = 3800.0
MAX_SIDEWAYS_SPEED = 220.0
CROWDING_PENALTY = 900.0
"""A target looks this much further away for each friend that already attacks it."""
AWARENESS_RANGE = 6000.0
RETREAT_HEALTH = 0.35
RETREAT_DURATION = 5.0
RETREAT_COOLDOWN = 20.0

# Flying
VELOCITY_TOLERANCE = 12.0
SEPARATION_MARGIN = 45.0
SEPARATION_HORIZON = 2.5
HAZARD_MARGIN = 150.0
CRASH_MARGIN = 80.0
HAZARD_HORIZON = 7.0
EMERGENCY = 70.0
"""If avoiding a collision requires a larger change of velocity than this, forget about everything else."""
GRAVITY_ANTICIPATION = 0.5
CONVOY_SPEED = 130.0
FORMATION_TURN_RATE = 45.0

BIG = 20.0
"""Radius of ships that get spared some of the red when hit."""
TINY = 5.0
"""If a ship's radius is less pixels than this, draw a simple marker instead."""


# ---------------------------------------------------------------------------------------------------------------------
# Aiming


def intercept(delta: Vec2, vel: Vec2, speed: float) -> tuple[Vec2, float]:
    """Return where to aim, and the time until the hit, for hitting something at `delta` moving with `vel`.

    Falls back to `delta` itself if a projectile with `speed` can't ever catch up.

    >>> intercept(Vec2(100, 0), Vec2(0, 0), 50)
    (Vector2(100, 0), 2.0)
    >>> intercept(Vec2(100, 0), Vec2(100, 0), 50)[0]
    Vector2(100, 0)
    """
    a = vel.length_squared() - speed * speed
    b = delta.dot(vel)
    c = delta.length_squared()
    discriminant = b * b - a * c
    if a < 0 and discriminant >= 0:
        # As a < 0 (we're faster than the target), exactly one of the solutions is positive.
        time = (-b - math.sqrt(discriminant)) / a
        return delta + vel * time, time
    return delta, math.sqrt(c) / speed


def is_shot_clear(
    shooter: PosVel, direction: Vec2, speed: float, target_distance: float, friends: Iterable[Ship], reach: float
) -> bool:
    """Return whether a projectile flying along the normalized `direction` will probably miss all `friends`."""
    for friend in friends:
        delta = friend.pos_relative_to(shooter)
        along = delta.dot(direction)
        if along <= 0 or along > reach or friend is shooter:
            continue
        # Where will it be once the projectile gets there?
        delta += friend.vel_relative_to(shooter) * (along / speed)
        # Missed shots continue flying, but it's less likely that they hit someone behind the target.
        margin = 14 + 0.025 * along if along < target_distance else 10
        if abs(delta.cross(direction)) < friend.radius + margin:
            return False
    return True


def turn_towards(angle: float, desired_angle: float, max_turn: float) -> float:
    """Rotate `angle` (in degrees) the short way around to `desired_angle`, but at most by `max_turn`.

    >>> turn_towards(350, 20, 10)
    360
    >>> turn_towards(10, 5, 10)
    5
    """
    difference = (desired_angle - angle + 180) % 360 - 180
    return angle + max(-max_turn, min(max_turn, difference))


# ---------------------------------------------------------------------------------------------------------------------
# Projectiles


class NavyBolt(Bullet):
    """A blue tracer round. Doesn't fly as far as normal bullets, so it hits less bystanders."""

    DAMAGE = 10
    LIFETIME = 1.8
    LENGTH = 45.0
    THICKNESS = 4.0
    MIN_PIXELS = 2.0

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a glowing line."""
        zoom = camera._zoom  # noqa: SLF001
        length = max(self.LENGTH, 4 * self.MIN_PIXELS / zoom)
        tail = Pos(self, self.relative_vel * (-length / max(1.0, self.relative_vel.length())))
        camera.draw_line(color or self.color, self, tail, max(self.THICKNESS, self.MIN_PIXELS / zoom))
        if self.THICKNESS * zoom > self.MIN_PIXELS:
            camera.draw_hairline(NAVY_WHITE, self, tail)


class PointDefenseRound(NavyBolt):
    """A weak and slow round. Slow, because interception needs both projectiles to be close at the end of a step."""

    DAMAGE = 4
    LIFETIME = 0.8
    LENGTH = 14.0
    THICKNESS = 2.5
    MIN_PIXELS = 1.0


class Shell(NavyBolt):
    """What cruisers shoot."""

    DAMAGE = 30
    LIFETIME = 2.2
    LENGTH = 80.0
    THICKNESS = 9.0
    MIN_PIXELS = 3.0


class DecoyFlare(Flare):
    """A short-lived flare, mostly harmless to ships."""

    DAMAGE = 2
    LIFETIME = 2.0

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a fading spark."""
        camera.draw_circle(color or NAVY_GLOW.lerp(NAVY_DEEP, 1 - max(0.0, self.lifetime / self.LIFETIME)), self, 5)


class NavyRocket(Rocket):
    """A rocket that finds something else to do when its target is gone."""

    def on_step(self, universe: Universe, dt: float) -> None:
        """Retarget, or self-destruct instead of becoming a danger to friends."""
        super().on_step(universe, dt)
        if self.target.health > 0 or self.owner is None:
            return
        hostiles = [ship for ship in universe.ships if ship.targetable and self.owner.is_hostile_to(ship)]
        hostiles = [ship for ship in hostiles if ship.health > 0]
        if hostiles:
            self.target = min(hostiles, key=self.distance_squared_to)
        else:
            self.lifetime = min(self.lifetime, 0.5)


# ---------------------------------------------------------------------------------------------------------------------
# Turrets


@dataclass
class TurretSpec:
    """How a turret looks, and how good it is.

    `mount` is relative to the ship, in multiples of its radius. (1, 0) is at its nose, (0, 1) at its right.
    """

    mount: tuple[float, float]
    size: float = 0.2
    round_type: type[Bullet] = NavyBolt
    speed: float = 2200.0
    cooldown: float = 0.3
    turn_rate: float = 160.0
    reach: float = 3000.0
    point_defense: bool = False
    """Whether to prefer shooting down rockets."""


class Turret:
    """A gun that aims independently of the ship it's mounted on."""

    def __init__(self, spec: TurretSpec, index: int) -> None:
        """Create the turret `index` of a ship."""
        self.spec = spec
        self.index = index
        self.angle = 0.0
        self.cooldown = random.uniform(0, spec.cooldown)
        self.recoil = 0.0

    def position(self, ship: FleetShip) -> Vec2:
        """Return the turret's position relative to `ship`."""
        (x, y) = self.spec.mount
        forward = ship.get_faced_direction()
        return ship.radius * (x * forward + y * Vec2(-forward.y, forward.x))

    def choose_target(self, ship: FleetShip) -> PosVel | None:
        """Pick a target, such that the ship's turrets don't all pick the same one."""
        spec = self.spec
        reach_squared = spec.reach**2
        if spec.point_defense and ship.incoming:
            rocket = ship.incoming[self.index % len(ship.incoming)]
            if rocket.lifetime > 0 and rocket.distance_squared_to(ship) < reach_squared:
                return rocket
        hostiles = [h for h in ship.hostiles if h.health > 0 and h.distance_squared_to(ship) < reach_squared]
        return hostiles[self.index % min(3, len(hostiles))] if hostiles else None

    def step(self, ship: FleetShip, dt: float) -> None:
        """Aim and shoot."""
        self.cooldown = max(0.0, self.cooldown - dt)
        self.recoil = max(0.0, self.recoil - 5 * dt)
        target = self.choose_target(ship) if ship.hostiles or ship.incoming else None
        if target is None:
            self.angle = turn_towards(self.angle, ship.angle, self.spec.turn_rate * dt)
            return
        position = self.position(ship)
        delta = target.pos_relative_to(ship) - position
        vel = target.vel_relative_to(ship)
        aim, time = intercept(delta, vel, self.spec.speed)
        if isinstance(target, Rocket):
            # Rockets accelerate all the time, so their average velocity until the hit will be different
            vel += target.forward * (0.5 * time * target.THRUST / target.mass)
            aim, time = intercept(delta, vel, self.spec.speed)
        desired_angle = math.degrees(math.atan2(aim.y, aim.x))
        self.angle = turn_towards(self.angle, desired_angle, self.spec.turn_rate * dt)
        if self.cooldown > 0 or abs((desired_angle - self.angle + 180) % 360 - 180) > 1:
            return
        direction = Vec2(1, 0).rotate(self.angle)
        reach = self.spec.speed * self.spec.round_type.LIFETIME
        if not is_shot_clear(ship, direction, self.spec.speed, time * self.spec.speed, ship.friends, reach):
            self.cooldown = THINK_INTERVAL
            return
        self.cooldown = self.spec.cooldown * random.uniform(0.9, 1.1)
        self.recoil = 1.0
        muzzle = position + direction * self.spec.size * 2.4 * ship.radius
        projectile = self.spec.round_type(ship, muzzle, direction * self.spec.speed, ship.projectile_color)
        projectile.already_hit.add(id(ship))  # Turrets shoot over their own ship
        ship.launch(projectile)

    def draw(self, ship: FleetShip, camera: Camera, tint: Callable[[Color], Color]) -> None:
        """Draw the barrel and its base."""
        center = Pos(ship, self.position(ship))
        size = self.spec.size * ship.radius
        direction = Vec2(1, 0).rotate(self.angle)
        barrel = direction * size * (2.4 - 0.6 * self.recoil)
        camera.draw_line(tint(NAVY_DEEP), center, Pos(center, barrel), size * 0.7)
        camera.draw_circle(tint(NAVY_BLUE), center, size)
        camera.draw_circle(tint(NAVY_WHITE), center, size * 0.5)


# ---------------------------------------------------------------------------------------------------------------------
# Squads


def wedge(index: int, spacing: float) -> Vec2:
    """Return the position of the ship `index` in a V, relative to its tip (which is index 0), flying to the right.

    >>> wedge(1, 100), wedge(2, 100), wedge(3, 100)
    (Vector2(-80, 100), Vector2(-80, -100), Vector2(-160, 200))
    """
    row = (index + 1) // 2
    return Vec2(-0.8 * spacing * row, spacing * row * (1 if index % 2 else -1))


def column(index: int, spacing: float) -> Vec2:
    """Return the position of the ship `index` in two parallel lines."""
    return Vec2(-spacing * (index // 2) - 0.5 * spacing * (index % 2), spacing * 0.8 * (index % 2))


def screen(index: int, spacing: float) -> Vec2:
    """Return the position of the ship `index` when guarding the flanks of a column. Index 0 is what's guarded."""
    row = (index - 1) // 2
    return Vec2(1.5 * spacing * (1 - row), spacing * (2.4 if index % 2 else -1.6))


@dataclass(eq=False)
class Squad:
    """Ships that fly together. Every `FleetShip` is in exactly one squad.

    By default, a squad hunts the closest hostiles, and gathers around `home` afterwards.
    """

    members: list[FleetShip] = field(default_factory=list)
    wards: list[Ship] = field(default_factory=list)
    """Ships to protect. If there are any left, the formation is centered on the first one."""
    leash: float = 3500.0
    """How far away from a ward hostiles may be to get attacked."""
    course: Vec2 | None = None
    """Where to fly instead of hunting: A velocity relative to `frame`."""
    frame: PosVel | None = None
    home: Ship | None = None
    station: Vec2 = field(default_factory=lambda: Vec2(random.uniform(350, 700), 0).rotate(random.uniform(0, 360)))
    """Where to wait, relative to `home`."""
    formation: Callable[[int, float], Vec2] = wedge
    spacing: float = 90.0
    heading: float = field(default_factory=lambda: random.uniform(0, 360))
    """The direction the formation points towards, in degrees."""

    def __post_init__(self) -> None:
        """Take over all `members` from their old squads."""
        members, self.members = self.members, []
        for ship in members:
            self.add(ship)

    def add(self, ship: FleetShip) -> None:
        """Add a ship. It leaves its old squad."""
        if ship in ship.squad.members:
            ship.squad.members.remove(ship)
        ship.squad = self
        self.members.append(ship)

    def travel(self, course: Vec2, relative_to: PosVel) -> None:
        """Fly with the velocity `course`, relative to how `relative_to` is moving right now."""
        self.course = course
        self.frame = PosVel(relative_to, Vec2(0, 0), Vec2(0, 0))
        self.heading = math.degrees(math.atan2(course.y, course.x))

    @property
    def ward(self) -> Ship | None:
        """The most important living ward."""
        return next((ward for ward in self.wards if ward.health > 0), None)

    @property
    def leader(self) -> Ship | None:
        """The ship in the center of the formation."""
        return self.ward or next((ship for ship in self.members if ship.health > 0), None)

    def slot(self, ship: FleetShip) -> Vec2:
        """Return where `ship` should be, relative to the leader."""
        index = self.members.index(ship) + (1 if self.ward else 0)
        biggest = max(10.0, *(member.radius for member in self.members))
        return self.formation(index, self.spacing + 3 * (biggest - 10)).rotate(self.heading)

    def maintain(self, dt: float) -> None:
        """Forget dead ships and turn the formation. Call this regularly for one of the members."""
        if any(ship.health <= 0 for ship in self.members):
            self.members = [ship for ship in self.members if ship.health > 0]
        leader = self.leader
        if leader is None:
            return
        if self.course is not None:
            desired = self.course
        elif isinstance(leader, FleetShip):
            if self.ward is not None:
                desired = Vec2(1, 0).rotate(leader.squad.heading)
            elif leader.has_hostile_target():
                desired = leader.target.pos_relative_to(leader)
            else:
                return
        else:
            desired = leader.get_faced_direction()
        angle = math.degrees(math.atan2(desired.y, desired.x))
        self.heading = turn_towards(self.heading, angle, FORMATION_TURN_RATE * dt)


# ---------------------------------------------------------------------------------------------------------------------
# AI


class FleetAI(EnemyAI):
    """Flies in formation, dogfights, and avoids friends in the line of fire.

    Dogfighting alternates between attacks (nose towards the target, shooting) and breaks (turning away to get
    somewhere else). Ships with strafing thrusters use them for dodging during attacks.
    """

    ship: FleetShip

    def __init__(self, ship: FleetShip) -> None:
        """Create a new AI controller."""
        super().__init__(ship)
        self.desired_direction: Vec2 | None = None  # type: ignore[assignment]
        self.contact = False
        """Whether there's a hostile close to this ship."""
        self.engaged = False
        """Whether this ship is fighting, instead of flying in formation."""
        self.shot_clear = True
        self.blocked_time = 0.0
        self.avoidance = Vec2(0, 0)
        """Change of velocity needed to not collide with anything."""
        self.think_timer = random.uniform(0, THINK_INTERVAL)
        self.breaking = False
        self.side = random.choice([-1, 1])
        self.phase_timer = random.uniform(1.0, 5.0)
        self.jink_timer = 0.0
        self.retreat_timer = 0.0
        self.retreat_cooldown = 0.0

    def step(self, dt: float) -> None:
        """Decide what the ship does. Expensive decisions are only made sometimes, in `think`."""
        ship = self.ship
        self.think_timer -= dt
        if self.think_timer <= 0:
            self.think_timer += THINK_INTERVAL
            self.think(THINK_INTERVAL)
        self.retreat_timer -= dt
        self.retreat_cooldown -= dt

        ship.shooting = False
        ship.strafe = 0
        ship.maneuver = None
        self.delta_target = ship.target.pos_relative_to(ship)
        self.delta_target_vel = ship.target.vel_relative_to(ship)
        if self.avoidance.length_squared() > EMERGENCY**2:
            self.fly(self.avoidance)
        elif self.engaged and self.delta_target != Vec2(0, 0):
            if self.retreat_timer > 0:
                self.retreat()
            else:
                self.fight(dt)
        else:
            self.travel()
        ship.rotation_state = ship.calculate_rotation(self.desired_direction)

    def think(self, dt: float) -> None:
        """Do everything that's too expensive for doing it every step."""
        ship = self.ship
        squad = ship.squad
        if next((member for member in squad.members if member.health > 0), None) is ship:
            squad.maintain(dt)
        self.avoidance = self.calculate_avoidance()
        self.engaged = self.wants_to_fight()
        if self.engaged:
            speed = ship._SHIP_PROJECTILE_SPEED  # noqa: SLF001
            distance = ship.target.distance_to(ship)
            self.shot_clear = is_shot_clear(ship, ship.get_faced_direction(), speed, distance, ship.friends, 5000)
            self.blocked_time = 0.0 if self.shot_clear else self.blocked_time + dt
            if ship.health < RETREAT_HEALTH * ship.MAX_HEALTH and self.retreat_cooldown <= 0:
                self.retreat_timer = RETREAT_DURATION
                self.retreat_cooldown = RETREAT_COOLDOWN

    def wants_to_fight(self) -> bool:
        """Return whether to break formation and attack the target."""
        ship = self.ship
        if not ship.has_hostile_target():
            self.contact = False
            return False
        squad = ship.squad
        ward = squad.ward
        if ward is not None:
            # Once a fight started, finish it
            leash_squared = (squad.leash * (1.4 if self.engaged else 1)) ** 2
            if ship.target.distance_squared_to(ward) > leash_squared or ship.distance_squared_to(ward) > leash_squared:
                self.contact = False
                return False
        distance_squared = ship.distance_squared_to(ship.target)
        self.contact = distance_squared < (DISENGAGE_RANGE if self.contact else CONTACT_RANGE) ** 2
        if self.contact:
            return True
        if distance_squared < SQUAD_CONTACT_RANGE**2 and any(
            isinstance(member.ai, FleetAI) and member.ai.contact for member in squad.members
        ):
            return True
        # Fast ships don't wait for the slow ones if somebody important is in danger
        home = squad.home
        return (
            home is not None
            and ship.ACCELERATION >= RESCUE_ACCELERATION
            and distance_squared < RESCUE_RANGE**2
            and ship.target.distance_squared_to(home) < CONTACT_RANGE**2
        )

    # Flying

    def fly(self, change: Vec2, aim: Vec2 | None = None) -> None:
        """Change velocity by about `change`, while facing towards `aim`, if there is one."""
        ship = self.ship
        change = change - ship.gravity * GRAVITY_ANTICIPATION
        if ship.MANEUVER_ACCELERATION > 0 and change.length_squared() > VELOCITY_TOLERANCE**2:
            ship.maneuver = change.normalize()
        facing = ship.get_faced_direction()
        along = change.dot(facing)
        if aim is not None:
            self.desired_direction = aim
            if abs(along) < VELOCITY_TOLERANCE:
                ship.thrust_state = ThrustState.NONE
            else:
                ship.thrust_state = ThrustState.FORWARD if along > 0 else ThrustState.BACKWARD
            return
        size = change.length()
        if size < VELOCITY_TOLERANCE:
            ship.thrust_state = ThrustState.NONE
            self.desired_direction = Vec2(1, 0).rotate(ship.squad.heading)
            return
        # Small corrections are possible without turning around
        backwards = along < 0 and size < 0.5 * ship.ACCELERATION
        self.desired_direction = -change if backwards else change
        if abs(along) < 0.8 * size:
            ship.thrust_state = ThrustState.NONE
        elif along > 0:
            ship.thrust_state = ThrustState.FORWARD
        else:
            ship.thrust_state = ThrustState.BACKWARD if backwards else ThrustState.NONE

    def arrive(self, delta: Vec2, vel: Vec2, max_speed: float = 900.0) -> Vec2:
        """Return how velocity should change to come to a stop at a point at `delta`, moving with `vel`."""
        distance = delta.length()
        if distance < 1:
            return vel
        # The first one gets rid of overshooting nearby, the second one makes sure that we're able to brake.
        speed = min(max_speed, 0.8 * distance, math.sqrt(0.6 * self.ship.ACCELERATION * distance))
        return delta * (speed / distance) + vel

    def travel(self) -> None:
        """Fly in formation, or lead it."""
        ship = self.ship
        squad = ship.squad
        leader = squad.leader
        if leader is not None and leader is not ship:
            change = self.arrive(leader.pos_relative_to(ship) + squad.slot(ship), leader.vel_relative_to(ship))
        elif squad.course is not None and squad.frame is not None:
            change = squad.course * self.patience() + squad.frame.vel_relative_to(ship)
        elif ship.has_hostile_target():
            max_speed = 700.0 * self.patience()
            change = self.arrive(self.delta_target, self.delta_target_vel, max_speed)
        elif squad.home is not None and squad.home.health > 0:
            home = squad.home
            change = self.arrive(home.pos_relative_to(ship) + squad.station, home.vel_relative_to(ship))
        else:
            change = Vec2(0, 0)
        self.fly(change + self.avoidance)

    def patience(self) -> float:
        """Return how fast to lead, from 0 to 1. Leaders wait for the others."""
        ship = self.ship
        furthest = max((ship.distance_squared_to(member) for member in ship.squad.members), default=0.0)
        return 1.0 if furthest < 1200**2 else 0.5

    def calculate_avoidance(self) -> Vec2:
        """Return how velocity should change to avoid collisions with ships, planets, stars, and bodies."""
        ship = self.ship
        result = Vec2(0, 0)
        for other in ship.neighbors:
            safe = 1.3 * (ship.radius + other.radius) + SEPARATION_MARGIN
            push = self.dodge(other, safe, SEPARATION_HORIZON)
            if push is not None:
                # The smaller ship has to move out of the way
                result += push * min(1.5, max(0.15, 2 * other.mass / (other.mass + ship.mass)))
        for hazard in ship.hazards:
            safe = max(hazard.radius * 1.2 + ship.radius + HAZARD_MARGIN, ship.escape_radius(hazard))
            push = self.dodge(hazard, safe, HAZARD_HORIZON)
            if push is None:
                continue
            result += push * 2
            # Actually crashing is much worse than just being close, or being somewhere with a lot of gravity
            push = self.dodge(hazard, hazard.radius + ship.radius + CRASH_MARGIN, HAZARD_HORIZON)
            if push is not None:
                result += push * 6
        return result

    def dodge(self, other: Disk, safe: float, horizon: float) -> Vec2 | None:
        """Return how velocity should change to stay `safe` away from other's center for the next `horizon` seconds."""
        delta = other.pos_relative_to(self.ship)
        vel = other.vel_relative_to(self.ship)
        speed_squared = vel.length_squared()
        time = 0.0 if speed_squared == 0 else max(0.0, min(horizon, -delta.dot(vel) / speed_squared))
        miss = delta + vel * time
        distance = miss.length()
        if distance >= safe:
            return None
        if distance < 0.05 * safe:  # Straight towards it: Any side is as good as the other
            miss = Vec2(-vel.y, vel.x) if speed_squared > 0 else Vec2(1, 0)
        strength = (1 - distance / safe) * (1 - time / (1.3 * horizon))
        return -miss.normalize() * 300 * strength

    # Fighting

    def fight(self, dt: float) -> None:
        """Dogfight."""
        ship = self.ship
        distance = self.delta_target.length()
        radial = self.delta_target / distance
        self.phase_timer -= dt
        if self.breaking:
            if self.phase_timer <= 0:
                self.breaking = False
                self.phase_timer = random.uniform(2.5, 6.0)
            tangential = Vec2(-radial.y, radial.x) * self.side
            wanted = tangential * 280 + radial * max(-200.0, min(200.0, 0.3 * (distance - 1000)))
            self.fly(wanted + self.delta_target_vel + self.avoidance)
            return
        max_speed = 500.0 if distance < CONTACT_RANGE else 900.0
        wanted = radial * max(-150.0, min(max_speed, 0.4 * (distance - ship.DOGFIGHT_RANGE)))
        aim, _time = intercept(self.delta_target, self.delta_target_vel, ship._SHIP_PROJECTILE_SPEED)  # noqa: SLF001
        self.fly(wanted + self.delta_target_vel + self.avoidance, aim)
        ship.shooting = distance < GUN_RANGE and self.shot_clear and self.is_facing(aim, ship.target.radius)
        if distance < CONTACT_RANGE:
            self.jink(dt)
            if self.phase_timer <= 0 or self.blocked_time > 0.8:
                self.breaking = True
                self.phase_timer = random.uniform(1.0, 1.6)
                self.blocked_time = 0.0

    def jink(self, dt: float) -> None:
        """Strafe unpredictably. Bullets need a while to arrive, so changing direction makes them miss."""
        ship = self.ship
        self.jink_timer -= dt
        if self.jink_timer <= 0:
            self.jink_timer = random.uniform(0.35, 1.0)
            # Usually change direction, but not if that means to continue flying sideways very fast
            facing = ship.get_faced_direction()
            sideways = -self.delta_target_vel.dot(Vec2(-facing.y, facing.x))
            if abs(sideways) > MAX_SIDEWAYS_SPEED:
                self.side = -1 if sideways > 0 else 1
            elif self.blocked_time == 0 and random.random() < 0.75:
                self.side = -self.side
        ship.strafe = self.side

    def is_facing(self, aim: Vec2, target_radius: float) -> bool:
        """Return whether shooting now would come close to hitting something with `target_radius` at `aim`."""
        facing = self.ship.get_faced_direction()
        return facing.dot(aim) > 0 and abs(facing.cross(aim)) < 2 * target_radius + 0.03 * aim.length()

    def retreat(self) -> None:
        """Run away from the target, towards the closest big friend."""
        ship = self.ship
        wanted = -self.delta_target.normalize()
        havens = [friend for friend in ship.friends if friend.radius > 1.4 * ship.radius]
        if havens:
            haven = min(havens, key=ship.distance_squared_to).pos_relative_to(ship)
            if haven != Vec2(0, 0):
                wanted += haven.normalize()
        self.fly(wanted * 350 + self.delta_target_vel + self.avoidance)


class LineAI(FleetAI):
    """For big ships: Stays at a distance and circles the target slowly, instead of dogfighting."""

    PREFERRED_RANGE = 2600.0
    SHOOTING_RANGE = 4500.0
    AIMS_HULL = True
    """Whether the ship has weapons that need the hull to point at the target."""

    def fight(self, dt: float) -> None:
        """Shoot from afar."""
        ship = self.ship
        distance = self.delta_target.length()
        radial = self.delta_target / distance
        tangential = Vec2(-radial.y, radial.x) * self.side
        wanted = tangential * 70 + radial * max(-90.0, min(300.0, 0.3 * (distance - self.PREFERRED_RANGE)))
        change = wanted + self.delta_target_vel + self.avoidance
        if self.AIMS_HULL:
            self.phase_timer -= dt
            if self.phase_timer < -1.5:
                self.phase_timer = random.uniform(3, 5)
            if self.phase_timer < 0 and change.length() > 40:
                self.fly(change)
                return
            aim, _time = intercept(self.delta_target, self.delta_target_vel, ship._SHIP_PROJECTILE_SPEED)  # noqa: SLF001
            self.fly(change, aim)
            # Only rocket-launchers are used by this AI, no need to be precise
            ship.shooting = distance < self.SHOOTING_RANGE and self.shot_clear and self.is_facing(aim, 60)
        elif change.length() > 40:
            self.fly(change)
        else:
            # Show the broadside
            self.fly(Vec2(0, 0), tangential)


class CapitalAI(LineAI):
    """Leaves the shooting to turrets."""

    PREFERRED_RANGE = 1300.0
    AIMS_HULL = False


class MerchantAI(FleetAI):
    """Follows the course, and flees from hostiles."""

    PANIC_RANGE = 2500.0

    def __init__(self, ship: FleetShip) -> None:
        """Create a new AI controller."""
        super().__init__(ship)
        self.panicking = False

    def wants_to_fight(self) -> bool:
        """Notice threats, but never fight."""
        ship = self.ship
        panic_range = self.PANIC_RANGE * (1.4 if self.panicking else 1)
        self.panicking = ship.has_hostile_target() and ship.distance_squared_to(ship.target) < panic_range**2
        return False

    def travel(self) -> None:
        """Plod along, or run."""
        if not self.panicking:
            super().travel()
            return
        ship = self.ship
        away = Vec2(0, 0)
        for hostile in ship.hostiles[:5]:
            delta = ship.pos_relative_to(hostile)
            away += delta / max(1.0, delta.length_squared())
        if away == Vec2(0, 0):
            away = -self.delta_target if self.delta_target != Vec2(0, 0) else ship.get_faced_direction()
        # Don't lose the course completely
        wanted = away.normalize() * 220
        squad = ship.squad
        if squad.course is not None and squad.frame is not None:
            self.fly(wanted + squad.course + squad.frame.vel_relative_to(ship) + self.avoidance)
        else:
            self.fly(wanted + self.delta_target_vel + self.avoidance)


# ---------------------------------------------------------------------------------------------------------------------
# Ships

type Shape = tuple[Color, tuple[tuple[float, float], ...]]


def mirrored(color: Color, *points: tuple[float, float]) -> tuple[Shape, Shape]:
    """Return a polygon and its mirror image, with the right one being in the shade."""
    return (color, tuple((x, -y) for x, y in points)), (color.lerp(NAVY_DEEP, 0.22), points)


def box(color: Color, x: float, y: float, length: float, width: float) -> Shape:
    """Return a rectangle around (x, y)."""
    (dx, dy) = (length / 2, width / 2)
    return color, ((x + dx, y + dy), (x + dx, y - dy), (x - dx, y - dy), (x - dx, y + dy))


_last_message: WeakKeyDictionary[Universe, float] = WeakKeyDictionary()


def radio(universe: Universe, text: str, color: Color = NAVY_GLOW, *, urgent: bool = False) -> bool:
    """Show a radio message, unless there was one a moment ago. Return whether it was sent."""
    if not urgent and universe.time - _last_message.get(universe, -math.inf) < RADIO_SILENCE:
        return False
    _last_message[universe] = universe.time
    universe.events.emit(Message(text, color, 3.0))
    return True


class FleetShip(BulletEnemy):
    """A ship using `FleetAI`, for any faction. Knows what's around it and may have turrets."""

    ACCELERATION = 250.0
    ROTATION_ACCELERATION = 630.0
    STRAFE_ACCELERATION = 0.0
    """If > 0, the ship can also thrust sideways while dogfighting."""
    MANEUVER_ACCELERATION = 0.0
    """If > 0, the ship has weak thrusters in every direction. For ships that take forever to turn around."""
    DOGFIGHT_RANGE = 1200.0
    TURRETS: ClassVar[Sequence[TurretSpec]] = ()
    HAS_FLARES = False
    FLARE_COOLDOWN = 7.0
    NUM_FLARES = 14
    CALLSIGNS: ClassVar[Sequence[str]] = ()

    # Looks. Coordinates are in multiples of the radius, (1, 0) is forward and (0, 1) is right.
    HULL: ClassVar[Sequence[Shape]] = ()
    ENGINES: ClassVar[Sequence[tuple[float, float, float]]] = ((-1.0, 0.0, 0.5),)
    """Position and width of each flame."""
    MARKER_COLOR = NAVY_BLUE

    def __init_subclass__(cls) -> None:
        """Calculate how much thrust is needed for the wanted acceleration."""
        super().__init_subclass__()
        size = cls.SIZE or 10.0
        cls.THRUST = cls.thrust_for(size, cls.ACCELERATION)
        cls.ROTATION_THRUST = cls.rotation_thrust_for(size, cls.ROTATION_ACCELERATION)

    def __init__(self, relative_to: PosVel, config: EnemyConfig) -> None:
        """Create a new ship, in its own squad. Use `Squad` to change that."""
        super().__init__(relative_to, config)
        self.squad: Squad = Squad()
        self.squad.members.append(self)
        if not self.is_hostile_to(self.target):
            if isinstance(self.target, PlayerShip):
                self.squad.home = self.target
            self.target = self
        self.callsign = random.choice(self.CALLSIGNS) if self.CALLSIGNS else self.NAME
        self.turrets = [Turret(spec, i) for i, spec in enumerate(self.TURRETS)]
        self.friends: list[Ship] = []
        """Everyone who shouldn't be shot."""
        self.hostiles: list[Ship] = []
        """Hostile ships in reach, closest first."""
        self.neighbors: list[Ship] = []
        """Ships close enough to collide with."""
        self.hazards: list[Disk] = []
        """Planets etc. close enough to collide with."""
        self.incoming: list[Rocket] = []
        """Hostile rockets, closest first. Only known to ships that can do something about them."""
        self.sense_timer = random.uniform(0, 0.02)
        self.radar_timer = random.uniform(0, RADAR_INTERVAL)
        self.betrayed_by_player = False
        self.maneuver: Vec2 | None = None
        """Where the maneuvering thrusters push towards."""
        self.gravity = Vec2(0, 0)
        """Acceleration caused by the star."""
        self.strafe = 0
        """1 if thrusting to the right, -1 if thrusting to the left."""

    def new_ai(self) -> EnemyAI:
        """Create the AI."""
        return FleetAI(self)

    def has_hostile_target(self) -> bool:
        """Return whether the target can and should be attacked. It may also just be a placeholder."""
        target = self.target
        return target.health > 0 and target.targetable and self.is_hostile_to(target)

    def escape_radius(self, hazard: Disk) -> float:
        """Return how close to `hazard` gravity becomes too strong for comfort."""
        tolerable = max(0.3 * self.ACCELERATION, 0.5 * self.MANEUVER_ACCELERATION)
        return math.sqrt(GRAVITATIONAL_CONSTANT * hazard.mass / tolerable)

    def retarget(self, ships: Iterable[Ship]) -> None:
        """Choose the best target. Unlike other ships, forget about the target if there's nobody to attack."""
        ships = list(ships)
        hostiles = [ship for ship in ships if ship.targetable and ship.health > 0 and self.is_hostile_to(ship)]
        if not hostiles:
            self.target = self
            return
        attackers: dict[int, int] = {}
        for ship in ships:
            if isinstance(ship, BulletEnemy) and ship is not self:
                attackers[id(ship.target)] = attackers.get(id(ship.target), 0) + 1
        self.target = min(hostiles, key=lambda ship: self.target_score(ship, attackers.get(id(ship), 0)))

    def target_score(self, ship: Ship, attackers: int) -> float:
        """Return how unattractive a target is, in units of distance."""
        # Big ships have enough space for more attackers
        score = self.distance_to(ship) + CROWDING_PENALTY * attackers * 10 / ship.radius
        if ship is self.target:
            score -= 400
        if isinstance(ship, BulletEnemy) and ship.target is self:
            score -= 300
        ward = self.squad.ward
        if ward is not None:
            score += ship.distance_to(ward)
        return score

    def on_step(self, universe: Universe, dt: float) -> None:
        """Look around."""
        super().on_step(universe, dt)
        self.sense_timer -= dt
        if self.sense_timer <= 0:
            self.sense_timer = SENSE_INTERVAL
            self.sense(universe)
            self.chatter(universe)
        if self.HAS_FLARES or any(spec.point_defense for spec in self.TURRETS):
            self.radar_timer -= dt
            if self.radar_timer <= 0:
                self.radar_timer = RADAR_INTERVAL
                self.scan_for_rockets(universe)

    def sense(self, universe: Universe) -> None:
        """Update what the ship knows about its surroundings."""
        friends: list[Ship] = []
        hostiles: list[tuple[float, Ship]] = []
        neighbors: list[Ship] = []
        for ship in universe.ships:
            if ship is self or ship.health <= 0:
                continue
            distance_squared = self.distance_squared_to(ship)
            if distance_squared > AWARENESS_RANGE**2:
                continue
            if not self.is_hostile_to(ship):
                friends.append(ship)
            elif ship.targetable:
                hostiles.append((distance_squared, ship))
            closing_speed = self.vel_relative_to(ship).length()
            if distance_squared < (150 + 2 * (self.radius + ship.radius) + SEPARATION_HORIZON * closing_speed) ** 2:
                neighbors.append(ship)
        hostiles.sort(key=lambda pair: pair[0])
        self.friends = friends
        self.hostiles = [ship for _distance, ship in hostiles]
        self.neighbors = neighbors

        self.hazards = []
        star = universe.star
        self.gravity = self.gravitational_force(star) / self.mass if star else Vec2(0, 0)
        for disk in (*universe.planets, *universe.bodies, *((star,) if star else ())):
            size = max(1.2 * disk.radius, self.escape_radius(disk))
            reach = 400 + self.radius + size + HAZARD_HORIZON * self.vel_relative_to(disk).length()
            if self.distance_squared_to(disk) < reach**2:
                self.hazards.append(disk)

    def scan_for_rockets(self, universe: Universe) -> None:
        """Find hostile rockets nearby, and release flares if one is about to hit."""
        reach_squared = max([600.0, *(spec.reach for spec in self.TURRETS if spec.point_defense)]) ** 2
        orphans = universe._orphaned_projectiles  # noqa: SLF001
        found = []
        for projectiles in (orphans, *(ship.projectiles for ship in universe.ships if self.is_hostile_to(ship))):
            for projectile in projectiles:
                if not isinstance(projectile, Rocket):
                    continue
                if projectile.owner is not None and not self.is_hostile_to(projectile.owner):
                    continue
                distance_squared = projectile.distance_squared_to(self)
                # Ignore those that have already flown past everyone
                if distance_squared < reach_squared and not self.is_hostile_to(projectile.target):
                    found.append((distance_squared, projectile))
        found.sort(key=lambda pair: pair[0])
        self.incoming = [rocket for _distance, rocket in found]
        if self.HAS_FLARES and self.incoming and self.flare_cooldown_timer <= 0:
            rocket = self.incoming[0]
            delta = rocket.pos_relative_to(self)
            closing = -delta.dot(rocket.vel_relative_to(self))
            self.releasing_flares = closing > 0 and delta.length() < self.radius + 0.6 * closing / delta.length()

    def handle_flares(self, dt: float) -> None:
        """Release a fan of flares towards the closest rocket."""
        self.flare_cooldown_timer = max(0.0, self.flare_cooldown_timer - dt)
        if not self.releasing_flares or self.flare_cooldown_timer > 0 or not self.incoming:
            return
        self.releasing_flares = False
        self.flare_cooldown_timer = self.FLARE_COOLDOWN
        towards = self.incoming[0].pos_relative_to(self)
        if towards == Vec2(0, 0):
            return
        towards = towards.normalize()
        for i in range(self.NUM_FLARES):
            direction = towards.rotate(100 * (i / (self.NUM_FLARES - 1) - 0.5) + random.uniform(-4, 4))
            flare = DecoyFlare(self, direction * self.radius * 1.3, direction * random.uniform(120, 260))
            flare.already_hit.update(map(id, self.friends))  # Flares are released close to friends, so be nice
            self.launch(flare)

    def suffer_damage(self, damage: float, attacker: Ship | None = None) -> None:
        """Lose health, and take it personally if it's the player's fault."""
        super().suffer_damage(damage, attacker)
        if (
            damage > 0
            and attacker is not None
            and attacker.faction == Faction.PLAYER
            and not self.is_hostile_to(attacker)
        ):
            self.betrayed_by_player = True

    def chatter(self, universe: Universe) -> None:
        """Send radio messages."""

    def repair_refuel(self) -> None:
        """Repair and refuel."""
        super().repair_refuel()
        self.fuel = min(FUEL, self.fuel + FUEL_BONUS)

    def step(self, dt: float) -> None:
        """Step the ship and its turrets."""
        super().step(dt)
        if self.strafe and self.STRAFE_ACCELERATION > 0 and self.fuel > FUEL_USAGE * 2:
            right = Vec2(-self.forward.y, self.forward.x)
            self.apply_force(right * (self.strafe * self.STRAFE_ACCELERATION * self.mass), dt)
            self.fuel -= FUEL_USAGE
        if self.maneuver is not None and self.fuel > FUEL_USAGE * 2:
            self.apply_force(self.maneuver * (self.MANEUVER_ACCELERATION * self.mass), dt)
        for turret in self.turrets:
            turret.step(self, dt)

    def tint(self, color: Color) -> Color:
        """Return the color, but redder if the ship has just been damaged."""
        if self.damage_indicator_timer <= 0:
            return color
        # Big ships are hit all the time, and should still be recognizable
        strength = 0.8 if self.radius < BIG else 0.4
        return color.lerp(HIT_COLOR, min(1.0, strength * self.damage_indicator_timer))

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw the ship's `HULL`, or only a marker if it's tiny."""
        forward = self.get_faced_direction() * self.radius
        right = Vec2(-forward.y, forward.x)
        zoom = camera._zoom  # noqa: SLF001
        if self.radius * zoom < TINY:
            # An arrowhead of always the same size
            scale = max(1.0, TINY / (self.radius * zoom))
            shape = ((1.5, 0.0), (-1.0, 1.0), (-0.5, 0.0), (-1.0, -1.0))
            points = [Pos(self, (x * forward + y * right) * scale) for x, y in shape]
            camera.draw_polygon(self.tint(self.MARKER_COLOR.lerp(NAVY_WHITE, 0.35)), points)
            return

        def draw_shape(color: Color, shape: Iterable[tuple[float, float]]) -> None:
            camera.draw_polygon(color, [Pos(self, x * forward + y * right) for x, y in shape])

        if self.thrust_state == ThrustState.FORWARD and self.fuel > FUEL_USAGE * 2:
            for x, y, width in self.ENGINES:
                for flame_color, scale in ((NAVY_BLUE, 1.0), (NAVY_GLOW, 0.7), (NAVY_WHITE, 0.35)):
                    length = width * random.uniform(1.8, 2.6) * scale
                    half_width = width * scale / 2
                    draw_shape(flame_color, ((x, y - half_width), (x - length, y), (x, y + half_width)))
        elif self.thrust_state == ThrustState.BACKWARD and self.fuel > FUEL_USAGE * 2:
            for side in (-1, 1):
                draw_shape(NAVY_GLOW, ((0.7, 0.45 * side), (1.3, 0.7 * side), (0.6, 0.75 * side)))
        if self.strafe and self.STRAFE_ACCELERATION > 0:
            side = -self.strafe
            draw_shape(NAVY_GLOW, ((0.4, 0.6 * side), (0.1, 2.2 * side), (-0.2, 0.6 * side)))
        for shape_color, shape in self.HULL:
            draw_shape(self.tint(color or shape_color), shape)
        for turret in self.turrets:
            turret.draw(self, camera, self.tint)


class NavyShip(FleetShip):
    """Base class of everything flying for the navy."""

    FACTION = Faction.NAVY
    SCORE_VALUE = 0
    _SHIP_COLOR = NAVY_WHITE

    def __init__(self, relative_to: PosVel, config: EnemyConfig) -> None:
        """Create a new navy-ship."""
        super().__init__(relative_to, config)
        self.projectile_color = Color(NAVY_BOLT)

    def new_bullet(self, pos: Vec2, vel: Vec2) -> Bullet:
        """Create a tracer round."""
        return NavyBolt(self, pos, vel, self.projectile_color)

    def chatter(self, universe: Universe) -> None:
        """Complain about friendly fire."""
        if self.betrayed_by_player:
            self.betrayed_by_player = False
            line = random.choice(["Check your fire!", "Watch it, we're on your side!", "Friendly! Friendly!"])
            radio(universe, f"{self.callsign}: {line}")


class NavyFighter(NavyShip):
    """The most basic navy ship: Fast, fragile, and good at dogfighting."""

    NAME = "Navy Fighter"
    MAX_HEALTH = 80
    MAX_SHIELD = 30
    ACCELERATION = 300.0
    ROTATION_ACCELERATION = 800.0
    STRAFE_ACCELERATION = 200.0
    _SHIP_GUN_COOLDOWN = 0.12

    HULL: ClassVar[Sequence[Shape]] = (
        *mirrored(NAVY_BLUE, (0.5, 0.2), (-0.8, 1.9), (-1.2, 1.9), (-0.8, 0.2)),
        *mirrored(NAVY_STEEL, (1.0, 0.95), (1.0, 1.1), (-0.6, 1.1), (-0.6, 0.95)),
        *mirrored(NAVY_WHITE, (2.2, 0.0), (0.5, 0.55), (-1.0, 0.45), (-1.0, 0.0)),
        (NAVY_DEEP, ((1.2, 0.0), (0.5, 0.25), (0.0, 0.0), (0.5, -0.25))),
    )
    ENGINES = ((-1.0, 0.0, 0.7),)

    def __init__(self, relative_to: PosVel, config: EnemyConfig) -> None:
        """Create a new fighter."""
        super().__init__(relative_to, config)
        self.next_gun = random.choice([-1, 1])

    def new_bullet(self, pos: Vec2, vel: Vec2) -> Bullet:
        """Alternate between the two guns."""
        self.next_gun = -self.next_gun
        offset = Vec2(-self.forward.y, self.forward.x) * self.radius * self.next_gun
        return super().new_bullet(pos - 1.5 * self.radius * self.forward + offset, vel)


class Corvette(NavyShip):
    """Shoots down rockets and missiles before they hit anyone."""

    NAME = "Navy Corvette"
    SIZE = 15.0
    MAX_HEALTH = 200
    MAX_SHIELD = 100
    ACCELERATION = 210.0
    ROTATION_ACCELERATION = 450.0
    STRAFE_ACCELERATION = 110.0
    HAS_FLARES = True
    DOGFIGHT_RANGE = 850.0  # Close enough for the turrets
    _SHIP_GUN_COOLDOWN = 0.12
    TURRETS = tuple(
        TurretSpec(
            mount,
            size=0.27,
            round_type=PointDefenseRound,
            speed=1500,
            cooldown=0.12,
            turn_rate=540,
            reach=1100,
            point_defense=True,
        )
        for mount in ((0.35, 0.0), (-0.6, 0.0))
    )

    HULL = (
        *mirrored(NAVY_STEEL, (0.2, 0.6), (-0.2, 1.3), (-1.0, 1.3), (-1.1, 0.5)),
        *mirrored(NAVY_BLUE, (-0.3, 1.1), (-0.45, 1.4), (-0.95, 1.4), (-0.95, 1.1)),
        *mirrored(NAVY_WHITE, (1.7, 0.0), (1.5, 0.35), (0.3, 0.75), (-1.0, 0.7), (-1.2, 0.35), (-1.2, 0.0)),
        *mirrored(NAVY_BLUE, (1.1, 0.0), (1.1, 0.42), (0.85, 0.52), (0.85, 0.0)),
    )
    ENGINES = ((-1.15, -0.4, 0.5), (-1.15, 0.4, 0.5))


class Frigate(NavyShip):
    """Fires salvos of rockets from behind the front line."""

    NAME = "Navy Frigate"
    SIZE = 24.0
    MAX_HEALTH = 400
    MAX_SHIELD = 250
    SHIELD_RECHARGE_RATE = 15.0
    ACCELERATION = 140.0
    MANEUVER_ACCELERATION = 50.0
    ROTATION_ACCELERATION = 220.0
    HAS_FLARES = True
    SALVO_SIZE = 8
    RELOAD_TIME = 3.5
    _SHIP_GUN_COOLDOWN = 0.14
    _SHIP_PROJECTILE_SPEED = 800.0
    TURRETS = tuple(
        TurretSpec(mount, size=0.19, cooldown=0.18, turn_rate=150, reach=3200) for mount in ((0.8, 0.0), (-0.6, 0.0))
    )

    HULL = (
        *mirrored(NAVY_DEEP, (0.7, 0.6), (0.7, 1.2), (-0.7, 1.2), (-0.7, 0.6)),
        *mirrored(NAVY_WHITE, (1.8, 0.0), (1.75, 0.5), (1.2, 0.6), (0.9, 0.35), (-0.9, 0.7), (-1.3, 0.6), (-1.3, 0.0)),
        *mirrored(NAVY_BLUE, (1.45, 0.0), (1.45, 0.55), (1.2, 0.6), (1.1, 0.5), (1.1, 0.0)),
        *mirrored(NAVY_STEEL, (0.55, 0.7), (0.55, 0.9), (0.2, 0.9), (0.2, 0.7)),
        *mirrored(NAVY_STEEL, (0.05, 0.7), (0.05, 0.9), (-0.3, 0.9), (-0.3, 0.7)),
        *mirrored(NAVY_SHADE, (0.45, 0.0), (0.35, 0.22), (-0.15, 0.22), (-0.15, 0.0)),
        box(NAVY_DEEP, 0.25, 0.0, 0.12, 0.3),
    )
    ENGINES = ((-1.3, -0.38, 0.4), (-1.3, 0.38, 0.4))

    def __init__(self, relative_to: PosVel, config: EnemyConfig) -> None:
        """Create a new frigate with loaded launchers."""
        super().__init__(relative_to, config)
        self.rockets_left = self.SALVO_SIZE
        self.reload_timer = 0.0

    def new_ai(self) -> EnemyAI:
        """Create the AI."""
        return LineAI(self)

    def handle_shooting(self, dt: float) -> None:
        """Fire salvos."""
        if self.rockets_left <= 0:
            self.reload_timer -= dt
            if self.reload_timer > 0:
                self.shooting = False
            else:
                self.rockets_left = self.SALVO_SIZE
        super().handle_shooting(dt)

    def new_bullet(self, _pos: Vec2, vel: Vec2) -> Bullet:
        """Launch a rocket out of the next tube, alternating between both sides."""
        self.rockets_left -= 1
        if self.rockets_left <= 0:
            self.reload_timer = self.RELOAD_TIME
        side = 1 if self.rockets_left % 2 else -1
        right = Vec2(-self.forward.y, self.forward.x)
        pos = self.radius * (0.8 * self.forward + side * right)
        return NavyRocket(self, pos, vel.rotate(side * (4 + 3 * self.rockets_left)), NAVY_GLOW, self.target)


class Cruiser(NavyShip):
    """A capital ship. Slow, but its turrets shoot at everything."""

    NAME = "Navy Cruiser"
    SIZE = 48.0
    MAX_HEALTH = 1500
    MAX_SHIELD = 900
    SHIELD_RECHARGE_RATE = 40.0
    ACCELERATION = 100.0
    MANEUVER_ACCELERATION = 80.0
    ROTATION_ACCELERATION = 60.0
    HAS_FLARES = True
    NUM_FLARES = 24
    TURRETS = (
        *(
            TurretSpec(mount, size=0.17, round_type=Shell, speed=1900, cooldown=0.8, turn_rate=80, reach=3600)
            for mount in ((1.0, 0.0), (0.05, 0.62), (0.05, -0.62), (-0.85, 0.0))
        ),
        *(
            TurretSpec(
                mount,
                size=0.09,
                round_type=PointDefenseRound,
                speed=1500,
                cooldown=0.13,
                turn_rate=540,
                reach=1100,
                point_defense=True,
            )
            for mount in ((0.55, 0.45), (0.55, -0.45), (-0.95, 0.7), (-0.95, -0.7))
        ),
    )
    CALLSIGNS = ("NS Resolute", "NS Vigilance", "NS Aurora", "NS Meridian", "NS Lighthouse", "NS Stubborn")

    HULL = (
        *mirrored(NAVY_DEEP, (0.45, 0.6), (0.25, 1.0), (-0.9, 1.05), (-1.1, 0.6)),
        *mirrored(NAVY_BLUE, (0.2, 0.9), (0.1, 1.08), (-0.8, 1.12), (-0.85, 0.92)),
        *mirrored(
            NAVY_WHITE,
            (1.75, 0.0),
            (1.6, 0.18),
            (0.9, 0.42),
            (0.5, 0.62),
            (0.3, 0.88),
            (-0.3, 0.88),
            (-0.6, 0.62),
            (-1.2, 0.8),
            (-1.35, 0.6),
            (-1.35, 0.0),
        ),
        *mirrored(NAVY_SHADE, (1.35, 0.0), (0.8, 0.26), (0.3, 0.32), (-1.15, 0.32), (-1.15, 0.0)),
        *mirrored(NAVY_BLUE, (0.72, 0.0), (0.72, 0.5), (0.6, 0.56), (0.6, 0.0)),
        *mirrored(NAVY_BLUE, (-1.05, 0.34), (-1.05, 0.73), (-1.17, 0.78), (-1.17, 0.34)),
        *mirrored(NAVY_WHITE, (0.25, 0.0), (0.15, 0.2), (-0.35, 0.2), (-0.45, 0.0)),
        box(NAVY_DEEP, 0.08, 0.0, 0.07, 0.3),
        box(NAVY_GLOW, -0.2, 0.0, 0.1, 0.1),
    )
    ENGINES = ((-1.35, -0.45, 0.28), (-1.35, 0.0, 0.36), (-1.35, 0.45, 0.28))

    def new_ai(self) -> EnemyAI:
        """Create the AI."""
        return CapitalAI(self)

    def on_destroyed(self, universe: Universe) -> None:
        """Go out with several bangs."""
        super().on_destroyed(universe)
        radio(universe, f"{self.callsign} is lost!", Color("orangered"), urgent=True)
        for _ in range(4):
            offset = Vec2(random.uniform(0.6, 1.8) * self.radius, 0).rotate(random.uniform(0, 360))
            wreck = PosVel(self, offset, offset)
            universe.explode(wreck, self.radius * random.uniform(2, 5), 0, color=NAVY_GLOW)


class Wingman(NavyFighter):
    """Follows a player in formation, and attacks whoever the player attacks."""

    NAME = "Wingman"
    MAX_HEALTH = 120
    MAX_SHIELD = 60
    MARKER_COLOR = WINGMAN_GOLD
    LEASH = 2800.0
    CALLSIGNS = ("Echo", "Juno", "Sparrow", "Biscuit", "Comet", "Nova", "Pickle", "Ghost", "Moth", "Tango")

    HULL = (
        *NavyFighter.HULL,
        *mirrored(WINGMAN_GOLD, (-0.55, 1.6), (-0.8, 1.9), (-1.2, 1.9), (-1.0, 1.6)),
        *mirrored(WINGMAN_GOLD, (-0.3, 0.0), (-0.3, 0.5), (-0.5, 0.48), (-0.5, 0.0)),
    )

    def __init__(self, relative_to: PosVel, config: EnemyConfig) -> None:
        """Create a new wingman for `config.target_ship`, or the closest player if that isn't one."""
        super().__init__(relative_to, config)
        self.leader: PlayerShip | None = config.target_ship if isinstance(config.target_ship, PlayerShip) else None
        self.kills = 0
        if self.leader is not None:
            self.squad.wards = [self.leader]
            self.squad.leash = self.LEASH

    def target_score(self, ship: Ship, attackers: int) -> float:
        """Prefer what the player shoots at, and what shoots at the player."""
        score = super().target_score(ship, attackers)
        leader = self.leader
        if leader is None:
            return score
        if isinstance(ship, BulletEnemy) and ship.target is leader:
            score -= 500
        if ship.last_attacker is leader:
            score -= 800
        delta = ship.pos_relative_to(leader)
        aim = leader.get_faced_direction()
        if leader.shooting and delta.dot(aim) > 0 and abs(delta.cross(aim)) < 60 + 0.12 * delta.length():
            score -= 4000
        return score

    def sense(self, universe: Universe) -> None:
        """Look around, and join the other wingmen."""
        super().sense(universe)
        if self.leader is None and universe.player_ships:
            self.leader = min(universe.player_ships, key=self.distance_squared_to)
            self.squad.wards = [self.leader]
            self.squad.leash = self.LEASH
        # Everyone joins the most senior wingman
        for ship in universe.ai_ships:
            if isinstance(ship, Wingman) and ship.leader is self.leader:
                if ship.squad is not self.squad:
                    ship.squad.add(self)
                break

    def chatter(self, universe: Universe) -> None:
        """Brag about kills."""
        super().chatter(universe)
        target = self.target
        if target is not self and target.health <= 0 and target.last_attacker is self:
            self.kills += 1
            line = random.choice(["Splash one!", "Got one!", "Scratch one bandit.", "That one's mine!"])
            radio(universe, f"{self.callsign}: {line}", WINGMAN_GOLD)

    def on_destroyed(self, universe: Universe) -> None:
        """Say goodbye."""
        super().on_destroyed(universe)
        radio(universe, f"{self.callsign} is down!", Color("orangered"), urgent=True)


class MerchantShip(NavyShip):
    """An unarmed freighter that needs protection."""

    NAME = "Merchant"
    SIZE = 28.0
    MAX_HEALTH = 500
    MAX_SHIELD = 100
    ACCELERATION = 80.0
    MANEUVER_ACCELERATION = 60.0
    ROTATION_ACCELERATION = 90.0
    CALLSIGNS = ("Halcyon", "Slow Loris", "Patience", "Big Bertha", "Marigold", "Dumpling", "Second Mortgage", "Ox")
    DISTRESS_INTERVAL = 20.0

    HULL = (
        box(NAVY_STEEL, 0.0, 0.0, 2.4, 0.3),
        *mirrored(NAVY_BLUE, (0.75, 0.15), (0.75, 0.85), (0.2, 0.85), (0.2, 0.15)),
        *mirrored(NAVY_SHADE, (0.1, 0.15), (0.1, 0.85), (-0.45, 0.85), (-0.45, 0.15)),
        *mirrored(NAVY_BLUE, (-0.55, 0.15), (-0.55, 0.85), (-1.1, 0.85), (-1.1, 0.15)),
        *mirrored(NAVY_WHITE, (0.52, 0.15), (0.52, 0.85), (0.43, 0.85), (0.43, 0.15)),
        *mirrored(NAVY_WHITE, (-0.78, 0.15), (-0.78, 0.85), (-0.87, 0.85), (-0.87, 0.15)),
        *mirrored(NAVY_WHITE, (1.65, 0.0), (1.5, 0.35), (0.9, 0.45), (0.9, 0.0)),
        box(NAVY_DEEP, 1.35, 0.0, 0.15, 0.45),
        *mirrored(NAVY_STEEL, (-1.15, 0.0), (-1.15, 0.6), (-1.45, 0.5), (-1.45, 0.0)),
    )
    ENGINES = ((-1.45, -0.28, 0.35), (-1.45, 0.28, 0.35))

    def __init__(self, relative_to: PosVel, config: EnemyConfig) -> None:
        """Create a new merchant."""
        super().__init__(relative_to, config)
        self.last_distress = -math.inf

    def new_ai(self) -> EnemyAI:
        """Create the AI."""
        return MerchantAI(self)

    def handle_shooting(self, dt: float) -> None:
        """Do nothing: There are no guns."""

    def chatter(self, universe: Universe) -> None:
        """Call for help."""
        super().chatter(universe)
        if self.damage_indicator_timer > 0 and universe.time - self.last_distress > self.DISTRESS_INTERVAL:
            line = random.choice(["We're under attack!", "Mayday, mayday!", "They're shooting at us!", "Help!"])
            if radio(universe, f"{self.callsign}: {line}", WINGMAN_GOLD):
                self.last_distress = universe.time

    def on_destroyed(self, universe: Universe) -> None:
        """Lose the cargo."""
        super().on_destroyed(universe)
        radio(universe, f"The {self.callsign} was destroyed!", Color("orangered"), urgent=True)


# ---------------------------------------------------------------------------------------------------------------------
# Spawning

NAVY_THREAT: dict[type[BulletEnemy], int] = {NavyFighter: 2, Corvette: 4, Frigate: 6, Cruiser: 20}
"""All fighting navy-ships, and how dangerous they are. Wingmen are missing, because they belong to a player."""


def choose_squad(threat: int) -> list[type[NavyShip]]:
    """Return ship types worth about `threat`, but at least one ship. The first one should lead."""
    ships: list[type[NavyShip]] = []
    # Always leave something for escorts
    while threat >= 28:
        ships.append(Cruiser)
        threat -= NAVY_THREAT[Cruiser]
    escorts: list[type[NavyShip]] = []
    while threat >= NAVY_THREAT[NavyFighter]:
        options: list[type[NavyShip]] = [NavyFighter, NavyFighter]
        if threat >= 6:
            options.append(Corvette)
        if threat >= 10:
            options.append(Frigate)
        ship_type = random.choice(options)
        escorts.append(ship_type)
        threat -= NAVY_THREAT[ship_type]
    escorts.sort(key=lambda ship_type: -NAVY_THREAT[ship_type])
    return ships + escorts or [NavyFighter]


def spawn_squad(
    universe: Universe, relative_to: PosVel, relative_pos: Vec2, ship_types: Iterable[type[FleetShip]], squad: Squad
) -> list[FleetShip]:
    """Spawn ships in formation, with the leader (or `squad`'s ward) at a position, and add them to `squad`."""
    ship_types = list(ship_types)
    biggest = max((ship_type.SIZE or 10.0 for ship_type in ship_types), default=10.0)
    start = len(squad.members) + (1 if squad.ward else 0)
    ships = []
    for index, ship_type in enumerate(ship_types, start):
        offset = squad.formation(index, squad.spacing + 3 * (biggest - 10)).rotate(squad.heading)
        config = EnemyConfig(relative_pos=relative_pos + offset, target_ship=universe.player_ships[0])
        ship = universe.add_enemy(config, ship_type, relative_to=relative_to)
        ship.angle = squad.heading
        squad.add(ship)
        ships.append(ship)
    return ships


def spawn_navy_squad(universe: Universe, relative_to: PosVel, relative_pos: Vec2, threat: int) -> list[BulletEnemy]:
    """Spawn a group of navy-ships worth `threat` around a position, moving along with `relative_to`.

    They hunt hostiles in formation, and gather around the player if there are none.
    """
    center = PosVel(relative_to, relative_pos, Vec2(0, 0))
    squad = Squad(home=min(universe.player_ships, key=center.distance_squared_to))
    return list(spawn_squad(universe, relative_to, relative_pos, choose_squad(threat), squad))


def spawn_wingman(universe: Universe, player: PlayerShip, relative_pos: Vec2 | None = None) -> Wingman:
    """Spawn a wingman for `player`, by default a bit behind."""
    if relative_pos is None:
        side = -1 if len([ship for ship in universe.ai_ships if isinstance(ship, Wingman)]) % 2 else 1
        relative_pos = Vec2(-250, 150 * side).rotate(player.angle)
    wingman = universe.add_enemy(
        EnemyConfig(relative_pos=relative_pos, target_ship=player), Wingman, relative_to=player
    )
    wingman.angle = player.angle
    return wingman


def spawn_convoy(
    universe: Universe,
    relative_to: PosVel,
    relative_pos: Vec2,
    merchants: int,
    *,
    escorts: int = 0,
    course: Vec2 | None = None,
) -> list[MerchantShip]:
    """Spawn a group of merchants, and optionally some fighters protecting them. Only returns the merchants.

    `course` is their velocity relative to `relative_to`. By default, they pass by the star.
    """
    if course is None:
        away = PosVel(relative_to, relative_pos, Vec2(0, 0)).pos_relative_to(universe.origin)
        away = away.normalize() if away != Vec2(0, 0) else Vec2(1, 0)
        course = away.rotate(random.choice([-75, 75])) * CONVOY_SPEED
    convoy = Squad(formation=column, spacing=120.0)
    convoy.travel(course, relative_to)
    ships = spawn_squad(universe, relative_to, relative_pos, [MerchantShip] * merchants, convoy)
    if escorts > 0:
        guards = Squad(wards=list(ships), formation=screen, spacing=170.0, heading=convoy.heading)
        spawn_squad(universe, relative_to, relative_pos, [NavyFighter] * escorts, guards)
    return [ship for ship in ships if isinstance(ship, MerchantShip)]
