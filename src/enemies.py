"""More types of enemies. Each one is meant to be beaten in a different way, see their `HINT`s."""

from __future__ import annotations

import math
import random
from enum import Enum, auto
from typing import TYPE_CHECKING

from pygame import Color
from pygame.math import Vector2 as Vec2

from physics import Body, Disk, Pos, ThrustState
from projectiles import Bullet, Rocket
from ship import BulletEnemy, EnemyAI, EnemyConfig, MissileEnemy, RocketEnemy, Ship

if TYPE_CHECKING:
    from collections.abc import Sequence

    from camera import Camera
    from physics import PosVel
    from universe import Universe

WHITE = Color("white")
BLACK = Color("black")
RED = Color("red")
FLAME_COLOR = Color("orange")

BURN_THRESHOLD = 250.0
"""AIs use their main engine instead of the strafing thrusters if their velocity is this wrong."""
AVOID_TIME = 2.5
"""How many seconds AIs look ahead to not crash into planets."""


def unit(vec: Vec2) -> Vec2:
    """Return `vec` with length 1, or an arbitrary direction if it has none.

    >>> unit(Vec2(0, -5))
    Vector2(0, -1)
    >>> unit(Vec2(0, 0))
    Vector2(1, 0)
    """
    return vec.normalize() if vec.length_squared() > 0 else Vec2(1, 0)


def clamped(vec: Vec2, max_length: float) -> Vec2:
    """Return `vec`, shortened to `max_length` if it's longer.

    >>> clamped(Vec2(0, 5), 2)
    Vector2(0, 2)
    """
    return vec * (max_length / vec.length()) if vec.length_squared() > max_length**2 else Vec2(vec)


def lead(delta: Vec2, vel: Vec2, speed: float, *, accel: Vec2 | None = None, delay: float = 0.0) -> Vec2:
    """Return the direction to shoot at, to hit something at `delta` with relative `vel` (and `accel`).

    The projectile gets released in `delay` seconds.

    >>> lead(Vec2(100, 0), Vec2(0, 0), 10)
    Vector2(1, 0)
    """
    accel = accel or Vec2(0, 0)
    aim = delta
    for _ in range(4):  # Fixed-point iteration, converges quickly because projectiles are faster than ships.
        time = delay + min(aim.length() / speed, 5.0)
        aim = delta + vel * time + accel * (time * time / 2)
    return unit(aim)


class SpecialEnemy(BulletEnemy):
    """Common base of all enemies in this module: Strafing thrusters, a turret, and drawing helpers."""

    HINT = ""
    """Tells the player how to fight this enemy."""
    STRAFE_ACCELERATION = 0.0
    """How well the ship can hover into any direction without turning."""

    def __init__(self, relative_to: PosVel, config: EnemyConfig) -> None:
        """Create a new enemy."""
        super().__init__(relative_to, config)
        self.forward = self.get_faced_direction()
        self.strafe: Vec2 = Vec2(0, 0)
        """Desired acceleration by the strafing thrusters, set by the AI."""
        self.age: float = 0.0

    def step(self, dt: float) -> None:
        """Step AI and physics."""
        self.age += dt
        super().step(dt)
        self._add_vel(clamped(self.strafe, self.STRAFE_ACCELERATION) * dt)

    def shoot(self, direction: Vec2, speed: float, bullet_type: type[Bullet] = Bullet) -> Bullet:
        """Fire a projectile into any direction, regardless of where the ship is facing."""
        bullet = bullet_type(self, direction * self.radius * 1.5, direction * speed, self.projectile_color)
        self.launch(bullet)
        return bullet

    # Drawing
    def base_color(self, color: Color | None = None) -> Color:
        """Return the hull's color, which is red after having been hit."""
        return (color or self.color).lerp(RED, min(1.0, self.damage_indicator_timer) * 0.8)

    def draw_shape(self, camera: Camera, color: Color, points: Sequence[tuple[float, float]]) -> None:
        """Draw a polygon, given by (forward, right)-coordinates in multiples of the ship's radius."""
        forward = self.get_faced_direction() * self.radius
        right = Vec2(-forward.y, forward.x)
        camera.draw_polygon(color, [Pos(self, forward * x + right * y) for x, y in points])

    def draw_flame(self, camera: Camera, back: float = -0.9, width: float = 0.5, length: float = 1.0) -> None:
        """Draw the main engine's flame, if it's on."""
        if self.thrust_state == ThrustState.FORWARD:
            tip = back - length * random.uniform(0.7, 1.2)
            self.draw_shape(camera, FLAME_COLOR, [(back, -width), (tip, 0), (back, width)])


class SpecialAI(EnemyAI):
    """Base for the AIs in this module. Subclasses only decide what to do in `act`."""

    def step(self, dt: float) -> None:
        """Look at the target, decide what to do, and don't crash."""
        ship = self.ship
        self.delta_target = ship.target.pos_relative_to(ship)
        self.delta_target_vel = ship.target.vel_relative_to(ship)
        self.distance: float = self.delta_target.length()
        self.can_see_target = ship.target.targetable and ship.target.health > 0
        self.desired_direction = self.delta_target
        ship.thrust_state = ThrustState.NONE
        ship.shooting = False
        ship.strafe = Vec2(0, 0)
        self.act(dt)
        self._avoid()
        ship.rotation_state = ship.calculate_rotation(self.desired_direction)

    def act(self, dt: float) -> None:
        """Decide what to do. By default, just look at the target."""

    def move(self, desired_vel: Vec2, frame: PosVel, *, burn: float = BURN_THRESHOLD) -> None:
        """Try to reach a velocity relative to `frame`.

        Turns around and burns if that velocity is far off, but only uses the strafing thrusters otherwise,
        so that the ship can continue looking at `desired_direction`.
        """
        error = desired_vel - self.ship.vel_relative_to(frame)
        self.ship.strafe = error * 3
        if error.length_squared() > burn**2:
            self.desired_direction = error
            if self.ship.forward.dot(unit(error)) > 0.8:  # noqa: PLR2004
                self.ship.thrust_state = ThrustState.FORWARD

    def go_to(self, offset: Vec2, frame: PosVel, max_speed: float, *, burn: float = BURN_THRESHOLD) -> None:
        """Try to reach a position relative to `frame`, and stop there."""
        delta = offset - self.ship.pos_relative_to(frame)
        acceleration = self.ship.THRUST / self.ship.mass
        speed = min(max_speed, math.sqrt(acceleration * delta.length()))
        self.move(unit(delta) * speed, frame, burn=burn)

    def _avoid(self) -> None:
        """Turn away from the closest planet if about to crash into it."""
        obj = self.ship.closest_object
        if not isinstance(obj, Disk):  # Without a star, it's the universe's origin.
            return
        delta = obj.pos_relative_to(self.ship)
        vel = self.ship.vel_relative_to(obj)
        clearance = obj.radius + self.ship.radius * 3 + 60
        speed_squared = vel.length_squared()
        if delta.length_squared() < clearance**2:
            escape = -delta
        else:
            time = delta.dot(vel) / speed_squared if speed_squared > 0 else 0.0
            # Take the obstacle's size into account, planets can be bigger than the distance we look ahead.
            if time <= 0 or delta.length() - clearance > math.sqrt(speed_squared) * AVOID_TIME:
                return
            miss = vel * time - delta  # From the obstacle's center to our closest approach
            if miss.length_squared() > clearance**2:
                return
            escape = miss if miss.length_squared() > 1 else Vec2(-delta.y, delta.x)
        self.desired_direction = escape
        self.ship.strafe = unit(escape) * 1000
        if self.ship.forward.dot(unit(escape)) > 0:
            self.ship.thrust_state = ThrustState.FORWARD


