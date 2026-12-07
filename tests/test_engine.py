"""The engine core against a fake world: no Indigo, no clock, no sleeping."""

import itertools
import json
import os
from datetime import datetime, timedelta

import pytest

from engine import Engine, InvalidSpec, TRACE_LIMIT
from engine_world import CannotRead

EXAMPLES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "examples")
DEV = {"id": 1, "name": "Sensor"}
VAR = {"id": 2, "name": "flag"}


def at(hour=12, minute=0, second=0, day=7):
    return datetime(2026, 12, day, hour, minute, second)


class FakeWorld:
    def __init__(self):
        self.devices = {}
        self.variables = {}
        self.sun_error = None
        self.sunrise_at, self.sunset_at = (7, 0), (16, 0)
        self.executed = []
        self.fail_on = {}
        self.sun_calls = 0

    def read_device_state(self, device_id, state):
        if (device_id, state) not in self.devices:
            raise CannotRead(f"device {device_id} has no readable state {state}")
        return self.devices[(device_id, state)]

    def read_variable(self, variable_id):
        if variable_id not in self.variables:
            raise CannotRead(f"variable {variable_id} does not exist")
        return self.variables[variable_id]

    def sun_times(self, day):
        self.sun_calls += 1
        if self.sun_error:
            raise CannotRead(self.sun_error)
        return (datetime(day.year, day.month, day.day, *self.sunrise_at),
                datetime(day.year, day.month, day.day, *self.sunset_at))

    def execute(self, step):
        label = step.get("log", "step")
        if label in self.fail_on:
            raise RuntimeError(self.fail_on[label])
        self.executed.append(step)
        return f"done {label}"


class ExplodingWorld(FakeWorld):
    def execute(self, step):
        raise AssertionError(f"a step ran: {step!r}")


def spec(when, then=None, if_=None, **extra):
    data = {"id": "t", "name": "T", "when": when, "then": then or [{"log": "hi"}]}
    if if_ is not None:
        data["if"] = if_
    data.update(extra)
    return data


def temp(**cmp):
    return {"device": DEV, "state": "temp", **cmp}


def engine_with(data, now=None, world=None):
    world = world or FakeWorld()
    engine = Engine(world)
    engine.load_automation(data, now or at())
    return engine, world


def outcomes(engine, automation_id="t"):
    return [t.outcome for t in engine.traces(automation_id)]


def feed(engine, values, start=None, step=timedelta(seconds=1)):
    now = start or at()
    for value in values:
        engine.on_device_state(1, "temp", value, now)
        now += step


# ---- loading ----------------------------------------------------------------


def test_invalid_spec_is_refused_and_nothing_is_loaded():
    engine = Engine(FakeWorld())
    with pytest.raises(InvalidSpec) as err:
        engine.load_automation({"id": "t", "name": "T", "when": [{"becoms": 1}], "then": []}, at())
    assert err.value.problems
    assert engine.watched() == (frozenset(), frozenset())
    with pytest.raises(KeyError):
        engine.traces("t")


def test_watched_lists_enabled_automations_only():
    engine = Engine(FakeWorld())
    engine.load_automation(spec([temp(above=1), {"variable": VAR, "becomes": "x"}, {"every": "1m"}]), at())
    engine.load_automation(spec([{"device": {"id": 9, "name": "Off"}, "state": "s", "changes": True}],
                                id="off", enabled=False), at())
    watched = engine.watched()
    assert watched.device_states == {(1, "temp")}
    assert watched.variables == {2}


def test_remove_stops_events_and_unknown_id_raises():
    engine, _ = engine_with(spec([temp(above=5)]))
    engine.remove_automation("t")
    feed(engine, [1, 9])
    with pytest.raises(KeyError):
        engine.traces("t")
    with pytest.raises(KeyError):
        engine.remove_automation("t")


def test_disabled_automation_does_nothing():
    engine, world = engine_with(spec([temp(above=5), {"every": "1m"}], enabled=False))
    feed(engine, [1, 9])
    engine.tick(at(12, 5))
    assert engine.traces("t") == [] and world.executed == []


# ---- when: change detection ----------------------------------------------------


def test_first_value_is_a_baseline_and_never_fires_a_plain_trigger():
    engine, world = engine_with(spec([temp(above=5)]))
    feed(engine, [99])
    assert engine.traces("t") == [] and world.executed == []


