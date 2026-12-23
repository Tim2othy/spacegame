"""Auto-aiming turrets.

In space you basically never hit anything by pointing your whole ship at it, so in AUTO fire
control every ship gets a turret that computes the intercept (lead) point and fires on its own.
It still assumes the target keeps its current velocity, so accelerating sideways is how you dodge.
"""

from __future__ import annotations

import math
from enum import Enum, auto
from typing import TYPE_CHECKING

from pygame.math import Vector2 as Vec2

from autopilot import lead_point

if TYPE_CHECKING:
    from physics import PosVel

TURRET_SLEW_RATE = 260.0  # deg/s
ON_TARGET_TOLERANCE = 1.2  # deg
MAX_ENGAGE_TIME = 2.4  # s; don't fire if the bullet would need longer than this to arrive


class FireControl(Enum):
    """How a ship aims its guns."""

    MANUAL = auto()  # Fixed forward gun, aim by turning the ship
    AUTO = auto()  # Turret with automatic lead calculation and fire


class Turret:
    """A gun turret that turns independently of its ship's hull."""

    def __init__(self, angle: float = 0.0, slew_rate: float = TURRET_SLEW_RATE) -> None:
        """Create a turret facing `angle` degrees."""
        self.angle: float = angle
        self.slew_rate: float = slew_rate
        self.has_solution: bool = False
        self.aim_point: Vec2 | None = None  # Relative to the turret's owner
        self.time_of_flight: float | None = None

    def direction(self) -> Vec2:
        """Return the (normalized) direction the turret points in."""
        direction = Vec2(0, 0)
        direction.from_polar((1, self.angle))
        return direction

    def track(
        self,
        owner: PosVel,
        target: PosVel | None,
        projectile_speed: float,
        dt: float,
        max_time: float = MAX_ENGAGE_TIME,
    ) -> bool:
        """Turn toward the lead point of `target`. Returns whether the turret has a firing solution."""
        self.has_solution = False
        self.aim_point = None
        self.time_of_flight = None
        if target is None:
            return False
        rel_pos = target.pos_relative_to(owner)
        rel_vel = target.vel_relative_to(owner)
        solution = lead_point(rel_pos, rel_vel, projectile_speed)
        aim = rel_pos if solution is None else solution[0]
        if aim == Vec2(0, 0):
            return False
        desired_angle = math.degrees(math.atan2(aim.y, aim.x))
        diff = (desired_angle - self.angle + 180) % 360 - 180
        turn = max(-self.slew_rate * dt, min(self.slew_rate * dt, diff))
        self.angle += turn
        if solution is not None:
            self.aim_point, self.time_of_flight = solution
            self.has_solution = abs(diff - turn) < ON_TARGET_TOLERANCE and solution[1] < max_time
        return self.has_solution
