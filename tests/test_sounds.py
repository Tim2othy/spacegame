import math
import os
from collections.abc import Iterator
from random import Random

import pygame
import pytest
from pygame.math import Vector2 as Vec2

import sounds
from events import Boosted, Explosion, Message, PickupCollected, ProjectileHit, ShipDestroyed, ShotFired
from projectiles import Bullet
from ship import BulletEnemy, EnemyConfig, PlayerConfig, PlayerShip, RocketEnemy
from sounds import SPECS, SoundSystem
from universe import Universe, UniverseOptions


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Iterator[Clock]:
    """Use the dummy audio driver, a fake clock, and default settings."""
    if os.environ.get("SDL_AUDIODRIVER") != "dummy":
        pygame.mixer.quit()
        os.environ["SDL_AUDIODRIVER"] = "dummy"
    clock = Clock()
    monkeypatch.setattr(sounds, "_now", clock)
    if sounds._engine is not None and pygame.mixer.get_init() is not None:
        sounds._engine.stop(0)
        pygame.mixer.stop()
        sounds._engine._next_time.clear()
    yield clock
    sounds.set_volume(sounds.DEFAULT_VOLUME)
    if sounds.is_muted():
        sounds.toggle_mute()


class FakeChannel:
    """Always free, no matter how much faster than real time the test runs."""

    def get_busy(self) -> bool:
        return False

    def play(self, sound: pygame.mixer.Sound) -> None:
        pass

    def set_volume(self, left: float, right: float) -> None:
        assert 0 <= left <= 1
        assert 0 <= right <= 1

    def fadeout(self, milliseconds: int) -> None:
        pass


type Played = list[tuple[str, float, float]]


def new_game(
    monkeypatch: pytest.MonkeyPatch, *, finish_synthesis: bool = True
) -> tuple[Universe, PlayerShip, SoundSystem, Played]:
    """Create a universe with sound, and a list that `(name, gain, pan)` of every requested sound gets added to."""
    universe = Universe(None, 100)
    player = universe.add_player(PlayerConfig(relative_pos=Vec2(0, 0)))
    system = SoundSystem(universe)
    universe.add_system(system)
    engine = system._engine
    assert engine is not None
    if finish_synthesis:
        while len(engine.sounds) < len(SPECS):
            engine.work(1)
    played: Played = []
    play = engine.play

    def spy(name: str, now: float, *, gain: float, pan: float, **kwargs: int | None) -> bool:
        played.append((name, gain, pan))
        return play(name, now, gain=gain, pan=pan, **kwargs)

    monkeypatch.setattr(engine, "play", spy)
    system.step(0.01)
    return universe, player, system, played


def names(played: Played) -> set[str]:
    return {name for name, _, _ in played}


@pytest.mark.parametrize("name", SPECS)
def test_samples_are_clean(name: str) -> None:
    samples = sounds._run(sounds._finish(SPECS[name].recipe()))
    assert 0.03 < len(samples) / sounds.RATE < 3.5
    assert max(map(abs, samples)) == pytest.approx(1)
    assert abs(sum(samples) / len(samples)) < 0.01, "There's a DC offset"
    assert abs(samples[0]) < 0.01
    assert samples[-1] == 0
    assert max(map(abs, samples[-20:])) < 0.01, "It ends with a click"
    assert math.sqrt(sum(x * x for x in samples) / len(samples)) > 0.05, "It's nearly silent"


@pytest.mark.parametrize("size", [8, -8, 16, -16, 32, -32])
@pytest.mark.parametrize("channels", [1, 2, 6])
@pytest.mark.parametrize("rate", [11025, 22050, 48000])
def test_encode(rate: int, size: int, channels: int) -> None:
    samples = [math.sin(i / 20) for i in range(2205)]
    encoded = sounds._Format(rate, size, channels).encode(samples)
    frame_size = abs(size) // 8 * channels
    assert len(encoded) % frame_size == 0
    assert len(encoded) / frame_size / rate == pytest.approx(0.1, abs=0.001)


