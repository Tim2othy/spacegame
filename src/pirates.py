"""Space pirates!"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ship import BulletEnemy, EnemyConfig, Faction

if TYPE_CHECKING:
    from physics import PosVel
    from pygame.math import Vector2 as Vec2

    from universe import Universe


class PirateSkiff(BulletEnemy):
    """The most basic pirate."""

    NAME = "Pirate Skiff"
    FACTION = Faction.PIRATE


PIRATE_THREAT: dict[type[BulletEnemy], int] = {PirateSkiff: 2}
"""All regular pirates, and how dangerous they are."""
PIRATE_BOSSES: list[type[BulletEnemy]] = []
"""Bosses, from easiest to hardest."""


def spawn_pirate_raid(universe: Universe, relative_to: PosVel, relative_pos: Vec2, threat: int) -> list[BulletEnemy]:
    """Spawn a group of pirates worth `threat` around a position, moving along with `relative_to`."""
    config = EnemyConfig(relative_pos=relative_pos, target_ship=universe.player_ships[0])
    return [universe.add_enemy(config, PirateSkiff, relative_to=relative_to)]
