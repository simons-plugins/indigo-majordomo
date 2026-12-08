"""Plugin wiring: callbacks, the single worker loop, trace lines, status.json, and the coffee examples end to end."""

import json
import logging
import math
import os
import shutil
import types
from datetime import datetime, timedelta

import pytest

import plugin as plugin_module
from engine import Engine
from engine_fakes import FakeWorld, at, spec, temp as temp_when
from engine_world import Unreadable
from engine_model import Watched
from engine_trace import Trace

EXAMPLES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "examples")
T0 = datetime(2026, 12, 7, 12, 0, 0)
PLUGIN_ID = "com.simons-plugins.indigo-majordomo"
# The settings that make a rule start on and stay on when changed, as every rule did before automations were devices.
OLD_BEHAVIOUR = {"startMode": "on", "changeMode": "keep"}


class Clock:
    """The wall clock (`now`, which a test may set back) and the monotonic clock (`mono`, which only moves on)."""

    def __init__(self):
        self.now = T0
        self.mono = 1000.0
        self.reads = 0

    def __call__(self):
        self.reads += 1
        return self.now

    def monotonic(self):
        return self.mono

    def move(self, seconds):
        self.now += timedelta(seconds=seconds)
        self.mono += seconds


class FakeEngine:
    """Records what the loop hands it. `calls` is every call, so a test can prove the callbacks made none."""

    def __init__(self, watched):
        self._watched = watched
        self.calls, self.device_events, self.variable_events, self.ticks = [], [], [], []
        self.explode = None
        self.explode_on = None

    def watched(self):
        return self._watched

    def _call(self, name, now):
        self.calls.append(name)
        if self.explode:
            raise self.explode

    def on_device_states(self, device_id, states, now):
        self._call("on_device_states", now)
        if self.explode_on and self.explode_on(device_id):
            raise RuntimeError("this event cannot be handled")
        self.device_events.append((device_id, states, now))

    def on_variable(self, variable_id, value, now):
        self._call("on_variable", now)
        self.variable_events.append((variable_id, value, now))

    def tick(self, now):
        self._call("tick", now)
        self.ticks.append(now)

    def traces(self, automation_id):
        return []


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def plugin(indigo, tmp_path, clock):
    indigo.server.install_folder = str(tmp_path)
    p = plugin_module.Plugin(PLUGIN_ID, "Majordomo", "2026.1.0", dict(OLD_BEHAVIOUR))
    p._clock, p._mono = clock, clock.monotonic
    assert p.startup() is None
    return p


def dev(dev_id, enabled=True, error="", **states):
    return types.SimpleNamespace(id=dev_id, name="d", states=states, enabled=enabled, errorState=error)


def var(var_id, value):
    return types.SimpleNamespace(id=var_id, name="v", value=value)


def with_fake_engine(plugin, watched=None):
    plugin.engine = FakeEngine(watched or Watched(frozenset({(5, "a"), (5, "c")}), frozenset({9})))
    plugin._refresh_watched()
    return plugin.engine


def advance(plugin, clock, seconds=0.2, cycles=1):
    for _ in range(cycles):
        clock.move(seconds)
        plugin._cycle()


def settle(plugin, clock):
    """Two scans five seconds apart: a new file is processed on the second scan that finds it unchanged."""
    advance(plugin, clock, 5, 2)


def error_records(caplog):
    return [r for r in caplog.records if r.levelno >= logging.ERROR]


def write_example(plugin, name):
    with open(os.path.join(EXAMPLES, name), encoding="utf-8") as handle:
        data = json.load(handle)
    for step in data["then"]:
        step["notify"]["via"] = "log"
    write_spec(plugin, name[:-5], data)


def write_spec(plugin, stem, data):
    with open(os.path.join(plugin.store.folder, stem + ".json"), "w", encoding="utf-8") as handle:
        json.dump(data, handle)


def variable_spec(stem, var_id=9, then=None):
    return {"id": stem, "name": stem.title(), "when": [{"variable": {"id": var_id, "name": "v"}, "changes": True}],
            "then": then or [{"log": f"{stem} ran"}]}


# -- startup -----------------------------------------------------------------------------------------------


def test_startup_subscribes_creates_folder_and_the_plugin_has_no_lock(plugin, indigo, tmp_path):
    assert indigo.devices.subscribed and indigo.variables.subscribed
    assert (tmp_path / "Preferences" / "Plugins" / PLUGIN_ID / "automations").is_dir()
    assert not hasattr(plugin, "_lock")


def test_startup_returns_a_message_when_the_folder_cannot_be_made(indigo, tmp_path):
    (tmp_path / "Preferences").write_text("a file, not a folder")
    indigo.server.install_folder = str(tmp_path)
    p = plugin_module.Plugin(PLUGIN_ID, "Majordomo", "2026.1.0", {})
    assert "automations folder" in p.startup()


# -- callbacks: filter and queue, never the engine ------------------------------------------------------------


def test_callbacks_never_call_the_engine_and_the_loop_delivers_with_the_arrival_time(plugin, clock):
    engine = with_fake_engine(plugin)
    plugin.deviceUpdated(dev(5, a=1), dev(5, a=2))
    plugin.variableUpdated(var(9, "x"), var(9, "y"))
    assert engine.calls == [] and plugin._queue.qsize() == 2
    clock.move(7)  # the loop comes round later than the callbacks ran
    plugin._cycle()
    assert engine.device_events == [(5, {"a": 2}, T0)]  # an event keeps the time it arrived
    assert engine.variable_events == [(9, "y", T0)]


def test_a_pass_reads_the_clock_once_so_everything_in_it_shares_one_now(plugin, clock):
    with_fake_engine(plugin)
    plugin.deviceUpdated(dev(5, a=1), dev(5, a=2))
    clock.reads = 0
    plugin._cycle()
    assert clock.reads == 1


def test_one_update_changing_two_watched_states_is_one_event(plugin, clock):
    engine = with_fake_engine(plugin)
    plugin.deviceUpdated(dev(5, a=1, b=1, c=1), dev(5, a=2, b=2, c=2))  # b is not watched
    plugin._cycle()
    assert [e[:2] for e in engine.device_events] == [(5, {"a": 2, "c": 2})]


def test_only_watched_changed_states_of_the_right_device_are_queued(plugin):
    with_fake_engine(plugin)
    plugin.deviceUpdated(dev(5, a=2), dev(5, a=2))  # unchanged
    plugin.deviceUpdated(dev(6, a=1), dev(6, a=2))  # another device with a state of the same name
    plugin.deviceUpdated(dev(5, b=1), dev(5, b=2))  # a state nobody watches
    assert plugin._queue.qsize() == 0
    assert plugin.base_calls == ["deviceUpdated"] * 3  # the base implementation is always called


@pytest.mark.parametrize("old, new, queued", [
    (1, True, True), (True, 1, True), (0, False, True), (1, 1.0, True), ("1", 1, True),
    (1, 1, False), ("x", "x", False), (None, None, False), (math.nan, math.nan, False), (1.5, 1.5, False),
])
def test_the_prefilter_compares_type_as_well_as_value(plugin, old, new, queued):
    with_fake_engine(plugin)
    plugin.deviceUpdated(dev(5, a=old), dev(5, a=new))
    assert (plugin._queue.qsize() == 1) is queued


def test_a_state_missing_from_the_old_device_counts_as_changed(plugin, caplog):
    engine = with_fake_engine(plugin)
    plugin.deviceUpdated(dev(5), dev(5, a=3))
    plugin._cycle()
    assert [e[:2] for e in engine.device_events] == [(5, {"a": 3})] and error_records(caplog) == []


def test_a_state_missing_from_the_new_device_is_skipped_without_an_exception(plugin, caplog):
    with_fake_engine(plugin)
    plugin.deviceUpdated(dev(5, a=1), dev(5, b=2))
    assert plugin._queue.qsize() == 0 and error_records(caplog) == [] and plugin.problems.current() == []


def real_engine(plugin, temp):
    plugin.engine = Engine(FakeWorld(temp=temp))
    plugin.engine.load_automation(spec([temp_when(becomes=9)]), at())
    plugin._refresh_watched()
    return plugin.engine


def queued_events(plugin):
    plugin._cycle()
    return plugin.engine.device_events


