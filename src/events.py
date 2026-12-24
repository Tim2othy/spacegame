"""Things that happen in a universe, and a way to hear about them.

Systems (sounds, effects, hud, director, …) subscribe to events instead of the
universe having to know about all of them.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pygame import Color

if TYPE_CHECKING:
    from physics import Body, Disk, PosVel
    from projectiles import Bullet
    from ship import PlayerShip, Ship


@dataclass
class ShipDestroyed:
    """A ship lost all of its health. `killer` is None for suicides, crashes, etc."""

    ship: Ship
    killer: Ship | None


@dataclass
class ShipSpawned:
    """An AI-ship entered the universe."""

    ship: Ship


@dataclass
class ProjectileHit:
    """A projectile hit a ship."""

    ship: Ship
    projectile: Bullet


@dataclass
class ShotFired:
    """A ship fired a projectile."""

    ship: Ship
    projectile: Bullet


@dataclass
class ShipBounced:
    """A ship bounced off of something (`other` is a ship, planet, star or body)."""

    ship: Ship
    other: Disk
    damage: float


@dataclass
class BodyDestroyed:
    """A destructible body (asteroid, mine, …) was destroyed."""

    body: Body
    killer: Ship | None


@dataclass
class Explosion:
    """An explosion with an area of effect. `source` still exists, don't modify it."""

    source: PosVel
    radius: float
    color: Color = field(default_factory=lambda: Color("orange"))


@dataclass
class Boosted:
    """A ship used its boost."""

    ship: Ship


@dataclass
class PickupCollected:
    """A player collected a pickup."""

    player: PlayerShip
    name: str
    color: Color = field(default_factory=lambda: Color("white"))


@dataclass
class Message:
    """Text to be shown to the player(s). `big` messages are announcements, like "WAVE 3"."""

    text: str
    color: Color = field(default_factory=lambda: Color("white"))
    seconds: float = 4.0
    big: bool = False


class EventBus:
    """Calls subscribers whenever an event of a type gets emitted."""

    def __init__(self) -> None:
        """Create an event bus without any subscribers."""
        self._handlers: dict[type, list[Callable[[Any], None]]] = {}

    def subscribe[E](self, event_type: type[E], handler: Callable[[E], None]) -> None:
        """Call `handler` with every event of (exactly) type `event_type`."""
        self._handlers.setdefault(event_type, []).append(handler)

    def emit(self, event: object) -> None:
        """Immediately call all handlers subscribed to `event`'s type."""
        for handler in self._handlers.get(type(event), ()):
            handler(event)


@dataclass
class GameStats:
    """Progress of the current game. Written by the director, read by the hud."""

    score: int = 0
    kills: int = 0
    wave: int = 0
    combo: int = 0
    objective: str = ""
    outcome: str | None = None
    """None while the game is running, otherwise "victory" or "defeat"."""
