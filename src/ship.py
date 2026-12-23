"""Spaceships, shooting through space."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import pygame
from pygame import Color
from pygame.math import Vector2 as Vec2

from autopilot import BasicAI, match_velocity_acceleration, rendezvous_acceleration, steer
from crew import EVA_REPAIR_RATE, INTERNAL_REPAIR_RATE, CrewMember, CrewState, CrewSystem
from physics import (
    APPROACH_SPEED,
    SMALL_ANGULAR_VEL,
    Disk,
    Mover,
    Pos,
    PosVel,
    RotationState,
    ThrustState,
)
from projectiles import Bullet, Flare, Missile, Rocket
from weapons import FireControl, Turret

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from camera import Camera

GRAY = Color("gray")
THRUST_COLOR = Color(255, 150, 50)
THRUST_CORE_COLOR = Color(255, 240, 200)
RCS_COLOR = Color(190, 220, 255)
BULLET_ENEMY_COLOR = Color(225, 75, 70)
ROCKET_ENEMY_COLOR = Color(235, 135, 50)
MISSILE_ENEMY_COLOR = Color(205, 85, 205)
PLAYER_COLOR = Color(215, 230, 245)
PLAYER_TWO_COLOR = Color(255, 190, 120)
PLAYER_BULLET_COLOR = Color(120, 225, 255)
ENEMY_BULLET_COLOR = Color(255, 110, 80)
COCKPIT_COLOR = Color(120, 210, 255)

# Make sure these are all positive and finite
BULLET_RATE_OF_FIRE = 0.08
TURRET_RATE_OF_FIRE = 0.14  # Auto turrets fire a bit slower than a manual gun, but they hit
ENEMY_TURRET_RATE_OF_FIRE = 0.6
ENEMY_GUN_RATE_OF_FIRE = 0.6  # Enemy pilots aim well, so they shoot as rarely as their turrets do
ROCKET_RATE_OF_FIRE = 0.6
MISSILE_RATE_OF_FIRE = 3.5
FLARE_RATE_OF_FIRE = 4.0

TURRET_SPREAD = 0.45  # Degrees of random dispersion for auto turrets. Range matters!
ENEMY_TURRET_SPREAD = 0.9

FLARE_MEAN_RELEASE_SPEED = 140
FLARE_SD_RELEASE_SPEED = 35.0
BULLET_RELEASE_SPEED = 2500.0
ROCKET_RELEASE_SPEED = 800.0

NUM_FLARES = 40
SD_FLARE_ANGLE = 30

HEALTH = 100
DAMAGE_INDICATOR_TIME = 1
REPAIR_DELAY = 1.0  # Seconds without engine burn or damage before repairs start
GUNBARREL_LENGTH = 2.3  # relative to radius
GUNBARREL_WIDTH = 0.22  # relative to radius
ROT_STATE_DELTA = 1.0
MIN_SHIP_PX = 7  # Ships are drawn at least this big (radius, pixels), so you can see them when zoomed out
AUTO_TARGET_RANGE = 6000.0  # Player turrets engage the nearest hostile within this range

BOOST_DELTA_V = 300.0
BOOST_COOLDOWN = 5.0
EVA_HIT_DEATH_CHANCE = 0.3  # Chance that a crew member on the hull dies when the ship is hit

ENEMY_FIRE_RANGE_SQUARED = 4000.0**2
ENEMY_ACTION_TIMER = 1.0
ENEMY_FUEL = 40_000.0
ENEMY_STANDOFF = 1800.0
APPROACH_LOWER = 50
APPROACH_UPPER = 90


def generate_complementary_color(base_color: Color) -> Color:
    """Generate a complementary bullet color based on a color.

    >>> generate_complementary_color(Color("red"))  # should return cyan
    Color(0, 255, 255, 255)
    >>> generate_complementary_color(Color("white"))  # should return white
    Color(255, 255, 255, 255)
    >>> generate_complementary_color(Color(0, 128, 0))  # dark green, should return violet
    Color(166, 0, 166, 255)
    """
    h, s, v, a = base_color.hsva

    new_h = (h + 180.0) % 360.0  # Shift hue by 180° for complementary color
    new_s = min(100.0, s * 1.2)  # Slightly more saturated
    new_v = min(100.0, v * 1.3)  # Slightly brighter

    complementary_color = Color(0, 0, 0, 0)
    complementary_color.hsva = (new_h, new_s, new_v, a)
    return complementary_color


@dataclass(kw_only=True)
class ShipConfig:
    """Configuration for a spaceship.

    Attributes:
        relative_pos (Vec2): Relative position of the spaceship
        relative_vel (Vec2): Relative velocity of the spaceship
        size (float): Size of the ship
        fire_control (FireControl): Fixed forward gun (MANUAL) or auto-aiming turret (AUTO)
        crew (int): Number of crew members
        color (Color | None): Overrides the class' hull color

    """

    relative_pos: Vec2
    relative_vel: Vec2 = field(default_factory=lambda: Vec2(0, 0))
    size: float = 10.0
    fire_control: FireControl = FireControl.MANUAL
    crew: int = 3
    color: Color | None = None


class Ship(Mover):
    """A basic spaceship."""

    # Class configuration
    _SHIP_COLOR = BULLET_ENEMY_COLOR
    _PROJECTILE_COLOR: Color | None = ENEMY_BULLET_COLOR
    _SHIP_GUN_COOLDOWN = ENEMY_GUN_RATE_OF_FIRE
    _SHIP_GUN_SPREAD = ENEMY_TURRET_SPREAD
    _TURRET_COOLDOWN = ENEMY_TURRET_RATE_OF_FIRE
    _TURRET_SPREAD = ENEMY_TURRET_SPREAD
    _SHIP_PROJECTILE_SPEED = BULLET_RELEASE_SPEED
    _NEEDS_FIRING_SOLUTION = True  # Homing weapons can be fired without a perfect solution
    THRUST = 1050000
    ROTATION_THRUST = 132000000

    def __init__(self, relative_to: PosVel, config: ShipConfig) -> None:
        """Create a new spaceship."""
        super().__init__(
            relative_to, config.relative_pos, config.relative_vel, config.size, config.color or self._SHIP_COLOR
        )

        self.projectile_color: Color = (
            Color(self._PROJECTILE_COLOR) if self._PROJECTILE_COLOR else generate_complementary_color(self.color)
        )

        self.projectiles: list[Bullet] = []
        self.max_health: float = HEALTH
        self.health: float = HEALTH
        self.max_repair_health: float = HEALTH  # "Structural integrity": internal repairs can't go above this
        self.invincible: bool = False

        self.damage_indicator_timer: float = 0
        self.gun_cooldown_timer: float = 0
        self.flare_cooldown_timer: float = 0
        self.boost_cooldown_timer: float = 0
        self.repair_eligibility_timer: float = 0
        self.repair_rate: float = 0.0  # Hull repaired per second during the last step, for the HUD

        self.releasing_flares: bool = False
        self.shooting: bool = False
        self.boost: bool = False

        self.fire_control: FireControl = config.fire_control
        self.turret = Turret()
        self.gun_target: PosVel | None = None

        self.crew = CrewSystem(config.crew)
        self.thrown_crew: list[CrewMember] = []  # Collected by the universe, which turns them into FloatingCrew
        self.jolted: bool = False  # Set by collisions; throws crew off the hull
        self.last_hit_by: PosVel | None = None  # Who fired the last bullet that hit us (for kill bounties)

        # Rigid attachment to another object (docked at a station, refuelled by a tug, towed, ...)
        self.docked_to: PosVel | None = None
        self.dock_offset = Vec2(0, 0)

        self._flame_phase = random.random() * 10

    @property
    def alive(self) -> bool:
        """Whether the ship hasn't been destroyed."""
        return self.health > 0

    def new_bullet(self, pos: Vec2, vel: Vec2) -> Bullet:
        """Create a new bullet at `pos` with velocity `vel`, relative to self."""
        return Bullet(self, pos, vel, self.projectile_color)

    def new_flare(self, pos: Vec2, vel: Vec2) -> Flare:
        """Create a new Flare at `pos` with velocity `vel`, relative to self."""
        return Flare(self, pos, vel)

    def _gun(self) -> tuple[Vec2, float, float, float]:
        """Return (direction, muzzle distance, cooldown, spread) of the active gun."""
        if self.fire_control == FireControl.AUTO:
            return self.turret.direction(), self.radius * 1.3, self._TURRET_COOLDOWN, self._TURRET_SPREAD
        return self.forward, self.radius * GUNBARREL_LENGTH, self._SHIP_GUN_COOLDOWN, self._SHIP_GUN_SPREAD

    def handle_shooting(self, dt: float, trigger: bool | None = None) -> None:
        """Handle bullet-shooting. `trigger` defaults to `self.shooting`."""
        if trigger is None:
            trigger = self.shooting
        if not trigger:
            # The ship doesn't want to shoot at the moment,
            # so just decrease the cooldown if it's > 0.
            # If it's <= 0, don't decrease the cooldown further.
            if self.gun_cooldown_timer > 0:
                self.gun_cooldown_timer = max(0, self.gun_cooldown_timer - dt)
            return

        # The ship wants to shoot.
        self.gun_cooldown_timer -= dt
        direction, gunbarrel_distance, cooldown, spread = self._gun()

        # To handle multiple shots per frame:
        while self.gun_cooldown_timer < 0:
            shot_direction = direction.rotate(random.gauss(0, spread)) if spread > 0 else direction
            bullet_base_vel = shot_direction * self._SHIP_PROJECTILE_SPEED

            # When multiple shots are fired per frame,
            # but we spawn them all at the end of the gunbarrel,
            # they'd all spawn on top of each other, see issue #47.
            # To mitigate this, we offset the spawn-position
            # by the (time since the shot was fired) * bullet_vel.
            # The time since the shot was fired is simply the
            # negative of the current gun_cooldown.
            bullet_pos = shot_direction * gunbarrel_distance - self.gun_cooldown_timer * bullet_base_vel

            bullet_vel = bullet_base_vel
            if self.fire_control == FireControl.MANUAL:
                # The gun barrel moves with the rotating hull: add the tangential velocity omega x r.
                # The angular velocity in the physics system is in degrees/second.
                angular_vel_radians = math.radians(self.angular_velocity)
                perpendicular_direction = Vec2(-self.forward.y, self.forward.x)
                bullet_vel = bullet_base_vel + perpendicular_direction * angular_vel_radians * gunbarrel_distance

            self.projectiles.append(self.new_bullet(bullet_pos, bullet_vel))
            self.gun_cooldown_timer += cooldown

    def handle_flares(self, dt: float) -> None:
        """Handle flare-releasing."""
        if self.flare_cooldown_timer > 0:
            self.flare_cooldown_timer -= dt
            return

        if self.releasing_flares:
            # Convert angular velocity to radians for physics calculations
            angular_vel_radians = math.radians(self.angular_velocity)

            # Calculate flare position relative to ship
            flare_exit_point_distance = self.radius * 1.2
            flare_exit_point = -self.forward * flare_exit_point_distance

            # Calculate tangential velocity component from ship's rotation
            perpendicular_direction = Vec2(-flare_exit_point.y, flare_exit_point.x)
            tangential_vel = perpendicular_direction * angular_vel_radians * flare_exit_point_distance

            for _ in range(NUM_FLARES):
                random_rotation = random.normalvariate(0, SD_FLARE_ANGLE)
                flare_direction = self.forward.rotate(random_rotation)

                # Calculate base velocity (opposite to flare direction)
                base_vel = -flare_direction * random.normalvariate(FLARE_MEAN_RELEASE_SPEED, FLARE_SD_RELEASE_SPEED)

                # Combine velocities for realistic momentum transfer
                flare_vel = base_vel + tangential_vel
                self.projectiles.append(self.new_flare(flare_exit_point, flare_vel))
            self.flare_cooldown_timer = FLARE_RATE_OF_FIRE

    def handle_boost(self, dt: float) -> None:
        """Instantly change velocity by BOOST_DELTA_V along the ship's axis. Great for dodging, brutal for EVA crew."""
        if self.boost_cooldown_timer > 0:
            self.boost_cooldown_timer -= dt
            return
        if self.boost and self.fuel >= BOOST_DELTA_V:
            self._add_vel(self.forward * BOOST_DELTA_V)
            self.fuel -= BOOST_DELTA_V
            self.engine_acceleration = max(self.engine_acceleration, BOOST_DELTA_V / dt)
            self.boost_cooldown_timer = BOOST_COOLDOWN

    def suffer_damage(self, damage: float, *, shrapnel: bool = True) -> list[CrewMember]:
        """Deal damage to the ship and activate its damage-indicator.

        Does nothing if damage is <= 0. Returns the crew members on the hull that were killed.
        """
        if damage <= 0 or self.invincible or not self.alive:
            return []
        self.health -= damage
        self.damage_indicator_timer = DAMAGE_INDICATOR_TIME

        # Sometimes degrade the ship's maximum repairable health.
        p = 1 - math.exp(-0.0026 * damage**2)
        # sigmoid like function with p(0) = 0, p(inf) = 1
        if random.random() < p:
            self.max_repair_health -= damage * random.random()
        return self.crew.kill_random_outside(EVA_HIT_DEATH_CHANCE) if shrapnel else []

    def repair(self, dt: float) -> None:
        """Let the crew repair the ship. Only possible while the main engine is off and nobody is shooting at us.

        Crew inside patch the hull up to `max_repair_health`. Crew outside (EVA) are faster and also
        restore structural integrity (`max_repair_health`).
        """
        self.repair_rate = 0.0
        if self.engine_acceleration > 0 or self.damage_indicator_timer > 0 or not self.alive:
            self.repair_eligibility_timer = 0
            return
        self.repair_eligibility_timer += dt
        if self.repair_eligibility_timer < REPAIR_DELAY:
            return

        outside = self.crew.outside
        self.max_repair_health = min(self.max_health, self.max_repair_health + outside * EVA_REPAIR_RATE * dt)
        rate = self.crew.inside * INTERNAL_REPAIR_RATE + outside * EVA_REPAIR_RATE
        before = self.health
        self.health = min(self.max_repair_health, self.health + rate * dt)
        self.repair_rate = (self.health - before) / dt if dt > 0 else 0.0

    def can_fire_turret(self) -> bool:
        """Whether someone is inside to man the turret."""
        return self.crew.inside > 0

    def step(self, dt: float) -> None:
        """Step physics, control, crew and `self`'s bullets."""
        self.damage_indicator_timer = max(0, self.damage_indicator_timer - dt)

        super().step(dt)

        for projectile in self.projectiles:
            projectile.step(dt)

        trigger = self.shooting
        if self.fire_control == FireControl.AUTO:
            self.turret.track(self, self.gun_target, self._SHIP_PROJECTILE_SPEED, dt)
            aimed = self.turret.has_solution or (not self._NEEDS_FIRING_SOLUTION and self.gun_target is not None)
            trigger = trigger and aimed and self.can_fire_turret()
        self.handle_shooting(dt, trigger)
        self.handle_flares(dt)
        self.handle_boost(dt)

        self.thrown_crew.extend(
            self.crew.update(dt, self.engine_acceleration, self.angular_velocity, jolted=self.jolted)
        )
        self.jolted = False
        self.repair(dt)
        self._flame_phase += dt

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw `self` on `camera`."""
        s = self.radius * camera.cosmetic_scale(self.radius, MIN_SHIP_PX)
        fwd = self.forward * s
        right = Vec2(-fwd.y, fwd.x)

        def p(a: float, b: float) -> Pos:
            return Pos(self, fwd * a + right * b)

        base_color = (color or self.color).lerp(Color("red"), min(1.0, self.damage_indicator_timer))
        dark = base_color.lerp(Color("black"), 0.55)
        light = base_color.lerp(Color("white"), 0.35)

        if self.fuel > 0:
            self._draw_thrusters(camera, p, s)

        hull = [
            p(1.7, 0), p(0.5, 0.5), p(-0.55, 0.95), p(-1.05, 0.9), p(-0.85, 0.36), p(-1.05, 0.3),
            p(-1.05, -0.3), p(-0.85, -0.36), p(-1.05, -0.9), p(-0.55, -0.95), p(0.5, -0.5),
        ]  # fmt: skip
        camera.draw_polygon(dark, hull)
        camera.draw_polygon(base_color, [p(1.45, 0), p(0.4, 0.36), p(-0.7, 0.62), p(-0.7, -0.62), p(0.4, -0.36)])
        camera.draw_polygon(COCKPIT_COLOR.lerp(base_color, 0.3), [p(1.05, 0), p(0.6, 0.15), p(0.4, 0), p(0.6, -0.15)])

        if self.fire_control == FireControl.MANUAL:
            camera.draw_line(dark, p(1.2, 0), p(GUNBARREL_LENGTH, 0), GUNBARREL_WIDTH * s)
        else:
            turret_center = p(-0.1, 0)
            camera.draw_circle(light, turret_center, 0.3 * s)
            camera.draw_line(light, turret_center, Pos(turret_center, self.turret.direction() * 1.05 * s), 0.16 * s)

        self._draw_eva_crew(camera, s)

        for projectile in self.projectiles:
            projectile.draw(camera)

    def _draw_thrusters(self, camera: Camera, p: Callable[[float, float], Pos], s: float) -> None:
        flicker = 0.75 + 0.25 * math.sin(self._flame_phase * 53) + random.uniform(-0.1, 0.1)
        if self.thrust_state == ThrustState.FORWARD:
            length = 1.9 * flicker
            camera.draw_glow(THRUST_COLOR, p(-1.4, 0), 2.6 * s)
            camera.draw_polygon(THRUST_COLOR, [p(-1.0, 0.32), p(-1.0 - length, 0), p(-1.0, -0.32)])
            camera.draw_polygon(
                THRUST_CORE_COLOR,
                [p(-1.0, 0.16), p(-1.0 - length * 0.55, 0), p(-1.0, -0.16)],
            )
        elif self.thrust_state == ThrustState.BACKWARD:
            for side in (0.42, -0.42):
                camera.draw_polygon(
                    THRUST_COLOR,
                    [p(0.55, side + 0.1), p(0.55 + 1.1 * flicker, side), p(0.55, side - 0.1)],
                )
            camera.draw_glow(THRUST_COLOR, p(1.0, 0), 1.6 * s)
        if self.rotation_state != RotationState.NONE:
            sign = 1 if self.rotation_state == RotationState.LEFT else -1
            for a, b in ((1.1, -0.45 * sign), (-0.8, 0.95 * sign)):
                out = 0.5 * (1 if b > 0 else -1)
                camera.draw_polygon(RCS_COLOR, [p(a - 0.1, b), p(a, b + out), p(a + 0.1, b)])

    def _draw_eva_crew(self, camera: Camera, s: float) -> None:
        for member in self.crew.members:
            if member.state == CrewState.EVA:
                offset = Vec2(0, 0)
                offset.from_polar((0.95 * s, self.angle + member.hull_angle))
                spot = Pos(self, offset)
                camera.draw_segment(Color(110, 120, 130), Pos(self, -self.forward * 0.3 * s), spot)
                camera.draw_circle(Color("white"), spot, max(0.13 * s, 1.4 / camera.zoom))


type PygameKey = int


@dataclass(frozen=True)
class KeyBindings:
    """Which keys do what, for one player. Movement keys are interpreted by the ShipInput."""

    up: PygameKey
    down: PygameKey
    left: PygameKey
    right: PygameKey
    fire: PygameKey
    flares: PygameKey
    boost: PygameKey
    eva: PygameKey
    hail: PygameKey
    autopilot: PygameKey
    target: PygameKey

    def describe(self) -> dict[str, str]:
        """Human readable names for each key, for the help screen."""
        return {name: pygame.key.name(getattr(self, name)).upper() for name in self.__dataclass_fields__}


ARROW_KEYS = KeyBindings(
    up=pygame.K_UP, down=pygame.K_DOWN, left=pygame.K_LEFT, right=pygame.K_RIGHT,
    fire=pygame.K_RETURN, flares=pygame.K_m, boost=pygame.K_b,
    eva=pygame.K_n, hail=pygame.K_h, autopilot=pygame.K_j, target=pygame.K_k,
)  # fmt: skip
# Dvorak letters; in QWERTY positions: movement on i/h/o/l, weapons on s/d/g, extras on f/a/r/t.
DVORAK_KEYS = KeyBindings(
    up=pygame.K_c, down=pygame.K_r, left=pygame.K_d, right=pygame.K_n,
    fire=pygame.K_o, flares=pygame.K_e, boost=pygame.K_i,
    eva=pygame.K_u, hail=pygame.K_a, autopilot=pygame.K_p, target=pygame.K_y,
)  # fmt: skip
WASD_KEYS = KeyBindings(
    up=pygame.K_w, down=pygame.K_s, left=pygame.K_a, right=pygame.K_d,
    fire=pygame.K_SPACE, flares=pygame.K_e, boost=pygame.K_g,
    eva=pygame.K_q, hail=pygame.K_r, autopilot=pygame.K_f, target=pygame.K_t,
)  # fmt: skip


@dataclass(kw_only=True)
class ShipActions:
    """Stores discrete information about actions a ship is taking at any one moment."""

    rotation_state: RotationState = RotationState.NONE
    thrust_state: ThrustState = ThrustState.NONE
    shooting: bool = False
    releasing_flares: bool = False
    boost: bool = False


class ShipInput:
    """Base class for more specific ShipInput Classes: turns pressed keys into ShipActions."""

    def __init__(self, bindings: KeyBindings) -> None:
        """Create an input handler for `bindings`."""
        self.bindings = bindings

    def get_ship_actions(self, ship: Ship, keys: pygame.key.ScancodeWrapper) -> ShipActions:  # noqa: ARG002
        """Do nothing, be ready to be overwritten soon."""
        return ShipActions()

    def movement_pressed(self, keys: pygame.key.ScancodeWrapper) -> bool:
        """Whether any movement key is held."""
        b = self.bindings
        return any(keys[k] for k in (b.up, b.down, b.left, b.right))

    def _weapon_actions(self, keys: pygame.key.ScancodeWrapper) -> dict[str, bool]:
        b = self.bindings
        return {"shooting": bool(keys[b.fire]), "releasing_flares": bool(keys[b.flares]), "boost": bool(keys[b.boost])}

    @classmethod
    def arrows(cls) -> ShipInput:
        """Create a new ShipInput, Arrow-Key-movement and return-shooting."""
        return cls(ARROW_KEYS)

    @classmethod
    def dvorak(cls) -> ShipInput:
        """Create a new ShipInput for Dvorak keyboards."""
        return cls(DVORAK_KEYS)

    @classmethod
    def wasd(cls) -> ShipInput:
        """Create a new ShipInput, WASD-movement and space-shooting."""
        return cls(WASD_KEYS)


class ShipInputTank(ShipInput):
    """Tank controls: left/right rotate the ship, up/down fire the main engine forward/backward."""

    def __init__(self, bindings: KeyBindings) -> None:
        """Create tank controls."""
        super().__init__(bindings)
        self._rotation_state: RotationState = RotationState.NONE
        self._turn_l: float = 0.0
        self._turn_r: float = 0.0
        self._turn_back_l: float = 0.0
        self._turn_back_r: float = 0.0

    def _handle_rotation(self, ship: Ship) -> None:
        if self._rotation_state == RotationState.LEFT:
            self._turn_l += ROT_STATE_DELTA
            self._turn_back_r += ROT_STATE_DELTA
        if self._rotation_state == RotationState.RIGHT:
            self._turn_r += ROT_STATE_DELTA
            self._turn_back_l += ROT_STATE_DELTA

        self._rotation_state = RotationState.NONE

        # If you want to turn from 40° to 110° you have to press the left key until you reach 75°.
        # Then you automatically decelerate from  75° to 110° and come to a stop there.

        if self._turn_l > 0:
            self._turn_l -= ROT_STATE_DELTA
            self._rotation_state = RotationState.LEFT
        elif self._turn_back_r > 0:
            self._turn_back_r -= ROT_STATE_DELTA
            self._rotation_state = RotationState.RIGHT

        if self._turn_r > 0:
            self._turn_r -= ROT_STATE_DELTA
            self._rotation_state = RotationState.RIGHT
        elif self._turn_back_l > 0:
            self._turn_back_l -= ROT_STATE_DELTA
            self._rotation_state = RotationState.LEFT

        if self._rotation_state == RotationState.NONE:
            if ship.angular_velocity < -SMALL_ANGULAR_VEL:
                self._rotation_state = RotationState.LEFT
            if ship.angular_velocity > SMALL_ANGULAR_VEL:
                self._rotation_state = RotationState.RIGHT

    def get_ship_actions(self, ship: Ship, keys: pygame.key.ScancodeWrapper) -> ShipActions:
        """Return ShipActions for a ship using tank controls, the actions a ship is taking at this exact moment."""
        b = self.bindings
        # On screen (y points down) a growing angle turns the ship clockwise, i.e. to the right.
        self._rotation_state = (
            RotationState.NONE
            if (keys[b.right] == keys[b.left])
            else (RotationState.LEFT if keys[b.right] else RotationState.RIGHT)
        )
        self._handle_rotation(ship)

        thrust_state = (
            ThrustState.NONE
            if (keys[b.up] == keys[b.down])
            else (ThrustState.FORWARD if keys[b.up] else ThrustState.BACKWARD)
        )
        return ShipActions(rotation_state=self._rotation_state, thrust_state=thrust_state, **self._weapon_actions(keys))


class ShipInputAbsolute(ShipInput):
    """Absolute controls: the arrow keys say which screen-direction to accelerate in; the ship turns there itself."""

    ALIGNMENT = 0.7  # Only burn when facing within ~45° of the desired direction, so no fuel is wasted

    def __init__(self, bindings: KeyBindings) -> None:
        """Create absolute controls."""
        super().__init__(bindings)
        self._desired_direction = Vec2(0.0, 0.0)

    def get_ship_actions(self, ship: Ship, keys: pygame.key.ScancodeWrapper) -> ShipActions:
        """Return ShipActions for a ship using absolute controls, the actions a ship is taking at this exact moment."""
        b = self.bindings
        thrust_state = ThrustState.NONE
        if self.movement_pressed(keys):
            desired_direction = Vec2(0.0, 0.0)
            # We could use a fancy single-line-stunt with zip() and list-comprehensions, but this is way more readable.
            if keys[b.up]:
                desired_direction += Vec2(0.0, -1.0)
            if keys[b.down]:
                desired_direction += Vec2(0.0, 1.0)
            if keys[b.left]:
                desired_direction += Vec2(-1.0, 0.0)
            if keys[b.right]:
                desired_direction += Vec2(1.0, 0.0)

            if desired_direction != Vec2(0.0, 0.0):
                self._desired_direction = desired_direction.normalize()
                # Thrust forward if facing the desired direction, backward if facing away. Otherwise turn first.
                dot_product = ship.get_faced_direction().dot(self._desired_direction)
                if dot_product > self.ALIGNMENT:
                    thrust_state = ThrustState.FORWARD
                elif dot_product < -self.ALIGNMENT:
                    thrust_state = ThrustState.BACKWARD

        # Keep facing the last chosen direction (or its opposite, whichever is closer).
        facing = self._desired_direction
        if facing != Vec2(0, 0) and ship.get_faced_direction().dot(facing) < 0:
            facing = -facing
        rotation_state = ship.calculate_rotation(facing)

        return ShipActions(rotation_state=rotation_state, thrust_state=thrust_state, **self._weapon_actions(keys))


@dataclass(kw_only=True)
class PlayerConfig(ShipConfig):
    """Configuration for a player-spaceship.

    Attributes:
        relative_pos (Vec2): Relative position of the player-spaceship
        relative_vel (Vec2): Relative velocity of the player-spaceship
        ship_input (ShipInput): Controls for the player-spaceship

    """

    ship_input: ShipInput = field(default_factory=lambda: ShipInputTank.arrows())
    crew: int = 4
    name: str = "Player"


class PlayerShip(Ship):
    """A player-controlled spaceship."""

    # Class configuration
    _SHIP_COLOR = PLAYER_COLOR
    _PROJECTILE_COLOR = PLAYER_BULLET_COLOR
    _SHIP_GUN_COOLDOWN = BULLET_RATE_OF_FIRE
    _SHIP_GUN_SPREAD = 0.0
    _TURRET_COOLDOWN = TURRET_RATE_OF_FIRE
    _TURRET_SPREAD = TURRET_SPREAD

    def __init__(self, relative_to: PosVel, config: PlayerConfig) -> None:
        """Create a new player-spaceship."""
        super().__init__(relative_to, config)
        self.ship_input = config.ship_input
        self.name = config.name

        self.closest_enemy: BulletEnemy | None = None
        self.closest_enemy_distance = float("inf")
        self.weapons_free: bool = True  # AUTO fire control: whether the turret may open fire
        self.autopilot: PosVel | None = None  # Match velocity with this object
        self.autopilot_done: bool = False
        self.undock_requested: bool = False
        self.undock_cooldown: float = 0.0  # After docking, thrust keys don't undock immediately
        self.dock_cooldown: float = 0.0  # After undocking, don't immediately dock again
        self.wrecked: bool = False  # Destroyed and already exploded
        self.nav_target: PosVel | None = None  # Manually selected target; None = automatic
        self.career = None  # Set by the world builder (missions.Career)

    def handle_input(self, keys: pygame.key.ScancodeWrapper) -> None:
        """Handle input for `self` using ScancodeWrapper `keys`.

        `keys` is typically retreived using `pygame.key.get_pressed()`.
        """
        ship_actions = self.ship_input.get_ship_actions(self, keys)
        self.releasing_flares = ship_actions.releasing_flares
        self.boost = ship_actions.boost
        self.shooting = ship_actions.shooting if self.fire_control == FireControl.MANUAL else self.weapons_free

        if not self.alive:
            self.rotation_state, self.thrust_state = RotationState.NONE, ThrustState.NONE
            self.shooting = self.releasing_flares = self.boost = False
            return

        if self.docked_to is not None:
            # Docked: the engines are off, pushing a thrust key undocks.
            if ship_actions.thrust_state != ThrustState.NONE and self.undock_cooldown <= 0:
                self.undock_requested = True
            self.rotation_state, self.thrust_state = RotationState.NONE, ThrustState.NONE
            self.shooting = self.releasing_flares = self.boost = False
            return

        if self.autopilot is not None:
            if self.ship_input.movement_pressed(keys):
                self.autopilot = None  # Manual control overrides the autopilot
            else:
                rel_vel = self.autopilot.vel_relative_to(self)
                accel = match_velocity_acceleration(rel_vel, self.max_acceleration())
                if rel_vel.length() < 3.0:  # noqa: PLR2004
                    self.autopilot = None
                    self.autopilot_done = True
                    self.thrust_state = ThrustState.NONE
                else:
                    steer(self, accel, deadband=1.0)
                return

        self.rotation_state = ship_actions.rotation_state
        self.thrust_state = ship_actions.thrust_state

    def step(self, dt: float) -> None:
        """Count down timers and call super step."""
        self.undock_cooldown = max(0.0, self.undock_cooldown - dt)
        super().step(dt)

    def update_closest_enemy(self, enemy_ships: Iterable[BulletEnemy]) -> None:
        """Find and store the closest enemy from the provided list; it becomes the turret's target."""
        self.closest_enemy = None
        self.closest_enemy_distance = float("inf")

        for enemy in enemy_ships:
            dist = self.distance_squared_to(enemy)
            if dist < self.closest_enemy_distance:
                self.closest_enemy = enemy
                self.closest_enemy_distance = dist

        preferred = self.nav_target if isinstance(self.nav_target, BulletEnemy) else self.closest_enemy
        in_range = preferred is not None and self.distance_squared_to(preferred) < AUTO_TARGET_RANGE**2
        self.gun_target = preferred if in_range else None