# ---------------------------------------------------------------------------------------------------------------------
# Kamikaze


class Kamikaze(SpecialEnemy):
    """Rams its target and explodes. Its explosion also sets off other kamikazes."""

    NAME = "Kamikaze"
    HINT = "It explodes! Shoot it early, preferably next to its friends."
    SCORE_VALUE = 60
    MAX_HEALTH = 20
    SIZE = 9.0
    _SHIP_COLOR = Color(255, 90, 20)
    THRUST = Ship.thrust_for(SIZE, 430)
    ROTATION_THRUST = Ship.rotation_thrust_for(SIZE, 900)

    BLAST_RADIUS = 140.0
    BLAST_DAMAGE = 45.0
    TRIGGER_DISTANCE = 80.0
    CONTACT_DISTANCE = 30.0

    def __init__(self, relative_to: PosVel, config: EnemyConfig) -> None:
        """Create a new kamikaze."""
        super().__init__(relative_to, config)
        self.blink: float = 0.0
        self.detonated = False

    def new_ai(self) -> EnemyAI:
        """Create an AI that rams."""
        return KamikazeAI(self)

    def on_step(self, universe: Universe, dt: float) -> None:  # noqa: ARG002
        """Explode at the closest approach to the target."""
        delta = self.target.pos_relative_to(self)
        distance = delta.length() - self.radius - self.target.radius
        self.blink += dt * (2 + 1500 / (distance + 150))
        if self.target.health <= 0 or distance > self.TRIGGER_DISTANCE or not self.is_hostile_to(self.target):
            return
        is_receding = delta.dot(self.target.vel_relative_to(self)) >= 0
        if distance < self.CONTACT_DISTANCE or is_receding:
            self.detonated = True
            self.last_attacker = None  # Nobody gets credit for this.
            self.health = 0

    def on_destroyed(self, universe: Universe) -> None:
        """Explode, no matter why `self` was destroyed. Whoever shot `self` is responsible for the consequences."""
        owner = self if self.detonated else (self.last_attacker or self)
        universe.explode(self, self.BLAST_RADIUS, self.BLAST_DAMAGE, owner, hurts_owner=True)

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a flying warhead, blinking faster when it's close."""
        base = self.base_color(color)
        dark = base.lerp(BLACK, 0.5)
        self.draw_flame(camera, width=0.6, length=2.0)
        self.draw_shape(camera, dark, [(0.2, -0.8), (-1.6, -1.6), (-0.9, 0), (-1.6, 1.6), (0.2, 0.8)])
        self.draw_shape(camera, base, [(1.9, 0), (0.6, 0.85), (-0.6, 0.85), (-1, 0), (-0.6, -0.85), (0.6, -0.85)])
        if self.blink % 1 < 0.5:  # noqa: PLR2004
            camera.draw_circle(Color(255, 240, 120), self, self.radius * 0.6)


class KamikazeAI(SpecialAI):
    """Flies into its target. Doesn't steer for the last moment of its dive, so that it can be dodged."""

    SPEED = 780.0
    DIVE_DISTANCE = 480.0

    def act(self, dt: float) -> None:  # noqa: ARG002
        """Ram the target."""
        if not self.can_see_target:
            return
        closing_speed = -self.delta_target_vel.dot(unit(self.delta_target))
        if self.distance < self.DIVE_DISTANCE and closing_speed > self.SPEED / 2:
            self.desired_direction = -self.delta_target_vel
            return
        self.move(unit(self.delta_target) * self.SPEED, self.ship.target, burn=20)


# ---------------------------------------------------------------------------------------------------------------------
# Sniper


class Slug(Bullet):
    """A very fast, piercing projectile."""

    DAMAGE = 38
    LIFETIME = 0.9
    PIERCING = True

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a long streak."""
        direction = unit(self.relative_vel)
        length = min(500.0, self.age * self.relative_vel.length())
        side = Vec2(-direction.y, direction.x) * 5
        camera.draw_polygon(color or self.color, [Pos(self, side), Pos(self, -direction * length), Pos(self, -side)])
        camera.draw_hairline(WHITE, Pos(self, direction * 10), Pos(self, -direction * length))


class SniperState(Enum):
    """What a sniper is doing."""

    RELOADING = auto()
    AIMING = auto()
    LOCKED = auto()


class Sniper(SpecialEnemy):
    """Shoots rarely, but well, and from far away. Its laser shows where the shot will go."""

    NAME = "Sniper"
    HINT = "Change your course once its laser stops moving."
    SCORE_VALUE = 200
    MAX_HEALTH = 60
    SIZE = 10.0
    _SHIP_COLOR = Color(170, 95, 255)
    THRUST = Ship.thrust_for(SIZE, 260)
    ROTATION_THRUST = Ship.rotation_thrust_for(SIZE, 600)
    STRAFE_ACCELERATION = 120.0

    SLUG_SPEED = 9000.0
    RELOAD_TIME = 2.6
    AIM_TIME = 1.3
    LOCK_TIME = 0.6
    RANGE = 4000.0
    RECOIL = 90.0

    def __init__(self, relative_to: PosVel, config: EnemyConfig) -> None:
        """Create a new sniper."""
        super().__init__(relative_to, config)
        self.state = SniperState.RELOADING
        self.state_timer: float = random.uniform(0.5, 1.0) * self.RELOAD_TIME
        self.aim_direction: Vec2 = self.forward
        self.projectile_color = Color(255, 90, 160)

    def new_ai(self) -> EnemyAI:
        """Create an AI that snipes."""
        return SniperAI(self)

    def handle_shooting(self, dt: float) -> None:
        """Do nothing, the AI shoots."""

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a slim ship with a very long barrel, and its laser."""
        base = self.base_color(color)
        dark = base.lerp(BLACK, 0.5)
        barrel = self.aim_direction if self.state != SniperState.RELOADING else self.get_faced_direction()
        muzzle = Pos(self, barrel * self.radius * 4.5)
        if self.state == SniperState.AIMING:
            strength = 1 - max(0.0, self.state_timer) / self.AIM_TIME
            camera.draw_hairline(BLACK.lerp(self.projectile_color, 0.25 + 0.4 * strength), muzzle, self._laser_end())
        elif self.state == SniperState.LOCKED:
            is_white = self.state_timer % 0.12 < 0.06  # noqa: PLR2004
            thickness = Vec2(-barrel.y, barrel.x) * 1.5
            for offset in (-thickness, thickness):
                start, end = Pos(muzzle, offset), Pos(self._laser_end(), offset)
                camera.draw_hairline(WHITE if is_white else RED, start, end)
            camera.draw_circle(WHITE, muzzle, self.radius * 0.7 * (1 - self.state_timer / self.LOCK_TIME))
        side = Vec2(-barrel.y, barrel.x) * self.radius * 0.25
        camera.draw_polygon(
            dark, [Pos(self, side), Pos(muzzle, side * 0.6), Pos(muzzle, -side * 0.6), Pos(self, -side)]
        )
        self.draw_flame(camera)
        self.draw_shape(camera, dark, [(-0.2, 0), (-1.7, 1.3), (-1.1, 0), (-1.7, -1.3)])
        self.draw_shape(camera, base, [(1.4, 0), (0, 1), (-1.1, 0.5), (-1.1, -0.5), (0, -1)])
        camera.draw_circle(self.projectile_color, self, self.radius * 0.35)

    def _laser_end(self) -> Pos:
        return Pos(self, self.aim_direction * self.SLUG_SPEED * Slug.LIFETIME)


