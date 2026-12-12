"""Runs and steps: delays, modes, visibility, queue, isolation, re-entry, threads and trace data."""

import json
import threading
from datetime import timedelta

import pytest

import engine as engine_module
from engine import Engine, TRACE_LIMIT
from engine_fakes import (DEV, VAR, FakeWorld, ExplodingWorld, at, engine_with, leaf, load_example, logs, outcomes,
                          ran_values, self_toggling, spec, temp)
from engine_trace import OUTCOMES


def delayed(mode, then=None, if_=None, world=None):
    """An automation that fires when variable 2 changes (to anything), with a 10 minute delay in the middle."""
    then = then or [{"log": "a"}, {"delay": "10m"}, {"log": "b"}]
    world = world or FakeWorld(var="x")
    return engine_with(spec([{"variable": VAR, "changes": True}], then, if_=if_, mode=mode), world=world)


def fire(engine, label, now):
    engine.on_variable(2, label, now)


def steps_of(engine, index=0):
    return engine.traces("t")[index].steps


# ---- steps --------------------------------------------------------------------------------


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
    assert [s["at"] for s in trace.steps] == [at(12, 1).isoformat(), at(12, 1).isoformat(), None]


def test_steps_run_in_order_record_results_and_when_they_ran():
    then = [{"log": "a"}, {"log": "b"}]
    engine, world = engine_with(spec([{"every": "1m"}], then))
    engine.tick(at(12, 1))
    trace = engine.traces("t")[0]
    assert trace.outcome == "ran"
    assert [s["result"] for s in trace.steps] == ["done a", "done b"]
    assert [s["at"] for s in trace.steps] == [at(12, 1).isoformat()] * 2
    assert logs(world) == ["a", "b"]


def test_every_delay_in_a_run_waits_not_only_the_first():
    then = [{"log": "a"}, {"delay": "10m"}, {"log": "b"}, {"delay": "10m"}, {"log": "c"}]
    engine, world = delayed("skip", then)
    fire(engine, "go", at(12, 0, 0))
    assert logs(world) == ["a"]
    engine.tick(at(12, 9, 59))
    assert logs(world) == ["a"]
    engine.tick(at(12, 10, 0))
    assert logs(world) == ["a", "b"]
    engine.tick(at(12, 10, 1))
    engine.tick(at(12, 19, 59))
    assert logs(world) == ["a", "b"]
    engine.tick(at(12, 20, 0))
    assert logs(world) == ["a", "b", "c"] and outcomes(engine) == ["ran"]
    stamps = [at(12, 0), at(12, 10), at(12, 10), at(12, 20), at(12, 20)]
    assert [s["at"] for s in steps_of(engine)] == [stamp.isoformat() for stamp in stamps]


def test_a_late_resume_is_visible_in_the_delay_result_and_the_next_wait_counts_from_it():
    then = [{"log": "a"}, {"delay": "10m"}, {"log": "b"}, {"delay": "10m"}, {"log": "c"}]
    engine, world = delayed("skip", then)
    fire(engine, "go", at(12, 0, 0))
    engine.tick(at(12, 15, 0))  # five minutes late
    first = steps_of(engine)[1]
    assert first["status"] == "ok" and first["at"] == at(12, 15).isoformat()
    assert "waited 10m" in first["result"] and at(12, 15).isoformat() in first["result"]
    engine.tick(at(12, 24, 59))
    assert logs(world) == ["a", "b"]
    engine.tick(at(12, 25, 0))
    assert logs(world) == ["a", "b", "c"]


def test_a_run_is_in_the_ring_from_the_start_as_running_and_is_updated_in_place():
    engine, world = delayed("skip")
    fire(engine, "go", at(12, 0, 0))
    first = engine.traces("t")[0]
    assert first.outcome == "running" and first.to_dict()["outcome"] == "running"
    assert [s["status"] for s in first.steps] == ["ok", "not run", "not run"]
    engine.tick(at(12, 10, 0))
    assert engine.traces("t")[0] is first and first.outcome == "ran"
    assert [s["status"] for s in first.steps] == ["ok", "ok", "ok"]
    assert len(engine.traces("t")) == 1


def test_mode_skip_records_skipped_busy_and_does_nothing():
    engine, world = delayed("skip")
    fire(engine, "go", at(12, 0, 0))
    fire(engine, "x", at(12, 1, 0))
    assert outcomes(engine) == ["running", "skipped_busy"] and logs(world) == ["a"]
    assert "in progress" in engine.traces("t")[1].detail
    engine.tick(at(12, 10, 0))
    assert outcomes(engine) == ["ran", "skipped_busy"] and logs(world) == ["a", "b"]


