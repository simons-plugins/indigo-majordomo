"""Three-valued `if` evaluation, windows and sun conditions, against a fake world."""

import itertools
from datetime import datetime, timedelta, timezone

import pytest

from engine import Engine
from engine_fakes import DEV, VAR, FakeWorld, ExplodingWorld, at, engine_with, leaf, outcomes, spec, temp
from engine_world import CannotRead

STATE_TO_VALUE = {"true": "a", "false": "b"}  # "unknown" means the variable cannot be read
ALL_TABLE = {("true", "true"): "true", ("true", "false"): "false", ("true", "unknown"): "unknown",
             ("false", "true"): "false", ("false", "false"): "false", ("false", "unknown"): "false",
             ("unknown", "true"): "unknown", ("unknown", "false"): "false", ("unknown", "unknown"): "unknown"}
ANY_TABLE = {("true", "true"): "true", ("true", "false"): "true", ("true", "unknown"): "true",
             ("false", "true"): "true", ("false", "false"): "false", ("false", "unknown"): "unknown",
             ("unknown", "true"): "true", ("unknown", "false"): "unknown", ("unknown", "unknown"): "unknown"}
NOT_TABLE = {"true": "false", "false": "true", "unknown": "unknown"}
OUTCOME = {"true": "ran", "false": "conditions_false", "unknown": "conditions_unknown"}


def run_condition(condition, states, world=None):
    world = world or FakeWorld()
    for n, state in states.items():
        if state in STATE_TO_VALUE:
            world.variables[n] = STATE_TO_VALUE[state]
    engine, _ = engine_with(spec([{"every": "1m"}], if_=condition), world=world)
    engine.tick(at(12, 1))
    return engine.traces("t")[0], world


def condition_outcome(condition, now_at, world=None):
    """Fire an `every 1m` automation one minute after the load so the condition sees exactly `now_at`."""
    engine, world = engine_with(spec([{"every": "1m"}], if_=[condition]), world=world,
                                now=now_at - timedelta(minutes=1))
    engine.tick(now_at)
    return outcomes(engine)[0], engine


@pytest.mark.parametrize("x, y", itertools.product(("true", "false", "unknown"), repeat=2))
def test_all_and_any_truth_tables(x, y):
    trace, world = run_condition([{"all": [leaf(1), leaf(2)]}], {1: x, 2: y})
    assert trace.conditions["verdict"] == ALL_TABLE[(x, y)]
    assert trace.outcome == OUTCOME[ALL_TABLE[(x, y)]]
    assert len(world.executed) == (1 if trace.outcome == "ran" else 0)
    trace, _ = run_condition([{"any": [leaf(1), leaf(2)]}], {1: x, 2: y})
    assert trace.conditions["verdict"] == ANY_TABLE[(x, y)]
    assert trace.outcome == OUTCOME[ANY_TABLE[(x, y)]]


@pytest.mark.parametrize("x", ("true", "false", "unknown"))
def test_not_truth_table(x):
    trace, _ = run_condition([{"not": leaf(1)}], {1: x})
    assert trace.conditions["verdict"] == NOT_TABLE[x]
    assert trace.outcome == OUTCOME[NOT_TABLE[x]]


def test_top_level_if_is_an_all_and_empty_if_is_true():
    trace, _ = run_condition([leaf(1), leaf(2)], {1: "false", 2: "unknown"})
    assert trace.outcome == "conditions_false"
    trace, _ = run_condition([leaf(1), leaf(2)], {1: "true", 2: "unknown"})
    assert trace.outcome == "conditions_unknown"
    trace, _ = run_condition([], {})
    assert trace.outcome == "ran"
    engine, _ = engine_with(spec([{"every": "1m"}]))
    engine.tick(at(12, 1))
    assert outcomes(engine) == ["ran"]