def test_crossing_fires_once_staying_above_does_not_refire_and_crossing_again_does():
    engine, _ = engine_with(spec([temp(above=5)]))
    feed(engine, [1, 6])
    assert outcomes(engine) == ["ran"]
    fired_by = engine.traces("t")[0].fired_by
    assert (fired_by["previous"], fired_by["new"], fired_by["when_index"]) == (1, 6, 0)
    feed(engine, [7, 100, 6], start=at(12, 1))
    assert outcomes(engine) == ["ran"]
    feed(engine, [5, 6], start=at(12, 2))  # 5 is not above 5: it stopped holding
    assert outcomes(engine) == ["ran", "ran"]


@pytest.mark.parametrize("cmp, values, fires", [
    ({"below": 5}, [9, 4, 3, 9, 4], 2),
    ({"at_least": 5}, [4, 5, 6, 4, 5], 2),
    ({"at_most": 5}, [6, 5, 4, 6, 5], 2),
    ({"above": 5}, [5, 5.0, 5.0001], 1),
    ({"changes": True}, [1, 1, 2, 2, 3], 2),
    ({"becomes": "on"}, ["off", "on", "on", "off", "on"], 2),
])
def test_each_comparison_fires_on_the_change_only(cmp, values, fires):
    engine, _ = engine_with(spec([temp(**cmp)]))
    feed(engine, values)
    assert len(engine.traces("t")) == fires


def test_becomes_does_not_confuse_bool_and_int():
    engine, _ = engine_with(spec([temp(becomes=True)]))
    feed(engine, [False, 1, 1.0, "True"])
    assert engine.traces("t") == []
    feed(engine, [True], start=at(12, 1))
    assert outcomes(engine) == ["ran"]

    engine, _ = engine_with(spec([temp(becomes=1)]))
    feed(engine, [False, True, 0])
    assert engine.traces("t") == []
    feed(engine, [1], start=at(12, 1))
    assert outcomes(engine) == ["ran"]


def test_device_numeric_comparison_on_non_number_never_fires():
    engine, _ = engine_with(spec([temp(above=5)]))
    feed(engine, [1, "9", True, None])
    assert engine.traces("t") == []


def test_variable_becomes_is_exact_text_and_numeric_comparison_converts_text():
    engine, _ = engine_with(spec([{"variable": VAR, "becomes": "true"}]))
    for value in ("x", "True", "true ", "TRUE", "true"):
        engine.on_variable(2, value, at())
    assert len(engine.traces("t")) == 1

    engine, _ = engine_with(spec([{"variable": VAR, "above": 5}]))
    for value in ("abc", "n/a", "", "nan", "inf", "7", "8", "x", "6.5"):
        engine.on_variable(2, value, at())
    # "7" crosses (prev "" was not a number), "x" stops it, "6.5" crosses again; nothing else matches.
    assert [t.fired_by["new"] for t in engine.traces("t")] == ["7", "6.5"]


def test_variable_changes_fires_on_any_text_difference():
    engine, _ = engine_with(spec([{"variable": VAR, "changes": True}]))
    for value in ("a", "a", "A", "A", "b"):
        engine.on_variable(2, value, at())
    assert len(engine.traces("t")) == 2


# ---- when: for ---------------------------------------------------------------------


def test_for_cancelled_when_comparison_stops_one_second_before():
    engine, _ = engine_with(spec([temp(above=5, **{"for": "10m"})]))
    feed(engine, [1], start=at(12, 0, 0))
    engine.on_device_state(1, "temp", 9, at(12, 0, 0))  # starts the timer
    engine.on_device_state(1, "temp", 2, at(12, 9, 59))  # stops holding 1s before 10m
    engine.tick(at(12, 10, 0))
    engine.tick(at(12, 30, 0))
    assert engine.traces("t") == []


def test_for_fires_at_d_exactly_and_once_while_it_keeps_holding():
    engine, _ = engine_with(spec([temp(above=5, **{"for": "10m"})]))
    engine.on_device_state(1, "temp", 1, at(12, 0, 0))
    engine.on_device_state(1, "temp", 9, at(12, 1, 0))
    engine.tick(at(12, 10, 59))
    assert engine.traces("t") == []
    engine.tick(at(12, 11, 0))
    assert outcomes(engine) == ["ran"]
    engine.on_device_state(1, "temp", 12, at(12, 12, 0))
    engine.tick(at(13, 0, 0))
    assert outcomes(engine) == ["ran"]
    # it must stop holding and hold for D again before another firing
    engine.on_device_state(1, "temp", 1, at(13, 1, 0))
    engine.on_device_state(1, "temp", 9, at(13, 2, 0))
    engine.tick(at(13, 12, 0))
    assert outcomes(engine) == ["ran", "ran"]


