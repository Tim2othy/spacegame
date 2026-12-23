"""Physical objects, and the interactions between them.

Everything here is relative: there is no absolute position or velocity you can read,
only the position/velocity of one object relative to another.
"""

from __future__ import annotations

import math
from enum import Enum, auto
from typing import TYPE_CHECKING

from pygame import Color
from pygame.math import Vector2 as Vec2

if TYPE_CHECKING:
    from camera import Camera

GRAY = Color("gray")

SMALL_ANGLE = 0.5
SMALL_ANGULAR_VEL = 5.0
APPROACH_SPEED = 1000.0

GRAVITATIONAL_CONSTANT = 0.02
BOUNCINESS = 0.7  # In [0,1], if set to 1, collisions cause no damage.
BOUNCE_DAMAGE_THRESHOLD = 1.3e6  # Threshold so bouncing causes damage.
BOUNCE_DAMAGE_SCALAR = 1e-4

# Fuel is measured directly in delta-v: the total change of velocity the engines can still produce.
# Burning the main engine with acceleration `a` for `dt` seconds uses `a * dt` fuel.
DEFAULT_FUEL = 4000.0
RCS_FUEL_PER_SECOND = 6.0  # Rotation thrusters are cheap, but not free.


class ThrustState(Enum):
    """Possible thrust states for the ship."""

    NONE = auto()
    FORWARD = auto()
    BACKWARD = auto()


class RotationState(Enum):
    """Possible rotation states for the ship."""

    NONE = auto()
    LEFT = auto()
    RIGHT = auto()


class Pos:
    """An object with a dynamic position, but no velocity."""

    def __init__(self, relative_to: Pos, relative_pos: Vec2) -> None:
        """Create a new Pos relative to another Pos."""
        self.__pos: Vec2 = relative_to.__pos + relative_pos

    def _shift(self, delta: Vec2) -> None:
        """Shift `self`'s position by `delta`. Don't use this unless you know what you're doing."""
        self.__pos += delta

    def pos_relative_to(self, other: Pos) -> Vec2:
        """Return `self`'s position relative to `other`."""
        return self.__pos - other.__pos

    def distance_squared_to(self, other: Pos) -> float:
        """Return the squared distance between `self` and `other`."""
        return self.pos_relative_to(other).length_squared()

    def distance_to(self, other: Pos) -> float:
        """Return the distance between `self` and `other`."""
        return self.pos_relative_to(other).length()


class PosVel(Pos):
    """An object with dynamic position and dynamic velocity."""

    def __init__(self, relative_to: PosVel, relative_pos: Vec2, relative_vel: Vec2) -> None:
        """Create a new PosVel relative to another PosVel."""
        super().__init__(relative_to, relative_pos)
        self.__vel: Vec2 = relative_to.__vel + relative_vel

    @staticmethod
    def _new_origin_and_only_use_this_if_you_really_know_what_you_are_doing() -> PosVel:
        """Create a new PosVel that can act as an origin to bootstrap other PosVels.

        You probably want to create a universe instead.

        PosVels need to be created relative to other PosVels, so this PosVel
        can act as an ur-object.
        """
        # This is messed up. Think thrice before copying this code.
        origin = object.__new__(PosVel)
        setattr(origin, "_Pos__pos", Vec2(0, 0))  # noqa: B010
        origin.__vel = Vec2(0, 0)  # noqa: SLF001
        return origin

    def step(self, dt: float) -> None:
        """Apply velocity to `self`."""
        self._shift(self.__vel * dt)

    def _add_vel(self, vel: Vec2) -> None:
        """Add `vel` to  `self`'s velocity. Be careful with relativity."""
        self.__vel += vel

    def vel_relative_to(self, other: PosVel) -> Vec2:
        """Return `self`'s velocity relative to `other`."""
        return self.__vel - other.__vel

    def _snap_to(self, other: PosVel, relative_pos: Vec2, relative_vel: Vec2) -> None:
        """Move `self` so its position/velocity relative to `other` are exactly the given ones.

        Used for rigid attachments (docking, towing, kinematic orbits).
        """
        self._shift(other.pos_relative_to(self) + relative_pos)
        self._add_vel(other.vel_relative_to(self) + relative_vel)


class Particle(PosVel):
    """A small particle with a color, velocity, and limited lifetime."""

    def __init__(  # noqa: PLR0913
        self,
        relative_to: PosVel,
        relative_pos: Vec2,
        relative_vel: Vec2,
        color: Color,
        lifetime: float,
        size: float = 0.0,
    ) -> None:
        """Create a new Particle. `size` is its worldspace-radius, 0 means a single pixel."""
        super().__init__(relative_to, relative_pos, relative_vel)
        self._base_color: Color = Color(color)
        self._max_lifetime: float = lifetime
        self._lifetime: float = lifetime
        self.size: float = size

    def step_and_survives(self, dt: float) -> bool:
        """Apply velocity to self and reduce lifetime. Return whether the lifetime has elapsed."""
        self.step(dt)
        self._lifetime -= dt
        return self._lifetime > 0

    def draw(self, camera: Camera) -> None:
        """Draw `self` on `camera`."""
        camera.draw_particle(self._base_color, max(0, min(1, self._lifetime / self._max_lifetime)), self, self.size)