@pytest.mark.parametrize("flags, words", [({"enabled": False}, "is disabled in Indigo"),
                                          ({"error": "timeout"}, "is in an error state (timeout)")])
def test_a_device_going_unreadable_queues_every_watched_state_as_unknown_even_with_no_change(plugin, flags, words):
    with_fake_engine(plugin)
    plugin.deviceUpdated(dev(5, a=1, c=1), dev(5, a=1, c=1, **flags))  # nothing differs: it still goes blind
    (device_id, states, _now), = queued_events(plugin)
    assert device_id == 5 and set(states) == {"a", "c"}
    assert all(isinstance(v, Unreadable) and words in v.reason and "(d)" in v.reason for v in states.values())


def test_going_unreadable_queues_only_the_watched_states_that_exist(plugin):
    with_fake_engine(plugin)
    plugin.deviceUpdated(dev(5, a=1), dev(5, error="timeout", a=1, b=2))  # c is absent
    (_, states, _now), = queued_events(plugin)
    assert set(states) == {"a"} and isinstance(states["a"], Unreadable)


def test_staying_unreadable_queues_only_the_changed_states_as_unknown(plugin):
    with_fake_engine(plugin)
    plugin.deviceUpdated(dev(5, error="timeout", a=1, c=1), dev(5, error="timeout", a=2, c=1))
    (_, states, _now), = queued_events(plugin)
    assert set(states) == {"a"} and isinstance(states["a"], Unreadable)


def test_the_engine_treats_such_an_event_as_unknown(plugin):
    engine = real_engine(plugin, temp=1)
    plugin.deviceUpdated(dev(1, temp=1), dev(1, error="timeout", temp=9))
    plugin._cycle()
    assert [t.outcome for t in plugin.engine.traces("t")] == ["trigger_unknown"]


def test_recovery_queues_every_watched_state_that_is_present_not_only_the_changed_ones(plugin):
    with_fake_engine(plugin)
    plugin.deviceUpdated(dev(5, enabled=False, a=1, c=1), dev(5, a=1, c=1))  # nothing differs
    (_, states, _now), = queued_events(plugin)
    assert states == {"a": 1, "c": 1}


def test_recovery_from_an_error_queues_only_the_watched_states_that_exist(plugin):
    with_fake_engine(plugin)
    plugin.deviceUpdated(dev(5, error="timeout", a=1), dev(5, a=1, b=2))  # c is absent: skipped, no exception
    (_, states, _now), = queued_events(plugin)
    assert states == {"a": 1}


def test_a_device_that_stays_readable_still_queues_only_changes(plugin):
    with_fake_engine(plugin)
    plugin.deviceUpdated(dev(5, a=1, c=1), dev(5, a=1, c=1))
    assert plugin._queue.qsize() == 0


def test_a_device_that_stays_unreadable_with_no_change_queues_nothing(plugin):
    with_fake_engine(plugin)
    plugin.deviceUpdated(dev(5, error="timeout", a=1), dev(5, error="timeout", a=1))
    assert plugin._queue.qsize() == 0


@pytest.mark.parametrize("which", ["new", "old"])
def test_if_the_flags_cannot_be_read_nothing_is_queued_and_the_problem_names_the_device(plugin, which):
    with_fake_engine(plugin)
    no_flags = types.SimpleNamespace(id=5, name="d", states={"a": 2})  # no enabled / errorState at all
    old, new = (dev(5, a=1), no_flags) if which == "new" else (no_flags, dev(5, a=2))
    plugin.deviceUpdated(old, new)
    assert plugin._queue.qsize() == 0
    problem, = plugin.problems.current()
    assert problem["key"] == "callback deviceUpdated" and problem["count"] == 1 and "device 5" in problem["message"]


def test_the_problem_message_survives_a_device_whose_id_cannot_be_read(plugin):
    with_fake_engine(plugin)

    class NoId:
        @property
        def id(self):
            raise RuntimeError("no id")

    plugin.deviceUpdated(NoId(), NoId())
    assert plugin.problems.current()[0]["key"] == "callback deviceUpdated"


def test_recovery_through_the_callback_and_the_real_engine_fires_once(plugin):
    engine = real_engine(plugin, temp=1)
    plugin.deviceUpdated(dev(1, temp=1), dev(1, error="timeout", temp=1))  # goes blind
    plugin.deviceUpdated(dev(1, error="timeout", temp=1), dev(1, temp=9))  # recovers: 9 now
    plugin._cycle()
    assert [t.outcome for t in engine.traces("t")] == ["trigger_unknown", "ran"]
    assert "is in an error state (timeout)" in engine.traces("t")[0].detail


def test_recovery_through_the_callback_with_an_unchanged_value_fires_nothing(plugin):
    engine = real_engine(plugin, temp=9)
    plugin.deviceUpdated(dev(1, temp=9), dev(1, error="timeout", temp=9))
    plugin.deviceUpdated(dev(1, error="timeout", temp=9), dev(1, temp=9))
    plugin._cycle()
    assert [t.outcome for t in engine.traces("t")] == ["trigger_unknown"]


def test_variable_updates_forward_only_watched_changed_variables(plugin):
    with_fake_engine(plugin)
    plugin.variableUpdated(var(9, "y"), var(9, "y"))
    plugin.variableUpdated(var(8, "x"), var(8, "y"))
    assert plugin._queue.qsize() == 0
    assert plugin.base_calls == ["variableUpdated"] * 2


def test_callbacks_before_the_first_scan_do_nothing_and_log_nothing(indigo, caplog):
    p = plugin_module.Plugin("x", "Majordomo", "1", {})
    p.deviceUpdated(dev(5, a=1), dev(5, a=2))
    p.variableUpdated(var(9, "a"), var(9, "b"))
    assert p._queue.qsize() == 0 and error_records(caplog) == [] and p.problems.current() == []


def test_a_callback_that_fails_does_not_raise_and_logs_one_traceback_not_one_per_call(plugin, caplog, clock):
    caplog.set_level(logging.INFO)
    with_fake_engine(plugin)
    # `in None` raises TypeError
    broken = types.SimpleNamespace(id=5, name="d", states=None, enabled=True, errorState="")
    for _ in range(5):
        plugin.deviceUpdated(dev(5, a=1), broken)
    assert len([r for r in caplog.records if r.exc_info]) == 1
    current = plugin.problems.current()[0]
    assert current["key"] == "callback deviceUpdated" and current["count"] == 5
    plugin.deviceUpdated(dev(5, a=1), dev(5, a=2))  # a good call does not clear it at once: it must stay clear
    plugin._cycle()
    assert plugin.problems.current() and not any("cleared" in r.getMessage() for r in caplog.records)
    clock.move(11 * 60)
    plugin._cycle()  # the loop expires it; no further callback is needed
    assert plugin.problems.current() == [] and any("cleared" in r.getMessage() for r in caplog.records)


def test_a_base_implementation_that_raises_is_a_problem_and_queueing_still_happens(plugin, caplog, monkeypatch):
    with_fake_engine(plugin)

    def boom(self, a, b):
        raise RuntimeError("base failed")

    monkeypatch.setattr(plugin_module.indigo.PluginBase, "deviceUpdated", boom)
    plugin.deviceUpdated(dev(5, a=1), dev(5, a=2))
    assert plugin._queue.qsize() == 1 and any(r.exc_info for r in caplog.records)


def test_more_than_the_queue_limit_drops_the_oldest_and_is_reported(plugin, clock, monkeypatch):
    engine = with_fake_engine(plugin)
    monkeypatch.setattr(plugin_module, "MAX_QUEUE", 3)
    for i in range(5):
        plugin.deviceUpdated(dev(5, a=i), dev(5, a=i + 10))
    assert plugin._queue.qsize() == 3
    plugin._cycle()
    assert [e[1]["a"] for e in engine.device_events] == [12, 13, 14]  # the two oldest were dropped
    assert plugin.problems.current()[0]["key"] == "event queue overflow" and "2 device" in \
        plugin.problems.current()[0]["message"]
    advance(plugin, clock)  # no more drops, but the problem stays current for ten minutes
    assert plugin.problems.current()[0]["key"] == "event queue overflow"
    advance(plugin, clock, 11 * 60, 2)
    assert plugin.problems.current() == []


