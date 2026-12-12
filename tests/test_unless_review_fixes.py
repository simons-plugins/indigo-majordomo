"""Fixes after review of `unless` and the list comparisons: kind mismatch is unknown, the verdict sentence follows the
real polarity, the lead cancels a single inverse check, and the explain / validation wording says `unless`."""

import json
from datetime import datetime

import pytest

from check_verdict import verdict_for
from check_words import explain_checks
from describe import lead, only_if_lines
from engine_conditions import conditions_of, evaluate
from engine_world import CannotRead
from spec_validation import validate_spec
from test_unless_engine import World

NOW = datetime(2026, 12, 12, 9, 0, 0)
LAMP = {"id": 1, "name": "Lamp"}
DISH = {"id": 1, "name": "Dishwasher Connect"}
GUESTS = {"id": 2, "name": "guests_staying"}


def rule(**parts):
    data = {"id": "r", "name": "R", "when": [{"time": "20:30"}, {"time": "22:00"}],
            "then": [{"notify": {"message": "x"}}]}
    data.update(parts)
    assert validate_spec(data) == [], [str(p) for p in validate_spec(data)]
    return data


def lamp(**cmp):
    return {"device": LAMP, "state": "onOffState", **cmp}


def run(spec, value=None, variable=None):
    world = World({(1, "onOffState"): value} if value is not None else {},
                  {2: variable} if variable is not None else {})
    if value is None:
        world.devices[(1, "onOffState")] = CannotRead("offline")
    verdict, tree = evaluate(conditions_of(spec), world, NOW)
    return verdict, tree


# -- 1. a kind mismatch is unknown -------------------------------------------------------------------------------------

SWITCH_VS_TEXT = 'the value read is a switch (on) but the rule compares it with the text "on"'


def test_a_switch_against_not_equals_text_is_unknown_with_both_kinds_named():
    verdict, tree = run(rule(**{"if": [lamp(not_equals="on")]}), True)
    leaf = tree["children"][0]
    assert verdict == "unknown" and leaf["verdict"] == "unknown" and leaf["reason"] == SWITCH_VS_TEXT
    why, reqs = explain_checks("conditions_unknown", tree)
    assert reqs == [{"text": 'Lamp onOffState must not be the text "on".', "met": "unknown", "depth": 0,
                     "found": "It was on, which is a switch, and the rule gives text."}]
    assert why == 'Lamp onOffState could not be compared: it is a switch (on) and the rule gives the text "on".'
    assert verdict_for("conditions_unknown", tree) == (
        f"Could not decide: Lamp (1) state onOffState: {SWITCH_VS_TEXT}")


def test_text_against_not_one_of_numbers_is_unknown():
    verdict, tree = run(rule(**{"if": [lamp(not_one_of=[1, 2])]}), "1")
    assert verdict == "unknown"
    assert tree["children"][0]["reason"] == 'the value read is the text "1" but the rule compares it with the number 1'
    why, reqs = explain_checks("conditions_unknown", tree)
    assert why == 'Lamp onOffState could not be compared: it is the text "1" and the rule gives the number 1.'
    assert reqs[0]["found"] == "It was 1, which is text, and the rule gives a number."


def test_a_number_text_in_not_equals_zero_is_unknown_and_equals_now_says_so_too():
    for cmp in ({"not_equals": 0}, {"equals": 0}, {"one_of": [0]}):
        assert run(rule(**{"if": [lamp(**cmp)]}), "0")[0] == "unknown"


def test_a_switch_read_inside_unless_equals_text_does_not_let_the_rule_run():
    """Before: equals "true" on the switch True was false, so `unless` was satisfied and the rule ran every time."""
    spec = rule(unless=[lamp(equals="true")])
    verdict, tree = run(spec, True)
    assert verdict == "unknown"
    why, reqs = explain_checks("conditions_unknown", tree)
    assert why == 'Lamp onOffState could not be compared: it is a switch (on) and the rule gives the text "true".'
    assert [(r["text"], r["met"], r["depth"]) for r in reqs] == [('Lamp onOffState must not be the text "true".', "unknown", 0)]


def test_a_list_with_any_target_of_another_kind_is_unknown_even_when_the_value_is_listed():
    verdict, tree = run(rule(**{"if": [lamp(one_of=[True, "on"])]}), True)
    assert verdict == "unknown"
    assert tree["children"][0]["reason"] == SWITCH_VS_TEXT


@pytest.mark.parametrize("value, cmp, expect", [
    (True, {"not_equals": False}, "true"), (True, {"equals": True}, "true"), (5, {"one_of": [5.0, 6]}, "true"),
    (5, {"not_one_of": [5.0]}, "false"), ("a", {"not_equals": "b"}, "true"), (7.5, {"equals": 7}, "false"),
])
def test_the_same_kind_compares_as_before(value, cmp, expect):
    assert run(rule(**{"if": [lamp(**cmp)]}), value)[0] == expect


