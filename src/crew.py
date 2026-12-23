"""Crew members, their spacewalks (EVA), and what happens when you accelerate while they're outside.

The dilemma this models:
- Crew inside can patch the hull, but only while the main engine is off.
- Crew outside (EVA) repair much faster and can fix structural damage, but they hold on by hand.
  Fire the engine and they get thrown off. They then drift at the velocity the ship had when they let go.
- Bringing them back in goes through a single airlock, one at a time, which takes a while.

Gravity is not felt: the ship and the crew fall together. Only engine thrust (and collisions) count.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import TYPE_CHECKING

from pygame import Color

from physics import Disk

if TYPE_CHECKING:
    from pygame.math import Vector2 as Vec2

    from camera import Camera
    from physics import PosVel

AIRLOCK_TIME = 2.5  # Seconds for one crew member to cycle through the airlock
EVA_GRIP_ACCEL = 60.0  # Accelerations above this drain a crew member's grip
EVA_MAX_SPIN = 140.0  # deg/s; spinning faster than this also drains grip
GRIP_RANGE = (1.2, 2.0)  # Grip capacity. At full thrust (~250) grip drains ~4/s, i.e. a short tap is survivable.
LIFE_SUPPORT = 90.0  # Seconds a crew member survives adrift in their suit

INTERNAL_REPAIR_RATE = 0.5  # Hull per second per crew member inside
EVA_REPAIR_RATE = 2.0  # Hull (and structure) per second per crew member outside

CREW_NAMES = [
    "Ada", "Bram", "Cleo", "Dov", "Esme", "Finn", "Gus", "Hana", "Ivo", "Juno", "Kit", "Lev",
    "Mira", "Nils", "Oona", "Pax", "Rhea", "Sol", "Tove", "Uma", "Vik", "Wren", "Yara", "Zed",
]  # fmt: skip

ADRIFT_COLOR = Color(255, 170, 60)


class CrewState(Enum):
    """Where a crew member is."""

    INSIDE = auto()
    EXITING = auto()  # In the airlock, on the way out
    EVA = auto()  # Outside, on the hull, repairing
    ENTERING = auto()  # In the airlock, on the way in
    ADRIFT = auto()  # Thrown off the ship, floating in space
    DEAD = auto()


@dataclass(eq=False)
class CrewMember:
    """A single crew member."""

    name: str
    state: CrewState = CrewState.INSIDE
    timer: float = 0.0
    max_grip: float = field(default_factory=lambda: random.uniform(*GRIP_RANGE))
    grip: float = 0.0
    hull_angle: float = field(default_factory=lambda: random.uniform(0, 360))
    wander_speed: float = field(default_factory=lambda: random.uniform(-40, 40))

    def __post_init__(self) -> None:
        """Start with full grip."""
        self.grip = self.max_grip

    @property
    def alive(self) -> bool:
        """Whether the crew member is still alive."""
        return self.state != CrewState.DEAD

    @property
    def aboard(self) -> bool:
        """Whether the crew member is on (or in) the ship."""
        return self.state in {CrewState.INSIDE, CrewState.EXITING, CrewState.EVA, CrewState.ENTERING}


class CrewSystem:
    """The crew of one ship, including the airlock queue."""

    def __init__(self, size: int) -> None:
        """Create a crew of `size` people with random names."""
        names = random.sample(CREW_NAMES, k=min(size, len(CREW_NAMES)))
        self.members: list[CrewMember] = [CrewMember(name) for name in names]
        self.eva_ordered: bool = False

    def count(self, *states: CrewState) -> int:
        """Count the crew members in any of `states`."""
        return sum(1 for m in self.members if m.state in states)

    @property
    def inside(self) -> int:
        """Crew members inside the ship (not in the airlock)."""
        return self.count(CrewState.INSIDE)

    @property
    def outside(self) -> int:
        """Crew members working on the hull."""
        return self.count(CrewState.EVA)

    @property
    def aboard(self) -> int:
        """Crew members on or in the ship."""
        return sum(1 for m in self.members if m.aboard)

    @property
    def everyone_inside(self) -> bool:
        """Whether nobody is outside or in the airlock."""
        return self.count(CrewState.EXITING, CrewState.EVA, CrewState.ENTERING) == 0

    def airlock_member(self) -> CrewMember | None:
        """Return the crew member currently cycling through the airlock, if any."""
        for m in self.members:
            if m.state in {CrewState.EXITING, CrewState.ENTERING}:
                return m
        return None

    def add_member(self) -> CrewMember:
        """Hire a new crew member."""
        taken = {m.name for m in self.members}
        free = [n for n in CREW_NAMES if n not in taken] or CREW_NAMES
        member = CrewMember(random.choice(free))
        self.members.append(member)
        return member

    def remove_dead(self) -> None:
        """Forget about dead crew members."""
        self.members = [m for m in self.members if m.alive]

    def toggle_eva(self) -> bool:
        """Order everyone (except one, who stays at the controls) out, or call everyone back in.

        Returns whether EVA is now ordered.
        """
        self.eva_ordered = not self.eva_ordered
        return self.eva_ordered

    def recall(self) -> None:
        """Call everyone back inside."""
        self.eva_ordered = False

    def _stays_inside(self) -> int:
        """How many crew stay inside during EVA: one stays at the controls, unless they're alone."""
        return 1 if self.aboard > 1 else 0

    def _advance_airlock(self, dt: float) -> None:
        member = self.airlock_member()
        if member is not None:
            if member.state == CrewState.EXITING and not self.eva_ordered:
                # Changed our mind before the outer door opened: just step back in.
                member.state = CrewState.ENTERING
                member.timer = AIRLOCK_TIME - member.timer
            member.timer -= dt
            if member.timer <= 0:
                member.state = CrewState.EVA if member.state == CrewState.EXITING else CrewState.INSIDE
                member.grip = member.max_grip
            return

        if self.eva_ordered:
            if self.inside > self._stays_inside():
                nxt = next(m for m in self.members if m.state == CrewState.INSIDE)
                nxt.state = CrewState.EXITING
                nxt.timer = AIRLOCK_TIME
        else:
            outside = [m for m in self.members if m.state == CrewState.EVA]
            if outside:
                outside[0].state = CrewState.ENTERING
                outside[0].timer = AIRLOCK_TIME

    def update(
        self, dt: float, engine_acceleration: float, angular_velocity: float, *, jolted: bool
    ) -> list[CrewMember]:
        """Advance the airlock and check whether anyone on the hull loses their grip.

        Returns the crew members that got thrown off during this step.
        """
        self._advance_airlock(dt)

        stress = 0.0
        if engine_acceleration > EVA_GRIP_ACCEL:
            stress += engine_acceleration / EVA_GRIP_ACCEL
        if abs(angular_velocity) > EVA_MAX_SPIN:
            stress += abs(angular_velocity) / EVA_MAX_SPIN

        thrown: list[CrewMember] = []
        for member in self.members:
            if member.state == CrewState.EVA:
                member.hull_angle += member.wander_speed * dt
                if jolted:
                    member.grip = 0.0
                elif stress > 0:
                    member.grip -= stress * dt
                else:
                    member.grip = min(member.max_grip, member.grip + 0.5 * dt)
                if member.grip <= 0:
                    member.state = CrewState.ADRIFT
                    thrown.append(member)
        if thrown:
            self.eva_ordered = False  # Crew overboard: everyone else back inside
        return thrown

    def kill_random_outside(self, probability: float) -> list[CrewMember]:
        """Each crew member on the hull dies with `probability` (e.g. when the ship is hit). Returns the dead."""
        dead = []
        for member in self.members:
            if member.state == CrewState.EVA and random.random() < probability:
                member.state = CrewState.DEAD
                dead.append(member)
        return dead

    def grip_fraction(self) -> float:
        """Lowest grip among crew members outside, as a fraction (1.0 if nobody is outside)."""
        grips = [m.grip / m.max_grip for m in self.members if m.state == CrewState.EVA]
        return min(grips, default=1.0)


