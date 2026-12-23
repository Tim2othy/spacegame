SpaceGame Technical Documentation

# Overview
SpaceGame is a 2D space simulation game featuring planets, stars, ships, and physics-based interactions including gravity and collisions.
The game tries to obey the laws of relativity. For a spaceship flying through space the notion of an "absolute speed" shouldn't make any sense. And nowhere in the game
should relativity be violated.

Positions and velocities are private: `Pos.pos_relative_to(other)`, `PosVel.vel_relative_to(other)` are the only way to read them.
New code should keep it that way. `PosVel._snap_to(other, rel_pos, rel_vel)` exists for things that are rigidly attached
(docked ships, towed ships, kinematic station orbits).


# Files

Simulation
- `physics.py`: `Pos`, `PosVel`, `Particle`, `Disk`, `Mover`.
    - `Mover` has the engine model. Fuel is measured in delta-v: thrusting with acceleration `a` for `dt` costs `a * dt`.
      Rotation thrusters (RCS) cost a little fuel too.
    - `Disk.swept_intersects_disk` is used for bullets, so fast bullets can't tunnel through ships.
- `universe.py`: `Star`, `Planet`, `Universe`.
    - `Universe.step` order: planets, stations, ships, loose objects, particles, gravity, bounces, bullets,
      crew/docking/contracts, removals, attachments.
    - When there is a star, planets only feel the star's gravity ("on rails"). Ships, pickups and crew feel everything.
    - `local_frame(pos)`: the frame speeds are shown in (station within 4000, else the dominant body).
- `ship.py`: `Ship`, `PlayerShip`, enemies (`BulletEnemy` "Raider", `RocketEnemy` "Lancer", `MissileEnemy` "Hunter"),
  `EnemyAI`, inputs (`KeyBindings`, `ShipInputTank`, `ShipInputAbsolute`).
- `autopilot.py`: pure math for steering.
    - `intercept_time` / `lead_point`: where to aim at a target moving at constant velocity.
    - `rendezvous_acceleration`: come to rest next to a moving target (braking-curve velocity profile).
    - `steer`: turn a desired acceleration into rotation and thrust states (ships only push along their axis).
- `weapons.py`: `FireControl` (MANUAL / AUTO) and `Turret` (slews toward the lead point, reports a firing solution).
- `crew.py`: `CrewSystem` (airlock queue, EVA, grip), `FloatingCrew` (thrown-off crew drifting with 90 s of oxygen).
- `stations.py`: `Station` (kinematic circular orbit, infinite mass, docking, defence turret) and `Tug`.
    - Tug state machine: OUTBOUND (rendezvous with the client) → SERVICING (attached, transfers fuel)
      → TOWING (optional, brings the client home) → RETURNING → DONE.
- `missions.py`: `Pickup`, `Contract`, `Career` (credits, upgrades, contract progress).
- `projectiles.py`: `Bullet`, `Rocket`, `Missile`, `Flare`.

Game
- `world.py`: `GameOptions`, `build_world` (star, planets, stations, players, pirates) and `Director`
  (offers contracts, spawns contract targets and ambushes, checks skirmish victory).
- `game.py`: `Game`, one camera + HUD per player, keyboard events, overlays.
- `main.py`: window, menu ↔ game loop, fixed physics timestep (1/120 s) with an accumulator.
- `menu.py`: start menu.

Presentation
- `camera.py`: `Camera`. Auto-zoom from the distance to the nearest surface, speed look-ahead and combat framing,
  smoothed in log-space; mouse-wheel bias on top. The view is screen-size independent.
- `graphics.py`: palette, cached text, glow sprites, starfield, HUD panel/bar primitives.
- `hud.py`: `Hud`: trajectory prediction, velocity markers, labels, off-screen markers, ship/NAV/contract panels,
  radar, station menu, help.
- `profiler.py`: profiling helpers.


# Class hierarchy

- **Pos**
    - **Camera**
    - **PosVel**
        - **Particle**
        - **Disk**
            - **Star**, **Planet**, **Station**, **Pickup**, **FloatingCrew**
            - **Mover** (engine, fuel)
                - **Bullet** → **Flare**, **Rocket** → **Missile**
                - **Ship**
                    - **PlayerShip**
                    - **Tug**
                    - **BulletEnemy** → **RocketEnemy**, **MissileEnemy**


# How control works

Every ship ends up with a `rotation_state` and a `thrust_state`; `Mover.step` turns those into forces and fuel use.

- **PlayerShip**: `handle_input(keys)` asks its `ShipInput` for `ShipActions`.
    - Tank controls: left/right turn, up/down burn forward/backward. Releasing a turn key brakes the rotation symmetrically.
    - Absolute controls: the ship turns toward the held direction and burns once aligned.
    - The autopilot (match velocity) and docking override the keys.
- **EnemyAI**: every second it re-evaluates `engaged` (target in sensor range), `can_see_target` (in firing range) and
  `low_health`, then picks a behaviour: loiter at its anchor, search (rendezvous to a standoff distance), aim, retreat
  or heal. In AUTO mode the turret aims and the hull jinks now and then.
- **Tug**: its state machine calls `rendezvous_acceleration` + `steer`.


# Mechanics in numbers
- Player: 4000 delta-v, ~250 acceleration. Enemies have much bigger tanks.
- Repairs: 0.5 hull/s per crew inside, 2 hull/s per crew on EVA (EVA also restores structure). Only with the engine off
  and no hits in the last second.
- EVA: grip drains when acceleration > 60 or spin > 140°/s. A short tap is survivable, a full burn isn't.
  A hit kills each crew member on the hull with probability 0.3.
- Docking: within 45 of the station's hull and slower than 40 relative to it. Docked ships sit on the station's outer
  side, nose away from its planet, so "forward" always undocks into open space.
- Enemies have the same hull and weapons as the player. Pirate nests start out of sensor range of home.
