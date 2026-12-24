![Screenshot of a 2D space-videogame](./banner.jpg)

Fun small game we're making. Give us feedback, or just play the game.

You can play the game in the web [here](https://tim2othy.github.io/spacegame/build/web) or locally by following the instructions below.
I'd recommend playing it locally, as then there are many more features and it runs smoother.

## How to Play
Choose what to play in the menu using the arrow keys, and start with Enter. The menu and the pause screen always show the controls
for the options you've selected. By default, those are made for a Dvorak keyboard. Turn "Dvorak keys" off to use these instead:

|                | Player 1    | Player 2 |
|----------------|-------------|----------|
| Turn or fly    | Arrow keys  | WASD     |
| Shoot          | Return      | Space    |
| Flares         | M           | E        |
| Boost          | B           | G        |
| Next weapon    | N           | Q        |
| Special        | V           | F        |

P or Escape pauses the game, F3 shows the frames per second, F4 mutes the sound.

- With "Tank controls", two keys turn your ship and two are for its engines. Without them, just press the direction you want to fly to.
- Watch the bars in the bottom left. The dark part of your hull's bar gets repaired if you don't get hit and don't use your engines for a while.
- Arrows close to the edge of the screen point at ships you can't see:
  Red ones are raiders, purple ones are pirates, blue ones are your allies. Small blinking ones are missiles chasing you.
- Missiles are distracted by flares.

I recommend starting in a small solar system, because everything is closer together.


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