@dataclass(kw_only=True)
class EnemyConfig(ShipConfig):
    """Configuration for an enemy-spaceship.

    Attributes:
        relative_pos (Vec2): Relative position of the enemy-spaceship
        relative_vel (Vec2): Relative velocity of the enemy-spaceship
        target_ship (Ship): Ship to target
        anchor (PosVel | None): Object the enemy guards when its target is out of sensor range
        sensor_range (float): How far away the enemy notices its target

    """

    target_ship: Ship
    anchor: PosVel | None = None
    sensor_range: float = math.inf


class BulletEnemy(Ship):
    """An enemy ship, targeting a specific other ship."""

    MAX_FUEL = ENEMY_FUEL
    DISPLAY_NAME = "Raider"

    def __init__(self, relative_to: PosVel, config: EnemyConfig) -> None:
        """Create a new enemy ship."""
        super().__init__(relative_to, config)
        self.target: Ship = config.target_ship
        self.closest_object: Disk | None = None
        self.closest_object_distance = float("inf")
        self.name = self.DISPLAY_NAME
        self.ai = EnemyAI(self, anchor=config.anchor, sensor_range=config.sensor_range)

    def step(self, dt: float) -> None:
        """Apply physics and "AI" to `self`."""
        self.ai.step(dt)
        super().step(dt)

    def update_closest_object(self, close_objects: Iterable[Disk], star: Disk | None) -> None:
        """Find and store the closest object (planet or star) from the provided ones."""
        self.closest_object = None
        self.closest_object_distance = float("inf")
        candidates = [*close_objects, star] if star is not None else list(close_objects)
        for obj in candidates:
            dist = obj.surface_distance_to(self)
            if dist < self.closest_object_distance:
                self.closest_object = obj
                self.closest_object_distance = dist