def test_mode_restart_abandons_the_current_run_and_starts_a_new_one():
    engine, world = delayed("restart")
    fire(engine, "go", at(12, 0, 0))
    fire(engine, "x", at(12, 2, 0))
    old = engine.traces("t")[0]
    assert old.outcome == "abandoned" and "restarted" in old.detail
    assert [s["status"] for s in old.steps] == ["ok", "not run", "not run"]
    assert outcomes(engine) == ["abandoned", "running"] and logs(world) == ["a", "a"]
    engine.tick(at(12, 10, 0))  # the old run's wake-up time: the new run is still waiting
    assert logs(world) == ["a", "a"]
    engine.tick(at(12, 12, 0))
    assert logs(world) == ["a", "a", "b"] and outcomes(engine) == ["abandoned", "ran"]


def test_mode_restart_does_not_abandon_when_the_new_firing_conditions_are_false():
    world = FakeWorld(var="x")
    world.variables[3] = "a"
    engine, _ = delayed("restart", if_=[leaf(3)], world=world)
    fire(engine, "go", at(12, 0, 0))
    world.variables[3] = "b"
    fire(engine, "x", at(12, 2, 0))
    assert outcomes(engine) == ["running", "conditions_false"]
    engine.tick(at(12, 10, 0))
    assert outcomes(engine) == ["ran", "conditions_false"]


def test_conditions_are_evaluated_at_firing_time_in_skip_mode():
    world = FakeWorld(var="x")
    world.variables[3] = "a"
    engine, _ = delayed("skip", if_=[leaf(3)], world=world)
    fire(engine, "g1", at(12, 0, 0))
    world.variables[3] = "b"
    fire(engine, "g2", at(12, 1, 0))  # busy, but its conditions are false: that is what is recorded
    world.variables[3] = "a"
    fire(engine, "g3", at(12, 2, 0))
    assert outcomes(engine) == ["running", "conditions_false", "skipped_busy"]


def test_conditions_are_evaluated_at_firing_time_in_queue_mode_and_a_queued_run_is_not_re_checked():
    world = FakeWorld(var="x")
    world.variables[3] = "a"
    engine, _ = delayed("queue", if_=[leaf(3)], world=world)
    fire(engine, "g1", at(12, 0, 0))
    fire(engine, "g2", at(12, 1, 0))  # true: queued
    world.variables[3] = "b"
    fire(engine, "g3", at(12, 2, 0))  # false: not queued
    assert outcomes(engine) == ["running", "queued", "conditions_false"]
    engine.tick(at(12, 10, 0))  # the queued run starts although the condition is false now
    assert outcomes(engine) == ["ran", "running", "conditions_false"]
    engine.tick(at(12, 20, 0))
    assert outcomes(engine) == ["ran", "ran", "conditions_false"] and logs(world) == ["a", "b", "a", "b"]


def test_mode_queue_runs_in_first_in_first_out_order():
    engine, world = delayed("queue")
    for n, label in enumerate(("g1", "g2", "g3")):
        fire(engine, label, at(12, n, 0))
    assert outcomes(engine) == ["running", "queued", "queued"] and logs(world) == ["a"]
    engine.tick(at(12, 10, 0))
    assert outcomes(engine) == ["ran", "running", "queued"] and logs(world) == ["a", "b", "a"]
    engine.tick(at(12, 20, 0))
    assert outcomes(engine) == ["ran", "ran", "running"]
    engine.tick(at(12, 30, 0))
    assert outcomes(engine) == ["ran", "ran", "ran"]
    assert [t.fired_by["new"] for t in engine.traces("t")] == ["g1", "g2", "g3"]
    assert [t.steps[2]["at"] for t in engine.traces("t")] == [at(12, 10).isoformat(), at(12, 20).isoformat(),
                                                              at(12, 30).isoformat()]
    assert logs(world) == ["a", "b"] * 3


def test_queue_holds_at_most_ten_runs_and_the_next_firing_is_skipped_busy():
    engine, world = delayed("queue")
    for n in range(12):
        fire(engine, f"g{n}", at(12, 0, n))
    assert outcomes(engine) == ["running"] + ["queued"] * 10 + ["skipped_busy"]
    assert "queue is full" in engine.traces("t")[11].detail
    for minute in range(1, 12):  # every run, in order
        engine.tick(at(12, 0, 0) + timedelta(minutes=10 * minute + 11))
    assert [t.fired_by["new"] for t in engine.traces("t")][:11] == [f"g{n}" for n in range(11)]
    assert outcomes(engine) == ["ran"] * 11 + ["skipped_busy"]