def test_for_timer_is_not_restarted_by_values_that_keep_holding():
    engine, _ = engine_with(spec([temp(above=5, **{"for": "10m"})]))
    engine.on_device_state(1, "temp", 1, at(12, 0, 0))
    engine.on_device_state(1, "temp", 9, at(12, 1, 0))
    engine.on_device_state(1, "temp", 10, at(12, 8, 0))
    engine.tick(at(12, 11, 0))
    assert outcomes(engine) == ["ran"]


def test_for_is_detected_on_an_event_that_arrives_after_d():
    engine, _ = engine_with(spec([temp(above=5, **{"for": "10m"})]))
    engine.on_device_state(1, "temp", 9, at(12, 0, 0))
    engine.on_device_state(1, "temp", 1, at(12, 20, 0))  # held for 20 minutes before dropping
    assert outcomes(engine) == ["ran"]
    assert engine.traces("t")[0].fired_by["value"] == 9


def test_for_baseline_that_already_holds_starts_the_timer():
    engine, _ = engine_with(spec([temp(above=-12, **{"for": "30m"})]))
    engine.on_device_state(1, "temp", -5, at(12, 0, 0))
    engine.tick(at(12, 29, 59))
    assert engine.traces("t") == []
    engine.tick(at(12, 30, 0))
    assert outcomes(engine) == ["ran"]


def test_for_baseline_that_does_not_hold_does_not_start_a_timer():
    engine, _ = engine_with(spec([temp(above=5, **{"for": "10m"})]))
    engine.on_device_state(1, "temp", 1, at(12, 0, 0))
    engine.tick(at(18, 0, 0))
    assert engine.traces("t") == []


def test_changes_with_for_fires_after_no_further_change():
    engine, _ = engine_with(spec([{"variable": VAR, "changes": True, "for": "5m"}]))
    engine.on_variable(2, "a", at(12, 0, 0))  # baseline: nothing to wait for
    engine.tick(at(12, 30, 0))
    assert engine.traces("t") == []
    engine.on_variable(2, "b", at(12, 31, 0))
    engine.on_variable(2, "c", at(12, 35, 0))  # restarts the wait
    engine.tick(at(12, 39, 59))
    assert engine.traces("t") == []
    engine.tick(at(12, 40, 0))
    assert outcomes(engine) == ["ran"]
    engine.tick(at(13, 0, 0))
    assert outcomes(engine) == ["ran"]


# ---- when: time and interval ------------------------------------------------------------


def test_time_trigger_fires_once_per_day():
    engine, world = engine_with(spec([{"time": "15:00"}]), now=at(12))
    engine.tick(at(14, 59, 59))
    assert engine.traces("t") == []
    engine.tick(at(15, 0, 0))
    engine.tick(at(15, 0, 1))
    engine.tick(at(23, 0, 0))
    assert outcomes(engine) == ["ran"]
    engine.tick(at(15, 0, 0, day=8))
    assert outcomes(engine) == ["ran", "ran"]
    assert engine.traces("t")[0].fired_by["kind"] == "time"


def test_time_that_passed_before_the_load_is_not_fired_late():
    engine, _ = engine_with(spec([{"time": "15:00"}]), now=at(17))
    engine.tick(at(17, 0, 1))
    engine.tick(at(23, 0, 0))
    assert engine.traces("t") == []
    engine.tick(at(15, 0, 0, day=8))
    assert outcomes(engine) == ["ran"]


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


def test_interval_fires_every_d_from_the_load_and_once_for_a_late_tick():
    engine, _ = engine_with(spec([{"every": "10m"}]), now=at(12, 0, 0))
    engine.tick(at(12, 9, 59))
    assert engine.traces("t") == []
    engine.tick(at(12, 10, 0))
    assert len(engine.traces("t")) == 1
    engine.tick(at(12, 19, 59))
    assert len(engine.traces("t")) == 1
    engine.tick(at(12, 55, 0))  # four periods late: one firing, then back on the 10 minute grid
    assert len(engine.traces("t")) == 2
    engine.tick(at(12, 59, 59))
    assert len(engine.traces("t")) == 2
    engine.tick(at(13, 0, 0))
    assert len(engine.traces("t")) == 3


