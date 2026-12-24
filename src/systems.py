"""Base class for pluggable parts of a universe."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from camera import Camera
    from ship import PlayerShip
    from universe import Universe


class System:
    """Something that adds behavior to a universe, without the universe knowing about it.

    Subscribe to `universe.events` in the constructor if you need to react to something.
    """

    def __init__(self, universe: Universe) -> None:
        """Create a system for `universe`. Add it with `universe.add_system`."""
        self.universe = universe

    def step(self, dt: float) -> None:
        """Run logic. Called once per universe-step, after physics and collisions."""

    def draw_background(self, camera: Camera, *, minimap: bool) -> None:
        """Draw things behind all of the universe's objects."""

    def draw(self, camera: Camera, *, minimap: bool) -> None:
        """Draw things in front of the universe's objects."""

    def draw_hud(self, camera: Camera, player: PlayerShip) -> None:
        """Draw surfacespace-things, on top of everything else, for the camera following `player`."""