def test_replacing_with_one_running_and_two_queued_runs_records_three_abandoned():
    engine, world = delayed("queue")
    for n, label in enumerate(("g1", "g2", "g3")):
        fire(engine, label, at(12, n, 0))
    engine.load_automation(spec([{"every": "1h"}], id="t"), at(12, 3, 0))
    assert outcomes(engine) == ["abandoned"] * 3
    assert [t.fired_by["new"] for t in engine.traces("t")] == ["g1", "g2", "g3"]
    engine.tick(at(12, 30, 0))
    assert logs(world) == ["a"]


def test_remove_during_a_delay_returns_the_final_traces_and_the_later_step_never_runs():
    engine, world = delayed("queue")
    fire(engine, "g1", at(12, 0, 0))
    fire(engine, "g2", at(12, 1, 0))
    final = engine.remove_automation("t")
    assert [t.outcome for t in final] == ["abandoned", "abandoned"]
    assert all("removed" in t.detail for t in final)
    engine.tick(at(12, 10, 0))
    engine.tick(at(13, 0, 0))
    assert logs(world) == ["a"]
    with pytest.raises(KeyError):
        engine.traces("t")


# ---- interrupts ------------------------------------------------------------------------------


def test_a_keyboard_interrupt_from_execute_propagates_after_the_step_and_run_are_marked_failed():
    world = FakeWorld()

    def interrupt(step):
        if step["log"] == "b":
            raise KeyboardInterrupt()

    world.on_execute = interrupt
    then = [{"log": "a"}, {"log": "b"}, {"log": "c"}]
    engine, _ = engine_with(spec([{"every": "1m"}], then), world=world)
    with pytest.raises(KeyboardInterrupt):
        engine.tick(at(12, 1))
    trace = engine.traces("t")[0]
    assert trace.outcome == "failed"
    assert [s["status"] for s in trace.steps] == ["ok", "failed", "not run"]
    assert "interrupted" in trace.steps[1]["error"] and "KeyboardInterrupt" in trace.steps[1]["error"]
    assert logs(world) == ["a", "b"]
    world.on_execute = None
    engine.tick(at(12, 2))  # the next firing runs; the interrupted step is never executed a second time
    assert logs(world) == ["a", "b", "a", "b", "c"]
    assert outcomes(engine) == ["failed", "ran"]


def test_an_interrupt_leaves_a_queued_run_to_start_on_the_next_call():
    world = FakeWorld(var="x")
    interrupts = []

    def interrupt(step):
        if step["log"] == "b" and not interrupts:
            interrupts.append(1)
            raise KeyboardInterrupt()

    world.on_execute = interrupt
    engine, _ = delayed("queue", world=world)
    fire(engine, "g1", at(12, 0, 0))
    fire(engine, "g2", at(12, 1, 0))
    assert outcomes(engine) == ["running", "queued"]
    with pytest.raises(KeyboardInterrupt):
        engine.tick(at(12, 10, 0))
    assert outcomes(engine) == ["failed", "queued"]
    engine.tick(at(12, 10, 30))
    assert outcomes(engine) == ["failed", "running"] and logs(world) == ["a", "b", "a"]


# ---- isolation -------------------------------------------------------------------------------


def break_evaluate_for_device_99(monkeypatch):
    real = engine_module.evaluate

    def evaluate(items, world, now, day=None):
        if any(item.get("device", {}).get("id") == 99 for item in items):
            raise RuntimeError("boom")
        return real(items, world, now, day)

    monkeypatch.setattr(engine_module, "evaluate", evaluate)


def test_one_automations_unexpected_failure_in_tick_does_not_stop_the_others(monkeypatch):
    break_evaluate_for_device_99(monkeypatch)
    world = FakeWorld()
    engine = Engine(world)
    engine.load_automation(spec([{"every": "1m"}], id="a", if_=[{"device": {"id": 99, "name": "x"},
                                                                   "state": "s", "equals": 1}]), at())
    engine.load_automation(spec([{"every": "1m"}], id="b"), at())
    engine.tick(at(12, 1))
    assert outcomes(engine, "b") == ["ran"] and logs(world) == ["hi"]
    assert outcomes(engine, "a") == ["engine_error"]
    trace = engine.traces("a")[0]
    assert "RuntimeError" in trace.detail and "boom" in trace.detail
    assert all(step["status"] == "not run" for step in trace.steps)
    assert engine.summary("a")["last_problem"]["outcome"] == "engine_error"