class SniperAI(SpecialAI):
    """Keeps its distance, and takes aim."""

    ship: Sniper
    MIN_DISTANCE = 1500.0
    MAX_DISTANCE = 3000.0

    def __init__(self, ship: Sniper) -> None:
        """Create a new AI."""
        super().__init__(ship)
        self.target_acceleration: Vec2 = Vec2(0, 0)
        self._last_vel: Vec2 | None = None

    def act(self, dt: float) -> None:
        """Reload, aim, lock, shoot, repeat."""
        ship = self.ship
        ship.state_timer -= dt
        if not self.can_see_target and ship.state != SniperState.LOCKED:
            self._switch(SniperState.RELOADING, 1.0)
            return

        if ship.state == SniperState.RELOADING:
            self._reposition()
            if ship.state_timer <= 0 and self.distance < ship.RANGE:
                ship.aim_direction = unit(self.delta_target)
                self._last_vel = None
                self._switch(SniperState.AIMING, ship.AIM_TIME)
        elif ship.state == SniperState.AIMING:
            # Doesn't accelerate from now on, so that it can measure the target's acceleration.
            self._measure_acceleration(dt)
            ship.aim_direction = lead(
                self.delta_target,
                self.delta_target_vel,
                ship.SLUG_SPEED,
                accel=self.target_acceleration,
                delay=ship.LOCK_TIME,
            )
            if ship.state_timer <= 0:
                self._switch(SniperState.LOCKED, ship.LOCK_TIME)
        elif ship.state_timer <= 0:
            ship.launch(
                Slug(
                    ship,
                    ship.aim_direction * ship.radius * 1.5,
                    ship.aim_direction * ship.SLUG_SPEED,
                    ship.projectile_color,
                )
            )
            ship._add_vel(-ship.aim_direction * ship.RECOIL)  # noqa: SLF001
            self._switch(SniperState.RELOADING, ship.RELOAD_TIME * random.uniform(0.8, 1.3))
        if ship.state != SniperState.RELOADING:
            self.desired_direction = ship.aim_direction

    def _switch(self, state: SniperState, seconds: float) -> None:
        self.ship.state = state
        self.ship.state_timer = seconds

    def _measure_acceleration(self, dt: float) -> None:
        if self._last_vel is None:
            self.target_acceleration = Vec2(0, 0)
        else:
            measured = clamped((self.delta_target_vel - self._last_vel) / dt, 500)
            self.target_acceleration += (measured - self.target_acceleration) * min(1.0, dt / 0.12)
        self._last_vel = Vec2(self.delta_target_vel)

    def _reposition(self) -> None:
        towards = unit(self.delta_target)
        if self.distance < self.MIN_DISTANCE:
            vel = -towards * 400
        elif self.distance > self.MAX_DISTANCE:
            vel = towards * min(900.0, 200 + (self.distance - self.MAX_DISTANCE))
        else:
            vel = Vec2(-towards.y, towards.x) * 80
        self.move(vel, self.ship.target)

    def _avoid(self) -> None:
        if self.ship.state == SniperState.RELOADING:
            super()._avoid()


# ---------------------------------------------------------------------------------------------------------------------
# Drones


class Pellet(Bullet):
    """A weak bullet."""

    DAMAGE = 5
    LIFETIME = 1.2


