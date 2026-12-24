"""Ships allied to the player: The navy, wingmen, and merchants."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ship import BulletEnemy, EnemyConfig, Faction

if TYPE_CHECKING:
    from physics import PosVel
    from pygame.math import Vector2 as Vec2

    from universe import Universe


class NavyFighter(BulletEnemy):
    """The most basic navy ship."""

    NAME = "Navy Fighter"
    FACTION = Faction.NAVY


class MerchantShip(BulletEnemy):
    """An unarmed freighter that needs protection."""

    NAME = "Merchant"
    FACTION = Faction.NAVY


NAVY_THREAT: dict[type[BulletEnemy], int] = {NavyFighter: 2}
"""All fighting navy-ships, and how dangerous they are."""


def spawn_navy_squad(universe: Universe, relative_to: PosVel, relative_pos: Vec2, threat: int) -> list[BulletEnemy]:
    """Spawn a group of navy-ships worth `threat` around a position, moving along with `relative_to`."""
    config = EnemyConfig(relative_pos=relative_pos, target_ship=universe.player_ships[0])
    return [universe.add_enemy(config, NavyFighter, relative_to=relative_to)]


def spawn_convoy(universe: Universe, relative_to: PosVel, relative_pos: Vec2, merchants: int) -> list[MerchantShip]:
    """Spawn a group of merchants."""
    config = EnemyConfig(relative_pos=relative_pos, target_ship=universe.player_ships[0])
    return [universe.add_enemy(config, MerchantShip, relative_to=relative_to) for _ in range(merchants)]