# ---- conditions ---------------------------------------------------------------------------

STATE_TO_VALUE = {"true": "a", "false": "b"}  # "unknown" means the variable cannot be read
ALL_TABLE = {("true", "true"): "true", ("true", "false"): "false", ("true", "unknown"): "unknown",
             ("false", "true"): "false", ("false", "false"): "false", ("false", "unknown"): "false",
             ("unknown", "true"): "unknown", ("unknown", "false"): "false", ("unknown", "unknown"): "unknown"}
ANY_TABLE = {("true", "true"): "true", ("true", "false"): "true", ("true", "unknown"): "true",
             ("false", "true"): "true", ("false", "false"): "false", ("false", "unknown"): "unknown",
             ("unknown", "true"): "true", ("unknown", "false"): "unknown", ("unknown", "unknown"): "unknown"}
NOT_TABLE = {"true": "false", "false": "true", "unknown": "unknown"}
OUTCOME = {"true": "ran", "false": "conditions_false", "unknown": "conditions_unknown"}


def leaf(n):
    return {"variable": {"id": n, "name": f"v{n}"}, "equals": "a"}


def run_condition(condition, states, world=None):
    world = world or FakeWorld()
    for n, state in states.items():
        if state in STATE_TO_VALUE:
            world.variables[n] = STATE_TO_VALUE[state]
    engine, _ = engine_with(spec([{"every": "1m"}], if_=condition), world=world)
    engine.tick(at(12, 1))
    return engine.traces("t")[0], world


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
    engine, _ = engine_with(spec([{"every": "1m"}], if_=[temp(above=5)]), world=ExplodingWorld())
    engine.tick(at(12, 1))
    trace = engine.traces("t")[0]
    assert trace.outcome == "conditions_unknown"
    node = trace.conditions["children"][0]
    assert node["verdict"] == "unknown"
    assert "device 1 has no readable state temp" in node["reason"]
    assert all(step["status"] == "not run" for step in trace.steps)


def test_unreadable_variable_is_unknown_and_world_that_raises_something_else_is_too():
    class Broken(ExplodingWorld):
        def read_variable(self, variable_id):
            raise OSError("socket closed")

    engine, _ = engine_with(spec([{"every": "1m"}], if_=[leaf(1)]), world=Broken())
    engine.tick(at(12, 1))
    trace = engine.traces("t")[0]
    assert trace.outcome == "conditions_unknown"
    assert "socket closed" in trace.conditions["children"][0]["reason"]


def test_numeric_comparison_on_non_numeric_value_is_unknown():
    world = ExplodingWorld()
    world.devices[(1, "temp")] = "hot"
    engine, _ = engine_with(spec([{"every": "1m"}], if_=[temp(above=5)]), world=world)
    engine.tick(at(12, 1))
    assert outcomes(engine) == ["conditions_unknown"]
    assert "'hot' is not a number" in engine.traces("t")[0].conditions["children"][0]["reason"]

    world = ExplodingWorld()
    world.variables[2] = "n/a"
    engine, _ = engine_with(spec([{"every": "1m"}], if_=[{"variable": VAR, "at_most": 5}]), world=world)
    engine.tick(at(12, 1))
    assert outcomes(engine) == ["conditions_unknown"]


def test_device_and_variable_comparisons_give_true_and_false():
    world = FakeWorld()
    world.devices[(1, "temp")] = 5
    world.devices[(1, "on")] = True
    world.variables[2] = "7"
    cases = [
        (temp(equals=5), "ran"), (temp(equals=True), "conditions_false"),
        ({"device": DEV, "state": "on", "equals": True}, "ran"),
        ({"device": DEV, "state": "on", "equals": 1}, "conditions_false"),
        (temp(at_least=5), "ran"), (temp(above=5), "conditions_false"),
        (temp(at_most=5), "ran"), (temp(below=5), "conditions_false"),
        ({"variable": VAR, "above": 6}, "ran"), ({"variable": VAR, "equals": "7.0"}, "conditions_false"),
    ]
    for condition, expected in cases:
        engine, _ = engine_with(spec([{"every": "1m"}], if_=[condition]), world=world)
        engine.tick(at(12, 1))
        assert outcomes(engine) == [expected], condition