class RocketEnemy(BulletEnemy):
    """An enemy ship shooting rockets, targeting a specific other ship."""

    # Class configuration
    _SHIP_COLOR = ROCKET_ENEMY_COLOR
    _PROJECTILE_COLOR = None
    _SHIP_GUN_COOLDOWN = ROCKET_RATE_OF_FIRE
    _TURRET_COOLDOWN = ROCKET_RATE_OF_FIRE
    _SHIP_PROJECTILE_SPEED = ROCKET_RELEASE_SPEED
    _NEEDS_FIRING_SOLUTION = False
    DISPLAY_NAME = "Lancer"

    def new_bullet(self, pos: Vec2, vel: Vec2) -> Bullet:
        """Create a new rocket relative to `self` targeting `self.target`."""
        return Rocket(self, pos, vel, self.projectile_color, self.target)


class MissileEnemy(BulletEnemy):
    """An enemy ship shooting powerful, smart, homing missiles, targeting a specific other ship."""

    # Class configuration
    _SHIP_COLOR = MISSILE_ENEMY_COLOR
    _PROJECTILE_COLOR = None
    _SHIP_GUN_COOLDOWN = MISSILE_RATE_OF_FIRE
    _TURRET_COOLDOWN = MISSILE_RATE_OF_FIRE
    _SHIP_PROJECTILE_SPEED = ROCKET_RELEASE_SPEED
    _NEEDS_FIRING_SOLUTION = False
    DISPLAY_NAME = "Hunter"

    def new_bullet(self, pos: Vec2, vel: Vec2) -> Bullet:
        """Create a new missile relative to `self` targeting `self.target`."""
        return Missile(self, pos, vel, self.projectile_color, self.target)


