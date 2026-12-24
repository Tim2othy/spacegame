"""More types of enemies."""

from __future__ import annotations

from ship import BulletEnemy, MissileEnemy, RocketEnemy

ENEMY_THREAT: dict[type[BulletEnemy], int] = {BulletEnemy: 2, RocketEnemy: 3, MissileEnemy: 4}
"""All regular enemies, and how dangerous they are. Directors spend a budget on this."""