def test_one_automations_unexpected_failure_in_an_event_does_not_stop_the_others(monkeypatch):
    break_evaluate_for_device_99(monkeypatch)
    world = FakeWorld(temp=1)
    engine = Engine(world)
    broken = {"device": {"id": 99, "name": "x"}, "state": "s", "equals": 1}
    engine.load_automation(spec([temp(above=5)], id="a", if_=[broken]), at())
    engine.load_automation(spec([temp(above=5)], id="b"), at())
    engine.on_device_state(1, "temp", 9, at(12, 1))
    assert outcomes(engine, "a") == ["engine_error"] and outcomes(engine, "b") == ["ran"]
    assert logs(world) == ["hi"]


# ---- re-entry and threads --------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["skip", "restart", "queue"])
def test_a_step_that_changes_a_watched_state_runs_each_run_once_in_every_mode(mode):
    engine, world = self_toggling(mode, [{"log": "one"}, {"log": "two"}], limit=3)
    engine.on_device_state(1, "s", 100, at())
    assert outcomes(engine) == ["ran"] * 4
    assert logs(world) == ["one", "two"] * 4
    assert ran_values(engine) == [100, 1, 2, 3]  # the re-entrant events were handled in order


@pytest.mark.parametrize("mode, expected", [
    ("skip", ["running", "skipped_busy"]),
    ("restart", ["abandoned", "running"]),
    ("queue", ["running", "queued"]),
])
def test_a_re_entrant_event_while_a_run_waits_is_handled_after_the_call_in_each_mode(mode, expected):
    engine, world = self_toggling(mode, [{"log": "one"}, {"delay": "10m"}, {"log": "two"}], limit=1)
    engine.on_device_state(1, "s", 100, at())
    assert outcomes(engine) == expected
    assert logs(world) == (["one", "one"] if mode == "restart" else ["one"])
    engine.tick(at(12, 10, 0))
    engine.tick(at(12, 20, 0))
    assert logs(world).count("two") == {"skip": 1, "restart": 1, "queue": 2}[mode]
    assert "running" not in outcomes(engine) and "queued" not in outcomes(engine)


def burst_engine(count=60, spacing=3, value="10"):
    """An automation `loop` whose step sends `count` events for variable 2, which `watcher` (above 50) watches."""
    world = FakeWorld(var="0")
    world.variables[9] = "0"
    engine = Engine(world)

    def burst(step):
        if step.get("log") == "burst":
            for i in range(count):
                engine.on_variable(2, value, at(12, 0, 0) + timedelta(seconds=spacing * i))

    world.on_execute = burst
    engine.load_automation(spec([{"variable": {"id": 9, "name": "go"}, "becomes": "1"}], [{"log": "burst"}],
                                id="loop"), at(12))
    engine.load_automation(spec([{"variable": VAR, "above": 50}], id="t"), at(12))
    return engine, world


def test_at_most_fifty_pending_events_are_handled_per_outermost_call_and_the_rest_wait():
    engine, world = self_toggling("skip", [{"log": "one"}], limit=25)
    engine.on_device_state(1, "s", 100, at())  # 26 runs in all: the call's own event, then 25 re-entrant ones
    assert len(world.executed) == 26 and engine._pending == []

    engine, world = burst_engine()
    engine.on_variable(9, "1", at(12, 0, 1))
    assert len(engine._pending) == 11  # 60 sent; the loop's own event and 49 of them were handled
    engine.tick(at(12, 5))
    assert engine._pending == []


def test_pending_events_are_handled_in_order_a_new_event_never_jumps_the_queue():
    engine, _ = burst_engine()
    engine.on_variable(9, "1", at(12, 0, 1))  # leaves 11 older events pending
    engine.on_variable(2, "99", at(12, 0, 2))
    engine.on_variable(2, "60", at(12, 0, 3))  # 99 came last, so it already holds: no second firing
    assert outcomes(engine) == ["ran"] and ran_values(engine) == ["99"]


