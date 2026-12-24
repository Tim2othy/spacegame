"""Decides what happens: Which enemies appear when, and when the game is won.

- `Director` is the base class, `ClassicDirector` the original game.
- `ActionDirector` has everything the bigger modes share: spawning, scoring, reserve ships, herding stragglers.
- `SurvivalDirector`, `BattleDirector` and `SpectateDirector` are the modes.
- An `Encounter` is something special happening in the middle of the action, like a convoy that needs protection.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar

from pygame import Color
from pygame.math import Vector2 as Vec2

from enemies import ENEMY_THREAT
from events import Message, ProjectileHit, ShipDestroyed, ShipSpawned
from navy import NAVY_THREAT, MerchantShip, spawn_convoy, spawn_navy_squad
from physics import FUEL, Body, Pos, PosVel
from pirates import PIRATE_BOSSES, PIRATE_THREAT, spawn_pirate_raid
from powerups import PowerupSystem, spawn_pickup
from ship import Arsenal, BulletEnemy, EnemyConfig, Faction, MissileEnemy, PlayerShip, RocketEnemy, Ship, are_hostile
from systems import System

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from camera import Camera
    from physics import Disk
    from universe import Universe

type ShipType = type[BulletEnemy]

GOOD_COLOR = Color("palegreen")
BAD_COLOR = Color("tomato")
INFO_COLOR = Color("lightskyblue")
GOLD_COLOR = Color("gold")
WARP_COLOR = Color("cyan")

TICK_SECONDS = 0.2  # Most logic doesn't have to run at every step

# Spawning
SPAWN_DISTANCE = (2600.0, 4200.0)
SPAWN_SPEED = 120.0  # Newly spawned ships already move towards the fight
SHIP_SPACING = 140.0
STAR_CLEARANCE = 500.0
OBSTACLE_CLEARANCE = 200.0
MAX_SQUAD_SIZE = 9
BOSS_THREAT = 12
SPAWNER_CHANCE = 0.5  # How often to use the pirates' own raids instead of random ships
HIGH_INTENSITY = 0.75  # Give stressed players some time to breathe
DUELIST_HEALTH = 60
DRONE_HEALTH = 20

# Herding: Ships this far away from the action get pulled back, or even jump back
PULL_DISTANCE = 4800.0
JUMP_DISTANCE = 8500.0
LAST_ENEMIES = 2  # With this few enemies left, don't let them get away as far
LAST_PULL_DISTANCE = 3400.0
LAST_JUMP_DISTANCE = 6000.0
PULL_ACCELERATION = 500.0
PULL_SPEED = 350.0

# If players leave the solar system, everything drifts back together
DRIFT_DISTANCE = 8.0  # In star radii
DRIFT_ACCELERATION = 90.0
DRIFT_SPEED = 900.0

# Score
COMBO_SECONDS = 6.0  # A combo starts to decay this long after the last kill …
COMBO_DECAY_SECONDS = 1.0  # … and loses one kill every so often
COMBO_STEP = 3  # The score-multiplier increases by 0.5 every so many kills
COMBO_NAMES = {5: "KILLING SPREE", 10: "RAMPAGE", 15: "UNSTOPPABLE", 25: "SPACE LEGEND"}
FRIENDLY_FIRE_PENALTY = 200

HINT_SECONDS = 5.0

# Reserve ships
RESPAWN_PROTECTION = 3.0
RESPAWN_SHIELD = 1000.0
RESPAWN_BLAST_RADIUS = 700.0

SIDE_NAMES = {
    Faction.PLAYER: "Navy",
    Faction.NAVY: "Navy",
    Faction.RAIDER: "Raiders",
    Faction.PIRATE: "Pirates",
}
SIDE_ADJECTIVES = {
    Faction.PLAYER: "Navy",
    Faction.NAVY: "Navy",
    Faction.RAIDER: "Raider",
    Faction.PIRATE: "Pirate",
}
SIDE_COLORS = {
    Faction.PLAYER: Color("lightblue"),
    Faction.NAVY: Color("lightblue"),
    Faction.RAIDER: Color("tomato"),
    Faction.PIRATE: Color("orange"),
}
ACE_NAMES = [
    "Red Mildred",
    "Captain Vacuum",
    "Mad Kepler",
    "One-Eyed Newton",
    "The Widowmaker",
    "Baron von Boost",
    "Lady Perihelion",
    "Doc Entropy",
    "Grim Lagrange",
    "Sister Supernova",
]


def vector(length: float, angle: float) -> Vec2:
    """Return a vector from polar coordinates (in degrees)."""
    vec = Vec2(0, 0)
    vec.from_polar((length, angle))
    return vec


def angle_of(vec: Vec2) -> float:
    """Return a vector's direction in degrees."""
    return math.degrees(math.atan2(vec.y, vec.x))


def ship_pool(faction: Faction) -> dict[ShipType, int]:
    """Return the regular (non-boss) ships of a faction, and how dangerous they are."""
    threats = {Faction.RAIDER: ENEMY_THREAT, Faction.PIRATE: PIRATE_THREAT}.get(faction, NAVY_THREAT)
    return {ship_type: threat for ship_type, threat in threats.items() if not ship_type.IS_BOSS}


def bosses(faction: Faction | None = None) -> list[ShipType]:
    """Return all known boss-types, from easiest to hardest, optionally only the ones of one faction."""
    known = [*PIRATE_BOSSES]
    known += [t for threats in (ENEMY_THREAT, PIRATE_THREAT) for t in threats if t.IS_BOSS and t not in known]
    return [t for t in known if faction is None or faction == t.FACTION]


def duelists(faction: Faction) -> dict[ShipType, int]:
    """Return a faction's ships that are suited for longer duels."""
    pool = ship_pool(faction)
    return {t: threat for t, threat in pool.items() if t.MAX_HEALTH >= DUELIST_HEALTH} or pool


def threat_of(ship: Ship) -> int:
    """Return how dangerous an existing ship is."""
    if ship.IS_BOSS:
        return BOSS_THREAT
    if ship.MAX_HEALTH <= DRONE_HEALTH:
        return 1  # Packs of drones are listed with the threat of the entire pack
    for threats in (ENEMY_THREAT, PIRATE_THREAT, NAVY_THREAT):
        threat = threats.get(type(ship))  # type: ignore[arg-type]
        if threat is not None:
            return threat
    return 1


def recruit(pool: dict[ShipType, int], budget: float, max_threat: float = math.inf, variety: int = 3) -> list[ShipType]:
    """Choose ships out of `pool` that are worth about `budget` together. Always returns at least one.

    Uses at most `variety` different types, none of them more dangerous than `max_threat`, unless all of them are.
    """
    if not pool:
        return []
    allowed = [t for t, threat in pool.items() if threat <= max_threat] or [min(pool, key=lambda t: pool[t])]
    cast = random.sample(allowed, min(variety, len(allowed)))
    chosen: list[ShipType] = []
    while budget > 0 or not chosen:
        affordable = [t for t in cast if pool[t] <= budget]
        if not affordable:
            if not chosen:
                chosen.append(min(cast, key=lambda t: pool[t]))
            break
        choice = random.choice(affordable)
        chosen.append(choice)
        budget -= max(1, pool[choice])
    return chosen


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
        return vector(random.uniform(min_distance, max_distance), random.uniform(0, 360))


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

    def step(self, dt: float) -> None:  # noqa: ARG002
        """Notice victory."""
        if self.universe.stats.outcome is None and not self.universe.enemies_of_players():
            self.universe.stats.outcome = "victory"