def test_unreadable_device_is_unknown_not_false_and_no_step_runs():
    world = ExplodingWorld()
    engine, _ = engine_with(spec([{"every": "1m"}], if_=[temp(above=5)]), world=world)
    engine.tick(at(12, 1))
    trace = engine.traces("t")[0]
    assert trace.outcome == "conditions_unknown"
    node = trace.conditions["children"][0]
    assert node["verdict"] == "unknown"
    assert "device 1 has no readable state temp" in node["reason"]
    assert all(step["status"] == "not run" for step in trace.steps)
    assert world.touched == []


def test_unreadable_variable_reason_carries_the_exception_type_and_differs_from_a_missing_one():
    class Broken(ExplodingWorld):
        def read_variable(self, variable_id):
            raise OSError("socket closed")

    engine, world = engine_with(spec([{"every": "1m"}], if_=[leaf(1)]), world=Broken())
    engine.tick(at(12, 1))
    assert outcomes(engine) == ["conditions_unknown"] and world.touched == []
    broken = engine.traces("t")[0].conditions["children"][0]["reason"]
    assert "OSError" in broken and "socket closed" in broken

    engine, world = engine_with(spec([{"every": "1m"}], if_=[leaf(1)]), world=ExplodingWorld())
    engine.tick(at(12, 1))
    missing = engine.traces("t")[0].conditions["children"][0]["reason"]
    assert "variable 1 does not exist" in missing and "OSError" not in missing
    assert broken != missing


def test_a_cannot_read_keeps_its_plain_reason_and_other_exceptions_keep_their_type():
    class Odd(FakeWorld):
        def read_device_state(self, device_id, state):
            raise KeyError("gone")

    engine, _ = engine_with(spec([{"every": "1m"}], if_=[temp(above=5)]), world=Odd())
    engine.tick(at(12, 1))
    assert "KeyError" in engine.traces("t")[0].conditions["children"][0]["reason"]

    class Mislabelled(FakeWorld):
        def read_device_state(self, device_id, state):
            error = RuntimeError("lookup failed")
            error.reason = "looks friendly but is not a CannotRead"
            raise error

    engine, _ = engine_with(spec([{"every": "1m"}], if_=[temp(above=5)]), world=Mislabelled())
    engine.tick(at(12, 1))
    reason = engine.traces("t")[0].conditions["children"][0]["reason"]
    assert "RuntimeError" in reason and "lookup failed" in reason
    assert CannotRead("x").reason == "x"


def test_numeric_comparison_on_non_numeric_value_is_unknown():
    world = ExplodingWorld(temp="hot")
    engine, _ = engine_with(spec([{"every": "1m"}], if_=[temp(above=5)]), world=world)
    engine.tick(at(12, 1))
    assert outcomes(engine) == ["conditions_unknown"]
    assert "'hot' is not a number" in engine.traces("t")[0].conditions["children"][0]["reason"]

    world = ExplodingWorld(var="n/a")
    engine, _ = engine_with(spec([{"every": "1m"}], if_=[{"variable": VAR, "at_most": 5}]), world=world)
    engine.tick(at(12, 1))
    assert outcomes(engine) == ["conditions_unknown"] and world.touched == []


def test_a_bool_device_state_with_above_zero_is_unknown_as_a_condition():
    world = ExplodingWorld()
    world.devices[(1, "onOffState")] = True
    condition = {"device": DEV, "state": "onOffState", "above": 0}
    engine, _ = engine_with(spec([{"every": "1m"}], if_=[condition]), world=world)
    engine.tick(at(12, 1))
    assert outcomes(engine) == ["conditions_unknown"] and world.touched == []


