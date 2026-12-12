"""The sentence at the top of a rule, the Runs-card words and the one-line verdict for `unless` and the new comparisons."""

import glob
import json
import os
from datetime import datetime

import pytest

from check_verdict import verdict_for
from check_words import explain_checks
from describe import lead, summarise
from engine_conditions import conditions_of, evaluate
from spec_validation import validate_spec
from test_unless_engine import World

NOW = datetime(2026, 12, 12, 9, 0, 0)
DISH = {"id": 1, "name": "Dishwasher Connect"}
HEAT = {"id": 3, "name": "Heat"}
GUESTS = {"id": 2, "name": "guests_staying"}
HOLIDAY = {"id": 4, "name": "holiday"}
STATES = ["Run", "DelayedStart", "Pause", "Finished"]
EXAMPLES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "examples")


def rule(**parts):
    data = {"id": "dishwasher", "name": "Dishwasher", "when": [{"time": "20:30"}, {"time": "22:00"}],
            "then": [{"notify": {"message": "Dishwasher is not running"}}]}
    data.update(parts)
    assert validate_spec(data) == [], [str(p) for p in validate_spec(data)]
    return data


def state(**cmp):
    return {"device": DISH, "state": "operationState", **cmp}


OLD = rule(**{"if": [{"not": {"any": [state(equals=s) for s in STATES]}}]})
NEW = rule(**{"if": [state(not_one_of=STATES)]})


# -- the sentence at the top ---------------------------------------------------------------------------------------------


def test_the_dishwasher_rule_in_its_old_form_reads_unless_and_lists_the_values_once():
    assert lead(OLD) == ("At 20:30 or at 22:00, unless Dishwasher Connect operationState is 'Run', 'DelayedStart', "
                         "'Pause' or 'Finished', it will send a notification.")


def test_the_dishwasher_rule_with_not_one_of_reads_is_not():
    assert lead(NEW) == ("At 20:30 or at 22:00, if Dishwasher Connect operationState is not 'Run', 'DelayedStart', "
                         "'Pause' or 'Finished', it will send a notification.")
    assert summarise(NEW) == ("At 20:30 or at 22:00, if Dishwasher Connect operationState is not 'Run', 'DelayedStart', "
                              "'Pause' or 'Finished': send a notification.")


def test_the_same_rule_with_unless_reads_the_same_as_the_old_form():
    assert lead(rule(unless=[state(equals=s) for s in STATES])) == lead(OLD)
    assert lead(rule(unless=[state(one_of=STATES)])) == (
        "At 20:30 or at 22:00, unless Dishwasher Connect operationState is 'Run', 'DelayedStart', 'Pause' or 'Finished', "
        "it will send a notification.")


def test_an_unless_with_two_items_after_an_if():
    spec = rule(**{"if": [{"device": HEAT, "state": "power", "above": 5}],
                   "unless": [{"variable": GUESTS, "equals": "true"}, {"variable": HOLIDAY, "equals": "true"}]})
    assert lead(spec) == ("At 20:30 or at 22:00, if Heat power is above 5, unless variable guests_staying is 'true' or "
                          "variable holiday is 'true', it will send a notification.")


def test_unless_and_a_top_level_not_over_any_are_one_unless_clause():
    spec = rule(**{"if": [{"not": {"any": [{"variable": GUESTS, "equals": "true"}]}}], "unless": [{"variable": HOLIDAY, "equals": "true"}]})
    assert "unless variable guests_staying is 'true' or variable holiday is 'true', it will" in lead(spec)


@pytest.mark.parametrize("item, text", [
    ({"not": {"variable": GUESTS, "equals": "x"}}, "variable guests_staying is not 'x'"),
    ({"not": {"variable": GUESTS, "not_equals": "x"}}, "variable guests_staying is 'x'"),
    ({"not": {"variable": GUESTS, "one_of": ["x", "y"]}}, "variable guests_staying is not 'x' or 'y'"),
    ({"not": {"variable": GUESTS, "not_one_of": ["x", "y"]}}, "variable guests_staying is 'x' or 'y'"),
    ({"not": {"device": HEAT, "state": "power", "above": 5}}, "Heat power is not above 5"),
    ({"not": {"sun": "up"}}, "the sun is not up"),
    ({"not": {"after": "22:00"}}, "it is not after 22:00"),
    ({"not": {"after": "22:00", "before": "06:00"}}, "it is not between 22:00 and 06:00"),
    ({"not": {"all": [{"sun": "up"}, {"variable": GUESTS, "equals": "x"}]}}, "not (the sun is up and variable guests_staying is 'x')"),
    ({"not": {"not": {"sun": "up"}}}, "the sun is up"),
    ({"variable": GUESTS, "not_equals": "x"}, "variable guests_staying is not 'x'"),
    ({"variable": GUESTS, "one_of": ["x", "y", "z"]}, "variable guests_staying is 'x', 'y' or 'z'"),
    ({"device": HEAT, "state": "power", "not_one_of": [1, 2.5, True]}, "Heat power is not 1, 2.5 or true"),
])
def test_a_not_over_one_check_reads_with_the_negated_form(item, text):
    assert lead(rule(**{"if": [item]})) == f"At 20:30 or at 22:00, if {text}, it will send a notification."