def test_a_value_that_is_nothing_is_a_different_kind_from_every_literal():
    verdict, tree = run(rule(**{"if": [lamp(not_equals="x")]}), "x")
    assert verdict == "false"
    world = World({(1, "onOffState"): None})
    verdict, tree = evaluate(conditions_of(rule(**{"if": [lamp(equals="x")]})), world, NOW)
    assert verdict == "unknown" and tree["children"][0]["reason"] == (
        'the value read is nothing but the rule compares it with the text "x"')


def test_explain_reports_it_would_not_run_with_the_reason_visible(loaded, indigo):
    from bridge_check import assert_envelope
    from test_agent_actions import call
    indigo.add_device(7, "Lamp", onOffState=True)
    data = rule(id="mismatch", **{"if": [{"device": {"id": 7, "name": "Lamp"}, "state": "onOffState", "not_equals": "on"}]})
    reply = assert_envelope(call(loaded, indigo, "explain", spec=json.dumps(data)), True)
    top = json.loads(reply["conditionsJson"])
    assert reply["verdict"] == "unknown" and reply["wouldAct"] is False and reply["outcome"] == "conditions_unknown"
    assert top["children"][0]["reason"] == SWITCH_VS_TEXT
    assert "an unknown condition never passes" in reply["summary"]


from test_agent_actions import loaded  # noqa: E402,F401
from test_plugin import clock, plugin  # noqa: E402,F401


# -- 2. the verdict sentence follows the real polarity ---------------------------------------------------------------------

SUBJECT = "Dishwasher Connect (1) state operationState"
FAMILY = {"equals": "Run", "not_equals": "Run", "one_of": ["Run", "Pause"], "not_one_of": ["Run", "Pause"]}


def wrapped(op, nots, via_any):
    item = {"device": DISH, "state": "operationState", op: FAMILY[op]}
    for _ in range(nots):
        item = {"not": {"any": [item]}} if via_any else {"not": item}
    return item


def expected_sentence(op, nots, value):
    targets = FAMILY[op] if isinstance(FAMILY[op], list) else [FAMILY[op]]
    shown = "'" + "' or '".join(targets) + "'"
    inverse = op.startswith("not_")
    in_set = value in targets
    need = nots % 2 == 0  # the rule needs the check, as written, to hold when an even number of nots is above it
    want_in = need != inverse  # so the value must be in the listed values (or must not be)
    one = len(targets) == 1
    if in_set == want_in:
        text = f"{SUBJECT} was '{value}'"
        if want_in:
            text += "" if one else f", one of {shown}"
        else:
            text += f", not {shown}"
        return "Passed: " + text, want_in
    if want_in:
        return f"Stopped at: {SUBJECT} was '{value}', and it must be {'' if one else 'one of '}{shown}", want_in
    return f"Stopped at: {SUBJECT} was '{value}', which it must not be", want_in


@pytest.mark.parametrize("via_any", [False, True], ids=["direct", "through-any"])
@pytest.mark.parametrize("nots", [0, 1, 2])
@pytest.mark.parametrize("op", sorted(FAMILY))
@pytest.mark.parametrize("value", ["Run", "Idle"])
def test_the_verdict_sentence_says_what_the_rule_really_requires_for_every_comparison_under_0_1_and_2_nots(
        op, nots, value, via_any):
    spec = rule(**{"if": [wrapped(op, nots, via_any)]})
    world = World({(1, "operationState"): value})
    verdict, tree = evaluate(conditions_of(spec), world, NOW)
    sentence = verdict_for("ran" if verdict == "true" else "conditions_false", tree)
    want, want_in = expected_sentence(op, nots, value)
    assert sentence == want
    # and the card, from the same trace, requires the same thing
    _, reqs = explain_checks("ran" if verdict == "true" else "conditions_false", tree)
    row = next(r for r in reqs if "operationState" in r["text"])
    if " must " in row["text"]:  # a check inside an either/or group is stated as a fact, not as a requirement
        assert (" must be " in row["text"]) == want_in and (" must not be " in row["text"]) == (not want_in), row
        assert row["met"] == ("yes" if verdict == "true" else "no")


def test_the_cases_the_reviewers_reproduced_read_right():
    unless = rule(unless=[{"device": DISH, "state": "operationState", "not_equals": "Run"}])
    run_ok = evaluate(conditions_of(unless), World({(1, "operationState"): "Run"}), NOW)[1]
    assert verdict_for("ran", run_ok) == f"Passed: {SUBJECT} was 'Run'"
    idle = evaluate(conditions_of(unless), World({(1, "operationState"): "Idle"}), NOW)[1]
    assert verdict_for("conditions_false", idle) == f"Stopped at: {SUBJECT} was 'Idle', and it must be 'Run'"
    nested = rule(**{"if": [{"not": {"any": [{"not": {"device": DISH, "state": "operationState", "equals": "Run"}}]}}]})
    tree = evaluate(conditions_of(nested), World({(1, "operationState"): "Idle"}), NOW)[1]
    assert verdict_for("conditions_false", tree) == f"Stopped at: {SUBJECT} was 'Idle', and it must be 'Run'"