@pytest.mark.parametrize("hour, minute, expected", [(23, 30, "ran"), (2, 0, "ran"), (12, 0, "conditions_false")])
def test_window_wrapping_past_midnight(hour, minute, expected):
    engine, _ = engine_with(spec([{"variable": VAR, "becomes": "go"}], if_=[{"after": "22:00", "before": "06:00"}]))
    engine.on_variable(2, "x", at(hour, minute))
    engine.on_variable(2, "go", at(hour, minute))
    assert outcomes(engine) == [expected]


@pytest.mark.parametrize("window, hour, expected", [
    ({"after": "09:00"}, 8, "conditions_false"), ({"after": "09:00"}, 9, "ran"),
    ({"before": "09:00"}, 8, "ran"), ({"before": "09:00"}, 9, "conditions_false"),
    ({"after": "09:00", "before": "17:00"}, 12, "ran"), ({"after": "09:00", "before": "17:00"}, 20, "conditions_false"),
])
def test_window_with_one_or_both_ends(window, hour, expected):
    engine, _ = engine_with(spec([{"every": "1m"}], if_=[window]), now=at(hour, 0, 0))
    engine.tick(at(hour, 1, 0))
    assert outcomes(engine) == [expected]


def test_sun_conditions_and_sun_relative_windows():
    for want, hour, expected in (("up", 12, "ran"), ("down", 12, "conditions_false"),
                                 ("up", 20, "conditions_false"), ("down", 20, "ran")):
        engine, _ = engine_with(spec([{"every": "1m"}], if_=[{"sun": want}]), now=at(hour))
        engine.tick(at(hour, 1))
        assert outcomes(engine) == [expected]
    engine, _ = engine_with(spec([{"every": "1m"}], if_=[{"after": "sunset-20m"}]), now=at(15, 50))
    engine.tick(at(15, 51))
    assert outcomes(engine) == ["ran"]


def test_unreadable_sun_makes_sun_and_sun_window_conditions_unknown():
    for condition in ({"sun": "up"}, {"after": "sunset"}, {"before": "10:00", "after": "sunrise"}):
        world = ExplodingWorld()
        world.sun_error = "no sun data"
        engine, _ = engine_with(spec([{"every": "1m"}], if_=[condition]), world=world)
        engine.tick(at(12, 1))
        assert outcomes(engine) == ["conditions_unknown"], condition
        assert "no sun data" in engine.traces("t")[0].conditions["children"][0]["reason"]


def test_trace_keeps_a_verdict_for_every_item_even_after_a_false_one():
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


# ---- steps ----------------------------------------------------------------------------------


def test_failing_step_stops_the_run_marks_the_rest_not_run_and_keeps_the_error():
    world = FakeWorld()
    world.fail_on = {"b": "relay did not answer"}
    then = [{"log": "a"}, {"log": "b"}, {"log": "c"}]
    engine, _ = engine_with(spec([{"every": "1m"}], then), world=world)
    engine.tick(at(12, 1))
    trace = engine.traces("t")[0]
    assert trace.outcome == "failed"
    assert [s["status"] for s in trace.steps] == ["ok", "failed", "not run"]
    assert trace.steps[0]["result"] == "done a"
    assert "relay did not answer" in trace.steps[1]["error"] and "RuntimeError" in trace.steps[1]["error"]
    assert [s["log"] for s in world.executed] == ["a"]


def test_steps_run_in_order_and_record_results():
    then = [{"log": "a"}, {"log": "b"}]
    engine, world = engine_with(spec([{"every": "1m"}], then))
    engine.tick(at(12, 1))
    trace = engine.traces("t")[0]
    assert trace.outcome == "ran"
    assert [s["result"] for s in trace.steps] == ["done a", "done b"]
    assert [s["log"] for s in world.executed] == ["a", "b"]


def delayed(mode):
    then = [{"log": "a"}, {"delay": "10m"}, {"log": "b"}]
    engine, world = engine_with(spec([{"variable": VAR, "becomes": "go"}], then, mode=mode))
    engine.on_variable(2, "x", at(12, 0, 0))
    return engine, world


def logs(world):
    return [s["log"] for s in world.executed]


