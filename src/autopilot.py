"""Guidance maths: intercepts, rendezvous and steering.

Every function here works with *relative* vectors: the position and velocity of some
target relative to the object being controlled. Nothing needs absolute coordinates.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from pygame.math import Vector2 as Vec2

from physics import APPROACH_SPEED, RotationState, ThrustState

if TYPE_CHECKING:
    from physics import Mover


def intercept_time(rel_pos: Vec2, rel_vel: Vec2, projectile_speed: float) -> float | None:
    """Time until a projectile fired now meets a target moving at constant velocity.

    `rel_pos`, `rel_vel` are the target's position/velocity relative to the shooter,
    `projectile_speed` is the projectile's speed relative to the shooter.
    Returns None if the projectile can never catch the target.

    >>> intercept_time(Vec2(100, 0), Vec2(0, 0), 50)
    2.0
    >>> intercept_time(Vec2(100, 0), Vec2(100, 0), 50) is None
    True
    """
    a = rel_vel.length_squared() - projectile_speed**2
    b = 2 * rel_pos.dot(rel_vel)
    c = rel_pos.length_squared()
    if abs(a) < 1e-9:  # noqa: PLR2004
        if b >= 0:
            return None
        t = -c / b
        return t if t > 0 else None
    discriminant = b * b - 4 * a * c
    if discriminant < 0:
        return None
    root = math.sqrt(discriminant)
    candidates = [t for t in ((-b - root) / (2 * a), (-b + root) / (2 * a)) if t > 0]
    return min(candidates) if candidates else None


def lead_point(rel_pos: Vec2, rel_vel: Vec2, projectile_speed: float) -> tuple[Vec2, float] | None:
    """Return (point to aim at, time of flight) relative to the shooter, or None if there is no solution."""
    t = intercept_time(rel_pos, rel_vel, projectile_speed)
    if t is None:
        return None
    return rel_pos + rel_vel * t, t


def rendezvous_acceleration(  # noqa: PLR0913
    rel_pos: Vec2,
    rel_vel: Vec2,
    max_accel: float,
    *,
    standoff: float = 0.0,
    max_speed: float = math.inf,
    gain: float = 0.5,
    response_time: float = 0.5,
) -> Vec2:
    """Acceleration that brings us to rest `standoff` away from a target, matching its velocity.

    `rel_pos`/`rel_vel` are the target's position/velocity relative to us.
    The approach speed follows a braking curve, sqrt(2 * a * gain * gap), so we can always stop in time;
    `gain` < 1 leaves margin for turning the ship around.
    """
    distance = rel_pos.length()
    toward = rel_pos / distance if distance > 1e-9 else Vec2(0, 0)  # noqa: PLR2004
    gap = distance - standoff
    speed = min(max_speed, math.sqrt(2 * max_accel * gain * abs(gap)))
    desired_vel = toward * (speed if gap > 0 else -speed)  # Our desired velocity relative to the target
    current_vel = -rel_vel  # Our current velocity relative to the target
    accel = (desired_vel - current_vel) / response_time
    if accel.length_squared() > max_accel**2:
        accel.scale_to_length(max_accel)
    return accel


def match_velocity_acceleration(rel_vel: Vec2, max_accel: float, response_time: float = 0.4) -> Vec2:
    """Acceleration that cancels our velocity relative to a target (`rel_vel` = target's velocity relative to us)."""
    accel = rel_vel / response_time
    if accel.length_squared() > max_accel**2:
        accel.scale_to_length(max_accel)
    return accel


def _angle_between(a: Vec2, b: Vec2) -> float:
    """Unsigned angle between two vectors in degrees, in [0, 180]."""
    return abs((a.angle_to(b) + 180) % 360 - 180)


def steer(
    mover: Mover,
    accel: Vec2,
    *,
    deadband: float,
    allow_reverse: bool = True,
    align_tolerance: float = 20.0,
) -> None:
    """Set `mover`'s rotation and thrust so that it produces (roughly) the acceleration `accel`.

    Ships can only push along their axis, so they first turn, then burn. With `allow_reverse`,
    the reverse thruster is used when the ship already points the opposite way.
    """
    magnitude = accel.length()
    forward = mover.get_faced_direction()
    if magnitude < deadband:
        mover.thrust_state = ThrustState.NONE
        mover.rotation_state = mover.calculate_rotation(forward) if abs(mover.angular_velocity) > 1 else (
            RotationState.NONE
        )
        return

    direction = accel / magnitude
    reverse = allow_reverse and forward.dot(direction) < -0.3  # noqa: PLR2004
    facing_goal = -direction if reverse else direction
    mover.rotation_state = mover.calculate_rotation(facing_goal)
    if _angle_between(forward, facing_goal) < align_tolerance:
        mover.thrust_state = ThrustState.BACKWARD if reverse else ThrustState.FORWARD
    else:
        mover.thrust_state = ThrustState.NONE


class BasicAI:
    """Base class for AI."""

    def __init__(self) -> None:
        """Create a new AI controller."""
        self.action_timer: float = 0.0
        self.delta_target: Vec2 = Vec2(1, 1)
        self.delta_target_vel: Vec2 = Vec2(1, 1)
        self.desired_direction: Vec2 | None = None

    def _execute_ram(self) -> None:
        """Set desired direction for ram behavior."""
        desired_relative_vel = self.delta_target.normalize() * APPROACH_SPEED
        self.desired_direction = desired_relative_vel + self.delta_target_vel
