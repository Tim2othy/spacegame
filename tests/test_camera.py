from pygame import Surface
from pygame.math import Vector2 as Vec2

from camera import Camera, CameraFocus
from physics import Disk, PosVel

ORIGIN = PosVel._new_origin_and_only_use_this_if_you_really_know_what_you_are_doing()


def test_zoom_decreases_with_distance_to_surface() -> None:
    planet = Disk(ORIGIN, Vec2(0, 0), Vec2(0, 0), 1000)
    zooms = []
    for dist in (1010, 1500, 5000, 50_000):
        ship = PosVel(ORIGIN, Vec2(dist, 0), Vec2(0, 0))
        camera = Camera(Surface((200, 100)), ship)
        zooms.append(camera.target_zoom(CameraFocus(nearest=planet, frame=None, combat=None)))
    assert zooms == sorted(zooms, reverse=True)


def test_speed_zooms_out() -> None:
    frame = PosVel(ORIGIN, Vec2(0, 0), Vec2(0, 0))
    slow = Camera(Surface((200, 100)), PosVel(ORIGIN, Vec2(0, 0), Vec2(10, 0)))
    fast = Camera(Surface((200, 100)), PosVel(ORIGIN, Vec2(0, 0), Vec2(3000, 0)))
    focus = CameraFocus(nearest=None, frame=frame, combat=None)
    assert fast.target_zoom(focus) < slow.target_zoom(focus)


def test_combat_keeps_enemy_in_view() -> None:
    ship = PosVel(ORIGIN, Vec2(0, 0), Vec2(0, 0))
    enemy = PosVel(ORIGIN, Vec2(4000, 0), Vec2(0, 0))
    camera = Camera(Surface((1700, 1000)), ship)
    camera.zoom = camera.target_zoom(CameraFocus(nearest=None, frame=None, combat=enemy))
    camera.recenter()
    assert camera.is_on_surface(enemy)


def test_zoom_is_smooth() -> None:
    planet = Disk(ORIGIN, Vec2(0, 0), Vec2(0, 0), 1000)
    ship = PosVel(ORIGIN, Vec2(1100, 0), Vec2(0, 0))
    camera = Camera(Surface((200, 100)), ship)
    focus = CameraFocus(nearest=planet, frame=None, combat=None)
    target = camera.target_zoom(focus)
    camera.zoom = start = target / 10
    camera.update(1 / 60, focus)
    assert start < camera.zoom < target, "One frame moves part of the way, not all of it"


def test_minimap_shows_more() -> None:
    ship = PosVel(ORIGIN, Vec2(0, 0), Vec2(0, 0))
    main = Camera(Surface((400, 300)), ship)
    main.zoom = 0.5
    mini = Camera(Surface((100, 100)), ship)
    mini.follow_minimap(main)
    assert mini.view_radius() > main.view_radius() * 3
