"""A rule switched off (its Indigo device is off) does nothing, and switching it on starts it afresh."""

from datetime import timedelta

import pytest

from engine import Engine, InvalidSpec
from engine_fakes import DEV, FakeWorld, at, engine_with, logs, outcomes, spec, temp


def device_spec(**extra):
    return spec([temp(above=25)], [{"log": "hot"}], **extra)


def world_with(value):
    world = FakeWorld()
    world.devices[(1, "temp")] = value
    return world


def test_a_rule_switched_off_ignores_changes_and_a_rule_switched_on_runs():
    engine, world = engine_with(device_spec(), world=world_with(20), now=at(12))
    engine.set_switch("t", False, at(12, 1))
    engine.on_device_state(1, "temp", 30, at(12, 2))
    assert outcomes(engine) == [] and world.executed == []
    engine.set_switch("t", True, at(12, 3))
    world.devices[(1, "temp")] = 20
    engine.on_device_state(1, "temp", 20, at(12, 4))
    engine.on_device_state(1, "temp", 30, at(12, 5))
    assert outcomes(engine) == ["ran"] and logs(world) == ["hot"]


def test_switching_on_does_not_fire_from_a_change_made_while_it_was_off():
    engine, world = engine_with(device_spec(), world=world_with(20), now=at(12))
    engine.set_switch("t", False, at(12, 1))
    world.devices[(1, "temp")] = 30  # crossed while off
    engine.on_device_state(1, "temp", 30, at(12, 2))
    engine.set_switch("t", True, at(12, 3))  # re-reads the baseline: 30 is the first value seen, not a crossing
    assert outcomes(engine) == []
    engine.on_device_state(1, "temp", 31, at(12, 4))
    assert outcomes(engine) == []  # still above: no new crossing


def test_a_time_that_passed_while_switched_off_does_not_fire_late():
    engine, world = engine_with(spec([{"time": "15:00"}]), now=at(12))
    engine.set_switch("t", False, at(13))
    engine.tick(at(15, 0, 0))
    engine.set_switch("t", True, at(15, 5))  # inside what would have been the 15 minute grace
    engine.tick(at(15, 6))
    engine.tick(at(15, 10))
    assert outcomes(engine) == [] and world.executed == []
    engine.tick(at(15, 0, 0, day=8))  # tomorrow's 15:00 is unaffected
    assert outcomes(engine) == ["ran"]


def test_an_interval_starts_counting_again_when_switched_on():
    engine, world = engine_with(spec([{"every": "10m"}]), now=at(12))
    engine.set_switch("t", False, at(12, 5))
    engine.tick(at(12, 10))
    engine.set_switch("t", True, at(12, 12))
    engine.tick(at(12, 21))
    assert outcomes(engine) == []
    engine.tick(at(12, 22))
    assert outcomes(engine) == ["ran"]


def test_a_hold_in_progress_is_dropped_when_switched_off():
    engine, world = engine_with(spec([temp(above=25, **{"for": "5m"})]), world=world_with(20), now=at(12))
    engine.on_device_state(1, "temp", 30, at(12, 1))
    world.devices[(1, "temp")] = 30
    engine.set_switch("t", False, at(12, 2))
    engine.tick(at(12, 7))
    assert outcomes(engine) == []


def test_switching_off_abandons_a_run_in_progress_and_the_queue():
    data = spec([{"every": "1m"}], [{"log": "a"}, {"delay": "10m"}, {"log": "b"}], mode="queue")
    engine, world = engine_with(data, now=at(12))
    engine.tick(at(12, 1))
    engine.tick(at(12, 2))
    assert outcomes(engine) == ["running", "queued"]
    engine.set_switch("t", False, at(12, 3))
    assert outcomes(engine) == ["abandoned", "abandoned"]
    engine.tick(at(12, 20))
    assert logs(world) == ["a"]


def test_a_switched_off_rule_is_not_watched_and_a_switched_on_one_is():
    engine, _ = engine_with(device_spec(), world=world_with(20), now=at(12))
    assert engine.watched().device_states == {(1, "temp")}
    engine.set_switch("t", False, at(12, 1))
    assert engine.watched().device_states == frozenset()
    engine.set_switch("t", True, at(12, 2))
    assert engine.watched().device_states == {(1, "temp")}


def test_the_switch_a_loaded_rule_starts_with_comes_from_the_adapter_and_survives_a_reload():
    state = {"t": False}
    engine = Engine(world_with(20), switch_of=lambda auto_id: state[auto_id])
    engine.load_automation(device_spec(), at(12))
    assert engine.summary("t")["switched"] is False and engine.watched().device_states == frozenset()
    engine.on_device_state(1, "temp", 30, at(12, 1))
    assert outcomes(engine) == []
    state["t"] = True
    engine.load_automation(device_spec(), at(12, 2))  # a reload asks again
    assert engine.summary("t")["switched"] is True


def test_enabled_true_in_the_spec_changes_nothing_and_false_is_refused_at_load():
    """`enabled: true` is accepted and runs on the device switch alone; `false` never reaches a running rule."""
    engine, world = engine_with(device_spec(enabled=True), world=world_with(20), now=at(12))
    engine.on_device_state(1, "temp", 30, at(12, 2))
    assert outcomes(engine) == ["ran"] and engine.watched().device_states == {(1, "temp")}
    with pytest.raises(InvalidSpec):
        Engine(world_with(20)).load_automation(device_spec(enabled=False), at(12))


def test_switching_on_clears_a_runaway_stop_like_a_reload_does():
    engine, world = engine_with(spec([{"every": "1s"}], [{"log": "x"}]), now=at(12))
    for second in range(1, 40):
        engine.tick(at(12, 0, second))
    assert engine.summary("t")["tripped"] is True
    engine.set_switch("t", False, at(12, 1))
    engine.set_switch("t", True, at(12, 2))
    assert engine.summary("t")["tripped"] is False


def test_switching_an_unknown_rule_raises_and_the_same_switch_is_a_no_op():
    engine, _ = engine_with(device_spec(), world=world_with(20), now=at(12))
    try:
        engine.set_switch("nope", True, at(12))
    except KeyError:
        pass
    else:
        raise AssertionError("an unknown rule must raise")
    before = engine.watched()
    engine.set_switch("t", True, at(12, 1))
    assert engine.watched() == before and outcomes(engine) == []


def test_runs_are_counted_in_the_summary_beyond_the_trace_ring():
    engine, world = engine_with(spec([{"every": "1m"}]), now=at(12))
    now = at(12)
    for _ in range(70):
        now += timedelta(minutes=1)
        engine.tick(now)
    assert engine.summary("t")["runs"] == 70 and len(engine.traces("t")) == 50


def test_a_rule_loaded_switched_off_reads_no_baseline_and_is_seeded_when_switched_on():
    reads = []

    class Counting(FakeWorld):
        def read_device_state(self, device_id, state):
            reads.append((device_id, state))
            return super().read_device_state(device_id, state)

    state = {"t": False}
    engine = Engine(Counting(temp=20), switch_of=lambda auto_id: state[auto_id])
    engine.load_automation(device_spec(), at(12))
    assert reads == []
    engine.set_switch("t", True, at(12, 1))
    assert reads == [(1, "temp")]