class ActionDirector(Director):
    """What all of the bigger modes have in common."""

    def __init__(self, universe: Universe) -> None:
        """Create a director without spawning anything yet."""
        super().__init__(universe)
        self.encounters: list[Encounter] = []
        self.recent_encounters: list[type[Encounter]] = []
        self.combo_timer = 0.0
        self._announced_combo = 0
        self.intensity = 0.0
        """How stressed the players are, from 0 (bored) to 1 (panicking)."""
        self._has_begun = False
        self._tick_timer = 0.0
        self._protected: dict[int, float] = {}
        """Remaining seconds of invulnerability by player-id."""
        self._previous_health: dict[int, float] = {}
        self._fallen_players: list[PlayerShip] = []
        self._known_types: set[type[Ship]] = set()
        self._hints: list[str] = []
        """How to fight new types of enemies. They're shown one after another."""
        self._hint_timer = 0.0
        universe.events.subscribe(ShipSpawned, self._on_ship_spawned)

    # Overridden by game modes

    def begin(self) -> None:
        """Spawn the first ships. Unlike in the constructor, all other systems exist by now, and hear about it."""

    def tick(self, dt: float) -> None:
        """Run the mode's logic. Called every `TICK_SECONDS`."""

    def objective(self) -> str:
        """Describe what the players should be doing."""
        return ""

    def spend_reserve(self) -> bool:
        """Try to get a replacement for a destroyed player-ship. Return whether there was one left."""
        return False

    def encounter_won(self, encounter: Encounter) -> None:
        """Hand out the reward."""

    def encounter_lost(self, encounter: Encounter) -> None:
        """Hand out the punishment."""

    def anchors(self) -> Sequence[PosVel]:
        """Return where the action is. Stragglers get pulled there."""
        return self.living_players

    # Logic

    def step(self, dt: float) -> None:
        """Run logic, most of it only every `TICK_SECONDS`."""
        if not self._has_begun:
            self._has_begun = True
            self.begin()
        for player in list(self._fallen_players):
            if self.universe.stats.outcome is None and self.spend_reserve():
                self._fallen_players.remove(player)
                self._replace_player(player)
        if self._fallen_players and all(player.health <= 0 for player in self.universe.player_ships):
            self.universe.stats.outcome = "defeat"
        for player in self.living_players:
            if id(player) not in self._protected:
                continue
            self._protected[id(player)] -= dt
            if self._protected[id(player)] > 0:
                player.shield = RESPAWN_SHIELD
            else:
                del self._protected[id(player)]
                player.shield = player.MAX_SHIELD

        self._tick_timer += dt
        if self._tick_timer < TICK_SECONDS:
            return
        elapsed, self._tick_timer = self._tick_timer, 0.0
        self._decay_combo(elapsed)
        self._measure_intensity(elapsed)
        self._show_hints(elapsed)
        if self.universe.stats.outcome is None:
            for encounter in list(self.encounters):
                encounter.step(elapsed)
            self.encounters = [encounter for encounter in self.encounters if not encounter.done]
            self.tick(elapsed)
            self.herd(elapsed)
            self._keep_in_system(elapsed)
            texts = [self.objective(), *(encounter.objective() for encounter in self.encounters)]
            self.universe.stats.objective = "  |  ".join(text for text in texts if text)

    def announce(self, text: str, color: Color = INFO_COLOR, seconds: float = 4.0, *, big: bool = False) -> None:
        """Tell the players something."""
        self.universe.events.emit(Message(text, color, seconds, big))

    # Score

    @property
    def living_players(self) -> list[PlayerShip]:
        """The players who still have a ship. If nobody does, returns all of them."""
        players = self.universe.player_ships
        return [player for player in players if player.health > 0] or players

    @property
    def multiplier(self) -> float:
        """What the current combo multiplies scores with."""
        return 1 + 0.5 * (self.universe.stats.combo // COMBO_STEP)

    def add_score(self, points: float) -> None:
        """Add points to the score, without letting it get negative."""
        self.universe.stats.score = max(0, self.universe.stats.score + int(points))

    def on_ship_destroyed(self, event: ShipDestroyed) -> None:
        """Count kills and combos, and notice fallen players."""
        for encounter in self.encounters:
            encounter.on_ship_destroyed(event)
        ship, killer = event.ship, event.killer
        if isinstance(ship, PlayerShip):
            self._fallen_players.append(ship)
            self.universe.stats.combo = 0
            return
        if killer is None or killer.faction != Faction.PLAYER:
            return
        stats = self.universe.stats
        if not killer.is_hostile_to(ship):
            stats.combo = 0
            self.add_score(-FRIENDLY_FIRE_PENALTY)
            self.announce(f"Friendly fire! -{FRIENDLY_FIRE_PENALTY}", BAD_COLOR)
            return
        stats.kills += 1
        stats.combo += 1
        self.combo_timer = COMBO_SECONDS
        self.add_score(ship.SCORE_VALUE * self.multiplier)
        if stats.combo in COMBO_NAMES and stats.combo > self._announced_combo:
            self._announced_combo = stats.combo
            self.announce(f"{COMBO_NAMES[stats.combo]}  x{self.multiplier:g}", GOLD_COLOR, 2.5)

    def _decay_combo(self, dt: float) -> None:
        self.combo_timer -= dt
        if self.universe.stats.combo > 0 and self.combo_timer <= 0:
            self.universe.stats.combo -= 1
            self.combo_timer = COMBO_DECAY_SECONDS
        if self.universe.stats.combo == 0:
            self._announced_combo = 0

    # Players

    def _measure_intensity(self, dt: float) -> None:
        """Damage increases the intensity, and so do close enemies. It decreases on its own."""
        for player in self.living_players:
            if not math.isfinite(player.health):
                continue
            health = player.health + min(player.shield, player.MAX_SHIELD)
            lost = self._previous_health.get(id(player), health) - health
            self._previous_health[id(player)] = health
            self.intensity += max(0.0, lost) / 100
        close_enemies = sum(
            1
            for enemy in self.universe.enemies_of_players()
            if any(enemy.distance_squared_to(player) < 1500**2 for player in self.living_players)
        )
        self.intensity += min(close_enemies, 5) * 0.02 * dt
        self.intensity = max(0.0, min(1.0, self.intensity) - 0.06 * dt)

    def _on_ship_spawned(self, event: ShipSpawned) -> None:
        ship_type = type(event.ship)
        hint = getattr(ship_type, "HINT", "")
        if hint and ship_type not in self._known_types and are_hostile(event.ship.faction, Faction.PLAYER):
            self._known_types.add(ship_type)
            self._hints.append(f"{ship_type.NAME}: {hint}")

    def _show_hints(self, dt: float) -> None:
        self._hint_timer -= dt
        if self._hints and self._hint_timer <= 0:
            self._hint_timer = HINT_SECONDS
            self.announce(self._hints.pop(0), Color("white"), HINT_SECONDS)

    def heal_players(self, amount: float) -> None:
        """Repair every living player, even damage that normally isn't repairable. Also refuels a bit."""
        for player in self.living_players:
            if player.health <= 0:
                continue
            player.max_repair_health = max(
                player.max_repair_health, min(player.MAX_HEALTH, player.max_repair_health + amount)
            )
            player.health = max(player.health, min(player.max_repair_health, player.health + amount))
            player.fuel = max(player.fuel, min(FUEL, player.fuel + amount))

    def _replace_player(self, player: PlayerShip) -> None:
        """Let a player continue in a new ship: A short invulnerability, and a shockwave to get some space."""
        # (Otherwise, the universe would ignore the second time it gets destroyed)
        self.universe._destroyed_players.discard(id(player))  # noqa: SLF001
        partner = min(self.living_players, key=player.distance_squared_to)
        if partner.health > 0 and partner.distance_to(player) > PULL_DISTANCE:
            player._shift(partner.pos_relative_to(player) + self.find_spot(partner, 600, 1800))  # noqa: SLF001
            player._add_vel(partner.vel_relative_to(player))  # noqa: SLF001
        player.health = player.max_repair_health = player.MAX_HEALTH
        player.shield = RESPAWN_SHIELD
        player.fuel = FUEL
        player.last_attacker = None
        player.status_effects.clear()
        self._protected[id(player)] = RESPAWN_PROTECTION
        self._previous_health.pop(id(player), None)
        self.intensity = 0.5
        if not self.is_clear(player, Vec2(0, 0), OBSTACLE_CLEARANCE):
            player._shift(self.find_spot(player, 600, 1800))  # noqa: SLF001
        self.universe.explode(player, RESPAWN_BLAST_RADIUS, 5, player, color=WARP_COLOR)

    # Spawning

    def is_clear(self, anchor: PosVel, offset: Vec2, clearance: float = OBSTACLE_CLEARANCE) -> bool:
        """Return whether something at `offset` from `anchor`, moving along with it, won't hit anything for a while."""
        universe = self.universe
        obstacles: list[tuple[Disk, float]] = [(planet, clearance) for planet in universe.planets]
        obstacles += [(body, clearance / 2) for body in universe.bodies]
        if universe.star is not None:
            obstacles.append((universe.star, max(clearance, STAR_CLEARANCE)))
        for obstacle, distance in obstacles:
            delta = anchor.pos_relative_to(obstacle) + offset
            vel = anchor.vel_relative_to(obstacle)
            limit = (obstacle.radius + distance) ** 2
            if any((delta + vel * seconds).length_squared() < limit for seconds in (0.0, 1.0, 2.5)):
                return False
        return True

    def find_spot(
        self,
        anchor: PosVel,
        min_distance: float,
        max_distance: float,
        angle: float | None = None,
        clearance: float = OBSTACLE_CLEARANCE,
    ) -> Vec2:
        """Find a free position relative to `anchor`, preferably in the direction of `angle`."""
        spot = Vec2(0, 0)
        spread = 20.0 if angle is not None else 180.0
        for attempt in range(40):
            spot = vector(
                random.uniform(min_distance, max_distance) * (1 + attempt / 40),
                (angle or 0.0) + random.uniform(-spread, spread) * (1 + attempt / 4),
            )
            too_close = any(
                (player.pos_relative_to(anchor) - spot).length_squared() < (min_distance * 0.7) ** 2
                for player in self.living_players
                if player is not anchor and player.targetable
            )
            if not too_close and self.is_clear(anchor, spot, clearance):
                break
        return spot

    def flash(self, source: PosVel, radius: float = 120.0) -> None:
        """Show that something jumped in or out."""
        self.universe.explode(source, radius, 0, color=WARP_COLOR)

    def nearest_player(self, pos: Pos) -> PlayerShip:
        """Return the closest player."""
        return min(self.living_players, key=pos.distance_squared_to)

    def spawn(
        self, types: Iterable[ShipType], anchor: PosVel, offset: Vec2, faction: Faction | None = None
    ) -> list[BulletEnemy]:
        """Spawn a formation around `offset` relative to `anchor`, flying towards it."""
        types = list(types)
        spacing = SHIP_SPACING + 2 * max((ship_type.SIZE or 0.0 for ship_type in types), default=0.0)
        ships = []
        inwards = -offset.normalize() if offset else Vec2(0, 0)
        sideways = Vec2(-inwards.y, inwards.x)
        for ix, ship_type in enumerate(types):
            # A wedge: 0, 1, -1, 2, -2, …
            column = (ix + 1) // 2 * (1 if ix % 2 else -1)
            pos = offset + (sideways * column - inwards * abs(column) * 0.6) * spacing
            config = EnemyConfig(
                relative_pos=pos,
                relative_vel=inwards * SPAWN_SPEED,
                target_ship=self.nearest_player(Pos(anchor, pos)),
            )
            ships.append(self.universe.add_enemy(config, ship_type, relative_to=anchor))
        self.settle(ships, anchor, faction)
        return ships

    def settle(self, ships: list[BulletEnemy], anchor: PosVel, faction: Faction | None = None) -> None:
        """Prepare freshly spawned ships: Move them out of planets, and tell them who to fight."""
        for ship in ships:
            ship.angle = angle_of(anchor.pos_relative_to(ship))
            if faction is not None:
                ship.faction = faction
            if not self.is_clear(ship, Vec2(0, 0), ship.radius + 50):
                ship._shift(self.find_spot(ship, 300, 1200))  # noqa: SLF001
        everyone = self.universe.ships
        for ship in ships:
            ship.retarget(everyone)
        if ships:
            self.flash(ships[0])

    def spawn_squad(
        self, faction: Faction, threat: float, anchor: PosVel, offset: Vec2, max_threat: float = math.inf
    ) -> list[BulletEnemy]:
        """Spawn a mixed group of a faction's ships, worth about `threat`."""
        # Navy ships only work well in squads
        if faction == Faction.NAVY or (faction == Faction.PIRATE and random.random() < SPAWNER_CHANCE):
            spawner = spawn_pirate_raid if faction == Faction.PIRATE else spawn_navy_squad
            ships = spawner(self.universe, anchor, offset, max(1, round(threat)))
            self.settle(ships, anchor)
            return ships
        types = recruit(ship_pool(faction), threat, max_threat)[:MAX_SQUAD_SIZE]
        return self.spawn(types, anchor, offset, faction)

    def spawn_boss(
        self, anchor: PosVel, offset: Vec2, level: int, faction: Faction | None = None
    ) -> tuple[BulletEnemy, str]:
        """Spawn the boss for a `level` (starting at 0), and return it and its name.

        If there are no dedicated bosses (left), upgrades the strongest regular ship instead.
        """
        available = bosses(faction)
        if available:
            boss = self.spawn([available[min(level, len(available) - 1)]], anchor, offset, faction)[0]
            extra_levels = max(0, level - len(available) + 1)
            if extra_levels:
                self.promote(boss, boss.NAME, boss.MAX_HEALTH * (1 + 0.35 * extra_levels), boss.MAX_SHIELD + 50)
            return boss, boss.NAME
        pool = duelists(faction or random.choice([Faction.RAIDER, Faction.PIRATE]))
        strongest = sorted(pool, key=lambda t: pool[t])[-3:]
        boss = self.spawn([random.choice(strongest)], anchor, offset, faction)[0]
        self.promote(boss, random.choice(ACE_NAMES), 500 + 200 * level, 100 + 50 * level)
        return boss, boss.NAME

    def promote(self, ship: BulletEnemy, name: str, health: float, shield: float = 0.0) -> None:
        """Turn a regular ship into a named ace with a boss-bar, and at least this much health and shield."""
        health, shield = max(health, ship.MAX_HEALTH), max(shield, ship.MAX_SHIELD)
        ship.NAME = name
        ship.IS_BOSS = True
        ship.MAX_HEALTH = ship.health = ship.max_repair_health = health
        ship.MAX_SHIELD = ship.shield = shield
        ship.SHIELD_RECHARGE_RATE = min(ship.SHIELD_RECHARGE_RATE, 4.0)
        ship.SCORE_VALUE = max(500, ship.SCORE_VALUE * 4)
        ship.color = ship.color.lerp(GOLD_COLOR, 0.5)

    def remove(self, ship: BulletEnemy) -> None:
        """Let a ship jump to safety. Doesn't count as destroyed."""
        if ship in self.universe.ai_ships:
            self.flash(ship)
            self.universe.ai_ships.remove(ship)
            # Nobody should keep on chasing it
            ship.targetable = False
            ship.health = 0

    # Herding

    def jump(self, ship: BulletEnemy, anchor: PosVel) -> None:
        """Let a ship that got lost jump back to the fight, moving along with `anchor`."""
        offset = self.find_spot(anchor, *SPAWN_DISTANCE)
        ship._shift(offset - ship.pos_relative_to(anchor))  # noqa: SLF001
        ship._add_vel(anchor.vel_relative_to(ship) - offset.normalize() * SPAWN_SPEED)  # noqa: SLF001
        ship.ai.action_timer = 0.0
        ship.retarget(self.universe.ships)
        self.flash(ship)

    def herd(self, dt: float) -> None:
        """Pull ships that are too far away back towards the action."""
        anchors = self.anchors()
        if not anchors:
            return
        exempt = {id(ship) for encounter in self.encounters for ship in encounter.free_ships()}
        few_enemies = len(self.universe.enemies_of_players()) <= LAST_ENEMIES
        jumps_left = 2
        for ship in list(self.universe.ai_ships):
            if id(ship) in exempt:
                continue
            anchor = min(anchors, key=ship.distance_squared_to)
            delta = ship.pos_relative_to(anchor)
            distance = delta.length()
            last = few_enemies and are_hostile(ship.faction, Faction.PLAYER)
            if distance > (LAST_JUMP_DISTANCE if last else JUMP_DISTANCE):
                if jumps_left > 0:
                    jumps_left -= 1
                    self.jump(ship, anchor)
            elif distance > (LAST_PULL_DISTANCE if last else PULL_DISTANCE):
                change = -delta / distance * PULL_SPEED - ship.vel_relative_to(anchor)
                if change.length_squared() > 1:
                    change.scale_to_length(min(change.length(), PULL_ACCELERATION * dt))
                    ship._add_vel(change)  # noqa: SLF001

    def _keep_in_system(self, dt: float) -> None:
        """If the players are far away from the star, accelerate all ships towards it.

        That's hard to notice, because everybody is affected in the same way. But without it, chases would always
        end in the emptiness of interstellar space.
        """
        star, players = self.universe.star, self.living_players
        if star is None or not players or not players[0].targetable:
            return
        delta = players[0].pos_relative_to(star)
        distance = delta.length()
        if distance < max(DRIFT_DISTANCE * star.radius, 8000):
            return
        inwards = -delta / distance
        if players[0].vel_relative_to(star).dot(inwards) < DRIFT_SPEED:
            for ship in self.universe.ships:
                ship._add_vel(inwards * DRIFT_ACCELERATION * dt)  # noqa: SLF001

    # Encounters

    def start_random_encounter(self, choices: Iterable[type[Encounter]]) -> bool:
        """Start something that's possible right now and didn't happen recently. Return whether that worked."""
        possible = [c for c in choices if c.is_possible(self) and c not in self.recent_encounters[-2:]]
        if not possible:
            return False
        choice = random.choices(possible, [c.WEIGHT for c in possible])[0]
        self.start_encounter(choice)
        return True

    def start_encounter(self, encounter_type: type[Encounter]) -> Encounter:
        """Start an encounter immediately."""
        self.recent_encounters.append(encounter_type)
        encounter = encounter_type(self)
        self.encounters.append(encounter)
        encounter.start()
        return encounter

    def draw(self, camera: Camera, *, minimap: bool) -> None:
        """Mark whatever is important for encounters."""
        for encounter in self.encounters:
            for target in encounter.markers():
                pulse = 1 + 0.15 * math.sin(self.universe.time * 5)
                camera.draw_ring(encounter.color, target, (900 if minimap else 80 + target.radius) * pulse)
                if minimap:
                    continue
                for player in self.living_players:
                    direction = target.pos_relative_to(player)
                    if player.targetable and direction.length_squared() > 1200**2:
                        camera.draw_arrow(encounter.color, Pos(player, direction.normalize() * 110), direction, 25)


class Encounter:
    """Something special that happens for a while. Subclasses set `done` once it's over."""

    WEIGHT: ClassVar[float] = 1.0
    MIN_WAVE: ClassVar[int] = 1
    SCORE: ClassVar[int] = 300
    TICKETS: ClassVar[float] = 0.1
    """How much winning or losing this influences a battle, as a fraction of a whole fleet."""

    def __init__(self, director: ActionDirector) -> None:
        """Create an encounter, without starting it."""
        self.director = director
        self.universe = director.universe
        self.done = False
        self.time_left = 40.0
        self.color = GOLD_COLOR

    @classmethod
    def is_possible(cls, director: ActionDirector) -> bool:
        """Return whether this makes sense right now."""
        return not isinstance(director, SurvivalDirector) or director.universe.stats.wave >= cls.MIN_WAVE

    @property
    def threat(self) -> float:
        """A reasonable threat for a small group of additional ships."""
        if isinstance(self.director, SurvivalDirector):
            return max(3.0, self.director.wave_budget(self.universe.stats.wave) * 0.45)
        return 9.0

    @property
    def anchor(self) -> PosVel:
        """The player (or place) this encounter happens around."""
        return random.choice(self.director.anchors())

    def start(self) -> None:
        """Spawn things and tell the players about it."""

    def step(self, dt: float) -> None:
        """Run logic. By default, just wait for the time to run out."""
        self.time_left -= dt
        if self.time_left <= 0:
            self.on_timeout()

    def on_timeout(self) -> None:
        """React to `time_left` running out."""
        self.done = True

    def on_ship_destroyed(self, event: ShipDestroyed) -> None:
        """React to any ship getting destroyed."""

    def objective(self) -> str:
        """Describe what to do, for the hud."""
        return ""

    def markers(self) -> Sequence[Disk]:
        """Return objects that should be highlighted."""
        return ()

    def own_ships(self) -> Sequence[Ship]:
        """Return ships that aren't part of the current wave."""
        return ()

    def free_ships(self) -> Sequence[Ship]:
        """Return ships that may fly as far away as they want to."""
        return ()

    def win(self) -> None:
        """End this encounter with a reward."""
        self.done = True
        self.director.encounter_won(self)

    def lose(self) -> None:
        """End this encounter with a punishment."""
        self.done = True
        self.director.encounter_lost(self)


def alive(ships: Iterable[BulletEnemy]) -> list[BulletEnemy]:
    """Return the ships that haven't been destroyed yet."""
    return [ship for ship in ships if ship.health > 0]


class ConvoyRescue(Encounter):
    """A convoy is under attack. Keep at least one freighter alive until it can jump."""

    WEIGHT = 1.5
    MIN_WAVE = 2
    SCORE = 400

    def start(self) -> None:
        """Spawn a convoy, and attackers behind it."""
        self.time_left = 35.0
        self.color = GOOD_COLOR
        self.attackers = random.choice([Faction.RAIDER, Faction.PIRATE])
        anchor = self.anchor
        offset = self.director.find_spot(anchor, 1800, 2600)
        self.convoy: list[BulletEnemy] = [*spawn_convoy(self.universe, anchor, offset, random.randint(2, 3))]
        self.director.settle(self.convoy, anchor)
        self.total = len(self.convoy)
        if not self.convoy:
            self.done = True
            return
        spot = self.director.find_spot(anchor, 4200, 4800, angle_of(offset))
        self.director.spawn_squad(self.attackers, self.threat, anchor, spot)
        name = SIDE_NAMES[self.attackers].lower()
        self.director.announce(f"DISTRESS CALL: A convoy is being attacked by {name}!", GOOD_COLOR, 5.0)

    def step(self, dt: float) -> None:
        """Notice when all freighters are destroyed."""
        self.convoy = alive(self.convoy)
        if not self.convoy:
            self.director.announce("The convoy was lost …", BAD_COLOR)
            self.lose()
            return
        super().step(dt)

    def on_timeout(self) -> None:
        """Let the survivors escape."""
        saved = len(self.convoy)
        for ship in self.convoy:
            self.director.remove(ship)
        self.director.add_score((saved - 1) * 200)
        self.director.announce(f"{saved} of {self.total} freighters escaped. They owe you!", GOOD_COLOR)
        self.win()

    def objective(self) -> str:
        """Show the countdown."""
        return f"Protect the convoy: {self.time_left:.0f}s ({len(self.convoy)}/{self.total})"

    def markers(self) -> Sequence[Disk]:
        """Mark the freighters."""
        return self.convoy

    def free_ships(self) -> Sequence[Ship]:
        """Freighters have better things to do than following the player."""
        return self.convoy


class SupplyRun(Encounter):
    """Hostile freighters are passing by. Destroy them before they jump."""

    MIN_WAVE = 3
    SCORE = 400

    def start(self) -> None:
        """Spawn the freighters with a small escort."""
        self.time_left = 40.0
        self.color = GOLD_COLOR
        if isinstance(self.director, BattleDirector):
            self.faction = self.director.foe.faction
        else:
            self.faction = random.choice([Faction.RAIDER, Faction.PIRATE])
        anchor = self.anchor
        offset = self.director.find_spot(anchor, 2600, 3400)
        self.freighters: list[BulletEnemy] = [*spawn_convoy(self.universe, anchor, offset, 2)]
        self.director.settle(self.freighters, anchor, self.faction)
        self.total = len(self.freighters)
        escort = self.director.find_spot(anchor, 3000, 3800, angle_of(offset))
        self.director.spawn_squad(self.faction, self.threat / 2, anchor, escort)
        name = SIDE_ADJECTIVES[self.faction]
        self.director.announce(f"{name} supply run detected. Destroy the freighters!", GOLD_COLOR, 5.0)

    def step(self, dt: float) -> None:
        """Notice when all freighters are destroyed."""
        self.freighters = alive(self.freighters)
        if not self.freighters:
            self.director.announce("Supply run destroyed!", GOOD_COLOR)
            self.win()
            return
        super().step(dt)

    def on_timeout(self) -> None:
        """Let the freighters escape."""
        for ship in self.freighters:
            self.director.remove(ship)
        self.director.announce("The supplies got through.", BAD_COLOR)
        self.lose()

    def objective(self) -> str:
        """Show the countdown."""
        return f"Destroy {len(self.freighters)} freighter(s): {self.time_left:.0f}s"

    def markers(self) -> Sequence[Disk]:
        """Mark the freighters."""
        return self.freighters

    def own_ships(self) -> Sequence[Ship]:
        """Freighters don't have to be destroyed to finish a wave."""
        return self.freighters


class NavyPatrol(Encounter):
    """Some allies help for a while."""

    MIN_WAVE = 3

    def start(self) -> None:
        """Spawn allies."""
        self.time_left = random.uniform(40, 60)
        anchor = self.anchor
        spot = self.director.find_spot(anchor, 900, 1600)
        self.ships = self.director.spawn_squad(Faction.NAVY, self.threat, anchor, spot)
        self.director.announce("Navy patrol: We've got your back!", INFO_COLOR)

    def step(self, dt: float) -> None:
        """Notice when all allies are gone."""
        self.ships = alive(self.ships)
        if not self.ships:
            self.done = True
        super().step(dt)

    def on_timeout(self) -> None:
        """Let the allies leave."""
        self.done = True
        if self.ships:
            self.director.announce("Navy patrol: Duty calls, good luck out there!", INFO_COLOR)
        for ship in self.ships:
            self.director.remove(ship)


class PirateAmbush(Encounter):
    """Pirates jump in from two sides, shortly after a warning."""

    MIN_WAVE = 2

    def start(self) -> None:
        """Warn the players."""
        self.time_left = 3.0
        self.director.announce("Unknown jump signatures … it's an ambush!", BAD_COLOR, 3.0)

    def on_timeout(self) -> None:
        """Spawn the pirates."""
        self.done = True
        anchor = self.anchor
        angle = random.uniform(0, 360)
        for side in (0, 180):
            spot = self.director.find_spot(anchor, 2200, 2800, angle + side)
            self.director.spawn_squad(Faction.PIRATE, max(2, self.threat / 2), anchor, spot)


class Crossfire(Encounter):
    """Raiders and pirates have a disagreement right next to the players."""

    MIN_WAVE = 2

    def start(self) -> None:
        """Spawn both groups close to each other."""
        anchor = self.anchor
        spot = self.director.find_spot(anchor, 2800, 3600)
        sideways = spot.normalize().rotate(90) * 700
        for faction, offset in ((Faction.RAIDER, spot + sideways), (Faction.PIRATE, spot - sideways)):
            self.director.spawn_squad(faction, self.threat * 0.7, anchor, offset)
        self.director.announce("Raiders and pirates are fighting each other. Enjoy the show!", INFO_COLOR)
        self.done = True


class Bounty(Encounter):
    """A wanted criminal passes through, and only stays for a short time."""

    MIN_WAVE = 2
    SCORE = 750

    def start(self) -> None:
        """Spawn the target."""
        self.time_left = 45.0
        faction = random.choice([Faction.RAIDER, Faction.PIRATE])
        anchor = self.anchor
        types = recruit(duelists(faction), 1, 4)[:1]
        self.target = self.director.spawn(types, anchor, self.director.find_spot(anchor, 2400, 3200), faction)[0]
        health = 180 + 25 * self.universe.stats.wave
        self.director.promote(self.target, f"{random.choice(ACE_NAMES)} (WANTED)", health)
        self.director.announce(f"BOUNTY: {self.target.NAME}! Reward: {self.SCORE}", GOLD_COLOR, 5.0)

    def on_ship_destroyed(self, event: ShipDestroyed) -> None:
        """Pay the bounty, if a player deserves it."""
        if event.ship is self.target and not self.done:
            if event.killer is not None and event.killer.faction == Faction.PLAYER:
                self.director.announce(f"Bounty collected: +{self.SCORE}", GOLD_COLOR)
                self.win()
            else:
                self.director.announce("The bounty is gone, somebody else was faster.", INFO_COLOR)
                self.done = True

    def on_timeout(self) -> None:
        """Let the target escape."""
        self.done = True
        self.director.remove(self.target)
        self.director.announce("The bounty target escaped.", BAD_COLOR)

    def objective(self) -> str:
        """Show the countdown."""
        return f"Bounty: {self.time_left:.0f}s"

    def markers(self) -> Sequence[Disk]:
        """Mark the target."""
        return () if self.done else (self.target,)

    def own_ships(self) -> Sequence[Ship]:
        """Exclude the target, it doesn't have to be destroyed to finish a wave."""
        return () if self.done else (self.target,)


class Rival(Encounter):
    """An ace who flees when losing, and comes back stronger later. The third fight is the last one."""

    MIN_WAVE = 3
    WEIGHT = 1.2
    SCORE = 1000
    FLEE_HEALTH = 0.35
    LAST_FIGHT = 3
    GREETINGS: ClassVar[dict[int, str]] = {
        1: "So you're the pilot everybody talks about?",
        2: "Remember me? I fixed my ship. Now I'll break yours!",
        3: "This ends today. No more running!",
    }

    @classmethod
    def is_possible(cls, director: ActionDirector) -> bool:
        """Give the rival a few waves to repair."""
        return (
            isinstance(director, SurvivalDirector)
            and director.universe.stats.wave >= max(cls.MIN_WAVE, director.rival_returns_in_wave)
            and director.rival_fights < cls.LAST_FIGHT
        )

    def start(self) -> None:
        """Spawn the rival."""
        assert isinstance(self.director, SurvivalDirector)  # noqa: S101
        self.time_left = 80.0
        self.color = BAD_COLOR
        self.director.rival_fights += 1
        self.fight = self.director.rival_fights
        anchor = self.anchor
        pool = duelists(Faction.RAIDER)
        types = recruit(pool, 2 + 2 * self.fight, 2 + 2 * self.fight, 1)[:1]
        spot = self.director.find_spot(anchor, 2200, 3000)
        self.rival = self.director.spawn(types, anchor, spot, Faction.RAIDER)[0]
        self.director.promote(self.rival, self.director.rival_name, 150 + 130 * self.fight, 50 * self.fight)
        self.director.announce(f'{self.rival.NAME}: "{self.GREETINGS[self.fight]}"', BAD_COLOR, 5.0)

    def step(self, dt: float) -> None:
        """Flee when losing."""
        if self.done:
            return
        if self.fight < self.LAST_FIGHT and 0 < self.rival.health < self.FLEE_HEALTH * self.rival.MAX_HEALTH:
            self.flee("Argh! You haven't seen the last of me!")
            self.director.add_score(self.SCORE / 2)
            return
        super().step(dt)

    def flee(self, text: str) -> None:
        """Come back in a few waves."""
        assert isinstance(self.director, SurvivalDirector)  # noqa: S101
        self.done = True
        self.director.rival_returns_in_wave = self.universe.stats.wave + 3
        self.director.announce(f'{self.rival.NAME}: "{text}"', BAD_COLOR, 4.0)
        self.director.remove(self.rival)

    def on_timeout(self) -> None:
        """Leave, unless this is the last fight."""
        if self.fight < self.LAST_FIGHT:
            self.flee("I have better things to do. Until next time!")

    def on_ship_destroyed(self, event: ShipDestroyed) -> None:
        """Celebrate."""
        if event.ship is self.rival and not self.done:
            assert isinstance(self.director, SurvivalDirector)  # noqa: S101
            self.director.rival_fights = self.LAST_FIGHT
            self.director.announce(f"{self.rival.NAME} is no more!", GOLD_COLOR, 5.0)
            self.win()

    def markers(self) -> Sequence[Disk]:
        """Mark the rival."""
        return () if self.done else (self.rival,)

    def own_ships(self) -> Sequence[Ship]:
        """Exclude the rival, who doesn't have to be destroyed to finish a wave."""
        return () if self.done else (self.rival,)


class DerelictShip(Body):
    """An abandoned freighter."""

    HEALTH = 250.0

    def draw(self, camera: Camera, color: Color | None = None) -> None:
        """Draw a slowly tumbling wreck."""
        base = color or self.color
        dark = base.lerp(Color("black"), 0.5)
        right = vector(self.radius, self.angle)
        up = Vec2(-right.y, right.x)

        def shape(shape_color: Color, points: Sequence[tuple[float, float]]) -> None:
            camera.draw_polygon(shape_color, [Pos(self, right * x + up * y) for x, y in points])

        shape(base, [(1.5, 0.2), (1.1, 0.5), (0.2, 0.45), (0.0, 0.15), (0.3, -0.4), (1.2, -0.45)])
        shape(base, [(-0.2, 0.5), (-1.4, 0.6), (-1.5, -0.5), (0.05, -0.45), (-0.25, 0.0)])
        shape(dark, [(-1.5, 0.35), (-1.85, 0.5), (-1.85, -0.4), (-1.5, -0.3)])
        shape(dark, [(1.1, 0.15), (0.8, 0.25), (0.8, -0.15), (1.1, -0.1)])


class Derelict(Encounter):
    """A wreck that can be salvaged by staying close to it. Sometimes it's a trap."""

    WEIGHT = 1.2
    SCORE = 250
    SALVAGE_SECONDS = 3.0
    SALVAGE_DISTANCE = 450.0
    TRAP_CHANCE = 0.35

    @classmethod
    def is_possible(cls, director: ActionDirector) -> bool:
        """Don't distract from bosses."""
        return super().is_possible(director) and isinstance(director, SurvivalDirector) and not director.is_boss_wave

    def start(self) -> None:
        """Place the wreck."""
        self.time_left = 50.0
        self.color = INFO_COLOR
        self.progress = 0.0
        self.is_trap = random.random() < self.TRAP_CHANCE
        anchor = self.anchor
        # Relatively close, and moving along with the player, because maneuvering takes a while
        spot = self.director.find_spot(anchor, 1100, 1800)
        self.wreck = DerelictShip(anchor, spot, vector(random.uniform(0, 30), random.uniform(0, 360)), 40.0)
        self.wreck.angle = random.uniform(0, 360)
        self.wreck.angular_velocity = random.uniform(5, 15)
        self.universe.add_body(self.wreck)
        self.director.announce("Derelict freighter detected. Fly close to salvage it!", INFO_COLOR, 5.0)

    def step(self, dt: float) -> None:
        """Salvage while a player is close."""
        if self.wreck not in self.universe.bodies:
            self.director.announce("The derelict was destroyed.", INFO_COLOR)
            self.done = True
            return
        if any(p.distance_to(self.wreck) < self.SALVAGE_DISTANCE for p in self.director.living_players):
            self.progress += dt
        if self.progress >= self.SALVAGE_SECONDS:
            self.finish()
            return
        super().step(dt)

    def finish(self) -> None:
        """Hand out the salvage, or spring the trap."""
        self.director.heal_players(60)
        self.win()
        if self.is_trap:
            self.director.announce("Salvaged some armor … and now it's an ambush!", BAD_COLOR)
            self.director.start_encounter(PirateAmbush)
        else:
            self.director.announce(f"Salvage complete: Repaired, +{self.SCORE}", GOOD_COLOR)

    def on_timeout(self) -> None:
        """Leave the wreck alone, it's scenery now."""
        self.done = True

    def objective(self) -> str:
        """Show the progress."""
        if self.progress > 0:
            return f"Salvaging: {100 * self.progress / self.SALVAGE_SECONDS:.0f}%"
        return f"Optional: Salvage the derelict ({self.time_left:.0f}s)"

    def markers(self) -> Sequence[Disk]:
        """Mark the wreck."""
        return (self.wreck,)


SURVIVAL_ENCOUNTERS: list[type[Encounter]] = [
    ConvoyRescue,
    SupplyRun,
    NavyPatrol,
    PirateAmbush,
    Crossfire,
    Bounty,
    Rival,
    Derelict,
]


@dataclass(frozen=True)
class Theme:
    """What makes a wave special."""

    name: str
    text: str
    keywords: tuple[str, ...] = ()
    """If not empty, only use ships with one of these in their name."""
    factions: tuple[Faction, ...] = (Faction.RAIDER,)
    formation: str = "front"
    """One of "front", "pincer" or "surround"."""
    heavy: bool = False
    """Whether to use only the most dangerous ships."""
    aces: bool = False
    """Whether to upgrade a few ships, instead of spawning many."""
    budget: float = 1.0
    min_wave: int = 1

    def pool(self, faction: Faction) -> dict[ShipType, int]:
        """Return which ships can be part of the wave."""
        pool = ship_pool(faction)
        if self.keywords:
            pool = {
                t: threat
                for t, threat in pool.items()
                if any(keyword in f"{t.__name__} {t.NAME}".lower() for keyword in self.keywords)
            }
        if self.heavy and pool:
            limit = sorted(pool.values())[len(pool) * 2 // 3]
            pool = {t: threat for t, threat in pool.items() if threat >= limit}
        return pool


_RAIDER, _PIRATE = Faction.RAIDER, Faction.PIRATE
THEMES = [
    Theme("Skirmish", "Raiders on an intercept course"),
    Theme("Drone swarm", "Drones, lots of them!", ("drone", "swarm", "kamikaze"), formation="surround"),
    Theme("Snipers", "Long-range snipers. Don't fly straight!", ("snip", "rail", "laser", "beam", "lance"), min_wave=3),
    Theme("Rocket barrage", "Get your flares ready", ("rocket", "missile", "torpedo", "bomb"), min_wave=2),
    Theme("Pincer attack", "They're coming from both sides", formation="pincer", min_wave=2),
    Theme("Surrounded", "They're everywhere!", formation="surround", budget=0.85, min_wave=4),
    Theme("Heavy metal", "Few, but dangerous", heavy=True, min_wave=4),
    Theme("Veterans", "These ones have done this before", aces=True, min_wave=6),
    Theme("Pirate raid", "Arr! Your cargo or your life!", factions=(_PIRATE,), min_wave=2),
    Theme("Three-way fight", "Raiders versus pirates versus you", factions=(_RAIDER, _PIRATE), budget=1.6, min_wave=3),
]


@dataclass
class Squad:
    """Ships that will appear together, later in a wave."""

    types: list[ShipType]
    faction: Faction
    angle: float
    """The direction they'll appear in, as seen by the player."""
    aces: bool = False


class SurvivalDirector(ActionDirector):
    """Endless waves of enemies, with a boss every few waves and things happening in between."""

    WAVES_PER_BOSS = 5
    TENSION = (0.85, 1.0, 1.2, 0.75, 1.0)
    """Scales the budget within each cycle of waves: Ramp up, relax, and then there's the boss."""
    MAX_ENEMIES = 16
    """Don't add more enemies while there are this many."""
    SQUAD_INTERVAL = 16.0
    LINGER_SECONDS = 14.0
    """If only a few enemies are left, wait for this long before continuing anyway."""
    MAX_BOSS_SECONDS = 150.0

    def __init__(self, universe: Universe) -> None:
        """Start with a short breather."""
        super().__init__(universe)
        self.reserves = 1 + len(universe.player_ships)
        self.skill = 1.0
        """Adapts the budget to how well the players do."""
        self.theme = THEMES[0]
        self.recent_themes: list[Theme] = []
        self.squads: list[Squad] = []
        self.squad_timer = 0.0
        self.peak_threat = 1.0
        self.breather = 4.0
        """Remaining seconds until the next wave. 0 during waves."""
        self.linger = 0.0
        self.wave_seconds = 0.0
        self.ships_lost_in_wave = 0
        self.boss: BulletEnemy | None = None
        self.event_timer = 18.0
        self.rival_name = random.choice(ACE_NAMES)
        self.rival_fights = 0
        self.rival_returns_in_wave = 0

    def begin(self) -> None:
        """Say hello."""
        self.announce("SURVIVE", GOLD_COLOR, 3.0, big=True)

    @property
    def is_boss_wave(self) -> bool:
        """Whether the current wave has a boss."""
        return self.universe.stats.wave > 0 and self.universe.stats.wave % self.WAVES_PER_BOSS == 0

    def wave_budget(self, wave: int) -> float:
        """Return the total threat of a wave."""
        wave = max(1, wave)
        base = 3.5 + 2.3 * wave + 0.05 * wave**2
        players = 1 + 0.6 * (len(self.living_players) - 1)
        return base * self.TENSION[(wave - 1) % self.WAVES_PER_BOSS] * self.skill * players

    def wave_enemies(self) -> list[BulletEnemy]:
        """Return all enemies that have to be destroyed to finish the wave."""
        optional = {id(ship) for encounter in self.encounters for ship in encounter.own_ships()}
        return [ship for ship in self.universe.enemies_of_players() if id(ship) not in optional]

    def tick(self, dt: float) -> None:
        """Alternate between waves and breathers."""
        if self.breather > 0:
            self.breather -= dt
            self.heal_players(6 * dt)
            if self.breather <= 0:
                self.breather = 0.0
                self.start_wave()
        else:
            self._step_wave(dt)
        if self.universe.stats.wave > 0 and not self.encounters:
            self.event_timer -= dt
            boss_alive = self.boss is not None and self.boss.health > 0
            if self.event_timer <= 0 and self.intensity < HIGH_INTENSITY and not boss_alive:
                self.event_timer = random.uniform(16, 32)
                self.start_random_encounter(SURVIVAL_ENCOUNTERS)

    # Waves

    def start_wave(self) -> None:
        """Plan the next wave, and spawn its first enemies."""
        stats = self.universe.stats
        stats.wave += 1
        self.wave_seconds = 0.0
        self.linger = 0.0
        self.ships_lost_in_wave = 0
        self.boss = None
        budget = self.wave_budget(stats.wave)
        if self.is_boss_wave:
            self._start_boss_wave(budget)
        else:
            self.theme = self.choose_theme(stats.wave)
            self.recent_themes.append(self.theme)
            self.squads = self.plan(self.theme, budget)
            self.announce(f"WAVE {stats.wave}", GOLD_COLOR, 3.0, big=True)
            self.announce(f"{self.theme.name}: {self.theme.text}", INFO_COLOR, 4.5)
        opening = {"front": 1, "pincer": 2, "surround": 3}[self.theme.formation] if self.boss is None else 0
        for _ in range(max(opening, len(self.theme.factions) if self.boss is None else 0)):
            self.release_squad()

    def _start_boss_wave(self, budget: float) -> None:
        wave = self.universe.stats.wave
        anchor = random.choice(self.living_players)
        spot = self.find_spot(anchor, 2800, 3600, clearance=400)
        self.boss, name = self.spawn_boss(anchor, spot, wave // self.WAVES_PER_BOSS - 1)
        self.theme = Theme("Boss", name, factions=(self.boss.faction,))
        self.squads = self.plan(self.theme, budget * 0.7)
        self.squad_timer = self.SQUAD_INTERVAL / 2
        self.peak_threat = BOSS_THREAT
        self.announce(f"BOSS WAVE {wave}", BAD_COLOR, 3.0, big=True)
        if not bosses():  # Dedicated bosses introduce themselves
            self.announce(f"{name} is here to end this!", BAD_COLOR)

    def choose_theme(self, wave: int) -> Theme:
        """Choose a theme that's possible with the existing types of ships, and that's not repetitive."""
        if wave == 1:
            return THEMES[0]
        possible = [
            theme
            for theme in THEMES
            if theme.min_wave <= wave
            and theme not in self.recent_themes[-3:]
            and all(theme.pool(faction) for faction in theme.factions)
        ]
        return random.choice(possible or THEMES[:1])

    def plan(self, theme: Theme, budget: float) -> list[Squad]:
        """Turn a budget into squads."""
        budget *= theme.budget
        wave = self.universe.stats.wave
        squad_count = max(2, min(5, round(budget / 7)))
        if theme.formation == "surround":
            squad_count = max(3, squad_count)
        base_angle = random.uniform(0, 360)
        squads = []
        for ix in range(squad_count):
            faction = theme.factions[ix % len(theme.factions)]
            pool = theme.pool(faction) or ship_pool(faction)
            squad_budget = budget / squad_count
            if theme.aces:
                pool = duelists(faction)
            types = recruit(pool, squad_budget, 2 + wave)
            if theme.aces:
                types = types[: max(1, len(types) // 2)]
            angle = {
                "front": base_angle + ix % len(theme.factions) * 130 + random.uniform(-30, 30),
                "pincer": base_angle + 180 * ix,
                "surround": base_angle + 360 * ix / min(4, squad_count),
            }[theme.formation]
            squads.append(Squad(types[:MAX_SQUAD_SIZE], faction, angle, theme.aces))
        return squads

    def release_squad(self) -> None:
        """Spawn the next squad."""
        if not self.squads:
            return
        squad = self.squads.pop(0)
        anchor = random.choice(self.living_players)
        ships = self.spawn(squad.types, anchor, self.find_spot(anchor, *SPAWN_DISTANCE, squad.angle), squad.faction)
        if squad.aces:
            for ship in ships:
                self.promote(ship, f"Veteran {ship.NAME}", ship.MAX_HEALTH * 1.5, 60)
                ship.IS_BOSS = False
        self.squad_timer = self.SQUAD_INTERVAL
        self.peak_threat = max(1.0, sum(threat_of(ship) for ship in self.wave_enemies()))

    def _step_wave(self, dt: float) -> None:
        self.wave_seconds += dt
        enemies = self.wave_enemies()
        threat = sum(threat_of(ship) for ship in enemies)
        boss_alive = self.boss is not None and self.boss.health > 0
        if self.squads:
            # Give stressed players some time to breathe, but never let it get boring.
            self.squad_timer -= dt * (0.4 if self.intensity > HIGH_INTENSITY else 1.0)
            weakened = threat <= self.peak_threat * 0.35 and self.intensity < HIGH_INTENSITY
            if not enemies or (len(enemies) < self.MAX_ENEMIES and (self.squad_timer <= 0 or weakened)):
                self.release_squad()
            return
        if not enemies:
            self.finish_wave()
            return
        few_left = len(enemies) <= 2 or threat <= self.peak_threat * 0.2  # noqa: PLR2004
        if boss_alive:
            if self.wave_seconds > self.MAX_BOSS_SECONDS:
                self.finish_wave()
        elif few_left or self.wave_seconds > self.MAX_BOSS_SECONDS:
            self.linger += dt
            if self.linger > self.LINGER_SECONDS:
                self.finish_wave()

    def finish_wave(self) -> None:
        """Hand out a bonus and start a breather."""
        stats = self.universe.stats
        self.adapt_skill()
        bonus = 100 * stats.wave + (200 if self.ships_lost_in_wave == 0 else 0)
        text = f"Wave {stats.wave} complete: +{bonus}"
        if self.is_boss_wave and (self.boss is None or self.boss.health <= 0):
            bonus += 1000
            self.reserves += 1
            text = f"Boss defeated: +{bonus} and a reserve ship!"
        self.add_score(bonus)
        self.announce(text, GOOD_COLOR)
        # Damaged players get a longer break
        fitness = min(min(1.0, player.health / player.MAX_HEALTH) for player in self.living_players)
        self.breather = 4.0 + 5.0 * (1 - fitness) + (3.0 if self.is_boss_wave else 0.0)
        self.boss = None
        self.linger = 0.0

    def adapt_skill(self) -> None:
        """Make the game harder for good players, and easier for struggling ones."""
        fitness = min(min(1.0, player.health / player.MAX_HEALTH) for player in self.living_players)
        if self.ships_lost_in_wave > 0:
            self.skill *= 0.85
        elif fitness > 0.6 and self.wave_seconds < 60:  # noqa: PLR2004
            self.skill *= 1.07
        self.skill = max(0.6, min(1.8, self.skill))

    def objective(self) -> str:
        """Describe the state of the wave."""
        reserves = f"Reserve ships: {self.reserves}"
        if self.breather > 0:
            return f"Next wave in {math.ceil(self.breather)}s  |  {reserves}"
        remaining = len(self.wave_enemies()) + sum(len(squad.types) for squad in self.squads)
        return f"{self.theme.name}: {remaining} hostile  |  {reserves}"

    # Consequences

    def spend_reserve(self) -> bool:
        """Use one of the reserve ships."""
        if self.reserves <= 0:
            return False
        self.reserves -= 1
        left = f"{self.reserves} left" if self.reserves else "that was the last one"
        self.announce(f"Ship lost! Launching a reserve ship, {left}", BAD_COLOR)
        return True

    def on_ship_destroyed(self, event: ShipDestroyed) -> None:
        """Remember how the wave went."""
        super().on_ship_destroyed(event)
        if isinstance(event.ship, PlayerShip):
            self.ships_lost_in_wave += 1

    def encounter_won(self, encounter: Encounter) -> None:
        """Give points, repairs, and a pickup."""
        self.add_score(encounter.SCORE)
        self.heal_players(25)
        player = random.choice(self.living_players)
        spawn_pickup(self.universe, player, vector(400, random.uniform(0, 360)), Vec2(0, 0))


@dataclass
class Side:
    """One of the two fleets in a battle."""

    faction: Faction
    angle: float
    """Which direction its reinforcements come from."""
    total: float
    tickets: float
    """The threat of all ships that haven't arrived yet."""
    cooldown: float = 0.0

    @property
    def name(self) -> str:
        """What to call this side."""
        return SIDE_NAMES[self.faction]

    @property
    def color(self) -> Color:
        """The color of its messages."""
        return SIDE_COLORS[self.faction]


class FlagshipHunt(Encounter):
    """The enemy's flagship joins the battle."""

    WEIGHT = 1.3
    TICKETS = 0.15

    def start(self) -> None:
        """Spawn the flagship."""
        assert isinstance(self.director, BattleDirector)  # noqa: S101
        self.time_left = 75.0
        self.color = BAD_COLOR
        foe = self.director.foe
        spot = self.director.find_spot(self.anchor, 2600, 3400, foe.angle, 400)
        self.flagship, name = self.director.spawn_boss(self.anchor, spot, random.randint(0, 2), foe.faction)
        adjective = SIDE_ADJECTIVES[foe.faction]
        self.director.announce(f"{adjective} flagship approaching: {name}!", foe.color, 5.0, big=True)

    def step(self, dt: float) -> None:
        """Notice when it's destroyed."""
        if self.flagship.health <= 0:
            self.director.announce("The flagship is destroyed!", GOLD_COLOR, 5.0)
            self.win()
            return
        super().step(dt)

    def on_timeout(self) -> None:
        """Punish. The flagship stays, but it's no longer an objective."""
        self.director.announce("The flagship is breaking through!", BAD_COLOR)
        self.lose()

    def objective(self) -> str:
        """Show the countdown."""
        return f"Destroy the flagship: {self.time_left:.0f}s"

    def markers(self) -> Sequence[Disk]:
        """Mark the flagship."""
        return (self.flagship,)


class FreshPilots(ConvoyRescue):
    """Transports bring additional pilots, if they survive."""

    TICKETS = 0.15

    def start(self) -> None:
        """Spawn the transports behind the own lines."""
        assert isinstance(self.director, BattleDirector)  # noqa: S101
        self.time_left = 30.0
        self.color = GOOD_COLOR
        side = self.director.ally
        anchor = self.anchor
        spot = self.director.find_spot(anchor, 1200, 2000, side.angle)
        self.convoy = [*spawn_convoy(self.universe, anchor, spot, 2)]
        self.director.settle(self.convoy, anchor, side.faction)
        self.total = len(self.convoy)
        name = SIDE_ADJECTIVES[side.faction]
        self.director.announce(f"{name} transports with fresh pilots. Protect them!", GOOD_COLOR, 5.0)

    def on_timeout(self) -> None:
        """Let the transports leave."""
        for ship in self.convoy:
            self.director.remove(ship)
        self.director.announce("The transports made it. Reinforcements are coming!", GOOD_COLOR)
        self.win()

    def objective(self) -> str:
        """Show the countdown."""
        return f"Protect the transports: {self.time_left:.0f}s"


class Assault(Encounter):
    """Both sides have to destroy as much as possible."""

    KILLS = 8

    def start(self) -> None:
        """Bring in more enemies."""
        assert isinstance(self.director, BattleDirector)  # noqa: S101
        self.time_left = 45.0
        self.kills = 0
        self.faction = self.director.foe.faction
        self.director.foe.cooldown = 0.0
        self.director.announce(f"{SIDE_ADJECTIVES[self.faction]} assault! Shoot down {self.KILLS}!", BAD_COLOR, 5.0)

    def on_ship_destroyed(self, event: ShipDestroyed) -> None:
        """Count, no matter who shot it down."""
        # (Smugglers who escape are "destroyed" without a killer)
        if event.ship.faction == self.faction and event.killer is not None and not self.done:
            self.kills += 1
            if self.kills >= self.KILLS:
                self.director.announce("The assault is broken!", GOOD_COLOR)
                self.win()

    def on_timeout(self) -> None:
        """Too late."""
        self.director.announce("The assault overran our positions.", BAD_COLOR)
        self.lose()

    def objective(self) -> str:
        """Show the progress."""
        return f"Repel the assault: {self.kills}/{self.KILLS}, {self.time_left:.0f}s"


class PartyCrashers(Encounter):
    """A third faction attacks everybody."""

    WEIGHT = 0.8

    def start(self) -> None:
        """Spawn a group of whoever isn't fighting yet."""
        assert isinstance(self.director, BattleDirector)  # noqa: S101
        fighting = {side.faction for side in self.director.sides}
        faction = next(f for f in (Faction.RAIDER, Faction.PIRATE, Faction.NAVY) if f not in fighting)
        anchor = self.anchor
        angle = self.director.foe.angle + random.choice([-90, 90])
        self.ships = self.director.spawn_squad(faction, 10, anchor, self.director.find_spot(anchor, 2800, 3600, angle))
        self.time_left = 60.0
        self.director.announce(f"Uninvited guests: {SIDE_NAMES[faction]}!", SIDE_COLORS[faction], 5.0)

    def step(self, dt: float) -> None:
        """Leave after a while."""
        self.ships = alive(self.ships)
        super().step(dt)
        self.done = self.done or not self.ships
        if self.done:
            for ship in self.ships:
                self.director.remove(ship)


class Defection(Encounter):
    """Some ships of the losing side change their mind."""

    WEIGHT = 0.6

    @classmethod
    def is_possible(cls, director: ActionDirector) -> bool:
        """Only a clearly losing side has traitors."""
        if not isinstance(director, BattleDirector):
            return False
        first, second = sorted(director.sides, key=director.strength)
        return director.strength(first) < 0.75 * director.strength(second) and len(director.fleet(first)) > 4  # noqa: PLR2004

    def start(self) -> None:
        """Let some ships switch sides."""
        assert isinstance(self.director, BattleDirector)  # noqa: S101
        self.done = True
        losing, winning = sorted(self.director.sides, key=self.director.strength)
        fleet = [ship for ship in self.director.fleet(losing) if not ship.IS_BOSS]
        everyone = self.universe.ships
        for ship in random.sample(fleet, min(2, len(fleet))):
            ship.faction = winning.faction
            ship.color = ship.color.lerp(winning.color, 0.6)
            ship.retarget(everyone)
        self.director.announce(f"Treason! Some {losing.name} joined the {winning.name}!", winning.color, 5.0)


BATTLE_ENCOUNTERS: list[type[Encounter]] = [FlagshipHunt, FreshPilots, SupplyRun, Assault, PartyCrashers, Defection]


class BattleDirector(ActionDirector):
    """Two big fleets, one of them with the players in it."""

    ALLY_TOTAL = 140.0
    FOE_TOTAL = 210.0
    FIELD_THREAT = 26.0
    """How much of a side's fleet fights at once."""
    MAX_FLEET_SIZE = 13
    REINFORCEMENT_THREAT = 9.0
    REINFORCEMENT_SECONDS = 7.0
    ROUT = 0.06
    """A side that has only this fraction of its fleet left is defeated."""
    PLAYER_TICKETS = 7.0
    """What a replacement for a player's ship costs."""

    def __init__(self, universe: Universe) -> None:
        """Prepare the battle."""
        super().__init__(universe)
        self.event_timer = 0.0
        self.sides: list[Side] = []

    def begin(self) -> None:
        """Start the battle."""
        foe = random.choice([Faction.RAIDER, Faction.PIRATE])
        self.start_battle(Faction.NAVY, foe, self.ALLY_TOTAL, self.FOE_TOTAL)

    @property
    def ally(self) -> Side:
        """The players' side."""
        return self.sides[0]

    @property
    def foe(self) -> Side:
        """The other side."""
        return self.sides[1]

    def start_battle(self, first: Faction, second: Faction, first_total: float, second_total: float) -> None:
        """Bring in both fleets."""
        angle = random.uniform(0, 360)
        self.sides = [
            Side(first, angle + 180, first_total, first_total),
            Side(second, angle, second_total, second_total),
        ]
        self.event_timer = 14.0
        for side in self.sides:
            # The players start behind their allies
            distance = 700 if side is self.ally else 3600
            for ix in range(3):
                self.reinforce(side, self.FIELD_THREAT / 3, distance + 300 * (ix % 2), angle + 25 * (ix - 1))
        self.announce(f"{self.ally.name.upper()} VS {self.foe.name.upper()}", GOLD_COLOR, 4.0, big=True)

    def fleet(self, side: Side) -> list[BulletEnemy]:
        """Return a side's ships that are currently fighting."""
        return [
            ship
            for ship in self.universe.ai_ships
            if ship.faction == side.faction and not isinstance(ship, MerchantShip)
        ]

    def strength(self, side: Side) -> float:
        """Return how much of the fleet is left, from 0 to 1."""
        return (side.tickets + sum(threat_of(ship) for ship in self.fleet(side))) / side.total

    def reinforce(self, side: Side, threat: float, distance: float, angle: float) -> None:
        """Let some ships that are still waiting join the battle."""
        threat = min(threat, side.tickets)
        if threat <= 0:
            return
        anchor = random.choice(self.anchors())
        spot = self.find_spot(anchor, distance, distance + 500, angle)
        ships = self.spawn_squad(side.faction, threat, anchor, spot)
        side.tickets = max(0.0, side.tickets - sum(threat_of(ship) for ship in ships))
        side.cooldown = self.REINFORCEMENT_SECONDS

    def tick(self, dt: float) -> None:
        """Bring in reinforcements, change objectives, and notice when it's over."""
        for side in self.sides:
            side.cooldown -= dt
            fleet = self.fleet(side)
            missing = self.FIELD_THREAT - sum(threat_of(ship) for ship in fleet)
            is_needed = missing > self.REINFORCEMENT_THREAT / 2 and len(fleet) < self.MAX_FLEET_SIZE
            if side.cooldown <= 0 and is_needed:
                threat = min(missing, self.REINFORCEMENT_THREAT)
                self.reinforce(side, threat, SPAWN_DISTANCE[0], side.angle + random.uniform(-40, 40))
        if not self.encounters:
            self.event_timer -= dt
            if self.event_timer <= 0:
                self.event_timer = random.uniform(8, 16)
                self.start_random_encounter(BATTLE_ENCOUNTERS)
        for side in self.sides:
            if self.strength(side) < self.ROUT:
                self.finish_battle(self.foe if side is self.ally else self.ally, side)
                break

    def finish_battle(self, winner: Side, loser: Side) -> None:
        """End the game. The losing fleet flees."""
        for ship in self.fleet(loser):
            self.remove(ship)
        self.encounters.clear()
        if winner is self.ally:
            self.universe.stats.outcome = "victory"
            bonus = int(5000 * self.strength(winner))
            self.add_score(bonus)
            self.announce("VICTORY", GOOD_COLOR, 8.0, big=True)
            name = SIDE_ADJECTIVES[loser.faction]
            self.announce(f"The {name} fleet is fleeing! Bonus for surviving allies: {bonus}", GOOD_COLOR, 8.0)
        else:
            self.universe.stats.outcome = "defeat"
            self.announce("DEFEAT", BAD_COLOR, 8.0, big=True)
            self.announce(f"The {SIDE_ADJECTIVES[loser.faction]} fleet is retreating without you …", BAD_COLOR, 8.0)
        self.universe.stats.objective = f"Battle won by the {winner.name}"

    def objective(self) -> str:
        """Show how both fleets are doing."""
        return "  vs  ".join(f"{side.name} {100 * min(1.0, self.strength(side)):.0f}%" for side in self.sides)

    def spend_reserve(self) -> bool:
        """Take over one of the fleet's ships. There aren't infinitely many."""
        if self.ally.tickets < self.PLAYER_TICKETS:
            return False
        self.ally.tickets -= self.PLAYER_TICKETS
        self.announce("Ship lost! You're taking over one of the fleet's reserve ships", BAD_COLOR)
        return True

    def encounter_won(self, encounter: Encounter) -> None:
        """Weaken the enemy, or strengthen the own side."""
        self.add_score(encounter.SCORE)
        self.heal_players(30)
        if isinstance(encounter, FreshPilots):
            self.ally.tickets += encounter.TICKETS * self.ally.total
        else:
            self.foe.tickets = max(0.0, self.foe.tickets - encounter.TICKETS * self.foe.total)

    def encounter_lost(self, encounter: Encounter) -> None:
        """Weaken the own side, or strengthen the enemy."""
        if isinstance(encounter, SupplyRun):
            self.foe.tickets += encounter.TICKETS * self.foe.total
        else:
            self.ally.tickets = max(0.0, self.ally.tickets - encounter.TICKETS * self.ally.total)


class NoArsenal(Arsenal):
    """For players that aren't allowed to shoot."""

    def handle_shooting(self, player: PlayerShip, dt: float) -> None:
        """Don't."""

    def label(self) -> str:
        """Return what the player is doing instead."""
        return "Spectating"


class CameraOperator:
    """Smoothly moves an invisible player-ship, so that the camera following it shows interesting things."""

    MIN_FOCUS_SECONDS = 5.0
    EXPLOSION_SECONDS = 1.5
    """How long to watch an explosion for."""
    MIN_VIEW_RADIUS = 900.0
    MAX_VIEW_RADIUS = 2100.0
    MAX_FOCUS_OFFSET = 900.0
    """How far away from the center the focused ship may be, to also show whoever it's fighting."""
    STIFFNESS = 2.0
    """How quickly cameras follow, in 1/s."""

    def __init__(self, player: PlayerShip) -> None:
        """Take over `player`."""
        self.player = player
        self.focus: BulletEnemy | None = None
        self.focus_seconds = 0.0
        self.view_radius = 1500.0
        """How much space around the player should be visible."""

    def has_lost_focus(self) -> bool:
        """Return whether there's nothing to look at."""
        return self.focus is None or self.focus.health <= 0

    def choose_focus(self, interests: list[tuple[float, BulletEnemy]], dt: float) -> None:
        """Look at the most interesting out of `interests`, but don't switch too often."""
        self.focus_seconds += dt
        lost = self.has_lost_focus()
        if not interests or self.focus_seconds < (self.EXPLOSION_SECONDS if lost else self.MIN_FOCUS_SECONDS):
            return
        current = next((interest for interest, ship in interests if ship is self.focus), 0.0)
        interest, best = max(interests, key=lambda pair: pair[0])
        if lost or interest > 1.4 * current:
            self.focus = best
            self.focus_seconds = 0.0

    def adapt_view(self, ships: Iterable[Ship], dt: float) -> None:
        """Slowly zoom, so that the whole fight around the camera is visible."""
        distances = [distance for ship in ships if (distance := ship.distance_to(self.player)) < self.MAX_VIEW_RADIUS]
        radius = max(max(distances, default=0.0) + 100, self.MIN_VIEW_RADIUS)
        self.view_radius += (radius - self.view_radius) * min(1.0, 0.8 * dt)

    def steer(self, fallback: PosVel, dt: float) -> None:
        """Move like a critically damped spring, connected to the focus."""
        if self.focus is not None and self.focus.health <= 0 and self.focus_seconds < self.EXPLOSION_SECONDS:
            return  # Just keep on drifting past the explosion
        delta, delta_vel = Vec2(0, 0), Vec2(0, 0)
        if self.focus is None or self.focus.health <= 0:
            target = fallback
        else:
            target = self.focus
            opponent = self.focus.target
            distance = opponent.distance_to(target)
            if opponent.health > 0 and opponent.targetable and 0 < distance < 2 * self.MAX_VIEW_RADIUS:
                weight = min(0.5, self.MAX_FOCUS_OFFSET / distance)
                delta = opponent.pos_relative_to(target) * weight
                delta_vel = opponent.vel_relative_to(target) * weight
        delta += target.pos_relative_to(self.player)
        delta_vel += target.vel_relative_to(self.player)
        acceleration = delta * self.STIFFNESS**2 + delta_vel * 2 * self.STIFFNESS
        self.player._add_vel(acceleration * dt)  # noqa: SLF001


class SpectateDirector(BattleDirector):
    """A battle without the players. Their ships turn into invisible cameras following the most interesting fight."""

    PAUSE_SECONDS = 7.0
    ALLY_TOTAL = 115.0
    FOE_TOTAL = 115.0

    def __init__(self, universe: Universe) -> None:
        """Start the first battle."""
        self.wins: dict[Faction, int] = {}
        self.pause = 0.0
        self.heat: dict[int, float] = {}
        """How often ships were hit recently, by id."""
        self.operators = [CameraOperator(player) for player in universe.player_ships]
        self.arena_planet: Disk | None = None
        self.arena_offset = Vec2(0, 0)
        self.arena: PosVel = universe.origin
        super().__init__(universe)
        for player in universe.player_ships:
            self._make_ghost(player)
        universe.events.subscribe(ProjectileHit, self._on_projectile_hit)

    def begin(self) -> None:
        """Start the first battle."""
        # Cameras zoom depending on the distance to the nearest object, which would constantly jump around in here.
        self.universe.find_nearest_object_to = self._zoom_reference  # type: ignore[method-assign]
        # Cameras shouldn't snatch away pickups
        self.universe.systems = [s for s in self.universe.systems if not isinstance(s, PowerupSystem)]
        self._next_battle()

    def anchors(self) -> Sequence[PosVel]:
        """Fight at the arena, no matter where the cameras are."""
        return (self.arena,)

    def choose_arena(self, universe: Universe) -> None:
        """Choose a nice planet to fight next to. The fleets orbit the star along with it."""
        planets = universe.planets
        if planets:
            # The inner planets have the nicest view
            origin = universe.origin
            closest = sorted(planets, key=lambda planet: planet.distance_squared_to(origin))[:8]
            self.arena_planet = random.choice(closest)
            outwards = self.arena_planet.pos_relative_to(universe.origin).normalize()
            self.arena_offset = outwards.rotate(random.uniform(-60, 60)) * (self.arena_planet.radius + 1200)
        else:
            self.arena_planet = None
            pos = vector(random.uniform(6000, 12000), random.uniform(0, 360))
            self.arena = PosVel(universe.origin, pos, Vec2(0, 0))
        self._move_arena()

    def _move_arena(self) -> None:
        if self.arena_planet is not None:
            self.arena = PosVel(self.arena_planet, self.arena_offset, Vec2(0, 0))

    # Cameras

    @staticmethod
    def _make_ghost(player: PlayerShip) -> None:
        """Make a player invincible, invisible, and unable to interact with anything."""
        player.health = player.max_repair_health = math.inf
        player.shield = player.MAX_SHIELD = 0
        player.targetable = False
        player.arsenal = NoArsenal()
        player.flare_cooldown_timer = player.boost_cooldown_timer = math.inf
        player.swept_intersects_disk = lambda _other, _dt: False  # type: ignore[method-assign, assignment]
        player.intersects_disk = lambda _other: False  # type: ignore[method-assign, assignment]
        player.bounce_disks = lambda _other: None  # type: ignore[method-assign, assignment]
        player.handle_input = lambda _keys: None  # type: ignore[method-assign, assignment]
        player.draw = lambda _camera, _color=None: None  # type: ignore[method-assign, assignment]

    def _place_cameras(self) -> None:
        """Move all cameras to the arena at once."""
        for player in self.universe.player_ships:
            player._shift(self.arena.pos_relative_to(player))  # noqa: SLF001
            player._add_vel(self.arena.vel_relative_to(player))  # noqa: SLF001

    def _zoom_reference(self, pos: Pos) -> PosVel | None:
        """Return something at the edge of what should be visible around the camera at `pos`."""
        operator = min(self.operators, key=lambda operator: pos.distance_squared_to(operator.player))
        return PosVel(operator.player, Vec2(operator.view_radius, 0), Vec2(0, 0))

    def _on_projectile_hit(self, event: ProjectileHit) -> None:
        self.heat[id(event.ship)] = self.heat.get(id(event.ship), 0.0) + 1

    def interest(self, ship: BulletEnemy) -> float:
        """Return how interesting it is to watch a ship."""
        score = min(4.0, self.heat.get(id(ship), 0.0))
        score += 3.0 * ship.IS_BOSS
        if ship.target.health > 0 and ship.is_hostile_to(ship.target):
            distance = ship.distance_to(ship.target)
            score += 3.0 * max(0.0, 1 - distance / 4000)
        # The fight should look big, so prefer the middle of it
        score += sum(0.5 for other in self.universe.ai_ships if other.distance_squared_to(ship) < 1800**2)
        return score

    def _direct_cameras(self, dt: float) -> None:
        """Let every camera look at something interesting, but not at the same thing."""
        self.heat = {ship: heat * 0.5**dt for ship, heat in self.heat.items() if heat > 0.05}  # noqa: PLR2004
        interests = [(self.interest(ship), ship) for ship in self.universe.ai_ships]
        for operator in self.operators:
            others = [other.focus for other in self.operators if other is not operator]
            operator.choose_focus([pair for pair in interests if pair[1] not in others] or interests, dt)
            operator.adapt_view(self.universe.ai_ships, dt)

    def on_ship_destroyed(self, event: ShipDestroyed) -> None:
        """Keep on watching the explosion for a moment."""
        super().on_ship_destroyed(event)
        for operator in self.operators:
            if event.ship is operator.focus:
                operator.focus_seconds = 0.0

    def step(self, dt: float) -> None:
        """Move the cameras."""
        self._move_arena()
        super().step(dt)
        for operator in self.operators:
            operator.steer(self.arena, dt)

    # Battles

    def tick(self, dt: float) -> None:
        """Start the next battle a while after the previous one."""
        self._direct_cameras(dt)
        if self.pause <= 0:
            super().tick(dt)
            return
        self.pause -= dt
        if self.pause <= 0:
            self._next_battle()

    def _next_battle(self) -> None:
        """Start a battle between random sides, at a new place."""
        for ship in list(self.universe.ai_ships):
            self.remove(ship)
        for operator in self.operators:
            operator.focus = None
        self.heat.clear()
        self.choose_arena(self.universe)
        self._place_cameras()
        first, second = random.sample([Faction.NAVY, Faction.RAIDER, Faction.PIRATE], 2)
        self.start_battle(first, second, self.ALLY_TOTAL, self.FOE_TOTAL * random.uniform(0.85, 1.15))

    def add_score(self, points: float) -> None:
        """Ignore points, nobody is playing."""

    def _show_hints(self, dt: float) -> None:
        """Don't explain how to fight, nobody is playing."""

    def finish_battle(self, winner: Side, loser: Side) -> None:
        """Count the win. The game goes on."""
        for ship in self.fleet(loser):
            self.remove(ship)
        self.encounters.clear()
        self.wins[winner.faction] = self.wins.get(winner.faction, 0) + 1
        self.pause = self.PAUSE_SECONDS
        self.announce(f"{SIDE_ADJECTIVES[winner.faction].upper()} VICTORY", winner.color, self.PAUSE_SECONDS, big=True)
        self.announce(self.tally(), INFO_COLOR, self.PAUSE_SECONDS)

    def tally(self) -> str:
        """Summarize who won how often."""
        return "Wins: " + ", ".join(f"{SIDE_NAMES[faction]} {count}" for faction, count in self.wins.items())

    def objective(self) -> str:
        """Show how both fleets are doing, and who won previous battles."""
        if self.pause > 0:
            return f"{self.tally()}  |  Next battle in {math.ceil(self.pause)}s"
        return super().objective() + (f"  |  {self.tally()}" if self.wins else "")


DIRECTORS: dict[str, type[Director]] = {
    "Classic": ClassicDirector,
    "Survival": SurvivalDirector,
    "Fleet battle": BattleDirector,
    "Spectate battle": SpectateDirector,
}


def create_director(universe: Universe, mode: str) -> Director:
    """Create the director for a `GameMode`'s value."""
    return DIRECTORS[mode](universe)