def test_the_pending_list_holds_at_most_200_and_an_overflow_is_recorded_once_a_minute():
    engine, world = engine_with(spec([{"variable": VAR, "above": 50}]), world=FakeWorld(var="0"))
    world.variables[9] = "0"
    engine.load_automation(spec([{"variable": {"id": 9, "name": "go"}, "becomes": "1"}], [{"log": "burst"}],
                                id="loop"), at(12))

    def burst(step):
        for i in range(250):
            late = 0 if i < 225 else 120  # the events beyond the cap arrive in two different minutes
            engine.on_variable(2, "10", at(12, 0, 0) + timedelta(seconds=late))

    world.on_execute = burst
    engine.on_variable(9, "1", at(12, 0, 1))
    assert len(engine._pending) <= 200
    errors = [t for t in engine.traces("t") if t.outcome == "engine_error"]
    assert len(errors) == 2
    assert "pending list full" in errors[0].detail and "possible loop" in errors[0].detail
    assert outcomes(engine, "loop") == ["ran"]  # the loop does not watch variable 2


def test_read_accessors_never_handle_events_or_run_steps():
    engine, world = burst_engine(spacing=3, value="10")
    engine.load_automation(spec([{"variable": VAR, "changes": True}], id="runner"), at(12))
    engine.on_variable(9, "1", at(12, 0, 1))
    left = len(engine._pending)
    ran = len(world.executed)
    assert left > 0
    engine.watched()
    engine.traces("runner")
    engine.summary("runner")
    assert len(engine._pending) == left and len(world.executed) == ran
    engine.tick(at(12, 5))
    assert len(engine._pending) < left


def test_loading_replacing_or_removing_from_inside_a_step_is_safe():
    for action in ("replace", "remove"):
        world = FakeWorld()
        engine, _ = engine_with(spec([{"every": "1m"}], [{"log": "one"}, {"log": "two"}], id="t"), world=world)
        captured = []

        def step_hook(step, action=action, engine=engine, captured=captured):
            if step["log"] == "one":
                if action == "replace":
                    engine.load_automation(spec([{"every": "1h"}], [{"log": "new"}], id="t", name="N"), at(12, 1))
                else:
                    captured.append(engine.remove_automation("t"))

        world.on_execute = step_hook
        engine.tick(at(12, 1))
        assert logs(world) == ["one"], action
        if action == "replace":
            assert outcomes(engine) == ["abandoned"]
            assert engine.traces("t")[0].steps[1]["status"] == "not run"
        else:
            assert [t.outcome for t in captured[0]] == ["abandoned"]
            assert captured[0][0].outcome == "abandoned"  # the finished call did not change it
            with pytest.raises(KeyError):
                engine.traces("t")
        engine.tick(at(12, 2))
        assert "two" not in logs(world)


def test_a_re_entrant_tick_is_deferred_and_runs_nothing_twice():
    world = FakeWorld()
    engine, _ = engine_with(spec([{"every": "1m"}], [{"log": "one"}, {"log": "two"}]), world=world)
    calls = []

    def hook(step):
        if step["log"] == "one" and not calls:
            calls.append(1)
            engine.tick(at(12, 1, 30))

    world.on_execute = hook
    engine.tick(at(12, 1))
    assert logs(world) == ["one", "two"] and outcomes(engine) == ["ran"]


def test_two_threads_calling_tick_and_events_together_do_not_fail():
    world = FakeWorld(temp=0)
    engine = Engine(world)
    engine.load_automation(spec([{"every": "1m"}], id="timer"), at(12, 0, 0))
    engine.load_automation(spec([temp(changes=True)], [{"log": "a"}, {"delay": "1m"}, {"log": "b"}], id="edge",
                                mode="queue"), at(12, 0, 0))
    errors = []
    start = threading.Barrier(2)

    def ticker():
        start.wait()
        try:
            for i in range(400):
                engine.tick(at(12, 0, 0) + timedelta(seconds=30 * i))
        except Exception as exc:  # the test fails on any error from either thread
            errors.append(exc)

    def feeder():
        start.wait()
        try:
            for i in range(400):
                engine.on_device_state(1, "temp", i + 1, at(12, 0, 0) + timedelta(seconds=30 * i))
                engine.traces("edge")
                engine.watched()
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=ticker), threading.Thread(target=feeder)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    assert len(world.executed) > 100
    assert "engine_error" not in outcomes(engine, "timer") + outcomes(engine, "edge")


# ---- traces ----------------------------------------------------------------------------------------


