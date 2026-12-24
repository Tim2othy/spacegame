"""Space pirates! They fight everyone, and they are very proud of it.

Every pirate has two halves:

- `maneuver` runs every step and decides how the ship moves (see `PirateShip.steer`).
- `script` is a generator that decides what the ship does. It `yield`s how many seconds to wait until it
  wants to continue, so an attack simply reads like "telegraph, wait, shoot, wait, shoot".
"""

from __future__ import annotations

import math
import random
from typing import TYPE_CHECKING
from weakref import WeakKeyDictionary

from pygame import Color
from pygame.math import Vector2 as Vec2

from events import Message, PickupCollected
from physics import FUEL, Body, Pos, PosVel, ThrustState
from projectiles import Bullet, Rocket
from ship import BulletEnemy, EnemyAI, EnemyConfig, Faction, PlayerShip, Ship

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Sequence

    from camera import Camera
    from physics import Disk
    from universe import Universe

    type Script = Generator[float, None, None]

# Looks
PIRATE_RED = Color(214, 36, 44)
HULL_BLACK = Color(44, 34, 40)
DECK_COLOR = Color(82, 52, 48)
BONE = Color(236, 228, 206)
EMBER = Color(255, 120, 50)
HOT = Color(255, 236, 170)
GOLD = Color(255, 205, 70)
STEEL = Color(150, 150, 165)
GHOST_GREEN = Color(110, 255, 190)
GHOST_HULL = Color(24, 62, 56)
BLACK = Color(0, 0, 0)
WHITE = Color(255, 255, 255)
TINY = 2.5  # Ships with fewer pixels than this are drawn as a dot
MUZZLE_CLEARANCE = 8.0  # How far away from the hull projectiles are released

# Behavior
FIRE_RANGE = 3200.0
LOOKOUT_INTERVAL = 0.2
CRASH_LOOKAHEAD = 2.5
CRASH_COOLDOWN = 0.5
CATCH_UP_DISTANCE = 2200.0
BOOST_JUMP = 300.0  # A change in velocity within one step that can only be a boost

# Radio
RADIO_RANGE = 7000.0
RADIO_SILENCE = 6.0
URGENT_RADIO_SILENCE = 1.0
RADIO_COLOR = Color(255, 110, 100)

HARPOONED = "Harpooned (boost!)"
BOARDED = "Boarded (boost or shoot!)"

# ---------------------------------------------------------------------------------------------------------------------
# Names and taunts
# ---------------------------------------------------------------------------------------------------------------------

_FIRST_NAMES = (
    "Nova", "Rusty", "Mad", "Salty", "Orion", "Grim", "Vega", "Barnaby", "Scarlet", "Quasar", "Morgan", "Bilge",
    "Io", "Hex", "Comet", "Dusty",
)  # fmt: skip
_EPITHETS = (
    "Half-Hull", "Two-Thrust", "No-Brakes", "Tax Evader", "Void Beard", "Leaky", "Three-Eyes", "The Refund",
    "Airlock", "Sticky Fingers", "Wrong Turn", "Pegleg", "Unpaid Parking", "Bad Orbit",
)  # fmt: skip
_LAST_NAMES = (
    "Blackburn", "Rust", "Grimshaw", "Starkiller", "Bones", "Plunder", "Vex", "Krill", "Cutlass", "Marrow",
    "Gallows", "McMoon", "Rackham", "Doom",
)  # fmt: skip
_SHIP_ADJECTIVES = (
    "Rusty", "Salty", "Filthy", "Cursed", "Drunken", "Smelly", "Bloody", "Howling", "Crooked", "Jolly", "Leaking",
    "Uninsured",
)  # fmt: skip
_SHIP_NOUNS = (
    "Barnacle", "Comet", "Parrot", "Cutlass", "Kraken", "Doubloon", "Bilge Rat", "Mermaid", "Airlock", "Hook",
    "Grog", "Moon",
)  # fmt: skip


def captain_name() -> str:
    """Return the name of someone who shouldn't have a pilot's license."""
    return f'Captain {random.choice(_FIRST_NAMES)} "{random.choice(_EPITHETS)}" {random.choice(_LAST_NAMES)}'


def ship_name() -> str:
    """Return a name for a pirate ship."""
    return f"{random.choice(_SHIP_ADJECTIVES)} {random.choice(_SHIP_NOUNS)}"


RAID_TAUNTS = (
    "Your cargo or your life! Actually, both.",
    "Nothing personal. Well, a little personal.",
    "Arrr! That's space for 'hello'.",
    "Hand over the shiny thing you're sitting in!",
    "This is a robbery. Please rate us five stars.",
    "Dibs on the wreckage!",
)
HARPOON_TAUNTS = ("Come here, you!", "Got a bite!", "Reel 'em in!", "Catch of the day!")
BOARD_TAUNTS = ("Mind if I borrow some fuel?", "Slurp.", "Boarding party! Bring a straw!")
SMUGGLER_TAUNTS = (
    "I've never seen those crates in my life!",
    "It's all legal, I swear! Bye!",
    "No customs inspection today, thanks!",
)
KILL_TAUNTS = ("Another one for the scrapyard!", "Was that it?", "Someone sweep that up.", "Finders keepers!")

_last_message: WeakKeyDictionary[Universe, float] = WeakKeyDictionary()


def _announce(universe: Universe, text: str, *, urgent: bool = False, big: bool = False) -> bool:
    """Show a message, unless pirates have been talking too much recently. Return whether it was shown."""
    silence = URGENT_RADIO_SILENCE if urgent else RADIO_SILENCE
    if not big:
        if universe.time - _last_message.get(universe, -math.inf) < silence:
            return False
        _last_message[universe] = universe.time
    universe.events.emit(Message(text, RADIO_COLOR, big=big))
    return True


def _in_radio_range(universe: Universe, pos: Pos) -> bool:
    return any(player.distance_squared_to(pos) < RADIO_RANGE**2 for player in universe.player_ships)


# ---------------------------------------------------------------------------------------------------------------------
# Math
# ---------------------------------------------------------------------------------------------------------------------


def _clamp(value: float, limit: float) -> float:
    """Return `value`, but within [-limit, limit]."""
    return max(-limit, min(limit, value))


def _direction(vec: Vec2, fallback: Vec2 | None = None) -> Vec2:
    """Normalize `vec`, even if it's zero."""
    if vec.length_squared() > 0:
        return vec.normalize()
    return Vec2(fallback) if fallback is not None else Vec2(1, 0)


def _angle_between(a: Vec2, b: Vec2) -> float:
    """Return the signed angle from `a` to `b` in degrees, within [-180, 180).

    >>> round(_angle_between(Vec2(1, 0), Vec2(0, 1)))
    90
    >>> round(_angle_between(Vec2(0, -1), Vec2(-1, 0)))
    -90
    """
    degrees = math.degrees(math.atan2(b.y, b.x) - math.atan2(a.y, a.x))
    return (degrees + 180) % 360 - 180


def intercept_direction(delta: Vec2, velocity: Vec2, speed: float) -> Vec2:
    """Return in which direction to shoot at `speed` to hit something at `delta`, moving at `velocity`.

    >>> intercept_direction(Vec2(100, 0), Vec2(0, 0), 50)
    Vector2(1, 0)
    """
    a = velocity.length_squared() - speed**2
    b = 2 * delta.dot(velocity)
    c = delta.length_squared()
    discriminant = b**2 - 4 * a * c
    if a == 0 or discriminant < 0:
        return _direction(delta)
    root = math.sqrt(discriminant)
    times = [t for t in ((-b + root) / (2 * a), (-b - root) / (2 * a)) if t > 0]
    return _direction(delta + velocity * min(times)) if times else _direction(delta)


# ---------------------------------------------------------------------------------------------------------------------
# Drawing
# ---------------------------------------------------------------------------------------------------------------------


class _Painter:
    """Draws shapes given in a ship's own coordinates: x is forward, y is right, and 1 is the ship's radius."""

    def __init__(self, camera: Camera, ship: Ship) -> None:
        self.camera = camera
        self.ship = ship
        self._forward = ship.get_faced_direction() * ship.radius
        self._right = Vec2(-self._forward.y, self._forward.x)

    def at(self, x: float, y: float) -> Pos:
        """Return the position of a point of the ship."""
        return Pos(self.ship, self._forward * x + self._right * y)

    def polygon(self, color: Color, points: Iterable[tuple[float, float]]) -> None:
        """Draw a polygon."""
        self.camera.draw_polygon(color, [self.at(x, y) for x, y in points])

    def mirrored(self, color: Color, points: Sequence[tuple[float, float]]) -> None:
        """Draw a polygon on both sides of the ship."""
        self.polygon(color, points)
        self.polygon(color, [(x, -y) for x, y in points])

    def circle(self, color: Color, x: float, y: float, radius: float, width: int = 0) -> None:
        """Draw a circle."""
        self.camera.draw_circle(color, self.at(x, y), radius * self.ship.radius, width)

    def line(self, color: Color, start: tuple[float, float], end: tuple[float, float], width: float) -> None:
        """Draw a line that is always visible."""
        a, b = self.at(*start), self.at(*end)
        self.camera.draw_hairline(color, a, b)
        self.camera.draw_line(color, a, b, width * self.ship.radius)


def _pixels(camera: Camera, size: float) -> float:
    """Return how large a worldspace-length is on the screen."""
    return size * camera._zoom  # noqa: SLF001


def draw_skull(camera: Camera, center: Pos, size: float, *, color: Color = BONE, crossbones: bool = False) -> None:
    """Draw a skull with a cranium of radius `size`. It's always upright, so everyone can read it."""
    holes = HULL_BLACK.lerp(color, 0.05)

    def at(x: float, y: float) -> Pos:
        return Pos(center, Vec2(x * size, y * size))

    if crossbones:
        for side in (-1, 1):
            start, end = at(-1.9 * side, -0.9), at(1.9 * side, 1.7)
            camera.draw_line(color, start, end, 0.36 * size)
            for x, y in ((-2.0, -0.65), (-1.65, -1.1), (2.0, 1.4), (1.65, 1.9)):
                camera.draw_circle(color, at(x * side, y), 0.3 * size)
    camera.draw_circle(color, center, size)
    camera.draw_polygon(color, [at(-0.62, 0.5), at(0.62, 0.5), at(0.5, 1.4), at(-0.5, 1.4)])
    if _pixels(camera, size) < TINY:
        return
    camera.draw_circle(holes, at(-0.42, 0.1), 0.3 * size)
    camera.draw_circle(holes, at(0.42, 0.1), 0.3 * size)
    camera.draw_polygon(holes, [at(0, 0.4), at(0.16, 0.72), at(-0.16, 0.72)])
    for x in (-0.22, 0, 0.22):
        camera.draw_hairline(holes, at(x, 1.0), at(x, 1.4))


# ---------------------------------------------------------------------------------------------------------------------
# Projectiles
# ---------------------------------------------------------------------------------------------------------------------


class PirateShot(Bullet):
    """A glowing round shot. Slower but easier to see than a bullet."""

    DAMAGE = 8.0
    LIFETIME = 3.0
    RADIUS = 4.0

    def __init__(self, relative_to: PosVel, relative_pos: Vec2, relative_vel: Vec2, color: Color) -> None:
        """Create a new shot."""
        super().__init__(relative_to, relative_pos, relative_vel, color)
        self.radius = self.RADIUS

    def step(self, dt: float) -> None:
        """Just move. There can be lots of these, so skip everything about thrusters."""
        PosVel.step(self, dt)
        self.lifetime -= dt
        self.age += dt

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw `self` as a glowing orb, that's at least visible."""
        color = color or self.color
        size = self.radius * 1.4 + 2 / max(camera._zoom, 0.05) * 0.5  # noqa: SLF001
        camera.draw_circle(color, self, size)
        camera.draw_circle(HOT, self, size * 0.5)


class SmallShot(PirateShot):
    """What the small guns of skiffs and turrets fire."""

    DAMAGE = 6.0
    RADIUS = 3.0


class Cannonball(PirateShot):
    """A big iron ball."""

    DAMAGE = 13.0
    LIFETIME = 3.5
    RADIUS = 7.0


class Orb(PirateShot):
    """A slow shot for bosses' barrages."""

    DAMAGE = 9.0
    LIFETIME = 2.8
    RADIUS = 7.0