def test_delay_suspends_the_run_until_tick_sees_the_time():
    engine, world = delayed("skip")
    engine.on_variable(2, "go", at(12, 0, 0))
    assert logs(world) == ["a"] and engine.traces("t") == []
    engine.tick(at(12, 9, 59))
    assert logs(world) == ["a"]
    engine.tick(at(12, 10, 0))
    assert logs(world) == ["a", "b"]
    trace = engine.traces("t")[0]
    assert trace.outcome == "ran"
    assert trace.steps[1]["result"] == "waited 10m"


def test_mode_skip_records_skipped_busy_and_does_nothing():
    engine, world = delayed("skip")
    engine.on_variable(2, "go", at(12, 0, 0))
    engine.on_variable(2, "x", at(12, 1, 0))
    engine.on_variable(2, "go", at(12, 2, 0))
    assert outcomes(engine) == ["skipped_busy"] and logs(world) == ["a"]
    engine.tick(at(12, 10, 0))
    assert outcomes(engine) == ["skipped_busy", "ran"] and logs(world) == ["a", "b"]


def test_mode_restart_abandons_the_current_run_and_starts_a_new_one():
    engine, world = delayed("restart")
    engine.on_variable(2, "go", at(12, 0, 0))
    engine.on_variable(2, "x", at(12, 1, 0))
    engine.on_variable(2, "go", at(12, 2, 0))
    old = engine.traces("t")[0]
    assert old.outcome == "abandoned"
    assert [s["status"] for s in old.steps] == ["ok", "not run", "not run"]
    assert logs(world) == ["a", "a"]
    engine.tick(at(12, 10, 0))  # the old run's wake-up time: the new run is still waiting
    assert logs(world) == ["a", "a"]
    engine.tick(at(12, 12, 0))
    assert logs(world) == ["a", "a", "b"] and outcomes(engine) == ["abandoned", "ran"]


def test_mode_restart_does_not_abandon_when_the_new_firing_conditions_are_false():
    then = [{"log": "a"}, {"delay": "10m"}, {"log": "b"}]
    world = FakeWorld()
    world.variables[3] = "a"
    engine, _ = engine_with(spec([{"variable": VAR, "becomes": "go"}], then, if_=[leaf(3)], mode="restart"),
                            world=world)
    engine.on_variable(2, "x", at(12, 0, 0))
    engine.on_variable(2, "go", at(12, 0, 0))
    world.variables[3] = "b"
    engine.on_variable(2, "x", at(12, 1, 0))
    engine.on_variable(2, "go", at(12, 2, 0))
    assert outcomes(engine) == ["conditions_false"]
    engine.tick(at(12, 10, 0))
    assert outcomes(engine) == ["conditions_false", "ran"]


def test_mode_queue_starts_the_new_run_after_the_current_one_finishes():
    engine, world = delayed("queue")
    engine.on_variable(2, "go", at(12, 0, 0))
    engine.on_variable(2, "x", at(12, 1, 0))
    engine.on_variable(2, "go", at(12, 2, 0))
    assert logs(world) == ["a"] and engine.traces("t") == []
    engine.tick(at(12, 10, 0))  # first run ends, the queued one starts and waits
    assert logs(world) == ["a", "b", "a"] and outcomes(engine) == ["ran"]
    engine.tick(at(12, 19, 59))
    assert logs(world) == ["a", "b", "a"]
    engine.tick(at(12, 20, 0))
    assert logs(world) == ["a", "b", "a", "b"] and outcomes(engine) == ["ran", "ran"]


def test_replacing_an_automation_abandons_its_run_and_removing_drops_it():
    engine, world = delayed("queue")
    engine.on_variable(2, "go", at(12, 0, 0))
    engine.load_automation(spec([{"every": "1h"}], id="t"), at(12, 1, 0))
    assert outcomes(engine) == ["abandoned"]
    engine.tick(at(12, 10, 0))
    assert logs(world) == ["a"]


# ---- replacing one automation leaves the others alone -----------------------------------------


def test_replacing_one_automation_keeps_another_pending_for_timer_and_baseline():
    engine = Engine(FakeWorld())
    engine.load_automation(spec([temp(above=5, **{"for": "10m"})], id="slow"), at(12, 0, 0))
    engine.load_automation(spec([{"device": DEV, "state": "hum", "above": 50}], id="edge"), at(12, 0, 0))
    engine.load_automation(spec([{"every": "1h"}], id="other"), at(12, 0, 0))
    engine.on_device_state(1, "temp", 9, at(12, 0, 0))  # starts slow's timer
    engine.on_device_state(1, "hum", 40, at(12, 0, 0))  # edge's baseline
    engine.load_automation(spec([{"every": "2h"}], id="other", name="New"), at(12, 5, 0))
    engine.on_device_state(1, "hum", 60, at(12, 6, 0))  # crosses: must fire, not be a new baseline
    assert outcomes(engine, "edge") == ["ran"]
    engine.tick(at(12, 10, 0))
    assert outcomes(engine, "slow") == ["ran"]
    assert engine.traces("other") == []


