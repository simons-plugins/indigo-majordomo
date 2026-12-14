"""The explain action (dry run): that it acts on nothing, changes nothing, fails honestly and says what it read."""

import json
import types
from datetime import datetime

import pytest

import explain as explain_module
from bridge_check import assert_envelope
from conftest import COMMANDS, FakeDict, FakePlugin
from engine_conditions import evaluate
from indigo_world import IndigoReader, IndigoWorld
from test_agent_actions import Explodes, call, loaded, start_with_files, variable_spec  # noqa: F401
from test_plugin import PLUGIN_ID, advance, clock, plugin, settle, write_spec  # noqa: F401

LAMP = {"id": 5, "name": "Lamp"}
HEAT = {"id": 6, "name": "Heat"}
VAR = {"id": 9, "name": "v"}


def full_spec(stem="full", **changes):
    spec = {
        "id": stem, "name": "Full",
        "when": [{"device": LAMP, "state": "brightnessLevel", "above": 50},
                 {"variable": VAR, "becomes": "on", "for": "5m"},
                 {"time": "23:00"}, {"time": "sunset-20m"}, {"every": "10m"}],
        "if": [{"device": LAMP, "state": "onState", "equals": False},
               {"any": [{"variable": VAR, "equals": "x"}, {"not": {"sun": "up"}}]},
               {"after": "22:00", "before": "06:00"}],
        "then": [{"device": LAMP, "turn": "on"}, {"device": LAMP, "brightness": 40},
                 {"device": HEAT, "heat_setpoint": 20}, {"device": HEAT, "cool_setpoint": 25},
                 {"variable": VAR, "set": "done"}, {"action_group": {"id": 3, "name": "Ag"}},
                 {"plugin_action": {"plugin_id": "com.x.y", "action_id": "go", "props": {"a": 1}}},
                 {"delay": "30s"}, {"log": "hello"}, {"notify": {"message": "hi", "via": "log"}}]}
    spec.update(changes)
    return spec


@pytest.fixture
def world(loaded, indigo):
    """`loaded`, plus a lamp with states, a thermostat, an action group and a plugin, as full_spec needs."""
    indigo.add_device(5, "Lamp", brightnessLevel=30, onState=False)
    indigo.add_device(6, "Heat", kind="thermostat", temp=1)
    indigo.actionGroups[3] = types.SimpleNamespace(id=3, name="Ag")
    indigo.server.plugins["com.x.y"] = FakePlugin(installed=True, enabled=True)
    return loaded


def explain(plugin, indigo, **kwargs):
    kwargs = {k: (json.dumps(v) if isinstance(v, (dict, list)) and k in ("spec", "assume") else v)
              for k, v in kwargs.items()}
    return call(plugin, indigo, "explain", **kwargs)


def ok(plugin, indigo, **kwargs):
    reply = assert_envelope(explain(plugin, indigo, **kwargs), True)
    for key in ("whenJson", "conditionsJson", "stepsJson"):
        json.loads(reply[key])
    return reply


def fails(plugin, indigo, fragment, **kwargs):
    reply = assert_envelope(explain(plugin, indigo, **kwargs), False)
    assert fragment in reply["error"], reply["error"]
    return reply


def whens(reply):
    return json.loads(reply["whenJson"])


def tree(reply):
    return json.loads(reply["conditionsJson"])


def fingerprint(plugin):
    """Everything the engine remembers: triggers' state, traces, run counts, loaded specs."""
    out = {}
    for auto_id, auto in plugin.engine._autos.items():
        out[auto_id] = (auto.tripped, list(auto.starts), auto.current, list(auto.queue),
                        [(type(t).__name__, sorted((k, repr(v)) for k, v in vars(t).items())) for t in auto.triggers],
                        [t.to_dict() for t in plugin.engine.traces(auto_id)], plugin.engine.summary(auto_id))
    return repr((out, sorted(plugin.store.loaded()), plugin.store.loaded_texts()))


def load_full(world, clock):
    write_spec(world, "full", full_spec())
    settle(world, clock)


# -- it never acts -------------------------------------------------------------------------------------------------


def break_every_command(indigo):
    for namespace, names in COMMANDS.items():
        for name in names:
            indigo.fail[f"{namespace}.{name}"] = AssertionError("explain commanded a device")


@pytest.mark.parametrize("mode", ["spec", "id"])
def test_explain_never_acts_over_every_step_type(world, indigo, clock, mode):
    if mode == "id":
        load_full(world, clock)
        kwargs = {"id": "full"}
    else:
        kwargs = {"spec": full_spec()}
    indigo.calls.clear()
    break_every_command(indigo)
    reply = ok(world, indigo, **kwargs)
    assert indigo.calls == [] and indigo.server.logged == []
    assert indigo.server.plugins["com.x.y"].actions == []
    assert [s["kind"] for s in json.loads(reply["stepsJson"])] == [
        "turn", "brightness", "heat_setpoint", "cool_setpoint", "variable", "action_group", "plugin_action", "delay",
        "log", "notify"]


def test_the_world_explain_reads_through_cannot_execute_anything(indigo):
    assert not hasattr(IndigoReader(indigo), "execute") and hasattr(IndigoWorld(indigo), "execute")
    assert not hasattr(explain_module.ExplainWorld(IndigoReader(indigo)), "execute")


