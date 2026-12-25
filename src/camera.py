"""Class for rendering things to a surface, relative to a camera-position.

worldspace == Coordinates in space
surfacespace == Coordinates on the screen
"""

from __future__ import annotations

import math
import time
from typing import TYPE_CHECKING

import pygame
from pygame import Color, Rect
from pygame.math import Vector2 as Vec2

from physics import Pos, PosVel
from profiler import global_profiler

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence


# Both are relative to the camera's base-zoom. At the minimum, a normal ship is still about 15 pixels wide on the main
# camera. Whatever doesn't fit on screen is the hud's job: It has arrows pointing there, and a minimap.
MIN_ZOOM = 0.8
MIN_ZOOM_NARROW = 0.66  # For surfaces that are taller than they are wide, i.e. in splitscreen
MAX_ZOOM = 1.8
# These three parameters influence the main camera zoom, for the explanation asume the sun is the closest object
ZOOM_POWER = 0.97  # Smaller -> when zooming out, the sun gains screen distance more slowly, also zoom out more slow
ZOOM_ADD = 200  # Larger -> When very zoomed in the screen distance to sun will be smaller
ZOOM_MULTI = 1500  # Smaller -> Everything is zoomed out more
ZOOM_SPEED_SECONDS = 0.2  # Larger -> Zoom out more if things are moving quickly

# How quickly the camera reacts, in 1/s. Zooming out is quicker, because it reveals danger.
ZOOM_OUT_RATE = 3.5
ZOOM_IN_RATE = 1.8
LOOK_RATE = 2.0
MAX_STEP_SECONDS = 0.1

FRAMING_RANGE = 4000.0  # Subjects up to this far away fully influence the framing …
FRAMING_FADE = 3000.0  # … and their influence fades to nothing over this distance
NEAREST_OBJECT_WEIGHT = 0.4
LOOK_AMOUNT = 0.5  # How far to look towards the center of the fight
MAX_LOOK = 0.22  # Relative to the screen-size

# The target (usually the closest enemy) has to be this many pixels away from the edge, relative to the screen-size
TARGET_MARGIN = 0.07
TARGET_FADE = 1.35  # Give up on showing targets that are this many times too far away

# Shaking: `trauma` is in [0, 1], and the screen shakes proportionally to its square
TRAUMA_DECAY = 1.3  # per second
MAX_SHAKE = 0.034  # Relative to the screen-size

GLOW_LEVELS = 15
MAX_GLOW_DIAMETER = 1024
MAX_CACHED_GLOW_PIXELS = 8_000_000
_GLOW_DIAMETERS = [2, 3, 4, 5, 6, 7, 8, 10, 12, 14, 16, 20, 24, 28, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224]
_GLOW_DIAMETERS += [256, 320, 384, 448, 512, 640, 768, 896, 1024]


def cap_vector_length(vector: Vec2, max_length: float) -> Vec2:
    """Cap a vector to a maximum length while preserving direction."""
    if vector == Vec2(0, 0):
        return Vec2(0, 0)
    return vector * (min(max_length, vector.length()) / vector.length())


def spring(value: float, velocity: float, target: float, rate: float, dt: float) -> tuple[float, float]:
    """Move `value` smoothly to `target` (as a critically damped spring), and return the new value and velocity.

    This is an exact solution, so it doesn't matter how `dt` is split up:

    >>> one_step = spring(0, 0, 1, 3, 0.2)
    >>> two_steps = spring(*spring(0, 0, 1, 3, 0.1), 1, 3, 0.1)
    >>> all(abs(a - b) < 1e-9 for a, b in zip(one_step, two_steps))
    True
    """
    offset = value - target
    change = velocity + rate * offset
    decay = math.exp(-rate * dt)
    return target + (offset + change * dt) * decay, (velocity - rate * change * dt) * decay