class Disk(PosVel):
    """A disk with dynamic position, dynamic velocity, constant radius and dynamic color."""

    def __init__(
        self, relative_to: PosVel, relative_pos: Vec2, relative_vel: Vec2, radius: float, color: Color = GRAY
    ) -> None:
        """Create a new Disk. Mass will be calculated as if it were a sphere, though."""
        super().__init__(relative_to, relative_pos, relative_vel)
        if not (math.isfinite(radius) and radius > 0):
            raise ValueError
        self.radius: float = radius
        self.__radius_squared: float = radius**2
        self.color: Color = Color(color)
        self.mass = radius**3 * math.pi * 4 / 3
        self.angle: float = 0.0
        self.angular_velocity: float = 0.0
        self.name: str = type(self).__name__

    def add_impulse(self, impulse: Vec2) -> None:
        """Add an impulse to `self`."""
        self._add_vel(impulse / self.mass)

    def apply_force(self, force: Vec2, dt: float) -> None:
        """Apply a force to `self`."""
        self.add_impulse(force * dt)

    def add_angular_impulse(self, angular_impulse: float) -> None:
        """Add an angular impulse to `self`."""
        moment_of_inertia = 0.5 * self.mass * self.radius**2
        self.angular_velocity += angular_impulse / moment_of_inertia

    def apply_angular_force(self, force: float, dt: float) -> None:
        """Apply an angular force to `self`."""
        self.add_angular_impulse(force * dt)

    def gravitational_force(self, pobj: Disk) -> Vec2:
        """Calculate gravitational force between `pobj` and `self` affecting `self`."""
        delta = pobj.pos_relative_to(self)
        if delta == Vec2(0, 0):
            return Vec2(0, 0)
        dist_squared = delta.length_squared()
        force_length = GRAVITATIONAL_CONSTANT * self.mass * pobj.mass / dist_squared
        normalised_delta = delta / math.sqrt(dist_squared)
        return normalised_delta * force_length

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw `self` on `camera` with optional color argument."""
        draw_color = color or self.color
        camera.draw_circle(draw_color, self, self.radius)

    def surface_distance_to(self, other: Pos) -> float:
        """Distance from `other` to `self`'s surface (negative if inside), and from other's surface if a Disk."""
        other_radius = other.radius if isinstance(other, Disk) else 0.0
        return self.distance_to(other) - self.radius - other_radius

    def intersects_disk(self, other: Disk) -> bool:
        """Determine whether `self` intersects `other`.

        a.intersects_disk(b) should always return the same as b.intersects_disk(a),
        barring floating-point rounding-errors.
        """
        return self.distance_squared_to(other) < (self.radius + other.radius) ** 2

    def swept_intersects_disk(self, other: Disk, dt: float) -> bool:
        """Whether `self` and `other` touched at any point during the last `dt` seconds.

        Assumes constant relative velocity during that time. Unlike `intersects_disk`,
        this can't miss fast objects (e.g. bullets) that tunnel through each other within one step.
        """
        rel_pos = other.pos_relative_to(self)
        rel_vel = other.vel_relative_to(self)
        radii = self.radius + other.radius
        travelled = rel_vel * dt
        start = rel_pos - travelled
        length_squared = travelled.length_squared()
        if length_squared == 0:
            return rel_pos.length_squared() < radii**2
        t = max(0.0, min(1.0, -start.dot(travelled) / length_squared))
        closest = start + travelled * t
        return closest.length_squared() < radii**2

    def bounce_disks(self, other: Disk) -> float | None:
        """Bounce two disks off each other if they are overlapping.

        If a bounce occurs, this shifts the two disks' positions so that
        they're exactly flush. This shift respects the difference between
        the two disks' mass.

        Returns the damage the two disks take from the collision, or None if no bounce occured.
        The damage is identical for both disks, i.e. it assumes a heavier disk
        can take more damage.

        If the two disks have exactly the same center, they are treated as if they
        were slightly offset from each other, with no guarantee about this behavior's
        stability.
        """
        delta = other.pos_relative_to(self)
        radii_sum = self.radius + other.radius
        distance_squared = delta.length_squared()

        # Check for intersection
        if distance_squared >= radii_sum**2:
            return None

        # Compute the distance; if 0 (disks on top of each other) choose an arbitrary normal.
        distance = math.sqrt(distance_squared)
        normal = delta / distance if distance_squared > 0 else Vec2(1, 0)

        relative_velocity = other.vel_relative_to(self)
        vel_along_normal = relative_velocity.dot(normal)

        # If the disks are moving apart already, skip the collision response.
        if vel_along_normal > 0:
            return None

        # Compute impulse scalar based on the collision response formula.
        impulse_scalar = -(1 + BOUNCINESS) * vel_along_normal
        impulse_scalar /= 1 / self.mass + 1 / other.mass
        impulse = impulse_scalar * normal

        self.add_impulse(-impulse)
        other.add_impulse(impulse)

        # Position correction: push the disks apart so that they are just touching.
        # Respect the relative mass.
        overlap = radii_sum - distance
        correction = normal * overlap
        if math.isfinite(self.mass) and math.isfinite(other.mass):
            self._shift(-correction * (1 - self.mass / (self.mass + other.mass)))
            other._shift(correction * (1 - other.mass / (self.mass + other.mass)))
        elif math.isfinite(self.mass):
            self._shift(-correction)
        elif math.isfinite(other.mass):
            other._shift(correction)

        # Return damage
        return max(0, impulse_scalar - BOUNCE_DAMAGE_THRESHOLD) * (1 - BOUNCINESS) * BOUNCE_DAMAGE_SCALAR

    def step(self, dt: float) -> None:
        """Apply velocity to `self` and angular velocity to `self`."""
        self.angle += self.angular_velocity * dt
        super().step(dt)


class Mover(Disk):
    """A disk that can apply force to itself and move around.

    Fuel is measured in delta-v, see `DEFAULT_FUEL`.
    """

    THRUST = 1.0
    ROTATION_THRUST = 1.0
    MAX_FUEL = DEFAULT_FUEL

    def __init__(
        self, relative_to: PosVel, relative_pos: Vec2, relative_vel: Vec2, radius: float, color: Color = GRAY
    ) -> None:
        """Initialize a Mover, inheriting from Disk."""
        super().__init__(relative_to, relative_pos, relative_vel, radius, color)
        self.forward: Vec2 = self.get_faced_direction()
        self.max_fuel: float = self.MAX_FUEL
        self.fuel: float = self.max_fuel
        self.thrust_multiplier: float = 1.0
        # Acceleration delivered by the engines during the last step. This is the acceleration
        # the crew feels: gravity makes everything fall together, so it isn't felt.
        self.engine_acceleration: float = 0.0

        self.rotation_state = RotationState.NONE
        self.thrust_state = ThrustState.NONE

    def max_acceleration(self) -> float:
        """Acceleration the main engine produces when firing."""
        return self.THRUST * self.thrust_multiplier / self.mass

    def get_faced_direction(self) -> Vec2:
        """Get `self`'s (normalized) faced direction from its `angle`."""
        direction = Vec2(0, 0)
        direction.from_polar((1, self.angle))
        return direction

    def calculate_rotation(self, desired_direction: Vec2 | None) -> RotationState:
        """Calculate rotation state based on current angle, desired angle, and current angular velocity."""
        if desired_direction is None or desired_direction == Vec2(0, 0):
            return RotationState.NONE
        angular_velocity = self.angular_velocity
        desired_angle = math.degrees(math.atan2(desired_direction.y, desired_direction.x))

        angle_diff = (desired_angle - self.angle + 180) % 360 - 180

        # Calculate stopping distance with current angular velocity
        moment_of_inertia = 0.5 * self.mass * self.radius**2
        rotation_accel = self.ROTATION_THRUST / moment_of_inertia
        stopping_distance = (angular_velocity**2) / (2 * rotation_accel) * (1 if angular_velocity >= 0 else -1)

        # Predict where we would stop if we start decelerating now
        stopping_point = (self.angle + stopping_distance) % 360
        # Calculate the angle difference between where we would stop and the desired angle
        stopping_diff = (desired_angle - stopping_point + 180) % 360 - 180

        # If within small angle and velocity is low enough, don't rotate
        if abs(angle_diff) < SMALL_ANGLE and abs(angular_velocity) < SMALL_ANGULAR_VEL:
            return RotationState.NONE

        if stopping_diff > 0:
            return RotationState.LEFT
        return RotationState.RIGHT

    def step(self, dt: float) -> None:
        """Get direction and use thrusters."""
        self.forward = self.get_faced_direction()
        self.engine_acceleration = 0.0

        if self.fuel > 0:
            if self.rotation_state == RotationState.LEFT:
                self.apply_angular_force(self.ROTATION_THRUST, dt)
            if self.rotation_state == RotationState.RIGHT:
                self.apply_angular_force(-self.ROTATION_THRUST, dt)
            if self.rotation_state != RotationState.NONE:
                self.fuel -= RCS_FUEL_PER_SECOND * dt

            if self.thrust_state != ThrustState.NONE:
                acceleration = self.max_acceleration()
                direction = self.forward if self.thrust_state == ThrustState.FORWARD else -self.forward
                self._add_vel(direction * acceleration * dt)
                self.fuel -= acceleration * dt
                self.engine_acceleration = acceleration
            self.fuel = max(0.0, self.fuel)

        super().step(dt)