def test_the_steps_are_described_in_order_and_run_only_when_the_conditions_pass(world, indigo):
    passing = ok(world, indigo, spec=full_spec(), at="2026-12-07T23:00")
    steps = json.loads(passing["stepsJson"])
    assert [s["index"] for s in steps] == list(range(10))
    assert steps[0]["description"] == "turn on device 'Lamp' (5)"
    assert steps[7]["description"].startswith("wait 30s") and "ask plugin 'com.x.y'" in steps[6]["description"]
    assert passing["verdict"] == "true" and passing["wouldAct"] is True and passing["outcome"] == "would_run"
    assert all(s["wouldRun"] for s in steps)
    failing = ok(world, indigo, spec=full_spec(), at="2026-12-07T12:00")
    assert failing["wouldAct"] is False and not any(s["wouldRun"] for s in json.loads(failing["stepsJson"]))
    assert len(json.loads(failing["stepsJson"])) == 10  # still described


# -- it never changes anything ---------------------------------------------------------------------------------------


def test_explain_changes_no_engine_state_baselines_traces_or_counts(world, indigo, clock):
    load_full(world, clock)
    world.variableUpdated(types.SimpleNamespace(id=9, value="old"), types.SimpleNamespace(id=9, value="x"))
    advance(world, clock, 1)
    before = fingerprint(world)
    queued = world._queue.qsize()
    for kwargs in ({"id": "full"}, {"id": "full", "at": "2026-12-07T23:00"},
                   {"spec": full_spec("other"), "assume": {"variables": [{"variable": VAR, "value": "zzz"}]}}):
        ok(world, indigo, **kwargs)
    assert fingerprint(world) == before and world._queue.qsize() == queued
    assert "other" not in world.engine._autos


def test_explain_answers_from_the_snapshot_and_never_calls_the_engine_or_the_store(world, indigo, clock):
    load_full(world, clock)
    world.engine, world.store = Explodes(), Explodes()
    ok(world, indigo, id="full")
    ok(world, indigo, spec=full_spec("other"))


def test_assumptions_are_marked_assumed_and_written_nowhere(world, indigo):
    assume = {"devices": [{"device": LAMP, "state": "onState", "value": True}],
              "variables": [{"variable": {"id": 9}, "value": "y"}]}
    reply = ok(world, indigo, spec=full_spec(), assume=assume, at="2026-12-07T23:00")
    by_key = {(i["kind"], i["id"], i["state"]): i for i in reply["inputs"]}
    assert by_key[("device", 5, "onState")]["source"] == "assumed"
    assert by_key[("device", 5, "onState")]["valueJson"] == "true"
    assert by_key[("variable", 9, "")]["source"] == "assumed" and by_key[("variable", 9, "")]["valueJson"] == '"y"'
    assert by_key[("device", 5, "brightnessLevel")]["source"] == "live"
    first = tree(reply)["children"][0]
    assert first["source"] == "assumed" and first["observed"] is True and first["verdict"] == "false"
    assert reply["verdict"] == "false" and reply["wouldAct"] is False
    assert whens(reply)[1]["source"] == "assumed" and whens(reply)[0]["source"] == "live"
    # nothing was written: the live objects, the command log
    assert indigo.variables[9].value == "x" and indigo.devices[5].states["onState"] is False and indigo.calls == []
    again = ok(world, indigo, spec=full_spec(), at="2026-12-07T23:00")  # a later call sees live values only
    assert {(i["kind"], i["id"], i["state"]): i["source"] for i in again["inputs"]}[("variable", 9, "")] == "live"


def test_an_assumption_stands_in_for_a_live_value_that_could_not_be_read(world, indigo, clock):
    load_full(world, clock)
    del indigo.devices[5]
    unread = ok(world, indigo, id="full", at="2026-12-07T23:00")
    assert unread["verdict"] == "unknown"
    assumed = ok(world, indigo, id="full", at="2026-12-07T23:00",
                 assume={"devices": [{"device": LAMP, "state": "onState", "value": False},
                                     {"device": LAMP, "state": "brightnessLevel", "value": 10}]})
    assert assumed["verdict"] == "true" and assumed["wouldAct"] is True
    assert all(i["source"] == "assumed" for i in assumed["inputs"] if i["kind"] == "device")


# -- unreadable is unknown ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("how", ["missing", "lookup_failed", "disabled", "error_state", "no_such_state"])
def test_an_unreadable_device_is_unknown_not_false_and_the_automation_would_not_act(world, indigo, clock, how):
    load_full(world, clock)
    if how == "missing":
        del indigo.devices[5]
    elif how == "lookup_failed":
        indigo.devices.broken.add(5)
    elif how == "disabled":
        indigo.devices[5].enabled = False
    elif how == "error_state":
        indigo.devices[5].errorState = "offline"
    else:
        del indigo.devices[5].states._data["onState"]
    reply = ok(world, indigo, id="full", at="2026-12-07T23:00")
    node = tree(reply)["children"][0]
    assert node["verdict"] == "unknown" and "observed" not in node and node["reason"].startswith("cannot read")
    assert node["source"] == "unreadable"
    assert reply["verdict"] == "unknown" and reply["wouldAct"] is False and reply["outcome"] == "conditions_unknown"
    assert "would not act" in reply["summary"]
    bad = [i for i in reply["inputs"] if i["kind"] == "device" and i["state"] == "onState"][0]
    assert bad["source"] == "unreadable" and bad["valueJson"] == "" and bad["reason"]
    assert {"missing": "does not exist", "lookup_failed": "lookup of device 5 failed",
            "disabled": "disabled", "error_state": "error state", "no_such_state": "no state"}[how] in bad["reason"]


def test_a_failed_lookup_is_never_reported_as_a_value(world, indigo, clock):
    load_full(world, clock)
    indigo.variables.broken.add(9)
    reply = ok(world, indigo, id="full", at="2026-12-07T23:00")
    var_input = [i for i in reply["inputs"] if i["kind"] == "variable"][0]
    assert var_input["source"] == "unreadable" and "lookup of variable 9 failed" in var_input["reason"]
    when_var = whens(reply)[1]
    assert when_var["source"] == "unreadable" and when_var["value"] is None and when_var["holdsNow"] == "unknown"