class PowderKeg(PirateShot):
    """A barrel with a burning fuse. The ring shows exactly what it's going to blow up."""

    DAMAGE = 26.0
    LIFETIME = 2.4
    RADIUS = 9.0
    BLAST_RADIUS = 170.0

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw `self` and the area it's going to blow up."""
        burned = 1 - max(0.0, self.lifetime / self.LIFETIME)
        blink = math.sin(self.age * (6 + 26 * burned)) > 0
        ring_color = Color(120, 40, 20).lerp(EMBER, burned)
        camera.draw_circle(ring_color, self, self.BLAST_RADIUS, 1)
        camera.draw_circle(ring_color, self, max(1.0, self.BLAST_RADIUS * burned), 1)
        camera.draw_circle(color or DECK_COLOR.lerp(EMBER, 0.35), self, self.radius * 1.4)
        camera.draw_circle(HOT if blink else PIRATE_RED, self, self.radius * 0.7)


class Harpoon(PirateShot):
    """A hook on a cable. Tethers whatever it hits to its owner."""

    DAMAGE = 5.0
    LIFETIME = 1.0
    RADIUS = 6.0

    def on_hit(self, universe: Universe, ship: Ship) -> None:
        """Attach the cable to the ship."""
        if isinstance(self.owner, TetherMixin) and self.owner.health > 0 and ship.health > 0:
            self.owner.hook(universe, ship)

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw the hook, and the cable it's attached to."""
        if self.owner is not None and self.owner.health > 0:
            camera.draw_hairline(STEEL, self.owner, self)
        forward = _direction(self.relative_vel)
        side = Vec2(-forward.y, forward.x)
        points = [forward * 16, side * 9 - forward * 8, -forward * 2, -side * 9 - forward * 8]
        camera.draw_polygon(color or BONE, [Pos(self, p) for p in points])


class SoulSkull(Rocket):
    """A slow homing skull. Any other projectile destroys it."""

    RADIUS = 7.0
    SPEED = 430.0
    ACCELERATION = 420.0
    DAMAGE = 14.0
    LIFETIME = 6.0

    def __init__(
        self, relative_to: PosVel, relative_pos: Vec2, relative_vel: Vec2, color: Color, target_ship: Ship
    ) -> None:
        """Create a lost soul, looking for `target_ship`."""
        super().__init__(relative_to, relative_pos, relative_vel, color, target_ship)
        self.radius = self.RADIUS

    def step(self, dt: float) -> None:
        """Drift towards the target. It's too sluggish to follow sharp turns."""
        delta = self.target.pos_relative_to(self)
        wanted = _direction(delta) * self.SPEED + self.target.vel_relative_to(self)
        self.add_impulse(_direction(wanted) * min(self.ACCELERATION * dt, wanted.length()) * self.mass)
        self.angle = math.degrees(math.atan2(delta.y, delta.x))
        PosVel.step(self, dt)
        self.lifetime -= dt
        self.age += dt

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a flying skull."""
        color = color or self.color
        tail = -self.get_faced_direction()
        side = Vec2(-tail.y, tail.x) * self.radius
        wobble = math.sin(self.age * 20) * 6
        points = [side, tail * (30 + wobble), -side]
        camera.draw_polygon(color.lerp(BLACK, 0.5), [Pos(self, p) for p in points])
        draw_skull(camera, self, self.radius * 1.3, color=color.lerp(WHITE, 0.4))


# ---------------------------------------------------------------------------------------------------------------------
# Loot
# ---------------------------------------------------------------------------------------------------------------------


class TreasureChest(Body):
    """Loot dropped by a pirate. Repairs and refuels the player that picks it up. Don't shoot it."""

    HEALTH = 40.0
    RADIUS = 9.0
    LIFETIME = 45.0
    UNBREAKABLE_SECONDS = 1.5  # The shots that destroyed the pirate shouldn't destroy its loot, too
    MAGNET_RANGE = 450.0
    MAGNET_SPEED = 500.0
    COLLECT_RANGE = 35.0
    REPAIRS = 15.0
    REFUELS = 30.0

    def __init__(self, relative_to: PosVel, relative_pos: Vec2, relative_vel: Vec2) -> None:
        """Create a new chest."""
        super().__init__(relative_to, relative_pos, relative_vel, self.RADIUS, GOLD)
        self.age = 0.0

    def suffer_damage(self, damage: float, attacker: Ship | None = None) -> None:
        """Lose health, unless it was just dropped."""
        if self.age > self.UNBREAKABLE_SECONDS:
            super().suffer_damage(damage, attacker)

    def on_step(self, universe: Universe, dt: float) -> None:
        """Fly towards players, and get collected by them."""
        self.age += dt
        if self.age > self.LIFETIME:
            universe.bodies.remove(self)
            return
        for player in universe.player_ships:
            if player.health <= 0:
                continue
            delta = player.pos_relative_to(self)
            distance = delta.length()
            if distance < self.COLLECT_RANGE:
                universe.bodies.remove(self)
                self._give_to(player)
                universe.events.emit(PickupCollected(player, "Pirate loot", GOLD))
                return
            if distance < self.MAGNET_RANGE:
                wanted = delta / distance * self.MAGNET_SPEED - self.vel_relative_to(player)
                self.add_impulse(wanted * min(1.0, 5 * dt) * self.mass)
                return

    def _give_to(self, player: PlayerShip) -> None:
        player.fuel = max(player.fuel, min(FUEL, player.fuel + self.REFUELS))
        if player.health < player.MAX_HEALTH:
            player.health = min(player.MAX_HEALTH, player.health + self.REPAIRS)
            player.max_repair_health = max(player.max_repair_health, player.health)

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a blinking treasure chest."""
        if self.LIFETIME - self.age < 6 and int(self.age * 6) % 2:  # noqa: PLR2004
            return
        r = self.radius
        if _pixels(camera, r) < 1:
            super().draw(camera, color)
            return
        if math.sin(self.age * 5) > 0.6:  # noqa: PLR2004
            camera.draw_circle(GOLD, self, 2.2 * r, 1)

        def box(x0: float, y0: float, x1: float, y1: float) -> list[Pos]:
            return [Pos(self, Vec2(x, y) * r) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]

        camera.draw_polygon(color or GOLD, box(-1.3, -0.95, 1.3, 0.95))
        camera.draw_polygon(Color(130, 74, 40), box(-1.05, -0.7, 1.05, 0.7))
        camera.draw_polygon(GOLD, box(-1.1, -0.2, 1.1, 0.05))
        camera.draw_polygon(GOLD, box(-0.25, -0.4, 0.25, 0.35))


def drop_loot(universe: Universe, ship: Ship, expected: float) -> None:
    """Drop about `expected` treasure chests where `ship` is."""
    count = int(expected) + (random.random() < expected % 1)
    for _ in range(count):
        direction = Vec2(1, 0).rotate(random.uniform(0, 360))
        distance = random.uniform(0.2, 1) * ship.radius
        universe.add_body(TreasureChest(ship, direction * distance, direction * random.uniform(20, 90)))


# ---------------------------------------------------------------------------------------------------------------------
# Regular pirates
# ---------------------------------------------------------------------------------------------------------------------


class PirateAI(EnemyAI):
    """Lets the ship itself decide on how to move."""

    ship: PirateShip

    def step(self, dt: float) -> None:
        """Look at the target, then maneuver."""
        self.delta_target = self.ship.target.pos_relative_to(self.ship)
        self.delta_target_vel = self.ship.target.vel_relative_to(self.ship)
        self.ship.maneuver(dt)
        self.ship.rotation_state = self.ship.calculate_rotation(self.ship.facing)


class PirateShip(BulletEnemy):
    """Base class of all pirates.

    Pirates have illegally modified maneuvering thrusters, so unlike other ships they can also accelerate sideways.
    """

    NAME = "Pirate"
    FACTION = Faction.PIRATE
    SIZE = 10.0
    ACCELERATION = 260.0
    STRAFE = 0.7
    """Sideways acceleration, relative to the forward acceleration."""
    TURN_ACCELERATION = 700.0
    MAX_SPEED = 700.0
    """How fast it wants to fly relative to its target."""
    CRASH_DAMAGE_CAP = 1.0
    """The largest part of its health that it can lose by crashing. Without it, massive ships die instantly."""
    LOOT = 0.1
    """How many treasure chests it drops on average."""
    _SHIP_COLOR = PIRATE_RED
    HULL_COLOR = HULL_BLACK
    THRUST = 0.0  # `steer` applies the forces instead
    FRIENDLY_FIRE = 0.5
    """How much damage it takes from other pirates' bad aim. Its own projectiles never hurt it."""

    def __init__(self, relative_to: PosVel, config: EnemyConfig) -> None:
        """Create a new pirate."""
        super().__init__(relative_to, config)
        self.NAME = self.new_name()
        self.ROTATION_THRUST = self.rotation_thrust_for(self.radius, self.TURN_ACCELERATION)
        self.projectile_color = Color(EMBER)
        delta = self.target.pos_relative_to(self)
        self.angle = math.degrees(math.atan2(delta.y, delta.x))
        self.facing: Vec2 | None = delta
        """The direction it wants to look at."""
        self.clock: float = random.uniform(0, 10)
        """Seconds, for animations."""
        self.obstacle: Disk | None = None
        self.neighbor: Ship | None = None
        self.lookout_timer: float = random.uniform(0, LOOKOUT_INTERVAL)
        self.crash_timer: float = 0.0
        self._script: Script | None = None
        self._script_wait: float = 0.0

    def new_name(self) -> str:
        """Return the name for `self`."""
        return f"{type(self).NAME} '{ship_name()}'"

    def new_ai(self) -> EnemyAI:
        """Create an AI that asks `self.maneuver`."""
        return PirateAI(self)

    # Things to override

    def maneuver(self, dt: float) -> None:
        """Decide how to move, by calling `steer`. Called every step, before physics."""

    def script(self, universe: Universe) -> Script:  # noqa: ARG002
        """Decide what to do. Yields for how many seconds to wait."""
        while True:
            yield 1.0

    def draw_hull(self, painter: _Painter, hull: Color) -> None:
        """Draw the ship. `hull` is the main color."""

    # Helpers

    def can_attack(self, max_distance: float = FIRE_RANGE) -> bool:
        """Return whether there's something to attack within `max_distance`."""
        target = self.target
        return (
            target.health > 0
            and target.targetable
            and self.is_hostile_to(target)
            and self.distance_squared_to(target) < max_distance**2
        )

    def say(self, universe: Universe, taunts: Sequence[str], *, urgent: bool = False) -> None:
        """Send a random taunt, if there's a player to hear it."""
        if _in_radio_range(universe, self):
            _announce(universe, f"{self.NAME}: {random.choice(taunts)}", urgent=urgent)

    def aim(self, speed: float) -> Vec2:
        """Return the direction to shoot a projectile of `speed` in, to hit the target."""
        return intercept_direction(self.target.pos_relative_to(self), self.target.vel_relative_to(self), speed)

    def muzzle(self, direction: Vec2, origin: Vec2 | None = None, clearance: float = MUZZLE_CLEARANCE) -> Vec2:
        """Return where a projectile fired from `origin` in `direction` leaves the hull, so it doesn't hit `self`."""
        reach = self.radius + clearance
        if origin is None:
            return direction * reach
        along = origin.dot(direction)
        return origin + direction * (math.sqrt(max(0.0, along**2 - origin.length_squared() + reach**2)) - along)

    def launch(self, projectile: Bullet) -> None:
        """Release a projectile, which can fly through `self` from now on."""
        projectile.already_hit.add(id(self))
        super().launch(projectile)

    def fire(
        self, projectile_type: type[PirateShot], direction: Vec2, speed: float, origin: Vec2 | None = None
    ) -> PirateShot:
        """Shoot a projectile. `origin` is the position of the gun, relative to `self`."""
        muzzle = self.muzzle(direction, origin, MUZZLE_CLEARANCE + projectile_type.RADIUS)
        projectile = projectile_type(self, muzzle, direction * speed, self.projectile_color)
        self.launch(projectile)
        return projectile

    def velocity_towards(self, slot: Vec2, max_speed: float | None = None) -> Vec2:
        """Return the velocity for flying to `slot` (relative to the target) and stopping there."""
        way = slot - self.pos_relative_to(self.target)
        distance = way.length()
        if distance < 1:
            return Vec2(0, 0)
        speed = min(max_speed or self.MAX_SPEED, math.sqrt(self.ACCELERATION * distance))
        return way * (speed / distance)

    def orbit_velocity(self, distance: float, speed: float, side: int) -> Vec2:
        """Return the velocity for circling around the target. `side` is 1 or -1."""
        outward = _direction(self.pos_relative_to(self.target))
        error = distance - self.distance_to(self.target)
        return outward * _clamp(error, self.MAX_SPEED) + outward.rotate(90 * side) * speed

    def steer(self, velocity: Vec2, dt: float, *, strength: float = 1.0, avoid: bool = True) -> None:
        """Accelerate towards having `velocity` relative to the target, without crashing into things."""
        wanted = (velocity - self.vel_relative_to(self.target)) * 3
        limit = self.ACCELERATION * strength
        if avoid:
            wanted += self._avoidance() * 3 * limit
        forward = self.get_faced_direction()
        right = Vec2(-forward.y, forward.x)
        along = _clamp(wanted.dot(forward), limit)
        across = _clamp(wanted.dot(right), limit * self.STRAFE)
        self.apply_force((forward * along + right * across) * self.mass, dt)
        if abs(along) < 0.3 * limit:
            self.thrust_state = ThrustState.NONE
        else:
            self.thrust_state = ThrustState.FORWARD if along > 0 else ThrustState.BACKWARD

    def _avoidance(self) -> Vec2:
        """Return a vector of length <= 2, pointing away from things `self` would crash into."""
        result = Vec2(0, 0)
        for disk, margin in ((self.obstacle, 100.0), (self.neighbor, 40.0)):
            if disk is None:
                continue
            offset = self.pos_relative_to(disk)
            velocity = self.vel_relative_to(disk)
            speed_squared = velocity.length_squared()
            seconds = max(0.0, min(CRASH_LOOKAHEAD, -offset.dot(velocity) / speed_squared)) if speed_squared else 0.0
            closest = offset + velocity * seconds
            safe_distance = self.radius + disk.radius + margin
            if closest.length_squared() < safe_distance**2:
                # Pass it on the side that `self` is already on
                sideways = Vec2(-offset.y, offset.x)
                result += _direction(closest + 0.1 * _direction(offset), sideways)
        return result

    def look_around(self, universe: Universe) -> None:
        """Notice things to not crash into."""
        disks: list[Disk] = [*universe.planets, *universe.bodies]
        if universe.star is not None:
            disks.append(universe.star)
        self.obstacle = min(disks, key=lambda disk: self.distance_to(disk) - disk.radius, default=None)
        others = [ship for ship in universe.ships if ship is not self and ship.health > 0]
        self.neighbor = min(others, key=lambda ship: self.distance_to(ship) - ship.radius, default=None)

    # Plumbing

    def on_step(self, universe: Universe, dt: float) -> None:
        """Follow the script."""
        self.clock += dt
        self.fuel = max(self.fuel, 10.0)  # They've stolen enough of it
        self.crash_timer = max(0.0, self.crash_timer - dt)
        if "stunned" in self.status_effects:
            return
        self.lookout_timer -= dt
        if self.lookout_timer <= 0:
            self.lookout_timer = LOOKOUT_INTERVAL
            self.look_around(universe)
        if self._script is None:
            self._script = self.script(universe)
        self._script_wait -= dt
        if self._script_wait <= 0:
            self._script_wait = max(0.0, self._script_wait) + next(self._script, 1.0)

    def follow(self, script: Script | None) -> None:
        """Abandon the current script and start another one, or the default one."""
        self._script = script
        self._script_wait = 0.0

    def suffer_damage(self, damage: float, attacker: Ship | None = None) -> None:
        """Suffer damage, but not from own projectiles, and not too much from crashing."""
        if attacker is self:
            return
        if attacker is not None and attacker.faction == self.faction:
            damage *= self.FRIENDLY_FIRE
        cap = self.CRASH_DAMAGE_CAP * self.MAX_HEALTH
        if attacker is None and damage > cap:
            if self.crash_timer > 0:
                return
            self.crash_timer = CRASH_COOLDOWN
            damage = cap
            self.on_crash()
        super().suffer_damage(damage, attacker)

    def on_crash(self) -> None:
        """React to a hard crash."""

    def on_destroyed(self, universe: Universe) -> None:
        """Drop loot."""
        drop_loot(universe, self, self.LOOT)

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw `self`, or just a dot if it's tiny."""
        if _pixels(camera, self.radius) < TINY:
            camera.draw_circle(color or self.color, self, self.radius)
            return
        flash = max(0.0, self.damage_indicator_timer - 0.85) / 0.15
        self.draw_hull(_Painter(camera, self), (color or self.HULL_COLOR).lerp(WHITE, 0.8 * flash))

    def draw_flame(self, painter: _Painter, x: float, y: float, width: float, length: float) -> None:
        """Draw an engine's flickering flame, if the ship is thrusting."""
        if self.thrust_state != ThrustState.FORWARD:
            return
        length *= 0.8 + 0.25 * math.sin(self.clock * 40 + y * 7)
        painter.polygon(EMBER, [(x, y - width), (x - length, y), (x, y + width)])
        painter.polygon(HOT, [(x, y - width / 2), (x - length / 2, y), (x, y + width / 2)])


