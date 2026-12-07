"""Time and interval triggers: grace, `missed`, sun offsets, unreadable sun and clocks set back."""

from datetime import datetime, timedelta, timezone

from engine import Engine
from engine_fakes import FakeWorld, ExplodingWorld, at, engine_with, outcomes, spec


def tick_every_minute(engine, start, end):
    now = start
    while now <= end:
        engine.tick(now)
        now += timedelta(minutes=1)


def test_time_trigger_fires_once_per_day_with_its_occurrence():
    engine, world = engine_with(spec([{"time": "15:00"}]), now=at(12))
    engine.tick(at(14, 59, 59))
    assert engine.traces("t") == []
    engine.tick(at(15, 0, 0))
    engine.tick(at(15, 0, 1))
    engine.tick(at(15, 10, 0))
    assert outcomes(engine) == ["ran"]
    engine.tick(at(15, 0, 0, day=8))
    assert outcomes(engine) == ["ran", "ran"]
    fired_by = engine.traces("t")[0].fired_by
    assert fired_by["kind"] == "time" and fired_by["time"] == "15:00"
    assert fired_by["occurrence"] == at(15, 0, 0).isoformat()


def test_time_trigger_grace_is_fifteen_minutes_inclusive_then_it_is_missed_once():
    engine, world = engine_with(spec([{"time": "15:00"}]), now=at(12))
    engine.tick(at(15, 15, 0))
    assert outcomes(engine) == ["ran"]

    engine, world = engine_with(spec([{"time": "15:00"}]), now=at(12))
    engine.tick(at(15, 15, 1))
    engine.tick(at(15, 16, 0))
    engine.tick(at(20, 0, 0))
    assert outcomes(engine) == ["missed"] and world.executed == []
    trace = engine.traces("t")[0]
    assert trace.fired_by["occurrence"] == at(15, 0, 0).isoformat() and "15:00" in trace.detail
    assert all(step["status"] == "not run" for step in trace.steps)
    engine.tick(at(15, 0, 0, day=8))  # tomorrow is unaffected
    assert outcomes(engine) == ["missed", "ran"]


def test_ticks_that_stop_across_the_time_record_it_as_missed():
    engine, world = engine_with(spec([{"time": "23:30"}]), now=at(12))
    engine.tick(at(23, 0, 0))
    engine.tick(at(7, 0, 0, day=8))
    assert outcomes(engine) == ["missed"] and world.executed == []
    assert engine.traces("t")[0].fired_by["occurrence"] == at(23, 30, 0).isoformat()


def test_a_time_equal_to_the_load_time_does_not_fire_it_is_recorded_as_missed_at_load():
    engine, world = engine_with(spec([{"time": "15:00"}]), now=at(15, 0, 0))
    engine.tick(at(15, 0, 0))
    engine.tick(at(15, 0, 1))
    engine.tick(at(15, 10, 0))
    assert outcomes(engine) == ["missed"] and world.executed == []
    engine.tick(at(15, 0, 0, day=8))
    assert outcomes(engine) == ["missed", "ran"]


def test_time_that_passed_before_the_load_is_not_fired_late_nor_reported_missed():
    engine, _ = engine_with(spec([{"time": "15:00"}]), now=at(17))
    engine.tick(at(17, 0, 1))
    engine.tick(at(23, 0, 0))
    assert engine.traces("t") == []
    engine.tick(at(15, 0, 0, day=8))
    assert outcomes(engine) == ["ran"]


def test_a_clock_set_backwards_never_fires_an_occurrence_twice():
    engine, world = engine_with(spec([{"time": "15:00"}]), now=at(12))
    engine.tick(at(15, 0, 0))
    engine.tick(at(14, 0, 0))
    engine.tick(at(15, 0, 0))
    engine.tick(at(15, 5, 0))
    assert outcomes(engine) == ["ran"] and len(world.executed) == 1


def test_sun_relative_time_with_offset():
    engine, world = engine_with(spec([{"time": "sunset-20m"}]), now=at(12))
    engine.tick(at(15, 39, 59))
    assert engine.traces("t") == []
    engine.tick(at(15, 40, 0))
    engine.tick(at(16, 0, 0))
    assert outcomes(engine) == ["ran"]
    world.sunset_at = (17, 0)
    engine.tick(at(16, 39, 59, day=8))
    assert outcomes(engine) == ["ran"]
    engine.tick(at(16, 40, 0, day=8))
    assert outcomes(engine) == ["ran", "ran"]

    engine, _ = engine_with(spec([{"time": "sunrise+1h"}]), now=at(5))
    engine.tick(at(7, 59, 59))
    assert engine.traces("t") == []
    engine.tick(at(8, 0, 0))
    assert outcomes(engine) == ["ran"]


def test_sunset_plus_ten_hours_fires_the_next_morning():
    world = FakeWorld()
    world.sunrise_at, world.sunset_at = (8, 0), (16, 0)
    engine, _ = engine_with(spec([{"time": "sunset+10h"}]), now=at(12), world=world)
    tick_every_minute(engine, at(12, 1), at(23, 59))
    assert engine.traces("t") == []
    engine.tick(at(1, 59, 59, day=8))
    assert engine.traces("t") == []
    engine.tick(at(2, 0, 0, day=8))
    assert outcomes(engine) == ["ran"]
    assert engine.traces("t")[0].fired_by["occurrence"] == at(2, 0, 0, day=8).isoformat()
    tick_every_minute(engine, at(2, 1, 0, day=8), at(23, 59, 0, day=8))
    assert outcomes(engine) == ["ran"]