def test_unreadable_sun_times_make_sun_and_window_conditions_unknown_and_the_next_time_unknown(world, indigo):
    indigo.server.sun_error = RuntimeError("no sun")
    reply = ok(world, indigo, spec=full_spec(), at="2026-12-07T23:00")
    sun_node = tree(reply)["children"][1]["children"][1]["children"][0]
    assert sun_node["kind"] == "sun" and sun_node["verdict"] == "unknown"
    assert "cannot read sun times" in sun_node["reason"]
    sunset_when = whens(reply)[3]
    assert sunset_when["nextFire"] == "" and "no sun" in sunset_when["reason"]
    assert any(i["kind"] == "sun" and i["source"] == "unreadable" for i in reply["inputs"])
    assert whens(reply)[2]["nextFire"] == "2026-12-08T23:00:00"  # a clock time needs no sun


# -- the clock ---------------------------------------------------------------------------------------------------------------


def test_at_changes_the_window_and_sun_conditions(world, indigo):
    spec = variable_spec("fresh")
    spec["if"] = [{"after": "22:00", "before": "06:00"}, {"sun": "down"}]
    night = ok(world, indigo, spec=spec, at="2026-12-07T23:00")
    noon = ok(world, indigo, spec=spec, at="2026-12-07T12:00")
    assert [c["verdict"] for c in tree(night)["children"]] == ["true", "true"] and night["wouldAct"] is True
    assert [c["verdict"] for c in tree(noon)["children"]] == ["false", "false"] and noon["wouldAct"] is False
    assert night["at"] == "2026-12-07T23:00:00" and night["atAssumed"] is True


def test_the_default_is_the_plugins_clock_and_is_not_marked_assumed(world, indigo, clock):
    reply = ok(world, indigo, spec=full_spec())
    assert reply["at"] == clock.now.isoformat() and reply["atAssumed"] is False
    clock.move(3600)
    assert ok(world, indigo, spec=full_spec())["at"] == clock.now.isoformat()


@pytest.mark.parametrize("at, clock_time, sunset", [
    ("2026-12-07T12:00", "2026-12-07T23:00:00", "2026-12-07T15:40:00"),
    ("2026-12-07T23:00", "2026-12-08T23:00:00", "2026-12-08T15:40:00"),  # at the time exactly: the next one
    ("2026-12-07 15:59", "2026-12-07T23:00:00", "2026-12-08T15:40:00"),
    ("23:30", "2026-12-08T23:00:00", "2026-12-08T15:40:00")])
def test_at_moves_the_next_time_a_time_clause_would_fire(world, indigo, at, clock_time, sunset):
    w = whens(ok(world, indigo, spec=full_spec(), at=at))
    assert w[2]["nextFire"] == clock_time and w[3]["nextFire"] == sunset and w[2]["kind"] == "time"


def test_an_interval_gives_no_invented_next_time(world, indigo):
    interval = whens(ok(world, indigo, spec=full_spec()))[4]
    assert interval["kind"] == "interval" and interval["nextFire"] == "" and "engine state" in interval["fires"]


@pytest.mark.parametrize("at", ["2026-12-07T23:00:00+00:00", "2026-12-07T23:00:00Z", "2026-12-07 23:00:30", "07:05"])
def test_at_accepts_these_forms(world, indigo, at):
    assert ok(world, indigo, spec=full_spec(), at=at)["at"]


@pytest.mark.parametrize("at", ["tomorrow", "2026-12-07", "2026-13-01T10:00", "2026-02-30T10:00", "25:00", "23:61",
                                "12/07/2026 10:00", "x" * 80, "2026-12-07T23:00+1"])
def test_a_bad_at_is_refused_precisely(world, indigo, at):
    reply = fails(world, indigo, "prop 'at'", spec=full_spec(), at=at)
    assert "use" in reply["error"] and reply["verdict"] == "" and reply["whenJson"] == "[]"


def test_at_given_as_a_number_is_refused(world, indigo):
    fails(world, indigo, "must be text", spec=full_spec(), at=5)


# -- the when clauses are edge based ----------------------------------------------------------------------------------------


ALLOWED_WHEN_KEYS = {
    "device": {"index", "kind", "edgeTriggered", "watches", "comparison", "target", "forDuration", "fires", "holdsNow",
               "source", "value", "reason", "note"},
    "variable": {"index", "kind", "edgeTriggered", "watches", "comparison", "target", "forDuration", "fires",
                 "holdsNow", "source", "value", "reason", "note"},
    "time": {"index", "kind", "edgeTriggered", "watches", "nextFire", "reason", "fires", "nextCalendarFire",
             "nextCalendarFireReason"},
    "interval": {"index", "kind", "edgeTriggered", "watches", "nextFire", "reason", "fires"}}


def assert_edge_only(reply):
    """Structure, not wording: a `when` item only has the fields below, so none can claim it fires at `at`; each
    says what change would fire it, and the verdict is only about the conditions."""
    import re
    for item in whens(reply):
        assert set(item) <= ALLOWED_WHEN_KEYS[item["kind"]], sorted(set(item) - ALLOWED_WHEN_KEYS[item["kind"]])
        assert item["edgeTriggered"] is True and re.match(r"fires (on|once a day|every) ", item["fires"])
        if item["kind"] in ("device", "variable"):
            assert "the value being at some level does not fire it" in item["fires"]
            assert item["holdsNow"] in ("true", "false", "unknown", "not applicable")
        assert set(item) - {"nextFire"} >= {"fires"} and item.get("nextFire", "") != reply["at"]
    assert "about the conditions only" in reply["summary"] and "whenJson says what would fire" in reply["summary"]