class PirateSkiff(PirateShip):
    """The most basic pirate. Hunts in pairs, attacking from two sides at once."""

    NAME = "Skiff"
    MAX_HEALTH = 60.0
    SCORE_VALUE = 80
    ACCELERATION = 330.0
    MAX_SPEED = 750.0
    LOOT = 0.12
    SHOT_SPEED = 1300.0
    FLANK_DISTANCE = 520.0
    FLANK_ANGLE = 75.0
    PAIRING_DISTANCE = 4000.0

    def __init__(self, relative_to: PosVel, config: EnemyConfig) -> None:
        """Create a new skiff."""
        super().__init__(relative_to, config)
        self.wingman: PirateSkiff | None = None
        self.side: int = random.choice((-1, 1))

    def look_around(self, universe: Universe) -> None:
        """Also look for a wingman."""
        super().look_around(universe)
        if self.wingman is not None and self.wingman.health > 0 and self.wingman.target is self.target:
            return
        self.wingman = None
        for ship in universe.ai_ships:
            if (
                isinstance(ship, PirateSkiff)
                and ship is not self
                and ship.health > 0
                and ship.target is self.target
                and (ship.wingman is None or ship.wingman is self)
                and self.distance_squared_to(ship) < self.PAIRING_DISTANCE**2
            ):
                self.wingman, ship.wingman = ship, self
                # Whoever is further to one side also attacks from there
                axis = self.pos_relative_to(self.target) + ship.pos_relative_to(self.target)
                self.side = 1 if axis.cross(self.pos_relative_to(ship)) > 0 else -1
                ship.side = -self.side
                return

    def maneuver(self, dt: float) -> None:
        """Flank the target, or circle it if there's no wingman."""
        self.facing = self.aim(self.SHOT_SPEED)
        if self.wingman is None:
            wobble = 120 * math.sin(self.clock * 1.7)
            self.steer(self.orbit_velocity(self.FLANK_DISTANCE + wobble, 220, self.side), dt)
            return
        axis = self.pos_relative_to(self.target) + self.wingman.pos_relative_to(self.target)
        slot = _direction(axis, self.pos_relative_to(self.target)).rotate(self.side * self.FLANK_ANGLE)
        self.steer(self.velocity_towards(slot * self.FLANK_DISTANCE), dt)

    def script(self, universe: Universe) -> Script:  # noqa: ARG002
        """Shoot bursts."""
        while True:
            yield random.uniform(1.3, 2.1)
            if not self.can_attack(1800):
                continue
            for _ in range(3):
                aligned = abs(_angle_between(self.get_faced_direction(), self.aim(self.SHOT_SPEED))) < 12  # noqa: PLR2004
                if aligned:
                    self.fire(SmallShot, self.get_faced_direction().rotate(random.gauss(0, 2)), self.SHOT_SPEED)
                yield 0.09

    def draw_hull(self, painter: _Painter, hull: Color) -> None:
        """Draw a small dagger with a bone-white skull on it."""
        self.draw_flame(painter, -1.0, 0, 0.45, 1.6)
        painter.mirrored(PIRATE_RED, [(1.0, 0.5), (-0.6, 0.6), (-1.8, 2.1), (-1.0, 0.4)])
        painter.polygon(PIRATE_RED, [(2.6, 0), (0.2, 1.15), (-1.3, 0.75), (-1.3, -0.75), (0.2, -1.15)])
        painter.polygon(hull, [(2.0, 0), (0.1, 0.85), (-1.0, 0.5), (-1.0, -0.5), (0.1, -0.85)])
        draw_skull(painter.camera, self, 0.5 * self.radius)


class TetherMixin(PirateShip):
    """A pirate that can hook other ships with a harpoon, and pull them around.

    The cable pulls on both ships equally hard, so the lighter one gets dragged around.
    It breaks if the captive boosts or gets too far away, or if `self` gets damaged enough.
    """

    CABLE_LENGTH = 1300.0
    REELED_LENGTH = 190.0
    REEL_SPEED = 260.0
    PULL = Ship.thrust_for(10.0, 380.0)
    """The cable's maximum force. Compare it with the standard acceleration of 250."""
    CABLE_HEALTH = 45.0
    """How much damage `self` has to suffer to let go."""
    MAX_TETHER_SECONDS = 7.0

    def __init__(self, relative_to: PosVel, config: EnemyConfig) -> None:
        """Create a new pirate without a captive."""
        super().__init__(relative_to, config)
        self.captive: Ship | None = None
        self.cable_length: float = 0.0
        self.cable_health: float = 0.0
        self.tether_seconds: float = 0.0
        self._captive_vel: Vec2 = Vec2(0, 0)

    def hook(self, universe: Universe, ship: Ship) -> None:
        """Tether `ship` to `self`."""
        if self.captive is not None or not self.is_hostile_to(ship) or HARPOONED in ship.status_effects:
            return
        self.captive = ship
        self.cable_length = self.distance_to(ship)
        self.cable_health = self.CABLE_HEALTH
        self.tether_seconds = 0.0
        self._captive_vel = ship.vel_relative_to(self)
        if isinstance(ship, PlayerShip):
            self.say(universe, HARPOON_TAUNTS)

    def release(self, universe: Universe, reason: str | None = None) -> None:
        """Let go of the captive."""
        captive, self.captive = self.captive, None
        if captive is None:
            return
        captive.status_effects.pop(HARPOONED, None)
        if reason and isinstance(captive, PlayerShip) and captive.health > 0:
            universe.events.emit(Message(reason, HOT, seconds=2.0))

    def suffer_damage(self, damage: float, attacker: Ship | None = None) -> None:
        """Suffer damage, which can also break the cable."""
        super().suffer_damage(damage, attacker)
        self.cable_health -= damage

    def on_step(self, universe: Universe, dt: float) -> None:
        """Pull on the cable."""
        super().on_step(universe, dt)
        captive = self.captive
        if captive is None:
            return
        self.tether_seconds += dt
        delta = captive.pos_relative_to(self)
        distance = delta.length()
        velocity = captive.vel_relative_to(self)
        boosted = (velocity - self._captive_vel).length_squared() > BOOST_JUMP**2
        self._captive_vel = velocity
        if captive.health <= 0 or boosted:
            self.release(universe, "Cable snapped!")
        elif self.cable_health <= 0:
            self.release(universe, "Cable cut!")
        elif distance > self.CABLE_LENGTH or self.tether_seconds > self.MAX_TETHER_SECONDS or distance == 0:
            self.release(universe, "Cable torn!")
        if self.captive is None:
            return

        captive.status_effects[HARPOONED] = 0.1
        self.cable_length = max(self.REELED_LENGTH, self.cable_length - self.REEL_SPEED * dt)
        stretch = distance - self.cable_length
        if stretch > 0:
            direction = delta / distance
            # A damped spring, that can only pull
            pull = Ship.thrust_for(10.0, 6 * stretch + 3 * velocity.dot(direction))
            impulse = direction * max(0.0, min(self.PULL, pull)) * dt
            captive.add_impulse(-impulse)
            self.add_impulse(impulse)
            self._captive_vel = captive.vel_relative_to(self)

    def on_destroyed(self, universe: Universe) -> None:
        """Free the captive."""
        self.release(universe, "You're free!")
        super().on_destroyed(universe)

    def draw_cable(self, camera: Camera) -> None:
        """Draw the cable between `self` and the captive."""
        if self.captive is None:
            return
        delta = self.captive.pos_relative_to(self)
        tense = delta.length() > self.cable_length
        color = PIRATE_RED.lerp(HOT, 0.5 + 0.5 * math.sin(self.clock * 25)) if tense else STEEL
        sideways = _direction(Vec2(-delta.y, delta.x)) * (0 if tense else 14)
        previous: Pos = self
        for i in range(1, 9):
            end = Pos(self, delta * (i / 8) + sideways * math.sin(i * math.pi / 2 + self.clock * 6) * (i < 8))  # noqa: PLR2004
            camera.draw_hairline(color, previous, end)
            camera.draw_line(color, previous, end, 3)
            previous = end
        camera.draw_circle(color, self.captive, self.captive.radius * 1.7, 1)


