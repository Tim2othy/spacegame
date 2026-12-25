"""Procedurally generated sound effects and music.

There are no audio files. Everything is synthesized with a bit of math:

- "Recipes" (`_autocannon`, `_explosion`, …) create mono samples as lists of floats at `RATE`, bit by bit. `SPECS` says
  how loud, how often and how important each of them is.
- `_Engine` converts them to whatever the mixer wants, once per process, and decides what may be heard: Every
  sound has a rate limit, and the sum of the peaks of all playing sounds is kept below what would clip.
- `_Music` layers quiet pads with a bass and drums that fade in when hostile ships are close.
- `SoundSystem` translates events of a universe into sounds.

If there is no audio device, all of this silently does nothing.

A projectile-class may choose its sound with a class attribute, e.g. `SOUND = "rail"`. See `SPECS` for the names.
Use `play_in(universe, "pulse", ship)` for things that there's no event for, and `play_ui("select")` in menus.
"""

from __future__ import annotations

import math
import sys
import time
from array import array
from dataclasses import dataclass, replace
from functools import cache, lru_cache, partial
from itertools import accumulate, islice, pairwise, repeat
from operator import mul
from random import Random
from typing import TYPE_CHECKING, Any

import pygame

from events import (
    BodyDestroyed,
    Boosted,
    Explosion,
    Message,
    PickupCollected,
    ProjectileHit,
    ShipBounced,
    ShipDestroyed,
    ShotFired,
)
from projectiles import Flare, Missile, Rocket
from ship import PlayerShip
from systems import System

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Iterator

    from physics import Pos
    from universe import Universe

RATE = 22050
"""Samples per second of the synthesis. The mixer may use a different rate."""
DEFAULT_VOLUME = 0.7
CHANNELS = 24
"""For sound effects. Music has its own."""
MUSIC_HEADROOM = 0.36
MAX_PEAK_SUM = 1.5
"""Never let sounds add up to more than this (before applying the volume), even if the volume is low."""
MIXER_LATENCY = 0.08
STARTUP_SECONDS = 0.5
"""How long creating the first `SoundSystem` may spend on synthesis. The rest is done bit by bit in `step`."""
STEP_SYNTHESIS_SECONDS = 0.001
URGENT_SYNTHESIS_SECONDS = 0.004
"""The same, if there's a sound that should already be playing."""
MAX_DELAY = 0.2
"""Sounds that couldn't be created in time are still played this many seconds later, but not after that."""

HEARING_DISTANCE = 1500.0
"""At this distance, sounds are half as loud. Twice the `reach` of a sound doubles that."""
MIN_GAIN = 0.05
PAN_DISTANCE = 1200.0
MAX_PAN = 0.7
SPLITSCREEN_PAN = 0.3
LOW_HEALTH = 0.3
LOW_HEALTH_INTERVAL = 1.4
LOW_HEALTH_URGENT_SECONDS = 6.0
"""After this time the player knows, so the warning gets quieter."""
MIN_BOUNCE_SPEED = 40.0
COMBAT_DISTANCE = 5000.0

type Samples = list[float]
type Steps = Generator[None, None, Samples]
"""Samples that are still being created, with a break after every `CHUNK` so that the game doesn't stutter.

Everything slow returns this and also accepts it, so recipes can be written as if there were no breaks.
Unlike a list, it can only be used once. Within a generator, use `_get` if you need the samples themselves.
"""
CHUNK = 2048

_rng = Random(1337)  # Our own, so that sounds don't influence the simulation's randomness.


def _now() -> float:
    """Return the time in seconds. Sounds are played in real time, even if the universe runs in slow-motion."""
    return time.perf_counter()


# ---------------------------------------------------------------- Synthesis


def _get(samples: Samples | Steps) -> Steps:
    """Finish creating `samples`, unless that already happened."""
    return samples if isinstance(samples, list) else (yield from samples)


def _run(steps: Steps) -> Samples:
    """Create samples without taking any breaks."""
    while True:
        try:
            next(steps)
        except StopIteration as stop:
            return stop.value


def _chunks(n: int) -> Iterator[range]:
    """Split `range(n)` into parts that are quick to process."""
    return (range(start, min(n, start + CHUNK)) for start in range(0, n, CHUNK))


_noise: Samples = []


def _white_noise(n: int) -> Samples:
    """Return `n` samples of noise, from a random place in a shared buffer."""
    if not _noise:
        _noise.extend([_rng.random() * 2 - 1 for _ in range(3 * RATE)])
    start = _rng.randrange(len(_noise) - n)
    return _noise[start : start + n]


def _swell(samples: Samples | Steps, attack: float) -> Steps:
    """Fade in over `attack` seconds."""
    samples = yield from _get(samples)
    n = min(len(samples), int(attack * RATE))
    return [x * i / n for i, x in enumerate(samples[:n])] + samples[n:]


def _release(samples: Samples) -> Samples:
    """Fade out the last few milliseconds, as most sounds haven't completely decayed when they end."""
    n = min(len(samples), RELEASE)
    return samples[:-n] + [x * (n - i) / n for i, x in enumerate(samples[-n:], 1)]


@lru_cache(maxsize=8)
def _decay(n: int, speed: float) -> Samples:
    """Return `n` samples of `exp(-speed * t)`."""
    return list(accumulate(repeat(math.exp(-speed / RATE), n - 1), mul, initial=1.0))


def _sweep(seconds: float, start_hz: float, end_hz: float, bend: float, decay: float) -> Steps:
    """Return a sine gliding from one frequency towards another. Bigger `bend` and `decay` mean faster."""
    n = int(seconds * RATE)
    w = 2 * math.pi * end_hz / RATE
    glide = 2 * math.pi * (start_hz - end_hz) / bend
    sin = math.sin
    waves = zip(range(n), _decay(n, bend), _decay(n, decay), strict=True)
    out: Samples = []
    for chunk in _chunks(n):
        yield
        out += [sin(w * i + glide * (1 - bending)) * gain for i, bending, gain in islice(waves, len(chunk))]
    return _release(out)


def _noise_sweep(seconds: float, start_hz: float, end_hz: float, bend: float, decay: float) -> Steps:
    """Return low-passed noise, whose cutoff glides from one frequency towards another."""
    end = 1 - math.exp(-2 * math.pi * end_hz / RATE)
    extra = 1 - math.exp(-2 * math.pi * start_hz / RATE) - end
    closing = math.exp(-bend / RATE)
    fading = math.exp(-decay / RATE)
    gain = 1.0
    low = lower = 0.0
    out: Samples = []
    append = out.append
    noise = _white_noise(int(seconds * RATE))
    for chunk in _chunks(len(noise)):
        yield
        for x in noise[chunk.start : chunk.stop]:
            cutoff = end + extra
            low += cutoff * (x - low)
            lower += cutoff * (low - lower)
            append(lower * gain)
            extra *= closing
            gain *= fading
    return _release(out)


RELEASE = 220
TABLE_SIZE = 4096
"""Must be a power of two."""


@cache
def _wavetable(harmonics: tuple[float, ...]) -> Samples:
    """Return one period of a wave, given the loudness of its harmonics, starting with the fundamental."""
    w = 2 * math.pi / TABLE_SIZE
    parts = [(w * k, loudness) for k, loudness in enumerate(harmonics, 1) if loudness]
    return [sum(loudness * math.sin(f * i) for f, loudness in parts) for i in range(TABLE_SIZE)]