# -- the loop ---------------------------------------------------------------------------------------------------


def test_run_concurrent_thread_loops_every_fifth_of_a_second_until_stopped(plugin):
    engine = with_fake_engine(plugin)
    calls = []

    def sleep(seconds):
        calls.append(seconds)
        if len(calls) == 3:
            raise plugin.StopThread()

    plugin.sleep = sleep
    plugin.runConcurrentThread()
    assert calls == [0.2, 0.2, 0.2] and len(engine.ticks) == 1  # three passes inside one second: one tick


def test_the_engine_ticks_once_a_second_and_the_folder_is_rescanned_every_five(plugin, clock):
    engine = with_fake_engine(plugin)
    scans = []
    plugin.store.rescan = lambda now: scans.append(now)
    for _ in range(51):
        plugin._cycle()
        clock.move(0.2)
    assert len(engine.ticks) == 11 and [(t - T0).total_seconds() for t in engine.ticks][:3] == [0, 1.0, 2.0]
    assert [(t - T0).total_seconds() for t in scans] == [5.0, 10.0]  # the startup scan was the one at 0


def test_a_failing_tick_logs_one_traceback_not_one_per_pass_and_stops_nothing_else(plugin, clock, caplog):
    engine = with_fake_engine(plugin)
    engine.explode = RuntimeError("tick failed")
    scans = []
    plugin.store.rescan = lambda now: scans.append(now)
    advance(plugin, clock, 0.2, 30)
    assert len(scans) == 1 and len([r for r in caplog.records if r.exc_info]) == 1
    current = [p for p in plugin.problems.current() if p["key"] == "engine tick"]
    assert current and current[0]["count"] == 6 and "tick failed" in current[0]["message"]
    engine.explode = None
    advance(plugin, clock, 1)
    assert [p["key"] for p in plugin.problems.current()] == ["engine tick"]  # clear, but still current
    advance(plugin, clock, 11 * 60, 2)
    assert plugin.problems.current() == []


def test_a_failing_rescan_does_not_stop_the_tick(plugin, clock):
    engine = with_fake_engine(plugin)

    def boom(now):
        raise RuntimeError("scan failed")

    plugin.store.rescan = boom
    advance(plugin, clock, 5)
    assert engine.ticks and plugin.problems.current()[0]["key"] == "scanning the automations folder"


def test_a_failing_status_write_does_not_stop_the_loop(plugin, clock, monkeypatch):
    engine = with_fake_engine(plugin)

    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(plugin_module.os, "replace", boom)
    advance(plugin, clock, 5, 3)
    assert len(engine.ticks) >= 3
    assert any(p["key"] == "writing status.json" for p in plugin.problems.current())


def test_one_event_that_cannot_be_handled_does_not_lose_the_others(plugin, clock):
    engine = with_fake_engine(plugin, Watched(frozenset({(5, "a"), (6, "a")}), frozenset()))
    engine.explode_on = lambda device_id: device_id == 5
    plugin.deviceUpdated(dev(5, a=1), dev(5, a=2))
    plugin.deviceUpdated(dev(6, a=1), dev(6, a=2))
    plugin._cycle()
    assert [e[0] for e in engine.device_events] == [6]
    assert plugin.problems.current()[0]["key"] == "engine event"


def test_a_reporter_failure_is_its_own_problem_and_the_event_was_still_delivered(plugin, clock, caplog):
    engine = with_fake_engine(plugin)

    def boom(automations, now):
        raise RuntimeError("bug in reporting")

    plugin.reporter.report = boom
    plugin.deviceUpdated(dev(5, a=1), dev(5, a=2))
    plugin._cycle()
    assert engine.device_events
    messages = [r.getMessage() for r in error_records(caplog)]
    assert messages == ["reporting traces failed: RuntimeError: bug in reporting"]
    assert not any("could not" in m or "refused" in m for m in messages)


def test_a_reporter_failure_during_a_load_leaves_the_automation_loaded_and_listed(plugin, indigo, clock):
    indigo.add_variable(9, "v", "0")
    write_spec(plugin, "ghost", variable_spec("ghost"))

    def boom(automations, now):
        raise RuntimeError("bug in reporting")

    plugin.reporter.report = boom
    settle(plugin, clock)
    assert list(plugin.store.loaded()) == ["ghost"] and list(plugin.engine._autos) == ["ghost"]
    assert plugin.store.failed_files() == []
    os.remove(os.path.join(plugin.store.folder, "ghost.json"))
    advance(plugin, clock, 5, 2)  # missing on two consecutive scans
    assert plugin.engine._autos == {} and plugin.store.loaded() == {}


def test_the_watched_set_is_refreshed_after_each_load_so_an_update_during_a_scan_is_not_dropped(plugin, indigo,
                                                                                                    clock):
    indigo.add_device(5, "d5", temp=1)
    indigo.add_device(6, "d6", temp=1)
    for stem, dev_id in (("a", 5), ("b", 6)):
        write_spec(plugin, stem, {"id": stem, "name": stem, "when": [{"device": {"id": dev_id, "name": "d"},
                                                                      "state": "temp", "above": 5}],
                                  "then": [{"log": "x"}]})
    advance(plugin, clock, 5)  # first sight of both files
    seen = []

    def hook(key):
        if key == 6 and not seen:  # the store is about to check b, after it has loaded a
            plugin.deviceUpdated(dev(5, temp=1), dev(5, temp=9))
            seen.append(plugin._queue.qsize())

    indigo.devices.hook = hook
    advance(plugin, clock, 5)
    assert seen == [1]  # queued, not dropped, although the scan was still going


# -- trace lines through the plugin --------------------------------------------------------------------------------


def test_a_failing_step_gives_one_error_record_naming_the_automation(plugin, indigo, clock, caplog):
    indigo.add_variable(9, "v", "0")
    indigo.fail["variable.updateValue"] = RuntimeError("server refused")
    write_spec(plugin, "setter", variable_spec("setter", then=[{"variable": {"id": 9, "name": "v"}, "set": "1"}]))
    settle(plugin, clock)
    plugin.variableUpdated(var(9, "0"), var(9, "5"))
    advance(plugin, clock)
    advance(plugin, clock)
    errors = [r.getMessage() for r in error_records(caplog)]
    assert len(errors) == 1 and "Setter" in errors[0] and "setter" in errors[0]
    assert "step 1 (variable)" in errors[0] and "server refused" in errors[0]


def test_a_run_abandoned_by_a_removal_gets_its_abandoned_line_and_the_removal_line_says_so(plugin, indigo, clock,
                                                                                              caplog):
    indigo.add_variable(9, "v", "0")
    write_spec(plugin, "slow", variable_spec("slow", then=[{"log": "one"}, {"delay": "5m"}, {"log": "two"}]))
    settle(plugin, clock)
    plugin.variableUpdated(var(9, "0"), var(9, "1"))
    advance(plugin, clock)
    os.remove(os.path.join(plugin.store.folder, "slow.json"))
    caplog.set_level(logging.INFO)
    advance(plugin, clock, 5, 2)
    lines = [r.getMessage() for r in caplog.records]
    assert any("'Slow' (slow): abandoned: automation removed" in line for line in lines)
    assert any("abandoned after step 1 of 3" in line for line in lines)
    assert plugin.engine._autos == {}


# -- trace lines ---------------------------------------------------------------------------------------------


class TraceEngine:
    def __init__(self):
        self.items = []
        self.by_id = {}

    def traces(self, automation_id):
        return list(self.by_id.get(automation_id, self.items))


def make_trace(outcome, **kwargs):
    trace = Trace("a", T0, kwargs.pop("fired_by", {"kind": "t"}), [{"log": "x"}, {"log": "y"}])
    trace.outcome = outcome
    for key, value in kwargs.items():
        setattr(trace, key, value)
    return trace


@pytest.fixture
def reporter():
    from trace_report import TraceReporter

    engine = TraceEngine()
    return engine, TraceReporter(logging.getLogger("reporter"), engine)


EXPECTED = {
    "ran": logging.INFO,
    "conditions_unknown": logging.WARNING, "trigger_unknown": logging.WARNING, "missed": logging.WARNING,
    "skipped_busy": logging.WARNING, "abandoned": logging.WARNING,
    "failed": logging.ERROR, "tripped": logging.ERROR, "engine_error": logging.ERROR,
    "conditions_false": logging.DEBUG, "running": logging.DEBUG, "queued": logging.DEBUG,
}