class Harpooner(TetherMixin):
    """Hooks its target with a harpoon, drags it around (preferably into planets), and blasts it from up close."""

    NAME = "Harpooner"
    SIZE = 17.0
    MAX_HEALTH = 170.0
    SCORE_VALUE = 200
    ACCELERATION = 230.0
    TURN_ACCELERATION = 420.0
    CRASH_DAMAGE_CAP = 0.5
    LOOT = 0.5
    HARPOON_SPEED = 1500.0
    HARPOON_RANGE = 1000.0
    WINDUP = 0.8

    def __init__(self, relative_to: PosVel, config: EnemyConfig) -> None:
        """Create a new harpooner."""
        super().__init__(relative_to, config)
        self.windup: float | None = None
        """When it started aiming."""
        self.planet: Disk | None = None

    def look_around(self, universe: Universe) -> None:
        """Also look for a planet to smash its captive into."""
        super().look_around(universe)
        self.planet = None
        if self.captive is not None:
            closest = min(universe.planets, key=self.distance_squared_to, default=None)
            if closest is not None and self.distance_to(closest) - closest.radius < 2500:  # noqa: PLR2004
                self.planet = closest

    def maneuver(self, dt: float) -> None:
        """Get into harpoon-range, or drag the captive away."""
        if self.captive is None:
            self.facing = self.aim(self.HARPOON_SPEED)
            self.steer(self.orbit_velocity(650, 90, 1), dt)
            return
        away = self.pos_relative_to(self.captive)
        self.facing = -away
        if self.planet is not None:
            # Fly past the planet, so that the cable drags the captive into it
            way = self.planet.pos_relative_to(self)
            away = way + _direction(Vec2(-way.y, way.x)) * (self.planet.radius + 2 * self.radius + 60)
        self.steer(_direction(away) * 500, dt)

    def script(self, universe: Universe) -> Script:  # noqa: ARG002
        """Aim, harpoon, and then use the shotgun."""
        while True:
            yield random.uniform(0.6, 1.4)
            if self.captive is None:
                if not self.can_attack(self.HARPOON_RANGE) or HARPOONED in self.target.status_effects:
                    continue
                self.windup = self.clock
                yield self.WINDUP
                self.windup = None
                self.fire(Harpoon, self.get_faced_direction(), self.HARPOON_SPEED)
                yield 1.6
            elif self.distance_to(self.captive) < 420:  # noqa: PLR2004
                self.windup = self.clock
                yield 0.5
                self.windup = None
                for _ in range(6):
                    direction = self.get_faced_direction().rotate(random.uniform(-13, 13))
                    self.fire(PirateShot, direction, random.uniform(700, 900))
                yield 1.0

    def draw_hull(self, painter: _Painter, hull: Color) -> None:
        """Draw a heavy ship with a harpoon-launcher between two horns."""
        self.draw_cable(painter.camera)
        if self.windup is not None and self.captive is None:
            progress = min(1.0, (self.clock - self.windup) / self.WINDUP)
            end = self.HARPOON_RANGE / self.radius * (0.3 + 0.7 * progress)
            painter.camera.draw_hairline(PIRATE_RED.lerp(HOT, progress), painter.at(2.0, 0), painter.at(end, 0))
        for y in (-0.6, 0.6):
            self.draw_flame(painter, -1.1, y, 0.35, 1.3)
        painter.mirrored(PIRATE_RED, [(0.6, 0.6), (1.4, 1.35), (2.3, 0.95), (1.6, 0.95), (1.0, 0.3)])
        painter.polygon(
            PIRATE_RED, [(1.1, 0.75), (0.3, 1.25), (-1.3, 1.0), (-1.3, -1.0), (0.3, -1.25), (1.1, -0.75)]
        )
        painter.polygon(hull, [(0.95, 0.6), (0.25, 1.0), (-1.1, 0.8), (-1.1, -0.8), (0.25, -1.0), (0.95, -0.6)])
        painter.line(STEEL, (0.2, 0), (1.7, 0), 0.35)
        if self.captive is None:
            painter.polygon(BONE, [(2.3, 0), (1.5, 0.4), (1.7, 0), (1.5, -0.4)])
        draw_skull(painter.camera, painter.at(-0.4, 0), 0.42 * self.radius)


class Boarder(PirateShip):
    """Lunges at its target, latches onto it and drinks its fuel. Destroy it to get the fuel back."""

    NAME = "Boarder"
    SIZE = 12.0
    MAX_HEALTH = 85.0
    SCORE_VALUE = 150
    ACCELERATION = 330.0
    TURN_ACCELERATION = 900.0
    CRASH_DAMAGE_CAP = 0.6
    LOOT = 0.35
    LUNGE_SPEED = 720.0
    LUNGE_SECONDS = 1.2
    WINDUP = 0.7
    LATCH_GAP = 4.0
    LATCH_RANGE = 16.0
    DRAIN = 9.0
    """Fuel per second."""
    TANK = 70.0
    BITE = 1.5
    """Damage per second while latched on."""

    def __init__(self, relative_to: PosVel, config: EnemyConfig) -> None:
        """Create a new boarder."""
        super().__init__(relative_to, config)
        self.host: Ship | None = None
        self.stolen_fuel: float = 0.0
        self.mode: str = "stalk"
        self.lunge_direction: Vec2 = Vec2(0, 0)
        self.latch_direction: Vec2 = Vec2(1, 0)
        """From the host to `self`. Doesn't rotate with the host, so it's possible to turn around and shoot."""
        self._host_vel: PosVel | None = None

    def maneuver(self, dt: float) -> None:
        """Do whatever the current mode requires."""
        self.facing = self.target.pos_relative_to(self)
        match self.mode:
            case "stalk":
                self.steer(self.orbit_velocity(420, 200, 1), dt)
            case "windup":
                self.steer(self.orbit_velocity(420, 0, 1), dt)
            case "lunge":
                self.facing = self.lunge_direction
                self.steer(self.lunge_direction * self.LUNGE_SPEED, dt, strength=4, avoid=False)
            case "latched":
                self.facing = -self.latch_direction
                self.thrust_state = ThrustState.NONE
            case "flee":
                away = _direction(self.pos_relative_to(self.target))
                self.facing = away
                self.steer(away * self.MAX_SPEED, dt)

    def script(self, universe: Universe) -> Script:
        """Stalk, lunge, latch, flee, repeat."""
        while True:
            self.mode = "stalk"
            yield random.uniform(0.8, 1.6)
            if not self.can_attack(750):
                continue
            self.mode = "windup"
            yield self.WINDUP
            if not self.can_attack(1200):
                continue
            self.lunge_direction = self.aim(self.LUNGE_SPEED)
            self.mode = "lunge"
            lunged_at = self.clock
            while self.clock - lunged_at < self.LUNGE_SECONDS and self.host is None:
                self._try_to_latch(universe)
                yield 0.0
            while self.host is not None:
                yield 0.0
            if self.stolen_fuel >= self.TANK:
                self.mode = "flee"
                yield 5.0
                self.stolen_fuel = min(self.stolen_fuel, 0.5 * self.TANK)
            else:
                self.mode = "stalk"
                yield 1.5

    def _try_to_latch(self, universe: Universe) -> None:
        for ship in universe.ships:
            reach = self.radius + ship.radius + self.LATCH_RANGE
            if ship is self or ship.health <= 0 or not self.is_hostile_to(ship):
                continue
            if BOARDED not in ship.status_effects and self.distance_squared_to(ship) < reach**2:
                self.host = ship
                self.mode = "latched"
                self.latch_direction = _direction(self.pos_relative_to(ship))
                # A jolt
                ship.add_impulse(self.vel_relative_to(ship) * 0.3 * min(self.mass, ship.mass))
                self._host_vel = PosVel(ship, Vec2(0, 0), Vec2(0, 0))
                if isinstance(ship, PlayerShip):
                    self.say(universe, BOARD_TAUNTS)
                return

    def on_step(self, universe: Universe, dt: float) -> None:
        """Hold on to the host."""
        super().on_step(universe, dt)
        host = self.host
        if host is None:
            return
        shaken_off = (
            self._host_vel is not None and host.vel_relative_to(self._host_vel).length_squared() > BOOST_JUMP**2
        )
        self._host_vel = PosVel(host, Vec2(0, 0), Vec2(0, 0))
        if shaken_off or host.health <= 0 or self.stolen_fuel >= self.TANK:
            self.host = None
            host.status_effects.pop(BOARDED, None)
            if shaken_off:
                self.damage_indicator_timer = 1.0
                if isinstance(host, PlayerShip):
                    universe.events.emit(Message("Shaken off!", HOT, seconds=2.0))
            return
        host.status_effects[BOARDED] = 0.1
        sip = min(self.DRAIN * dt, max(0.0, host.fuel))
        host.fuel -= sip
        self.stolen_fuel += max(sip, 0.2 * self.DRAIN * dt)  # It gives up if the host is empty
        host.suffer_damage(self.BITE * dt, self)
        # Keep up with the host, slightly correcting for drift
        place = self.latch_direction * (self.radius + host.radius + self.LATCH_GAP)
        drift = place - self.pos_relative_to(host)
        self.add_impulse((drift * 15 - self.vel_relative_to(host)) * self.mass)

    def on_destroyed(self, universe: Universe) -> None:
        """Give the fuel to whoever destroyed `self`."""
        super().on_destroyed(universe)
        if self.host is not None:
            self.host.status_effects.pop(BOARDED, None)
        killer = self.last_attacker
        if killer is not None and self.stolen_fuel > 1:
            killer.fuel = max(killer.fuel, min(FUEL, killer.fuel + self.stolen_fuel))
            if isinstance(killer, PlayerShip):
                universe.events.emit(Message(f"Recovered {self.stolen_fuel:.0f} fuel", GOLD, seconds=2.0))

    def draw_hull(self, painter: _Painter, hull: Color) -> None:
        """Draw a tick with claws, that fills up with fuel."""
        self.draw_flame(painter, -0.8, 0, 0.5, 2.8 if self.mode == "lunge" else 1.2)
        opening = {"windup": 1.0, "lunge": 0.9, "latched": 0.25}.get(self.mode, 0.55)
        claw_color = PIRATE_RED
        if self.mode == "windup":
            claw_color = PIRATE_RED.lerp(HOT, 0.5 + 0.5 * math.sin(self.clock * 30))
            painter.circle(claw_color, 0, 0, 2.4, 1)
        painter.mirrored(claw_color, [(0.4, 0.9), (1.2, 0.8 + opening), (2.3, 0.2 + opening), (1.4, 0.5 + opening)])
        painter.mirrored(claw_color, [(0.0, 1.0), (-0.3, 1.9), (-1.3, 2.0), (-0.6, 1.0)])
        painter.circle(PIRATE_RED, 0, 0, 1.0)
        painter.circle(hull, 0, 0, 0.82)
        tank = min(1.0, self.stolen_fuel / self.TANK)
        painter.circle(GOLD.lerp(hull, 0.7 - 0.7 * tank), -0.35, 0, 0.3 + 0.4 * tank)
        for y in (-0.35, 0.35):
            painter.circle(HOT, 0.5, y, 0.17)