def test_a_nested_not_over_any_has_one_pair_of_brackets():
    nested = {"any": [{"not": {"any": [{"variable": GUESTS, "equals": "x"}, {"variable": HOLIDAY, "equals": "y"}]}}, {"sun": "up"}]}
    assert lead(rule(**{"if": [nested]})) == (
        "At 20:30 or at 22:00, if (not (variable guests_staying is 'x' or variable holiday is 'y') or the sun is up), "
        "it will send a notification.")


def test_a_calendar_stays_where_it_was_with_an_unless():
    spec = rule(**{"if": [{"calendar": {"weekday": ["weekdays"]}}], "unless": [{"variable": GUESTS, "equals": "x"}]})
    assert lead(spec) == "At 20:30 or at 22:00, only on weekdays, unless variable guests_staying is 'x', it will send a notification."


def _all_specs():
    for path in sorted(glob.glob(os.path.join(EXAMPLES, "*.json"))):
        with open(path, encoding="utf-8") as handle:
            yield os.path.basename(path), json.load(handle)
    yield "old", OLD
    yield "new", NEW
    yield "unless", rule(unless=[state(one_of=STATES), {"variable": GUESTS, "equals": "x"}])
    yield "nested", rule(**{"if": [{"any": [{"not": {"any": [state(equals="Run"), state(equals="Pause")]}}, {"sun": "up"}]}]})
    yield "not_not", rule(**{"if": [{"not": {"not": {"not": state(equals="Run")}}}]})
    yield "not_all", rule(**{"if": [{"not": {"all": [state(equals="Run"), {"sun": "up"}]}}]})


@pytest.mark.parametrize("name, spec", list(_all_specs()), ids=[n for n, _ in _all_specs()])
def test_no_lead_or_summary_has_doubled_brackets(name, spec):
    for text in (lead(spec), summarise(spec)):
        assert "not ((" not in text and "((" not in text, text


# -- the Runs card: requirements, found, why -------------------------------------------------------------------------------


def checks(spec, world, outcome=None):
    verdict, tree = evaluate(conditions_of(spec), world, NOW)
    return explain_checks(outcome or {"true": "ran", "false": "conditions_false"}.get(verdict, "conditions_unknown"), tree)


def dish_world(value):
    return World({(1, "operationState"): value})


def test_not_one_of_when_the_dishwasher_reads_ready_is_met():
    why, reqs = checks(NEW, dish_world("Ready"))
    assert reqs == [{"text": "Dishwasher Connect operationState must not be Run, DelayedStart, Pause or Finished.",
                     "found": "It was Ready.", "met": "yes", "depth": 0}]
    assert why == "Dishwasher Connect was Ready."


def test_not_one_of_when_the_dishwasher_reads_run_is_not_met():
    why, reqs = checks(NEW, dish_world("Run"))
    assert reqs == [{"text": "Dishwasher Connect operationState must not be Run, DelayedStart, Pause or Finished.",
                     "found": "It was Run.", "met": "no", "depth": 0}]
    assert why == "Dishwasher Connect was Run, and it must not be."


def test_the_old_not_any_form_gives_the_same_words():
    for value in ("Ready", "Run"):
        assert checks(OLD, dish_world(value)) == checks(NEW, dish_world(value))


def test_one_of_and_not_equals_words():
    spec = rule(**{"if": [state(one_of=["Ready", "Standby"]), state(not_equals="Run")]})
    why, reqs = checks(spec, dish_world("Pause"))
    assert [(r["text"], r["found"], r["met"]) for r in reqs] == [
        ("Dishwasher Connect operationState must be Ready or Standby.", "It was Pause.", "no"),
        ("Dishwasher Connect operationState must not be Run.", "It was Pause.", "yes")]
    assert why == "Dishwasher Connect was Pause, and it must be Ready or Standby."
    why, reqs = checks(spec, dish_world("Run"))
    assert [r["met"] for r in reqs] == ["no", "no"] and why == "Dishwasher Connect was Run, and it must be Ready or Standby."
    why, reqs = checks(rule(**{"if": [state(not_equals="Run")]}), dish_world("Run"))
    assert (reqs[0]["text"], reqs[0]["found"], reqs[0]["met"]) == ("Dishwasher Connect operationState must not be Run.", "It was Run.", "no")
    assert why == "Dishwasher Connect was Run, and it must not be."
    why, reqs = checks(spec, dish_world("Standby"))
    assert [r["met"] for r in reqs] == ["yes", "yes"]
    assert why == "Dishwasher Connect was Standby and Dishwasher Connect was Standby."


def test_not_equals_met_and_one_of_met_name_what_was_read():
    why, _ = checks(rule(**{"if": [state(not_equals="Run")]}), dish_world("Ready"))
    assert why == "Dishwasher Connect was Ready."
    why, _ = checks(rule(**{"if": [state(one_of=["Ready", "Standby"])]}), dish_world("Standby"))
    assert why == "Dishwasher Connect was Standby."