class EnemyAI(BasicAI):
    """AI for enemy ships."""

    def __init__(self, ship: BulletEnemy, *, anchor: PosVel | None = None, sensor_range: float = math.inf) -> None:
        """Create a new AI controller."""
        super().__init__()
        self.ship: BulletEnemy = ship
        self.anchor = anchor
        self.sensor_range = sensor_range

        self.engaged: bool = False
        self.can_see_target: bool = False
        self.low_health: bool = False
        self._steered: bool = False  # Whether a behavior already set rotation & thrust itself
        self._jink_timer: float = random.uniform(1.0, 3.0)
        self._jink_direction: Vec2 | None = None

    def step(self, dt: float) -> None:
        """Transition state and apply appropriate behavior for different enemy types."""
        self.action_timer -= dt
        target = self.ship.target
        self.delta_target = target.pos_relative_to(self.ship)
        self.delta_target_vel = target.vel_relative_to(self.ship)

        if self.action_timer <= 0:
            dist_squared = self.delta_target.length_squared()
            sensor = self.sensor_range * (1.3 if self.engaged else 1.0)
            self.engaged = target.health > 0 and dist_squared < sensor**2
            self.can_see_target = self.engaged and dist_squared < ENEMY_FIRE_RANGE_SQUARED
            self.low_health = self.ship.health < 55 + 0.6 * (self.ship.max_repair_health - 100)
            self.action_timer = ENEMY_ACTION_TIMER

        self.desired_direction = None
        self._steered = False
        if not self.engaged:
            self.ship.shooting = False
            self.ship.gun_target = None
            self._execute_loiter()
        else:
            self.ship.shooting = self.can_see_target
            self.ship.gun_target = target if self.can_see_target else None
            self._match()
            if self.ship.fire_control == FireControl.AUTO and self.can_see_target and not self.low_health:
                self._jink(dt)

        self._avoid()
        if not self._steered:
            self.ship.rotation_state = self.ship.calculate_rotation(self.desired_direction)

    def _match(self) -> None:
        """Match current state bools to behavior."""
        match (self.can_see_target, self.low_health):
            case (True, True):
                self._execute_retreat()
            case (False, True):
                self._execute_heal()
            case (True, False):
                self._execute_aim()
            case (False, False):
                self._execute_search()

    def _execute_attack(self) -> None:
        """Set desired direction and thrust state for attack behavior."""
        self.ship.thrust_state = self._keep_distance()
        self.desired_direction = self.delta_target

    def _execute_aim(self) -> None:
        """Set desired direction and thrust state for aim behavior."""
        self.ship.thrust_state = self._keep_distance()
        if self.ship.fire_control == FireControl.AUTO:
            # The turret aims; the hull points at the target so the engine can manage the distance.
            self.desired_direction = self.delta_target
            return

        # Quadratic equation coefficients:
        a = self.delta_target_vel.length_squared() - BULLET_RELEASE_SPEED**2
        b = 2 * self.delta_target.dot(self.delta_target_vel)
        c = self.delta_target.length_squared()

        discriminant = b**2 - 4 * a * c
        if discriminant < 0 or a == 0.0:
            self.desired_direction = self.delta_target
        else:
            # Calculate both solutions
            t1 = (-b + math.sqrt(discriminant)) / (2 * a)
            t2 = (-b - math.sqrt(discriminant)) / (2 * a)

            valid_times = [t for t in [t1, t2] if t > 0]
            if valid_times:
                intercept_time = min(valid_times)
                self.desired_direction = self.delta_target + self.delta_target_vel * intercept_time
            else:
                # If no valid solution, aim directly at predicted position
                self.desired_direction = self.delta_target

    def _execute_retreat(self) -> None:
        """Set desired angle and thrust state for retreat behavior."""
        self.ship.thrust_state = ThrustState.BACKWARD
        self.desired_direction = self.delta_target

    def _execute_heal(self) -> None:
        self.desired_direction = None
        self.ship.thrust_state = ThrustState.NONE

    def _execute_search(self) -> None:
        """Approach the target and come to rest relative to it at a standoff distance."""
        accel = rendezvous_acceleration(
            self.delta_target,
            self.delta_target_vel,
            self.ship.max_acceleration(),
            standoff=ENEMY_STANDOFF,
            max_speed=APPROACH_SPEED,
        )
        steer(self.ship, accel, deadband=self.ship.max_acceleration() * 0.15)
        self._steered = True

    def _execute_loiter(self) -> None:
        """Stay near the anchor (if any), at rest relative to it."""
        if self.anchor is None:
            steer(self.ship, Vec2(0, 0), deadband=1.0)
        else:
            accel = rendezvous_acceleration(
                self.anchor.pos_relative_to(self.ship),
                self.anchor.vel_relative_to(self.ship),
                self.ship.max_acceleration(),
                standoff=getattr(self.anchor, "radius", 0) + 900,
                max_speed=600,
            )
            steer(self.ship, accel, deadband=self.ship.max_acceleration() * 0.3)
        self._steered = True

    def _jink(self, dt: float) -> None:
        """Every few seconds, burn sideways for a moment so the opponent's lead calculation is wrong."""
        self._jink_timer -= dt
        if self._jink_timer <= 0:
            if self._jink_direction is None:
                side = Vec2(-self.delta_target.y, self.delta_target.x)
                if side != Vec2(0, 0):
                    self._jink_direction = side.normalize() * random.choice([-1, 1])
                self._jink_timer = random.uniform(0.5, 0.9)
            else:
                self._jink_direction = None
                self._jink_timer = random.uniform(1.5, 3.5)
        if self._jink_direction is not None:
            steer(self.ship, self._jink_direction * self.ship.max_acceleration(), deadband=1.0, align_tolerance=35)
            self._steered = True

    def _keep_distance(self) -> ThrustState:
        approach_speed = (-self.delta_target_vel).dot(self.delta_target.normalize())
        return (
            ThrustState.FORWARD
            if approach_speed < APPROACH_LOWER
            else (ThrustState.BACKWARD if approach_speed > APPROACH_UPPER else ThrustState.NONE)
        )

    def _avoid(self) -> None:
        """Steer away from planets/stars we're about to crash into."""
        obj = self.ship.closest_object
        if obj is None:
            return
        delta_obj = obj.pos_relative_to(self.ship)
        rel_vel = self.ship.vel_relative_to(obj)  # Our velocity relative to the object
        distance = delta_obj.length()
        if distance == 0:
            return
        closing_speed = rel_vel.dot(delta_obj / distance)
        surface_gap = distance - obj.radius - self.ship.radius
        if closing_speed <= 0 or surface_gap / closing_speed > 6.0:  # noqa: PLR2004
            return
        # Distance by which we'd miss the object's center if we continued straight
        miss = abs(rel_vel.cross(delta_obj)) / rel_vel.length()
        if miss < obj.radius + self.ship.radius * 4:
            accel = match_velocity_acceleration(obj.vel_relative_to(self.ship), self.ship.max_acceleration())
            accel += delta_obj.rotate(100).normalize() * self.ship.max_acceleration() * 0.5
            steer(self.ship, accel, deadband=1.0)
            self._steered = True