class Broadside(PirateShip):
    """A galleon that circles its target and fires volleys of cannonballs sideways."""

    NAME = "Galleon"
    SIZE = 27.0
    MAX_HEALTH = 340.0
    SCORE_VALUE = 400
    ACCELERATION = 200.0
    STRAFE = 1.0
    TURN_ACCELERATION = 200.0
    CRASH_DAMAGE_CAP = 0.2
    LOOT = 2.0
    BALL_SPEED = 950.0
    WINDUP = 0.85
    RELOAD = 2.2
    PORTS = (0.9, 0.45, 0.0, -0.45, -0.9)

    def __init__(self, relative_to: PosVel, config: EnemyConfig) -> None:
        """Create a new galleon."""
        super().__init__(relative_to, config)
        self.orbit_side: int = random.choice((-1, 1))
        self.loaded_at: float | None = None
        """When the crew started lighting the fuses."""

    @property
    def gun_side(self) -> int:
        """The side whose cannons point at the target: 1 is right, -1 is left."""
        return -self.orbit_side

    def maneuver(self, dt: float) -> None:
        """Circle the target, showing it the cannons."""
        self.facing = self.aim(self.BALL_SPEED).rotate(-90 * self.gun_side)
        if self.distance_squared_to(self.target) > CATCH_UP_DISTANCE**2:
            self.facing = self.target.pos_relative_to(self)
        self.steer(self.orbit_velocity(700, 230, self.orbit_side), dt)

    def broadside_direction(self) -> Vec2:
        """Return where the cannons point to."""
        return self.get_faced_direction().rotate(90 * self.gun_side)

    def script(self, universe: Universe) -> Script:  # noqa: ARG002
        """Light the fuses once the cannons point at the target, then fire them one after the other."""
        while True:
            yield 0.1
            error = abs(_angle_between(self.broadside_direction(), self.aim(self.BALL_SPEED)))
            if not self.can_attack(1600) or error > 14:  # noqa: PLR2004
                continue
            self.loaded_at = self.clock
            yield self.WINDUP
            self.loaded_at = None
            for x in random.choice((self.PORTS, self.PORTS[::-1])):
                forward = self.get_faced_direction()
                direction = self.broadside_direction()
                origin = (forward * x + direction * 0.4) * self.radius
                self.fire(Cannonball, direction.rotate(-4 * x * self.gun_side), self.BALL_SPEED, origin)
                yield 0.08
            yield self.RELOAD

    def draw_hull(self, painter: _Painter, hull: Color) -> None:
        """Draw a galleon with cannons on both sides and two sails."""
        for y in (-0.35, 0.35):
            self.draw_flame(painter, -1.6, y, 0.25, 0.9)
        glow = 0.0 if self.loaded_at is None else min(1.0, (self.clock - self.loaded_at) / self.WINDUP)
        for side in (-1, 1):
            lit = glow if side == self.gun_side else 0.0
            for x in self.PORTS:
                painter.line(STEEL.lerp(HOT, lit), (x, 0.6 * side), (x, 1.15 * side), 0.16)
                if lit > 0:
                    painter.circle(EMBER.lerp(HOT, lit), x, 1.25 * side, 0.08 + 0.17 * lit)
        painter.polygon(
            PIRATE_RED,
            [(2.1, 0), (1.2, 0.75), (-1.3, 0.85), (-1.65, 0.55), (-1.65, -0.55), (-1.3, -0.85), (1.2, -0.75)],
        )
        painter.polygon(
            hull, [(1.8, 0), (1.1, 0.6), (-1.2, 0.7), (-1.45, 0.42), (-1.45, -0.42), (-1.2, -0.7), (1.1, -0.6)]
        )
        painter.polygon(DECK_COLOR, [(1.35, 0), (0.9, 0.38), (-1.1, 0.45), (-1.1, -0.45), (0.9, -0.38)])
        # The front sail is curved forwards
        painter.polygon(BLACK, [(0.6, -0.95), (0.95, 0), (0.6, 0.95), (0.72, 0)])
        painter.polygon(PIRATE_RED, [(-0.9, -1.05), (-0.5, 0), (-0.9, 1.05), (-0.75, 0)])
        draw_skull(painter.camera, painter.at(0.0, 0), 0.34 * self.radius)


class Smuggler(PirateShip):
    """Runs away with a hold full of treasure, throwing powder kegs at its pursuers. Escapes if it isn't stopped."""

    NAME = "Smuggler"
    SIZE = 14.0
    MAX_HEALTH = 130.0
    SCORE_VALUE = 600
    ACCELERATION = 235.0
    MAX_SPEED = 480.0
    CRASH_DAMAGE_CAP = 0.5
    LOOT = 3.0
    ESCAPE_SECONDS = 50.0
    JUMP_SECONDS = 4.0

    def __init__(self, relative_to: PosVel, config: EnemyConfig) -> None:
        """Create a new smuggler."""
        super().__init__(relative_to, config)
        self.jump_charge: float = 0.0
        """How close it is to jumping away, in [0, 1]."""
        self.escaped: bool = False

    def maneuver(self, dt: float) -> None:
        """Run away in a zigzag, but not so far that nobody can follow."""
        away = _direction(self.pos_relative_to(self.target)).rotate(35 * math.sin(self.clock * 0.9))
        self.facing = away
        too_far = self.distance_squared_to(self.target) > 1500**2
        self.steer(away * (120 if too_far else self.MAX_SPEED), dt)

    def script(self, universe: Universe) -> Script:
        """Drop kegs while running away, then jump."""
        yield 0.5
        self.say(universe, SMUGGLER_TAUNTS)
        started_at = self.clock
        while self.clock - started_at < self.ESCAPE_SECONDS:
            yield random.uniform(1.4, 2.2)
            if self.can_attack(900):
                backward = -self.get_faced_direction()
                self.fire(PowderKeg, backward.rotate(random.uniform(-25, 25)), random.uniform(80, 200))
        if _in_radio_range(universe, self):
            universe.events.emit(Message("The smuggler is about to jump away!", GOLD, seconds=3.0))
        while self.jump_charge < 1:
            self.jump_charge += 0.05 / self.JUMP_SECONDS
            yield 0.05
        # There's no kill to be credited for this
        self.escaped = True
        self.last_attacker = None
        self.color = Color(GHOST_GREEN)
        self.health = 0
        yield 1.0

    def on_destroyed(self, universe: Universe) -> None:
        """Drop the cargo, unless it got away."""
        if not self.escaped:
            super().on_destroyed(universe)
        elif _in_radio_range(universe, self):
            universe.events.emit(Message("The smuggler got away with the treasure!", GOLD))

    def draw_hull(self, painter: _Painter, hull: Color) -> None:
        """Draw a fat little freighter, with gold in its hold."""
        for y in (-0.7, 0.7):
            self.draw_flame(painter, -1.2, y, 0.3, 1.5)
        if self.jump_charge > 0:
            for i in range(3):
                size = 1.4 + 2.6 * ((self.clock * (1 + 2 * self.jump_charge) + i / 3) % 1)
                painter.circle(GHOST_GREEN, 0, 0, size, 1)
        painter.mirrored(PIRATE_RED, [(0.5, 0.8), (-1.3, 1.5), (-1.3, 0.4)])
        painter.polygon(
            PIRATE_RED, [(1.7, 0.4), (0.7, 1.0), (-1.2, 1.0), (-1.2, -1.0), (0.7, -1.0), (1.7, -0.4)]
        )
        painter.polygon(hull, [(1.45, 0.3), (0.65, 0.8), (-1.0, 0.8), (-1.0, -0.8), (0.65, -0.8), (1.45, -0.3)])
        for x, y in ((-0.6, -0.35), (-0.6, 0.35), (0.05, -0.35), (0.05, 0.35)):
            shine = 0.5 + 0.5 * math.sin(self.clock * 4 + 5 * x + 3 * y)
            painter.circle(GOLD.lerp(HOT, shine), x, y, 0.27)
        painter.circle(BONE, 0.95, 0, 0.25)


# ---------------------------------------------------------------------------------------------------------------------
# Bosses
# ---------------------------------------------------------------------------------------------------------------------


