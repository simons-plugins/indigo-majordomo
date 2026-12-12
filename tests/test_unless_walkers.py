"""Every place that walks a spec's conditions sees what is inside `unless` and handles the new comparisons."""

import json
import types
from datetime import datetime

import pytest

import device_policy as dp
from bridge_check import assert_envelope
from check_words import explain_checks
from dashboard import _description, check_shape
from dashboard_detail import other_rules
from describe import device_refs, lead, summarise
from engine_conditions import conditions_of, evaluate
from reference_validation import (DeviceInfo, NOT_FOUND, NAME_MISMATCH, UNKNOWN_STATE, ReferenceNotFound, check_references)
from test_agent_actions import call, loaded  # noqa: F401
from test_plugin import clock, plugin, settle  # noqa: F401
from test_reference_validation import FakeResolver, STATES
from test_unless_engine import World

NOW = datetime(2026, 12, 12, 9, 0, 0)
LAMP = {"id": 10, "name": "Lamp"}
LOCK = {"id": 6, "name": "Back door"}
VAR = {"id": 20, "name": "mode"}
OTHER = {"id": 30, "name": "guests"}


def rule(**parts):
    data = {"id": "r", "name": "R", "when": [{"time": "20:30"}], "then": [{"log": "x"}]}
    data.update(parts)
    return data


UNLESS_ONLY = rule(unless=[{"device": LAMP, "state": "onOffState", "not_equals": True},
                           {"any": [{"variable": VAR, "one_of": ["away"]}, {"variable": OTHER, "equals": "yes"}]}])


def healthy():
    return FakeResolver({10: DeviceInfo("Lamp", STATES)}, {20: "mode", 30: "guests"})


# -- reference checking --------------------------------------------------------------------------------------------


def test_everything_named_only_in_unless_resolves():
    assert check_references(UNLESS_ONLY, healthy()) == []


def test_a_device_or_variable_named_only_in_unless_is_checked_for_existence_with_its_own_path():
    found = [(p.path, p.kind) for p in check_references(UNLESS_ONLY, FakeResolver())]
    assert found == [("unless[0].device", NOT_FOUND), ("unless[1].any[0].variable", NOT_FOUND),
                     ("unless[1].any[1].variable", NOT_FOUND)]


def test_unless_names_and_states_are_checked_like_if():
    resolver = healthy()
    resolver.devices[10] = DeviceInfo("Kitchen lamp", STATES)
    assert [(p.path, p.kind) for p in check_references(UNLESS_ONLY, resolver)] == [("unless[0].device", NAME_MISMATCH)]
    bad_state = rule(unless=[{"device": LAMP, "state": "nope", "one_of": [1]}])
    assert [(p.path, p.kind) for p in check_references(bad_state, healthy())] == [("unless[0].state", UNKNOWN_STATE)]


def test_a_rule_may_not_watch_its_own_device_from_unless():
    resolver = healthy()
    resolver.devices[10] = DeviceInfo("Lamp", STATES, automation="r")
    found = check_references(UNLESS_ONLY, resolver)
    assert [(p.path, p.kind) for p in found] == [("unless[0].device", "forbidden")]


# -- the device list, "other rules" ---------------------------------------------------------------------------------


def test_device_refs_sees_a_device_named_only_in_unless():
    assert device_refs(UNLESS_ONLY) == {10: "Lamp"}
    assert device_refs(rule(unless=[{"not": {"all": [{"device": LAMP, "state": "s", "equals": 1}]}}])) == {10: "Lamp"}


def test_other_rules_lists_a_rule_that_uses_a_device_only_inside_unless():
    mine = rule(id="mine", when=[{"device": LAMP, "state": "onOffState", "becomes": True}])
    info = {k: {"name": k, "status": "on", "summary": "s"} for k in ("mine", "theirs")}
    found, _ = other_rules("mine", {"mine": mine, "theirs": dict(UNLESS_ONLY, id="theirs")}, info)
    assert [(o["id"], o["devices"]) for o in found] == [("theirs", ["Lamp"])]


# -- the run history's shape -----------------------------------------------------------------------------------------


def tree_for(spec, world):
    return evaluate(conditions_of(spec), world, NOW)[1]


def test_the_shape_sees_unless_items_and_changes_when_one_changes_its_verdict():
    spec = rule(unless=[{"variable": VAR, "equals": "away"}, {"variable": OTHER, "equals": "yes"}])
    held = check_shape(tree_for(spec, World(variables={20: "away", 30: "no"})))
    other = check_shape(tree_for(spec, World(variables={20: "home", 30: "no"})))
    assert held != other
    written = rule(**{"if": [{"not": {"any": spec["unless"]}}]})
    assert check_shape(tree_for(written, World(variables={20: "away", 30: "no"}))) == held  # the same checks, the same shape
    assert check_shape(tree_for(rule(), World())) != held


def test_the_shape_tells_a_one_of_that_held_from_one_that_did_not():
    spec = rule(**{"if": [{"variable": VAR, "one_of": ["away", "holiday"]}]})
    assert check_shape(tree_for(spec, World(variables={20: "away"}))) != check_shape(tree_for(spec, World(variables={20: "home"})))


# -- the device policy: only what a rule controls ------------------------------------------------------------------------


def test_the_policy_looks_at_steps_only_so_a_device_in_unless_or_if_is_never_looked_up():
    def explodes(device_id):
        raise AssertionError(f"looked up {device_id}")

    watching = rule(unless=[{"device": LOCK, "state": "onOffState", "equals": True}],
                    **{"if": [{"device": LOCK, "state": "onOffState", "one_of": [True]}]})
    assert dp.check_spec(watching, explodes, dp.PolicySettings(frozenset(), frozenset(), frozenset())) == []