def test_sunrise_minus_ten_hours_fires_the_evening_before():
    world = FakeWorld()
    world.sunrise_at, world.sunset_at = (8, 0), (16, 0)
    engine, _ = engine_with(spec([{"time": "sunrise-10h"}]), now=at(12), world=world)
    engine.tick(at(21, 59, 59))
    assert engine.traces("t") == []
    engine.tick(at(22, 0, 0))
    assert outcomes(engine) == ["ran"]
    assert engine.traces("t")[0].fired_by["occurrence"] == at(22, 0, 0).isoformat()
    tick_every_minute(engine, at(22, 1, 0), at(23, 59, 0))
    tick_every_minute(engine, at(0, 0, 0, day=8), at(21, 59, 0, day=8))
    assert outcomes(engine) == ["ran"]
    engine.tick(at(22, 0, 0, day=8))
    assert outcomes(engine) == ["ran", "ran"]


def test_sun_times_unreadable_at_sunset_then_readable_hours_later_is_missed_not_late():
    world = FakeWorld()
    world.sun_error = "no location configured"
    engine, _ = engine_with(spec([{"time": "sunset"}]), now=at(12), world=world)
    engine.tick(at(16, 0, 0))
    assert outcomes(engine) == ["trigger_unknown"]
    world.sun_error = None
    engine.tick(at(20, 0, 0))
    assert outcomes(engine) == ["trigger_unknown", "missed"] and world.executed == []
    assert engine.traces("t")[1].fired_by["occurrence"] == at(16, 0, 0).isoformat()


def test_unreadable_sun_gives_one_trigger_unknown_per_day_not_one_per_tick():
    world = ExplodingWorld()
    world.sun_error = "no location configured"
    engine, _ = engine_with(spec([{"time": "sunset"}]), now=at(6), world=world)
    for hour in range(7, 20):
        engine.tick(at(hour))
    assert outcomes(engine) == ["trigger_unknown"]
    trace = engine.traces("t")[0]
    assert "no location configured" in trace.detail
    assert all(step["status"] == "not run" for step in trace.steps)
    engine.tick(at(8, day=8))
    engine.tick(at(9, day=8))
    assert outcomes(engine) == ["trigger_unknown", "trigger_unknown"]
    assert world.touched == []


class AwareSunWorld(FakeWorld):
    def sun_times(self, day):
        return (datetime(day.year, day.month, day.day, 7, tzinfo=timezone.utc),
                datetime(day.year, day.month, day.day, 16, tzinfo=timezone.utc))


def test_aware_sun_times_with_a_naive_now_make_a_time_trigger_unknown_not_an_exception():
    engine = Engine(AwareSunWorld())
    engine.load_automation(spec([{"time": "sunset"}], id="sun"), at(6))
    engine.load_automation(spec([{"every": "1m"}], id="other"), at(6))
    engine.tick(at(17))
    assert outcomes(engine, "sun") == ["trigger_unknown"]
    assert "TypeError" in engine.traces("sun")[0].detail
    assert outcomes(engine, "other") == ["ran"]


def test_a_world_that_returns_the_wrong_shape_for_sun_times_is_unknown_for_a_time_trigger():
    class NoneSun(FakeWorld):
        def sun_times(self, day):
            return None

    engine, _ = engine_with(spec([{"time": "sunrise"}]), now=at(6), world=NoneSun())
    engine.tick(at(8))
    assert outcomes(engine) == ["trigger_unknown"]


# ---- interval ------------------------------------------------------------------------


def test_interval_fires_every_d_from_the_load_and_once_for_a_late_tick():
    engine, _ = engine_with(spec([{"every": "10m"}]), now=at(12, 0, 0))
    engine.tick(at(12, 9, 59))
    assert engine.traces("t") == []
    engine.tick(at(12, 10, 0))
    assert len(engine.traces("t")) == 1
    assert engine.traces("t")[0].fired_by["due"] == at(12, 10, 0).isoformat()
    engine.tick(at(12, 19, 59))
    assert len(engine.traces("t")) == 1
    engine.tick(at(12, 55, 0))  # four periods late: one firing, then back on the 10 minute grid
    assert len(engine.traces("t")) == 2
    assert engine.traces("t")[1].fired_by["due"] == at(12, 20, 0).isoformat()
    engine.tick(at(12, 59, 59))
    assert len(engine.traces("t")) == 2
    engine.tick(at(13, 0, 0))
    assert len(engine.traces("t")) == 3


def test_interval_after_the_clock_is_set_back_reschedules_from_now_with_no_burst_and_no_stall():
    engine, _ = engine_with(spec([{"every": "10m"}]), now=at(12, 0, 0))
    engine.tick(at(12, 10, 0))
    engine.tick(at(12, 20, 0))
    assert len(engine.traces("t")) == 2
    engine.tick(at(10, 0, 0))  # set back two hours
    assert len(engine.traces("t")) == 2
    engine.tick(at(10, 9, 59))
    assert len(engine.traces("t")) == 2
    engine.tick(at(10, 10, 0))
    assert len(engine.traces("t")) == 3
    engine.tick(at(10, 10, 1))
    engine.tick(at(10, 19, 59))
    assert len(engine.traces("t")) == 3
    engine.tick(at(10, 20, 0))
    assert len(engine.traces("t")) == 4


def test_interval_with_the_clock_set_back_by_less_than_d_keeps_its_schedule():
    engine, _ = engine_with(spec([{"every": "10m"}]), now=at(12, 0, 0))
    engine.tick(at(12, 10, 0))
    engine.tick(at(12, 8, 0))
    engine.tick(at(12, 19, 59))
    assert len(engine.traces("t")) == 1
    engine.tick(at(12, 20, 0))
    assert len(engine.traces("t")) == 2