def _tone(
    seconds: float, hz: float, decay: float, overtones: tuple[float, ...] = (0.3, 0.12), detuned_hz: float = 0.0
) -> Steps:
    """Return a decaying note, whose overtones decay faster than its fundamental.

    With `detuned_hz`, a second, quieter one that's off by that much is mixed in, which sounds wider.
    """
    sine, bright = _wavetable((1.0,)), _wavetable((0.0, *overtones))
    mask = TABLE_SIZE - 1
    f = hz * TABLE_SIZE / RATE
    envelope = _release((yield from _swell(_decay(int(seconds * RATE), decay), 0.003)))
    out = []
    for chunk in _chunks(len(envelope)):
        yield
        envelope_part = zip(chunk, envelope[chunk.start : chunk.stop], strict=True)
        out += [(sine[(j := int(f * i) & mask)] + bright[j] * e) * e for i, e in envelope_part]
    if not detuned_hz:
        return out
    detuned = yield from _tone(seconds, hz + detuned_hz, decay, overtones)
    return (yield from _mix((0, 1, out), (0, 0.8, detuned)))


def _mix(*parts: tuple[float, float, Samples | Steps]) -> Steps:
    """Add up `(start in seconds, gain, samples)`."""
    out: Samples = []
    for start, gain, part in parts:
        samples = yield from _get(part)
        offset = int(start * RATE)
        out += [0.0] * (offset + len(samples) - len(out))
        for chunk in _chunks(len(samples)):
            yield
            where = slice(offset + chunk.start, offset + chunk.stop)
            pairs = zip(out[where], samples[chunk.start : chunk.stop], strict=True)
            out[where] = [x + gain * y for x, y in pairs]
    return out


def _peak(samples: Samples) -> float:
    """Return the highest absolute value, or 1 for silence, because one usually wants to divide by this."""
    lowest, highest = min(samples), max(samples)
    return max(highest, -lowest) or 1.0


def _normalize(samples: Samples | Steps) -> Steps:
    """Make the peak 1."""
    samples = yield from _get(samples)
    factor = 1 / _peak(samples)
    out: Samples = []
    for chunk in _chunks(len(samples)):
        yield
        out += [x * factor for x in samples[chunk.start : chunk.stop]]
    return out


def _saturate(samples: Samples | Steps, drive: float) -> Steps:
    """Make a sound denser by softly clipping it."""
    samples = yield from _get(samples)
    tanh = math.tanh
    gain = drive / _peak(samples)
    out: Samples = []
    for chunk in _chunks(len(samples)):
        yield
        out += [tanh(gain * x) for x in samples[chunk.start : chunk.stop]]
    return out


def _finish(samples: Samples | Steps, *, fade_in: float = 0.0008, fade_out: float = 0.02) -> Steps:
    """Remove inaudibly low frequencies, prevent clicks at both ends and normalize the peak to 1."""
    samples = yield from _get(samples)
    keep = math.exp(-2 * math.pi * 30 / RATE)
    previous = y = 0.0
    out: Samples = []
    append = out.append
    for chunk in _chunks(len(samples)):
        yield
        for x in samples[chunk.start : chunk.stop]:
            y = keep * y + x - previous
            previous = x
            append(y)
    n_out = min(len(out), int(fade_out * RATE))
    # Quadratic, because that's smooth where it reaches zero
    out[-n_out:] = [x * ((n_out - 1 - i) / n_out) ** 2 for i, x in enumerate(out[-n_out:])]
    return (yield from _normalize(_swell(out, fade_in)))


def _resample(samples: Samples, step: float) -> Steps:
    """Play `samples` at `step` times the speed."""
    if step == 1:
        return samples
    out: Samples = []
    for chunk in _chunks(int((len(samples) - 1) / step)):
        yield
        out += [samples[(j := int(p := i * step))] * (1 - p + j) + samples[j + 1] * (p - j) for i in chunk]
    return out


def _hz(midi: float) -> float:
    return 440 * 2 ** ((midi - 69) / 12)


# ---------------------------------------------------------------- Recipes


def _autocannon() -> Steps:
    body = _sweep(0.11, 420, 85, 45, 32)
    crack = _noise_sweep(0.11, 7000, 900, 60, 60)
    return _saturate(_mix((0, 1, body), (0, 1.1, crack)), 1.6)


def _enemy_gun() -> Steps:
    return _mix((0, 1, _sweep(0.13, 1150, 260, 22, 30)), (0, 0.35, _noise_sweep(0.05, 5000, 1500, 40, 60)))


def _cannon() -> Steps:
    body = _sweep(0.4, 240, 48, 22, 10)
    return _saturate(_mix((0, 1, body), (0, 1.5, _noise_sweep(0.4, 4500, 200, 18, 14))), 2.2)


def _rail() -> Steps:
    zap = _sweep(0.45, 2600, 180, 14, 9)
    ring = _sweep(0.45, 1720, 640, 9, 8)
    return _mix((0, 1, zap), (0, 0.45, ring), (0, 0.8, _noise_sweep(0.12, 9000, 2000, 30, 35)))


def _scatter() -> Steps:
    crack = _normalize(_noise_sweep(0.32, 7500, 350, 26, 17))
    return _saturate(_mix((0, 1, crack), (0, 0.7, _sweep(0.25, 260, 55, 30, 17))), 2.5)


def _arc() -> Steps:
    """Return crackling electricity: Noise and a buzz, which get switched on and off randomly."""
    n = int(0.26 * RATE)
    gates: Samples = []
    while len(gates) < n:
        gates += [_rng.choice((0.15, 0.6, 1.0))] * _rng.randrange(60, 260)
    buzz = yield from _tone(0.26, 180, 9, (0.8, 0.7, 0.6, 0.5, 0.45, 0.4, 0.35))
    noise = yield from _noise_sweep(0.26, 9000, 5000, 8, 11)
    return [gate * (x + 1.2 * y) for gate, x, y in zip(gates, buzz, noise, strict=False)]


def _singularity() -> Steps:
    low = yield from _swell(_sweep(0.7, 60, 240, 3, 4), 0.05)
    yield
    wobble = 2 * math.pi * 19 / RATE
    low = [x * (1 + 0.5 * math.sin(wobble * i)) for i, x in enumerate(low)]
    return (yield from _mix((0, 1, low), (0, 0.4, _swell(_sweep(0.6, 900, 110, 6, 6), 0.03))))


def _pulse() -> Steps:
    ring = _mix((0, 1, _sweep(0.8, 1400, 90, 7, 5)), (0, 0.6, _sweep(0.8, 1430, 130, 7, 5)))
    return _mix((0, 0.8, ring), (0, 1, _sweep(0.5, 160, 38, 14, 7)), (0, 1.4, _noise_sweep(0.7, 8000, 300, 8, 7)))


def _launcher() -> Steps:
    return _saturate(_mix((0, 1, _sweep(0.28, 190, 62, 25, 14)), (0, 0.9, _noise_sweep(0.28, 2200, 300, 20, 18))), 1.4)


def _rocket() -> Steps:
    whoosh = _swell(_noise_sweep(0.6, 700, 3200, 5, 6), 0.05)
    return _mix((0, 0.8, _sweep(0.25, 170, 60, 20, 16)), (0.02, 2.2, whoosh))


def _missile() -> Steps:
    whoosh = _swell(_noise_sweep(0.85, 400, 2600, 4, 4), 0.09)
    whine = _swell(_sweep(0.7, 380, 980, 3, 4.5), 0.08)
    return _mix((0, 0.8, _sweep(0.3, 150, 50, 16, 13)), (0.02, 2.4, whoosh), (0.02, 0.22, whine))


def _flare() -> Steps:
    pops = [(0.035 * i, 0.9 - 0.1 * i, _noise_sweep(0.12, 5500 - 500 * i, 1500, 25, 45)) for i in range(6)]
    return _mix((0, 0.5, _noise_sweep(0.5, 8000, 4500, 5, 8)), *pops)


