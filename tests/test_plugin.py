"""Plugin wiring: callbacks, the loop, trace lines, status.json, and the two coffee examples end to end."""

import json
import logging
import os
import shutil
import types
from datetime import datetime, timedelta

import pytest

import plugin as plugin_module
from engine_model import Watched
from engine_trace import Trace

EXAMPLES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "examples")
T0 = datetime(2026, 12, 7, 12, 0, 0)


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now


class FakeEngine:
    def __init__(self, watched):
        self._watched = watched
        self.device_events, self.variable_events, self.ticks = [], [], []
        self.explode = None

    def watched(self):
        return self._watched

    def on_device_state(self, device_id, state, value, now):
        if self.explode:
            raise self.explode
        self.device_events.append((device_id, state, value, now))

    def on_variable(self, variable_id, value, now):
        if self.explode:
            raise self.explode
        self.variable_events.append((variable_id, value, now))

    def tick(self, now):
        if self.explode:
            raise self.explode
        self.ticks.append(now)

    def traces(self, automation_id):
        return []


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def plugin(indigo, tmp_path, clock):
    indigo.server.install_folder = str(tmp_path)
    p = plugin_module.Plugin("com.simons-plugins.indigo-majordomo", "Majordomo", "2026.1.0", {})
    p._clock = clock
    assert p.startup() is None
    return p


def dev(dev_id, **states):
    return types.SimpleNamespace(id=dev_id, name="d", states=states)


def var(var_id, value):
    return types.SimpleNamespace(id=var_id, name="v", value=value)


def with_fake_engine(plugin, watched=None):
    plugin.engine = FakeEngine(watched or Watched(frozenset({(5, "a")}), frozenset({9})))
    plugin._watched = plugin.engine.watched()
    return plugin.engine


def write_example(plugin, name):
    with open(os.path.join(EXAMPLES, name), encoding="utf-8") as handle:
        data = json.load(handle)
    for step in data["then"]:
        step["notify"]["via"] = "log"
    with open(os.path.join(plugin.store.folder, name), "w", encoding="utf-8") as handle:
        json.dump(data, handle)


# -- startup -----------------------------------------------------------------------------------------


def test_startup_subscribes_creates_folder_and_has_no_super_call(plugin, indigo, tmp_path):
    assert indigo.devices.subscribed and indigo.variables.subscribed
    folder = tmp_path / "Preferences" / "Plugins" / "com.simons-plugins.indigo-majordomo" / "automations"
    assert folder.is_dir()


def test_startup_returns_a_message_when_the_folder_cannot_be_made(indigo, tmp_path):
    (tmp_path / "Preferences").write_text("a file, not a folder")
    indigo.server.install_folder = str(tmp_path)
    p = plugin_module.Plugin("com.simons-plugins.indigo-majordomo", "Majordomo", "2026.1.0", {})
    assert "automations folder" in p.startup()


# -- callbacks -----------------------------------------------------------------------------------------


def test_device_updated_forwards_only_watched_states_that_changed(plugin):
    engine = with_fake_engine(plugin)
    plugin.deviceUpdated(dev(5, a=1, b=1), dev(5, a=2, b=2))  # a watched and changed; b not watched
    plugin.deviceUpdated(dev(5, a=2), dev(5, a=2))  # watched, unchanged
    plugin.deviceUpdated(dev(6, a=1), dev(6, a=2))  # another device with a state of the same name
    plugin.deviceUpdated(dev(5, a=1), dev(5, b=2))  # watched state absent from the new device
    assert engine.device_events == [(5, "a", 2, T0)]
    assert plugin.base_calls == ["deviceUpdated"] * 4  # the base implementation is always called


def test_device_updated_state_new_on_the_device_counts_as_changed(plugin):
    engine = with_fake_engine(plugin)
    plugin.deviceUpdated(dev(5), dev(5, a=3))
    assert [e[:3] for e in engine.device_events] == [(5, "a", 3)]


def test_variable_updated_forwards_only_watched_changed_variables(plugin):
    engine = with_fake_engine(plugin)
    plugin.variableUpdated(var(9, "x"), var(9, "y"))
    plugin.variableUpdated(var(9, "y"), var(9, "y"))
    plugin.variableUpdated(var(8, "x"), var(8, "y"))
    assert engine.variable_events == [(9, "y", T0)]
    assert plugin.base_calls == ["variableUpdated"] * 3


def test_callbacks_before_the_first_scan_are_ignored(indigo):
    p = plugin_module.Plugin("x", "Majordomo", "1", {})
    p.deviceUpdated(dev(5, a=1), dev(5, a=2))
    p.variableUpdated(var(9, "a"), var(9, "b"))


def test_exception_inside_the_engine_does_not_propagate_and_is_logged(plugin, caplog):
    engine = with_fake_engine(plugin)
    engine.explode = RuntimeError("engine blew up")
    plugin.deviceUpdated(dev(5, a=1), dev(5, a=2))
    plugin.variableUpdated(var(9, "x"), var(9, "y"))
    messages = [r for r in caplog.records if r.exc_info]
    assert len(messages) == 2 and "engine blew up" in str(messages[0].exc_info[1])


def test_base_implementation_that_raises_is_logged_and_forwarding_still_happens(plugin, caplog):
    engine = with_fake_engine(plugin)

    def boom(self, a, b):
        raise RuntimeError("base failed")

    plugin_module.indigo.PluginBase.deviceUpdated, saved = boom, plugin_module.indigo.PluginBase.deviceUpdated
    try:
        plugin.deviceUpdated(dev(5, a=1), dev(5, a=2))
    finally:
        plugin_module.indigo.PluginBase.deviceUpdated = saved
    assert engine.device_events and any(r.exc_info for r in caplog.records)