class SwarmDrone(SpecialEnemy):
    """A tiny and weak ship, that flies in a flock.

    A drone that's created using `universe.add_enemy` brings its entire pack.
    """

    NAME = "Swarm Drone"
    HINT = "They're weak, just don't let them surround you."
    SCORE_VALUE = 15
    MAX_HEALTH = 14
    SIZE = 5.5
    _SHIP_COLOR = Color(190, 255, 60)
    THRUST = Ship.thrust_for(SIZE, 480)
    ROTATION_THRUST = Ship.rotation_thrust_for(SIZE, 2500)
    STRAFE_ACCELERATION = 60.0

    PACK_SIZE = 7
    RANGE = 650.0
    RELOAD_TIME = 1.1
    PELLET_SPEED = 1100.0

    def __init__(self, relative_to: PosVel, config: EnemyConfig) -> None:
        """Create a new drone."""
        super().__init__(relative_to, config)
        self.pack: list[SwarmDrone] | None = None
        """All drones of this pack, including `self`."""
        self.burnout_timer: float | None = None
        """Seconds until the drone breaks down, because its carrier was destroyed."""
        self.burnout_cause: Ship | None = None
        """Whoever destroyed the carrier."""
        self.gun_cooldown_timer = random.uniform(0.3, 1.3) * self.RELOAD_TIME
        self.projectile_color = Color(255, 170, 255)

    def new_ai(self) -> EnemyAI:
        """Create a flocking AI."""
        return SwarmAI(self)

    def handle_shooting(self, dt: float) -> None:
        """Shoot single, inaccurate pellets."""
        self.gun_cooldown_timer = max(0, self.gun_cooldown_timer - dt)
        if self.shooting and self.gun_cooldown_timer <= 0:
            self.gun_cooldown_timer = self.RELOAD_TIME * random.uniform(0.7, 1.4)
            aim = lead(self.target.pos_relative_to(self), self.target.vel_relative_to(self), self.PELLET_SPEED)
            self.shoot(aim.rotate(random.gauss(0, 4)), self.PELLET_SPEED, Pellet)

    def on_step(self, universe: Universe, dt: float) -> None:
        """Call the rest of the pack, or break down."""
        if self.pack is None:
            self.pack = [self]
            for _ in range(self.PACK_SIZE - 1):
                _spawn_drone(universe, self, _random_offset(25, 90), Vec2(0, 0), self.target, self.pack)
        if self.burnout_timer is not None:
            self.burnout_timer -= dt
            if self.burnout_timer <= 0:
                self.suffer_damage(self.health + self.shield, self.burnout_cause)

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a tiny dart."""
        base = self.base_color(color)
        if self.burnout_timer is not None and random.random() < 0.5:  # noqa: PLR2004
            base = base.lerp(BLACK, 0.7)
        self.draw_flame(camera, back=-0.5, width=0.4, length=1.6)
        self.draw_shape(camera, base, [(1.7, 0), (-1.2, 1.3), (-0.5, 0), (-1.2, -1.3)])


class SwarmAI(SpecialAI):
    """Boids: Drones like to be close to their pack, but not too close, and circle around their target."""

    ship: SwarmDrone
    THINK_INTERVAL = 0.1

    def __init__(self, ship: SwarmDrone) -> None:
        """Create a new AI."""
        super().__init__(ship)
        self.think_timer: float = random.uniform(0, self.THINK_INTERVAL)
        self.desired_vel: Vec2 = Vec2(0, 0)
        self.orbit_side: int = random.choice((-1, 1))

    def act(self, dt: float) -> None:
        """Flock and shoot."""
        if not self.can_see_target:
            return
        self.think_timer -= dt
        if self.think_timer <= 0:
            self.think_timer += self.THINK_INTERVAL
            self.desired_vel = self._think()
        self.move(self.desired_vel, self.ship.target, burn=50)
        self.ship.shooting = self.distance < self.ship.RANGE

    def _think(self) -> Vec2:
        """Return the desired velocity relative to the target."""
        ship = self.ship
        separation = Vec2(0, 0)
        center = Vec2(0, 0)
        flock_vel = Vec2(0, 0)
        others = 0
        pack = ship.pack or []
        for other in pack:
            if other is ship or other.health <= 0:
                continue
            delta = other.pos_relative_to(ship)
            distance_squared = delta.length_squared()
            if distance_squared < 80**2:
                separation -= delta * (80 / max(100.0, distance_squared))
            center += delta
            flock_vel += other.vel_relative_to(ship)
            others += 1

        towards = unit(self.delta_target)
        if self.distance > 700:  # noqa: PLR2004
            vel = towards * min(900.0, 250 + self.distance * 0.4)
        else:
            # Circle around the target, but dive in and out.
            preferred = 260 + 130 * math.sin(ship.age * 1.3)
            around = Vec2(-towards.y, towards.x) * self.orbit_side
            vel = around * 330 + towards * max(-250.0, min(350.0, (self.distance - preferred) * 2))
        vel += clamped(separation, 1.5) * 200
        if others:
            vel += clamped(center / others * 0.5, 120)
            vel += clamped(flock_vel / others * 0.3, 120)
        return vel


def _random_offset(min_distance: float, max_distance: float) -> Vec2:
    return Vec2(random.uniform(min_distance, max_distance), 0).rotate(random.uniform(0, 360))


def _spawn_drone(  # noqa: PLR0913
    universe: Universe, relative_to: PosVel, pos: Vec2, vel: Vec2, target: Ship, pack: list[SwarmDrone]
) -> SwarmDrone:
    config = EnemyConfig(relative_pos=pos, relative_vel=vel, target_ship=target)
    drone = universe.add_enemy(config, SwarmDrone, relative_to=relative_to)
    drone.pack = pack
    pack.append(drone)
    return drone


def spawn_drone_pack(
    universe: Universe, relative_to: PosVel, relative_pos: Vec2, count: int, target: Ship | None = None
) -> list[SwarmDrone]:
    """Spawn exactly `count` drones around a position, moving along with `relative_to`."""
    pack: list[SwarmDrone] = []
    target = target or universe.player_ships[0]
    for _ in range(count):
        _spawn_drone(universe, relative_to, relative_pos + _random_offset(10, 90), Vec2(0, 0), target, pack)
    return list(pack)


# ---------------------------------------------------------------------------------------------------------------------
# Minelayer


class Mine(Body):
    """Explodes when a ship hostile to its owner comes close, or when it's shot."""

    HEALTH = 8.0
    RADIUS = 8.0
    ARMING_TIME = 1.0
    TRIGGER_DISTANCE = 140.0
    FUSE_TIME = 0.35
    BLAST_RADIUS = 190.0
    BLAST_DAMAGE = 38.0
    LIFETIME = 45.0
    CHECK_INTERVAL = 0.05

    def __init__(self, relative_to: PosVel, relative_pos: Vec2, relative_vel: Vec2, owner: Ship) -> None:
        """Create a new mine."""
        super().__init__(relative_to, relative_pos, relative_vel, self.RADIUS, Color(150, 105, 40))
        self.owner = owner
        self.age: float = 0.0
        self.fuse: float | None = None
        self._check_timer: float = random.uniform(0, self.CHECK_INTERVAL)
        self._is_dud = False

    def on_step(self, universe: Universe, dt: float) -> None:
        """Look for ships, and explode a moment after having found one."""
        self.age += dt
        if self.fuse is not None:
            self.fuse -= dt
            if self.fuse <= 0:
                self.health = 0
            return
        if self.age > self.LIFETIME:
            self._is_dud = True
            self.health = 0
            return
        self._check_timer -= dt
        if self.age < self.ARMING_TIME or self._check_timer > 0:
            return
        self._check_timer += self.CHECK_INTERVAL
        for ship in universe.ships:
            reach = self.TRIGGER_DISTANCE + ship.radius
            if ship.health > 0 and self.owner.is_hostile_to(ship) and self.distance_squared_to(ship) < reach**2:
                self.fuse = self.FUSE_TIME
                break

    def on_destroyed(self, universe: Universe) -> None:
        """Explode, which can set off other mines."""
        if self._is_dud:
            universe.create_particle_cloud(self, 5, self.color, 40)
            return
        owner = self.last_attacker or self.owner
        universe.explode(self, self.BLAST_RADIUS, self.BLAST_DAMAGE, owner, hurts_owner=True)

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a spiky ball. Shows its reach once it's armed, and the explosion's size right before it explodes."""
        base = color or self.color
        for angle in (0, 45, 90, 135):
            spike = Vec2(self.radius * 1.5, 0).rotate(angle)
            camera.draw_hairline(base, Pos(self, spike), Pos(self, -spike))
        camera.draw_circle(base, self, self.radius)
        if self.fuse is not None:
            is_bright = self.fuse % 0.1 < 0.05  # noqa: PLR2004
            camera.draw_ring(WHITE if is_bright else RED, self, self.BLAST_RADIUS)
            camera.draw_circle(WHITE if is_bright else RED, self, self.radius * 0.7)
        elif self.age > self.ARMING_TIME:
            camera.draw_ring(Color(90, 25, 15), self, self.TRIGGER_DISTANCE)
            camera.draw_circle(RED if self.age % 1 < 0.25 else BLACK, self, self.radius * 0.5)  # noqa: PLR2004


class Minelayer(SpecialEnemy):
    """Flies ahead of its target and litters the way with mines."""

    NAME = "Minelayer"
    HINT = "Shoot its mines while it's still close to them."
    SCORE_VALUE = 180
    MAX_HEALTH = 80
    SIZE = 13.0
    _SHIP_COLOR = Color(215, 150, 45)
    THRUST = Ship.thrust_for(SIZE, 380)
    ROTATION_THRUST = Ship.rotation_thrust_for(SIZE, 600)
    STRAFE_ACCELERATION = 120.0

    MAX_MINES = 12
    RELOAD_TIME = 1.0
    RANGE = 1300.0
    THROW_SPEED = 300.0
    MINE_DRIFT = 70.0
    """How fast mines float towards the target."""

    def __init__(self, relative_to: PosVel, config: EnemyConfig) -> None:
        """Create a new minelayer."""
        super().__init__(relative_to, config)
        self.mines: list[Mine] = []
        self.gun_cooldown_timer = self.RELOAD_TIME

    def new_ai(self) -> EnemyAI:
        """Create an AI that gets in the way."""
        return MinelayerAI(self)

    def handle_shooting(self, dt: float) -> None:
        """Only count down, mines get dropped in `on_step`."""
        self.gun_cooldown_timer = max(0, self.gun_cooldown_timer - dt)

    def on_step(self, universe: Universe, dt: float) -> None:  # noqa: ARG002
        """Drop mines."""
        if not self.shooting or self.gun_cooldown_timer > 0:
            return
        self.gun_cooldown_timer = self.RELOAD_TIME * random.uniform(0.8, 1.2)
        self.mines = [mine for mine in self.mines if mine.health > 0]
        if len(self.mines) >= self.MAX_MINES:
            return
        # Slow the mine down relative to the target, otherwise it would just fly away.
        drift = unit(self.target.pos_relative_to(self)) * self.MINE_DRIFT + _random_offset(0, 40)
        vel = clamped(self.target.vel_relative_to(self) + drift, self.THROW_SPEED)
        mine = Mine(self, -self.forward * (self.radius + Mine.RADIUS + 4), vel, self)
        self.mines.append(mine)
        universe.add_body(mine)

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a wide truck with mines in the back."""
        base = self.base_color(color)
        dark = base.lerp(BLACK, 0.5)
        self.draw_flame(camera, back=-1.1, width=0.9, length=0.7)
        self.draw_shape(camera, dark, [(0.3, -1.6), (-1.3, -1.6), (-1.3, 1.6), (0.3, 1.6)])
        self.draw_shape(camera, base, [(1.1, -0.5), (1.1, 0.5), (0.3, 1), (-1, 1), (-1, -1), (0.3, -1)])
        right = Vec2(-self.forward.y, self.forward.x) * self.radius
        for side in (-1.3, 1.3):
            has_mine = self.gun_cooldown_timer < self.RELOAD_TIME / 2
            camera.draw_circle(RED if has_mine else BLACK, Pos(self, right * side - self.forward * 6), 4)


