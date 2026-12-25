![Screenshot of a 2D space-videogame](./banner.jpg)

Fun small game we're making. Give us feedback, or just play the game.

You can play the game in the web [here](https://tim2othy.github.io/spacegame/build/web) or locally by following the instructions below.
I'd recommend playing it locally, as then there are many more features and it runs smoother.

## How to Play
Choose what to play in the menu using the arrow keys, and start with Enter. The menu and the pause screen always show the controls
for the options you've selected, and every game starts with a reminder. By default, the controls are made for a Dvorak keyboard.
Turn "Dvorak keys" off to use the arrow keys instead. With two players, there are only these:

|                          | Player 1    | Player 2 | Dvorak                      |
|--------------------------|-------------|----------|-----------------------------|
| Turn left / right        | Left, Right | A, D     | D, N                        |
| Fly forward / backward   | Up, Down    | W, S     | C, R                        |
| Shoot                    | Enter       | Space    | O                           |
| Flares                   | M           | E        | E                           |
| Boost                    | B           | G        | I                           |
| Next weapon              | N           | Q        | T                           |
| EMP                      | V           | F        | H                           |

P or Escape pauses the game, F3 shows the frames per second, F4 mutes the sound.
With "Tank controls" off, you just press the direction you want to fly to, using the same four keys.

I recommend starting in a small solar system, because everything is closer together.

### Modes
- **Survival**: Waves of enemies that keep getting stronger, with a boss every now and then. You have a few reserve ships.
- **Fleet battle**: You and the navy against a fleet of raiders or pirates. The bars at the top show how much of both fleets is left.
- **Classic**: The original game. Three enemies, no reserves.
- **Spectate battle**: Lean back and watch.

### Staying alive
- Your ship keeps drifting until you brake. Planets and the star attract you, and crashing into them hurts.
- Arrows close to the edge of the screen point at ships you can't see: Red ones are raiders, purple ones are pirates, blue ones are your allies.
  They flash when somebody out there shoots at you. Small blinking ones are missiles chasing you.
- Flares distract missiles. The EMP stuns enemies around you, wipes out their bullets, and even throws the closest ones back.
- The dark part of your hull's bar gets repaired if you don't get hit and don't use your engines for a while.
- Bullets don't care who they hit. That's true for yours, but also for your enemies'.

### Weapons
The autocannon never runs out of ammo. Destroyed ships sometimes drop other weapons, or things like repairs, shields and wingman drones.

- **Scattergun**: Devastating from up close.
- **Railgun**: Hold to charge, release to fire. Pierces everything but planets.
- **Swarm**: Homing rockets for everyone in front of you.
- **Arc Caster**: Lightning that jumps between enemies. Short range, but you don't have to aim well.
- **Mines**: For whoever is chasing you.
- **Ripper**: Saw blades that jump from enemy to enemy.
- **Singularity**: A black hole. Don't stand too close.

### Enemies
- **Raiders** (red): Besides gunners, rocketeers and missileers there are exploding kamikazes, snipers (dodge when the laser stops moving), drones and
  the carriers building them, minelayers, bulwarks (get behind their shield), cloaked phantoms, splitters, and menders (destroy those first).
- **Pirates** (purple): Skiffs hunt in pairs, harpooners drag you around, boarders drink your fuel, galleons fire broadsides, and
  smugglers run away with their treasure. And then there are their captains …

Space itself is dangerous too: Watch out for asteroids, comets, black holes, and for solar flares, which you can hide from behind a planet.


## Building
Requires [uv](https://docs.astral.sh/uv/), which installs all dependencies, including python, automatically. Running the game locally:

```sh
uv run src/main.py
```

Build the game for the web using pygbag (while this is running, open <localhost:8000>):

```sh
uv run pygbag src/main.py
```

Run tests with:

```sh
uv run pytest
```