def test_trace_ring_keeps_the_last_fifty_and_counts_what_it_dropped_by_outcome():
    world = FakeWorld()
    world.fail_on = {"hi": "boom"}
    engine, _ = engine_with(spec([{"every": "1m"}]), now=at(0, 0, 0), world=world)
    engine.tick(at(0, 1, 0))  # the only failure
    world.fail_on = {}
    for minute in range(2, 61):
        engine.tick(at(0, 0, 0) + timedelta(minutes=minute))
    traces = engine.traces("t")
    assert TRACE_LIMIT == 50 and len(traces) == 50
    assert traces[0].when == at(0, 11, 0) and traces[-1].when == at(1, 0, 0)
    summary = engine.summary("t")
    assert summary["kept"] == 50 and summary["dropped"] == {"failed": 1, "ran": 9}
    assert summary["last_problem"]["outcome"] == "failed"
    assert summary["last_problem"]["when"] == at(0, 1, 0).isoformat()
    assert summary["last_problem"]["steps"][0]["error"] == "RuntimeError: boom"


def test_summary_of_a_quiet_automation_and_of_an_unknown_one():
    engine, _ = engine_with(spec([{"every": "1m"}]))
    assert engine.summary("t") == {"kept": 0, "dropped": {}, "runs": 0, "last_problem": None, "tripped": False,
                                  "switched": True}
    with pytest.raises(KeyError):
        engine.summary("nope")


def test_the_summary_survives_a_replace_and_a_noisy_automation_cannot_hide_its_failure():
    world = FakeWorld()
    world.fail_on = {"hi": "boom"}
    engine, _ = engine_with(spec([{"every": "1m"}]), now=at(0, 0, 0), world=world)
    engine.tick(at(0, 1, 0))
    world.fail_on = {}
    engine.load_automation(spec([{"every": "1m"}], name="again"), at(0, 1, 30))
    for minute in range(2, 80):
        engine.tick(at(0, 0, 0) + timedelta(minutes=minute))
    assert "failed" not in outcomes(engine)
    assert engine.summary("t")["last_problem"]["outcome"] == "failed"


def test_to_dict_is_a_deep_copy_of_plain_data():
    engine, world = engine_with(spec([{"every": "1m"}], [{"log": "hi"}], if_=[{"after": "09:00"}]))
    engine.tick(at(12, 1))
    first = engine.traces("t")[0].to_dict()
    first["steps"][0]["step"]["log"] = "tampered"
    first["steps"][0]["status"] = "tampered"
    first["fired_by"]["kind"] = "tampered"
    first["conditions"]["children"][0]["verdict"] = "tampered"
    first["steps"].append("junk")
    again = engine.traces("t")[0].to_dict()
    assert again["steps"][0]["step"] == {"log": "hi"} and again["steps"][0]["status"] == "ok"
    assert again["fired_by"]["kind"] == "interval" and again["conditions"]["children"][0]["verdict"] == "true"
    assert len(again["steps"]) == 1
    engine.tick(at(12, 2))
    assert logs(world) == ["hi", "hi"]  # the loaded spec was not touched either


class OddWorld(FakeWorld):
    def execute(self, step):
        label = step.get("log")
        if label == "set":
            return {1, 2}
        if label == "nan":
            return float("nan")
        if label == "obj":
            return object()
        if label == "bytes":
            return {"raw": b"\x00", "nested": [float("inf"), (1, 2)]}
        return super().execute(step)