class MinelayerAI(SpecialAI):
    """Stays in front of wherever the target is heading."""

    ship: Minelayer

    def act(self, dt: float) -> None:  # noqa: ARG002
        """Fly in slalom lines ahead of the target."""
        if not self.can_see_target:
            return
        heading = unit(self.ship.target.forward).rotate(28 * math.sin(self.ship.age * 0.9))
        self.go_to(heading * 750, self.ship.target, 750, burn=60)
        self.ship.shooting = self.distance < self.ship.RANGE


# ---------------------------------------------------------------------------------------------------------------------
# Bulwark


class Bulwark(SpecialEnemy):
    """Slowly advances behind a big shield, which makes bullets ricochet.

    The shield doesn't help against hits from the sides, against piercing projectiles, or against explosions.
    Rockets and other explosive projectiles overload it.
    """

    NAME = "Bulwark"
    HINT = "Its shield can't be shot through. Get behind it!"
    SCORE_VALUE = 250
    MAX_HEALTH = 110
    SIZE = 16.0
    _SHIP_COLOR = Color(80, 125, 235)
    THRUST = Ship.thrust_for(SIZE, 290)
    ROTATION_THRUST = Ship.rotation_thrust_for(SIZE, 140)
    STRAFE_ACCELERATION = 110.0

    SHIELD_HALF_ANGLE = 60.0
    SHIELD_RADIUS = 1.35  # relative to radius
    SHIELD_COLOR = Color(130, 240, 255)
    OVERLOAD_TIME = 4.0
    MAX_TURN_SPEED = 26.0
    RELOAD_TIME = 1.5
    PELLETS = 5
    SHOT_SPEED = 1000.0
    RANGE = 1100.0
    RICOCHET_LIFETIME = 0.8

    def __init__(self, relative_to: PosVel, config: EnemyConfig) -> None:
        """Create a new bulwark."""
        super().__init__(relative_to, config)
        self.overload_timer: float = 0.0
        self.shield_flash: float = 0.0
        self.gun_cooldown_timer = self.RELOAD_TIME
        self.projectile_color = Color(255, 200, 90)
        self._sparks: list[Vec2] = []

    def new_ai(self) -> EnemyAI:
        """Create an AI that keeps the shield pointed at its target."""
        return BulwarkAI(self)

    def step(self, dt: float) -> None:
        """Step, but turn slowly, so that it can be flanked."""
        self.overload_timer = max(0, self.overload_timer - dt)
        self.shield_flash = max(0, self.shield_flash - dt)
        self.angular_velocity = max(-self.MAX_TURN_SPEED, min(self.MAX_TURN_SPEED, self.angular_velocity))
        super().step(dt)

    def handle_shooting(self, dt: float) -> None:
        """Fire a fan of bullets."""
        self.gun_cooldown_timer = max(0, self.gun_cooldown_timer - dt)
        if self.shooting and self.gun_cooldown_timer <= 0:
            self.gun_cooldown_timer = self.RELOAD_TIME
            for i in range(self.PELLETS):
                self.shoot(self.forward.rotate(9 * (i - (self.PELLETS - 1) / 2)), self.SHOT_SPEED, BulwarkShot)

    def on_step(self, universe: Universe, dt: float) -> None:  # noqa: ARG002
        """Show ricochets."""
        for spark in self._sparks:
            universe.create_particles_on_disk(self, Pos(self, spark), 4, self.SHIELD_COLOR, 200)
        self._sparks.clear()

    def swept_intersects_disk(self, other: Disk, dt: float) -> bool:
        """Determine whether `other` hits, after making projectiles bounce off of the shield."""
        if (
            self.overload_timer <= 0
            and isinstance(other, Bullet)
            and not other.PIERCING
            and (impact := self._shield_impact(other, dt)) is not None
        ):
            if other.BLAST_RADIUS > 0 or isinstance(other, Rocket):
                self.overload_timer = self.OVERLOAD_TIME
            else:
                self._ricochet(other, impact)
                return False
        return super().swept_intersects_disk(other, dt)

    def _shield_impact(self, projectile: Bullet, dt: float) -> Vec2 | None:
        """Return where a projectile hit the shield (relative to `self`) in the last `dt` seconds, if it did."""
        delta = projectile.pos_relative_to(self)
        vel = projectile.vel_relative_to(self)
        shield_radius = self.radius * self.SHIELD_RADIUS + projectile.radius
        # Solve |delta - vel * time_ago| == shield_radius for the moment of entry
        a = vel.length_squared()
        b = delta.dot(vel)
        discriminant = b * b - a * (delta.length_squared() - shield_radius**2)
        if a == 0 or discriminant < 0:
            return None
        time_ago = (b + math.sqrt(discriminant)) / a
        if not 0 <= time_ago <= dt:
            return None
        impact = delta - vel * time_ago
        is_in_front = self.forward.dot(impact) > impact.length() * math.cos(math.radians(self.SHIELD_HALF_ANGLE))
        return impact if is_in_front else None

    def _ricochet(self, projectile: Bullet, impact: Vec2) -> None:
        """Bounce a projectile off of the shield."""
        vel = projectile.vel_relative_to(self)
        new_vel = vel.reflect(unit(impact)).rotate(random.uniform(-30, 30)) * 0.5
        projectile._add_vel(new_vel - vel)  # noqa: SLF001
        projectile._shift(impact - projectile.pos_relative_to(self))  # noqa: SLF001
        projectile.relative_vel = new_vel
        projectile.already_hit.add(id(self))
        projectile.lifetime = min(projectile.lifetime, self.RICOCHET_LIFETIME)
        projectile.DAMAGE /= 2
        self.shield_flash = 0.15
        self._sparks.append(impact)

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a stocky ship behind a curved shield, with an exposed reactor in the back."""
        base = self.base_color(color)
        dark = base.lerp(BLACK, 0.5)
        self.draw_flame(camera, back=-1.1, width=0.4, length=0.6)
        self.draw_shape(camera, dark, [(0.6, -1.3), (-0.8, -1.3), (-0.8, 1.3), (0.6, 1.3)])
        camera.draw_circle(base, self, self.radius)
        self.draw_shape(camera, Color(255, 150, 60), [(-0.4, -0.4), (-1.1, -0.4), (-1.1, 0.4), (-0.4, 0.4)])
        if self.overload_timer > 0 and random.random() > 0.15:  # noqa: PLR2004
            return
        outer, inner = self.SHIELD_RADIUS, self.SHIELD_RADIUS - 0.22
        angles = [math.radians(self.SHIELD_HALF_ANGLE * i / 5) for i in range(-5, 6)]
        arc = [(math.cos(angle) * outer, math.sin(angle) * outer) for angle in angles]
        arc += [(math.cos(angle) * inner, math.sin(angle) * inner) for angle in reversed(angles)]
        self.draw_shape(camera, WHITE if self.shield_flash > 0 else self.SHIELD_COLOR, arc)


class BulwarkShot(Bullet):
    """A bullet fired by a bulwark's shotgun."""

    DAMAGE = 9
    LIFETIME = 1.6


class BulwarkAI(SpecialAI):
    """Walks towards its target, always facing it."""

    ship: Bulwark
    PREFERRED_DISTANCE = 320.0

    def act(self, dt: float) -> None:  # noqa: ARG002
        """Advance, but slow down in time using only the strafing thrusters, to keep facing the target."""
        if not self.can_see_target:
            return
        towards = unit(self.delta_target)
        remaining = self.distance - self.PREFERRED_DISTANCE
        speed = min(700.0, math.sqrt(1.5 * self.ship.STRAFE_ACCELERATION * remaining)) if remaining > 0 else -60.0
        is_far = self.distance > 1000  # noqa: PLR2004
        self.move(towards * speed, self.ship.target, burn=BURN_THRESHOLD if is_far else 500)
        self.ship.shooting = self.distance < self.ship.RANGE and self.ship.forward.dot(towards) > 0.94  # noqa: PLR2004