def _hit_hull() -> Steps:
    clank = _tone(0.13, 310, 38, (0, 0.6, 0, 0.35))
    return _mix((0, 0.8, clank), (0, 1.1, _noise_sweep(0.06, 5000, 900, 40, 60)))


def _hit_shield() -> Steps:
    ring = _mix((0, 1, _sweep(0.24, 1500, 880, 25, 17)), (0, 0.6, _sweep(0.24, 1523, 1320, 25, 20)))
    return _mix((0, 1, ring), (0, 0.3, _noise_sweep(0.05, 8000, 3000, 30, 60)))


def _hurt() -> Steps:
    thud = _sweep(0.28, 210, 55, 30, 15)
    return _saturate(_mix((0, 1, thud), (0, 1.8, _noise_sweep(0.28, 3500, 350, 25, 18))), 2.2)


def _shield_break() -> Steps:
    glass = [(0.03 * i, 0.4, _tone(0.3, hz, 14, (0.2,))) for i, hz in enumerate((1760, 1397, 1175, 880, 587))]
    return _mix((0, 1.2, _noise_sweep(0.35, 9000, 600, 10, 11)), *glass)


def _explosion(seconds: float, depth_hz: float, bright_hz: float) -> Steps:
    """Return a sharp blast, followed by rumbling."""
    blast = _noise_sweep(seconds, bright_hz, depth_hz * 3, 9 / seconds, 6 / seconds)
    rumble = _noise_sweep(seconds, depth_hz * 4, depth_hz * 2, 3 / seconds, 3.2 / seconds)
    thump = _sweep(min(0.6, seconds), depth_hz * 4.5, depth_hz, 16, 7)
    return _saturate(_mix((0, 1, _normalize(blast)), (0, 0.75, _normalize(rumble)), (0, 0.6, thump)), 2.4)


def _boss_explosion() -> Steps:
    blasts = ((0.0, 0.7, 0.5, 60), (0.28, 0.6, 0.5, 70), (0.5, 0.75, 0.6, 50), (0.85, 1.3, 2.0, 34))
    parts = [(start, gain, _explosion(length, hz, 3500)) for start, gain, length, hz in blasts]
    return _mix((0.8, 0.5, _sweep(1.8, 95, 28, 2, 1.8)), *parts)


def _boost() -> Steps:
    whoosh = _swell(_noise_sweep(0.85, 500, 4200, 5, 4.5), 0.06)
    return _mix((0, 2.0, whoosh), (0, 0.8, _sweep(0.7, 70, 260, 5, 5)))


def _pickup() -> Steps:
    notes = [(0.07 * i, 0.8, _tone(0.38, _hz(note), 11, (0.25, 0.1))) for i, note in enumerate((76, 81, 85, 88))]
    return _mix(*notes)


def _kill() -> Steps:
    return _mix((0, 1, _tone(0.2, _hz(69), 20, (0.35,))), (0.045, 0.8, _tone(0.24, _hz(76), 17, (0.3,))))


BRASS = (0.65, 0.45, 0.25, 0.14, 0.08)
KLAXON = (0.5, 0.35, 0.2)


def _brass(seconds: float, note: float, decay: float) -> Steps:
    hz = _hz(note)
    return _swell(_tone(seconds, hz, decay, BRASS, 0.005 * hz), 0.035)


def _wave() -> Steps:
    return _mix(
        (0, 0.7, _brass(0.4, 50, 6)),
        (0.2, 1, _brass(1.1, 57, 3.2)),
        (0.2, 0.7, _brass(1.1, 50, 3.2)),
        (0.2, 1.2, _sweep(0.6, 130, 48, 14, 7)),
    )


def _boss_alarm() -> Steps:
    klaxon = yield from _finish(_tone(0.36, 311, 2.5, KLAXON), fade_in=0.02, fade_out=0.06)
    low = yield from _finish(_tone(0.36, 220, 2.5, KLAXON), fade_in=0.02, fade_out=0.06)
    beats = [(0.72 * i + offset, 0.8, x) for i in range(3) for offset, x in ((0, klaxon), (0.36, low))]
    return (yield from _mix(*beats, (0, 0.9, _sweep(2.4, 40, 65, 1, 0.8))))


def _low_health() -> Steps:
    beep = yield from _finish(_tone(0.1, 740, 6, (0.2,)), fade_in=0.005, fade_out=0.04)
    return (yield from _mix((0, 1, beep), (0.15, 1, beep)))


def _victory() -> Steps:
    parts = [(0.11 * i, 0.6, _tone(0.6, _hz(note), 7)) for i, note in enumerate((60, 64, 67, 72))]
    parts.append((0.48, 0.8, _sweep(0.6, 130, 52, 14, 7)))
    parts += [(0.48, 0.55, _brass(1.7, note, 2.2)) for note in (60, 67, 72, 76)]
    return _mix(*parts)


def _defeat() -> Steps:
    parts = [(0.96, 1.0, _sweep(1.5, 90, 33, 5, 2.5))]
    parts += [(0.32 * i, 0.7, _brass(1.0, note, 3.5)) for i, note in enumerate((57, 55, 52))]
    parts += [(0.96, 0.6, _brass(1.7, note, 1.9)) for note in (45, 48, 52)]
    return _mix(*parts)


def _bounce() -> Steps:
    clang = _tone(0.3, 145, 16, (0.4, 0.5, 0.1, 0.3))
    return _mix((0, 1, clang), (0, 1.2, _noise_sweep(0.15, 2500, 250, 30, 30)))


def _crumble() -> Steps:
    rocks = [(0.05 * i, 1.0 - 0.13 * i, _noise_sweep(0.16, 1800 - 200 * i, 250, 25, 26)) for i in range(6)]
    return _mix((0, 0.5, _sweep(0.3, 110, 45, 12, 10)), *((t, 1.5 * g, s) for t, g, s in rocks))


def _blip(hz: float, seconds: float = 0.07) -> Steps:
    return _tone(seconds, hz, 40, (0.25,))


def _ui_select() -> Steps:
    return _mix((0, 0.8, _blip(660, 0.09)), (0.06, 1, _tone(0.22, 990, 16, (0.25,))))


def _bell() -> Steps:
    """Return a distant, soft bell for the calm parts of the music."""
    note = yield from _swell(_tone(1.4, _hz(76), 3, (0.12,), 2.3), 0.02)
    return (yield from _mix((0, 1, note), (0.34, 0.35, note)))


ENEMY, NORMAL, PLAYER, ANNOUNCEMENT = range(4)
"""Priorities. The higher ones may push away the lower ones."""


@dataclass(frozen=True)
class Spec:
    """How to create a sound, and when it may be played.

    Attributes:
        recipe: Creates the samples
        peak: Loudness. Full volume is 1.0
        pitches: One variant gets created for each pitch, and chosen randomly unless requested otherwise
        interval: Minimum time between two of these sounds, on average
        voices: Maximum amount of these sounds at the same time
        priority: What to keep if there's too much going on
        reach: How far away it can be heard, relative to other sounds

    """

    recipe: Callable[[], Steps]
    peak: float
    pitches: tuple[float, ...] = (1.0,)
    interval: float = 0.08
    voices: int = 2
    priority: int = NORMAL
    reach: float = 1.0


SLIGHTLY = (0.95, 1.0, 1.06)
CLEARLY = (0.84, 1.0, 1.17)
KILL_PITCHES = tuple(2 ** (semitones / 12) for semitones in (0, 2, 4, 7, 9, 12))
BELL_PITCHES = tuple(2 ** (semitones / 12) for semitones in (-7, -4, 0, 3, 5))