def test_device_and_variable_comparisons_give_true_and_false():
    world = FakeWorld(temp=5, var="7")
    world.devices[(1, "on")] = True
    cases = [
        (temp(equals=5), "ran"), (temp(equals=True), "conditions_unknown"),  # a number is not a switch: unknown
        ({"device": DEV, "state": "on", "equals": True}, "ran"),
        ({"device": DEV, "state": "on", "equals": 1}, "conditions_unknown"),
        (temp(at_least=5), "ran"), (temp(above=5), "conditions_false"),
        (temp(at_most=5), "ran"), (temp(below=5), "conditions_false"),
        ({"variable": VAR, "above": 6}, "ran"), ({"variable": VAR, "equals": "7.0"}, "conditions_false"),
    ]
    for condition, expected in cases:
        engine, _ = engine_with(spec([{"every": "1m"}], if_=[condition]), world=world)
        engine.tick(at(12, 1))
        assert outcomes(engine) == [expected], condition


def test_the_trace_keeps_a_verdict_for_every_item_even_after_a_false_one():
    world = FakeWorld()
    world.variables.update({1: "b", 3: "a"})
    condition = [leaf(1), {"any": [leaf(2), leaf(3)]}, {"not": leaf(3)}]
    engine, _ = engine_with(spec([{"every": "1m"}], if_=condition), world=world)
    engine.tick(at(12, 1))
    tree = engine.traces("t")[0].conditions
    assert tree["verdict"] == "false"
    assert [c["verdict"] for c in tree["children"]] == ["false", "true", "false"]
    assert [c["verdict"] for c in tree["children"][1]["children"]] == ["unknown", "true"]
    assert tree["children"][0]["observed"] == "b"


# ---- windows -----------------------------------------------------------------------------


@pytest.mark.parametrize("window, hour, minute, expected", [
    ({"after": "09:00"}, 8, 59, "conditions_false"), ({"after": "09:00"}, 9, 0, "ran"),
    ({"before": "09:00"}, 8, 59, "ran"), ({"before": "09:00"}, 9, 0, "conditions_false"),
    ({"after": "09:00", "before": "17:00"}, 8, 59, "conditions_false"),
    ({"after": "09:00", "before": "17:00"}, 9, 0, "ran"),
    ({"after": "09:00", "before": "17:00"}, 12, 0, "ran"),
    ({"after": "09:00", "before": "17:00"}, 16, 59, "ran"),
    ({"after": "09:00", "before": "17:00"}, 17, 0, "conditions_false"),
    ({"after": "09:00", "before": "17:00"}, 20, 0, "conditions_false"),
])
def test_window_boundaries_after_is_inclusive_and_before_is_exclusive(window, hour, minute, expected):
    result, _ = condition_outcome(window, at(hour, minute, 0))
    assert result == expected


@pytest.mark.parametrize("hour, minute, expected", [
    (21, 59, "conditions_false"), (22, 0, "ran"), (23, 30, "ran"), (2, 0, "ran"), (5, 59, "ran"),
    (6, 0, "conditions_false"), (12, 0, "conditions_false"),
])
def test_window_wrapping_past_midnight_boundaries(hour, minute, expected):
    result, _ = condition_outcome({"after": "22:00", "before": "06:00"}, at(hour, minute, 0))
    assert result == expected


def test_a_window_is_checked_at_the_firing_time_not_the_load_time():
    engine, _ = engine_with(spec([{"every": "1m"}], if_=[{"after": "09:00", "before": "17:00"}]), now=at(8, 0, 0))
    engine.tick(at(8, 1, 0))
    engine.tick(at(9, 0, 0))
    engine.tick(at(17, 0, 0))
    assert outcomes(engine) == ["conditions_false", "ran", "conditions_false"]


@pytest.mark.parametrize("want, hour, minute, second, expected", [
    ("up", 6, 59, 59, "conditions_false"), ("up", 7, 0, 0, "ran"), ("up", 12, 0, 0, "ran"),
    ("up", 15, 59, 59, "ran"), ("up", 16, 0, 0, "conditions_false"),
    ("down", 6, 59, 59, "ran"), ("down", 7, 0, 0, "conditions_false"), ("down", 15, 59, 59, "conditions_false"),
    ("down", 16, 0, 0, "ran"),
])
def test_sun_boundaries_up_from_sunrise_inclusive_until_sunset_exclusive(want, hour, minute, second, expected):
    result, _ = condition_outcome({"sun": want}, at(hour, minute, second))
    assert result == expected