def test_to_dict_serialises_for_every_outcome_with_nan_reaching_fired_by_and_observed(monkeypatch):
    break_evaluate_for_device_99(monkeypatch)
    nan = float("nan")
    world = OddWorld()
    world.devices.update({(1, "temp"): nan, (1, "t2"): 1.0})
    world.fail_on = {"bad": "boom"}
    engine = Engine(world)
    load = engine.load_automation
    load(spec([{"every": "1m"}], [{"log": "set"}, {"log": "nan"}, {"log": "obj"}, {"log": "bytes"}], id="ran"), at())
    load(spec([{"every": "1m"}], [{"log": "bad"}], id="failed"), at())
    load(spec([{"every": "1m"}], if_=[temp(equals=3)], id="cfalse"), at())
    load(spec([{"every": "1m"}], if_=[leaf(9)], id="cunk"), at())
    load(spec([{"every": "1m"}], [{"delay": "10m"}], id="busy", mode="skip"), at())
    load(spec([{"every": "1m"}], [{"delay": "10m"}], id="q", mode="queue"), at())
    load(spec([{"every": "1m"}], [{"delay": "10m"}], id="rep", mode="queue"), at())
    load(spec([{"device": DEV, "state": "t2", "changes": True}], id="nanfire"), at())
    load(spec([{"device": DEV, "state": "nope", "above": 1}], id="tunk"), at())
    load(spec([{"time": "12:30"}], id="missed"), at())
    load(spec([{"every": "1m"}], id="boom", if_=[{"device": {"id": 99, "name": "x"}, "state": "s", "equals": 1}]),
         at())
    world.variables[2] = "v"
    load(spec([{"variable": VAR, "changes": True}], [{"delay": "1h"}], id="trip", mode="restart"), at())
    seen = set()

    def collect():
        for automation_id in ("ran", "failed", "cfalse", "cunk", "busy", "q", "rep", "nanfire", "tunk", "missed",
                              "boom", "trip"):
            for trace in engine.traces(automation_id):
                seen.add(trace.outcome)
                text = json.dumps(trace.to_dict(), allow_nan=False)
                assert json.loads(text)["outcome"] == trace.outcome

    engine.on_device_state(1, "t2", nan, at(12, 0, 30))
    for n in range(31):
        engine.on_variable(2, f"v{n}", at(12, 0, 0) + timedelta(seconds=n))
    engine.tick(at(12, 1))
    engine.tick(at(12, 2))
    collect()
    assert {"running", "queued", "skipped_busy"} <= seen
    engine.load_automation(spec([{"every": "1h"}], id="rep", name="new"), at(12, 3))
    engine.tick(at(13, 0))
    collect()
    assert seen == set(OUTCOMES)
    fired = engine.traces("nanfire")[0].fired_by
    assert fired["new"] == {"repr": "nan", "type": "float"} and fired["previous"] == 1.0
    observed = engine.traces("cfalse")[0].conditions["children"][0]["observed"]
    assert observed == {"repr": "nan", "type": "float"}
    results = [s["result"] for s in engine.traces("ran")[0].steps]
    assert results[0]["type"] == "set" and results[1] == {"repr": "nan", "type": "float"}
    assert results[2]["type"] == "object"
    assert results[3] == {"raw": {"repr": "b'\\x00'", "type": "bytes"},
                          "nested": [{"repr": "inf", "type": "float"}, [1, 2]]}


# ---- the examples ---------------------------------------------------------------------------------------


EXAMPLE_WATCHES = {
    "coffee-tank-low.json": ({(542294765, "tankPercentUsed")}, set()),
    "coffee-tank-refilled.json": ({(542294765, "pumpSecondsSinceRefill")}, set()),
    "dehumidifier-tank-full.json": ({(1300000001, "tankFull")}, set()),
    "dishwasher-not-running.json": (set(), set()),
    "freezer-too-warm.json": ({(1300000007, "temperature")}, set()),
    "porch-light-evening.json": (set(), set()),
    "weekday-morning-lights-off.json": (set(), set()),
    "window-open-heating-down.json": ({(1300000002, "onOffState")}, set()),
}


@pytest.mark.parametrize("name", sorted(EXAMPLE_WATCHES))
def test_each_example_loads_and_reports_exactly_what_it_watches(name):
    engine, _ = engine_with(load_example(name))
    watched = engine.watched()
    assert (set(watched.device_states), set(watched.variables)) == EXAMPLE_WATCHES[name]


def test_the_example_list_is_complete():
    import os
    from engine_fakes import EXAMPLES
    assert sorted(n for n in os.listdir(EXAMPLES) if n.endswith(".json")) == sorted(EXAMPLE_WATCHES)


def test_coffee_tank_low_fires_its_notify_when_usage_crosses_70_and_not_again_at_75():
    example = load_example("coffee-tank-low.json")
    world = FakeWorld()
    world.devices[(542294765, "tankPercentUsed")] = 65
    engine, _ = engine_with(example, world=world)
    for value in (72, 75):
        engine.on_device_state(542294765, "tankPercentUsed", value, at())
    assert outcomes(engine, "coffee-tank-low") == ["ran"]
    assert world.executed == example["then"]
    fired_by = engine.traces("coffee-tank-low")[0].fired_by
    assert (fired_by["previous"], fired_by["new"]) == (65, 72)