class FloatingCrew(Disk):
    """A crew member drifting through space after being thrown off their ship."""

    RADIUS = 3.0

    def __init__(
        self,
        relative_to: PosVel,
        relative_pos: Vec2,
        relative_vel: Vec2,
        member: CrewMember,
        owner: PosVel,
    ) -> None:
        """Create a drifting crew member, relative to their ship."""
        super().__init__(relative_to, relative_pos, relative_vel, self.RADIUS, Color("white"))
        self.member = member
        self.owner = owner
        self.life_support: float = LIFE_SUPPORT
        self.age: float = 0.0
        self.name = f"{member.name} (adrift)"
        self.blink: float = random.random()

    def step(self, dt: float) -> None:
        """Drift and use up oxygen."""
        super().step(dt)
        self.blink = (self.blink + dt) % 1.0
        self.age += dt
        self.life_support -= dt
        if self.life_support <= 0:
            self.member.state = CrewState.DEAD

    @property
    def alive(self) -> bool:
        """Whether there's still oxygen left."""
        return self.member.state == CrewState.ADRIFT

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a tiny astronaut with a blinking suit light."""
        scale = camera.cosmetic_scale(self.radius, 3)
        camera.draw_circle(color or self.color, self, self.radius * scale)
        if self.blink < 0.5:  # noqa: PLR2004
            camera.draw_glow(ADRIFT_COLOR, self, self.radius * scale * 4)
