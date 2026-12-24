"""Decides what happens: Which enemies appear when, and when the game is won."""

from __future__ import annotations

import random
from typing import TYPE_CHECKING

from pygame.math import Vector2 as Vec2

from events import ShipDestroyed
from ship import BulletEnemy, EnemyConfig, Faction, MissileEnemy, PlayerShip, RocketEnemy
from systems import System

if TYPE_CHECKING:
    from universe import Universe


class Director(System):
    """Base class for game modes. Keeps score."""

    def __init__(self, universe: Universe) -> None:
        """Create a director for `universe`, which should already contain its players."""
        super().__init__(universe)
        universe.events.subscribe(ShipDestroyed, self.on_ship_destroyed)

    def on_ship_destroyed(self, event: ShipDestroyed) -> None:
        """Count kills and notice defeat."""
        stats = self.universe.stats
        if isinstance(event.ship, PlayerShip):
            stats.outcome = "defeat"
        elif event.killer is not None and event.killer.faction == Faction.PLAYER:
            stats.kills += 1
            stats.score += event.ship.SCORE_VALUE

    def random_position(self, min_distance: float, max_distance: float) -> Vec2:
        """Return a random position relative to the star."""
        vec = Vec2(0, 0)
        vec.from_polar((random.uniform(min_distance, max_distance), random.uniform(0, 360)))
        return vec


class ClassicDirector(Director):
    """The original game: One enemy of each type."""

    def __init__(self, universe: Universe) -> None:
        """Spawn all enemies."""
        super().__init__(universe)
        star_size = universe.star.radius if universe.star else 300
        for enemy in (BulletEnemy, RocketEnemy, MissileEnemy):
            pos = self.random_position(star_size * 3 + 100, star_size * 7 + 100)
            target = random.choice(universe.player_ships)
            universe.add_enemy(EnemyConfig(relative_pos=pos, target_ship=target), enemy)

    def step(self, dt: float) -> None:
        """Notice victory."""
        if self.universe.stats.outcome is None and not self.universe.enemies_of_players():
            self.universe.stats.outcome = "victory"


def create_director(universe: Universe, mode: str) -> Director:
    """Create the director for a `GameMode`'s value."""
    # TODO: Implement the other modes
    return ClassicDirector(universe)