# ---------------------------------------------------------------------------------------------------------------------
# Phantom


class PhantomBolt(Bullet):
    """A bullet fired by a phantom."""

    DAMAGE = 9
    LIFETIME = 1.5


class PhantomState(Enum):
    """What a phantom is doing."""

    STALKING = auto()
    """Cloaked, sneaking up on its target."""
    REVEALING = auto()
    """Uncloaking, but not shooting yet."""
    ATTACKING = auto()
    EXPOSED = auto()
    """Was hit, and has to flee before it can cloak again."""


class Phantom(SpecialEnemy):
    """Sneaks up invisibly, ambushes its target from behind, and vanishes again."""

    NAME = "Phantom"
    HINT = "Watch out for shimmering behind you. Any hit breaks its cloak."
    SCORE_VALUE = 250
    MAX_HEALTH = 70
    SIZE = 10.0
    _SHIP_COLOR = Color(235, 130, 220)
    THRUST = Ship.thrust_for(SIZE, 390)
    ROTATION_THRUST = Ship.rotation_thrust_for(SIZE, 800)
    STRAFE_ACCELERATION = 200.0

    AMBUSH_DISTANCE = 450.0
    REVEAL_TIME = 0.7
    ATTACK_TIME = 1.5
    EXPOSED_TIME = 2.5
    RELOAD_TIME = 0.13
    BOLT_SPEED = 1700.0

    def __init__(self, relative_to: PosVel, config: EnemyConfig) -> None:
        """Create a new, cloaked phantom."""
        super().__init__(relative_to, config)
        self.state = PhantomState.STALKING
        self.state_timer: float = 2.0
        self.targetable = False
        self.projectile_color = Color(120, 255, 200)
        self.visibility: float = 0.0

    def new_ai(self) -> EnemyAI:
        """Create a sneaky AI."""
        return PhantomAI(self)

    def switch(self, state: PhantomState, seconds: float) -> None:
        """Enter a state. The phantom can only be seen by AIs if it isn't cloaked."""
        self.state = state
        self.state_timer = seconds
        self.targetable = state != PhantomState.STALKING

    def suffer_damage(self, damage: float, attacker: Ship | None = None) -> None:
        """Lose health, and the cloak."""
        super().suffer_damage(damage, attacker)
        if damage > 0 and self.state in (PhantomState.STALKING, PhantomState.EXPOSED):
            self.switch(PhantomState.EXPOSED, self.EXPOSED_TIME)

    def step(self, dt: float) -> None:
        """Step, and fade in or out."""
        super().step(dt)
        if self.state == PhantomState.STALKING:
            self.visibility = max(0.0, self.visibility - dt / 0.8)
        else:
            self.visibility = min(1.0, self.visibility + dt / self.REVEAL_TIME)

    def handle_shooting(self, dt: float) -> None:
        """Shoot forwards."""
        self.gun_cooldown_timer = max(0, self.gun_cooldown_timer - dt)
        if self.shooting and self.gun_cooldown_timer <= 0:
            self.gun_cooldown_timer = self.RELOAD_TIME
            self.shoot(self.forward.rotate(random.gauss(0, 1.5)), self.BOLT_SPEED, PhantomBolt)

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a crescent-shaped ship, or a faint shimmer if it's cloaked."""
        # Wavers between nearly invisible and faintly visible
        shimmer = 0.13 + 0.09 * math.sin(self.age * 5) + (0.15 if random.random() < 0.02 else 0)  # noqa: PLR2004
        strength = max(shimmer, self.visibility)
        base = BLACK.lerp(self.base_color(color), strength)
        dark = base.lerp(BLACK, 0.5)
        if self.visibility > 0.5:  # noqa: PLR2004
            self.draw_flame(camera, back=-0.6, width=0.3)
        self.draw_shape(camera, dark, [(1.9, -1.3), (0.3, -1.6), (-1.3, -0.5), (0.2, -0.6)])
        self.draw_shape(camera, dark, [(1.9, 1.3), (0.3, 1.6), (-1.3, 0.5), (0.2, 0.6)])
        self.draw_shape(camera, base, [(0.9, 0), (0.4, 0.9), (-0.7, 0.7), (-1.2, 0), (-0.7, -0.7), (0.4, -0.9)])
        if self.state == PhantomState.REVEALING:
            progress = 1 - max(0.0, self.state_timer) / self.REVEAL_TIME
            camera.draw_ring(self.projectile_color, self, self.radius * (6 - 4.5 * progress))
        if self.visibility > 0:
            camera.draw_circle(BLACK.lerp(self.projectile_color, self.visibility), self, self.radius * 0.35)


class PhantomAI(SpecialAI):
    """Attacks from behind, then runs."""

    ship: Phantom

    def act(self, dt: float) -> None:
        """Sneak, reveal, attack, and flee."""
        ship = self.ship
        ship.state_timer -= dt
        is_over = ship.state_timer <= 0
        if not self.can_see_target:
            return
        behind = -unit(ship.target.forward) * ship.AMBUSH_DISTANCE

        if ship.state == PhantomState.STALKING:
            self.go_to(self._way_behind_target(behind), ship.target, 900, burn=120)
            is_close = self.distance < ship.AMBUSH_DISTANCE * 1.5
            is_behind = ship.target.forward.dot(unit(self.delta_target)) > 0.6  # noqa: PLR2004
            if is_over and is_close and is_behind:
                ship.switch(PhantomState.REVEALING, ship.REVEAL_TIME)
        elif ship.state == PhantomState.EXPOSED:
            away = -unit(self.delta_target)
            self.move(away.rotate(35 * math.sin(ship.age * 4)) * 700, ship.target, burn=100)
            if is_over:
                ship.switch(PhantomState.STALKING, 1.5)
        else:
            self.go_to(behind, ship.target, 300, burn=10000)
            self.desired_direction = lead(self.delta_target, self.delta_target_vel, ship.BOLT_SPEED)
            ship.shooting = ship.state == PhantomState.ATTACKING
            if is_over and ship.state == PhantomState.REVEALING:
                ship.switch(PhantomState.ATTACKING, ship.ATTACK_TIME)
            elif is_over:
                ship.switch(PhantomState.STALKING, random.uniform(3, 5))

    def _way_behind_target(self, behind: Vec2) -> Vec2:
        """Return where to go to get to `behind` without crossing the target's line of fire."""
        position = -self.delta_target
        forward = unit(self.ship.target.forward)
        if position.dot(forward) < 0:
            return behind
        side = Vec2(-forward.y, forward.x)
        return side * math.copysign(self.ship.AMBUSH_DISTANCE * 1.6, position.dot(side))


# ---------------------------------------------------------------------------------------------------------------------
# Splitter