def test_sun_relative_windows():
    result, _ = condition_outcome({"after": "sunset-20m"}, at(15, 40, 0))
    assert result == "ran"
    result, _ = condition_outcome({"after": "sunset-20m"}, at(15, 39, 59))
    assert result == "conditions_false"


def test_sun_window_that_is_empty_on_a_day_is_false_with_a_detail_saying_so():
    world = FakeWorld()
    world.sunset_at = (21, 30)  # midsummer, far north: sunset is after 21:00
    for hour in (12, 21, 22):  # nominal after (18:00) is before 21:00, so this is a same-day window
        engine, _ = engine_with(spec([{"every": "1m"}], if_=[{"after": "sunset", "before": "21:00"}]),
                                now=at(hour, 0, 0), world=world)
        engine.tick(at(hour, 1, 0))
        assert outcomes(engine) == ["conditions_false"], hour
        assert "empty" in engine.traces("t")[0].conditions["children"][0]["detail"]


def test_sun_window_that_is_not_empty_is_a_normal_same_day_window():
    for hour, minute, expected in ((15, 59, "conditions_false"), (16, 0, "ran"), (20, 59, "ran"),
                                   (21, 0, "conditions_false")):
        result, _ = condition_outcome({"after": "sunset", "before": "21:00"}, at(hour, minute, 0))
        assert result == expected, (hour, minute)


def test_window_wrap_is_decided_by_nominal_order_not_by_todays_sun_times():
    world = FakeWorld()
    world.sunrise_at = (9, 0)  # a late sunrise: actual `after sunrise` is later than 06:00
    # nominal sunrise is 06:00, which is before 07:00: a same-day window, not a wrapping one
    result, _ = condition_outcome({"after": "sunrise", "before": "07:00"}, at(23, 0, 0), world=world)
    assert result == "conditions_false"
    result, _ = condition_outcome({"after": "sunrise", "before": "07:00"}, at(8, 0, 0), world=world)
    assert result == "conditions_false"
    # nominal sunset (18:00) is after 06:00: it wraps, using today's actual sunset (16:00)
    for hour, expected in ((15, "conditions_false"), (16, "ran"), (17, "ran"), (23, "ran"), (3, "ran"),
                           (12, "conditions_false")):
        result, _ = condition_outcome({"after": "sunset", "before": "06:00"}, at(hour, 0, 0))
        assert result == expected, hour


def test_unreadable_sun_makes_sun_and_sun_window_conditions_unknown():
    for condition in ({"sun": "up"}, {"after": "sunset"}, {"before": "10:00", "after": "sunrise"}):
        world = ExplodingWorld()
        world.sun_error = "no sun data"
        engine, _ = engine_with(spec([{"every": "1m"}], if_=[condition]), world=world)
        engine.tick(at(12, 1))
        assert outcomes(engine) == ["conditions_unknown"], condition
        assert "no sun data" in engine.traces("t")[0].conditions["children"][0]["reason"]
        assert world.touched == []


class AwareSunWorld(FakeWorld):
    def sun_times(self, day):
        return (datetime(day.year, day.month, day.day, 7, tzinfo=timezone.utc),
                datetime(day.year, day.month, day.day, 16, tzinfo=timezone.utc))


def test_aware_sun_times_with_a_naive_now_are_unknown_with_a_reason_and_do_not_raise():
    for condition in ({"sun": "up"}, {"after": "sunset"}, {"after": "sunrise", "before": "20:00"}):
        engine, _ = engine_with(spec([{"every": "1m"}], if_=[condition]), world=AwareSunWorld())
        engine.tick(at(12, 1))
        assert outcomes(engine) == ["conditions_unknown"], condition
        assert "TypeError" in engine.traces("t")[0].conditions["children"][0]["reason"]