@pytest.mark.parametrize("outcome, level", sorted(EXPECTED.items()))
def test_trace_outcomes_log_at_the_specified_level(reporter, caplog, outcome, level):
    engine, rep = reporter
    caplog.set_level(logging.DEBUG)
    engine.items = [make_trace(outcome, detail="because")]
    rep.report({"a": {"name": "Alpha"}}, T0)
    records = [r for r in caplog.records if r.name == "reporter"]
    assert [r.levelno for r in records] == [level]
    assert "Alpha" in records[0].getMessage() and outcome in records[0].getMessage()


def test_conditions_false_is_never_above_debug(reporter, caplog):
    engine, rep = reporter
    caplog.set_level(logging.INFO)
    engine.items = [make_trace("conditions_false"), make_trace("running"), make_trace("queued")]
    rep.report({"a": {"name": "Alpha"}}, T0)
    assert [r for r in caplog.records if r.name == "reporter"] == []


def test_running_trace_is_reported_again_when_it_becomes_final_and_only_once(reporter, caplog):
    engine, rep = reporter
    caplog.set_level(logging.DEBUG)
    trace = make_trace("running")
    engine.items = [trace]
    rep.report({"a": {"name": "Alpha"}}, T0)
    rep.report({"a": {"name": "Alpha"}}, T0 + timedelta(seconds=1))
    trace.outcome = "ran"
    rep.report({"a": {"name": "Alpha"}}, T0 + timedelta(seconds=2))
    rep.report({"a": {"name": "Alpha"}}, T0 + timedelta(seconds=3))
    levels = [r.levelno for r in caplog.records if r.name == "reporter"]
    assert levels == [logging.DEBUG, logging.INFO]


def test_failed_line_names_the_failing_step_and_error(reporter, caplog):
    engine, rep = reporter
    trace = make_trace("failed")
    trace.steps[1].update(status="failed", error="RuntimeError: boom")
    engine.items = [trace]
    rep.report({"a": {"name": "Alpha"}}, T0)
    message = caplog.records[-1].getMessage()
    assert "step 2" in message and "log" in message and "boom" in message


def test_conditions_unknown_line_names_the_reason(reporter, caplog):
    engine, rep = reporter
    tree = {"kind": "all", "verdict": "unknown", "children": [
        {"kind": "device", "detail": "device 1 temp", "verdict": "unknown", "reason": "cannot read: gone"}]}
    engine.items = [make_trace("conditions_unknown", conditions=tree)]
    rep.report({"a": {"name": "Alpha"}}, T0)
    assert "cannot read: gone" in caplog.records[-1].getMessage()


def test_identical_lines_for_one_automation_are_limited_to_one_a_minute(reporter, caplog):
    engine, rep = reporter
    engine.items = [make_trace("skipped_busy", detail="busy")]
    autos = {"a": {"name": "Alpha"}}
    rep.report(autos, T0)
    engine.items.append(make_trace("skipped_busy", detail="busy"))
    rep.report(autos, T0 + timedelta(seconds=30))
    assert len(caplog.records) == 1
    engine.items.append(make_trace("skipped_busy", detail="busy"))
    rep.report(autos, T0 + timedelta(seconds=61))
    assert len(caplog.records) == 2
    engine.items.append(make_trace("skipped_busy", detail="different"))
    rep.report(autos, T0 + timedelta(seconds=62))
    assert len(caplog.records) == 3  # a different line is not limited


def test_the_same_line_for_two_automations_is_not_limited(reporter, caplog):
    engine, rep = reporter
    engine.by_id = {"a": [make_trace("skipped_busy", detail="busy")], "b": [make_trace("skipped_busy", detail="busy")]}
    rep.report({"a": {"name": "Same"}, "b": {"name": "Same"}}, T0)
    assert len(caplog.records) == 2




def test_an_unknown_outcome_is_logged_at_warning_never_hidden(reporter, caplog):
    engine, rep = reporter
    engine.items = [make_trace("something_new")]
    rep.report({"a": {"name": "Alpha"}}, T0)
    assert caplog.records[-1].levelno == logging.WARNING


def test_suppressed_repeats_are_counted_on_the_next_line_for_that_automation(reporter, caplog):
    engine, rep = reporter
    autos = {"a": {"name": "Alpha"}}
    engine.items = [make_trace("skipped_busy", detail="busy")]
    rep.report(autos, T0)
    for i in range(3):
        engine.items.append(make_trace("skipped_busy", detail="busy"))
        rep.report(autos, T0 + timedelta(seconds=10 * (i + 1)))
    assert len(caplog.records) == 1
    engine.items.append(make_trace("skipped_busy", detail="busy"))
    rep.report(autos, T0 + timedelta(seconds=70))
    assert len(caplog.records) == 2
    assert caplog.records[-1].getMessage().endswith("(3 more like the last in the past minute)")
    engine.items.append(make_trace("skipped_busy", detail="busy"))
    rep.report(autos, T0 + timedelta(seconds=140))
    assert "more like" not in caplog.records[-1].getMessage()  # the count was reset


def test_a_trace_is_marked_reported_only_after_its_line_was_written(reporter, caplog):
    engine, rep = reporter
    caplog.set_level(logging.INFO)
    engine.items = [make_trace("ran")]
    real = rep._log

    class Failing:
        def log(self, level, line):
            raise OSError("log unavailable")

    rep._log = Failing()
    with pytest.raises(OSError):
        rep.report({"a": {"name": "Alpha"}}, T0)
    rep._log = real
    rep.report({"a": {"name": "Alpha"}}, T0 + timedelta(seconds=1))
    assert [r.getMessage() for r in caplog.records if r.name == "reporter"] == [
        "automation 'Alpha' (a): ran"]


def test_traces_of_a_removed_automation_are_reported_once(reporter, caplog):
    engine, rep = reporter
    trace = make_trace("abandoned", detail="automation removed")
    rep.report_removed("a", "Alpha", [trace], T0)
    rep.report_removed("a", "Alpha", [trace], T0 + timedelta(minutes=5))
    assert len([r for r in caplog.records if r.name == "reporter"]) == 2  # a removed trace is not remembered


# -- status.json ---------------------------------------------------------------------------------------------------


def aware(moment):
    return moment.astimezone().isoformat(timespec="seconds")


def status_path(plugin):
    return os.path.join(plugin._prefs_folder, "status.json")


def read_status(plugin):
    with open(status_path(plugin), encoding="utf-8") as handle:
        return json.load(handle)


def replace_spy(monkeypatch):
    writes = []
    real = os.replace

    def spy(src, dst):
        if str(dst).endswith("status.json"):  # the devices ledger is written the same way, and is not counted here
            writes.append((src, dst, os.path.exists(src)))
        real(src, dst)

    monkeypatch.setattr(plugin_module.os, "replace", spy)
    return writes


def test_status_json_describes_a_loaded_automation_failed_and_ignored_files_and_the_plugin(plugin, indigo, clock):
    indigo.add_variable(9, "v", "0")
    write_spec(plugin, "calm", dict(variable_spec("calm"), enabled=False))
    with open(os.path.join(plugin.store.folder, "broken.json"), "w") as handle:
        handle.write('{"id": "broken"')
    with open(os.path.join(plugin.store.folder, "notes.txt"), "w") as handle:
        handle.write("x")
    settle(plugin, clock)
    data = read_status(plugin)
    assert data["running"] is True and data["plugin_version"] == "2026.1.0"
    assert data["started_at"] == aware(T0) and data["written_at"] == aware(clock.now)
    assert data["folder"] == plugin.store.folder and data["folder_error"] is None and data["problems"] == []
    calm = data["automations"]["calm"]
    assert calm["file"] == "calm.json" and calm["enabled"] is False
    assert calm["summary"]["kept"] == 0 and calm["summary"]["tripped"] is False and calm["traces"] == []
    broken = data["failed_files"][0]
    assert broken["file"] == "broken.json" and broken["since"] and broken["problems"][0]["path"]
    assert data["ignored_files"] == [{"file": "notes.txt", "reason": data["ignored_files"][0]["reason"]}]
    assert ".json" in data["ignored_files"][0]["reason"]