def test_a_list_of_values_with_a_comma_or_an_or_is_quoted_and_empty_text_reads_empty():
    why, reqs = checks(rule(**{"if": [state(not_one_of=["a, b", "c"])]}), dish_world(""))
    assert reqs[0]["text"] == 'Dishwasher Connect operationState must not be "a, b" or "c".'
    assert reqs[0]["found"] == "It was empty."


def test_words_that_would_read_the_same_say_their_kinds():
    spec = rule(**{"if": [state(not_one_of=["on", "off"])]})
    why, reqs = checks(spec, World({(1, "operationState"): True}))  # the switch is on; the text "on" is not the switch
    assert reqs[0]["text"] == 'Dishwasher Connect operationState must not be the text "on" or the text "off".'
    assert reqs[0]["found"] == "It was a switch that is on."
    assert reqs[0]["met"] == "yes"


@pytest.mark.parametrize("cmp, text", [
    ({"one_of": ["a", "b"]}, "must be a or b."), ({"not_one_of": ["a", "b"]}, "must not be a or b."), ({"not_equals": "a"}, "must not be a.")])
def test_an_unreadable_value_says_it_could_not_be_read_for_all_three(cmp, text):
    from engine_world import CannotRead
    why, reqs = checks(rule(**{"if": [state(**cmp)]}), World({(1, "operationState"): CannotRead("offline")}))
    assert reqs[0]["text"].endswith(text) and reqs[0]["met"] == "unknown"
    assert reqs[0]["found"] == "could not be read: offline."
    assert why == "Dishwasher Connect operationState could not be read: offline."


# -- a stop caused by an unless item -----------------------------------------------------------------------------------------


UNLESS = rule(unless=[{"variable": GUESTS, "equals": "true"}, {"variable": HOLIDAY, "equals": "true"}])


def test_a_stop_caused_by_the_second_unless_item_is_flat_must_not_be_lines_at_depth_zero():
    why, reqs = checks(UNLESS, World(variables={2: "false", 4: "true"}))
    assert reqs == [{"text": "guests_staying must not be true.", "found": "It was false.", "met": "yes", "depth": 0},
                    {"text": "holiday must not be true.", "found": "It was true.", "met": "no", "depth": 0}]
    assert why == "holiday was true, and it must not be."


def test_the_first_unless_item_naming_it_when_both_hold_and_the_pass_wording_when_neither_does():
    why, _ = checks(UNLESS, World(variables={2: "true", 4: "true"}))
    assert why == "guests_staying was true, and it must not be."
    why, reqs = checks(UNLESS, World(variables={2: "false", 4: "false"}))
    assert [r["met"] for r in reqs] == ["yes", "yes"] and why == "guests_staying was false and holiday was false."


def test_an_unreadable_unless_item_makes_the_rule_unknown_and_says_which():
    from engine_world import CannotRead
    why, reqs = checks(UNLESS, World(variables={2: CannotRead("offline"), 4: "false"}))
    assert [r["met"] for r in reqs] == ["unknown", "yes"]
    assert why == "guests_staying could not be read: offline."


def test_an_if_and_an_unless_each_get_their_lines_in_order():
    spec = rule(**{"if": [{"calendar": {"weekday": ["weekdays"]}}], "unless": [{"variable": GUESTS, "equals": "true"}]})
    _, reqs = checks(spec, World(variables={2: "false"}))
    assert [r["text"] for r in reqs] == ["Must be a weekday.", "guests_staying must not be true."]


# -- the one-line verdict (the older sentence on a record) ---------------------------------------------------------------------


def verdict(spec, world):
    _, tree = evaluate(conditions_of(spec), world, NOW)
    return verdict_for("ran" if tree["verdict"] == "true" else "conditions_false", tree)


@pytest.mark.parametrize("value, text", [
    ("Ready", "Passed: Dishwasher Connect (1) state operationState was 'Ready', not one of 'Run', 'DelayedStart', 'Pause' or 'Finished'"),
    ("Run", "Stopped at: Dishwasher Connect (1) state operationState was 'Run', which is one of 'Run', 'DelayedStart', 'Pause' or 'Finished'"),
])
def test_the_verdict_sentence_for_not_one_of(value, text):
    assert verdict(NEW, dish_world(value)) == text


def test_the_verdict_sentence_for_one_of_and_not_equals_and_unless():
    assert verdict(rule(**{"if": [state(one_of=["Ready", "Standby"])]}), dish_world("Pause")) == (
        "Stopped at: Dishwasher Connect (1) state operationState was 'Pause', not one of 'Ready' or 'Standby'")
    assert verdict(rule(**{"if": [state(not_equals="Run")]}), dish_world("Run")) == (
        "Stopped at: Dishwasher Connect (1) state operationState was 'Run', which it must not be")
    assert verdict(UNLESS, World(variables={2: "false", 4: "true"})).startswith("Stopped at: variable holiday (4) was 'true'")