def _smooth_noise(t: float, phase: float) -> float:
    """Return something in [-1, 1] that wobbles unpredictably, but smoothly, with `t` in seconds."""
    return (math.sin(61 * t + phase) + math.sin(97 * t + 2.3 * phase) + math.sin(37 * t + 4.1 * phase)) / 3


class _Glows:
    """Creates and caches pre-rendered glowing blobs, which are meant to be blitted additively."""

    def __init__(self) -> None:
        self._sprites: dict[tuple[int, int, bool], pygame.Surface] = {}
        self._pixels = 0
        self._masters: dict[bool, pygame.Surface] = {}
        # Maps radii in pixels to the closest diameter that we're willing to pre-render
        self._diameters = [
            min(_GLOW_DIAMETERS, key=lambda d, r=radius: abs(d - 2 * r - 1)) for radius in range(MAX_GLOW_DIAMETER // 2)
        ]

    @staticmethod
    def color_key(color: Sequence[int], intensity: float = 1.0) -> int:
        """Return a coarse version of `color * intensity`, or 0 if it's too dark to see."""
        scale = GLOW_LEVELS * intensity / 255
        r, g, b = (min(GLOW_LEVELS, int(color[i] * scale + 0.5)) for i in range(3))
        return r << 8 | g << 4 | b

    def get(self, color_key: int, radius: float, *, bubble: bool = False) -> pygame.Surface:
        """Return a sprite of roughly `radius` pixels. Its center is at half of its size."""
        if bubble:
            # The size of bubbles is much more noticeable
            diameter = max(4, min(int(radius) * 2, MAX_GLOW_DIAMETER))
        else:
            diameter = self._diameters[int(radius)] if radius < MAX_GLOW_DIAMETER // 2 else MAX_GLOW_DIAMETER
        sprite = self._sprites.get((color_key, diameter, bubble))
        return sprite or self._render(color_key, diameter, bubble=bubble)

    def _render(self, color_key: int, diameter: int, *, bubble: bool) -> pygame.Surface:
        if self._pixels > MAX_CACHED_GLOW_PIXELS:
            self._sprites.clear()
            self._pixels = 0
        if bubble not in self._masters:
            self._masters[bubble] = self._render_master(bubble=bubble)
        sprite = pygame.transform.smoothscale(self._masters[bubble], (diameter, diameter))
        color = tuple((color_key >> shift & 15) * 17 for shift in (8, 4, 0))
        if diameter < 8 and not bubble:  # noqa: PLR2004
            # Downscaling averages the bright center away
            sprite.blit(sprite.copy(), (0, 0), special_flags=pygame.BLEND_RGB_ADD)
        sprite.fill(color, special_flags=pygame.BLEND_RGB_MULT)
        self._sprites[color_key, diameter, bubble] = sprite
        self._pixels += diameter**2
        return sprite

    @staticmethod
    def _render_master(*, bubble: bool) -> pygame.Surface:
        half = 64
        master = pygame.Surface((2 * half, 2 * half), depth=32)
        for y in range(half):
            for x in range(half):
                r = math.hypot(x + 0.5, y + 0.5) / half
                if r >= 1:
                    continue
                if bubble:
                    brightness = 0.1 + 0.9 * (r / 0.93) ** 8 if r < 0.93 else (1 - r) / 0.07  # noqa: PLR2004
                else:
                    brightness = 0.6 * (1 - r) ** 2 + 0.4 * (1 - r) ** 5
                value = int(255 * min(1.0, brightness))
                for px, py in ((half + x, half + y), (half - 1 - x, half + y)):
                    master.set_at((px, py), (value, value, value))
                    master.set_at((px, 2 * half - 1 - py), (value, value, value))
        return master


glows = _Glows()
"""Global cache of glowing sprites."""


class Camera(Pos):
    """A camera with dynamic position and zoom, drawing to a fixed Surface."""

    def __init__(self, surface: pygame.Surface, tracking: PosVel, zoom: float) -> None:
        """Construct a new camera, tracking a fixed object.

        Raises a ValueError if `zoom` is not finite and strictly positive.
        Higher `zoom` = Fewer objects fit on screen,
        `zoom`==1 corresponds to 1 pixel per unit.

        If there's nothing to look at (no `nearest_object` and no `subjects`), the zoom stays constant.

        TODO: The effective `zoom` should actually be independent of screen-size.
        """
        super().__init__(tracking, Vec2(0, 0))
        self._tracking: PosVel = tracking
        if not (math.isfinite(zoom) and zoom > 0):
            raise ValueError
        self._BASE_ZOOM: float = zoom
        self._MIN_ZOOM: float = zoom * (MIN_ZOOM if surface.get_width() >= surface.get_height() else MIN_ZOOM_NARROW)
        self._zoom: float = zoom
        self._zoom_velocity: float = 0.0  # of log(zoom)
        self.nearest_object: PosVel | None = None
        self.subjects: Sequence[PosVel] = ()
        """Things that influence the zoom and what to look at, like everyone participating in the fight."""
        self.target: PosVel | None = None
        """The most important subject. If it's not too far away, it's always visible."""

        self._surface: pygame.Surface = surface
        surface_size: tuple[int, int] = surface.get_size()
        self._surface_size: Vec2 = Vec2(*surface_size)
        self._width, self._height = surface_size
        self._surface_rect: Rect = Rect((0, 0), surface_size)

        # How far the tracked object is from the center of the screen, in pixels
        self._look = Vec2(0, 0)
        self._look_velocity = Vec2(0, 0)

        self.trauma: float = 0.0
        self._shake_time: float = 0.0
        self._last_step: float | None = None

    @property
    def zoom(self) -> float:
        """The current zoom, in pixels per unit."""
        return self._zoom

    @property
    def size(self) -> Vec2:
        """The size of the screen in pixels."""
        return Vec2(self._surface_size)

    @property
    def tracking(self) -> PosVel:
        """The object that the camera follows."""
        return self._tracking

    def add_trauma(self, amount: float) -> None:
        """Shake the screen. 0.2 is barely noticeable, 1 is the maximum. The shaking calms down by itself."""
        self.trauma = max(0.0, min(1.0, self.trauma + amount))

    def _framing(self) -> tuple[float, Vec2]:
        """Return how far away the interesting things are on average, and where their center is.

        This is a weighted mean of everything interesting, instead of just the nearest object, so that
        nothing jumps if another object becomes the nearest one, or something appears far away.
        """
        weight_sum = 0.0
        distance_sum = 0.0
        center = Vec2(0, 0)

        def add(subject: PosVel, weight: float, *, fades: bool) -> Vec2:
            nonlocal weight_sum, distance_sum
            delta = subject.pos_relative_to(self._tracking)
            radius = getattr(subject, "radius", 0.0)
            distance = max(50.0, delta.length() - radius / 2)
            if fades:
                weight *= max(0.0, min(1.0, 1 - (distance - FRAMING_RANGE) / FRAMING_FADE))
            if weight == 0:
                return Vec2(0, 0)
            speed = subject.vel_relative_to(self._tracking).length()
            weight /= distance
            weight_sum += weight
            distance_sum += weight * (distance + speed * ZOOM_SPEED_SECONDS)
            return delta * weight

        for subject in self.subjects:
            center += add(subject, 1.0, fades=True)
        if self.nearest_object is not None:
            add(self.nearest_object, NEAREST_OBJECT_WEIGHT if self.subjects else 1.0, fades=False)
        if weight_sum == 0:
            return 0.0, center
        return distance_sum / weight_sum, center / weight_sum

    def _target_framing(self, target: PosVel) -> tuple[float, float]:
        """Return the zoom at which `target` just fits on screen, and how much we should care, from 0 to 1.

        Targets that are too far away get less and less important.
        """
        delta = target.pos_relative_to(self._tracking)
        # We're going to look towards the target
        reach = self._surface_size / 2 + Vec2(1, 1) * min(self._surface_size) * (0.7 * MAX_LOOK - TARGET_MARGIN)
        radius = getattr(target, "radius", 0.0)
        zoom = 1 / max((abs(delta.x) + radius) / reach.x, (abs(delta.y) + radius) / reach.y, 1e-9)
        if zoom >= self._MIN_ZOOM:
            return zoom, 1.0
        return self._MIN_ZOOM, max(0.0, 1 - math.log(self._MIN_ZOOM / zoom) / math.log(TARGET_FADE))

    def _update_framing(self, dt: float) -> None:
        """Smoothly change zoom and position so that everything interesting is visible.

        Typical values for a base-zoom of 0.5 are:
        dist =  600 and zoom =  0.9
        dist = 1000 and zoom =  0.73
        dist = 1800 and zoom =  0.45
        """
        distance, center = self._framing()
        if distance == 0:
            new_zoom = self._BASE_ZOOM
        else:
            # Inverse relationship produces sensible zooming
            new_zoom = ZOOM_MULTI * self._BASE_ZOOM / (distance**ZOOM_POWER + ZOOM_ADD)
            new_zoom = max(self._MIN_ZOOM, min(MAX_ZOOM * self._BASE_ZOOM, new_zoom))

        # Zooming feels linear if the logarithm is
        old, new = math.log(self._zoom), math.log(new_zoom)
        if self.target is not None:
            target_zoom, importance = self._target_framing(self.target)
            new += importance * min(0.0, math.log(target_zoom) - new)
            # Don't get distracted by whatever is closer
            center = center.lerp(self.target.pos_relative_to(self._tracking), importance)
        rate = ZOOM_OUT_RATE if new < old else ZOOM_IN_RATE
        old, self._zoom_velocity = spring(old, self._zoom_velocity, new, rate, dt)
        self._zoom = math.exp(old)

        new_look = cap_vector_length(center * self._zoom * LOOK_AMOUNT, MAX_LOOK * min(self._surface_size))
        look_x, velocity_x = spring(self._look.x, self._look_velocity.x, new_look.x, LOOK_RATE, dt)
        look_y, velocity_y = spring(self._look.y, self._look_velocity.y, new_look.y, LOOK_RATE, dt)
        self._look = Vec2(look_x, look_y)
        self._look_velocity = Vec2(velocity_x, velocity_y)

    def _update_shake(self, dt: float) -> Vec2:
        """Calm down, and return by how many pixels the screen is currently displaced."""
        self.trauma = max(0.0, self.trauma - TRAUMA_DECAY * dt)
        if self.trauma == 0:
            return Vec2(0, 0)
        self._shake_time += dt
        strength = MAX_SHAKE * min(self._surface_size) * self.trauma**2
        return Vec2(_smooth_noise(self._shake_time, 1.0), _smooth_noise(self._shake_time, 5.0)) * strength

    def step(self, dt: float | None = None) -> None:
        """Update the camera's position and zoom to track the object it's tracking.

        `dt` is the time since the last step. By default, that's measured using the real clock, because
        slow-motion shouldn't affect the camera. The first step immediately jumps to the ideal zoom.
        """
        now = time.perf_counter()
        if self._last_step is None:
            dt = 1000.0
        elif dt is None:
            dt = min(now - self._last_step, MAX_STEP_SECONDS)
        self._last_step = now

        self._update_framing(dt)
        # (`_look` and shake are in pixels)
        center_offset = self._look + self._update_shake(dt) - self._surface_size / 2
        self._shift(self._tracking.pos_relative_to(self) + center_offset / self._zoom)

    def sees(self, pos: Pos, radius: float = 0.0) -> bool:
        """Return whether a worldspace-circle might be visible."""
        delta = pos.pos_relative_to(self)
        reach = radius * self._zoom + 1
        x, y = delta.x * self._zoom, delta.y * self._zoom
        return -reach <= x <= self._width + reach and -reach <= y <= self._height + reach

    def _rectangle_intersects_surface(self, rect: Rect) -> bool:
        """Return whether a surfacespace-rectangle intersects the camera's surface."""
        # Inflate rect, to take care of edge-cases like zero width or height
        return self._surface_rect.colliderect(rect.inflate(1, 1))

    def _world_to_surface(self, pos: Pos) -> Vec2:
        """Transform a Pos to surfacespace."""
        return pos.pos_relative_to(self) * self._zoom

    @global_profiler.profile_method
    def start_drawing_new_frame(self) -> None:
        """Fill the camera's surface black to prepare for drawing a new frame."""
        self._surface.fill(Color("black"))

    def draw_pixel(self, color: Color, transparency: float, pos: Pos) -> None:
        """Make a worldspace-pixel at position `pos` brighter. (`transparency` = 0 is invisible, 1 is fully visible)."""
        zoom = self._zoom
        delta = pos.pos_relative_to(self)
        x = delta.x * zoom
        y = delta.y * zoom
        if 0 <= x < self._width and 0 <= y < self._height:
            r, g, b, _ = color
            self._surface.fill(
                (int(r * transparency), int(g * transparency), int(b * transparency)),
                (int(x), int(y), 1, 1),
                pygame.BLEND_RGB_ADD,
            )

    def draw_glow(
        self, color: Color, center: Pos, radius: float, intensity: float = 1.0, *, min_pixels: float = 0.0
    ) -> None:
        """Draw a soft worldspace-glow, which brightens whatever is behind it.

        Cheap for glows that aren't huge on screen. If `min_pixels` is given, the glow stays visible at any zoom.
        """
        color_key = glows.color_key(color, intensity)
        if color_key == 0 or not self.sees(center, max(radius, min_pixels / self._zoom)):
            return
        sprite = glows.get(color_key, max(radius * self._zoom, min_pixels))
        self._surface.blit(
            sprite, self._world_to_surface(center) - Vec2(sprite.get_size()) / 2, special_flags=pygame.BLEND_RGB_ADD
        )

    def draw_circle(self, color: Color, center: Pos, radius: float, width: int = 0) -> None:
        """Draw a worldspace-circle. Optional `width` arg makes a ring."""
        surfacespace_center = self._world_to_surface(center)
        surfacespace_radius = radius * self._zoom
        surfacespace_radius_vec = Vec2(surfacespace_radius, surfacespace_radius)

        # soft check for circle-surface-intersection:
        enclosing_rect = Rect(surfacespace_center - surfacespace_radius_vec, 2 * surfacespace_radius_vec)
        if self._rectangle_intersects_surface(enclosing_rect):
            pygame.draw.circle(self._surface, color, surfacespace_center, surfacespace_radius, width=width)

    def draw_ring(self, color: Color, center: Pos, radius: float) -> None:
        """Draw a hairline worldspace-circle. Much faster than `draw_circle` if it's far bigger than the screen."""
        surfacespace_center = self._world_to_surface(center)
        surfacespace_radius = radius * self._zoom
        # The ring is visible iff its radius is between the distances to the screen's closest and furthest point.
        half_size = self._surface_size / 2
        offset = surfacespace_center - half_size
        offset = Vec2(abs(offset.x), abs(offset.y))
        closest = Vec2(max(0.0, offset.x - half_size.x), max(0.0, offset.y - half_size.y)).length()
        if not closest - 1 <= surfacespace_radius <= (offset + half_size).length() + 1:
            return
        if surfacespace_radius < self._surface_size.length():
            pygame.draw.circle(self._surface, color, surfacespace_center, surfacespace_radius, width=1)
            return
        # Approximate the visible arc by a polyline.
        to_screen = half_size - surfacespace_center
        middle_angle = math.degrees(math.atan2(to_screen.y, to_screen.x))
        half_width = math.degrees(math.asin(min(1.0, half_size.length() / max(to_screen.length(), 1e-9))))
        steps = 48
        points = [
            surfacespace_center
            + Vec2(surfacespace_radius, 0).rotate(middle_angle - half_width + 2 * half_width * i / steps)
            for i in range(steps + 1)
        ]
        pygame.draw.lines(self._surface, color, closed=False, points=points)

    def draw_polygon(self, color: Color, points: Iterable[Pos]) -> None:
        """Draw a filled worldspace-polygon."""
        zoom = self._zoom
        surfacespace_points = [point.pos_relative_to(self) * zoom for point in points]
        # Soft check for point-surface-intersection:
        xs = [point.x for point in surfacespace_points]
        if max(xs) < 0 or min(xs) > self._width:
            return
        ys = [point.y for point in surfacespace_points]
        if max(ys) < 0 or min(ys) > self._height:
            return
        pygame.draw.polygon(self._surface, color, surfacespace_points)

    def draw_line(self, color: Color, start: Pos, end: Pos, thickness: float) -> None:
        """Draw a worldspace-line with a given thickness."""
        screenspace_start, screenspace_end = self._world_to_surface(start), self._world_to_surface(end)
        enclosing_rect = _get_enclosing_rect((screenspace_start, screenspace_end))
        surfacespace_thickness = thickness * self._zoom
        enclosing_rect.inflate_ip(surfacespace_thickness, surfacespace_thickness)
        if self._rectangle_intersects_surface(enclosing_rect):
            pygame.draw.line(
                self._surface, color, screenspace_start, screenspace_end, max(1, int(surfacespace_thickness))
            )

    def draw_hairline(self, color: Color, start: Pos, end: Pos) -> None:
        """Draw a worldspace-line of single-pixel-thickness."""
        screenspace_start = self._world_to_surface(start)
        screenspace_end = self._world_to_surface(end)
        clipped_line = self._surface_rect.clipline(screenspace_start, screenspace_end)
        if clipped_line:
            clipped_start, clipped_end = clipped_line
            pygame.draw.line(self._surface, color, clipped_start, clipped_end, 1)

    def draw_arrow(self, color: Color, start: Pos, direction: Vec2, size: float) -> None:
        """Draw an arrow pointing in a specific direction."""
        direction = direction.normalize()

        # Calculate dimensions
        shaft_length = size * 0.6
        shaft_width = size * 0.15
        head_width = size * 0.5

        # Create directional vectors
        shaft_vec = direction * shaft_length
        head_vec = direction * size * 1.4
        perp_vec = Vec2(-direction.y, direction.x)

        back_r = Pos(start, perp_vec * shaft_width)
        inside_r = Pos(start, shaft_vec + perp_vec * shaft_width)
        far_r = Pos(start, shaft_vec + perp_vec * head_width)
        tip = Pos(start, head_vec)
        far_l = Pos(start, shaft_vec - perp_vec * head_width)
        inside_l = Pos(start, shaft_vec - perp_vec * shaft_width)
        back_l = Pos(start, -perp_vec * shaft_width)

        # Draw the arrow as a polygon with 7 points
        self.draw_polygon(
            color,
            [back_r, inside_r, far_r, tip, far_l, inside_l, back_l],
        )

    def draw_text(self, text: str, pos: Vec2 | None, font: pygame.font.Font, color: Color) -> None:
        """Draw text at a surfacespace-position, or centered on the surface if not provided."""
        rendered = font.render(text, antialias=True, color=color)
        pos = pos or (self._surface_size - Vec2(*rendered.get_size())) / 2
        self._surface.blit(rendered, pos)


def _get_enclosing_rect(points: Iterable[Vec2]) -> Rect:
    """Get the smallest rectangle enclosing all points."""
    minx = miny = float("inf")
    maxx = maxy = float("-inf")
    for point in points:
        minx = min(minx, point.x)
        maxx = max(maxx, point.x)
        miny = min(miny, point.y)
        maxy = max(maxy, point.y)
    return Rect((minx, miny), (maxx - minx, maxy - miny))