def test_status_traces_are_the_last_ten_with_the_summary_covering_all(plugin, indigo, clock):
    indigo.add_variable(9, "v", "0")
    write_spec(plugin, "busy", variable_spec("busy"))
    settle(plugin, clock)
    for i in range(15):
        plugin.variableUpdated(var(9, str(i)), var(9, str(i + 1)))
        advance(plugin, clock, 1)
    advance(plugin, clock, 5)
    entry = read_status(plugin)["automations"]["busy"]
    assert len(entry["traces"]) == 10 and entry["summary"]["kept"] == 15
    assert all(t["outcome"] == "ran" for t in entry["traces"])


def test_status_is_written_atomically_through_a_temp_file(plugin, clock, monkeypatch):
    writes = replace_spy(monkeypatch)
    advance(plugin, clock, 5)
    assert writes == [(status_path(plugin) + ".tmp", status_path(plugin), True)]
    assert not os.path.exists(status_path(plugin) + ".tmp")
    json.loads(open(status_path(plugin), encoding="utf-8").read())


def test_status_is_checked_every_five_seconds_written_on_change_and_as_a_heartbeat(plugin, clock, monkeypatch):
    writes = replace_spy(monkeypatch)
    advance(plugin, clock, 5)
    assert len(writes) == 1
    with open(os.path.join(plugin.store.folder, "notes.txt"), "w") as handle:
        handle.write("x")
    advance(plugin, clock, 1, 2)  # something visible has changed, but the check is not due yet
    assert len(writes) == 1
    advance(plugin, clock, 1, 4)  # at +6 the folder scan sees notes.txt, at +10 the status is checked
    assert len(writes) == 2 and read_status(plugin)["ignored_files"][0]["file"] == "notes.txt"
    advance(plugin, clock, 5, 8)  # 40 seconds, nothing changes
    assert len(writes) == 2
    advance(plugin, clock, 5, 4)  # past 60 seconds since the last write: a heartbeat
    assert len(writes) == 3
    assert read_status(plugin)["written_at"] == aware(clock.now)


def test_shutdown_writes_the_status_once_more_with_running_false(plugin, clock):
    advance(plugin, clock, 5)
    assert read_status(plugin)["running"] is True
    clock.move(1)
    plugin.shutdown()
    data = read_status(plugin)
    assert data["running"] is False and data["written_at"] == aware(clock.now)


def test_one_bad_automation_entry_becomes_an_error_and_the_rest_are_still_written(plugin, indigo, clock):
    indigo.add_variable(9, "v", "0")
    write_spec(plugin, "good", variable_spec("good"))
    write_spec(plugin, "odd", variable_spec("odd"))
    settle(plugin, clock)
    real = plugin.engine.summary

    def summary(auto_id):
        if auto_id == "odd":
            raise RuntimeError("summary unavailable")
        return real(auto_id)

    plugin.engine.summary = summary
    advance(plugin, clock, 5, 2)
    data = read_status(plugin)
    assert data["automations"]["odd"] == {"error": "RuntimeError: summary unavailable"}
    assert data["automations"]["good"]["file"] == "good.json"


def test_status_lists_the_current_problems_with_since_and_count(plugin, clock):
    engine = with_fake_engine(plugin)
    engine.explode = RuntimeError("tick failed")
    advance(plugin, clock, 1, 6)
    problems = read_status(plugin)["problems"]
    assert problems[0]["key"] == "engine tick" and problems[0]["since"] == aware(T0 + timedelta(seconds=1))
    assert problems[0]["count"] == 6 and "tick failed" in problems[0]["message"]


# -- end to end ------------------------------------------------------------------------------------------------------


def test_an_update_changing_two_watched_states_of_one_automation_runs_it_once(plugin, indigo, clock):
    indigo.add_device(5, "lamp", onOffState=False, brightnessLevel=0)
    write_spec(plugin, "lamp", {"id": "lamp", "name": "lamp", "when": [
        {"device": {"id": 5, "name": "lamp"}, "state": "onOffState", "becomes": True},
        {"device": {"id": 5, "name": "lamp"}, "state": "brightnessLevel", "above": 0}],
        "then": [{"log": "lamp came on"}]})
    settle(plugin, clock)
    plugin.deviceUpdated(dev(5, onOffState=False, brightnessLevel=0), dev(5, onOffState=True, brightnessLevel=60))
    advance(plugin, clock)
    assert indigo.server.logged.count("lamp came on") == 1


def test_coffee_examples_end_to_end(plugin, indigo, clock):
    indigo.add_device(542294765, "Lelit Bianca monitor", kind="sensor", tankPercentUsed=65,
                      pumpSecondsSinceRefill=120)
    write_example(plugin, "coffee-tank-low.json")
    write_example(plugin, "coffee-tank-refilled.json")
    settle(plugin, clock)
    assert sorted(plugin.store.loaded()) == ["coffee-tank-low", "coffee-tank-refilled"]
    assert plugin._watch[0] == {542294765: frozenset({"tankPercentUsed", "pumpSecondsSinceRefill"})}

    def update(before, after):
        plugin.deviceUpdated(dev(542294765, **before), dev(542294765, **after))
        advance(plugin, clock)

    low = "Coffee machine: Tank is about 30% from empty. Refill soon."
    update({"tankPercentUsed": 65, "pumpSecondsSinceRefill": 120},
           {"tankPercentUsed": 72, "pumpSecondsSinceRefill": 120})
    assert indigo.server.logged.count(low) == 1
    update({"tankPercentUsed": 72, "pumpSecondsSinceRefill": 120},
           {"tankPercentUsed": 75, "pumpSecondsSinceRefill": 120})
    assert indigo.server.logged.count(low) == 1  # already above: it fired on the crossing only
    refilled = "Coffee machine: Tank refilled."
    assert refilled not in indigo.server.logged
    update({"tankPercentUsed": 75, "pumpSecondsSinceRefill": 120},
           {"tankPercentUsed": 75, "pumpSecondsSinceRefill": 0})
    assert indigo.server.logged.count(refilled) == 1
    assert indigo.calls == []  # a notify via log touches no device
    advance(plugin, clock, 5)
    status = read_status(plugin)
    assert status["automations"]["coffee-tank-low"]["traces"][-1]["outcome"] == "ran"
    assert status["automations"]["coffee-tank-low"]["file"] == "coffee-tank-low.json"


# -- a wall clock set back, event times, callback problems (second review) ------------------------------------


def test_a_wall_clock_set_back_an_hour_stalls_nothing_a_delay_completes_and_status_is_rewritten(plugin, indigo, clock):
    indigo.add_variable(9, "v", "0")
    write_spec(plugin, "slow", variable_spec("slow", then=[{"log": "one"}, {"delay": "10s"}, {"log": "two"}]))
    settle(plugin, clock)
    before = read_status(plugin)["written_at"]
    clock.now -= timedelta(hours=1)  # DST fall-back or a time sync: only the wall clock moves
    plugin.variableUpdated(var(9, "0"), var(9, "1"))
    advance(plugin, clock, 1, 5)
    assert "two" not in indigo.server.logged and indigo.server.logged.count("one") == 1
    advance(plugin, clock, 1, 8)
    assert indigo.server.logged.count("two") == 1  # the 10 second delay completed
    advance(plugin, clock, 5, 2)
    written = read_status(plugin)["written_at"]
    assert datetime.fromisoformat(written) < datetime.fromisoformat(before)  # rewritten after the set-back
    write_spec(plugin, "later", variable_spec("later"))  # and the folder is still being scanned
    settle(plugin, clock)
    assert "later" in plugin.store.loaded()


def test_a_pass_runs_the_queued_events_before_the_tick(plugin):
    engine = with_fake_engine(plugin)
    plugin.deviceUpdated(dev(5, a=1), dev(5, a=2))
    plugin.variableUpdated(var(9, "x"), var(9, "y"))
    plugin._cycle()
    assert engine.calls == ["on_device_states", "on_variable", "tick"]


