import time

import pytest

import profiler
from profiler import MethodStats, Profiler


class Clock:
    """A clock that only ticks when told to, so that these tests don't depend on how busy the computer is."""

    def __init__(self) -> None:
        self.now = 123_456_789

    def sleep(self, milliseconds: float) -> None:
        self.now += round(milliseconds * 1e6)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(profiler.time, "perf_counter_ns", lambda: clock.now)
    return clock


def by_name(stats: list[MethodStats]) -> dict[str, MethodStats]:
    result = {method.name.rpartition(".")[2]: method for method in stats}
    assert len(result) == len(stats), "Every method should have exactly one entry"
    return result


def test_profiler(clock: Clock) -> None:
    test_profiler = Profiler()

    @test_profiler.profile_method
    def method_a(milliseconds: float) -> float:
        clock.sleep(milliseconds)
        return 2 * milliseconds

    @test_profiler.profile_method
    def method_b() -> None:
        clock.sleep(10)

    @test_profiler.profile_method
    def method_c() -> None:
        pass

    assert method_a(20) == 40, "The result should be passed through"
    method_c()
    clock.sleep(1000)  # Time outside of profiled methods doesn't count
    method_a(20)
    method_b()
    method_a(50)

    stats = test_profiler.get_stats()
    assert [method.name.rpartition(".")[2] for method in stats] == ["method_a", "method_b", "method_c"]
    a, b, c = stats

    assert a.call_count == 3
    assert a.total_time == pytest.approx(90)
    assert a.average_time == pytest.approx(30)
    assert a.median_time == pytest.approx(20)
    assert a.standard_deviation > 0

    assert b.call_count == 1
    assert (b.total_time, b.average_time, b.median_time) == pytest.approx((10, 10, 10))
    assert b.standard_deviation == 0

    assert c.call_count == 1
    assert (c.total_time, c.average_time, c.median_time, c.standard_deviation) == (0, 0, 0, 0)

    report = test_profiler.stats_to_str().splitlines()
    assert len(report) == 5
    assert "90.000" in report[2]


def test_profiler_with_real_clock() -> None:
    """Sleeping may take much longer than requested if the computer is busy, but never shorter."""
    test_profiler = Profiler()

    @test_profiler.profile_method
    def method_a() -> None:
        time.sleep(0.02)

    before = time.perf_counter()
    method_a()
    method_a()
    elapsed = 1000 * (time.perf_counter() - before)

    a = by_name(test_profiler.get_stats())["method_a"]
    assert a.call_count == 2
    assert 39 < a.total_time <= elapsed
    assert a.average_time == pytest.approx(a.total_time / 2)