def test_sun_times_of_the_wrong_shape_are_unknown():
    class Garbage(FakeWorld):
        def sun_times(self, day):
            return None

    engine, _ = engine_with(spec([{"every": "1m"}], if_=[{"sun": "up"}]), world=Garbage())
    engine.tick(at(12, 1))
    assert outcomes(engine) == ["conditions_unknown"]


def test_an_overnight_window_with_a_sun_offset_uses_each_ends_own_anchor_days():
    world = FakeWorld()
    world.sunset_at = (21, 30)  # `after sunset+7h` is 04:30 the next morning: the window is 04:30 to 06:00
    window = {"after": "sunset+7h", "before": "06:00"}
    for hour, minute, expected in ((23, 0, "conditions_false"), (2, 0, "conditions_false"),
                                   (4, 0, "conditions_false"), (4, 30, "ran"), (5, 0, "ran"),
                                   (5, 59, "ran"), (6, 0, "conditions_false"), (6, 30, "conditions_false")):
        result, _ = condition_outcome(window, at(hour, minute, 0), world=world)
        assert result == expected, (hour, minute)


def test_a_sun_offset_can_flip_the_nominal_order_of_the_ends():
    world = FakeWorld()  # sunrise 07:00, sunset 16:00
    # nominal `after` 18:00 (sunrise+12h) is later than 17:00: overnight, from 19:00 until 17:00 next day
    window = {"after": "sunrise+12h", "before": "17:00"}
    for hour, expected in ((20, "ran"), (3, "ran"), (16, "ran"), (18, "conditions_false")):
        result, _ = condition_outcome(window, at(hour, 0, 0), world=world)
        assert result == expected, hour
    # without the offset it is a plain same-day window, 07:00 until 17:00
    for hour, expected in ((6, "conditions_false"), (7, "ran"), (16, "ran"), (17, "conditions_false"),
                           (20, "conditions_false")):
        result, _ = condition_outcome({"after": "sunrise", "before": "17:00"}, at(hour, 0, 0), world=world)
        assert result == expected, hour
    # sunset-12h is nominally 06:00, before 07:00: same-day, 04:00 until 07:00 here
    for hour, expected in ((3, "conditions_false"), (4, "ran"), (6, "ran"), (7, "conditions_false")):
        result, _ = condition_outcome({"after": "sunset-12h", "before": "07:00"}, at(hour, 0, 0), world=world)
        assert result == expected, hour


# ---- sun offsets that cross midnight, for every window form --------------------------------------------------

LATE_SUNSET = {"sunrise_at": (7, 0), "sunset_at": (21, 30)}


def late_sun_world():
    world = FakeWorld()
    world.sunrise_at, world.sunset_at = LATE_SUNSET["sunrise_at"], LATE_SUNSET["sunset_at"]
    return world