def test_events_keep_their_arrival_time_and_time_never_goes_backwards_between_them(plugin, clock):
    engine = with_fake_engine(plugin)
    clock.move(30)
    plugin.deviceUpdated(dev(5, a=1), dev(5, a=2))
    clock.move(-20)  # a small step back (a time sync)
    clock.now -= timedelta(seconds=0)
    plugin.deviceUpdated(dev(5, a=2), dev(5, a=3))
    clock.move(40)
    plugin._cycle()
    stamps = [e[2] for e in engine.device_events]
    assert stamps == [T0 + timedelta(seconds=30)] * 2 and stamps == sorted(stamps)


def test_after_a_big_set_back_events_are_not_stamped_with_the_old_future(plugin, clock):
    engine = with_fake_engine(plugin)
    plugin.deviceUpdated(dev(5, a=1), dev(5, a=2))
    advance(plugin, clock, 1)
    clock.now -= timedelta(hours=1)
    plugin.deviceUpdated(dev(5, a=2), dev(5, a=3))
    plugin._cycle()
    assert engine.device_events[-1][2] == clock.now


def test_a_hold_is_not_missed_because_the_loop_was_busy(plugin, indigo, clock):
    indigo.add_device(5, "door", temp=1)
    write_spec(plugin, "door", {"id": "door", "name": "Door", "when": [
        {"device": {"id": 5, "name": "door"}, "state": "temp", "above": 5, "for": "30s"}],
        "then": [{"log": "door open 30s"}]})
    settle(plugin, clock)
    plugin.deviceUpdated(dev(5, temp=1), dev(5, temp=9))  # above the threshold at t0
    clock.move(50)  # the loop is busy for a minute; the value drops at t0+50
    plugin.deviceUpdated(dev(5, temp=9), dev(5, temp=1))
    clock.move(10)
    plugin._cycle()
    assert indigo.server.logged.count("door open 30s") == 1  # it had been above for 50 s, more than 30


def test_alternating_failure_and_success_is_one_traceback_and_no_cleared_line(plugin, caplog, clock):
    caplog.set_level(logging.INFO)
    with_fake_engine(plugin)
    broken = types.SimpleNamespace(id=5, name="d", states=None, enabled=True, errorState="")
    for _ in range(10):
        plugin.deviceUpdated(dev(5, a=1), broken)
        clock.move(1)
        plugin.deviceUpdated(dev(5, a=1), dev(5, a=2))
        clock.move(1)
    assert len([r for r in caplog.records if r.exc_info]) == 1
    assert not any("cleared" in r.getMessage() for r in caplog.records)
    assert plugin.problems.current()[0]["count"] == 10


def test_one_callback_failure_is_not_hidden_by_another_path_succeeding(plugin, caplog):
    caplog.set_level(logging.INFO)
    with_fake_engine(plugin)
    broken = types.SimpleNamespace(id=5, name="d", states=None, enabled=True, errorState="")
    for _ in range(3):
        plugin.deviceUpdated(dev(5, a=1), broken)
        plugin.variableUpdated(var(9, "0"), var(9, "1"))
    assert [p["key"] for p in plugin.problems.current()] == ["callback deviceUpdated"]
    assert len([r for r in caplog.records if r.levelno >= logging.ERROR]) == 1


def test_a_base_failure_is_not_cleared_by_the_call_that_set_it(plugin, caplog, monkeypatch):
    caplog.set_level(logging.INFO)
    with_fake_engine(plugin)

    def boom(self, a, b):
        raise RuntimeError("base broke")

    monkeypatch.setattr(plugin_module.indigo.PluginBase, "deviceUpdated", boom)
    for i in range(3):
        plugin.deviceUpdated(dev(5, a=i), dev(5, a=i + 1))
    assert [p["key"] for p in plugin.problems.current()] == ["callback deviceUpdated base"]
    assert len([r for r in caplog.records if r.levelno >= logging.ERROR]) == 1
    assert plugin._queue.qsize() == 3


def test_an_overflow_is_in_the_next_status_json_with_the_drop_count_and_time(plugin, clock, monkeypatch):
    with_fake_engine(plugin)
    monkeypatch.setattr(plugin_module, "MAX_QUEUE", 2)
    advance(plugin, clock, 5)  # a status is written; the next check is five seconds away
    for i in range(10):
        plugin.variableUpdated(var(9, str(i)), var(9, str(i + 1)))
    advance(plugin, clock, 1, 6)
    data = read_status(plugin)
    assert data["dropped_events"] == 8
    assert datetime.fromisoformat(data["last_drop_at"]).tzinfo is not None
    assert data["problems"][0]["key"] == "event queue overflow"
    advance(plugin, clock, 1, 8)  # nothing more is dropped, and the problem stays listed
    assert read_status(plugin)["problems"][0]["key"] == "event queue overflow"


def test_status_times_carry_a_utc_offset(plugin, clock):
    advance(plugin, clock, 5)
    data = read_status(plugin)
    assert datetime.fromisoformat(data["written_at"]).tzinfo is not None
    assert datetime.fromisoformat(data["started_at"]).tzinfo is not None
    assert data["last_drop_at"] is None and data["dropped_events"] == 0


def test_a_change_between_the_baseline_read_and_the_refresh_is_queued_not_filtered(plugin, indigo, clock):
    indigo.add_device(5, "d5", temp=1)
    write_spec(plugin, "a", {"id": "a", "name": "a", "when": [{"device": {"id": 5, "name": "d"}, "state": "temp",
                                                               "above": 5}], "then": [{"log": "x"}]})
    advance(plugin, clock, 5)  # first sight
    queued = []
    reads = []

    def hook(key):
        reads.append(key)
        if len(reads) == 2:  # the first read is the reference check, the second is the engine's baseline read
            plugin.deviceUpdated(dev(5, temp=1), dev(5, temp=9))
            queued.append(plugin._queue.qsize())

    indigo.devices.hook = hook
    advance(plugin, clock, 5)
    assert queued == [1]


def test_the_rate_limited_count_is_written_on_a_later_pass_when_no_further_line_comes(reporter, caplog):
    engine, rep = reporter
    autos = {"a": {"name": "Alpha"}}
    engine.items = [make_trace("skipped_busy", detail="busy")]
    rep.report(autos, T0)
    for i in range(2):
        engine.items.append(make_trace("skipped_busy", detail="busy"))
        rep.report(autos, T0 + timedelta(seconds=10 * (i + 1)))
    assert len(caplog.records) == 1
    rep.report(autos, T0 + timedelta(seconds=59))
    assert len(caplog.records) == 1
    rep.report(autos, T0 + timedelta(seconds=61))  # the minute is over and nothing else was said
    assert len(caplog.records) == 2
    assert caplog.records[-1].getMessage().endswith("busy (2 more like the last in the past minute)")
    rep.report(autos, T0 + timedelta(seconds=300))
    assert len(caplog.records) == 2


# -- third review ---------------------------------------------------------------------------------------------


def test_an_engine_event_problem_clears_once_events_stop_and_ten_minutes_pass(plugin, clock):
    engine = with_fake_engine(plugin)
    engine.explode_on = lambda device_id: True
    plugin.deviceUpdated(dev(5, a=1), dev(5, a=2))
    advance(plugin, clock, 1)
    assert [p["key"] for p in plugin.problems.current()] == ["engine event"]
    engine.explode_on = None
    advance(plugin, clock, 60, 12)  # no events at all: a drain with no failure is a success
    assert plugin.problems.current() == []


def test_a_callback_problem_clears_after_one_success_and_ten_minutes_with_no_more_callbacks(plugin, clock):
    with_fake_engine(plugin)
    broken = types.SimpleNamespace(id=9, name="v")  # no .value
    plugin.variableUpdated(var(9, "0"), broken)
    plugin.variableUpdated(var(9, "0"), var(9, "1"))
    advance(plugin, clock, 60, 5)
    assert [p["key"] for p in plugin.problems.current()] == ["callback variableUpdated"]
    advance(plugin, clock, 60, 7)
    assert plugin.problems.current() == []


def test_another_callback_succeeding_for_ten_minutes_never_clears_a_failing_one(plugin, clock, caplog):
    caplog.set_level(logging.INFO)
    with_fake_engine(plugin)
    plugin.deviceUpdated(dev(5, a=1), types.SimpleNamespace(id=5, name="d", states=None))
    for _ in range(3):
        clock.move(400)
        plugin.variableUpdated(var(9, "0"), var(9, "1"))
        plugin._cycle()
    assert [p["key"] for p in plugin.problems.current()] == ["callback deviceUpdated"]
    assert not any("cleared" in r.getMessage() for r in caplog.records)


