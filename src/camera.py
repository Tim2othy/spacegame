"""Class for rendering things to a surface, relative to a camera-position.

worldspace == Coordinates in space
surfacespace == Coordinates on the screen
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pygame
from pygame import Color, Rect
from pygame.math import Vector2 as Vec2

import graphics
from physics import Disk, Pos, PosVel
from profiler import global_profiler

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence


SCREEN_SIZE = pygame.math.Vector2(1700, 1000)
MINIMAP_SIZE = pygame.math.Vector2(220, 220)

MIN_ZOOM = 0.04
MAX_ZOOM = 1.1
# These three parameters influence the main camera zoom, for the explanation asume the sun is the closest object.
# `dist` is the distance to the *surface* of the nearest body, so big and small bodies behave the same.
ZOOM_POWER = 0.78  # Smaller -> when zooming out, the sun gains screen distance more slowly, also zoom out more slow
ZOOM_ADD = 210  # Larger -> When very zoomed in the screen distance to sun will be smaller
ZOOM_MULTI = 120  # Smaller -> Everything is zoomed out more
# The constants above were tuned on a 1000 pixel high window. Other window/viewport sizes show the same
# worldspace-area, so splitscreen and the minimap don't change what you can see.
REFERENCE_HALF_HEIGHT = SCREEN_SIZE.y / 2

LOOKAHEAD_TIME = 1.6  # Seconds of travel (relative to the local frame) that always fit on screen
COMBAT_MARGIN = 1.35  # Keep the nearest hostile on screen with this much margin
LEAD_TIME = 0.45  # Shift the view ahead by this many seconds of relative velocity
MAX_LEAD_FRACTION = 0.3  # ... but by at most this fraction of the view
ZOOM_OUT_TIME = 0.35  # Time constants for smoothing (seconds). Zooming out is faster, so you're not blindsided.
ZOOM_IN_TIME = 0.9
LEAD_SMOOTH_TIME = 0.7
MIN_ZOOM_BIAS = -1.5  # Mouse wheel bias, in powers of two. Negative = zoom in.
MAX_ZOOM_BIAS = 4.0
MINIMAP_RANGE = 6.0  # The minimap shows this many times as far as the main view

HUGE_CIRCLE_PX = 6000  # Circles larger than this are drawn as visible arcs only


def cap_vector_length(vector: Vec2, max_length: float) -> Vec2:
    """Cap a vector to a maximum length while preserving direction."""
    if vector == Vec2(0, 0):
        return Vec2(0, 0)
    return vector * (min(max_length, vector.length()) / vector.length())


def _smoothing(dt: float, time_constant: float) -> float:
    """Fraction to move toward a target this frame, for frame-rate independent exponential smoothing."""
    if time_constant <= 0:
        return 1.0
    return 1 - math.exp(-dt / time_constant)


@dataclass
class CameraFocus:
    """What the camera should keep in view.

    Attributes:
        nearest: The nearest body; its surface stays on screen (zoom formula above)
        frame: The local reference frame; speed relative to it decides the look-ahead
        combat: A hostile ship that should stay on screen

    """

    nearest: Disk | None = None
    frame: PosVel | None = None
    combat: PosVel | None = None


class Camera(Pos):
    """A camera with dynamic position and zoom, drawing to a fixed Surface."""

    def __init__(self, surface: pygame.Surface, tracking: PosVel) -> None:
        """Construct a new camera, tracking a fixed object.

        Higher `zoom` = Fewer objects fit on screen,
        `zoom`==1 corresponds to 1 pixel per unit.
        """
        super().__init__(tracking, Vec2(0, 0))
        self.tracking: PosVel = tracking
        self.zoom: float = 0.4
        self.zoom_bias: float = 0.0
        self._lead = Vec2(0, 0)

        self._surface: pygame.Surface = surface
        surface_size: tuple[int, int] = surface.get_size()
        self._surface_size: Vec2 = Vec2(*surface_size)
        self._surface_rect: Rect = Rect((0, 0), surface_size)

        # Parallax background: integrated in pixels, relative to `background_anchor` (usually the sun)
        self.starfield: graphics.Starfield | None = None
        self.background_anchor: Pos | None = None
        self.bg_offset = Vec2(0, 0)
        self._last_anchor_delta: Vec2 | None = None

        self.recenter()

    @property
    def surface(self) -> pygame.Surface:
        """The surface this camera draws to."""
        return self._surface

    @property
    def size(self) -> Vec2:
        """Size of the surface in pixels."""
        return Vec2(self._surface_size)

    @property
    def _view_scale(self) -> float:
        return min(self._surface_size) / 2 / REFERENCE_HALF_HEIGHT

    def center(self) -> Pos:
        """Return the worldspace-point at the center of the surface."""
        return Pos(self, self._surface_size / (2.0 * self.zoom))

    def view_radius(self) -> float:
        """Worldspace-distance from the center to the nearest edge of the surface."""
        return min(self._surface_size) / 2 / self.zoom

    def target_zoom(self, focus: CameraFocus | None) -> float:
        """Return the zoom the camera is heading for, given what should be in view."""
        zoom = MAX_ZOOM
        if focus is not None:
            if focus.nearest is not None:
                dist = max(0.0, self.tracking.distance_to(focus.nearest) - focus.nearest.radius)
                zoom = ZOOM_MULTI / (dist**ZOOM_POWER + ZOOM_ADD)
            if focus.frame is not None:
                lookahead = self.tracking.vel_relative_to(focus.frame).length() * LOOKAHEAD_TIME
                if lookahead > 0:
                    zoom = min(zoom, REFERENCE_HALF_HEIGHT / lookahead)
            if focus.combat is not None:
                dist = self.tracking.distance_to(focus.combat) * COMBAT_MARGIN
                if dist > 0:
                    zoom = min(zoom, REFERENCE_HALF_HEIGHT / dist)
        zoom = max(MIN_ZOOM, min(MAX_ZOOM, zoom))
        return zoom * self._view_scale * 2 ** (-self.zoom_bias)

    def adjust_zoom_bias(self, steps: float) -> None:
        """Zoom out (positive) or in (negative) on top of the automatic zoom."""
        self.zoom_bias = max(MIN_ZOOM_BIAS, min(MAX_ZOOM_BIAS, self.zoom_bias + steps))

    def update(self, dt: float, focus: CameraFocus | None = None) -> None:
        """Smoothly update zoom and position to follow the tracked object."""
        target = self.target_zoom(focus)
        time_constant = ZOOM_OUT_TIME if target < self.zoom else ZOOM_IN_TIME
        log_zoom = math.log(self.zoom)
        log_zoom += (math.log(target) - log_zoom) * _smoothing(dt, time_constant)
        self.zoom = math.exp(log_zoom)

        lead_goal = Vec2(0, 0)
        if focus is not None and focus.frame is not None:
            lead_goal = cap_vector_length(
                self.tracking.vel_relative_to(focus.frame) * LEAD_TIME, self.view_radius() * MAX_LEAD_FRACTION
            )
        self._lead += (lead_goal - self._lead) * _smoothing(dt, LEAD_SMOOTH_TIME)
        self.recenter()

    def recenter(self) -> None:
        """Center the view on the tracked object (plus look-ahead), keeping the current zoom."""
        self._shift(self.tracking.pos_relative_to(self) + self._lead - self._surface_size / (2.0 * self.zoom))
        self._update_background_offset()

    def follow_minimap(self, main_camera: Camera) -> None:
        """Center on the tracked object, showing `MINIMAP_RANGE` times as far as `main_camera`."""
        self.zoom = (min(self._surface_size) / 2) / (main_camera.view_radius() * MINIMAP_RANGE)
        self._lead = Vec2(0, 0)
        self.recenter()

    def _update_background_offset(self) -> None:
        if self.background_anchor is None:
            return
        anchor_delta = self.center().pos_relative_to(self.background_anchor)
        if self._last_anchor_delta is not None:
            self.bg_offset += (anchor_delta - self._last_anchor_delta) * self.zoom
        self._last_anchor_delta = anchor_delta

    def _rectangle_intersects_surface(self, rect: Rect) -> bool:
        """Return whether a surfacespace-rectangle intersects the camera's surface."""
        # Inflate rect, to take care of edge-cases like zero width or height
        return self._surface_rect.colliderect(rect.inflate(1, 1))

    def world_to_surface(self, pos: Pos) -> Vec2:
        """Transform a Pos to surfacespace."""
        return pos.pos_relative_to(self) * self.zoom

    _world_to_surface = world_to_surface

    def is_on_surface(self, pos: Pos, margin: float = 0) -> bool:
        """Whether `pos` is visible on the surface (with a margin in pixels, negative = inset)."""
        p = self.world_to_surface(pos)
        return -margin <= p.x <= self._surface_size.x + margin and -margin <= p.y <= self._surface_size.y + margin

    def cosmetic_scale(self, world_radius: float, min_px: float) -> float:
        """Factor to draw something larger than it is, so it stays at least `min_px` pixels big.

        Purely cosmetic, collisions still use the real size.
        """
        px = world_radius * self.zoom
        return 1.0 if px >= min_px or px <= 0 else min_px / px

    @global_profiler.profile_method
    def start_drawing_new_frame(self) -> None:
        """Clear the camera's surface and draw the parallax background."""
        if self.starfield is not None:
            self.starfield.draw(self._surface, self.bg_offset)
        else:
            self._surface.fill(graphics.SPACE_BLACK)

    def draw_pixel(self, color: Color, transparency: float, pos: Pos) -> None:
        """Draw a worldspace-pixel at position `pos`."""
        surfacepoint = self._world_to_surface(pos)
        if self._surface_rect.collidepoint(surfacepoint):
            position = (int(surfacepoint.x), int(surfacepoint.y))
            old_color = self._surface.get_at(position)
            new_color = old_color.lerp(color, transparency)
            self._surface.set_at(position, new_color)

    def draw_particle(self, color: Color, alpha: float, pos: Pos, size: float) -> None:
        """Draw a fading particle. Particles of worldspace-radius `size` are drawn as small dots."""
        radius_px = size * self.zoom
        if radius_px < 1.0:
            self.draw_pixel(color, alpha, pos)
            return
        center = self._world_to_surface(pos)
        if self._surface_rect.inflate(radius_px * 2, radius_px * 2).collidepoint(center):
            dim = Color(int(color.r * alpha), int(color.g * alpha), int(color.b * alpha))
            pygame.draw.circle(self._surface, dim, center, radius_px)

    def draw_circle(self, color: Color, center: Pos, radius: float, width: int = 0) -> None:
        """Draw a worldspace-circle. Optional `width` arg makes a ring (width is in pixels)."""
        surfacespace_center = self._world_to_surface(center)
        surfacespace_radius = radius * self.zoom
        surfacespace_radius_vec = Vec2(surfacespace_radius, surfacespace_radius)

        # soft check for circle-surface-intersection:
        enclosing_rect = Rect(surfacespace_center - surfacespace_radius_vec, 2 * surfacespace_radius_vec)
        if not self._rectangle_intersects_surface(enclosing_rect):
            return
        if surfacespace_radius > HUGE_CIRCLE_PX:
            self._draw_huge_circle(color, surfacespace_center, surfacespace_radius, width)
            return
        pygame.draw.circle(self._surface, color, surfacespace_center, surfacespace_radius, width=width)

    def _draw_huge_circle(self, color: Color, center: Vec2, radius: float, width: int) -> None:
        """Draw only the part of an enormous circle that can be on screen. pygame is slow with these."""
        screen_center = self._surface_size / 2
        half_diagonal = self._surface_size.length() / 2
        to_screen = screen_center - center
        dist = to_screen.length()
        if dist - radius > half_diagonal or (width > 0 and radius - dist > half_diagonal):
            return  # Entirely off screen, or (for rings) the screen is entirely inside
        if width == 0 and dist + half_diagonal < radius:
            self._surface.fill(color)
            return
        base_angle = math.atan2(to_screen.y, to_screen.x)
        spread = min(math.pi, 1.6 * half_diagonal / radius)
        n = 48
        arc = [
            center + Vec2(math.cos(a), math.sin(a)) * radius
            for a in (base_angle - spread + 2 * spread * i / n for i in range(n + 1))
        ]
        if width == 0:
            # Close the arc with a point deep inside the circle, behind the screen.
            outward = to_screen / dist if dist > 0 else Vec2(1, 0)
            arc.append(center + outward * (radius - 4 * half_diagonal))
            pygame.draw.polygon(self._surface, color, arc)
        else:
            pygame.draw.lines(self._surface, color, False, arc, width)  # noqa: FBT003

    def draw_polygon(self, color: Color, points: Iterable[Pos]) -> None:
        """Draw a filled worldspace-polygon."""
        surfacespace_points = list(map(self._world_to_surface, points))
        # Soft check for point-surface-intersection:
        enclosing_rect = _get_enclosing_rect(surfacespace_points)
        if self._rectangle_intersects_surface(enclosing_rect):
            pygame.draw.polygon(self._surface, color, surfacespace_points)

    def draw_line(self, color: Color, start: Pos, end: Pos, thickness: float) -> None:
        """Draw a worldspace-line with a given (worldspace) thickness."""
        screenspace_start, screenspace_end = self._world_to_surface(start), self._world_to_surface(end)
        enclosing_rect = _get_enclosing_rect((screenspace_start, screenspace_end))
        surfacespace_thickness = max(1, thickness * self.zoom)
        enclosing_rect.inflate_ip(surfacespace_thickness, surfacespace_thickness)
        if self._rectangle_intersects_surface(enclosing_rect):
            pygame.draw.line(self._surface, color, screenspace_start, screenspace_end, int(surfacespace_thickness))

    def draw_segment(self, color: Color, start: Pos, end: Pos, width_px: int = 1) -> None:
        """Draw a line between two worldspace-points with a fixed width in pixels."""
        clipped = self._surface_rect.clipline(self._world_to_surface(start), self._world_to_surface(end))
        if clipped:
            pygame.draw.line(self._surface, color, clipped[0], clipped[1], width_px)

    def draw_hairline(self, color: Color, start: Pos, end: Pos) -> None:
        """Draw a worldspace-line of single-pixel-thickness."""
        self.draw_segment(color, start, end, 1)

    def draw_polyline(self, color: Color, points: Sequence[Pos], width_px: int = 1) -> None:
        """Draw connected line segments between worldspace-points."""
        if len(points) < 2:  # noqa: PLR2004
            return
        surfacespace_points = [self._world_to_surface(p) for p in points]
        if self._rectangle_intersects_surface(_get_enclosing_rect(surfacespace_points)):
            pygame.draw.lines(self._surface, color, False, surfacespace_points, width_px)  # noqa: FBT003

    def draw_tracer(self, color: Color, head: Pos, streak: Vec2) -> None:
        """Draw a bullet tracer: a bright head with a tail of worldspace-length `streak` behind it."""
        head_px = self._world_to_surface(head)
        tail_px = head_px - streak * self.zoom
        if (head_px - tail_px).length_squared() < 9:  # noqa: PLR2004
            direction = streak.normalize() if streak.length_squared() > 0 else Vec2(1, 0)
            tail_px = head_px - direction * 3
        clipped = self._surface_rect.clipline(tail_px, head_px)
        if clipped:
            dim = Color(color).lerp(Color(0, 0, 0), 0.45)
            pygame.draw.line(self._surface, dim, clipped[0], clipped[1], 2)
            pygame.draw.line(self._surface, color, (tail_px + head_px) / 2, head_px, 1)
            if self._surface_rect.collidepoint(head_px):
                self._surface.set_at((int(head_px.x), int(head_px.y)), Color(255, 255, 255))

    def draw_glow(self, color: Color, center: Pos, radius: float, *, min_px: float = 0) -> None:
        """Additively draw a soft glow of worldspace-radius `radius` (at least `min_px` pixels)."""
        radius_px = max(min_px, radius * self.zoom)
        if radius_px < 1:
            return
        center_px = self._world_to_surface(center)
        if not self._surface_rect.inflate(radius_px * 2, radius_px * 2).collidepoint(center_px):
            return
        if radius_px > max(self._surface_size) * 1.5:
            return  # The glow would cover everything; skip it rather than scaling a giant sprite
        sprite = graphics.glow_sprite((color.r, color.g, color.b), int(radius_px * 2))
        self._surface.blit(
            sprite, center_px - Vec2(sprite.get_size()) / 2, special_flags=pygame.BLEND_RGB_ADD
        )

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
    if not all(map(math.isfinite, (minx, miny, maxx, maxy))):
        return Rect(0, 0, 0, 0)
    # Clamp, so pygame doesn't overflow on absurd coordinates
    limit = 1e8
    minx, maxx = max(-limit, minx), min(limit, maxx)
    miny, maxy = max(-limit, miny), min(limit, maxy)
    return Rect((minx, miny), (maxx - minx, maxy - miny))
