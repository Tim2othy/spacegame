![Screenshot of a 2D space-videogame](./banner.jpg)

Fun small game we're making. Give us feedback, or just play the game.

You can play the game in the web [here](https://tim2othy.github.io/spacegame/build/web) or locally by following the instructions below.
I'd recommend playing it locally, as then there are many more features and it runs smoother.

## How to Play
Quick start: click LAUNCH (or press Enter), then hold the up arrow to fly away from the station. Left/right turn the ship.

The start menu picks the mode, fire control, system size, players, steering and keyboard layout (click a setting to change it).

- **Career**: start docked at Haven. Click a contract or upgrade in the station menu (or press its number), earn credits, upgrade the ship.
- **Skirmish**: just you against a few pirates.
- **Fire control** changes the whole game:
    - *Auto-aim*: the turret computes the lead and fires by itself (fire key toggles "weapons free"). You fly, dodge and manage the crew.
    - *Manual*: point the ship and shoot yourself. A lead pip shows where to aim.

Press F1 in game for the full help.

### Controls

| Action | Arrows (default) | Dvorak | WASD (player 2) |
| --- | --- | --- | --- |
| Move / turn | arrow keys | C D R N | W A S D |
| Fire (auto: toggle weapons free) | Return | O | Space |
| Flares | M | E | E |
| Boost | B | I | G |
| EVA: send crew out / recall | N | U | Q |
| Hail tug / request tow | H | A | R |
| Autopilot: match velocity with target | J | P | F |
| Next target | K or Tab | Y or Tab | T |

Mouse wheel or `-` `=` zoom, F2 pauses, click (or number keys) picks contracts and upgrades while docked, Esc returns to the menu.

Enemies have exactly the same ship and weapons as you.

### How space works here
- No friction. You keep your velocity until you burn against it.
- Fuel is delta-v: speeding up by 1000 and slowing down again costs 2000. The NAV panel tells you when to start braking.
- Everything is relative. Speeds are shown relative to your target or the local frame (nearby station or dominant planet).
- Fuel planning:
    - To a neutral place and back: 1/4 of the tank to speed up, 1/4 to brake, the same for the return.
    - If home catches you: 1/3 out, 1/3 to brake, 1/3 back. Then hail a tug: it matches your velocity and refuels you, however fast you go, and can tow you home.
    - Between two friendly stations: burn everything, get caught, refuel, burn everything again.
- Repairs only happen while the main engine is off and nobody is shooting at you.
    - Crew inside patch the hull. Crew on EVA repair faster and fix structural damage.
    - Burning the engine (or spinning hard) throws EVA crew off the hull. They drift with the velocity you had and have 90 s of oxygen: go back, match velocity, pick them up.
    - Bringing crew back in takes 2.5 s each through the airlock. Under fire you have to choose: dodge now and risk them, or bring them in first.
    - The turret needs someone inside.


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