def test_after_a_big_set_back_a_busy_loop_still_stamps_arrival_times(plugin, clock):
    engine = with_fake_engine(plugin)
    advance(plugin, clock, 1, 2)
    clock.now -= timedelta(hours=1)
    advance(plugin, clock, 1)  # the pass that notices the set-back
    plugin.deviceUpdated(dev(5, a=1), dev(5, a=2))
    arrival = clock.now
    clock.move(50)  # the loop is busy for 50 seconds
    plugin._cycle()
    assert engine.device_events[-1][2] == arrival


def test_after_a_small_set_back_no_event_is_stamped_later_than_the_tick_that_follows(plugin, clock):
    engine = with_fake_engine(plugin)
    advance(plugin, clock, 1, 2)
    clock.now -= timedelta(minutes=3)
    plugin.deviceUpdated(dev(5, a=1), dev(5, a=2))
    advance(plugin, clock, 1)
    assert engine.device_events[-1][2] <= engine.ticks[-1]
    assert engine.device_events[-1][2] == engine.ticks[-1]  # the engine is handed the earlier time, in order


def test_status_problem_and_failed_file_times_carry_a_utc_offset(plugin, clock):
    engine = with_fake_engine(plugin)
    engine.explode = RuntimeError("tick failed")
    with open(os.path.join(plugin.store.folder, "bad.json"), "w") as handle:
        handle.write("{")
    advance(plugin, clock, 5, 3)
    data = read_status(plugin)
    assert datetime.fromisoformat(data["problems"][0]["since"]).tzinfo is not None
    assert datetime.fromisoformat(data["failed_files"][0]["since"]).tzinfo is not None


def test_shutdown_after_a_startup_that_returned_its_error_does_not_raise_or_log_an_error(indigo, tmp_path, caplog):
    (tmp_path / "Preferences").write_text("a file, not a folder")
    indigo.server.install_folder = str(tmp_path)
    p = plugin_module.Plugin(PLUGIN_ID, "Majordomo", "2026.1.0", {})
    assert p.startup()
    caplog.clear()
    p.shutdown()
    assert error_records(caplog) == []


# -- kept versions of each spec (ADR-0007) -----------------------------------------------------------------------


def versions_dir(plugin, auto_id="ghost"):
    return os.path.join(plugin._prefs_folder, "versions", auto_id)


def kept_texts(plugin, auto_id="ghost"):
    listing = plugin._versions.list(auto_id)
    assert listing.unreadable == []
    return [(v.number, v.source, json.loads(v.text)["then"][0]["log"]) for v in reversed(listing.versions)]


def edit(plugin, stem, log):
    write_spec(plugin, stem, variable_spec(stem, then=[{"log": log}]))


def test_every_successful_load_of_a_new_text_is_a_version_with_source_file(plugin, indigo, clock):
    indigo.add_variable(9, "v", "0")
    edit(plugin, "ghost", "one")
    settle(plugin, clock)
    assert kept_texts(plugin) == [(1, "file", "one")]
    edit(plugin, "ghost", "two")
    settle(plugin, clock)
    assert kept_texts(plugin) == [(1, "file", "one"), (2, "file", "two")]
    assert datetime.fromisoformat(plugin._versions.list("ghost").versions[0].saved_at).utcoffset() is not None


def test_a_touch_and_a_plugin_restart_create_no_version(plugin, indigo, clock):
    indigo.add_variable(9, "v", "0")
    edit(plugin, "ghost", "one")
    settle(plugin, clock)
    path = os.path.join(plugin.store.folder, "ghost.json")
    os.utime(path, (1, 1))  # touched, same text
    settle(plugin, clock)
    again = plugin_module.Plugin(PLUGIN_ID, "Majordomo", "2026.1.0", dict(OLD_BEHAVIOUR))
    again._clock, again._mono = clock, clock.monotonic
    assert again.startup() is None  # the upgrade case: the rule is already there, and loads with its text unchanged
    settle(again, clock)
    assert kept_texts(again) == [(1, "file", "one")]


def test_a_rule_present_before_this_version_first_loads_as_version_one(plugin, indigo, clock):
    indigo.add_variable(9, "v", "0")
    shutil.rmtree(os.path.join(plugin._prefs_folder, "versions"), ignore_errors=True)
    edit(plugin, "ghost", "old rule")
    settle(plugin, clock)
    assert kept_texts(plugin) == [(1, "file", "old rule")]


def test_a_file_that_does_not_load_makes_no_version(plugin, indigo, clock):
    write_spec(plugin, "bad", {"id": "bad"})
    settle(plugin, clock)
    assert not os.path.exists(versions_dir(plugin, "bad"))


def test_a_deleted_rules_versions_are_kept(plugin, indigo, clock):
    indigo.add_variable(9, "v", "0")
    edit(plugin, "ghost", "one")
    settle(plugin, clock)
    os.remove(os.path.join(plugin.store.folder, "ghost.json"))
    advance(plugin, clock, 5, 2)
    assert plugin.store.loaded() == {}
    assert kept_texts(plugin) == [(1, "file", "one")]


def in_versions(path) -> bool:
    """Whether a path is inside a `versions` folder (a whole path component, not part of a test's temporary name)."""
    return "versions" in str(path).split(os.sep)


def block_replace(monkeypatch):
    """Writing a version fails the way a full disk does, for the versions folder only; `monkeypatch.undo()` mends it."""
    import spec_versions
    real = os.replace

    def cannot(src, dst):
        if in_versions(dst):
            raise OSError(28, "No space left on device")
        return real(src, dst)

    monkeypatch.setattr(spec_versions.os, "replace", cannot)


def test_a_version_that_cannot_be_saved_does_not_stop_the_load_and_is_retried_until_it_works(plugin, indigo, clock,
                                                                                            monkeypatch):
    indigo.add_variable(9, "v", "0")
    block_replace(monkeypatch)
    edit(plugin, "ghost", "one")
    settle(plugin, clock)
    assert list(plugin.store.loaded()) == ["ghost"] and "ghost" in plugin._devices.rules  # loaded, and the device made
    problem = [p for p in plugin.problems.current() if p["key"] == "spec versions:ghost"]
    assert len(problem) == 1
    assert "ghost" in problem[0]["message"] and "No space left" in problem[0]["message"]
    assert "latest" in problem[0]["message"]  # says that only the latest unsaved text is held
    monkeypatch.undo()
    advance(plugin, clock, 5)
    assert kept_texts(plugin) == [(1, "file", "one")]
    assert not any(p["key"] == "spec versions:ghost" for p in plugin.problems.current())


def test_only_the_latest_unsaved_text_is_held_and_it_is_what_gets_saved(plugin, indigo, clock, monkeypatch):
    indigo.add_variable(9, "v", "0")
    block_replace(monkeypatch)
    edit(plugin, "ghost", "one")
    settle(plugin, clock)
    edit(plugin, "ghost", "two")
    settle(plugin, clock)
    monkeypatch.undo()
    advance(plugin, clock, 5)
    assert kept_texts(plugin) == [(1, "file", "two")]  # the text in between was not kept, and the problem said so


def test_a_pending_save_is_retried_by_the_loop_not_on_every_pass(plugin, indigo, clock, monkeypatch):
    indigo.add_variable(9, "v", "0")
    block_replace(monkeypatch)
    edit(plugin, "ghost", "one")
    settle(plugin, clock)
    calls = []
    real = plugin._versions.save
    plugin._versions.save = lambda *a, **k: calls.append(a) or real(*a, **k)
    advance(plugin, clock, 0.2, 10)  # two seconds of passes
    assert calls == []
    advance(plugin, clock, 5)
    assert len(calls) == 1


def test_a_pending_save_of_a_deleted_rule_is_still_retried(plugin, indigo, clock, monkeypatch):
    indigo.add_variable(9, "v", "0")
    block_replace(monkeypatch)
    edit(plugin, "ghost", "one")
    settle(plugin, clock)
    os.remove(os.path.join(plugin.store.folder, "ghost.json"))
    advance(plugin, clock, 5, 2)
    monkeypatch.undo()
    advance(plugin, clock, 5)
    assert kept_texts(plugin) == [(1, "file", "one")]


