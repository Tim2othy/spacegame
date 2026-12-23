"""One running game: world, cameras, HUDs, input handling and drawing."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pygame
from pygame import Rect, Surface

import graphics as g
from camera import Camera, CameraFocus
from hud import Hud
from stations import Station
from weapons import FireControl
from world import GameOptions, build_world

if TYPE_CHECKING:
    from ship import PlayerShip

COMBAT_FOCUS_RANGE = 5000.0
ZOOM_STEP = 0.35
GAME_OVER_DELAY = 2.5


class Game:
    """A game in progress."""

    def __init__(self, screen: Surface, options: GameOptions, starfield: g.Starfield | None = None) -> None:
        """Build the world and set up one view per player."""
        self.screen = screen
        self.options = options
        self.universe, self.players, self.director = build_world(options)
        self.views: list[tuple[PlayerShip, Camera, Hud]] = []
        w, h = screen.get_size()
        count = len(self.players)
        for ix, player in enumerate(self.players):
            sub = screen.subsurface(Rect(ix * w // count, 0, w // count, h))
            camera = Camera(sub, player)
            camera.starfield = starfield
            camera.background_anchor = self.universe.origin
            hud = Hud(camera, player, self.universe, self.director, options, compact=count > 1)
            self.views.append((player, camera, hud))
        self.paused = False
        self.finished = False
        self.game_over_timer = 0.0

    # -- input -------------------------------------------------------------------------
    def _say(self, text: str, color: pygame.Color = g.HUD_TEXT) -> None:
        self.universe.say(text, color)

    def _toggle_eva(self, player: PlayerShip) -> None:
        if not player.alive:
            return
        if isinstance(player.docked_to, Station):
            self._say("Docked: the station crew handles repairs.")
            return
        if not player.crew.members:
            self._say("No crew left to send out.", g.HUD_WARN)
            return
        if player.crew.toggle_eva():
            self._say("EVA ordered: crew heading out. Don't burn the engine!", g.HUD_WARN)
        else:
            self._say("Recalling crew through the airlock.", g.HUD_CYAN)

    def _toggle_autopilot(self, player: PlayerShip, hud: Hud) -> None:
        if player.autopilot is not None:
            player.autopilot = None
            self._say("Autopilot off.")
            return
        target = hud.nav_target()
        if target is None or player.docked_to is not None:
            return
        player.autopilot = target
        if player.crew.outside:
            self._say(f"Autopilot: matching velocity with {target.name}. Warning: crew on EVA!", g.HUD_BAD)
        else:
            self._say(f"Autopilot: matching velocity with {target.name}.", g.HUD_CYAN)

    def _station_key(self, digit: int) -> None:
        """Pick a station-menu line by number key, for the first docked player."""
        for player, _, _ in self.views:
            if self._station_action(player, digit):
                return

    def _station_action(self, player: PlayerShip, number: int) -> bool:
        """Pick line `number` of the station menu (0 = abandon contract). Returns whether `player` is docked."""
        station = player.docked_to
        if not isinstance(station, Station) or player.career is None or not self.options.career:
            return False
        career = player.career
        if number == 0:
            abandoned = career.abandon()
            if abandoned is not None:
                self._say(f"Contract abandoned: {abandoned.title}", g.HUD_WARN)
        elif number <= len(station.offers):
            self._say(self.director.accept(player, station, number - 1), g.HUD_GOLD)
        else:
            message = career.buy(number - len(station.offers) - 1)
            if message:
                self._say(message, g.HUD_GOLD)
        return True

    def handle_event(self, event: pygame.event.Event) -> None:  # noqa: C901, PLR0912
        """React to a single pygame event."""
        if event.type == pygame.MOUSEWHEEL:
            for _, camera, _ in self.views:
                camera.adjust_zoom_bias(-ZOOM_STEP * event.y)
            return
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            for player, _, hud in self.views:
                number = hud.button_at(event.pos)
                if number is not None:
                    self._station_action(player, number)
            return
        if event.type != pygame.KEYDOWN:
            return
        key = event.key
        game_ended = self.game_over_timer > GAME_OVER_DELAY or self.director.victory
        if game_ended and key in {pygame.K_RETURN, pygame.K_ESCAPE, pygame.K_KP_ENTER}:
            self.finished = True
            return
        if key == pygame.K_ESCAPE:
            self.finished = True
        elif key in {pygame.K_F2, pygame.K_PAUSE} or (key == pygame.K_p and not self._key_is_bound(key)):
            self.paused = not self.paused
        elif key == pygame.K_F1:
            for _, _, hud in self.views:
                hud.show_help = not hud.show_help
        elif key in {pygame.K_MINUS, pygame.K_KP_MINUS}:
            for _, camera, _ in self.views:
                camera.adjust_zoom_bias(ZOOM_STEP)
        elif key in {pygame.K_EQUALS, pygame.K_PLUS, pygame.K_KP_PLUS}:
            for _, camera, _ in self.views:
                camera.adjust_zoom_bias(-ZOOM_STEP)
        elif key == pygame.K_TAB:
            self.views[0][2].cycle_target()
        elif pygame.K_0 <= key <= pygame.K_9 or pygame.K_KP0 <= key <= pygame.K_KP9:
            self._station_key(key - (pygame.K_0 if key <= pygame.K_9 else pygame.K_KP0))

        for player, _, hud in self.views:
            b = player.ship_input.bindings
            if key == b.eva:
                self._toggle_eva(player)
            elif key == b.hail and player.alive:
                self.universe.request_tug(player)
            elif key == b.autopilot and player.alive:
                self._toggle_autopilot(player, hud)
            elif key == b.target:
                hud.cycle_target()
            elif key == b.fire and player.fire_control == FireControl.AUTO and player.docked_to is None:
                player.weapons_free = not player.weapons_free
                self._say("Weapons free." if player.weapons_free else "Holding fire.", g.HUD_CYAN)

    def _key_is_bound(self, key: int) -> bool:
        """Whether any player uses `key` (e.g. P is the autopilot key on the Dvorak layout)."""
        return any(key in vars(player.ship_input.bindings).values() for player, _, _ in self.views)

    # -- simulation ----------------------------------------------------------------------
    def update(self, dt: float) -> None:
        """Advance the simulation by `dt` (a fixed physics step)."""
        if self.paused:
            return
        self.universe.handle_input(pygame.key.get_pressed())
        self.universe.step(dt)
        self.director.update(dt)
        for text, color in self.universe.messages:
            for _, _, hud in self.views:
                hud.log.add(text, color)
        self.universe.messages.clear()
        if not any(p.alive for p in self.players):
            self.game_over_timer += dt

    # -- drawing ----------------------------------------------------------------------------
    def _focus(self, player: PlayerShip) -> CameraFocus:
        hostiles = [
            e for e in self.universe.hostiles() if e.distance_squared_to(player) < COMBAT_FOCUS_RANGE**2
        ]
        combat = min(hostiles, key=lambda e: e.distance_squared_to(player)) if hostiles else None
        return CameraFocus(
            nearest=self.universe.nearest_body(player), frame=self.universe.local_frame(player), combat=combat
        )

    def draw(self, frame_dt: float, fps: float) -> None:
        """Draw every player's view."""
        for player, camera, hud in self.views:
            camera.update(frame_dt, self._focus(player))
            camera.start_drawing_new_frame()
            self.universe.draw(camera)
            hud.update(frame_dt)
            hud.draw(fps)
        w, h = self.screen.get_size()
        if len(self.views) > 1:
            pygame.draw.line(self.screen, g.PANEL_BORDER, (w // 2, 0), (w // 2, h), 2)
        if self.paused:
            self._overlay("PAUSED", "F2 to continue   ESC for menu")
        elif self.game_over_timer > GAME_OVER_DELAY:
            self._overlay("SHIP LOST", self._career_summary() + "   ENTER for menu")
        elif self.director.victory:
            self._overlay("SECTOR CLEAR", "All hostiles destroyed.   ENTER for menu")

    def _career_summary(self) -> str:
        careers = [p.career for p in self.players if p.career is not None]
        if not careers or not self.options.career:
            return ""
        earned = sum(c.earned for c in careers)
        done = sum(c.completed for c in careers)
        return f"Contracts completed: {done}   Credits earned: {earned}"

    def _overlay(self, title: str, subtitle: str) -> None:
        w, h = self.screen.get_size()
        shade = Surface((w, h), pygame.SRCALPHA)
        shade.fill((0, 0, 0, 140))
        self.screen.blit(shade, (0, 0))
        g.blit_text(self.screen, title, (w / 2, h / 2 - 30), 54, g.HUD_CYAN, bold=True, anchor="center")
        g.blit_text(self.screen, subtitle, (w / 2, h / 2 + 28), 20, g.HUD_TEXT, anchor="center")

