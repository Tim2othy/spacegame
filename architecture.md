SpaceGame Technical Documentation

# Overview
SpaceGame is a 2D space game featuring planets, stars, ships, and physics-based interactions including gravity and collisions.
The game tries to obey the laws of relativity. For a spaceship flying through space the notion of an "absolute speed" shouldn't make any sense. And nowhere in the game
should relativity be violated.

It has to run in the browser using pygbag. So there are no dependencies besides pygame-ce, no threads, and no asset files: Everything
you see and hear is generated.


## Extending the game

Don't grow `universe.py`. Instead, write a `System` (systems.py) and add it in `Universe.from_options`.

- A `System` has `step(dt)`, `draw_background`, `draw` (both worldspace) and `draw_hud` (surfacespace).
- `universe.events` (events.py) is an `EventBus`. Subscribe to `ShipDestroyed`, `ProjectileHit`, `Explosion`, `Message`, …
- Ships, projectiles and bodies have `on_step(universe, dt)`, and `on_destroyed`/`on_hit`/`on_expired` hooks.
- `Body` (physics.py) is anything destructible that isn't a ship. Add it with `universe.add_body`.
- `Faction` (ship.py) decides who shoots at whom. AI-ships retarget to the closest hostile ship every second.
- `universe.explode(source, radius, damage, owner)` makes explosions. Release projectiles using `ship.launch(...)`.
- `universe.stats` is written by the director (director.py) and read by the hud (hud.py).
- The main loop always steps the universe in steps of 0.01s, so logic doesn't depend on the frame rate.

Recipes:

- **A new enemy**: Subclass `BulletEnemy` (or one of its more capable subclasses, see below). Set `NAME`, `MAX_HEALTH`, `SCORE_VALUE`, …
  Add it to its module's `…_THREAT` dict, then the directors will use it. A threat of 2 is a basic gunner. Special enemies have a `HINT`, which is shown
  the first time that one appears.
- **A boss**: Set `IS_BOSS = True`, and it gets a health bar at the top of the screen.
- **A new weapon**: Subclass `Weapon` in weapons.py, and add it to the list of weapons that can be found as pickups.
- **Something happening during a game**: Subclass `Encounter` in director.py.
- **Telling the player something**: `universe.events.emit(Message(text, color, seconds, big=...))`.


# The files

## Foundation

- **physics**: `Pos` → `PosVel` → `Disk` → `Mover`. Positions and velocities are private, use `pos_relative_to` and `vel_relative_to`.
    - `Disk`: Has a radius and a mass (growing with radius³), can be pushed, attracted, and bounced off of.
    - `Body`: A `Disk` with health.
    - `Mover`: Has an angle, thrusters and fuel. Ships and projectiles are movers.
    - `Particle`: A pixel that fades away.
    - `SpatialGrid`: Quickly finds disks close to a position.
- **events**: All events, the `EventBus`, and `GameStats`.
- **systems**: The base class `System`.
- **universe**: `Universe` contains the star, planets, bodies, ships, their projectiles, and systems. It's responsible for gravity, collisions, explosions and
  removing whatever was destroyed. `Universe.from_options` creates one from the `UniverseOptions` of the menu.
- **profiler**: Decorate functions with `global_profiler.profile_method` to see how long they take when the game exits.

## Ships and what they shoot

- **projectiles**: `Bullet`, `Rocket` (homing), `Missile` (homing, for longer) and `Flare` (distracts both).
- **ship**: `Ship` with its gun, flares, boost and repairs. `PlayerShip` and its controls (`ShipInputTank`, `ShipInputAbsolute`).
  The original enemies `BulletEnemy`, `RocketEnemy` and `MissileEnemy`, with their `EnemyAI`.
- **enemies**: More raiders, based on `SpecialEnemy` and `SpecialAI`: Kamikaze, sniper, swarm drone, minelayer, bulwark, phantom, splitter, carrier and mender.
- **pirates**: `PirateShip`s. Each has a `maneuver` (how to move) and a `script`, which is a generator that reads like "telegraph, wait, shoot".
  There are three bosses, and treasure chests.
- **navy**: The players' allies, and freighters. `Squad`s fly in formation, using the `FleetAI`. Bigger ships have `Turret`s.
- **weapons**: `WeaponSystem` gives every player a `PlayerArsenal`, containing `Weapon`s and the EMP. Whatever weapons leave behind is an `Effect`.
- **powerups**: `PowerupSystem` drops `Pickup`s where ships got destroyed.
- **hazards**: `HazardSystem` places asteroids, comets, fuel canisters, derelicts, nebulae, black holes and wormholes around the players, and lets the star erupt.

## The game

- **director**: Spawns ships, keeps the score and decides who has won. There's one `Director` for each `GameMode`. In all but the classic mode, `Encounter`s
  (distress calls, bounties, ambushes, …) happen in the middle of the action. When spectating, a `CameraOperator` steers an invisible player-ship.
- **main**: `Game` is the window. It shows the menu, the briefing, pause and end screens, and runs the main loop. `BestScores` are stored in the user's config folder.

## What you see and hear

- **camera**: `Camera` transforms worldspace into surfacespace, and has functions for drawing.
    - It follows its `tracking`, and zooms so that its `target` (the closest enemy) fits on screen. The other `subjects` only influence it a bit.
    - It never zooms out so far that ships become tiny. The hud has arrows and a minimap for whatever is outside of the screen.
    - `add_trauma` shakes it.
- **effects**: `EffectSystem` draws the sky, explosions, trails, shields, … It also tells cameras what to look at, and slows down time when a boss dies.
- **hud**: `HudSystem` draws everything in surfacespace. If there's too much to say, it drops messages, chatter first. What was just picked up is
  shown next to the ship. Spectators get a different hud about the battle. `TextRenderer` is also used by the menu.
- **sounds**: `SoundSystem` translates events into sounds. Everything is synthesized when it's first needed.


# Every frame

1. `main` lets the players control their ships, and calls `universe.step(0.01)` as often as needed to catch up with the real time.
2. `universe.step` moves everything, applies gravity, bounces and hits, removes whatever was destroyed, and then calls `step` of all systems.
3. For every player, `universe.draw(camera)` draws the world: first the backgrounds of all systems, then objects, then the foreground of all systems.
4. `universe.draw_hud(camera, player)` draws what's fixed to the screen.


# How thrusters work

`Mover.step` applies forces based on `rotation_state` and `thrust_state`, as long as there's enough fuel. What sets those states is different:

### PlayerShip

- `handle_input` asks its `ship_input` for the `ShipActions` belonging to the pressed keys.
- `ShipInputTank` counts for how long a key was pressed, and brakes the rotation for just as long afterwards.
- `ShipInputAbsolute` remembers the direction you want to fly to, and uses `calculate_rotation` to turn there.

### AI-ships

- `EnemyAI.step` calls `_match`, which chooses one of the `_execute_...` methods. It sets `desired_direction` and the ship's `thrust_state`.
- `_avoid` overrides that if the ship is about to crash into a planet or the star.
- `calculate_rotation` transforms the `desired_direction` into a `rotation_state`, braking just in time.
