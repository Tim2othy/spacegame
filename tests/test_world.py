import random

import pygame
import pytest

from world import GameOptions, build_world


class FakeKeys:
    def __init__(self, *pressed: int) -> None:
        self.pressed = set(pressed)

    def __getitem__(self, key: int) -> bool:
        return key in self.pressed


@pytest.mark.parametrize("small", [True, False])
def test_arrow_up_flies_off_from_the_start(small: bool) -> None:  # noqa: FBT001
    """Default controls are the arrow keys, and holding UP right away undocks and flies away from home."""
    random.seed(5)
    universe, players, _ = build_world(GameOptions(small=small))
    player = players[0]
    home = player.docked_to
    assert home is not None
    for _ in range(240):  # 2 seconds
        universe.handle_input(FakeKeys(pygame.K_UP))
        universe.step(1 / 120)
    assert player.docked_to is None
    assert player.alive
    assert player.health == player.max_health, "Flying off must not crash into the station"
    assert player.distance_to(home) > home.radius + 150


def test_enemies_have_player_weapons() -> None:
    random.seed(5)
    universe, players, _ = build_world(GameOptions(career=False))
    enemy = universe.enemy_ships[0]
    assert enemy._SHIP_GUN_COOLDOWN == players[0]._SHIP_GUN_COOLDOWN
    assert enemy._TURRET_COOLDOWN == players[0]._TURRET_COOLDOWN
    assert enemy.max_health == players[0].max_health