class PirateBoss(PirateShip):
    """A huge ship, whose captain fights in phases.

    Every attack is a script, and gets announced by a `telegraph`.
    """

    IS_BOSS = True
    CRASH_DAMAGE_CAP = 0.04
    STRAFE = 1.0
    FRIENDLY_FIRE = 0.25
    SHIELD_RECHARGE_RATE = 0.0  # The shield only comes back with each new phase
    PHASE_THRESHOLDS: tuple[float, ...] = (0.66, 0.33)
    REST: tuple[float, ...] = (1.3, 1.0, 0.7)
    """Seconds between attacks, for each phase."""
    MAX_CREW = 4
    CHARGE_SPEED = 900.0
    CHARGE_DAMAGE = 34.0
    INTRO: tuple[str, ...] = ("Prepare to be boarded!",)
    PHASE_TAUNTS: tuple[tuple[str, ...], ...] = ()
    LAST_WORDS: tuple[str, ...] = ("Tell my parrot... I loved him...",)

    def __init__(self, relative_to: PosVel, config: EnemyConfig) -> None:
        """Create a new boss."""
        super().__init__(relative_to, config)
        self.phase: int = 1
        self.crew: list[BulletEnemy] = []
        self.telegraph: str | None = None
        """Which attack is about to happen, if any."""
        self.telegraph_started_at: float = 0.0
        self.telegraph_seconds: float = 1.0
        self.orbit_side: int = random.choice((-1, 1))
        self.charging: bool = False
        self.charge_direction: Vec2 = Vec2(1, 0)
        self.stunned: bool = False
        self._charge_frame: PosVel = self
        self._charge_hits: set[int] = set()
        self._crashed: bool = False
        self._last_attack: str = ""
        self._gloated: bool = False

    def new_name(self) -> str:
        """Return the captain's name."""
        return captain_name()

    def attacks(self) -> list[Callable[[Universe], Script]]:
        """Return all attacks for the current phase."""
        raise NotImplementedError

    # Script

    def script(self, universe: Universe) -> Script:
        """Make an entrance, then attack until defeated."""
        if _in_radio_range(universe, self):
            _announce(universe, self.NAME, big=True)
            self.say(universe, self.INTRO, urgent=True)
        yield 1.5
        yield from self.fight(universe)

    def fight(self, universe: Universe) -> Script:
        """Use random attacks, but never the same one twice in a row."""
        while True:
            yield self.REST[min(self.phase, len(self.REST)) - 1]
            if not self.can_attack():
                continue
            attacks = self.attacks()
            fresh = [attack for attack in attacks if attack.__name__ != self._last_attack]
            attack = random.choice(fresh or attacks)
            self._last_attack = attack.__name__
            yield from attack(universe)
            self.telegraph = None

    def next_phase(self, universe: Universe) -> Script:
        """Get angry."""
        universe.explode(self, self.radius * 4, 0, color=PIRATE_RED)
        if self.phase - 2 < len(self.PHASE_TAUNTS):
            self.say(universe, self.PHASE_TAUNTS[self.phase - 2], urgent=True)
        self.shield = self.MAX_SHIELD
        yield 1.2
        yield from self.on_new_phase(universe)
        yield from self.fight(universe)

    def on_new_phase(self, universe: Universe) -> Script:  # noqa: ARG002
        """Do something special at the start of a phase."""
        yield 0.0

    def announce(self, telegraph: str, seconds: float) -> float:
        """Start showing a telegraph. Returns `seconds`, for yielding it."""
        self.telegraph = telegraph
        self.telegraph_started_at = self.clock
        self.telegraph_seconds = seconds
        return seconds

    @property
    def telegraph_progress(self) -> float:
        """How soon the announced attack happens, in [0, 1]."""
        return min(1.0, (self.clock - self.telegraph_started_at) / self.telegraph_seconds)

    def reset(self) -> None:
        """Forget about the current attack."""
        self.telegraph = None
        self.charging = False
        self.stunned = False
        self._crashed = False

    # Behavior

    def retarget(self, ships: Iterable[Ship]) -> None:
        """Prefer attacking players."""
        hostiles = [ship for ship in ships if ship.targetable and ship.health > 0 and self.is_hostile_to(ship)]
        if hostiles:
            self.target = min(
                hostiles, key=lambda ship: self.distance_to(ship) * (0.4 if isinstance(ship, PlayerShip) else 1)
            )

    def on_step(self, universe: Universe, dt: float) -> None:
        """Notice new phases, and ram ships."""
        thresholds = self.PHASE_THRESHOLDS
        if self.phase <= len(thresholds) and self.health < thresholds[self.phase - 1] * self.MAX_HEALTH:
            self.phase += 1
            self.reset()
            self.follow(self.next_phase(universe))
        super().on_step(universe, dt)
        if self.charging:
            self._ram_ships(universe)
        if self.phase > 1 and random.random() < 4 * dt:
            # Burn
            edge = Pos(self, Vec2(1, 0).rotate(random.uniform(0, 360)))
            universe.create_particles_on_disk(self, edge, 2 * self.phase, self.projectile_color, 60)
        if isinstance(self.target, PlayerShip) and self.target.health <= 0 and not self._gloated:
            self._gloated = True
            self.say(universe, KILL_TAUNTS, urgent=True)

    def repair_refuel(self) -> None:
        """Bosses don't repair themselves, that would be frustrating."""

    def on_crash(self) -> None:
        """Remember to be stunned if this happened while charging."""
        self._crashed = self.charging

    def on_destroyed(self, universe: Universe) -> None:
        """Go out with a bang."""
        super().on_destroyed(universe)
        for _ in range(6):
            offset = Vec2(random.uniform(0.3, 1.2) * self.radius, 0).rotate(random.uniform(0, 360))
            color = random.choice((EMBER, HOT, self.projectile_color))
            universe.explode(PosVel(self, offset, offset), self.radius * random.uniform(2, 4), 0, color=color)
        self.say(universe, self.LAST_WORDS, urgent=True)

    # Attacks that several bosses share

    def ring(self, count: int, speed: float, *, gap_at: Vec2, gap: float, turn: float = 0.0) -> None:
        """Fire a ring of orbs, leaving out `gap` degrees around `gap_at`."""
        for i in range(count):
            direction = Vec2(1, 0).rotate(360 * i / count + turn)
            if abs(_angle_between(gap_at, direction)) > gap / 2:
                self.fire(Orb, direction, speed)

    def spiral(self, *, arms: int, seconds: float, turn: float, speed: float) -> Script:
        """Fire rotating arms of orbs."""
        yield self.announce("spiral", 1.0)
        angle = random.uniform(0, 360)
        interval = 0.12
        for _ in range(int(seconds / interval)):
            for arm in range(arms):
                self.fire(Orb, Vec2(1, 0).rotate(angle + 360 * arm / arms), speed)
            angle += turn
            yield interval

    def charge(self, universe: Universe, windup: float = 1.3, seconds: float = 1.3) -> Script:
        """Ram the target. The direction is locked shortly before the charge, so it can be dodged."""
        self.announce("charge", windup)
        locked_at = self.clock + windup - 0.45
        while self.clock < locked_at:
            self.charge_direction = self.aim(self.CHARGE_SPEED)
            yield 0.0
        yield 0.45
        self.telegraph = None
        self._charge_frame = PosVel(self.target, Vec2(0, 0), Vec2(0, 0))
        self._charge_hits = {id(self)}
        self._crashed = False
        self.charging = True
        started_at = self.clock
        while self.clock - started_at < seconds and not self._crashed:
            yield 0.0
        self.charging = False
        if self._crashed:
            self.say(universe, ("Who put that planet there?!", "I meant to do that!", "My paint job!"), urgent=True)
            self.stunned = True
            yield 2.5
            self.stunned = False
        self._crashed = False

    def _ram_ships(self, universe: Universe) -> None:
        """Shove away ships in front, instead of relying on bouncing, which would kill almost anything."""
        for ship in universe.ships:
            if id(ship) in self._charge_hits or ship.health <= 0:
                continue
            delta = ship.pos_relative_to(self)
            if delta.length_squared() > (self.radius + ship.radius + 15) ** 2:
                continue
            self._charge_hits.add(id(ship))
            outward = _direction(delta)
            closing = min(0.0, ship.vel_relative_to(self).dot(outward))
            ship.add_impulse(outward * (250 - closing) * ship.mass)
            ship.suffer_damage(self.CHARGE_DAMAGE, self)
            universe.explode(PosVel(self, outward * self.radius, Vec2(0, 0)), 90, 0, color=HOT)

    def call_crew(self, universe: Universe, ship_types: Sequence[type[PirateShip]]) -> Script:
        """Call reinforcements."""
        self.crew = [ship for ship in self.crew if ship.health > 0]
        self.say(universe, ("All hands on deck!", "Get in here, you lazy barnacles!", "Crew! Earn your grog!"))
        yield self.announce("call", 1.0)
        for i, ship_type in enumerate(ship_types[: max(0, self.MAX_CREW - len(self.crew))]):
            side = 1 if i % 2 else -1
            offset = -self.get_faced_direction().rotate(side * (25 + 30 * (i // 2))) * (self.radius + 120)
            config = EnemyConfig(relative_pos=offset, relative_vel=offset, target_ship=self.target)
            self.crew.append(universe.add_enemy(config, ship_type, relative_to=self))
            yield 0.15

    # Movement

    def cruise(self, dt: float) -> None:
        """Move around while not doing anything special."""
        self.steer(self.orbit_velocity(800, 160, self.orbit_side), dt)

    def maneuver(self, dt: float) -> None:
        """Move according to the current attack."""
        self.facing = self.target.pos_relative_to(self)
        if self.stunned:
            self.facing = None
            self.thrust_state = ThrustState.NONE
        elif self.charging:
            self.facing = self.charge_direction
            wanted = self.charge_direction * self.CHARGE_SPEED - self.vel_relative_to(self._charge_frame)
            self.apply_force(wanted * 4 * self.mass, dt)
            self.thrust_state = ThrustState.FORWARD
        elif self.telegraph == "charge":
            self.facing = self.charge_direction
            self.steer(Vec2(0, 0), dt)
        elif self.distance_squared_to(self.target) > CATCH_UP_DISTANCE**2:
            self.steer(self.velocity_towards(Vec2(0, 0), 1000), dt, strength=2)
        else:
            self.cruise(dt)

    # Drawing

    def draw_telegraph(self, painter: _Painter) -> None:
        """Warn about the attack that's about to happen."""
        camera = painter.camera
        progress = self.telegraph_progress
        blink = self.projectile_color.lerp(HOT, 0.5 + 0.5 * math.sin(self.clock * (15 + 25 * progress)))
        match self.telegraph:
            case "charge":
                side = Vec2(-self.charge_direction.y, self.charge_direction.x) * self.radius
                lane = self.charge_direction * self.CHARGE_SPEED * 1.25
                for sign in (-1, 1):
                    camera.draw_hairline(blink, Pos(self, side * sign), Pos(self, side * sign + lane))
                for i in range(1, 8):
                    if i / 8 <= progress:
                        tip = self.charge_direction * (self.radius * 0.6) + lane * (i / 8)
                        for sign in (-1, 1):
                            back = tip - self.charge_direction * self.radius * 0.7 + side * sign * 0.8
                            camera.draw_line(blink, Pos(self, tip), Pos(self, back), 0.12 * self.radius)
            case "spiral" | "ring":
                camera.draw_circle(blink, self, self.radius * (3.0 - 1.8 * progress), 2)
                camera.draw_circle(blink, self, self.radius * (4.2 - 3.0 * progress), 1)
            case "call":
                for i in range(3):
                    camera.draw_circle(GOLD, self, self.radius * (1.2 + 4 * ((progress * 2 + i / 3) % 1)), 1)

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw `self` and its telegraphs."""
        if self.telegraph is not None and _pixels(camera, self.radius) >= TINY:
            self.draw_telegraph(_Painter(camera, self))
        super().draw(camera, color)
        if self.stunned and _pixels(camera, self.radius) >= TINY:
            for i in range(4):
                angle = self.clock * 200 + 90 * i
                camera.draw_circle(GOLD, Pos(self, Vec2(1.3 * self.radius, 0).rotate(angle)), 0.1 * self.radius)


class CorsairCaptain(PirateBoss, TetherMixin):
    """A fast duelist: Grapeshot, sweeping gunfire, powder kegs, and a harpoon to keep you close."""

    NAME = "Corsair"
    SIZE = 40.0
    MAX_HEALTH = 1400.0
    MAX_SHIELD = 100.0
    SCORE_VALUE = 2000
    ACCELERATION = 300.0
    TURN_ACCELERATION = 260.0
    LOOT = 4.0
    PHASE_THRESHOLDS = (0.5,)
    REST = (1.2, 0.7)
    CABLE_HEALTH = 150.0
    PULL = Ship.thrust_for(10.0, 420.0)
    REELED_LENGTH = 260.0
    INTRO = (
        "Stand and deliver! Or sit. It's a cockpit.",
        "I'll have your ship, your fuel and your snacks!",
        "They say I can't park. They never say it twice.",
    )
    PHASE_TAUNTS = (
        ("You scratched my ship! It's STOLEN! Do you know how rare that is?!", "Now I'm using BOTH hands!"),
    )
    LAST_WORDS = ("I want... a rematch...", "Fine! Keep your snacks!")
    GRAPE_SPEED = 800.0
    SWEEP_SPEED = 1000.0

    def attacks(self) -> list[Callable[[Universe], Script]]:
        """Return all attacks for the current phase."""
        attacks = [self.grapeshot, self.sweep, self.keg_run, self.harpoon]
        return attacks if self.phase == 1 else [*attacks, self.flurry]

    def on_new_phase(self, universe: Universe) -> Script:
        """Call for help."""
        yield from self.call_crew(universe, (PirateSkiff, PirateSkiff))

    def grapeshot(self, universe: Universe) -> Script:  # noqa: ARG002
        """Fire cones of shot, with every second one filling the gaps of the previous one."""
        yield self.announce("cone", 0.8)
        self.telegraph = None
        for volley in range(1 + self.phase):
            aim = self.aim(self.GRAPE_SPEED)
            for i in range(-3, 4):
                self.fire(Orb, aim.rotate(9 * i + 4.5 * (volley % 2)), self.GRAPE_SPEED)
            yield 0.45

    def sweep(self, universe: Universe) -> Script:  # noqa: ARG002
        """Sweep a stream of shots across the target."""
        yield self.announce("cone", 0.8)
        self.telegraph = None
        for side in (-1, 1)[: self.phase]:
            start = self.aim(self.SWEEP_SPEED)
            for i in range(18):
                self.fire(PirateShot, start.rotate(side * (40 - 80 * i / 17)), self.SWEEP_SPEED)
                yield 0.05
            yield 0.3

    def keg_run(self, universe: Universe) -> Script:
        """Charge past the target, throwing powder kegs in all directions."""
        charge = self.charge(universe, windup=1.0, seconds=0.9)
        next_keg = self.clock
        for wait in charge:
            if self.charging and self.clock > next_keg:
                next_keg = self.clock + 0.16
                side = random.choice((-90, 90))
                self.fire(PowderKeg, self.charge_direction.rotate(side + random.uniform(-30, 30)), 160)
            yield wait

    def harpoon(self, universe: Universe) -> Script:
        """Harpoon the target, then greet it with grapeshot."""
        yield self.announce("harpoon", 0.8)
        self.telegraph = None
        self.fire(Harpoon, self.aim(1500), 1500)
        yield 1.0
        if self.captive is not None:
            yield 1.0
            yield from self.grapeshot(universe)
            self.release(universe)

    def flurry(self, universe: Universe) -> Script:  # noqa: ARG002
        """Fire rings with a gap, that keeps moving."""
        yield self.announce("ring", 0.9)
        self.telegraph = None
        gap_at = self.aim(520).rotate(random.choice((-1, 1)) * 30)
        turn = random.choice((-18, 18))
        for i in range(4):
            self.ring(36, 520, gap_at=gap_at.rotate(turn * i), gap=48)
            yield 0.5

    def cruise(self, dt: float) -> None:
        """Dance around the target."""
        distance = 560 + 150 * math.sin(self.clock * 0.8)
        self.steer(self.orbit_velocity(distance, 280, self.orbit_side), dt)

    def draw_telegraph(self, painter: _Painter) -> None:
        """Also warn about cones and harpoons."""
        progress = self.telegraph_progress
        color = PIRATE_RED.lerp(HOT, progress)
        aim = self.target.pos_relative_to(self)
        if self.telegraph == "cone":
            for angle in (-36, 36):
                end = _direction(aim).rotate(angle * (1.4 - 0.4 * progress)) * 700
                painter.camera.draw_hairline(color, self, Pos(self, end))
            painter.circle(color, 1.4, 0, 0.1 + 0.35 * progress)
        elif self.telegraph == "harpoon":
            painter.camera.draw_hairline(color, self, Pos(self, _direction(aim) * 1300 * progress))
        else:
            super().draw_telegraph(painter)

    def draw_hull(self, painter: _Painter, hull: Color) -> None:
        """Draw a sleek, crimson-winged raider."""
        self.draw_cable(painter.camera)
        for y in (-0.55, 0, 0.55):
            self.draw_flame(painter, -1.1, y, 0.2, 2.2 if self.charging else 1.0)
        # Wings like scimitars
        painter.mirrored(PIRATE_RED, [(0.7, 0.7), (0.0, 1.5), (-1.7, 2.0), (-0.9, 1.3), (-0.9, 0.6)])
        painter.mirrored(BONE, [(0.0, 1.5), (-1.7, 2.0), (-0.3, 1.4)])
        painter.mirrored(STEEL, [(1.5, 0.45), (1.5, 0.6), (0.3, 0.75), (0.3, 0.45)])
        painter.polygon(
            PIRATE_RED, [(2.0, 0), (0.9, 0.7), (-0.6, 1.0), (-1.2, 0.6), (-1.2, -0.6), (-0.6, -1.0), (0.9, -0.7)]
        )
        painter.polygon(
            hull, [(1.75, 0), (0.8, 0.55), (-0.5, 0.82), (-1.0, 0.45), (-1.0, -0.45), (-0.5, -0.82), (0.8, -0.55)]
        )
        painter.polygon(PIRATE_RED, [(1.75, 0), (0.7, 0.12), (-1.0, 0.12), (-1.0, -0.12), (0.7, -0.12)])
        painter.circle(BLACK, -0.05, 0, 0.62)
        draw_skull(painter.camera, painter.at(-0.05, 0), 0.32 * self.radius, crossbones=True)
        if self.phase > 1:
            painter.circle(EMBER, -0.7, 0.55, 0.12 + 0.06 * math.sin(self.clock * 31))


class Phantom(PirateShip):
    """An illusion of a ghost ship. Fragile, but its cannons still hurt."""

    NAME = "Phantom"
    SIZE = 36.0
    MAX_HEALTH = 50.0
    SCORE_VALUE = 50
    ACCELERATION = 220.0
    TURN_ACCELERATION = 200.0
    CRASH_DAMAGE_CAP = 0.5
    LOOT = 0.0
    _SHIP_COLOR = GHOST_GREEN
    HULL_COLOR = GHOST_HULL

    def __init__(self, relative_to: PosVel, config: EnemyConfig) -> None:
        """Create a new illusion."""
        super().__init__(relative_to, config)
        self.projectile_color = Color(GHOST_GREEN)
        self.orbit_side: int = random.choice((-1, 1))

    def maneuver(self, dt: float) -> None:
        """Circle the target."""
        self.facing = self.target.pos_relative_to(self)
        self.steer(self.orbit_velocity(650, 200, self.orbit_side), dt)

    def script(self, universe: Universe) -> Script:  # noqa: ARG002
        """Shoot at the target every now and then."""
        while True:
            yield random.uniform(1.8, 2.8)
            if self.can_attack(1800):
                aim = self.aim(750)
                for angle in (-10, 0, 10):
                    self.fire(Orb, aim.rotate(angle), 750)

    def draw_hull(self, painter: _Painter, hull: Color) -> None:
        """Draw a flickering ghost ship."""
        draw_ghost_ship(painter, hull, 0.55 + 0.25 * math.sin(self.clock * 9), self.clock)


def draw_ghost_ship(painter: _Painter, hull: Color, visibility: float, clock: float) -> None:
    """Draw a tattered ghost ship. `visibility` is in [0, 1]."""
    glow = GHOST_GREEN.lerp(BLACK, 1 - visibility)
    hull = hull.lerp(BLACK, 1 - visibility)
    sway = 0.15 * math.sin(clock * 2)
    outline = [(2.1, 0), (1.1, 0.65), (0.2, 0.75), (-0.9, 0.95), (-1.5, 0.6)]
    outline += [(x, -y) for x, y in reversed(outline)]
    # Wisps of the wake
    for i, y in enumerate((-0.5, 0, 0.5)):
        length = 0.8 + 0.4 * math.sin(clock * 5 + 2 * i)
        painter.polygon(hull.lerp(glow, 0.35), [(-1.2, y - 0.25), (-1.5 - length, y + sway), (-1.2, y + 0.25)])
    painter.polygon(glow, outline)
    painter.polygon(hull, [(0.87 * x, 0.82 * y) for x, y in outline])
    # Ribs of the rotten hull
    for x in (1.0, 0.5, -0.75, -1.15):
        painter.line(glow, (x, -0.5), (x, 0.5), 0.05)
    # Torn sails
    for x in (0.75, -0.75):
        painter.polygon(
            glow.lerp(hull, 0.35),
            [
                (x, -1.25), (x + 0.35 + sway, 0), (x, 1.25), (x - 0.2, 0.8), (x + 0.1, 0.5), (x - 0.1, 0),
                (x + 0.1, -0.5),
            ],
        )  # fmt: skip
    draw_skull(painter.camera, painter.ship, 0.36 * painter.ship.radius, color=glow.lerp(WHITE, 0.4 * visibility))


class GhostCaptain(PirateBoss):
    """A cursed ship that vanishes, ambushes its target from the other side, and summons ghostly cannons."""

    NAME = "Ghost Ship"
    SIZE = 55.0
    MAX_HEALTH = 2000.0
    MAX_SHIELD = 120.0
    SCORE_VALUE = 3000
    ACCELERATION = 240.0
    TURN_ACCELERATION = 160.0
    LOOT = 5.0
    REST = (1.3, 1.0, 0.8)
    _SHIP_COLOR = GHOST_GREEN
    HULL_COLOR = GHOST_HULL
    INTRO = (
        "I have been dead for 300 years. And bored for 299.",
        "Boooo! ...Arrr! ...Sorry, I'm new to haunting.",
        "Death was only a career break.",
    )
    PHASE_TAUNTS = (
        ("You can't kill me! It's been tried! Once! Successfully!", "Your bullets tickle. In a rude way."),
        ("Now you see me, now you see THREE of me!", "Meet the rest of me!"),
    )
    LAST_WORDS = ("Not again...", "I'll be back... I always am...")

    def __init__(self, relative_to: PosVel, config: EnemyConfig) -> None:
        """Create a new ghost ship."""
        super().__init__(relative_to, config)
        self.projectile_color = Color(GHOST_GREEN)
        self.cloaked: bool = False
        self.visibility: float = 1.0
        self.portals: list[tuple[PosVel, Vec2]] = []
        """Where ghostly cannons are about to appear, and where they aim."""
        self._ambush_direction: Vec2 = Vec2(1, 0)

    def new_name(self) -> str:
        """Return the captain's name, and explain what's wrong with them."""
        return f"{captain_name()} (deceased)"

    def attacks(self) -> list[Callable[[Universe], Script]]:
        """Return all attacks for the current phase."""
        attacks = [self.ambush, self.soul_skulls, self.ghost_cannons]
        if self.phase == 3:  # noqa: PLR2004
            attacks.append(self.phantoms)
        return attacks

    def on_new_phase(self, universe: Universe) -> Script:
        """Split up in the final phase."""
        if self.phase == 3:  # noqa: PLR2004
            yield from self.phantoms(universe)
        yield from self.ambush(universe)

    def reset(self) -> None:
        """Also stop being invisible."""
        super().reset()
        self.cloaked = False
        self.targetable = True
        self.portals = []

    def ambush(self, universe: Universe) -> Script:  # noqa: ARG002
        """Vanish, fly to the other side of the target, and reappear with a ring of orbs."""
        self._ambush_direction = -_direction(self.pos_relative_to(self.target)).rotate(random.uniform(-40, 40))
        self.cloaked = True
        yield 0.7
        self.targetable = False
        yield 1.9
        # The rings of the telegraph show where it is
        yield self.announce("ring", 1.0)
        self.telegraph = None
        self.cloaked = False
        self.targetable = True
        for i in range(self.phase):
            gap_at = self.aim(560).rotate(random.uniform(-50, 50))
            self.ring(40, 560, gap_at=gap_at, gap=42, turn=6 * i)
            yield 0.55

    def soul_skulls(self, universe: Universe) -> Script:  # noqa: ARG002
        """Release homing skulls."""
        yield self.announce("call", 0.7)
        self.telegraph = None
        count = 2 + 2 * self.phase
        for i in range(count):
            direction = self.get_faced_direction().rotate(60 + 240 * i / (count - 1))
            muzzle = self.muzzle(direction, clearance=20)
            self.launch(SoulSkull(self, muzzle, direction * 260, self.projectile_color, self.target))
            yield 0.2

    def ghost_cannons(self, universe: Universe) -> Script:  # noqa: ARG002
        """Open portals around the target. Each one aims at where the target is right now, so keep moving."""
        count = 3 + self.phase
        start = random.uniform(0, 360)
        for i in range(count):
            offset = Vec2(620, 0).rotate(start + 360 * i / count + random.uniform(-15, 15))
            self.portals.append((PosVel(self.target, offset, Vec2(0, 0)), -offset.normalize()))
        yield self.announce("portals", 1.1)
        self.telegraph = None
        for angles in ((0,), (-8, 8), (0,)):
            for portal, direction in self.portals:
                for angle in angles:
                    vel = direction.rotate(angle) * 820
                    self.launch(Cannonball(portal, direction * 30, vel, self.projectile_color))
            yield 0.18
        yield 0.3
        self.portals = []

    def phantoms(self, universe: Universe) -> Script:
        """Create illusions."""
        yield self.announce("call", 0.8)
        self.telegraph = None
        self.crew = [ship for ship in self.crew if ship.health > 0]
        for side in (-1, 1)[: max(0, 2 - len(self.crew))]:
            offset = self.get_faced_direction().rotate(90 * side) * (self.radius * 2 + 60)
            config = EnemyConfig(relative_pos=offset, relative_vel=offset, target_ship=self.target)
            self.crew.append(universe.add_enemy(config, Phantom, relative_to=self))
        yield 0.5

    def on_step(self, universe: Universe, dt: float) -> None:
        """Fade in and out, and move the portals."""
        super().on_step(universe, dt)
        self.visibility += _clamp((0.0 if self.cloaked else 1.0) - self.visibility, 1.6 * dt)
        for portal, _ in self.portals:
            portal.step(dt)

    def cruise(self, dt: float) -> None:
        """Drift around the target, or sneak up on it."""
        if self.cloaked and self.telegraph is None:
            self.steer(self.velocity_towards(self._ambush_direction * 480, 900), dt, strength=4)
        else:
            self.steer(self.orbit_velocity(720, 170, self.orbit_side), dt)

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw `self` and the portals."""
        if _pixels(camera, self.radius) < TINY:
            if self.visibility > 0.5:  # noqa: PLR2004
                super().draw(camera, color)
            return
        progress = self.telegraph_progress if self.telegraph == "portals" else 1.0
        for portal, direction in self.portals:
            glow = GHOST_HULL.lerp(GHOST_GREEN, progress)
            camera.draw_circle(glow, portal, 14 + 26 * progress, 2)
            camera.draw_circle(glow, portal, 26 * progress + 6 * math.sin(self.clock * 20) + 8, 1)
            camera.draw_hairline(glow.lerp(BLACK, 0.4), portal, Pos(portal, direction * 900 * progress))
        super().draw(camera, color)

    def draw_hull(self, painter: _Painter, hull: Color) -> None:
        """Draw a ghost ship. It's never completely invisible to an attentive captain."""
        hit = max(0.0, self.damage_indicator_timer - 0.7)
        shimmer = 0.13 + 0.06 * math.sin(self.clock * 13)
        draw_ghost_ship(painter, hull, max(self.visibility, shimmer, hit), self.clock)


class Turret:
    """A separately aimed gun of a flagship."""

    TURN_SPEED = 130.0
    SHOT_SPEED = 850.0
    BURST = 3
    BURST_INTERVAL = 0.13

    def __init__(self, x: float, y: float, cooldown: float) -> None:
        """Create a turret at (forward, right), relative to the ship's radius. It starts after `cooldown` seconds."""
        self.x = x
        self.y = y
        self.direction = _direction(Vec2(x, y))
        """Where it aims, independently of the ship."""
        self.cooldown = cooldown
        self.shots_left = 0

    def offset(self, ship: Ship) -> Vec2:
        """Return the turret's position relative to `ship`."""
        forward = ship.get_faced_direction()
        return (forward * self.x + Vec2(-forward.y, forward.x) * self.y) * ship.radius

    def step(self, ship: PirateBoss, dt: float, reload: float) -> None:
        """Track the target and shoot at it in bursts."""
        offset = self.offset(ship)
        delta = ship.target.pos_relative_to(ship) - offset
        aim = intercept_direction(delta, ship.target.vel_relative_to(ship), self.SHOT_SPEED)
        error = _angle_between(self.direction, aim)
        self.direction = self.direction.rotate(_clamp(error, self.TURN_SPEED * dt))
        self.cooldown -= dt
        if self.cooldown > 0 or abs(error) > 8 or not ship.can_attack(2200):  # noqa: PLR2004
            return
        if self.shots_left == 0:
            self.shots_left = self.BURST
        ship.fire(SmallShot, self.direction.rotate(random.gauss(0, 2.5)), self.SHOT_SPEED, offset)
        self.shots_left -= 1
        self.cooldown = self.BURST_INTERVAL if self.shots_left else reload * random.uniform(0.8, 1.2)

    def draw(self, painter: _Painter, *, active: bool) -> None:
        """Draw the turret, with a glowing eye if it's about to shoot."""
        ship = painter.ship
        base = painter.at(self.x, self.y)
        tip = Pos(base, self.direction * 0.36 * ship.radius)
        painter.camera.draw_circle(PIRATE_RED, base, 0.19 * ship.radius)
        painter.camera.draw_line(STEEL if active else HULL_BLACK, base, tip, 0.1 * ship.radius)
        painter.camera.draw_circle(STEEL if active else HULL_BLACK, base, 0.14 * ship.radius)
        if active:
            warmth = 1 - max(0.0, min(1.0, self.cooldown))
            painter.camera.draw_circle(HULL_BLACK.lerp(HOT, warmth), base, 0.07 * ship.radius)


class PirateFlagship(PirateBoss):
    """The dreaded flagship: Four turrets, spirals, kegs, a ram and a crew. It gets worse the more it burns."""

    NAME = "Flagship"
    SIZE = 90.0
    MAX_HEALTH = 3300.0
    MAX_SHIELD = 250.0
    SCORE_VALUE = 6000
    ACCELERATION = 190.0
    TURN_ACCELERATION = 90.0
    LOOT = 8.0
    REST = (1.5, 1.1, 0.5)
    TURRET_RELOAD = (2.4, 2.0, 2.6)
    BURN = 12.0
    """Damage per second that it does to itself in its final phase."""
    INTRO = (
        "I am the terror of twelve systems! Thirteen, if you count this one!",
        "Behold my flagship! It has CUP HOLDERS!",
        "Kneel before... wait, can you kneel in there?",
    )
    PHASE_TAUNTS = (
        ("Load the big guns! No, the OTHER big guns!", "That was the wine cellar, you monster!"),
        ("If I go down, I'm going down LOUD!", "Full speed ahead! We don't need the brakes any more!"),
    )
    LAST_WORDS = ("A captain... goes down... with the cup holders...", "Worst... raid... ever...")

    def __init__(self, relative_to: PosVel, config: EnemyConfig) -> None:
        """Create a new flagship."""
        super().__init__(relative_to, config)
        self.turrets = [
            Turret(0.7, -0.45, 2.0),
            Turret(0.7, 0.45, 2.6),
            Turret(-0.75, -0.55, 3.0),
            Turret(-0.75, 0.55, 3.6),
        ]

    def new_name(self) -> str:
        """Return the captain's name, with a more impressive rank."""
        return captain_name().replace("Captain", "Dread Admiral")

    def active_turrets(self) -> list[Turret]:
        """Return the turrets that currently work. The final phase has other problems, so there it's only the front."""
        return self.turrets if self.phase == 2 else self.turrets[:2]  # noqa: PLR2004

    def attacks(self) -> list[Callable[[Universe], Script]]:
        """Return all attacks for the current phase."""
        match self.phase:
            case 1:
                return [self.spiral_barrage, self.ram, self.mortars]
            case 2:
                return [self.spiral_barrage, self.ram, self.mortars, self.closing_rings, self.reinforcements]
            case _:
                return [self.spiral_barrage, self.triple_ram, self.closing_rings]

    def on_new_phase(self, universe: Universe) -> Script:
        """Call the crew once, or start burning."""
        if self.phase == 2:  # noqa: PLR2004
            yield from self.reinforcements(universe)

    def spiral_barrage(self, universe: Universe) -> Script:  # noqa: ARG002
        """Fire rotating arms of orbs. In the final phase, they turn around in the middle."""
        turn = random.choice((-1, 1)) * 11
        yield from self.spiral(arms=2 + self.phase, seconds=2.6, turn=turn, speed=480)
        if self.phase == 3:  # noqa: PLR2004
            yield from self.spiral(arms=5, seconds=2.0, turn=-turn, speed=480)

    def ram(self, universe: Universe) -> Script:
        """Charge once."""
        yield from self.charge(universe)

    def triple_ram(self, universe: Universe) -> Script:
        """Charge three times with less and less warning, but always with enough."""
        for windup in (1.3, 1.1, 1.0):
            yield from self.charge(universe, windup=windup, seconds=1.1)
            yield 0.3

    def mortars(self, universe: Universe) -> Script:  # noqa: ARG002
        """Lob powder kegs to where the target is going to be. Their rings show where they'll explode."""
        yield self.announce("ring", 0.7)
        self.telegraph = None
        for _ in range(3 + 2 * self.phase):
            spread = Vec2(random.gauss(0, 130), random.gauss(0, 130))
            way = self.target.pos_relative_to(self) + spread
            # Relative to the target, its velocity only consists of the way there
            aim = way / PowderKeg.LIFETIME + self.target.vel_relative_to(self)
            self.fire(PowderKeg, _direction(aim), max(150.0, aim.length()))
            yield 0.22

    def closing_rings(self, universe: Universe) -> Script:  # noqa: ARG002
        """Fire rings with a gap. Each gap is next to the previous one."""
        yield self.announce("ring", 1.0)
        self.telegraph = None
        gap_at = self.aim(500).rotate(random.uniform(-25, 25))
        turn = random.choice((-20, 20))
        for i in range(3 + self.phase):
            self.ring(44, 500, gap_at=gap_at.rotate(turn * i), gap=44)
            yield 0.6

    def reinforcements(self, universe: Universe) -> Script:
        """Call a pair of skiffs and a specialist."""
        yield from self.call_crew(universe, (PirateSkiff, PirateSkiff, random.choice((Boarder, Harpooner))))

    def on_step(self, universe: Universe, dt: float) -> None:
        """Aim and fire the turrets, and burn."""
        super().on_step(universe, dt)
        if not (self.stunned or self.charging or self.crew_is_listening()):
            for turret in self.active_turrets():
                turret.step(self, dt, self.TURRET_RELOAD[self.phase - 1])
        if self.phase == 3:  # noqa: PLR2004
            self.health = max(min(self.health, 0.05 * self.MAX_HEALTH), self.health - self.BURN * dt)
            if random.random() < 1.2 * dt:
                offset = Vec2(random.uniform(0.2, 0.9) * self.radius, 0).rotate(random.uniform(0, 360))
                universe.explode(PosVel(self, offset, Vec2(0, 0)), 60, 0, color=EMBER)

    def crew_is_listening(self) -> bool:
        """Return whether it's calling its crew, while the gunners have to listen."""
        return self.telegraph == "call"

    def cruise(self, dt: float) -> None:
        """Slowly circle the target."""
        self.steer(self.orbit_velocity(850, 140, self.orbit_side), dt)

    def draw_hull(self, painter: _Painter, hull: Color) -> None:
        """Draw a man-of-war with ram, sails, turrets, and of course skull and crossbones."""
        for y in (-0.6, -0.2, 0.2, 0.6):
            self.draw_flame(painter, -1.45, y, 0.15, 1.4 if self.charging else 0.6)
        # The ram
        ram_color = BONE
        if self.telegraph == "charge":
            ram_color = BONE.lerp(EMBER, self.telegraph_progress)
        elif self.charging:
            ram_color = HOT
        # Side-sponsons
        painter.mirrored(PIRATE_RED, [(0.55, 0.8), (0.2, 1.3), (-0.9, 1.4), (-1.3, 0.8)])
        painter.mirrored(hull, [(0.45, 0.8), (0.15, 1.2), (-0.85, 1.28), (-1.15, 0.8)])
        painter.polygon(
            PIRATE_RED,
            [
                (1.6, 0.35), (1.0, 0.85), (-1.1, 1.0), (-1.5, 0.75),
                (-1.5, -0.75), (-1.1, -1.0), (1.0, -0.85), (1.6, -0.35),
            ],
        )  # fmt: skip
        painter.polygon(
            hull,
            [
                (1.5, 0.28), (0.95, 0.75), (-1.05, 0.9), (-1.38, 0.68),
                (-1.38, -0.68), (-1.05, -0.9), (0.95, -0.75), (1.5, -0.28),
            ],
        )  # fmt: skip
        painter.polygon(DECK_COLOR, [(1.2, 0.2), (0.85, 0.3), (-1.2, 0.35), (-1.2, -0.35), (0.85, -0.3), (1.2, -0.2)])
        painter.polygon(ram_color, [(2.3, 0), (1.35, 0.42), (1.5, 0), (1.35, -0.42)])
        # Teeth
        painter.mirrored(ram_color, [(1.5, 0.35), (1.95, 0.5), (1.3, 0.6)])
        painter.mirrored(ram_color, [(1.2, 0.62), (1.55, 0.82), (0.95, 0.82)])
        active = self.active_turrets()
        for turret in self.turrets:
            turret.draw(painter, active=turret in active and not self.stunned)
        painter.circle(PIRATE_RED, -0.05, 0, 0.66)
        painter.circle(BLACK, -0.05, 0, 0.6)
        draw_skull(painter.camera, painter.at(-0.05, 0), 0.27 * self.radius, crossbones=True)
        # Fires
        for i in range((self.phase - 1) * 3):
            angle = 2.4 * i + 0.5
            flicker = 0.09 + 0.05 * math.sin(self.clock * (23 + 3 * i) + i)
            painter.circle(EMBER, math.cos(angle) * 0.85, math.sin(angle) * 0.7, flicker * 1.5)
            painter.circle(HOT, math.cos(angle) * 0.85, math.sin(angle) * 0.7, flicker * 0.7)


PIRATE_THREAT: dict[type[BulletEnemy], int] = {
    PirateSkiff: 1,
    Smuggler: 1,
    Boarder: 2,
    Harpooner: 3,
    Broadside: 5,
}
"""All regular pirates, and how dangerous they are."""
PIRATE_BOSSES: list[type[BulletEnemy]] = [CorsairCaptain, GhostCaptain, PirateFlagship]
"""Bosses, from easiest to hardest."""

# ---------------------------------------------------------------------------------------------------------------------
# Raids
# ---------------------------------------------------------------------------------------------------------------------

MAX_RAIDERS = 14
SMUGGLER_CHANCE = 0.15
RAID_SPACING = 130.0
RAID_SPEED = 250.0


def plan_raid(threat: int) -> list[type[PirateShip]]:
    """Spend `threat` on a group of pirates that work well together. The leader comes first.

    There's roughly one galleon per 9 threat, with one specialist and a pair of skiffs for each one.
    """
    budget = max(1, threat)
    raid: list[type[PirateShip]] = []

    def buy(ship_type: type[PirateShip], count: int = 1) -> None:
        nonlocal budget
        for _ in range(count):
            if PIRATE_THREAT[ship_type] <= budget and len(raid) < MAX_RAIDERS:
                budget -= PIRATE_THREAT[ship_type]
                raid.append(ship_type)

    # Huge raids replace small ships by bigger ones, to not have too many ships.
    buy(Broadside, max(budget // 9, (budget - MAX_RAIDERS) // 4) if budget >= 7 else 0)  # noqa: PLR2004
    if budget >= 4:  # noqa: PLR2004
        buy(Harpooner, max(1, budget // 7))
    if random.random() < SMUGGLER_CHANCE:
        buy(Smuggler)
    # Skiffs come in pairs, everything else becomes boarders.
    while budget > 0 and len(raid) < MAX_RAIDERS:
        if budget >= 4 and raid.count(Boarder) * 2 <= raid.count(PirateSkiff):  # noqa: PLR2004
            buy(Boarder)
        else:
            buy(PirateSkiff, 2)
    return raid


def _wedge_slot(index: int) -> Vec2:
    """Return the position of the `index`th ship of a wedge flying in direction (1, 0), with the leader in front.

    >>> [tuple(_wedge_slot(i)) for i in range(3)]
    [(0.0, 0.0), (-1.0, -1.0), (-1.0, 1.0)]
    """
    row = (index + 1) // 2
    return Vec2(-row, (-1 if index % 2 else 1) * row)


def spawn_pirate_raid(universe: Universe, relative_to: PosVel, relative_pos: Vec2, threat: int) -> list[BulletEnemy]:
    """Spawn a group of pirates worth `threat` around a position, moving along with `relative_to`.

    They arrive in a wedge pointing at the closest player.
    """
    leader_pos = PosVel(relative_to, relative_pos, Vec2(0, 0))
    players = [player for player in universe.player_ships if player.health > 0] or universe.player_ships
    target = min(players, key=leader_pos.distance_squared_to)
    heading = _direction(target.pos_relative_to(leader_pos))
    angle = math.degrees(math.atan2(heading.y, heading.x))
    obstacles: list[Disk] = [*universe.planets, *([universe.star] if universe.star is not None else [])]

    raid: list[BulletEnemy] = []
    for i, ship_type in enumerate(plan_raid(threat)):
        slot = _wedge_slot(i).rotate(angle) * RAID_SPACING
        # Don't arrive inside of a planet
        for disk in obstacles:
            offset = Pos(leader_pos, slot).pos_relative_to(disk)
            safe_distance = disk.radius + 150
            if offset.length_squared() < safe_distance**2:
                slot += _direction(offset, -heading) * (safe_distance - offset.length())
        config = EnemyConfig(relative_pos=slot, relative_vel=heading * RAID_SPEED, target_ship=target)
        raid.append(universe.add_enemy(config, ship_type, relative_to=leader_pos))
    if raid and _in_radio_range(universe, raid[0]):
        _announce(universe, f"The {ship_name()}s: {random.choice(RAID_TAUNTS)}")
    return raid