def test_unknown_format_disables_sound(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pygame.mixer, "get_init", lambda: (22050, 24, 2))
    monkeypatch.setattr(sounds, "_engine", None)
    system = SoundSystem(Universe(None, 100))
    assert not system.enabled
    system.step(0.01)


@pytest.mark.parametrize("mixer_format", [(44100, -16, 2), (48000, 32, 1), (22050, 8, 2)])
def test_uses_existing_mixer(clock: Clock, monkeypatch: pytest.MonkeyPatch, mixer_format: tuple[int, int, int]) -> None:
    monkeypatch.setattr(sounds, "_engine", None)
    monkeypatch.setattr(sounds, "STARTUP_SECONDS", 0.01)
    pygame.mixer.quit()
    pygame.mixer.init(*mixer_format)
    try:
        universe, player, _, played = new_game(monkeypatch, finish_synthesis=False)
        player.launch(player.new_bullet(Vec2(50, 0), Vec2(2500, 0)))
        for _ in range(180):
            universe.step(0.01)
            clock.now += 0.001
        assert "autocannon" in names(played)
    finally:
        pygame.mixer.quit()


def test_no_audio_device(monkeypatch: pytest.MonkeyPatch) -> None:
    pygame.mixer.quit()
    monkeypatch.setenv("SDL_AUDIODRIVER", "there-is-no-such-driver")
    universe, _ = Universe.from_options(UniverseOptions(small=True))
    (system,) = (system for system in universe.systems if isinstance(system, SoundSystem))
    assert not system.enabled
    for _ in range(20):
        universe.step(0.01)
    sounds.play_ui("select")
    sounds.play_in(universe, "pulse")
    sounds.set_volume(0.5)
    sounds.set_volume(sounds.DEFAULT_VOLUME)
    assert sounds.toggle_mute()
    assert not sounds.toggle_mute()


