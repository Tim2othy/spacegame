"""Contracts: reasons to fly somewhere and come back.

- COURIER: carry cargo from one friendly station to another. Both ends are friendly, so you can
  burn (almost) all your fuel and have a tug catch you. An express bonus rewards exactly that.
- SALVAGE: fetch cargo from a wreck at a neutral site (nobody catches you there: you have to brake
  yourself to pick it up), then bring it to any friendly station.
- RESCUE: like salvage, but the survivor's life support runs out.
- BOUNTY: destroy pirates near a planet.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import TYPE_CHECKING

from pygame import Color
from pygame.math import Vector2 as Vec2

from physics import Disk, Pos

if TYPE_CHECKING:
    from camera import Camera
    from physics import PosVel
    from ship import PlayerShip, Ship
    from stations import Station

CARGO_COLOR = Color(255, 205, 90)
POD_COLOR = Color(235, 240, 250)
PICKUP_DISTANCE = 35.0  # Max distance between hulls to grab a pickup
PICKUP_SPEED = 35.0  # Max relative speed to grab a pickup
SURVIVOR_LIFE_SUPPORT = (170.0, 260.0)

STARTING_CREDITS = 150
MAX_CREW = 6


class PickupKind(Enum):
    """What's floating out there."""

    CARGO = auto()
    SURVIVOR = auto()


class Pickup(Disk):
    """Something to collect by matching velocity with it: a cargo container or an escape pod."""

    RADIUS = 8.0

    def __init__(
        self, relative_to: PosVel, relative_pos: Vec2, relative_vel: Vec2, kind: PickupKind, name: str
    ) -> None:
        """Create a pickup."""
        super().__init__(relative_to, relative_pos, relative_vel, self.RADIUS, CARGO_COLOR)
        self.kind = kind
        self.name = name
        self.collected = False
        self.life_support: float | None = (
            random.uniform(*SURVIVOR_LIFE_SUPPORT) if kind == PickupKind.SURVIVOR else None
        )
        self.angular_velocity = random.uniform(-40, 40)
        self._blink = random.random()

    @property
    def alive(self) -> bool:
        """Survivors die when life support runs out; cargo lasts forever."""
        return self.life_support is None or self.life_support > 0

    def step(self, dt: float) -> None:
        """Drift, tumble, blink."""
        super().step(dt)
        self._blink = (self._blink + dt) % 1.2
        if self.life_support is not None:
            self.life_support -= dt

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a tumbling crate or an escape pod, with a beacon."""
        s = self.radius * camera.cosmetic_scale(self.radius, 5)
        forward = Vec2(1, 0).rotate(self.angle) * s
        side = Vec2(-forward.y, forward.x)
        if self.kind == PickupKind.CARGO:
            corners = [forward + side, forward - side, -forward - side, -forward + side]
            camera.draw_polygon((color or CARGO_COLOR).lerp(Color("black"), 0.3), [Pos(self, c) for c in corners])
            camera.draw_polygon(color or CARGO_COLOR, [Pos(self, c * 0.6) for c in corners])
            beacon = CARGO_COLOR
        else:
            capsule = [forward * 1.4, forward * 0.6 + side * 0.7, -forward + side * 0.7, -forward - side * 0.7,
                       forward * 0.6 - side * 0.7]  # fmt: skip
            camera.draw_polygon(color or POD_COLOR, [Pos(self, c) for c in capsule])
            beacon = Color(255, 150, 60)
        if self._blink < 0.35:  # noqa: PLR2004
            camera.draw_glow(beacon, self, s * 4.5)


def can_collect(ship: Ship, pickup: Pickup) -> bool:
    """Whether `ship` is close enough to `pickup` and has matched its velocity."""
    return (
        ship.surface_distance_to(pickup) < PICKUP_DISTANCE
        and pickup.vel_relative_to(ship).length_squared() < PICKUP_SPEED**2
    )


class ContractKind(Enum):
    """Types of contracts."""

    COURIER = auto()
    SALVAGE = auto()
    RESCUE = auto()
    BOUNTY = auto()


class ContractState(Enum):
    """Lifecycle of a contract."""

    OFFERED = auto()
    ACTIVE = auto()
    COMPLETE = auto()
    FAILED = auto()


@dataclass(eq=False)
class Contract:
    """A job offered at a station."""

    kind: ContractKind
    issuer: Station
    title: str
    reward: int
    bonus: int = 0
    bonus_time: float | None = None  # Finish within this many seconds for the bonus
    destination: Station | None = None  # Courier destination
    site: Disk | None = None  # Planet near which a salvage/rescue/bounty happens
    site_name: str = ""
    pickup: Pickup | None = None
    targets: list[Ship] = field(default_factory=list)
    state: ContractState = ContractState.OFFERED
    elapsed: float = 0.0
    cargo_aboard: bool = False

    def summary(self) -> str:
        """One-line description for the station menu."""
        bonus = f"  +{self.bonus} if < {self.bonus_time:.0f}s" if self.bonus and self.bonus_time else ""
        return f"{self.title}: {self.reward} cr{bonus}"

    def payout(self) -> int:
        """Reward right now, including a bonus if we're fast enough."""
        on_time = self.bonus_time is not None and self.elapsed <= self.bonus_time
        return self.reward + (self.bonus if on_time else 0)