@pytest.mark.parametrize("window, moment, expected", [
    # one end, after: the occurrence on today's date decides (sunset+7h is 04:30)
    ({"after": "sunset+7h"}, (0, 0, 0), "conditions_false"),
    ({"after": "sunset+7h"}, (4, 29, 59), "conditions_false"),
    ({"after": "sunset+7h"}, (4, 30, 0), "ran"),
    ({"after": "sunset+7h"}, (12, 0, 0), "ran"),
    ({"after": "sunset+7h"}, (23, 59, 59), "ran"),
    # one end, before: sunrise-10h is 21:00 on the previous day, so today's occurrence is tomorrow's anchor
    ({"before": "sunrise-10h"}, (0, 0, 0), "ran"),
    ({"before": "sunrise-10h"}, (12, 0, 0), "ran"),
    ({"before": "sunrise-10h"}, (20, 59, 59), "ran"),
    ({"before": "sunrise-10h"}, (21, 0, 0), "conditions_false"),
    ({"before": "sunrise-10h"}, (23, 0, 0), "conditions_false"),
    # both ends, same day by nominal order, but the offsets carry the window over midnight
    ({"after": "sunset+7h", "before": "sunset+10h"}, (2, 0, 0), "conditions_false"),
    ({"after": "sunset+7h", "before": "sunset+10h"}, (4, 29, 59), "conditions_false"),
    ({"after": "sunset+7h", "before": "sunset+10h"}, (4, 30, 0), "ran"),
    ({"after": "sunset+7h", "before": "sunset+10h"}, (7, 29, 59), "ran"),
    ({"after": "sunset+7h", "before": "sunset+10h"}, (7, 30, 0), "conditions_false"),
    ({"after": "sunset+7h", "before": "sunset+10h"}, (23, 0, 0), "conditions_false"),
    ({"after": "sunrise-10h", "before": "sunrise"}, (20, 59, 59), "conditions_false"),
    ({"after": "sunrise-10h", "before": "sunrise"}, (21, 0, 0), "ran"),
    ({"after": "sunrise-10h", "before": "sunrise"}, (23, 0, 0), "ran"),
    ({"after": "sunrise-10h", "before": "sunrise"}, (0, 0, 0), "ran"),
    ({"after": "sunrise-10h", "before": "sunrise"}, (6, 59, 59), "ran"),
    ({"after": "sunrise-10h", "before": "sunrise"}, (7, 0, 0), "conditions_false"),
    ({"after": "sunrise-10h", "before": "sunrise"}, (12, 0, 0), "conditions_false"),
    # overnight by nominal order: the earlier sunset+7h/06:00 case does not change
    ({"after": "sunset+7h", "before": "06:00"}, (4, 29, 59), "conditions_false"),
    ({"after": "sunset+7h", "before": "06:00"}, (4, 30, 0), "ran"),
    ({"after": "sunset+7h", "before": "06:00"}, (5, 59, 59), "ran"),
    ({"after": "sunset+7h", "before": "06:00"}, (6, 0, 0), "conditions_false"),
    ({"after": "sunset+7h", "before": "06:00"}, (23, 0, 0), "conditions_false"),
])
def test_windows_with_sun_offsets_that_cross_midnight(window, moment, expected):
    result, _ = condition_outcome(window, at(*moment), world=late_sun_world())
    assert result == expected


class DaysDownWorld(FakeWorld):
    def __init__(self, down):
        super().__init__()
        self.down = down
        self.sunrise_at, self.sunset_at = LATE_SUNSET["sunrise_at"], LATE_SUNSET["sunset_at"]

    def sun_times(self, day):
        if day.day in self.down:
            raise CannotRead(f"no sun data for {day}")
        return super().sun_times(day)


def test_an_unreadable_anchor_only_makes_the_window_unknown_when_it_could_change_the_answer():
    window = {"after": "sunset+7h", "before": "06:00"}
    # tomorrow (day 8) unreadable: its pair starts after `now`, so the answer comes from the readable ones
    result, _ = condition_outcome(window, at(5, 0, 0), world=DaysDownWorld({8}))
    assert result == "ran"
    result, _ = condition_outcome(window, at(7, 0, 0), world=DaysDownWorld({8}))
    assert result == "conditions_false"
    # yesterday (day 6) unreadable: the pair that could contain 05:00 is unknown
    result, engine = condition_outcome(window, at(5, 0, 0), world=DaysDownWorld({6}))
    assert result == "conditions_unknown"
    assert "no sun data" in engine.traces("t")[0].conditions["children"][0]["reason"]
    # one end: the occurrence that lands on today is yesterday's anchor for sunset+7h
    result, _ = condition_outcome({"after": "sunset+7h"}, at(12, 0, 0), world=DaysDownWorld({8}))
    assert result == "ran"
    result, _ = condition_outcome({"after": "sunset+7h"}, at(12, 0, 0), world=DaysDownWorld({6}))
    assert result == "conditions_unknown"