SPECS: dict[str, Spec] = {
    # Ordered by how soon they'll be needed.
    "autocannon": Spec(_autocannon, 0.28, SLIGHTLY, 0.05, 3, PLAYER),
    "enemy_gun": Spec(_enemy_gun, 0.24, CLEARLY, 0.075, 3, ENEMY),
    "hit_hull": Spec(_hit_hull, 0.28, CLEARLY, 0.06, 3),
    "hit_shield": Spec(_hit_shield, 0.25, SLIGHTLY, 0.07, 3),
    "hurt": Spec(_hurt, 0.59, SLIGHTLY, 0.1, 2, PLAYER),
    "explosion_medium": Spec(partial(_explosion, 0.8, 52, 4500), 0.59, CLEARLY, 0.07, 4, NORMAL, 1.6),
    "rocket": Spec(_rocket, 0.36, SLIGHTLY, 0.09, 3),
    "missile": Spec(_missile, 0.39, SLIGHTLY, 0.12, 3),
    "flare": Spec(_flare, 0.34, SLIGHTLY, 0.25, 2),
    "boost": Spec(_boost, 0.45, SLIGHTLY, 0.4, 2),
    "wave": Spec(_wave, 0.5, (1.0,), 0.5, 1, ANNOUNCEMENT),
    "kill": Spec(_kill, 0.24, KILL_PITCHES, 0.08, 2, PLAYER),
    "blip": Spec(partial(_blip, 880), 0.14, (1.0,), 1.0, 1, PLAYER),
    "explosion_small": Spec(partial(_explosion, 0.4, 80, 6000), 0.42, CLEARLY, 0.06, 3, NORMAL, 1.2),
    "explosion_large": Spec(partial(_explosion, 1.5, 38, 3500), 0.77, SLIGHTLY, 0.12, 2, PLAYER, 2.5),
    "bounce": Spec(_bounce, 0.48, CLEARLY, 0.15, 2),
    "pickup": Spec(_pickup, 0.34, (0.891, 1.0, 1.122), 0.08, 2, PLAYER),
    "shield_break": Spec(_shield_break, 0.5, (1.0,), 0.3, 2, PLAYER),
    "low_health": Spec(_low_health, 0.24, (1.0,), 0.5, 1, PLAYER),
    "cannon": Spec(_cannon, 0.5, SLIGHTLY, 0.08, 3),
    "rail": Spec(_rail, 0.39, SLIGHTLY, 0.08, 3),
    "launcher": Spec(_launcher, 0.39, SLIGHTLY, 0.08, 3),
    "scatter": Spec(_scatter, 0.45, SLIGHTLY, 0.08, 3),
    "arc": Spec(_arc, 0.3, CLEARLY, 0.09, 2),
    "singularity": Spec(_singularity, 0.45, (1.0,), 0.2, 2),
    "pulse": Spec(_pulse, 0.55, (1.0,), 0.3, 2),
    "crumble": Spec(_crumble, 0.39, CLEARLY, 0.1, 2),
    "boss_alarm": Spec(_boss_alarm, 0.48, (1.0,), 2.0, 1, ANNOUNCEMENT),
    "explosion_boss": Spec(_boss_explosion, 0.98, (1.0,), 0.5, 1, ANNOUNCEMENT, 6.0),
    "defeat": Spec(_defeat, 0.59, (1.0,), 2.0, 1, ANNOUNCEMENT),
    "victory": Spec(_victory, 0.56, (1.0,), 2.0, 1, ANNOUNCEMENT),
    "ui_move": Spec(partial(_blip, 520), 0.22, (1.0,), 0.03, 2, ANNOUNCEMENT),
    "ui_select": Spec(_ui_select, 0.31, (1.0,), 0.05, 1, ANNOUNCEMENT),
}

PLAYER_PROJECTILES = {
    "Pellet": "scatter",
    "ArcBolt": "arc",
    "SingularityShell": "singularity",
    "DroneBullet": "enemy_gun",
}
"""Sounds by name of the projectile's class. All the others are chosen by looking at what the projectile does."""
OTHER_PROJECTILES = {"Cannonball": "cannon", "Shell": "cannon", "Harpoon": "launcher", "Orb": "arc"}

ANNOUNCEMENTS = {"wave": 1, "boss_alarm": 2, "defeat": 3, "victory": 3}
"""Only one of these gets played at a time: The one with the highest number."""


# ---------------------------------------------------------------- Playback


class UnsupportedFormatError(Exception):
    """The mixer wants samples in a way we don't know."""


SAMPLE_TYPES = {
    8: ("B", 127, 128),
    -8: ("b", 127, 0),
    16: ("H", 32767, 32768),
    -16: ("h", 32767, 0),
    32: ("f", 1, 0),
    -32: ("f", 1, 0),  # What pygame reports after asking it for 32
}
"""For each of pygame's sample sizes: The typecode of `array`, the highest value and the value for silence."""


@dataclass(frozen=True)
class _Format:
    """How the mixer wants its samples: The values of `pygame.mixer.get_init()`."""

    rate: int
    size: int
    channels: int

    def encode(self, samples: Samples, gain: float = 1.0) -> bytes:
        """Convert mono samples in [-1, 1] at `RATE` to what the mixer wants."""
        if self.size not in SAMPLE_TYPES:
            raise UnsupportedFormatError
        typecode, highest, center = SAMPLE_TYPES[self.size]
        samples = _run(_resample(samples, RATE / self.rate))
        scale = highest * gain
        mono: array[Any]
        if typecode == "f":
            mono = array("f", [x * scale for x in samples])
        elif center:
            mono = array(typecode, [int(x * scale + center) for x in samples])
        else:
            mono = array(typecode, [int(x * scale) for x in samples])
        if self.channels == 1:
            return mono.tobytes()
        # If there are more than two channels, the others are center, subwoofer, etc. Leave them silent.
        frames: array[Any] = array(typecode, [center]) * (len(mono) * self.channels)
        frames[0 :: self.channels] = mono
        frames[1 :: self.channels] = mono
        return frames.tobytes()


def _encode_chunk(sample_format: _Format, samples: Samples, start: int, gain: float) -> bytes:
    """Encode a part of a sound, starting `start` samples after the sound's beginning, so that parts can be joined.

    The last sample is only used for interpolation, because it's the first one of the next part.
    """
    step = RATE / sample_format.rate
    if step == 1:
        samples = samples[:-1]
    else:
        first, last = math.ceil(start / step), math.ceil((start + len(samples) - 1) / step)
        positions = [i * step - start for i in range(first, last)]
        samples = [samples[(j := int(p))] * (1 - p + j) + samples[j + 1] * (p - j) for p in positions]
    return replace(sample_format, rate=RATE).encode(samples, gain)


TAIL_PARTS = 16


@dataclass
class _Sound:
    """A playable sound. `tail[i]` is the highest peak that comes after `i / TAIL_PARTS` of it."""

    sound: pygame.mixer.Sound
    seconds: float
    tail: list[float]


@dataclass
class _Voice:
    """A sound that's playing right now."""

    channel: pygame.mixer.Channel
    sound: _Sound
    name: str
    priority: int
    left: float
    right: float
    started: float

    def load(self, now: float) -> float:
        """Return the highest peak this may still contribute."""
        part = max(0, int((now - self.started - MIXER_LATENCY) / self.sound.seconds * TAIL_PARTS))
        return max(self.left, self.right) * self.sound.tail[part] if part < TAIL_PARTS else 0.0


class _Settings:
    """What the player wants to hear. Survives restarting the game."""

    volume = DEFAULT_VOLUME
    music_volume = 1.0
    muted = False