def test_a_failure_in_the_version_save_cannot_stop_the_device_and_the_reverse(plugin, indigo, clock, monkeypatch):
    indigo.add_variable(9, "v", "0")
    accepted = []
    real_accept = plugin._devices.accept
    monkeypatch.setattr(plugin._devices, "accept", lambda spec, text, now: accepted.append(spec["id"]) or
                        real_accept(spec, text, now))

    def bug(*args, **kwargs):
        raise RuntimeError("a bug in the version store")

    monkeypatch.setattr(plugin._versions, "save", bug)
    edit(plugin, "ghost", "one")
    settle(plugin, clock)
    assert accepted == ["ghost"]  # the device side ran although the version side raised something unexpected
    assert any(p["key"] == "spec versions:ghost" for p in plugin.problems.current())
    monkeypatch.undo()
    # and the other way round: the device side raising must not stop the version being saved
    monkeypatch.setattr(plugin._devices, "accept", bug)
    edit(plugin, "other", "x")
    settle(plugin, clock)
    assert kept_texts(plugin, "other") == [(1, "file", "x")]
    assert any(p["key"].startswith("store callback loaded") for p in plugin.problems.current())  # still reported


def test_the_version_folder_being_unlistable_does_not_overwrite_and_is_a_problem(plugin, indigo, clock, monkeypatch):
    indigo.add_variable(9, "v", "0")
    edit(plugin, "ghost", "one")
    settle(plugin, clock)
    import spec_versions

    real = os.listdir

    def cannot(path):
        if in_versions(path):
            raise PermissionError(13, "Permission denied", path)
        return real(path)

    monkeypatch.setattr(spec_versions.os, "listdir", cannot)
    edit(plugin, "ghost", "two")
    settle(plugin, clock)
    assert any(p["key"] == "spec versions:ghost" for p in plugin.problems.current())
    monkeypatch.undo()
    assert kept_texts(plugin)[0] == (1, "file", "one")


# -- the fix round: pending saves, too-large texts, prune problems, shutdown ------------------------------------------


def problem_keys(plugin):
    return {p["key"] for p in plugin.problems.current()}


def test_a_failed_first_save_is_not_retried_before_five_seconds(plugin, indigo, clock, monkeypatch):
    indigo.add_variable(9, "v", "0")
    block_replace(monkeypatch)
    calls = []
    real = plugin._versions.save
    plugin._versions.save = lambda *a, **k: calls.append(a) or real(*a, **k)
    edit(plugin, "ghost", "one")
    settle(plugin, clock)  # the load makes one attempt, and the loop must not repeat it at once
    assert len(calls) == 1
    advance(plugin, clock, 0.2, 20)  # four seconds
    assert len(calls) == 1
    advance(plugin, clock, 1.5)
    assert len(calls) == 2


def test_two_pending_saves_are_both_retried_and_cleared_without_error(plugin, indigo, clock, monkeypatch, caplog):
    indigo.add_variable(9, "v", "0")
    block_replace(monkeypatch)
    edit(plugin, "ghost", "one")
    edit(plugin, "other", "two")
    settle(plugin, clock)
    assert set(plugin._versions_pending) == {"ghost", "other"}
    monkeypatch.undo()
    caplog.clear()
    advance(plugin, clock, 5)
    assert kept_texts(plugin, "ghost") == [(1, "file", "one")] and kept_texts(plugin, "other") == [(1, "file", "two")]
    assert plugin._versions_pending == {}
    assert "retrying kept versions" not in problem_keys(plugin) and error_records(caplog) == []


def test_a_saved_pending_entry_is_gone_and_not_saved_again(plugin, indigo, clock, monkeypatch):
    indigo.add_variable(9, "v", "0")
    block_replace(monkeypatch)
    edit(plugin, "ghost", "one")
    settle(plugin, clock)
    monkeypatch.undo()
    advance(plugin, clock, 5)
    assert plugin._versions_pending == {}

    def fatal(*args, **kwargs):
        raise AssertionError("a save was attempted again")

    plugin._versions.save = fatal
    advance(plugin, clock, 1, 10)
    assert "retrying kept versions" not in problem_keys(plugin)


def test_a_text_too_large_to_keep_is_reported_once_never_retried_and_cleared_by_a_normal_save(plugin, indigo, clock):
    import spec_versions
    indigo.add_variable(9, "v", "0")
    edit(plugin, "ghost", "one")
    settle(plugin, clock)
    plugin._keep_version("ghost", "x" * (spec_versions.MAX_TEXT_CHARS + 1), clock(), "file")
    assert "spec versions:ghost" in problem_keys(plugin) and plugin._versions_pending == {}
    message = next(p["message"] for p in plugin.problems.current() if p["key"] == "spec versions:ghost")
    assert "no version of it is kept" in message and "runs" in message
    assert kept_texts(plugin) == [(1, "file", "one")] and os.listdir(versions_dir(plugin)) == ["000001.json"]

    def fatal(*args, **kwargs):
        raise AssertionError("a save was retried")

    real = plugin._versions.save
    plugin._versions.save = fatal
    advance(plugin, clock, 1, 15)  # well over the retry time
    plugin._versions.save = real
    edit(plugin, "ghost", "two")
    settle(plugin, clock)
    assert kept_texts(plugin) == [(1, "file", "one"), (2, "file", "two")]
    assert "spec versions:ghost" not in problem_keys(plugin)


def block_remove(monkeypatch):
    """Removing a file from the versions folder fails; `monkeypatch.undo()` mends it."""
    import spec_versions
    real = os.remove

    def cannot(path):
        if in_versions(path):
            raise PermissionError(13, "Permission denied", path)
        return real(path)

    monkeypatch.setattr(spec_versions.os, "remove", cannot)


def test_a_prune_that_fails_is_a_problem_and_clears_when_it_works_but_not_for_an_unchanged_text(plugin, indigo, clock,
                                                                                               monkeypatch):
    indigo.add_variable(9, "v", "0")
    block_remove(monkeypatch)
    for i in range(21):
        edit(plugin, "ghost", f"edit number {i}")
        settle(plugin, clock)
    assert "spec versions prune:ghost" in problem_keys(plugin) and "spec versions:ghost" not in problem_keys(plugin)
    plugin._keep_version("ghost", plugin.store.loaded_texts()["ghost"], clock(), "file")  # nothing new to save
    assert "spec versions prune:ghost" in problem_keys(plugin)  # an unchanged text proves nothing about pruning
    monkeypatch.undo()
    edit(plugin, "ghost", "after the fix")
    settle(plugin, clock)
    assert "spec versions prune:ghost" not in problem_keys(plugin)
    assert len(os.listdir(versions_dir(plugin))) == 20


def test_a_versions_folder_that_cannot_be_made_does_not_stop_the_load_and_is_a_problem(plugin, indigo, clock,
                                                                                       tmp_path):
    import spec_versions
    indigo.add_variable(9, "v", "0")
    (tmp_path / "blocker").write_text("a file, not a folder")
    plugin._versions = spec_versions.SpecVersions(str(tmp_path / "blocker" / "versions"))
    edit(plugin, "ghost", "one")
    settle(plugin, clock)
    assert list(plugin.store.loaded()) == ["ghost"] and "spec versions:ghost" in problem_keys(plugin)


def test_shutdown_names_the_rules_whose_latest_text_was_not_kept(plugin, indigo, clock, monkeypatch, caplog):
    indigo.add_variable(9, "v", "0")
    block_replace(monkeypatch)
    edit(plugin, "ghost", "one")
    settle(plugin, clock)
    caplog.clear()
    plugin.shutdown()
    messages = [r.getMessage() for r in error_records(caplog)]
    assert any("ghost" in m and "no version was kept" in m for m in messages)


def test_shutdown_with_nothing_pending_logs_no_error(plugin, indigo, clock, caplog):
    indigo.add_variable(9, "v", "0")
    edit(plugin, "ghost", "one")
    settle(plugin, clock)
    caplog.clear()
    plugin.shutdown()
    assert error_records(caplog) == []