class Splitter(SpecialEnemy):
    """A crystal ship that breaks into smaller ships."""

    NAME = "Splitter"
    HINT = "It breaks into smaller ships. Take care of them one by one."
    SCORE_VALUE = 120
    MAX_HEALTH = 100
    SIZE = 21.0
    _SHIP_COLOR = Color(40, 225, 160)
    THRUST = Ship.thrust_for(SIZE, 210)
    ROTATION_THRUST = Ship.rotation_thrust_for(SIZE, 400)
    STRAFE_ACCELERATION = 80.0

    SPLITS_INTO: type[Splitter] | None = None  # Set below
    NUM_PARTS = 3
    PART_SPEED = 190.0
    RELOAD_TIME = 1.7
    SHOTS = 3
    PREFERRED_DISTANCE = 650.0

    def __init__(self, relative_to: PosVel, config: EnemyConfig) -> None:
        """Create a new splitter."""
        super().__init__(relative_to, config)
        self.gun_cooldown_timer = random.uniform(0.7, 1.3) * self.RELOAD_TIME
        self.projectile_color = Color(255, 110, 200)

    def new_ai(self) -> EnemyAI:
        """Create an AI that circles its target."""
        return SplitterAI(self)

    def handle_shooting(self, dt: float) -> None:
        """Fire crystal shards."""
        self.gun_cooldown_timer = max(0, self.gun_cooldown_timer - dt)
        if self.shooting and self.gun_cooldown_timer <= 0:
            self.gun_cooldown_timer = self.RELOAD_TIME * random.uniform(0.8, 1.2)
            aim = lead(self.target.pos_relative_to(self), self.target.vel_relative_to(self), CrystalShard.SPEED)
            for i in range(self.SHOTS):
                self.shoot(aim.rotate(12 * (i - (self.SHOTS - 1) / 2)), CrystalShard.SPEED, CrystalShard)

    def on_destroyed(self, universe: Universe) -> None:
        """Break apart."""
        if self.SPLITS_INTO is None:
            return
        start = random.uniform(0, 360)
        for i in range(self.NUM_PARTS):
            direction = Vec2(1, 0).rotate(start + 360 * i / self.NUM_PARTS)
            config = EnemyConfig(
                relative_pos=direction * self.radius,
                relative_vel=direction * self.PART_SPEED,
                target_ship=self.target,
            )
            part = universe.add_enemy(config, self.SPLITS_INTO, relative_to=self)
            part.angle = start + 360 * i / self.NUM_PARTS

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a crystal, with one facet per part it will break into."""
        base = self.base_color(color)
        self.draw_flame(camera, width=0.4, length=0.6)
        rim = [(1.25, 0), (0.6, 0.95), (-0.6, 0.95), (-1.1, 0), (-0.6, -0.95), (0.6, -0.95)]
        if self.SPLITS_INTO is None:
            self.draw_shape(camera, base, [(1.5, 0), (0, 0.95), (-1.1, 0), (0, -0.95)])
            self.draw_shape(camera, base.lerp(BLACK, 0.45), [(1.5, 0), (0, 0.95), (-1.1, 0)])
            return
        for i, darkness in enumerate((0.0, 0.5, 0.25)):
            facet = [(0.0, 0.0), rim[2 * i], rim[2 * i + 1], rim[(2 * i + 2) % 6]]
            self.draw_shape(camera, base.lerp(BLACK, darkness), facet)
        for x, y in (rim[0], rim[2], rim[4]):
            right = Vec2(-self.forward.y, self.forward.x)
            edge = Pos(self, (self.forward * x + right * y) * self.radius)
            camera.draw_hairline(WHITE, self, edge)


class CrystalShard(Bullet):
    """A bullet fired by splitters."""

    DAMAGE = 9
    LIFETIME = 1.8
    SPEED = 950.0


class SplitterMedium(Splitter):
    """A third of a splitter."""

    NAME = "Splinter"
    SCORE_VALUE = 50
    MAX_HEALTH = 36
    SIZE = 13.0
    THRUST = Ship.thrust_for(SIZE, 280)
    ROTATION_THRUST = Ship.rotation_thrust_for(SIZE, 600)
    STRAFE_ACCELERATION = 100.0
    NUM_PARTS = 2
    RELOAD_TIME = 1.9
    SHOTS = 1
    PREFERRED_DISTANCE = 480.0


class SplitterSmall(Splitter):
    """The smallest part of a splitter."""

    NAME = "Shard"
    SCORE_VALUE = 25
    MAX_HEALTH = 14
    SIZE = 7.5
    THRUST = Ship.thrust_for(SIZE, 360)
    ROTATION_THRUST = Ship.rotation_thrust_for(SIZE, 1000)
    STRAFE_ACCELERATION = 120.0
    RELOAD_TIME = 2.1
    SHOTS = 1
    PREFERRED_DISTANCE = 330.0


Splitter.SPLITS_INTO = SplitterMedium
SplitterMedium.SPLITS_INTO = SplitterSmall
SplitterSmall.SPLITS_INTO = None


class SplitterAI(SpecialAI):
    """Circles around its target."""

    ship: Splitter

    def __init__(self, ship: Splitter) -> None:
        """Create a new AI."""
        super().__init__(ship)
        self.side: int = random.choice((-1, 1))

    def act(self, dt: float) -> None:  # noqa: ARG002
        """Approach, circle, and shoot."""
        if not self.can_see_target:
            return
        preferred = self.ship.PREFERRED_DISTANCE
        towards = unit(self.delta_target)
        around = Vec2(-towards.y, towards.x) * self.side
        vel = around * 170 + towards * max(-250.0, min(800.0, (self.distance - preferred) * 0.8))
        self.move(vel, self.ship.target, burn=120)
        self.ship.shooting = self.distance < preferred * 2


# ---------------------------------------------------------------------------------------------------------------------
# Carrier


class Carrier(SpecialEnemy):
    """A big, slow ship that builds drones until it's destroyed. Its drones can't survive without it."""

    NAME = "Carrier"
    HINT = "It never stops building drones. Destroy it, and they all break down."
    SCORE_VALUE = 500
    MAX_HEALTH = 380
    SIZE = 42.0
    _SHIP_COLOR = Color(150, 150, 175)
    THRUST = Ship.thrust_for(SIZE, 130)
    ROTATION_THRUST = Ship.rotation_thrust_for(SIZE, 60)
    STRAFE_ACCELERATION = 50.0

    MAX_DRONES = 9
    DRONES_PER_LAUNCH = 3
    LAUNCH_INTERVAL = 6.0
    DOOR_TIME = 1.0
    """How long the hangars glow before a launch."""
    RANGE = 3500.0

    def __init__(self, relative_to: PosVel, config: EnemyConfig) -> None:
        """Create a new carrier."""
        super().__init__(relative_to, config)
        self.drones: list[SwarmDrone] = []
        self.launch_timer: float = 2.0

    def new_ai(self) -> EnemyAI:
        """Create an AI that stays away from its target."""
        return CarrierAI(self)

    def handle_shooting(self, dt: float) -> None:
        """Do nothing, drones do the shooting."""

    def on_step(self, universe: Universe, dt: float) -> None:
        """Launch drones."""
        self.drones[:] = [drone for drone in self.drones if drone.health > 0]
        if not self.shooting or len(self.drones) >= self.MAX_DRONES:
            self.launch_timer = max(self.launch_timer, self.DOOR_TIME)
            return
        self.launch_timer -= dt
        if self.launch_timer > 0:
            return
        self.launch_timer = self.LAUNCH_INTERVAL
        right = Vec2(-self.forward.y, self.forward.x)
        for i in range(min(self.DRONES_PER_LAUNCH, self.MAX_DRONES - len(self.drones))):
            side = right if i % 2 else -right
            pos = side * (self.radius + 15) + self.forward * (i - 1) * 25
            _spawn_drone(universe, self, pos, side * 170, self.target, self.drones)

    def on_destroyed(self, universe: Universe) -> None:
        """Explode, and take all drones down."""
        universe.explode(self, 350, 0, color=Color("orange"))
        for drone in self.drones:
            drone.burnout_timer = random.uniform(0.3, 1.8)
            drone.burnout_cause = self.last_attacker

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a long ship with hangars on both sides."""
        base = self.base_color(color)
        dark = base.lerp(BLACK, 0.5)
        self.draw_flame(camera, back=-1.3, width=0.5, length=0.5)
        self.draw_shape(
            camera, dark, [(0.7, -1.05), (0.7, 1.05), (-0.9, 1.25), (-1.3, 0.5), (-1.3, -0.5), (-0.9, -1.25)]
        )
        self.draw_shape(camera, base, [(1.5, -0.2), (1.5, 0.2), (0.7, 0.6), (-1.1, 0.7), (-1.1, -0.7), (0.7, -0.6)])
        glow = max(0.0, 1 - self.launch_timer / self.DOOR_TIME) if self.shooting else 0.0
        door = Color(60, 45, 20).lerp(Color(255, 220, 100), glow)
        for x in (-0.65, -0.1, 0.45):
            for y in (-0.85, 0.85):
                low, high = y - 0.13, y + 0.13
                self.draw_shape(camera, door, [(x - 0.2, low), (x + 0.2, low), (x + 0.2, high), (x - 0.2, high)])
        self.draw_shape(camera, dark, [(0.2, -0.25), (0.2, 0.25), (-0.5, 0.25), (-0.5, -0.25)])