@pytest.mark.parametrize("brightness, holds", [(30, "false"), (80, "true")])
def test_a_state_trigger_says_what_change_would_fire_it_and_never_that_it_fires_now(world, indigo, brightness, holds):
    indigo.devices[5].states = FakeDict({"brightnessLevel": brightness, "onState": False})
    reply = ok(world, indigo, spec=full_spec())
    device_when, variable_when = whens(reply)[:2]
    assert device_when["holdsNow"] == holds and device_when["value"] == brightness and device_when["source"] == "live"
    assert device_when["fires"].startswith("fires on the value crossing from at or below 50 to above 50")
    assert "does not fire it" in device_when["fires"] and device_when["edgeTriggered"] is True
    assert "staying that way for 5m" in variable_when["fires"]
    if holds == "true":
        assert "fires only after the value stops holding" in device_when["note"]
    assert_edge_only(reply)


def test_the_comparisons_are_each_described_as_a_change(world, indigo):
    spec = variable_spec("fresh")
    spec["when"] = [{"device": LAMP, "state": "brightnessLevel", op: 50}
                    for op in ("above", "below", "at_least", "at_most")]
    spec["when"] += [{"device": LAMP, "state": "onState", "becomes": False},
                     {"device": LAMP, "state": "onState", "changes": True}]
    got = whens(ok(world, indigo, spec=spec))
    fires = [w["fires"] for w in got]
    assert "from at or below 50 to above 50" in fires[0] and "from at or above 50 to below 50" in fires[1]
    assert "from below 50 to at or above 50" in fires[2] and "from above 50 to at or below 50" in fires[3]
    assert "from something other than false to false" in fires[4] and "to a different value" in fires[5]
    assert got[5]["holdsNow"] == "not applicable"


def test_a_value_that_is_not_a_number_is_said_not_compared(world, indigo):
    indigo.devices[5].states = FakeDict({"brightnessLevel": "high", "onState": False})
    first = whens(ok(world, indigo, spec=full_spec()))[0]
    assert first["holdsNow"] == "unknown" and "not a number" in first["reason"]


# -- the if tree is the engine's ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("on, var, at", [(False, "x", "23:00"), (True, "x", "23:00"), (False, "q", "12:00"),
                                          (False, "q", "23:00")])
def test_the_verdict_is_what_the_engines_own_evaluation_gives(world, indigo, on, var, at):
    indigo.devices[5].states = FakeDict({"brightnessLevel": 1, "onState": on})
    indigo.variables[9].value = var
    reply = ok(world, indigo, spec=full_spec(), at=at)
    when = explain_module.parse_at(at, datetime(2026, 12, 7, 12, 0))
    expected, expected_tree = evaluate(full_spec()["if"], IndigoWorld(indigo), when)
    assert reply["verdict"] == expected and tree(reply)["verdict"] == expected
    assert [c["verdict"] for c in tree(reply)["children"]] == [c["verdict"] for c in expected_tree["children"]]


def test_the_tree_mirrors_the_spec_with_paths_and_per_node_values(world, indigo):
    reply = ok(world, indigo, spec=full_spec(), at="23:00")
    root = tree(reply)
    assert root["path"] == "if" and [c["path"] for c in root["children"]] == ["if[0]", "if[1]", "if[2]"]
    any_node = root["children"][1]
    assert [c["path"] for c in any_node["children"]] == ["if[1].any[0]", "if[1].any[1]"]
    assert any_node["children"][1]["children"][0]["path"] == "if[1].any[1].not"
    assert root["children"][0]["observed"] is False and root["children"][0]["source"] == "live"
    assert root["children"][2]["source"] == "clock"


def test_no_conditions_is_true_and_says_so(world, indigo):
    reply = ok(world, indigo, spec=variable_spec("fresh"))
    assert reply["verdict"] == "true" and tree(reply)["detail"] == "no conditions" and reply["wouldAct"] is True


# -- loaded automations: disabled, tripped, the snapshot -------------------------------------------------------------------


@pytest.mark.parametrize("flag", [True, False])
def test_a_spec_with_an_enabled_key_is_refused_as_an_unknown_key(world, indigo, clock, flag):
    reply = fails(world, indigo, "the spec has 1 problem", spec=dict(variable_spec("off"), enabled=flag))
    assert reply["problems"][0]["path"] == "enabled" and "unknown key 'enabled'" in reply["problems"][0]["message"]


def test_an_explain_reply_carries_no_enabled_key(world, indigo, clock):
    for kwargs in ({"id": "a"}, {"spec": variable_spec("fresh")}):
        assert "enabled" not in ok(world, indigo, **kwargs)


def test_a_tripped_automation_would_not_act(world, indigo, clock):
    world.engine._autos["a"].tripped = True
    advance(world, clock, 1)
    reply = ok(world, indigo, id="a")
    assert reply["tripped"] is True and reply["wouldAct"] is False and reply["outcome"] == "tripped"


def test_a_loaded_automation_carries_the_snapshot_fields_and_a_spec_does_not(world, indigo, clock):
    reply = ok(world, indigo, id="a")
    assert reply["source"] == "loaded" and reply["id"] == "a" and reply["name"] == "A"
    assert reply["snapshotAt"] and reply["startedAt"] and reply["stale"] is False
    clock.mono += 31
    assert ok(world, indigo, id="a")["stale"] is True
    spec = ok(world, indigo, spec=variable_spec("fresh"))
    assert spec["source"] == "spec" and spec["snapshotAt"] == "" and spec["id"] == "fresh"


# -- bad calls ----------------------------------------------------------------------------------------------------------------------