def test_coffee_tank_refilled_fires_when_pump_seconds_go_from_120_to_0():
    example = load_example("coffee-tank-refilled.json")
    world = FakeWorld()
    world.devices[(542294765, "pumpSecondsSinceRefill")] = 120
    engine, _ = engine_with(example, world=world)
    assert engine.traces("coffee-tank-refilled") == []
    engine.on_device_state(542294765, "pumpSecondsSinceRefill", 0, at(12, 1))
    assert outcomes(engine, "coffee-tank-refilled") == ["ran"]
    assert world.executed == example["then"]
    engine.on_device_state(542294765, "pumpSecondsSinceRefill", 0, at(12, 2))
    assert outcomes(engine, "coffee-tank-refilled") == ["ran"]


def test_an_exploding_world_is_never_asked_to_run_a_step_when_nothing_fires():
    world = ExplodingWorld(temp=1)
    engine, _ = engine_with(load_example("freezer-too-warm.json"), world=world)
    engine.tick(at(18, 0, 0))
    assert world.touched == []


# -- one device update, several watched states ---------------------------------------------------------------


def two_state_engine(**extra):
    world = FakeWorld()
    world.devices[(1, "on")] = False
    world.devices[(1, "level")] = 0
    data = spec([{"device": DEV, "state": "on", "becomes": True}, {"device": DEV, "state": "level", "above": 0}],
                [{"log": "came on"}], **extra)
    return engine_with(data, world=world)


def test_one_update_changing_two_watched_states_fires_once_and_records_the_first_when_item():
    engine, world = two_state_engine()
    engine.on_device_states(1, {"level": 60, "on": True}, at(12, 1))
    assert logs(world) == ["came on"]
    assert outcomes(engine) == ["ran"]
    assert engine.traces("t")[0].fired_by["when_index"] == 0  # spec order, not the order of the dict


def test_two_separate_single_state_events_still_fire_twice_in_skip_mode_when_the_run_has_finished():
    engine, world = two_state_engine()
    engine.on_device_state(1, "on", True, at(12, 1))
    engine.on_device_state(1, "level", 60, at(12, 2))
    assert logs(world) == ["came on", "came on"]  # the baseline for the second state is untouched by the first


def test_a_state_in_the_update_that_nothing_watches_is_ignored():
    engine, world = two_state_engine()
    engine.on_device_states(1, {"other": 5}, at(12, 1))
    engine.on_device_states(2, {"on": True}, at(12, 1))
    assert world.executed == [] and outcomes(engine) == []


def test_every_matching_item_still_updates_its_own_state_when_one_firing_is_recorded():
    engine, world = two_state_engine()
    engine.on_device_states(1, {"on": True, "level": 60}, at(12, 1))
    engine.on_device_states(1, {"on": True, "level": 70}, at(12, 2))  # neither crosses again
    assert logs(world) == ["came on"]


# -- a clock set back, and overflow on device events ----------------------------------------------------------------


def test_a_clock_set_back_does_not_trip_the_runaway_breaker():
    engine, world = engine_with(spec([{"variable": VAR, "changes": True}]), world=FakeWorld(var="0"))
    now = at(12, 0)
    engine.on_variable(2, "first", now)
    now -= timedelta(hours=1)  # the clock is set back one hour
    for i in range(31):  # 31 runs spread over 31 minutes: nowhere near 30 in a minute
        now += timedelta(minutes=1)
        engine.on_variable(2, f"v{i}", now)
    assert "tripped" not in outcomes(engine) and len(world.executed) == 32
    assert engine.summary("t")["tripped"] is False


def test_an_overflow_of_device_events_is_recorded_only_on_automations_watching_that_state():
    world = FakeWorld()
    world.devices[(1, "s")] = 0
    world.devices[(1, "other")] = 0
    engine = Engine(world)
    engine.load_automation(spec([{"device": DEV, "state": "s", "changes": True}], [{"log": "burst"}], id="loop"),
                           at(12))
    engine.load_automation(spec([{"device": DEV, "state": "other", "changes": True}], id="bystander"), at(12))
    engine.load_automation(spec([{"variable": VAR, "changes": True}], id="vars"), at(12))
    world.variables[2] = "x"

    def burst(step):
        for i in range(250):
            engine.on_device_states(1, {"s": 1000 + i}, at(12, 0, 0))

    world.on_execute = burst
    engine.on_device_states(1, {"s": 1}, at(12, 0, 1))
    assert [t.outcome for t in engine.traces("loop")].count("engine_error") == 1
    assert "engine_error" not in outcomes(engine, "bystander") and "engine_error" not in outcomes(engine, "vars")