# -- the loop ----------------------------------------------------------------------------------------------


def test_loop_survives_a_failing_tick_and_still_scans_and_writes_status(plugin, caplog, clock):
    engine = with_fake_engine(plugin)
    engine.explode = RuntimeError("tick failed")
    scans = []
    plugin.store.rescan = lambda: scans.append(1)
    plugin._cycle()
    assert scans == [1] and any(r.exc_info for r in caplog.records)
    clock.now += timedelta(seconds=1)
    plugin._cycle()
    assert scans == [1]  # not due again yet, and nothing raised


def test_run_concurrent_thread_loops_until_stopped(plugin):
    engine = with_fake_engine(plugin)
    calls = []

    def sleep(seconds):
        calls.append(seconds)
        if len(calls) == 3:
            raise plugin.StopThread()

    plugin.sleep = sleep
    plugin.runConcurrentThread()
    assert calls == [1, 1, 1] and len(engine.ticks) == 3


def test_a_failing_rescan_does_not_stop_the_tick_or_the_loop(plugin, caplog):
    engine = with_fake_engine(plugin)

    def boom():
        raise RuntimeError("scan failed")

    plugin.store.rescan = boom
    plugin._cycle()
    assert len(engine.ticks) == 1 and any("scan failed" in str(r.exc_info[1]) for r in caplog.records if r.exc_info)


def test_rescan_runs_every_five_seconds_not_every_cycle(plugin, clock):
    with_fake_engine(plugin)
    scans = []
    plugin.store.rescan = lambda: scans.append(clock.now)
    for _ in range(11):
        plugin._cycle()
        clock.now += timedelta(seconds=1)
    assert scans == [T0, T0 + timedelta(seconds=5), T0 + timedelta(seconds=10)]


def test_engine_calls_take_now_inside_the_plugin_lock(plugin, clock):
    engine = with_fake_engine(plugin)
    seen = []
    clock_now = clock.__call__

    def locked_clock():
        seen.append(plugin._lock.locked())
        return clock_now()

    plugin._clock = locked_clock
    plugin._with_now(engine.tick)
    assert seen == [True]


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


# -- status.json --------------------------------------------------------------------------------------------------


def status_path(plugin):
    return os.path.join(plugin._prefs_folder, "status.json")


def test_status_json_is_valid_atomic_and_lists_failed_files(plugin, indigo, clock, monkeypatch):
    indigo.add_device(5, "Dev", temp=1)
    shutil.copy(os.path.join(EXAMPLES, "freezer-too-warm.json"), plugin.store.folder)
    with open(os.path.join(plugin.store.folder, "broken.json"), "w") as handle:
        handle.write('{"id": "broken"')
    replaced = []
    real_replace = os.replace

    def spy(src, dst):
        replaced.append((src, dst, os.path.exists(src)))
        real_replace(src, dst)

    monkeypatch.setattr(plugin_module.os, "replace", spy)
    plugin._cycle()
    with open(status_path(plugin), encoding="utf-8") as handle:
        data = json.load(handle)
    assert replaced == [(status_path(plugin) + ".tmp", status_path(plugin), True)]
    assert not os.path.exists(status_path(plugin) + ".tmp")
    assert [f["file"] for f in data["failed_files"]] == sorted(
        f["file"] for f in data["failed_files"]) and "broken.json" in [f["file"] for f in data["failed_files"]]
    broken = next(f for f in data["failed_files"] if f["file"] == "broken.json")
    assert broken["problems"][0]["path"] and broken["problems"][0]["message"]


def test_status_is_written_at_most_every_five_seconds_and_only_when_it_changed(plugin, clock, monkeypatch):
    writes = []
    real_replace = os.replace
    monkeypatch.setattr(plugin_module.os, "replace", lambda src, dst: (writes.append(dst), real_replace(src, dst)))
    plugin._cycle()
    assert len(writes) == 1
    with open(os.path.join(plugin.store.folder, "broken.json"), "w") as handle:
        handle.write("{")
    clock.now += timedelta(seconds=1)
    plugin._cycle()
    assert len(writes) == 1  # changed, but not due yet
    clock.now += timedelta(seconds=5)
    plugin._cycle()
    assert len(writes) == 2
    clock.now += timedelta(seconds=5)
    plugin._cycle()
    assert len(writes) == 2  # due, but unchanged


# -- end to end -----------------------------------------------------------------------------------------------------


def test_coffee_examples_end_to_end(plugin, indigo, clock):
    indigo.add_device(542294765, "Lelit Bianca monitor", tankPercentUsed=65, pumpSecondsSinceRefill=120)
    write_example(plugin, "coffee-tank-low.json")
    write_example(plugin, "coffee-tank-refilled.json")
    plugin._rescan()
    assert sorted(plugin.store.loaded()) == ["coffee-tank-low", "coffee-tank-refilled"]
    assert plugin._watched.device_states == {(542294765, "tankPercentUsed"), (542294765, "pumpSecondsSinceRefill")}

    def update(before, after):
        clock.now += timedelta(seconds=1)
        plugin.deviceUpdated(dev(542294765, **before), dev(542294765, **after))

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
    plugin._cycle()
    with open(status_path(plugin), encoding="utf-8") as handle:
        status = json.load(handle)
    assert status["automations"]["coffee-tank-low"]["traces"][-1]["outcome"] == "ran"
    assert status["automations"]["coffee-tank-low"]["file"] == "coffee-tank-low.json"