def test_exactly_one_of_id_and_spec(world, indigo):
    fails(world, indigo, "both were given", id="a", spec=full_spec())
    fails(world, indigo, "neither was given")
    fails(world, indigo, "neither was given", id="", spec="")
    fails(world, indigo, "neither was given", at="23:00")


def test_an_unknown_id_names_the_loaded_ones(world, indigo):
    reply = fails(world, indigo, "no automation with id 'nope' is loaded", id="nope")
    assert "123, a" in reply["error"]


def test_an_id_that_is_not_text_is_refused(world, indigo):
    fails(world, indigo, "must be text", id=5)


def test_an_oversize_spec_is_refused_with_the_limit(world, indigo):
    fails(world, indigo, "too large", spec=json.dumps(variable_spec("fresh", then=[{"log": "x" * 300_000}])))


def test_an_oversize_assume_is_refused(world, indigo):
    fails(world, indigo, "limit is 65536", spec=full_spec(), assume=json.dumps({"devices": "x" * 70_000}))


@pytest.mark.parametrize("assume, fragment", [
    ("{not json", "not valid JSON"), ("[]", "assume must be an object"), ("{}", "lists no values"),
    ('{"devices": []}', "lists no values"), ('{"devs": []}', "unknown key 'devs'"),
    ('{"devices": {}}', "must be a list"),
    ('{"devices": [{"device": {"id": 5}, "state": "s"}]}', "needs the key 'value'"),
    ('{"devices": [{"device": {"id": true}, "state": "s", "value": 1}]}', "positive whole number"),
    ('{"devices": [{"device": {"id": 5, "x": 1}, "state": "s", "value": 1}]}', "must be {"),
    ('{"devices": [{"device": 5, "state": "s", "value": 1}]}', "must be {"),
    ('{"devices": [{"device": {"id": 5}, "state": "s", "value": null}]}', "assume.devices[0].value"),
    ('{"devices": [{"device": {"id": 5}, "state": "s", "value": [1]}]}', "assume.devices[0].value"),
    ('{"devices": [{"device": {"id": 5}, "state": "s", "value": 1, "extra": 1}]}', "unknown key 'extra'"),
    ('{"devices": [{"device": {"id": 5}, "state": "s", "value": 1}, {"device": {"id": 5}, "state": "s", "value": 2}]}',
     "a second time"),
    ('{"variables": [{"variable": {"id": 9}, "value": 5}]}', 'write "5", not 5'),
    ('{"variables": [{"variable": {"id": 0}, "value": "5"}]}', "positive whole number"),
    ('{"variables": [{"variable": {"id": 9}, "value": "a"}, {"variable": {"id": 9}, "value": "b"}]}',
     "a second time")])
def test_a_bad_assume_is_refused_precisely(world, indigo, assume, fragment):
    reply = fails(world, indigo, "assume", spec=full_spec(), assume=assume)
    assert fragment in reply["error"]
    assert reply["verdict"] == "" and reply["inputs"] == []


def test_an_invalid_spec_is_refused_with_its_problems_and_no_partial_explanation(world, indigo):
    reply = fails(world, indigo, "cannot be explained", spec=json.dumps({"id": "x", "bogus": 1}))
    assert reply["problemCount"] == len(reply["problems"]) >= 2
    assert all(set(p) == {"path", "kind", "message"} for p in reply["problems"])
    assert reply["verdict"] == "" and reply["stepsJson"] == "[]" and reply["whenJson"] == "[]"
    assert reply["inputs"] == []


def test_a_spec_whose_reference_is_missing_or_unlookable_is_refused_like_validate(world, indigo):
    missing = fails(world, indigo, "cannot be explained", spec=variable_spec("fresh", var_id=77))
    assert [p["kind"] for p in missing["problems"]] == ["not_found"]
    indigo.variables.broken.add(9)
    broken = fails(world, indigo, "cannot be explained", spec=variable_spec("fresh"))
    assert [p["kind"] for p in broken["problems"]] == ["lookup_failed"]


def test_a_spec_that_is_not_json_or_not_text_is_refused(world, indigo):
    fails(world, indigo, "not valid JSON", spec="{nope")
    reply = assert_envelope(world._agent.run("explain", {"spec": variable_spec("fresh")}), False)
    assert "must be text" in reply["error"]


# -- not ready --------------------------------------------------------------------------------------------------------------------


def test_an_id_before_the_first_snapshot_is_not_answered_with_nothing(plugin, indigo):
    indigo.add_variable(9, "v", "x")
    assert plugin._snapshot is None
    assert "not an empty list" in fails(plugin, indigo, "first snapshot", id="a")["error"]
    assert ok(plugin, indigo, spec=variable_spec("fresh"))["source"] == "spec"  # a spec needs no loaded automation


def test_an_id_while_files_are_still_loading_says_so(indigo, tmp_path, clock):
    p = start_with_files(indigo, tmp_path, clock)
    advance(p, clock, 0.2)
    fails(p, indigo, "still loading 2 files; try again in a few seconds", id="porch")
    assert ok(p, indigo, spec=variable_spec("fresh"))["verdict"] == "true"
    advance(p, clock, 5)
    assert ok(p, indigo, id="porch")["id"] == "porch"


def test_a_plugin_that_failed_to_start_answers_with_a_failure(indigo, tmp_path):
    import plugin as plugin_module
    (tmp_path / "Preferences").write_text("a file, not a folder")
    indigo.server.install_folder = str(tmp_path)
    p = plugin_module.Plugin(PLUGIN_ID, "Majordomo", "2026.3.0", {})
    assert p.startup()
    assert "still starting, or failed to start" in assert_envelope(explain(p, indigo, id="a"), False)["error"]


def test_an_agent_without_a_reader_refuses_rather_than_guessing(world, indigo):
    world._agent._reader_factory = None
    fails(world, indigo, "no way to read Indigo", id="a")