def test_quitting_the_mixer_is_harmless(clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    universe, player, system, _ = new_game(monkeypatch)
    pygame.mixer.quit()
    for _ in range(10):
        universe.events.emit(Boosted(player))
        universe.step(0.01)
        clock.now += 1
    assert not system.enabled
    sounds.stop_all()
    assert new_game(monkeypatch)[2].enabled


def test_events_make_sounds(clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    universe, player, system, played = new_game(monkeypatch)
    enemy = universe.add_enemy(EnemyConfig(relative_pos=Vec2(500, 0), target_ship=player), BulletEnemy)
    bullet = enemy.new_bullet(Vec2(0, 0), Vec2(0, 0))
    bullet.owner = player
    shielded = universe.add_enemy(EnemyConfig(relative_pos=Vec2(500, 0), target_ship=player), RocketEnemy)
    shielded.shield = 10
    for event, name in [
        (ShotFired(player, player.new_bullet(Vec2(0, 0), Vec2(1, 0))), "autocannon"),
        (ShotFired(player, player.new_flare(Vec2(0, 0), Vec2(1, 0))), "flare"),
        (ShotFired(enemy, bullet), "enemy_gun"),
        (ShotFired(shielded, shielded.new_bullet(Vec2(0, 0), Vec2(1, 0))), "rocket"),
        (ProjectileHit(enemy, bullet), "hit_hull"),
        (ProjectileHit(shielded, bullet), "hit_shield"),
        (ProjectileHit(player, bullet), "hurt"),
        (Explosion(enemy, 50), "explosion_small"),
        (Explosion(enemy, 100), "explosion_medium"),
        (Explosion(enemy, 500), "explosion_large"),
        (ShipDestroyed(enemy, player), "kill"),
        (PickupCollected(player, "Shield"), "pickup"),
        (Message("Wave 3", big=True), "wave"),
        (Message("Hello"), "blip"),
        (Boosted(enemy), "boost"),
    ]:
        played.clear()
        universe.events.emit(event)
        system.step(0.01)
        clock.now += 5
        assert names(played) == {name}, event


def test_projectiles_can_choose_their_sound(clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    universe, player, system, played = new_game(monkeypatch)

    class Laser(Bullet):
        SOUND = "rail"

    class Typo(Bullet):
        SOUND = "there is no such sound"

    for projectile_type, name in ((Laser, "rail"), (Typo, "autocannon")):
        played.clear()
        projectile = projectile_type(player, Vec2(0, 0), Vec2(0, 0), pygame.Color("red"))
        universe.events.emit(ShotFired(player, projectile))
        system.step(0.01)
        clock.now += 1
        assert names(played) == {name}


def test_things_without_events(clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    universe, player, system, played = new_game(monkeypatch)

    def after(seconds: float = 1.0) -> set[str]:
        played.clear()
        clock.now += seconds
        system.step(0.01)
        return names(played)

    assert after() == set()
    player.boost_cooldown_timer = 5
    assert after() == {"boost"}
    player.boost_cooldown_timer = 4
    player.shield = 30
    assert after() == set()
    player.shield = 10
    assert after() == {"hit_shield"}
    player.shield = 0
    assert after() == {"shield_break"}
    player.health = 80
    assert after() == {"hurt"}
    player.health = 20
    assert after() == {"hurt", "low_health"}
    assert after(0.5) == set()
    assert after(1.0) == {"low_health"}
    player.health = 100
    assert after(5) == set()

    enemy = universe.add_enemy(EnemyConfig(relative_pos=Vec2(500, 0), target_ship=player), BulletEnemy)
    assert after() == set()
    enemy.IS_BOSS = True
    assert after() == {"boss_alarm"}
    assert after() == set()
    universe.stats.outcome = "victory"
    assert after() == {"victory"}
    assert after() == set()


def test_only_most_important_announcement(clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    universe, _, system, played = new_game(monkeypatch)
    universe.events.emit(Message("Victory!", big=True))
    universe.stats.outcome = "victory"
    sounds.play_in(universe, "there is no such sound")
    system.step(0.01)
    clock.now += 0.1
    universe.events.emit(Message("You did it!", big=True))
    system.step(0.01)
    assert names(played) == {"victory"}
    clock.now += 5
    universe.events.emit(Message("Next wave", big=True))
    system.step(0.01)
    assert names(played) == {"victory", "wave"}


def test_distance_and_direction(clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    universe, player, system, played = new_game(monkeypatch)

    def gain_and_pan(pos: Vec2) -> tuple[float, float] | None:
        played.clear()
        clock.now += 1
        enemy = BulletEnemy(player, EnemyConfig(relative_pos=pos, target_ship=player))
        system.request("explosion_medium", enemy)
        system.step(0.01)
        return played[0][1:] if played else None

    near, far = gain_and_pan(Vec2(-300, 0)), gain_and_pan(Vec2(3000, 0))
    assert near is not None
    assert far is not None
    assert near[0] > 2 * far[0]
    assert near[1] < 0 < far[1] < 1
    assert gain_and_pan(Vec2(0, 100000)) is None


def test_rate_limit(clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    """Forty ships with twelve shots per second shouldn't be forty times as loud as one."""
    engine = sounds._get_engine()
    assert engine is not None
    monkeypatch.setattr(engine, "_channels", [FakeChannel() for _ in range(sounds.CHANNELS)])
    count = 0
    for _ in range(100):
        count += sum(engine.play("enemy_gun", clock.now, priority=sounds.ENEMY) for _ in range(5))
        clock.now += 0.01
    assert 5 < count < 20


@pytest.mark.parametrize("volume", [0.1, 0.7, 1.0])
def test_never_clips(clock: Clock, monkeypatch: pytest.MonkeyPatch, volume: float) -> None:
    engine = sounds._get_engine()
    assert engine is not None
    monkeypatch.setattr(engine, "_channels", [FakeChannel() for _ in range(sounds.CHANNELS)])
    sounds.set_volume(volume)
    rng = Random(5)
    busiest = 0
    for _ in range(3000):
        clock.now += rng.expovariate(100)
        played = engine.play(rng.choice(list(SPECS)), clock.now, gain=rng.random(), priority=rng.randrange(4))
        voices = engine._voices
        busiest = max(busiest, len(voices))
        peak = sum(voice.load(clock.now) for voice in voices) + sounds.MUSIC_HEADROOM
        assert peak * volume <= 1.0001 or not played
        assert len({id(voice.channel) for voice in voices}) == len(voices)
    assert busiest > 3


def test_volume_and_mute(clock: Clock) -> None:
    sounds.set_volume(7)
    assert sounds.get_volume() == 1
    sounds.set_volume(0.5)
    engine = sounds._get_engine()
    assert engine is not None
    assert engine.play("wave", clock.now)
    assert engine._voices[0].channel.get_busy()
    assert sounds.toggle_mute()
    assert sounds.is_muted()
    assert engine._voices == []
    clock.now += 5
    assert not engine.play("wave", clock.now)
    assert not sounds.toggle_mute()
    assert engine.play("wave", clock.now)


def test_music(clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    universe, player, system, _ = new_game(monkeypatch)
    engine = system._engine
    assert engine is not None
    for _ in engine._jobs:
        pass
    music = engine.music
    assert music.drums is not None
    for bass in music.basses:
        assert 2 * bass.get_length() == pytest.approx(music.PHRASE_SECONDS, abs=0.001)
        assert bass.get_length() == music.drums.get_length()
    assert len({pad.get_length() for pad in music.pads}) == 1

    def play(seconds: float) -> None:
        for _ in range(int(seconds * 10)):
            clock.now += 0.1
            system.step(0.01)

    play(10)
    assert music.intensity == 0
    assert any(channel.get_busy() for channel in music._pad_channels)
    enemies = [
        universe.add_enemy(EnemyConfig(relative_pos=Vec2(600, 100 * i), target_ship=player), BulletEnemy)
        for i in range(8)
    ]
    play(10)
    assert music.intensity > 1
    for enemy in enemies:
        enemy._add_vel(Vec2(1e6, 0))
        enemy.step(0.1)
    play(20)
    assert music.intensity < 0.1


def test_startup_and_restart_are_fast(clock: Clock) -> None:  # noqa: ARG001
    _ = SoundSystem(Universe(None, 100))
    engine = sounds._engine
    assert engine is not None
    cached = dict(engine.sounds)
    system = SoundSystem(Universe(None, 100))
    assert system._engine is engine
    assert all(engine.sounds[name] is sound for name, sound in cached.items())


def test_synthesis_is_split_into_small_parts(clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ARG001
    """Creating a sound that's needed right now used to block the game for 50ms."""
    monkeypatch.setattr(sounds, "_engine", None)
    engine = sounds._get_engine()
    assert engine is not None
    assert not engine.is_ready("explosion_large")
    monkeypatch.setattr(sounds, "CHUNK", 1024)
    parts = sum(1 for _ in engine._urgent_jobs["explosion_large"])
    seconds = sum(1.5 / pitch for pitch in (1, *SPECS["explosion_large"].pitches))
    # At the very least, nothing goes through all samples at once
    assert parts > 2 * seconds * sounds.RATE / 1024
    assert engine.is_ready("explosion_large")


def test_late_sounds(clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    """Sounds that don't exist yet are created before all others, and played as soon as possible."""
    monkeypatch.setattr(sounds, "_engine", None)
    monkeypatch.setattr(sounds, "STARTUP_SECONDS", 0.0)
    universe, player, system, played = new_game(monkeypatch, finish_synthesis=False)
    engine = system._engine
    assert engine is not None
    universe.events.emit(Boosted(player))
    universe.stats.outcome = "victory"
    universe.events.emit(Message("Victory!", big=True))
    system.step(0.01)
    assert names(played) == set()
    while engine._urgent_jobs:
        engine.work(1)
    clock.now += 0.1
    system.step(0.01)
    assert names(played) == {"boost", "victory"}
    # Better never than late
    played.clear()
    engine.sounds.pop("singularity", None)
    sounds.play_in(universe, "singularity")
    system.step(0.01)
    clock.now += 1
    system.step(0.01)
    while engine._urgent_jobs:
        engine.work(1)
    system.step(0.01)
    assert names(played) == set()
    assert system._pending == {}