class _Engine:
    """Owns the mixer's channels and all synthesized sounds."""

    def __init__(self, sample_format: _Format) -> None:
        """Take over the (already initialized) mixer, without synthesizing anything yet."""
        self.format = sample_format
        pygame.mixer.set_num_channels(CHANNELS + _Music.CHANNELS)
        channels = [pygame.mixer.Channel(i) for i in range(CHANNELS + _Music.CHANNELS)]
        self._channels = channels[:CHANNELS]
        self.sounds: dict[str, list[_Sound]] = {}
        self._voices: list[_Voice] = []
        self._next_time: dict[str, float] = {}
        self._last_gain: dict[str, float] = {}
        self.music = _Music(sample_format, channels[CHANNELS:])
        self._jobs: Iterator[None] = self._synthesize_everything()
        self._urgent_jobs: dict[str, Iterator[None]] = {}
        self._work_budget = 0.0

    def _synthesize_everything(self) -> Iterator[None]:
        for name in SPECS:
            if name not in self.sounds and name not in self._urgent_jobs:
                yield from self._synthesize(name)
        yield from self.music.synthesize()

    def _synthesize(self, name: str) -> Iterator[None]:
        """Create all variants of a sound, unless somebody else was faster."""
        spec = SPECS[name]
        samples = yield from _finish(spec.recipe())
        variants = []
        for pitch in spec.pitches:
            variant = yield from _resample(samples, pitch)
            variants.append((yield from self._new_sound(variant, spec.peak)))
        self.sounds.setdefault(name, variants)

    def _new_sound(self, samples: Samples, peak: float) -> Generator[None, None, _Sound]:
        n = len(samples)
        tail = []
        highest = 0.0
        for i in reversed(range(TAIL_PARTS)):
            part = samples[i * n // TAIL_PARTS : (i + 1) * n // TAIL_PARTS]
            highest = max(highest, max(part), -min(part))  # noqa: PLW3301  That's much faster
            tail.append(highest * peak)
        encoded = bytearray()
        for chunk in _chunks(n):
            yield
            # One more, because of the interpolation
            part = samples[chunk.start : chunk.stop + 1] + [0.0] * (chunk.stop == n)
            encoded += _encode_chunk(self.format, part, chunk.start, peak)
        yield
        return _Sound(pygame.mixer.Sound(buffer=bytes(encoded)), n / RATE, tail[::-1])

    def is_ready(self, name: str) -> bool:
        """Return whether a sound can be played without delay. If not, create it before all the others."""
        if name in self.sounds:
            return True
        if name not in self._urgent_jobs:
            self._urgent_jobs[name] = self._synthesize(name)
        return False

    def work(self, seconds: float) -> None:
        """Spend about `seconds` on synthesis, or a bit more if it's urgent. Does nothing if there's nothing to do."""
        if self._urgent_jobs:
            seconds = max(seconds, URGENT_SYNTHESIS_SECONDS)
        # Some parts of the work take longer than `seconds`. If so, take a break afterwards. But not for too long, maybe
        # it only took so long because the operating system was busy with something else.
        self._work_budget = min(seconds, max(self._work_budget, -10 * seconds) + seconds)
        while self._work_budget > 0:
            start = time.perf_counter()
            urgent = next(iter(self._urgent_jobs), None)
            if urgent is not None:
                if next(self._urgent_jobs[urgent], self) is self:
                    del self._urgent_jobs[urgent]
            elif next(self._jobs, self) is self:
                break
            self._work_budget -= time.perf_counter() - start

    def limit(self) -> float:
        """Return how high the sum of all peaks may be."""
        return min(MAX_PEAK_SUM, 1 / max(0.01, _Settings.volume)) - MUSIC_HEADROOM

    def play(  # noqa: PLR0913
        self,
        name: str,
        now: float,
        *,
        gain: float = 1.0,
        pan: float = 0.0,
        priority: int | None = None,
        variant: int | None = None,
    ) -> bool:
        """Play a sound, unless there's a reason not to. Return whether it was played.

        `pan` is between -1 (left) and 1 (right).
        """
        if _Settings.muted or _Settings.volume <= 0:
            return False
        spec = SPECS[name]
        if priority is None:
            priority = spec.priority
        # Much louder sounds don't have to wait
        if now < self._next_time.get(name, 0.0) and gain < 1.5 * self._last_gain[name]:
            return False
        if name not in self.sounds:
            # Whoever doesn't want to wait for this should have used `is_ready`.
            for _ in self._synthesize(name):
                pass
        sounds = self.sounds[name]
        sound = _rng.choice(sounds) if variant is None else sounds[min(variant, len(sounds) - 1)]

        self._voices = [voice for voice in self._voices if voice.load(now) > 0]
        wanted = gain * sound.tail[0]
        same = [voice for voice in self._voices if voice.name == name]
        if len(same) >= spec.voices:
            quietest = min(same, key=lambda voice: voice.load(now))
            if quietest.load(now) > wanted:
                return False
            quietest.channel.fadeout(20)
            self._voices.remove(quietest)

        gain *= self._make_room(wanted, priority, now)
        channel = self._free_channel(priority, now)
        if gain * sound.tail[0] < MIN_GAIN * spec.peak or channel is None:
            return False
        left, right = gain * min(1, 1 - pan), gain * min(1, 1 + pan)
        channel.play(sound.sound)
        self._set_channel_volume(channel, left, right)
        self._voices.append(_Voice(channel, sound, name, priority, left, right, now))
        # Slightly random, so that lots of ships don't sound like a single, very fast gun
        self._next_time[name] = now + spec.interval * _rng.uniform(0.8, 1.3)
        self._last_gain[name] = gain
        return True

    def _make_room(self, wanted: float, priority: int, now: float) -> float:
        """Return how much a sound with peak `wanted` has to be scaled. Makes less important voices quieter first."""
        available = self.limit() - sum(voice.load(now) for voice in self._voices)
        for voice in sorted(self._voices, key=lambda voice: voice.priority):
            if available >= wanted or voice.priority >= priority:
                break
            available += 0.6 * voice.load(now)
            voice.left *= 0.4
            voice.right *= 0.4
            self._set_channel_volume(voice.channel, voice.left, voice.right)
        return max(0.0, min(1.0, available / wanted)) if wanted > 0 else 0.0

    def _free_channel(self, priority: int, now: float) -> pygame.mixer.Channel | None:
        used = {id(voice.channel) for voice in self._voices}
        for channel in self._channels:
            if id(channel) not in used and not channel.get_busy():
                return channel
        voice = min(self._voices, key=lambda voice: (voice.priority, voice.load(now)), default=None)
        if voice is None or voice.priority >= priority:
            return None
        self._voices.remove(voice)
        return voice.channel

    def _set_channel_volume(self, channel: pygame.mixer.Channel, left: float, right: float) -> None:
        volume = _Settings.volume
        if self.format.channels == 1:
            channel.set_volume(volume * max(left, right))
        else:
            channel.set_volume(volume * left, volume * right)

    def stop(self, fade_ms: int) -> None:
        """Silence everything."""
        for voice in self._voices:
            voice.channel.fadeout(fade_ms)
        self._voices.clear()
        self.music.stop(fade_ms)


# ---------------------------------------------------------------- Music


@dataclass
class _Chord:
    """Notes (as midi-numbers) for the pad, and the root for the bass."""

    root: int
    notes: tuple[int, ...]


class _Music:
    """Endless, quiet, randomly arranged music.

    It's made of phrases of 16 beats. Every phrase has a random chord, played by a slowly swelling pad which overlaps
    with the next one. The bass and the drums always play too, but one can only hear them during fights.
    As every phrase has to be started by `step`, the music ends by itself when nobody steps the universe anymore.
    """

    CHANNELS = 5
    BPM = 105
    SLOT = RATE * 60 // BPM // 2
    """Samples per eighth note. (Divides evenly.)"""
    SLOTS = 32
    PHRASE_SECONDS = SLOTS * SLOT / RATE
    OVERLAP_SECONDS = 2.6
    PAD_PEAK = 0.1
    BASS_PEAK = 0.12
    DRUMS_PEAK = 0.13
    BELL_PEAK = 0.035
    CHUNK = 1024
    PAD_OVERSAMPLING = 6
    """The pad only contains low frequencies, so it is synthesized at a lower rate."""
    CHORDS = (
        _Chord(45, (45, 52, 59, 60, 64)),  # Am9
        _Chord(41, (41, 48, 57, 60, 64)),  # Fmaj7
        _Chord(38, (38, 50, 57, 60, 65)),  # Dm7
        _Chord(43, (43, 50, 55, 59, 64)),  # G6
    )
    # Per eighth: How many semitones above the root, or None for silence. And its loudness.
    BASS_PATTERN = ((0, 1), (0, 0.5), (0, 0.7), (12, 0.5), (0, 0.9), (None, 0), (7, 0.7), (0, 0.5)) * 2
    DRUM_PATTERN = ("kick", "hat", "hat2", "hat", "snare", "hat", "hat2", "kick2") * 2

    def __init__(self, sample_format: _Format, channels: list[pygame.mixer.Channel]) -> None:
        """Create the music without synthesizing or playing anything yet."""
        self.format = sample_format
        (*self._pad_channels, self._bass_channel, self._drum_channel, self._bell_channel) = channels
        self.pads: list[pygame.mixer.Sound] = []
        self.basses: list[pygame.mixer.Sound] = []
        self.drums: pygame.mixer.Sound | None = None
        self.bells: list[pygame.mixer.Sound] = []
        self.intensity = 0.0
        """0 when calm, 1 when there's a normal fight, 2 for huge battles."""
        self._presence = 1.0
        self._chord_ix = 0
        self._next_phrase = 0.0
        self._next_bell = 0.0
        self._last_step = 0.0

    def synthesize(self) -> Iterator[None]:
        """Create all layers, yielding about every millisecond."""
        for chord in self.CHORDS[:1]:
            yield from self._synthesize_pad(chord)
        drums = yield from self._synthesize_drums()
        for chord in self.CHORDS[:1]:
            yield from self._synthesize_bass(chord)
        self.drums = drums
        for chord in self.CHORDS[1:]:
            yield from self._synthesize_pad(chord)
            yield from self._synthesize_bass(chord)
        bell = yield from _finish(_bell(), fade_out=0.3)
        for pitch in BELL_PITCHES:
            chunks = []
            # Playing it slower is the same as playing it at a higher rate
            slowed_down = replace(self.format, rate=round(self.format.rate / pitch))
            for start in range(0, len(bell) - 1, self.CHUNK):
                chunk = bell[start : start + self.CHUNK + 1]
                chunks.append(_encode_chunk(slowed_down, chunk, start, self.BELL_PEAK))
                yield
            self.bells.append(self._join(chunks))

    def _synthesize_pad(self, chord: _Chord) -> Iterator[None]:
        over = self.PAD_OVERSAMPLING
        seconds = self.PHRASE_SECONDS + self.OVERLAP_SECONDS
        n = int(seconds * RATE / over)
        # Each note is a slightly detuned pair, so it slowly changes its loudness.
        table = _wavetable((1.0, 0.16))
        mask = TABLE_SIZE - 1
        voices = []
        for i, note in enumerate(chord.notes):
            hz = _hz(note)
            to_table = TABLE_SIZE * over / RATE
            voices.append((hz * to_table, (hz + 0.21 + 0.13 * i) * to_table, 1.0 / (1 + 0.25 * i)))
        total = 1.8 * sum(gain for *_, gain in voices)
        ramp = self.OVERLAP_SECONDS * RATE / over
        encoded = bytearray()
        size = self.CHUNK // over
        for start in range(0, n, size):
            t = range(start, min(n, start + size) + 1)
            wave = [0.0] * len(t)
            for f, f2, gain in voices:
                gain2 = 0.7 * gain
                wave = [
                    x + gain * table[int(f * i) & mask] + gain2 * table[int(f2 * i) & mask]
                    for x, i in zip(wave, t, strict=True)
                ]
            yield
            # Equal-power crossfade with the pads before and after this one
            fades = [math.sin(math.pi / 2 * max(0.0, min(1, i / ramp, (n - i) / ramp))) / total for i in t]
            wave = [x * fade for x, fade in zip(wave, fades, strict=True)]
            samples = [0.0] * ((len(t) - 1) * over)
            for k in range(over):
                f = k / over
                samples[k::over] = [a + (b - a) * f for a, b in pairwise(wave)]
            samples.append(wave[-1])
            encoded += _encode_chunk(self.format, samples, start * over, self.PAD_PEAK)
            yield
        self.pads.append(pygame.mixer.Sound(buffer=bytes(encoded)))

    def _slot(self, samples: Samples) -> Steps:
        """Make `samples` exactly as long as an eighth note (plus one, see `_encode_chunk`), and end silently."""
        samples = yield from _finish(samples[: self.SLOT - 200], fade_in=0.003, fade_out=0.04)
        return samples + [0.0] * (self.SLOT + 1 - len(samples))

    def _join(self, parts: Iterable[bytes]) -> pygame.mixer.Sound:
        return pygame.mixer.Sound(buffer=b"".join(parts))

    def _synthesize_bass(self, chord: _Chord) -> Iterator[None]:
        encoded: dict[tuple[int | None, float], bytes] = {}
        for semitones, loudness in self.BASS_PATTERN:
            if (semitones, loudness) in encoded:
                continue
            if semitones is None:
                samples = [0.0] * (self.SLOT + 1)
            else:
                # An octave above the pad's lowest note, as small speakers can't play anything lower.
                hz = _hz(chord.root + semitones + (12 if chord.root < 41 else 0))  # noqa: PLR2004
                samples = yield from self._slot((yield from _tone(0.27, hz, 9, (0.6, 0.4, 0.2, 0.1))))
            yield
            encoded[semitones, loudness] = _encode_chunk(self.format, samples, 0, loudness * self.BASS_PEAK)
            yield
        self.basses.append(self._join(encoded[slot] for slot in self.BASS_PATTERN))

    def _synthesize_drums(self) -> Generator[None, None, pygame.mixer.Sound]:
        kick = yield from _sweep(0.25, 150, 46, 28, 14)
        dull = yield from _noise_sweep(1500 / RATE, 6000, 6000, 1, 0)
        hat = [x - y for x, y in zip(_white_noise(1500), dull, strict=False)]
        hat = [x * math.exp(-i / 260) for i, x in enumerate(hat)]
        yield
        noise = _noise_sweep(0.22, 3500, 1200, 12, 20)
        snare = yield from _mix((0, 1, noise), (0, 0.35, _sweep(0.2, 240, 170, 20, 20)))
        yield
        parts = {
            "kick": (kick, 1.0),
            "kick2": (kick, 0.6),
            "hat": (hat, 0.13),
            "hat2": (hat, 0.22),
            "snare": (snare, 0.4),
        }
        encoded = {}
        for name, (samples, gain) in parts.items():
            slot = yield from self._slot(samples)
            encoded[name] = _encode_chunk(self.format, slot, 0, gain * self.DRUMS_PEAK)
            yield
        return self._join(encoded[name] for name in self.DRUM_PATTERN)

    def step(self, now: float, hostility: float, *, quiet: bool) -> None:
        """Start the next phrase if it's time, and adapt the intensity to `hostility`, the amount of enemies nearby.

        With `quiet`, the music makes room for something more important.
        """
        dt = min(0.5, max(0.0, now - self._last_step))
        self._last_step = now
        target = min(2.0, hostility / 2 if hostility < 2 else 1 + (hostility - 2) / 6)  # noqa: PLR2004
        self.intensity += (target - self.intensity) * min(1, dt / (2.0 if target > self.intensity else 5.0))
        self._presence += ((0.15 if quiet else 1.0) - self._presence) * min(1, dt / 0.5)
        if not self.pads:
            return
        if now >= self._next_phrase:
            self._start_phrase(now)
        if self.bells and now >= self._next_bell:
            self._next_bell = now + _rng.uniform(2.0, 9.0)
            if self.intensity < 0.5 and not self._bell_channel.get_busy():  # noqa: PLR2004
                self._bell_channel.play(_rng.choice(self.bells))
        self.apply_volume()

    def _start_phrase(self, now: float) -> None:
        # Stay on the beat, unless we're very late
        late = now - self._next_phrase
        self._next_phrase = (now if late > 0.5 else self._next_phrase) + self.PHRASE_SECONDS  # noqa: PLR2004
        choices = [i for i in range(len(self.pads)) if i != self._chord_ix or len(self.pads) == 1]
        self._chord_ix = _rng.choice(choices)
        self._pad_channels.reverse()
        self._pad_channels[0].play(self.pads[self._chord_ix])
        if self.drums is not None and self._chord_ix < len(self.basses):
            self._bass_channel.play(self.basses[self._chord_ix], loops=1)
            self._drum_channel.play(self.drums, loops=1)

    def apply_volume(self) -> None:
        """Set the volume of all layers."""
        volume = 0.0 if _Settings.muted else _Settings.volume * _Settings.music_volume * self._presence
        for channel in self._pad_channels:
            channel.set_volume(volume * (1 - 0.3 * min(1.0, self.intensity)))
        self._bass_channel.set_volume(volume * min(1.0, self.intensity))
        self._drum_channel.set_volume(volume * max(0.0, min(1.0, 1.4 * self.intensity - 0.7)))
        self._bell_channel.set_volume(volume)

    def stop(self, fade_ms: int) -> None:
        """Stop playing. Continues with a new phrase if there's another `step` after that time."""
        for channel in (*self._pad_channels, self._bass_channel, self._drum_channel, self._bell_channel):
            channel.fadeout(fade_ms)
        self._next_phrase = _now() + fade_ms / 1000
        self.intensity = 0.0


# ---------------------------------------------------------------- Public functions


_engine: _Engine | None = None


def _get_engine() -> _Engine | None:
    """Return the engine, initializing the mixer if necessary. Return None if there's no way to play sounds."""
    global _engine  # noqa: PLW0603
    try:
        if pygame.mixer.get_init() is None:
            _engine = None  # Its sounds and channels belong to a mixer that doesn't exist anymore
            on_web = sys.platform == "emscripten"
            pygame.mixer.init(RATE, -16, 2, 2048 if on_web else 512, allowedchanges=0)
        sample_format = _Format(*pygame.mixer.get_init())
        if _engine is None or _engine.format != sample_format:
            _engine = _Engine(sample_format)
    except (pygame.error, NotImplementedError, AttributeError, UnsupportedFormatError):
        # (pygame.mixer is a stub raising NotImplementedError if pygame was built without it)
        _engine = None
    return _engine


def set_volume(volume: float) -> None:
    """Set the volume of everything, from 0 to 1. Also works while playing, and before anything was initialized."""
    _Settings.volume = max(0.0, min(1.0, volume))


def get_volume() -> float:
    """Return the volume from 0 to 1, no matter whether sounds are muted."""
    return _Settings.volume


def set_music_volume(volume: float) -> None:
    """Set the volume of the music relative to everything else, from 0 to 1."""
    _Settings.music_volume = max(0.0, min(1.0, volume))


def toggle_mute() -> bool:
    """Mute or unmute everything. Return whether sounds are muted now."""
    _Settings.muted = not _Settings.muted
    if _Settings.muted:
        stop_all(30)
    return _Settings.muted


def is_muted() -> bool:
    """Return whether sounds are muted."""
    return _Settings.muted


def stop_all(fade_ms: int = 300) -> None:
    """Fade out everything that's playing, e.g. when going back to the menu."""
    if _engine is not None and pygame.mixer.get_init() is not None:
        _engine.stop(fade_ms)


def play_in(universe: Universe, name: str, source: Pos | None = None, gain: float = 1.0) -> None:
    """Play one of `SPECS` in `universe`, for things there's no event for. Does nothing if it has no sound."""
    for system in universe.systems:
        if isinstance(system, SoundSystem):
            system.request(name, source, gain=gain)


def play_ui(name: str) -> None:
    """Play a sound for the menu: "move" or "select". Doesn't need a universe."""
    engine = _get_engine()
    if engine is not None and f"ui_{name}" in SPECS:
        engine.play(f"ui_{name}", _now())


# ---------------------------------------------------------------- System


@dataclass
class _Request:
    """The loudest sound of a kind that was requested during a step."""

    gain: float
    pan: float = 0.0
    priority: int | None = None
    variant: int | None = None
    deadline: float = math.inf
    """When it's too late to play this."""


@dataclass
class _PlayerState:
    """What we knew about a player at the end of the last step."""

    health: float
    shield: float
    boost_cooldown: float
    next_warning: float = 0.0
    low_health_since: float | None = None


class SoundSystem(System):
    """Plays sounds when things happen, as heard by the closest player."""

    def __init__(self, universe: Universe) -> None:
        """Start listening to `universe`, which should already contain its players."""
        super().__init__(universe)
        self._pending: dict[str, _Request] = {}
        self._players: dict[int, _PlayerState] = {}
        self._outcome = universe.stats.outcome
        self._announced_rank = 0
        self._announced_until = 0.0
        self._quiet_until = 0.0
        self._hostility = 0.0
        self._known_bosses: set[int] = set()
        self._next_look = 0.0

        self._engine = _get_engine()
        if self._engine is None:
            return
        self._engine.music.stop(500)
        if len(self._engine.sounds) < len(SPECS):
            self._engine.work(STARTUP_SECONDS)

        events = universe.events
        events.subscribe(ShotFired, self._on_shot_fired)
        events.subscribe(ProjectileHit, self._on_projectile_hit)
        events.subscribe(ShipBounced, self._on_ship_bounced)
        events.subscribe(ShipDestroyed, self._on_ship_destroyed)
        events.subscribe(BodyDestroyed, lambda event: self.request("crumble", event.body))
        events.subscribe(Explosion, self._on_explosion)
        events.subscribe(Boosted, lambda event: self.request("boost", event.ship))
        events.subscribe(PickupCollected, self._on_pickup_collected)
        events.subscribe(Message, self._on_message)

    @property
    def enabled(self) -> bool:
        """Whether there's a way to play sounds."""
        return self._engine is not None

    def request(
        self,
        name: str,
        source: Pos | None = None,
        *,
        gain: float = 1.0,
        priority: int | None = None,
        variant: int | None = None,
    ) -> None:
        """Play one of `SPECS` at the end of this step, coming from `source`, or from everywhere if that's None.

        If the same sound is requested multiple times during a step, only the loudest is played.
        Unknown sounds are ignored.
        """
        if name not in SPECS:
            return
        pan = 0.0
        if source is not None and self.universe.player_ships:
            players = self.universe.player_ships
            listener = players[0] if len(players) == 1 else min(players, key=source.distance_squared_to)
            delta = source.pos_relative_to(listener)
            distance = delta.length()
            gain /= 1 + (distance / (HEARING_DISTANCE * SPECS[name].reach)) ** 2
            if gain < MIN_GAIN:
                return
            pan = MAX_PAN * delta.x / (distance + PAN_DISTANCE)
            if len(players) > 1:
                pan = pan / 2 + (-SPLITSCREEN_PAN if listener is players[0] else SPLITSCREEN_PAN)
        old = self._pending.get(name)
        if old is None or old.gain < gain:
            self._pending[name] = _Request(gain, pan, priority, variant)

    # ------------------------------------------------ Events

    def _on_shot_fired(self, event: ShotFired) -> None:
        projectile = event.projectile
        by_player = isinstance(event.ship, PlayerShip)
        names = PLAYER_PROJECTILES if by_player else OTHER_PROJECTILES
        name = getattr(projectile, "SOUND", None) or names.get(type(projectile).__name__)
        if name not in SPECS:
            if isinstance(projectile, Flare):
                name = "flare"
            elif isinstance(projectile, Missile):
                name = "missile"
            elif isinstance(projectile, Rocket):
                name = "rocket"
            elif projectile.PIERCING:
                name = "rail"
            elif projectile.BLAST_RADIUS > 0:
                name = "launcher"
            elif projectile.DAMAGE >= 40:  # noqa: PLR2004
                name = "cannon"
            else:
                name = "autocannon" if by_player else "enemy_gun"
        self.request(name, event.ship, priority=PLAYER if by_player else ENEMY)

    def _on_projectile_hit(self, event: ProjectileHit) -> None:
        ship, shooter = event.ship, event.projectile.owner
        name = "hit_shield" if ship.shield > 0 else "hit_hull"
        if isinstance(ship, PlayerShip):
            if name == "hit_hull":
                name = "hurt"
            self.request(name, ship, priority=PLAYER)
        elif isinstance(shooter, PlayerShip):
            # Players want to know that they've hit something, even far away
            self.request(name, ship, gain=2.0 if ship.distance_to(shooter) > HEARING_DISTANCE else 1.0, priority=PLAYER)
        else:
            self.request(name, ship, gain=0.6, priority=ENEMY)

    def _on_ship_bounced(self, event: ShipBounced) -> None:
        # Ships lying on a planet "bounce" all the time
        speed = event.ship.vel_relative_to(event.other).length()
        if speed > MIN_BOUNCE_SPEED:
            self.request("bounce", event.ship, gain=min(1.0, 0.25 + speed / 600))

    def _on_ship_destroyed(self, event: ShipDestroyed) -> None:
        # The universe also emits an Explosion for every destroyed ship
        ship = event.ship
        if ship.IS_BOSS:
            self.request("explosion_boss", ship)
            self._quiet_until = _now() + 3
        elif isinstance(ship, PlayerShip):
            self.request("explosion_large", ship)
        if isinstance(event.killer, PlayerShip) and event.killer is not ship:
            # Every kill of a combo sounds higher. A combo of 1 is just a single kill.
            self.request("kill", variant=max(0, self.universe.stats.combo - 1))

    def _on_explosion(self, event: Explosion) -> None:
        size = event.radius
        name = "explosion_small" if size < 70 else "explosion_medium" if size < 200 else "explosion_large"  # noqa: PLR2004
        self.request(name, event.source, gain=min(1.0, max(0.4, (size / 100) ** 0.3)))

    def _on_pickup_collected(self, event: PickupCollected) -> None:
        # The same pickup always sounds the same
        self.request("pickup", event.player, variant=sum(event.name.encode()) % len(SPECS["pickup"].pitches))

    def _on_message(self, event: Message) -> None:
        self.request("wave" if event.big else "blip")

    # ------------------------------------------------ Step

    def step(self, dt: float) -> None:  # noqa: ARG002
        """Play what was requested, check on the players, and continue the music."""
        engine = self._engine
        if engine is None:
            return
        now = _now()
        for player in self.universe.player_ships:
            self._watch_player(player, now)
        outcome = self.universe.stats.outcome
        if outcome != self._outcome:
            self._outcome = outcome
            if outcome in ("victory", "defeat"):
                self.request(outcome)
        if now >= self._next_look:
            self._next_look = now + 0.25
            self._hostility = self._nearby_hostility()
            self._look_for_bosses()

        try:
            if self._pending:
                self._play_pending(engine, now)
            engine.work(STEP_SYNTHESIS_SECONDS)
            engine.music.step(now, self._hostility, quiet=now < self._quiet_until)
        except pygame.error:
            self._engine = None  # Somebody quit the mixer

    def _play_pending(self, engine: _Engine, now: float) -> None:
        pending = self._pending
        self._pending = {}
        # A boss destroying a player might want to announce three things at once
        announcements = sorted(ANNOUNCEMENTS.keys() & pending.keys(), key=lambda name: ANNOUNCEMENTS[name])
        for name in announcements[:-1]:
            del pending[name]
        for name, request in list(pending.items()):
            if now > request.deadline:
                del pending[name]
            elif not engine.is_ready(name):
                request.deadline = min(request.deadline, now + (1.0 if name in ANNOUNCEMENTS else MAX_DELAY))
                self._pending[name] = pending.pop(name)  # Try again in the next step
        for name, request in sorted(pending.items(), key=lambda item: -(item[1].priority or SPECS[item[0]].priority)):
            rank = ANNOUNCEMENTS.get(name, 0)
            if rank:
                if now < self._announced_until and rank <= self._announced_rank:
                    continue
                self._announced_rank = rank
                self._announced_until = now + 1.5
                self._quiet_until = max(self._quiet_until, now + rank)
            gain = min(1.0, request.gain)
            engine.play(name, now, gain=gain, pan=request.pan, priority=request.priority, variant=request.variant)

    def _watch_player(self, player: PlayerShip, now: float) -> None:
        """Notice what there are no events for."""
        old = self._players.get(id(player))
        if old is None:
            self._players[id(player)] = _PlayerState(player.health, player.shield, player.boost_cooldown_timer)
            return
        if player.boost_cooldown_timer > old.boost_cooldown + 0.1:
            self.request("boost", player, priority=PLAYER)
        if player.shield <= 0 < old.shield:
            self.request("shield_break", player)
        elif player.shield < old.shield - 1:
            self.request("hit_shield", player, priority=PLAYER)
        if player.health < old.health - 1:
            self.request("hurt", player, gain=min(1.0, 0.5 + (old.health - player.health) / 40))
        old.health, old.shield, old.boost_cooldown = player.health, player.shield, player.boost_cooldown_timer

        if not 0 < player.health < LOW_HEALTH * player.MAX_HEALTH:
            old.low_health_since = None
        elif now >= old.next_warning:
            if old.low_health_since is None:
                old.low_health_since = now
            urgent = now - old.low_health_since < LOW_HEALTH_URGENT_SECONDS
            self.request("low_health", player, gain=1.0 if urgent else 0.4)
            old.next_warning = now + (LOW_HEALTH_INTERVAL if urgent else 2 * LOW_HEALTH_INTERVAL)

    def _look_for_bosses(self) -> None:
        """Warn about new bosses. Ships may become bosses after having spawned, so there's no event for this."""
        for ship in self.universe.enemies_of_players():
            if ship.IS_BOSS and id(ship) not in self._known_bosses:
                self._known_bosses.add(id(ship))
                self.request("boss_alarm")

    def _nearby_hostility(self) -> float:
        """Return how much is going on around the players: About 1 per hostile ship close to them."""
        hostility = 0.0
        for player in self.universe.player_ships:
            for ship in self.universe.ai_ships:
                if ship.targetable and ship.is_hostile_to(player):
                    closeness = 1.5 * (1 - ship.distance_to(player) / COMBAT_DISTANCE)
                    if closeness > 0:
                        hostility += min(1.0, closeness) * (5 if ship.IS_BOSS else 1)
        return hostility