# -- the reply -------------------------------------------------------------------------------------------------------------------------


def test_every_reply_passes_the_bridge_check_and_has_the_same_keys(world, indigo, clock):
    load_full(world, clock)
    good = [explain(world, indigo, id="full"), explain(world, indigo, spec=json.dumps(full_spec("s"))),
            explain(world, indigo, id="full", at="23:00", assume=json.dumps(
                {"devices": [{"device": LAMP, "state": "onState", "value": True}]}))]
    bad = [explain(world, indigo), explain(world, indigo, id="zz"), explain(world, indigo, id="a", at="x"),
           explain(world, indigo, spec=json.dumps({"id": "x"}))]
    for reply in good:
        assert_envelope(reply, True)
    for reply in bad:
        assert_envelope(reply, False)
    assert len({frozenset(r) for r in good + bad}) == 1


def test_user_text_is_never_a_key_and_unsafe_characters_are_replaced(world, indigo):
    spec = full_spec("fresh")
    spec["name"] = "x\x00y"
    spec["then"][6]["plugin_action"]["props"] = {"abc": {"d": 1}}
    spec["then"][8]["log"] = "<&>\x1f"
    reply = ok(world, indigo, spec=spec)
    assert "\x00" not in reply["name"] and "\x00" not in json.dumps(reply, ensure_ascii=False)


def test_the_worked_example(world, indigo):
    reply = ok(world, indigo, spec=variable_spec("fresh", then=[{"log": "hi"}]), at="2026-12-07T23:00")
    assert reply["outcome"] == "would_run"
    assert json.loads(reply["stepsJson"])[0]["description"] == "write 'hi' to the Indigo event log"


# == review round, group A: what a trigger will do ===========================================================


def test_a_hold_trigger_that_already_holds_is_not_said_to_wait_for_a_new_crossing(world, indigo):
    spec = variable_spec("fresh")
    spec["when"] = [{"device": LAMP, "state": "brightnessLevel", "above": 25, "for": "5m"}]
    indigo.devices[5].states = FakeDict({"brightnessLevel": 30, "onState": False})
    item = whens(ok(world, indigo, spec=spec))[0]
    assert item["holdsNow"] == "true"
    assert "stops holding" not in item["note"] and "stops holding" not in item["fires"].replace("does not fire it", "")
    assert "may already be timing" in item["note"] and "engine state" in item["note"]
    assert "no further change" in item["note"]


@pytest.mark.parametrize("mode", ["id", "spec"])
def test_explain_says_it_does_not_read_trigger_state_or_the_runaway_breaker(world, indigo, clock, mode):
    load_full(world, clock)
    reply = ok(world, indigo, **({"id": "full"} if mode == "id" else {"spec": full_spec("other")}))
    by_path = {n["path"]: n["reason"] for n in reply["notChecked"]}
    assert "baseline" in by_path["when"] and "hold" in by_path["when"] and "already handled" in by_path["when"]
    assert "runaway breaker" in by_path["runaway"] and "wouldAct" in by_path["runaway"]


def test_a_tripped_automation_gives_no_next_time(world, indigo, clock):
    load_full(world, clock)
    world.engine._autos["full"].tripped = True
    advance(world, clock, 1)
    reply = ok(world, indigo, id="full")
    for item in whens(reply):
        if item["kind"] == "time":
            assert item["nextFire"] == "" and "tripped" in item["reason"]


def sun_fails_on(indigo, *days):
    real = indigo.server.calculateSunrise, indigo.server.calculateSunset

    def guard(fn):
        def wrapped(day):
            if day in days:
                raise RuntimeError(f"no sun on {day}")
            return fn(day)
        return wrapped

    indigo.server.calculateSunrise, indigo.server.calculateSunset = guard(real[0]), guard(real[1])


def test_a_past_day_whose_sun_time_cannot_be_read_does_not_hide_the_next_time(world, indigo):
    from datetime import date
    sun_fails_on(indigo, date(2026, 12, 6))
    spec = variable_spec("fresh")
    spec["when"] = [{"time": "sunset-20m"}]
    item = whens(ok(world, indigo, spec=spec, at="2026-12-07T12:00"))[0]
    assert item["nextFire"] == "2026-12-07T15:40:00" and item["reason"] == ""


def test_a_day_that_could_still_matter_and_cannot_be_read_stops_the_search(world, indigo):
    from datetime import date
    sun_fails_on(indigo, date(2026, 12, 7))
    spec = variable_spec("fresh")
    spec["when"] = [{"time": "sunset-20m"}]
    item = whens(ok(world, indigo, spec=spec, at="2026-12-07T12:00"))[0]
    assert item["nextFire"] == "" and "2026-12-07" in item["reason"]


# == review round, group B: hypothetical inputs ==============================================================


def test_a_supplied_at_with_live_values_says_they_are_as_read_now(world, indigo):
    live = ok(world, indigo, spec=full_spec(), at="2026-12-07T23:00")
    assert "as read now, not as they will be at 2026-12-07T23:00" in live["summary"]
    assert "assume" in live["summary"]
    note = {n["path"]: n["reason"] for n in live["notChecked"]}["at"]
    assert "as read now" in note and "assume" in note
    everything = {"devices": [{"device": LAMP, "state": s, "value": v}
                              for s, v in (("onState", False), ("brightnessLevel", 30))],
                  "variables": [{"variable": VAR, "value": "x"}]}
    assumed = ok(world, indigo, spec=full_spec(), at="2026-12-07T23:00", assume=everything)
    assert "as read now" not in assumed["summary"] and "at" not in {n["path"] for n in assumed["notChecked"]}
    default = ok(world, indigo, spec=full_spec())
    assert "as read now" not in default["summary"] and "at" not in {n["path"] for n in default["notChecked"]}


