"""Heads-up display: ship status, navigation, contracts, radar, markers and messages.

All readouts are relative: speeds are measured against a target or the local frame, never "absolute".
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

import pygame
from pygame import Color, Rect, Surface
from pygame.math import Vector2 as Vec2

import graphics as g
from autopilot import lead_point
from camera import Camera
from crew import CrewState as CS  # noqa: N817
from crew import FloatingCrew
from missions import ContractKind, Pickup
from physics import GRAVITATIONAL_CONSTANT, Disk, Pos, PosVel
from ship import BULLET_RELEASE_SPEED, BulletEnemy, PlayerShip
from stations import COMM_RANGE, DOCK_SPEED, Station, Tug, TugState
from weapons import FireControl

if TYPE_CHECKING:
    from universe import Universe
    from world import Director, GameOptions

MIN_LABELLED_PLANET_PX = 4  # Planets smaller than this on screen get no name label
RADAR_RANGE = 30_000.0  # Hostiles further away aren't shown
TRAJECTORY_HORIZON = 30.0
TRAJECTORY_STEP = 0.15
TRAJECTORY_REFRESH = 0.25
MESSAGE_LIFETIME = 9.0


class MessageLog:
    """Recent messages, fading out."""

    def __init__(self) -> None:
        """Create an empty log."""
        self.entries: list[list] = []  # [text, color, age]

    def add(self, text: str, color: Color) -> None:
        """Add a message (duplicates of the latest message just refresh it)."""
        if self.entries and self.entries[-1][0] == text:
            self.entries[-1][2] = 0.0
            return
        self.entries.append([text, color, 0.0])
        self.entries = self.entries[-7:]

    def update(self, dt: float) -> None:
        """Age messages."""
        for entry in self.entries:
            entry[2] += dt
        self.entries = [e for e in self.entries if e[2] < MESSAGE_LIFETIME]

    def draw(self, surface: Surface, bottomleft: Vec2, size: int) -> None:
        """Draw the log upwards from `bottomleft`."""
        y = bottomleft.y
        for text, color, age in reversed(self.entries):
            fade = max(0.0, min(1.0, (MESSAGE_LIFETIME - age) / 2))
            col = Color(color).lerp(g.SPACE_BLACK, 1 - fade)
            rect = g.blit_text(surface, text, (bottomleft.x, y), size, col, anchor="bottomleft")
            y -= rect.height + 2


def predict_path(ship: PosVel, frame: Disk, star: Disk | None) -> tuple[list[Vec2], bool]:
    """Future positions of a coasting `ship`, relative to `frame`, under the gravity of `star` and `frame`.

    Returns (positions relative to frame, whether the path ends in an impact).
    """
    gm_star = GRAVITATIONAL_CONSTANT * star.mass if star is not None else 0.0
    gm_frame = GRAVITATIONAL_CONSTANT * frame.mass if frame is not star else 0.0
    reference = star if star is not None else frame
    p = ship.pos_relative_to(reference)
    v = ship.vel_relative_to(reference)
    fp = frame.pos_relative_to(reference)
    fv = frame.vel_relative_to(reference)
    points: list[Vec2] = []
    dt = TRAJECTORY_STEP
    for _ in range(int(TRAJECTORY_HORIZON / dt)):
        acc = Vec2(0, 0)
        if gm_star and star is not None:
            r2 = max(p.length_squared(), 1.0)
            acc -= p * (gm_star / (r2 * math.sqrt(r2)))
            if p.length_squared() < star.radius**2:
                return points, True
        if gm_frame:
            d = fp - p
            r2 = max(d.length_squared(), 1.0)
            acc += d * (gm_frame / (r2 * math.sqrt(r2)))
            if r2 < frame.radius**2:
                return points, True
            fr2 = max(fp.length_squared(), 1.0)
            fv -= fp * (gm_star / (fr2 * math.sqrt(fr2))) * dt
            fp += fv * dt
        v += acc * dt
        p += v * dt
        points.append(p - fp)
    return points, False


class Hud:
    """The HUD for one player and their camera."""

    def __init__(  # noqa: PLR0913
        self,
        camera: Camera,
        player: PlayerShip,
        universe: Universe,
        director: Director,
        options: GameOptions,
        *,
        compact: bool = False,
    ) -> None:
        """Create a HUD drawing onto `camera`'s surface."""
        self.camera = camera
        self.player = player
        self.universe = universe
        self.director = director
        self.options = options
        self.compact = compact
        self.surface = camera.surface
        w, h = self.surface.get_size()
        mini = 170 if compact else 220
        self.minimap_rect = Rect(w - mini - 12, 12, mini, mini)
        self._nav_rect = Rect(0, h - 108, w, 96)  # Updated when the NAV panel is drawn
        self.minimap_camera = Camera(self.surface.subsurface(self.minimap_rect), player)
        self.log = MessageLog()
        self.show_help = False
        self.menu_buttons: list[tuple[Rect, int]] = []  # Clickable station-menu rows: (rect on our surface, number)
        self._trajectory: list[Vec2] = []
        self._trajectory_frame: Disk | None = None
        self._trajectory_impact = False
        self._trajectory_timer = 0.0
        self._last_health = player.health
        self._hit_flash = 0.0
        self._time = 0.0
        self.text = 13 if compact else 15

    # -- targets -------------------------------------------------------------------
    def _valid(self, obj: PosVel | None) -> bool:
        u = self.universe
        if obj is None:
            return False
        if isinstance(obj, BulletEnemy):
            return obj in u.enemy_ships
        if isinstance(obj, Tug):
            return obj in u.friendly_ships
        if isinstance(obj, Pickup):
            return obj in u.pickups
        if isinstance(obj, FloatingCrew):
            return obj in u.floating_crew
        return True

    def objective(self) -> tuple[PosVel | None, str]:
        """Return the career objective as (target, text)."""
        career = self.player.career
        if career is None or not self.options.career:
            hostiles = self.universe.hostiles()
            if hostiles:
                nearest = min(hostiles, key=lambda e: e.distance_squared_to(self.player))
                return nearest, f"Destroy all hostiles ({len(hostiles)} left)"
            return None, "Sector clear"
        return career.objective()

    def nav_target(self) -> PosVel | None:
        """Return the selected target, else the objective, else the nearest friendly station."""
        if self._valid(self.player.nav_target):
            return self.player.nav_target
        self.player.nav_target = None
        target, _ = self.objective()
        if target is not None:
            return target
        if self.universe.stations:
            return min(self.universe.stations, key=lambda s: s.distance_squared_to(self.player))
        return self.universe.nearest_body(self.player)

    def _target_candidates(self) -> list[PosVel]:
        p = self.player
        objective, _ = self.objective()
        candidates: list[PosVel] = []
        if objective is not None:
            candidates.append(objective)
        candidates += sorted(self.universe.stations, key=lambda s: s.distance_squared_to(p))
        candidates += sorted(
            (e for e in self.universe.hostiles() if e.distance_squared_to(p) < RADAR_RANGE**2),
            key=lambda e: e.distance_squared_to(p),
        )
        candidates += [f for f in self.universe.floating_crew if f.owner is p]
        tug = self.universe.tug_for(p)
        if tug is not None:
            candidates.append(tug)
        body = self.universe.nearest_body(p)
        if body is not None and body not in candidates:
            candidates.append(body)
        unique: list[PosVel] = []
        for c in candidates:
            if c not in unique:
                unique.append(c)
        return unique

    def cycle_target(self) -> None:
        """Select the next target."""
        candidates = self._target_candidates()
        if not candidates:
            return
        current = self.nav_target()
        ix = candidates.index(current) if current in candidates else -1
        self.player.nav_target = candidates[(ix + 1) % len(candidates)]
        self.log.add(f"Target: {self.player.nav_target.name}", g.HUD_CYAN)

    # -- update ----------------------------------------------------------------------
    def update(self, dt: float) -> None:
        """Advance timers, refresh the trajectory prediction."""
        self._time += dt
        self.log.update(dt)
        if self.player.health < self._last_health - 0.5:
            self._hit_flash = 0.35
        self._last_health = self.player.health
        self._hit_flash = max(0.0, self._hit_flash - dt)
        self._trajectory_timer -= dt
        if self._trajectory_timer <= 0:
            self._trajectory_timer = TRAJECTORY_REFRESH
            frame = self.universe.dominant_body(self.player)
            if frame is not None and self.player.alive and self.player.docked_to is None:
                self._trajectory, self._trajectory_impact = predict_path(self.player, frame, self.universe.star)
                self._trajectory_frame = frame
            else:
                self._trajectory, self._trajectory_frame = [], None

    # -- drawing ---------------------------------------------------------------------
    def draw(self, fps: float) -> None:
        """Draw everything."""
        self._draw_trajectory()
        self._draw_labels()
        if self.player.alive:
            self._draw_velocity_markers()
            self._draw_lead_pip()
        self._draw_offscreen_markers()
        self._draw_hit_vignette()
        self._draw_ship_panel()
        self._draw_nav_panel()
        self._draw_contract_panel()
        self._draw_minimap()
        self._draw_warnings()
        w, h = self.surface.get_size()
        self.log.draw(self.surface, Vec2(16, h - (122 if not self.compact else 150)), self.text)
        self.menu_buttons = []
        if isinstance(self.player.docked_to, Station) and self.player.career is not None and self.options.career:
            self._draw_station_menu(self.player.docked_to)
        g.blit_text(self.surface, f"{fps:.0f} fps", (w - 10, h - 8), 12, g.HUD_MUTED, anchor="bottomright")
        if self.show_help:
            self._draw_help()

    def _draw_trajectory(self) -> None:
        frame = self._trajectory_frame
        if frame is None or not self._trajectory:
            return
        cam = self.camera
        n = len(self._trajectory)
        step = 2
        for i in range(0, n, step):
            fade = 1 - i / n
            color = g.TRAJECTORY.lerp(g.SPACE_BLACK, 1 - 0.85 * fade)
            pos = cam.world_to_surface(Pos(frame, self._trajectory[i]))
            if cam.is_on_surface(Pos(frame, self._trajectory[i]), 2):
                pygame.draw.circle(self.surface, color, pos, 1.5 if i % 10 else 2.2)
        if self._trajectory_impact:
            end = cam.world_to_surface(Pos(frame, self._trajectory[-1]))
            for d in (Vec2(6, 6), Vec2(6, -6)):
                pygame.draw.line(self.surface, g.HUD_BAD, end - d, end + d, 2)

    def _place_label(self, placed: list[Rect], text: str, pos: Vec2, color: Color) -> None:
        """Draw a small label at `pos`, shifted down past labels that were already placed."""
        rect = Rect(0, 0, *g.font(12).size(text))
        rect.topleft = (round(pos.x), round(pos.y))
        for _ in range(6):
            hit = rect.collidelist(placed)
            if hit < 0:
                break
            rect.top = placed[hit].bottom + 1
        placed.append(rect)
        g.blit_text(self.surface, text, rect.topleft, 12, color)

    def _draw_labels(self) -> None:  # noqa: C901
        cam = self.camera
        placed: list[Rect] = []
        for station in self.universe.stations:
            if cam.is_on_surface(station, 40):
                p = cam.world_to_surface(station)
                r = max(10, station.radius * cam.zoom)
                g.blit_text(self.surface, station.name, (p.x, p.y + r + 6), 13, g.FRIENDLY, anchor="midtop")
        for planet in self.universe.planets:
            r = planet.radius * cam.zoom
            if r > MIN_LABELLED_PLANET_PX and cam.is_on_surface(planet, r):
                p = cam.world_to_surface(planet)
                g.blit_text(self.surface, planet.name, (p.x, p.y + r + 4), 12, g.HUD_MUTED, anchor="midtop")
        for enemy in self.universe.hostiles():
            if cam.is_on_surface(enemy, 10):
                p = cam.world_to_surface(enemy)
                self._place_label(placed, enemy.name, Vec2(p.x + 12, p.y - 18), g.HOSTILE)
                frac = max(0.0, enemy.health / enemy.max_health)
                pygame.draw.rect(self.surface, g.HOSTILE.lerp(g.SPACE_BLACK, 0.6), (p.x + 12, p.y - 4, 30, 3))
                pygame.draw.rect(self.surface, g.HOSTILE, (p.x + 12, p.y - 4, 30 * frac, 3))
        for pickup in self.universe.pickups:
            if cam.is_on_surface(pickup, 10):
                p = cam.world_to_surface(pickup)
                label = pickup.name
                if pickup.life_support is not None:
                    label += f"  O2 {g.format_time(pickup.life_support)}"
                self._place_label(placed, label, Vec2(p.x + 10, p.y - 16), g.HUD_GOLD)
        for floating in self.universe.floating_crew:
            if cam.is_on_surface(floating, 10):
                p = cam.world_to_surface(floating)
                text = f"{floating.member.name}  O2 {g.format_time(floating.life_support)}"
                self._place_label(placed, text, Vec2(p.x + 8, p.y - 14), g.HUD_WARN)

        target = self.nav_target()
        if target is not None and cam.is_on_surface(target):
            p = cam.world_to_surface(target)
            radius = target.radius if isinstance(target, Disk) else 0
            half = max(12, radius * cam.zoom + 6)
            pulse = 0.5 + 0.5 * math.sin(self._time * 5)
            g.draw_brackets(self.surface, p, half + 2 * pulse, g.HUD_GOLD)

    def _reference_velocity(self) -> tuple[Vec2, str] | None:
        target = self.nav_target()
        if target is None:
            return None
        return self.player.vel_relative_to(target), target.name

    def _draw_velocity_markers(self) -> None:
        """Prograde/retrograde markers relative to the target: point retrograde and burn to match velocity."""
        ref = self._reference_velocity()
        if ref is None:
            return
        rel_vel, _ = ref
        if rel_vel.length_squared() < 25:  # noqa: PLR2004
            return
        center = self.camera.world_to_surface(self.player)
        direction = rel_vel.normalize()
        dist = 46 if not self.compact else 38
        pro = center + direction * dist
        retro = center - direction * dist
        pygame.draw.circle(self.surface, g.HUD_GOLD, pro, 6, 1)
        for k in (0, 90, 270):
            tick = direction.rotate(k)
            pygame.draw.line(self.surface, g.HUD_GOLD, pro + tick * 6, pro + tick * 10, 1)
        pygame.draw.circle(self.surface, g.HUD_GOLD.lerp(g.SPACE_BLACK, 0.3), retro, 6, 1)
        for d in (Vec2(4, 4), Vec2(4, -4)):
            pygame.draw.line(self.surface, g.HUD_GOLD.lerp(g.SPACE_BLACK, 0.3), retro - d, retro + d, 1)

    def _draw_lead_pip(self) -> None:
        """MANUAL fire control: show where to aim to hit the nearest enemy."""
        p = self.player
        target = p.gun_target or p.closest_enemy
        if p.fire_control != FireControl.MANUAL or target is None or p.distance_to(target) > 8000:  # noqa: PLR2004
            return
        solution = lead_point(target.pos_relative_to(p), target.vel_relative_to(p), BULLET_RELEASE_SPEED)
        if solution is None:
            return
        pos = self.camera.world_to_surface(Pos(p, solution[0]))
        pygame.draw.circle(self.surface, g.HOSTILE, pos, 7, 1)
        pygame.draw.line(self.surface, g.HOSTILE, pos - Vec2(10, 0), pos - Vec2(4, 0), 1)
        pygame.draw.line(self.surface, g.HOSTILE, pos + Vec2(10, 0), pos + Vec2(4, 0), 1)
        aim_line_end = self.camera.world_to_surface(Pos(p, p.forward * p.distance_to(target)))
        pygame.draw.line(
            self.surface, g.HOSTILE.lerp(g.SPACE_BLACK, 0.6), self.camera.world_to_surface(p), aim_line_end, 1
        )

    def _offscreen_items(self) -> list[tuple[PosVel, Color, str]]:
        p = self.player
        items: list[tuple[PosVel, Color, str]] = []
        target = self.nav_target()
        if target is not None:
            items.append((target, g.HUD_GOLD, target.name))
        items.extend(
            (station, g.FRIENDLY, station.name if station.is_home else "")
            for station in self.universe.stations
            if station is not target
        )
        items.extend(
            (enemy, g.HOSTILE, "")
            for enemy in self.universe.hostiles()
            if enemy is not target and enemy.distance_squared_to(p) < RADAR_RANGE**2
        )
        items.extend(
            (floating, g.HUD_WARN, floating.member.name)
            for floating in self.universe.floating_crew
            if floating.owner is p and floating is not target
        )
        tug = self.universe.tug_for(p)
        if tug is not None and tug is not target:
            items.append((tug, g.FRIENDLY, "tug"))
        return items

    def _draw_offscreen_markers(self) -> None:
        cam = self.camera
        size = cam.size
        margin = 28
        # Markers live on an inset rectangle that stays clear of the NAV panel at the bottom
        inset = Rect(margin, margin, size.x - 2 * margin, self._nav_rect.top - 2 * margin)
        center = Vec2(inset.center)
        placed: list[Rect] = []
        for obj, color, label in self._offscreen_items():
            if cam.is_on_surface(obj, -margin):
                continue
            pos = cam.world_to_surface(obj)
            direction = pos - center
            if direction.length_squared() == 0:
                continue
            sx = (inset.width / 2) / abs(direction.x) if direction.x else math.inf
            sy = (inset.height / 2) / abs(direction.y) if direction.y else math.inf
            if min(sx, sy) >= 1:
                continue  # On screen but behind the NAV panel
            edge = center + direction * min(sx, sy)
            d = direction.normalize()
            tip = edge + d * 10
            side = Vec2(-d.y, d.x)
            pygame.draw.polygon(self.surface, color, [tip, edge - d * 4 + side * 7, edge - d * 4 - side * 7])
            dist = g.format_distance(self.player.distance_to(obj))
            text = f"{label} {dist}".strip()
            text_rect = Rect(0, 0, *g.font(12).size(text))
            text_rect.center = (round(edge.x - d.x * 22), round(edge.y - d.y * 22))
            if text_rect.collidelist(placed) < 0:  # Contacts in the same direction share one label
                placed.append(text_rect)
                g.blit_text(self.surface, text, text_rect.center, 12, color, anchor="center")

    def _draw_hit_vignette(self) -> None:
        if self._hit_flash <= 0:
            return
        w, h = self.surface.get_size()
        alpha = int(140 * self._hit_flash / 0.35)
        overlay = Surface((w, h), pygame.SRCALPHA)
        thickness = 40
        color = (255, 40, 30, alpha)
        for rect in (Rect(0, 0, w, thickness), Rect(0, h - thickness, w, thickness), Rect(0, 0, thickness, h),
                     Rect(w - thickness, 0, thickness, h)):  # fmt: skip
            overlay.fill(color, rect)
        self.surface.blit(overlay, (0, 0))

    def _draw_ship_panel(self) -> None:  # noqa: C901, PLR0912, PLR0915
        p = self.player
        t = self.text
        width = 290 if self.compact else 330
        rect = Rect(12, 12, width, 178 if not self.compact else 166)
        g.draw_panel(self.surface, rect, f"{p.name.upper()} // SHIP")
        x0 = rect.x + 14
        bar_x = rect.x + 78
        bar_w = rect.width - 78 - 70
        y = rect.y + 26

        # Hull
        hull_frac = max(0.0, p.health) / p.max_health
        limit = p.max_repair_health / p.max_health
        hull_color = g.HUD_GOOD if hull_frac > 0.6 else (g.HUD_WARN if hull_frac > 0.3 else g.HUD_BAD)  # noqa: PLR2004
        g.blit_text(self.surface, "HULL", (x0, y), t, g.HUD_MUTED)
        g.draw_bar(self.surface, Rect(bar_x, y + 3, bar_w, 10), hull_frac, hull_color, limit=limit)
        hull_text = "INV" if p.invincible else f"{max(0, p.health):.0f}/{p.max_health:.0f}"
        g.blit_text(self.surface, hull_text, (rect.right - 12, y), t, g.HUD_TEXT, anchor="topright")
        y += 22

        # Fuel, measured in delta-v
        fuel_frac = p.fuel / p.max_fuel if p.max_fuel else 0
        fuel_color = g.HUD_CYAN if fuel_frac > 0.25 else (g.HUD_WARN if fuel_frac > 0.1 else g.HUD_BAD)  # noqa: PLR2004
        g.blit_text(self.surface, "FUEL", (x0, y), t, g.HUD_MUTED)
        g.draw_bar(self.surface, Rect(bar_x, y + 3, bar_w, 10), fuel_frac, fuel_color)
        g.blit_text(self.surface, f"{p.fuel:.0f} dv", (rect.right - 12, y), t, g.HUD_TEXT, anchor="topright")
        y += 22

        # Crew
        g.blit_text(self.surface, "CREW", (x0, y), t, g.HUD_MUTED)
        cx = bar_x + 6
        for member in p.crew.members:
            center = Vec2(cx, y + 8)
            if member.state == CS.INSIDE:
                pygame.draw.circle(self.surface, g.HUD_CYAN, center, 5)
            elif member.state in {CS.EXITING, CS.ENTERING}:
                pygame.draw.circle(self.surface, g.HUD_WARN, center, 5, 1)
                frac = 1 - max(0.0, member.timer) / 2.5
                pygame.draw.circle(self.surface, g.HUD_WARN, center, 2 + 3 * frac)
            elif member.state == CS.EVA:
                pygame.draw.circle(self.surface, Color("white"), center, 5)
                grip = member.grip / member.max_grip
                if grip < 1:
                    pygame.draw.arc(
                        self.surface, g.HUD_BAD, Rect(center.x - 8, center.y - 8, 16, 16), 0, 2 * math.pi * grip, 2
                    )
            elif member.state == CS.ADRIFT:
                if int(self._time * 3) % 2:
                    pygame.draw.circle(self.surface, g.HUD_WARN, center, 5)
                pygame.draw.circle(self.surface, g.HUD_WARN, center, 5, 1)
            cx += 16
        crew = p.crew
        parts = [f"{crew.inside} in"]
        if crew.outside:
            parts.append(f"{crew.outside} EVA")
        adrift = crew.count(CS.ADRIFT)
        if adrift:
            parts.append(f"{adrift} adrift")
        g.blit_text(self.surface, "  ".join(parts), (cx + 6, y), t - 1, g.HUD_TEXT)
        y += 24

        # Status
        status, color = self._status_line()
        g.blit_text(self.surface, status, (x0, y), t - 1, color)
        y += 20

        # Weapons
        if p.fire_control == FireControl.AUTO:
            if not p.can_fire_turret():
                weapons, wcolor = "AUTO TURRET: UNMANNED (crew on EVA)", g.HUD_WARN
            elif p.weapons_free:
                lock = f"  LOCK {p.gun_target.name}" if p.gun_target is not None else ""
                weapons, wcolor = f"AUTO TURRET: WEAPONS FREE{lock}", g.HUD_GOOD
            else:
                weapons, wcolor = "AUTO TURRET: HOLD FIRE", g.HUD_WARN
        else:
            weapons, wcolor = "MANUAL GUN: aim with the ship, lead marker shows where", g.HUD_MUTED
        g.blit_text(self.surface, weapons, (x0, y), t - 2, wcolor)
        y += 20
        boost = "ready" if p.boost_cooldown_timer <= 0 else f"{p.boost_cooldown_timer:.1f}s"
        flares = "ready" if p.flare_cooldown_timer <= 0 else f"{p.flare_cooldown_timer:.1f}s"
        g.blit_text(self.surface, f"BOOST {boost}   FLARES {flares}", (x0, y), t - 2, g.HUD_MUTED)

    def _status_line(self) -> tuple[str, Color]:  # noqa: PLR0911
        p = self.player
        if not p.alive:
            return "SHIP DESTROYED", g.HUD_BAD
        if isinstance(p.docked_to, Station):
            return f"DOCKED at {p.docked_to.name}: refuel + repair", g.FRIENDLY
        if isinstance(p.docked_to, Tug):
            return "UNDER TOW (thrust to release)", g.FRIENDLY
        damaged = p.health < p.max_health - 0.5 or p.max_repair_health < p.max_health - 0.5
        if p.engine_acceleration > 0:
            return ("ENGINE BURN: repairs paused" if damaged else "ENGINE BURN"), g.HUD_WARN
        if p.repair_rate > 0.01:  # noqa: PLR2004
            kind = "EVA" if p.crew.outside else "INTERNAL"
            return f"{kind} REPAIR +{p.repair_rate:.1f}/s", g.HUD_GOOD
        if damaged and p.max_repair_health - p.health < 0.5 and not p.crew.outside:  # noqa: PLR2004
            return "Structural damage: needs EVA or a station", g.HUD_WARN
        if damaged and p.damage_indicator_timer > 0:
            return "Taking fire: repairs paused", g.HUD_BAD
        return "Coasting", g.HUD_MUTED

    def _draw_nav_panel(self) -> None:
        p = self.player
        target = self.nav_target()
        w, h = self.surface.get_size()
        width = min(w - 24, 600 if not self.compact else 520)
        rect = Rect((w - width) // 2, h - 108, width, 96)
        self._nav_rect = rect
        g.draw_panel(self.surface, rect, "NAV")
        t = self.text
        x0 = rect.x + 14
        if target is None:
            return
        rel_pos = target.pos_relative_to(p)
        distance = rel_pos.length()
        radii = (target.radius if isinstance(target, Disk) else 0) + p.radius
        surface_dist = max(0.0, distance - radii)
        rel_vel = p.vel_relative_to(target)  # Our velocity relative to the target
        speed = rel_vel.length()
        closing = rel_vel.dot(rel_pos / distance) if distance > 0 else 0.0
        accel = p.max_acceleration()

        kind = "TARGET" if self.player.nav_target is not None else "AUTO"
        g.blit_text(self.surface, f"{kind}  {target.name}", (x0 + 40, rect.y + 5), t, g.HUD_GOLD, bold=True)
        g.blit_text(self.surface, f"dist {g.format_distance(surface_dist)}", (rect.right - 14, rect.y + 5), t,
                    g.HUD_TEXT, anchor="topright")  # fmt: skip
        y = rect.y + 28
        closing_txt = f"{closing:+.0f}"
        g.blit_text(
            self.surface,
            f"rel speed {speed:5.0f}   closing {closing_txt:>6}   dv to match {speed:5.0f} / {p.fuel:.0f}",
            (x0, y), t, g.HUD_TEXT,
        )  # fmt: skip
        y += 22

        status, color = self._brake_status(target, surface_dist, closing, speed, accel)
        g.blit_text(self.surface, status, (x0, y), t, color, bold=True)
        frame = self.universe.local_frame(p)
        if frame is not None:
            frame_speed = p.vel_relative_to(frame).length()
            g.blit_text(self.surface, f"frame: {frame.name}  {frame_speed:.0f}", (rect.right - 14, y + 2), t - 2,
                        g.HUD_MUTED, anchor="topright")  # fmt: skip
        y += 22
        hint = self._nav_hint(target, surface_dist, speed)
        if hint:
            g.blit_text(self.surface, hint, (x0, y), t - 2, g.HUD_MUTED)

    def _brake_status(  # noqa: PLR0911
        self, target: PosVel, surface_dist: float, closing: float, speed: float, accel: float
    ) -> tuple[str, Color]:
        p = self.player
        if isinstance(p.docked_to, Station):
            return "DOCKED", g.FRIENDLY
        if p.autopilot is not None:
            return f"AUTOPILOT: matching velocity with {p.autopilot.name}", g.HUD_CYAN
        if closing > 5:  # noqa: PLR2004
            brake_distance = closing**2 / (2 * accel) if accel > 0 else math.inf
            time_left = (surface_dist - brake_distance) / closing
            eta = surface_dist / closing
            if speed > p.fuel + 1:
                if isinstance(target, Station) and target.in_comm_range(p):
                    key = p.ship_input.bindings.describe()["hail"]
                    return f"CAN'T STOP ON YOUR OWN FUEL: hail a tug [{key}]", g.HUD_BAD
                return "NOT ENOUGH FUEL TO MATCH VELOCITY", g.HUD_BAD
            if time_left < 0:
                return f"OVERSHOOT: BRAKE NOW (impact in {eta:.1f}s)", g.HUD_BAD
            color = g.HUD_WARN if time_left < 8 else g.HUD_GOOD  # noqa: PLR2004
            return f"BRAKE IN {time_left:.1f}s   (eta {g.format_time(eta)})", color
        if speed < DOCK_SPEED and surface_dist < 60:  # noqa: PLR2004
            return "MATCHED: in range", g.HUD_GOOD
        if closing < -5:  # noqa: PLR2004
            return "OPENING: moving away from target", g.HUD_WARN
        return "HOLDING: not closing", g.HUD_MUTED

    def _nav_hint(self, target: PosVel, surface_dist: float, speed: float) -> str:  # noqa: PLR0911
        p = self.player
        keys = p.ship_input.bindings.describe()
        if isinstance(target, Station) and speed < DOCK_SPEED * 3 and surface_dist < 500:  # noqa: PLR2004
            return f"Dock: get within {DOCK_SPEED:.0f} speed and touch the station"
        if isinstance(target, Pickup | FloatingCrew):
            return f"Pick up: match velocity (<35) and touch it. [{keys['autopilot']}] auto-matches velocity"
        tug = self.universe.tug_for(p)
        if tug is not None:
            match tug.state:
                case TugState.OUTBOUND:
                    dist = g.format_distance(tug.distance_to(p))
                    return f"Tug inbound: {dist}, rel {tug.vel_relative_to(p).length():.0f}. Coast!"
                case TugState.SERVICING:
                    return f"Tug attached: refuelling. [{keys['hail']}] again for a tow"
                case TugState.TOWING:
                    return "Under tow. Thrust to release"
        stations_in_range = [s for s in self.universe.stations if s.in_comm_range(p)]
        if stations_in_range:
            return f"[{keys['hail']}] hail tug   [{keys['autopilot']}] match velocity   [{keys['target']}] next target"
        return f"Out of comm range ({g.format_distance(COMM_RANGE)})   [{keys['target']}] next target"

    def _draw_contract_panel(self) -> None:
        p = self.player
        rect = Rect(self.minimap_rect.x - (100 if not self.compact else 120), self.minimap_rect.bottom + 10,
                    self.minimap_rect.width + (100 if not self.compact else 120), 112)  # fmt: skip
        title = "CONTRACT" if self.options.career else "SKIRMISH"
        g.draw_panel(self.surface, rect, title, accent=g.HUD_GOLD.lerp(g.SPACE_BLACK, 0.3))
        t = self.text - 1
        x0 = rect.x + 12
        y = rect.y + 26
        _, objective_text = self.objective()
        career = p.career
        contract = career.contract if career is not None and self.options.career else None
        if contract is not None:
            g.blit_text(self.surface, contract.title, (x0, y), t, g.HUD_GOLD, bold=True)
            y += 19
        for line in g.wrap_text(objective_text, 40 if not self.compact else 34)[:2]:
            g.blit_text(self.surface, line, (x0, y), t, g.HUD_TEXT)
            y += 17
        if contract is not None:
            info = f"time {g.format_time(contract.elapsed)}"
            if contract.bonus and contract.bonus_time is not None:
                left = contract.bonus_time - contract.elapsed
                info += f"   bonus {g.format_time(left)}" if left > 0 else "   bonus missed"
            info += f"   pays {contract.payout()} cr"
            g.blit_text(self.surface, info, (x0, rect.bottom - 22), t, g.HUD_MUTED)
            if contract.kind == ContractKind.RESCUE and contract.pickup is not None and not contract.cargo_aboard:
                o2 = contract.pickup.life_support or 0
                g.blit_text(self.surface, f"O2 {g.format_time(o2)}", (rect.right - 12, rect.bottom - 40), t, g.HUD_WARN,
                            anchor="topright")  # fmt: skip
        if career is not None and self.options.career:
            # The wallet sits in the title bar, out of the way of the contract details
            g.blit_text(self.surface, f"{career.credits} cr", (rect.right - 12, rect.y + 5), t, g.HUD_GOLD,
                        anchor="topright", bold=True)  # fmt: skip

    def _draw_minimap(self) -> None:  # noqa: C901, PLR0912
        cam = self.minimap_camera
        cam.follow_minimap(self.camera)
        surf = cam.surface
        size = cam.size
        surf.fill((4, 9, 18))
        center = size / 2
        for frac in (1 / 3, 2 / 3, 1):
            pygame.draw.circle(surf, (14, 30, 44), center, size.x / 2 * frac, 1)
        u = self.universe

        def dot(obj: Pos, color: Color, radius: float, *, clamp: bool = False) -> None:
            pos = cam.world_to_surface(obj)
            if not surf.get_rect().inflate(radius * 2, radius * 2).collidepoint(pos):
                if not clamp:
                    return
                d = pos - center
                if d.length_squared() == 0:
                    return
                pos = center + d * (min(size) / 2 - 4) / d.length()
                pygame.draw.circle(surf, color, pos, 2)
                return
            pygame.draw.circle(surf, color, pos, radius)

        if u.star is not None:
            for planet in u.planets:
                cam.draw_circle(Color(16, 30, 46), u.star, planet.distance_to(u.star), 1)
            dot(u.star, u.star.color, max(3, u.star.radius * cam.zoom))
        for planet in u.planets:
            dot(planet, planet.color.lerp(g.SPACE_BLACK, 0.3), max(2, planet.radius * cam.zoom))
        for station in u.stations:
            pos = cam.world_to_surface(station)
            if surf.get_rect().collidepoint(pos):
                pygame.draw.rect(surf, g.FRIENDLY, (pos.x - 3, pos.y - 3, 6, 6), 1)
            else:
                dot(station, g.FRIENDLY, 2, clamp=True)
        for pickup in u.pickups:
            dot(pickup, g.HUD_GOLD, 2.5, clamp=True)
        for floating in u.floating_crew:
            dot(floating, g.HUD_WARN, 2, clamp=floating.owner is self.player)
        for enemy in u.hostiles():
            if enemy.distance_squared_to(self.player) < RADAR_RANGE**2:
                dot(enemy, g.HOSTILE, 2.5, clamp=True)
        for tug in u.friendly_ships:
            dot(tug, g.FRIENDLY, 2)
        for player in u.player_ships:
            if player.alive:
                pos = cam.world_to_surface(player)
                d = player.forward
                side = Vec2(-d.y, d.x)
                pygame.draw.polygon(surf, player.color, [pos + d * 6, pos - d * 4 + side * 4, pos - d * 4 - side * 4])
        target = self.nav_target()
        if target is not None:
            pos = cam.world_to_surface(target)
            if surf.get_rect().collidepoint(pos):
                pygame.draw.circle(surf, g.HUD_GOLD, pos, 6, 1)
        g.draw_panel(self.surface, self.minimap_rect.inflate(4, 4), None)
        g.blit_text(self.surface, f"RADAR  r={g.format_distance(cam.view_radius())}",
                    (self.minimap_rect.x + 8, self.minimap_rect.bottom - 18), 11, g.HUD_MUTED)  # fmt: skip

    def _draw_warnings(self) -> None:
        p = self.player
        warnings: list[tuple[str, Color]] = []
        keys = p.ship_input.bindings.describe()
        if p.crew.outside or p.crew.count(CS.EXITING):
            blink = p.crew.grip_fraction() < 1 and int(self._time * 6) % 2
            warnings.append(
                (
                    f"CREW ON EVA: THRUST WILL THROW THEM OFF   [{keys['eva']}] recall",
                    g.HUD_BAD if blink else g.HUD_WARN,
                )
            )
        elif p.crew.count(CS.ENTERING):
            member = p.crew.airlock_member()
            remaining = (member.timer if member else 0) + 2.5 * p.crew.outside
            warnings.append((f"CREW RETURNING: airlock {remaining:.1f}s", g.HUD_WARN))
        if p.alive and p.fuel < 0.12 * p.max_fuel and not isinstance(p.docked_to, Station):
            warnings.append(("LOW FUEL", g.HUD_BAD if int(self._time * 2) % 2 else g.HUD_WARN))
        if p.alive and p.health < 0.3 * p.max_health:
            warnings.append(("HULL CRITICAL", g.HUD_BAD))
        if not p.alive:
            warnings.append(("SHIP DESTROYED", g.HUD_BAD))
        if isinstance(p.docked_to, Station):
            hint = f"Press {keys['up']} to undock and fly"
            if p.career is not None and self.options.career:
                hint += "   //   click a contract or upgrade"
            warnings.append((hint + "   //   F1 help", g.HUD_CYAN))
        w, _ = self.surface.get_size()
        y = 14
        for text, color in warnings:
            size = self.text + 3
            backing = Rect(0, 0, g.font(size, bold=True).size(text)[0] + 24, size + 8)
            backing.midtop = (round(w / 2), y - 4)
            self.surface.blit(g.panel_background(backing.size), backing)
            g.blit_text(self.surface, text, (w / 2, y), size, color, bold=True, anchor="midtop")
            y += self.text + 10

    def _draw_station_menu(self, station: Station) -> None:
        career = self.player.career
        assert career is not None  # noqa: S101
        w, h = self.surface.get_size()
        width = min(w // 2 - 40, 560)
        offers = station.offers
        shop = career.shop()
        height = 120 + 21 * (len(offers) + len(shop))
        rect = Rect(12, 210 if not self.compact else 196, width, height)
        g.draw_panel(self.surface, rect, f"{station.name.upper()} // DOCKED", accent=g.FRIENDLY)
        x0 = rect.x + 16
        y = rect.y + 30
        t = self.text
        g.blit_text(self.surface, "CONTRACTS", (x0, y), t - 1, g.HUD_MUTED, bold=True)
        y += 20
        for i, offer in enumerate(offers):
            color = g.HUD_TEXT if career.contract is None else g.HUD_MUTED
            self._menu_button(rect, y, i + 1)
            g.blit_text(self.surface, f"[{i + 1}] {offer.summary()}", (x0, y), t, color)
            y += 21
        if career.contract is not None:
            self._menu_button(rect, y, 0)
            g.blit_text(self.surface, f"[0] abandon: {career.contract.title}", (x0, y), t - 1, g.HUD_WARN)
        y += 26
        g.blit_text(self.surface, "SHIPYARD", (x0, y), t - 1, g.HUD_MUTED, bold=True)
        g.blit_text(self.surface, f"{career.credits} cr", (rect.right - 16, y), t, g.HUD_GOLD, bold=True,
                    anchor="topright")  # fmt: skip
        y += 20
        for i, (label, price) in enumerate(shop):
            key = len(offers) + 1 + i
            affordable = price is not None and price <= career.credits
            color = g.HUD_TEXT if affordable else g.HUD_MUTED
            price_text = f"{price} cr" if price is not None else "-"
            self._menu_button(rect, y, key)
            g.blit_text(self.surface, f"[{key}] {label}", (x0, y), t, color)
            g.blit_text(self.surface, price_text, (rect.right - 16, y), t, color, anchor="topright")
            y += 21
        keys = self.player.ship_input.bindings.describe()
        g.blit_text(self.surface, f"Click a line or press its number.   {keys['up']}: undock", (x0, rect.bottom - 22),
                    t - 2, g.HUD_MUTED)  # fmt: skip

    def _mouse_pos(self) -> Vec2:
        """Mouse position on our (possibly splitscreen) surface."""
        return Vec2(pygame.mouse.get_pos()) - Vec2(self.surface.get_abs_offset())

    def _menu_button(self, panel: Rect, y: float, number: int) -> None:
        """Register a clickable station-menu row at height `y` and highlight it under the mouse."""
        row = Rect(panel.x + 6, y - 3, panel.width - 12, 21)
        self.menu_buttons.append((row, number))
        if row.collidepoint(self._mouse_pos()):
            pygame.draw.rect(self.surface, (20, 50, 70), row)
            pygame.draw.rect(self.surface, g.HUD_CYAN, (row.x, row.y, 3, row.height))

    def button_at(self, screen_pos: tuple[int, int]) -> int | None:
        """Return the station-menu number under `screen_pos` (screen coordinates), if any."""
        local = Vec2(screen_pos) - Vec2(self.surface.get_abs_offset())
        return next((number for row, number in self.menu_buttons if row.collidepoint(local)), None)

    def _draw_help(self) -> None:
        w, h = self.surface.get_size()
        rect = Rect(40, 60, min(w - 80, 1000), h - 200)
        rect.centerx = w // 2
        self.surface.fill(g.SPACE_BLACK, rect)  # Opaque: the HUD underneath would make it unreadable
        g.draw_panel(self.surface, rect, "HELP // F1 to close", accent=g.HUD_CYAN)
        keys = self.player.ship_input.bindings.describe()
        lines = [
            ("CONTROLS", g.HUD_CYAN),
            (f"Move: {keys['up']} {keys['left']} {keys['down']} {keys['right']}   "
             f"Fire/hold-fire: {keys['fire']}   Flares: {keys['flares']}   Boost: {keys['boost']}", g.HUD_TEXT),
            (f"EVA (send crew out / recall): {keys['eva']}   Hail tug / request tow: {keys['hail']}", g.HUD_TEXT),
            (f"Autopilot, match velocity with target: {keys['autopilot']}   Next target: {keys['target']} or TAB",
             g.HUD_TEXT),
            ("Mouse wheel or -/= : zoom     F2: pause     F1: help     ESC: back to menu", g.HUD_TEXT),
            ("", g.HUD_TEXT),
            ("HOW SPACE WORKS HERE", g.HUD_CYAN),
            ("No friction: you keep your velocity until you burn against it. Fuel is delta-v: speeding up by 1000 "
             "and slowing down again costs 2000. Everything is relative: match the target's velocity.", g.HUD_TEXT),
            ("Friendly stations catch you: hail one and its tug matches your velocity and refuels you, however fast "
             "you go. So between friendly stations you can burn almost everything. At neutral sites nobody catches "
             "you: keep enough fuel to brake there and to leave again.", g.HUD_TEXT),
            ("", g.HUD_TEXT),
            ("REPAIRS AND EVA", g.HUD_CYAN),
            ("Crew repair the hull while the main engine is off. Send them out (EVA) to repair faster and fix "
             "structural damage. But burn the engine while they're out and they get thrown off. They drift at the "
             "velocity you had: go back, match velocity, pick them up before their oxygen runs out.", g.HUD_TEXT),
            ("Recalling them takes 2.5s each through the airlock. Under fire? Decide: dodge now, or wait.", g.HUD_TEXT),
            ("", g.HUD_TEXT),
            ("COMBAT", g.HUD_CYAN),
            ("Auto-aim: your turret computes the lead and fires on its own while weapons are free (fire key "
             "toggles). It needs someone inside to man it. You fly: dodge, manage range, keep the crew alive. "
             "Manual: point the ship and fire yourself; the lead pip shows where to aim.", g.HUD_TEXT),
            ("", g.HUD_TEXT),
            ("CONTRACTS", g.HUD_CYAN),
            ("Dock to take a job (number keys). Courier: station to station, both ends friendly, so burn hard for "
             "the express bonus. Salvage and rescue: brake at a neutral site and match velocity with the pickup. "
             "Bounty: hunt pirates. Spend credits on fuel tanks, engines, armor and crew.", g.HUD_TEXT),
        ]  # fmt: skip
        y = rect.y + 34
        columns = max(20, (rect.width - 40) // max(1, g.font(self.text).size("M")[0]))
        for paragraph, color in lines:
            for text in [paragraph] if len(paragraph) <= columns else g.wrap_text(paragraph, columns):
                g.blit_text(self.surface, text, (rect.x + 20, y), self.text, color, bold=color == g.HUD_CYAN)
                y += self.text + 8