def test_replacing_an_automation_resets_its_own_baseline_and_keeps_its_traces():
    engine, _ = engine_with(spec([temp(above=5)]))
    feed(engine, [1, 9])
    engine.load_automation(spec([temp(above=5)], name="Changed"), at(12, 1))
    feed(engine, [9], start=at(12, 2))  # a baseline again, so no firing
    assert outcomes(engine) == ["ran"]


# ---- traces ------------------------------------------------------------------------------------


def test_trace_ring_keeps_the_last_fifty():
    engine, _ = engine_with(spec([{"every": "1m"}]), now=at(0, 0, 0))
    for minute in range(1, 61):
        engine.tick(at(0, 0, 0) + timedelta(minutes=minute))
    traces = engine.traces("t")
    assert TRACE_LIMIT == 50 and len(traces) == 50
    assert traces[0].when == at(0, 11, 0) and traces[-1].when == at(1, 0, 0)


def test_trace_dict_is_json_serialisable_for_every_outcome():
    world = FakeWorld()
    world.fail_on = {"bad": "boom"}
    world.devices[(1, "temp")] = {1, 2}  # not a JSON type
    engine = Engine(world)
    engine.load_automation(spec([{"every": "1m"}], [{"log": "bad"}], id="fail"), at())
    engine.load_automation(spec([{"every": "1m"}], if_=[temp(above=1)], id="odd"), at())
    engine.load_automation(spec([{"every": "1m"}], if_=[temp(equals=3)], id="false"), at())
    engine.load_automation(spec([{"every": "1m"}], if_=[leaf(9)], id="unk"), at())
    engine.load_automation(spec([{"time": "sunset"}], id="sun"), at(6))
    engine.on_device_state(1, "x", float("nan"), at())
    world.sun_error = "down"
    engine.tick(at(12, 1))
    engine.tick(at(12, 2))
    seen = set()
    for automation_id in ("fail", "odd", "false", "unk", "sun"):
        for trace in engine.traces(automation_id):
            seen.add(trace.outcome)
            assert json.loads(json.dumps(trace.to_dict()))["outcome"] == trace.outcome
    assert seen == {"failed", "conditions_unknown", "conditions_false", "trigger_unknown"}


# ---- the coffee examples end to end --------------------------------------------------------------


def load_example(name):
    with open(os.path.join(EXAMPLES, name), encoding="utf-8") as handle:
        return json.load(handle)


def test_coffee_tank_low_fires_its_notify_when_usage_crosses_70_and_not_again_at_75():
    example = load_example("coffee-tank-low.json")
    engine, world = engine_with(example)
    for value in (65, 72, 75):
        engine.on_device_state(542294765, "tankPercentUsed", value, at())
    assert outcomes(engine, "coffee-tank-low") == ["ran"]
    assert world.executed == example["then"]
    fired_by = engine.traces("coffee-tank-low")[0].fired_by
    assert (fired_by["previous"], fired_by["new"]) == (65, 72)


def test_coffee_tank_refilled_fires_when_pump_seconds_go_from_120_to_0():
    example = load_example("coffee-tank-refilled.json")
    engine, world = engine_with(example)
    engine.on_device_state(542294765, "pumpSecondsSinceRefill", 120, at())
    assert engine.traces("coffee-tank-refilled") == []
    engine.on_device_state(542294765, "pumpSecondsSinceRefill", 0, at(12, 1))
    assert outcomes(engine, "coffee-tank-refilled") == ["ran"]
    assert world.executed == example["then"]
    engine.on_device_state(542294765, "pumpSecondsSinceRefill", 0, at(12, 2))
    assert outcomes(engine, "coffee-tank-refilled") == ["ran"]


def test_all_examples_load_and_report_what_they_watch():
    for name in sorted(os.listdir(EXAMPLES)):
        if name.endswith(".json"):
            engine, _ = engine_with(load_example(name))
            engine.watched()