def test_an_assumption_nothing_reads_is_a_failed_call_naming_each_one(world, indigo):
    reply = fails(world, indigo, "the assumptions cannot be used", spec=full_spec(),
                  assume={"devices": [{"device": LAMP, "state": "onStat", "value": True}],
                          "variables": [{"variable": {"id": 77}, "value": "q"}]})
    assert "assume.devices[0]" in reply["error"] and "device 5 state 'onStat'" in reply["error"]
    assert "assume.variables[0]" in reply["error"] and "variable 77" in reply["error"]
    assert len(reply["unusedAssumptions"]) == 2 and reply["verdict"] == "" and reply["stepsJson"] == "[]"
    assert ok(world, indigo, spec=full_spec())["unusedAssumptions"] == []


def test_an_assumed_value_of_another_kind_than_the_live_one_is_refused(world, indigo):
    reply = fails(world, indigo, "assume.devices[0]", spec=full_spec(),
                  assume={"devices": [{"device": LAMP, "state": "onState", "value": "false"}]})
    assert "assumed text" in reply["error"] and "boolean" in reply["error"] and reply["verdict"] == ""
    fails(world, indigo, "assume.devices[1]", spec=full_spec(),
          assume={"devices": [{"device": LAMP, "state": "onState", "value": False},
                              {"device": LAMP, "state": "brightnessLevel", "value": "10"}]})
    fails(world, indigo, "assume.devices[0]", spec=full_spec(),
          assume={"devices": [{"device": LAMP, "state": "onState", "value": 1}]})
    good = ok(world, indigo, spec=full_spec(),
              assume={"devices": [{"device": LAMP, "state": "brightnessLevel", "value": 99.5}]})  # number for number
    assert good["inputs"]


def test_an_assumption_whose_live_value_is_unreadable_is_accepted_with_a_note(world, indigo, clock):
    load_full(world, clock)
    del indigo.devices[5]
    reply = ok(world, indigo, id="full", at="2026-12-07T23:00",
               assume={"devices": [{"device": LAMP, "state": "onState", "value": "whatever"},
                                   {"device": LAMP, "state": "brightnessLevel", "value": 1}]})
    notes = {n["path"]: n["reason"] for n in reply["notChecked"]}
    assert "type could not be checked" in notes["assume.devices[0]"] and "assume.devices[1]" in notes
    assert "does not exist" in notes["assume.devices[0]"]


def test_sun_and_sun_anchored_windows_are_labelled_as_sun_times_and_unreadable_when_they_fail(world, indigo):
    spec = variable_spec("fresh")
    spec["if"] = [{"sun": "up"}, {"after": "sunset", "before": "23:00"}, {"after": "10:00", "before": "11:00"}]
    sources = [c["source"] for c in tree(ok(world, indigo, spec=spec))["children"]]
    assert sources == ["sun_times", "sun_times", "clock"]
    indigo.server.sun_error = RuntimeError("down")
    sources = [c["source"] for c in tree(ok(world, indigo, spec=spec))["children"]]
    assert sources == ["unreadable", "unreadable", "clock"]


def test_a_stale_snapshot_is_said_in_the_summary(world, indigo, clock):
    assert "snapshot" not in ok(world, indigo, id="a")["summary"]
    clock.mono += 31
    stale = ok(world, indigo, id="a")
    assert stale["stale"] is True and "snapshot more than 30 seconds old" in stale["summary"]
    assert "snapshot" not in ok(world, indigo, spec=variable_spec("fresh"))["summary"]


# == review round, group C: reads and limits =================================================================


def test_a_value_read_by_a_when_and_an_if_is_read_once_so_the_reply_agrees_with_itself(world, indigo, clock):
    load_full(world, clock)
    lookups = []
    variable = indigo.variables[9]  # held now: looking it up inside the hook would call the hook

    def hook(key):
        if key == 9:
            lookups.append(key)
            variable.value = f"v{len(lookups)}"

    indigo.variables.hook = hook
    reply = ok(world, indigo, id="full", at="2026-12-07T23:00")
    assert len(lookups) == 1
    var_when = whens(reply)[1]
    var_input = [i for i in reply["inputs"] if i["kind"] == "variable"]
    leaf = tree(reply)["children"][1]["children"][0]
    assert len(var_input) == 1 and json.loads(var_input[0]["valueJson"]) == var_when["value"] == leaf["observed"] == "v1"


@pytest.mark.parametrize("n", [200_000])
def test_a_long_live_value_is_clipped_visibly_and_still_compared_in_full(world, indigo, n):
    big = "x" * n
    indigo.devices[5].states = FakeDict({"brightnessLevel": big, "onState": big})
    spec = full_spec()
    spec["if"] = [{"device": LAMP, "state": "onState", "equals": big[:-1]}]
    reply = ok(world, indigo, spec=spec)
    assert len(json.dumps(reply)) < 20_000
    assert reply["verdict"] == "false"  # compared in full: one character short is not equal
    leaf = tree(reply)["children"][0]
    assert "truncated" in leaf["observed"] and "200002" in leaf["observed"]
    assert "truncated" in whens(reply)[0]["value"]
    assert any("truncated" in i["valueJson"] for i in reply["inputs"])
    spec["if"][0]["equals"] = big
    assert ok(world, indigo, spec=spec)["verdict"] == "true"  # and equal in full when equal


def test_a_long_assumed_value_and_a_long_target_are_clipped_too(world, indigo):
    big = "y" * 50_000
    spec = full_spec()
    spec["if"] = [{"variable": VAR, "equals": big}]
    reply = ok(world, indigo, spec=spec, assume={"variables": [{"variable": VAR, "value": big}]})
    assert reply["verdict"] == "true" and len(json.dumps(reply)) < 20_000