class Career:
    """A player's money, contract and upgrades."""

    def __init__(self, player: PlayerShip, credits_: int = STARTING_CREDITS) -> None:
        """Start a career for `player`."""
        self.player = player
        self.credits: int = credits_
        self.contract: Contract | None = None
        self.completed: int = 0
        self.failed: int = 0
        self.earned: int = 0
        self.upgrades: dict[str, int] = {"tank": 0, "engine": 0, "hull": 0}

    # -- contract progress -------------------------------------------------
    def accept(self, contract: Contract) -> None:
        """Make `contract` the active contract."""
        contract.state = ContractState.ACTIVE
        contract.elapsed = 0.0
        contract.cargo_aboard = contract.kind == ContractKind.COURIER
        self.contract = contract

    def abandon(self) -> Contract | None:
        """Drop the active contract."""
        contract, self.contract = self.contract, None
        if contract is not None:
            contract.state = ContractState.FAILED
            if contract.pickup is not None:
                contract.pickup.collected = True
        return contract

    def objective(self) -> tuple[PosVel | None, str]:
        """Where to go next, and what to do there."""
        c = self.contract
        if c is None:
            return None, "Dock at a station to take a contract"
        match c.kind:
            case ContractKind.COURIER:
                assert c.destination is not None  # noqa: S101
                return c.destination, f"Deliver cargo to {c.destination.name}"
            case ContractKind.SALVAGE | ContractKind.RESCUE if not c.cargo_aboard:
                verb = "Recover the escape pod" if c.kind == ContractKind.RESCUE else "Recover the cargo"
                return c.pickup, f"{verb} near {c.site_name} (match velocity)"
            case ContractKind.SALVAGE | ContractKind.RESCUE:
                return None, "Bring it to any friendly station"
            case ContractKind.BOUNTY:
                alive = [t for t in c.targets if t.alive]
                return (alive[0] if alive else None), f"Destroy pirates near {c.site_name} ({len(alive)} left)"
        return None, ""

    def update(self, dt: float) -> list[str]:
        """Advance the active contract. Returns messages for the player."""
        c = self.contract
        if c is None:
            return []
        c.elapsed += dt
        messages: list[str] = []
        if c.kind in {ContractKind.SALVAGE, ContractKind.RESCUE} and not c.cargo_aboard and c.pickup is not None:
            if not c.pickup.alive:
                messages.append("Contract failed: the survivor's life support ran out.")
                self._fail()
            elif can_collect(self.player, c.pickup):
                c.cargo_aboard = True
                c.pickup.collected = True
                what = "Survivor" if c.kind == ContractKind.RESCUE else "Cargo"
                messages.append(f"{what} aboard. Bring it to any friendly station.")
        elif c.kind == ContractKind.BOUNTY and c.targets and not any(t.alive for t in c.targets):
            messages.append(self._complete())
        return messages

    def on_docked(self, station: Station) -> list[str]:
        """Deliver cargo when the player docks, if this is the right place."""
        c = self.contract
        if c is None or not c.cargo_aboard:
            return []
        if c.kind == ContractKind.COURIER and c.destination is not station:
            return []
        return [self._complete()]

    def _complete(self) -> str:
        c = self.contract
        assert c is not None  # noqa: S101
        pay = c.payout()
        bonus = " (express bonus!)" if pay > c.reward else ""
        self.credits += pay
        self.earned += pay
        self.completed += 1
        c.state = ContractState.COMPLETE
        self.contract = None
        return f"Contract complete: +{pay} cr{bonus}"

    def _fail(self) -> None:
        if self.contract is not None:
            self.contract.state = ContractState.FAILED
        self.contract = None
        self.failed += 1

    # -- shipyard ----------------------------------------------------------
    def shop(self) -> list[tuple[str, int | None]]:
        """Items for sale: (label, price or None if unavailable)."""
        ship = self.player
        crew = ship.crew.aboard
        return [
            (f"Fuel tank  +1000 dv   ({ship.max_fuel:.0f})", 180 * (1 + self.upgrades["tank"])),
            (f"Engine     +15% thrust ({ship.max_acceleration():.0f})", 220 * (1 + self.upgrades["engine"])),
            (f"Armor      +25 hull   ({ship.max_health:.0f})", 180 * (1 + self.upgrades["hull"])),
            (f"Hire crew            ({crew}/{MAX_CREW})", 120 if crew < MAX_CREW else None),
        ]

    def buy(self, index: int) -> str:
        """Buy shop item `index`. Returns a message."""
        items = self.shop()
        if not 0 <= index < len(items):
            return ""
        label, price = items[index]
        if price is None:
            return "Not available."
        if self.credits < price:
            return f"Not enough credits ({price} cr needed)."
        self.credits -= price
        ship = self.player
        if index == 0:
            self.upgrades["tank"] += 1
            ship.max_fuel += 1000
            ship.fuel += 1000
        elif index == 1:
            self.upgrades["engine"] += 1
            ship.thrust_multiplier *= 1.15
        elif index == 2:  # noqa: PLR2004
            self.upgrades["hull"] += 1
            ship.max_health += 25
            ship.max_repair_health += 25
            ship.health += 25
        else:
            member = ship.crew.add_member()
            return f"Hired {member.name}. -{price} cr"
        return f"Bought {label.split('(')[0].strip()}. -{price} cr"


def self_sufficient_time(distance: float, delta_v: float, acceleration: float) -> float:
    """Travel time if you cruise at half your delta-v and brake yourself (no tug).

    >>> round(self_sufficient_time(30000, 4000, 250), 1)
    23.0
    """
    cruise = delta_v / 2
    if distance < cruise**2 / acceleration:
        return 2 * math.sqrt(distance / acceleration)
    return distance / cruise + cruise / acceleration