class CarrierAI(SpecialAI):
    """Stays far away, and lets its drones fight."""

    ship: Carrier

    def act(self, dt: float) -> None:  # noqa: ARG002
        """Keep a distance."""
        if not self.can_see_target:
            return
        towards = unit(self.delta_target)
        self.desired_direction = Vec2(-towards.y, towards.x)  # Show the broadside
        self.move(towards * max(-150.0, min(600.0, (self.distance - 1500) * 0.4)), self.ship.target, burn=180)
        self.ship.shooting = self.distance < self.ship.RANGE


# ---------------------------------------------------------------------------------------------------------------------
# Mender


class Mender(SpecialEnemy):
    """Hides behind its friends and repairs them."""

    NAME = "Mender"
    HINT = "It repairs the others. Destroy it first!"
    SCORE_VALUE = 220
    MAX_HEALTH = 60
    SIZE = 11.0
    _SHIP_COLOR = Color(235, 255, 240)
    THRUST = Ship.thrust_for(SIZE, 320)
    ROTATION_THRUST = Ship.rotation_thrust_for(SIZE, 700)
    STRAFE_ACCELERATION = 220.0

    BEAM_RANGE = 650.0
    BEAM_COLOR = Color(70, 255, 110)
    REPAIR_RATE = 16.0
    SEARCH_INTERVAL = 0.5
    RELOAD_TIME = 0.9
    PELLET_SPEED = 1300.0

    def __init__(self, relative_to: PosVel, config: EnemyConfig) -> None:
        """Create a new mender."""
        super().__init__(relative_to, config)
        self.patient: Ship | None = None
        """The ally to follow, and to repair if it's damaged."""
        self.is_repairing = False
        self._search_timer: float = 0.0
        self.projectile_color = self.BEAM_COLOR

    def new_ai(self) -> EnemyAI:
        """Create a supportive AI."""
        return MenderAI(self)

    def handle_shooting(self, dt: float) -> None:
        """Shoot weak pellets in self-defense."""
        self.gun_cooldown_timer = max(0, self.gun_cooldown_timer - dt)
        if self.shooting and self.gun_cooldown_timer <= 0:
            self.gun_cooldown_timer = self.RELOAD_TIME
            aim = lead(self.target.pos_relative_to(self), self.target.vel_relative_to(self), self.PELLET_SPEED)
            self.shoot(aim.rotate(random.gauss(0, 2)), self.PELLET_SPEED, Pellet)

    def on_step(self, universe: Universe, dt: float) -> None:
        """Repair the patient."""
        self._search_timer -= dt
        if self._search_timer <= 0 or (self.patient is not None and self.patient.health <= 0):
            self._search_timer = self.SEARCH_INTERVAL
            self.patient = self._find_patient(universe.ships)
        patient = self.patient
        self.is_repairing = (
            patient is not None
            and 0 < patient.health < patient.MAX_HEALTH
            and self.distance_to(patient) < self.BEAM_RANGE + patient.radius
        )
        if patient is not None and self.is_repairing:
            patient.health = min(patient.MAX_HEALTH, patient.health + self.REPAIR_RATE * dt)
            patient.max_repair_health = max(patient.max_repair_health, patient.health)

    def _find_patient(self, ships: list[Ship]) -> Ship | None:
        """Choose the ally that needs help the most. Menders can't help each other, that would take forever."""
        allies = [
            ship
            for ship in ships
            if ship.faction == self.faction and ship.health > 0 and not isinstance(ship, Mender | Kamikaze)
        ]
        if not allies:
            return None

        def priority(ship: Ship) -> float:
            # Prefers close allies, and prefers valuable ones over drones
            damage = max(0.0, 1 - ship.health / ship.MAX_HEALTH)
            return damage * 2 + min(1.0, ship.MAX_HEALTH / 200) - self.distance_to(ship) / 2000

        return max(allies, key=priority)

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a round ship with a green cross, and its beam."""
        base = self.base_color(color)
        if self.is_repairing and self.patient is not None:
            delta = self.patient.pos_relative_to(self)
            side = unit(Vec2(-delta.y, delta.x)) * (2.5 + 1.5 * math.sin(self.age * 25))
            points = [Pos(self, side), Pos(self.patient, side), Pos(self.patient, -side), Pos(self, -side)]
            camera.draw_polygon(self.BEAM_COLOR.lerp(BLACK, 0.45), points)
            camera.draw_hairline(self.BEAM_COLOR, self, self.patient)
            camera.draw_ring(self.BEAM_COLOR, self.patient, self.patient.radius * (1.5 + self.age * 2 % 1))
        self.draw_flame(camera)
        for side_y in (-1, 1):
            self.draw_shape(
                camera,
                base.lerp(BLACK, 0.5),
                [(0.5, 0.8 * side_y), (0.3, 1.7 * side_y), (-0.9, 1.7 * side_y), (-0.5, 0.8 * side_y)],
            )
        camera.draw_circle(base, self, self.radius)
        cross = self.BEAM_COLOR.lerp(BLACK, 0.3)
        self.draw_shape(camera, cross, [(0.7, -0.22), (0.7, 0.22), (-0.7, 0.22), (-0.7, -0.22)])
        self.draw_shape(camera, cross, [(0.22, -0.7), (0.22, 0.7), (-0.22, 0.7), (-0.22, -0.7)])


class MenderAI(SpecialAI):
    """Follows its patient, keeping it between itself and the enemy. Fights only if it's alone."""

    ship: Mender

    def act(self, dt: float) -> None:  # noqa: ARG002
        """Hide behind the patient."""
        ship = self.ship
        patient = ship.patient
        if patient is not None and patient.health > 0:
            shelter = unit(patient.pos_relative_to(ship.target)) * (patient.radius + 170)
            self.go_to(shelter, patient, 800, burn=150)
        elif self.can_see_target:
            towards = unit(self.delta_target)
            around = Vec2(-towards.y, towards.x) * 200
            vel = around + towards * max(-400.0, min(700.0, self.distance - 800))
            self.move(vel, ship.target, burn=150)
        ship.shooting = self.can_see_target and self.distance < 1000  # noqa: PLR2004


ENEMY_THREAT: dict[type[BulletEnemy], int] = {
    BulletEnemy: 2,
    RocketEnemy: 3,
    MissileEnemy: 4,
    Kamikaze: 1,
    SwarmDrone: 3,  # An entire pack
    Mender: 2,
    Minelayer: 3,
    Sniper: 3,
    Bulwark: 4,
    Phantom: 4,
    Splitter: 4,
    Carrier: 8,
}
"""All regular enemies, and how dangerous they are. Directors spend a budget on this.

Every type can simply be created using `universe.add_enemy`: Drones bring their own pack, and carriers build theirs.
"""