@pytest.fixture
def tz(monkeypatch):
    import time

    def use(name):
        monkeypatch.setenv("TZ", name)
        time.tzset()

    yield use
    monkeypatch.undo()
    time.tzset()


@pytest.mark.parametrize("at, local", [("2026-12-07T23:00:00+05:30", "2026-12-07T12:30:00"),
                                       ("2026-12-07T23:00:00Z", "2026-12-07T18:00:00"),
                                       ("2026-12-07T23:00:00-03:30", "2026-12-07T21:30:00")])
def test_a_time_with_an_offset_is_converted_to_local_time(world, indigo, tz, at, local):
    tz("America/New_York")
    assert ok(world, indigo, spec=full_spec(), at=at)["at"] == local


@pytest.mark.parametrize("at", ["2026-12-07T23:00+05:99", "2026-12-07T23:00+24:00", "2026-12-07T23:00+05:60",
                                "２０２６-12-07T23:00", "2026-12-07T２３:00"])
def test_an_offset_or_digits_that_are_not_real_are_refused(world, indigo, at):
    fails(world, indigo, "prop 'at'", spec=full_spec(), at=at)


def test_a_local_time_that_does_not_exist_is_refused_and_an_ambiguous_one_is_the_first(world, indigo, tz):
    tz("Europe/London")
    reply = fails(world, indigo, "does not exist", spec=full_spec(), at="2026-03-29T01:30")
    assert "clocks" in reply["error"]
    assert ok(world, indigo, spec=full_spec(), at="2026-03-29T00:30")["at"] == "2026-03-29T00:30:00"
    assert ok(world, indigo, spec=full_spec(), at="2026-10-25T01:30")["at"] == "2026-10-25T01:30:00"
    fails(world, indigo, "does not exist", spec=full_spec(), at="2026-03-29 01:00:00")


# == review round, group D: tests that must be able to fail =================================================


def paths_of(reply):
    return {n["path"]: n["reason"] for n in reply["notChecked"]}


def test_not_checked_in_id_mode_lists_exactly_these(world, indigo, clock):
    load_full(world, clock)
    notes = paths_of(ok(world, indigo, id="full"))
    assert set(notes) == {"(document)", "when", "runaway", "mode", "then"}
    assert "use validate" in notes["(document)"] and "unknown condition" in notes["(document)"]
    assert "mode" in notes["mode"] and "in progress" in notes["mode"]
    assert "nothing is sent to Indigo" in notes["then"]


def test_not_checked_in_spec_mode_lists_exactly_these(world, indigo):
    notes = paths_of(ok(world, indigo, spec=full_spec()))
    assert set(notes) == {"then[6].plugin_action.action_id", "then[6].plugin_action.props", "tripped", "when",
                          "runaway", "mode", "then", "switch"}
    assert "not loaded" in notes["tripped"] and "no device yet" in notes["switch"] and "in progress" in notes["mode"]
    assert notes["then[6].plugin_action.action_id"] == (
        "the plugin's Actions.xml could not be read (the plugin reports no folder for its files), so whether action "
        "'go' exists is not checked")
    assert "nothing is sent to Indigo" in notes["then"]


@pytest.mark.parametrize("odd", [float("nan"), float("inf"), -float("inf"), datetime(2026, 1, 1, 12, 0), object(),
                                 {"a": 1}, [1, 2], b"bytes"])
def test_odd_live_values_are_carried_as_plain_json_never_a_crash(world, indigo, clock, odd):
    def strict(text):
        def refuse(name):
            raise AssertionError(f"{name} in a JSON text")
        return json.loads(text, parse_constant=refuse)

    load_full(world, clock)
    indigo.devices[5].states = {"brightnessLevel": odd, "onState": odd}
    reply = ok(world, indigo, id="full", at="23:00")
    json.dumps(reply, allow_nan=False)
    for key in ("whenJson", "conditionsJson", "stepsJson"):
        strict(reply[key])
    first = whens(reply)[0]
    assert first["source"] == "live" and first["holdsNow"] == "unknown" and first["value"] is not None
    leaf = tree(reply)["children"][0]
    assert leaf["verdict"] == "unknown" and "observed" in leaf  # a value of another kind than False: unknown, not an error
    assert "the rule compares it with a switch (off)" in leaf["reason"]
    device_inputs = [i for i in reply["inputs"] if i["kind"] == "device"]
    assert device_inputs and all(i["source"] == "live" for i in device_inputs)
    for i in device_inputs:
        strict(i["valueJson"])
    if isinstance(odd, float) or isinstance(odd, (datetime, bytes)) or type(odd) is object:
        assert "repr" in first["value"] and "repr" in leaf["observed"]


def test_more_than_200_assumptions_are_refused(world, indigo):
    many = {"variables": [{"variable": {"id": i}, "value": "x"} for i in range(1, 202)]}
    reply = fails(world, indigo, "more than 200", spec=full_spec(), assume=many)
    assert reply["verdict"] == ""
    ok_many = {"variables": [{"variable": {"id": i}, "value": "x"} for i in range(1, 201)]}
    # 200 is within the limit; they are refused here only because nothing reads most of them
    fails(world, indigo, "never reads it", spec=full_spec(), assume=ok_many)


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity"])
def test_not_a_number_in_assume_is_refused(world, indigo, value):
    text = '{"devices": [{"device": {"id": 5}, "state": "brightnessLevel", "value": %s}]}' % value
    reply = fails(world, indigo, "assume.devices[0].value", spec=full_spec(), assume=text)
    assert "finite number" in reply["error"]