def test_a_lock_inside_then_is_still_refused_when_the_rule_also_has_unless():
    facts = dp.DeviceFacts(6, "Back door", "", "Lock", False, False)
    controlling = rule(unless=[{"variable": VAR, "equals": "away"}], then=[{"device": LOCK, "turn": "on"}])
    found = dp.check_spec(controlling, lambda device_id: facts, dp.PolicySettings(frozenset(), frozenset(), frozenset()))
    assert [(p.path, p.kind) for p in found] == [("then[0].device", dp.POLICY_DENIED)]


def test_apply_refuses_a_device_in_unless_that_does_not_exist_and_accepts_one_that_does(loaded, indigo):
    text = json.dumps(rule(id="porch", unless=[{"device": {"id": 5, "name": "Lamp"}, "state": "on", "not_equals": True}]))
    reply = assert_envelope(call(loaded, indigo, "apply", spec=text), True)
    assert reply["written"] is True and reply["problems"] == []
    missing = json.dumps(rule(id="hall", unless=[{"device": {"id": 99, "name": "Ghost"}, "state": "on", "equals": True}]))
    reply = assert_envelope(call(loaded, indigo, "apply", spec=missing), False)
    assert reply["written"] is False
    assert [(p["path"], p["kind"]) for p in reply["problems"]] == [("unless[0].device", "not_found")]


def test_validate_reports_a_bad_unless_with_its_path(loaded, indigo):
    reply = assert_envelope(call(loaded, indigo, "validate", spec=json.dumps(rule(unless=[]))), True)
    assert [p["path"] for p in reply["problems"]] == ["unless"]


# -- explain -------------------------------------------------------------------------------------------------------------


def test_explain_shows_unless_items_under_their_own_paths_and_the_dry_run_reads_them(loaded, indigo):
    indigo.add_device(7, "Dishwasher", onOffState=False, operationState="Run")
    data = rule(id="dish", unless=[{"device": {"id": 7, "name": "Dishwasher"}, "state": "operationState",
                                    "one_of": ["Run", "Pause"]}, {"variable": {"id": 9, "name": "v"}, "equals": "zzz"}])
    reply = assert_envelope(call(loaded, indigo, "explain", spec=json.dumps(data)), True)
    top = json.loads(reply["conditionsJson"])
    unless = top["children"][0]
    assert (unless["path"], unless["kind"], unless["verdict"]) == ("unless", "not", "false")
    assert reply["verdict"] == "false" and reply["wouldAct"] is False
    members = unless["children"][0]["children"]
    assert [m["path"] for m in members] == ["unless[0]", "unless[1]"]
    assert [m["verdict"] for m in members] == ["true", "false"]
    assert {(i["kind"], i["id"]) for i in reply["inputs"]} >= {("device", 7), ("variable", 9)}


def test_explain_keeps_the_if_paths_and_gives_an_if_and_an_unless_their_own(loaded, indigo):
    data = rule(id="both", **{"if": [{"variable": {"id": 9, "name": "v"}, "equals": "x"}]},
                unless=[{"variable": {"id": 9, "name": "v"}, "not_equals": "x"}])
    top = json.loads(assert_envelope(call(loaded, indigo, "explain", spec=json.dumps(data)), True)["conditionsJson"])
    assert [c["path"] for c in top["children"]] == ["if[0]", "unless"]
    assert top["children"][1]["children"][0]["children"][0]["path"] == "unless[0]"


def test_a_calendar_inside_unless_stops_the_next_calendar_time_from_being_worked_out(loaded, indigo):
    data = rule(id="cal", unless=[{"calendar": {"weekday": ["weekends"]}}])
    reply = assert_envelope(call(loaded, indigo, "explain", spec=json.dumps(data)), True)
    when = json.loads(reply["whenJson"])[0]
    assert when["nextCalendarFire"] == "" and when["nextCalendarFireReason"] == (
        "a calendar condition sits in unless, so the next matching time is not worked out; nextFire is the next "
        "occurrence only")


# -- the page --------------------------------------------------------------------------------------------------------------


def test_the_page_lists_unless_among_the_conditions():
    parts, note = _description(rule(**{"if": [{"variable": VAR, "equals": "home"}]},
                                    unless=[{"variable": OTHER, "equals": "yes"}, {"device": LAMP, "state": "s", "one_of": [1, 2]}]))
    assert note == ""
    assert parts["only_if"] == ["variable mode is 'home'", "unless variable guests is 'yes' or Lamp s is 1 or 2"]


def test_the_lead_and_the_summary_both_say_unless():
    spec = rule(unless=[{"variable": OTHER, "equals": "yes"}])
    assert lead(spec) == "At 20:30, unless variable guests is 'yes', it will write to the log."
    assert summarise(spec) == "At 20:30, unless variable guests is 'yes': write to the log."


def test_the_runs_card_checks_list_says_unless_for_the_not_built_from_unless():
    from dashboard import flatten_conditions
    spec = rule(unless=[{"variable": VAR, "equals": "away"}])
    plain = flatten_conditions(tree_for(spec, World(variables={20: "home"})))
    assert [(c["depth"], c["text"]) for c in plain[:3]] == [(0, "all of these"), (1, "unless any of these"), (2, "any of these")]
    written = flatten_conditions(tree_for(rule(**{"if": [{"not": {"any": spec["unless"]}}]}), World(variables={20: "home"})))
    assert written[1]["text"] == "not this" and [c["verdict"] for c in plain] == [c["verdict"] for c in written]
