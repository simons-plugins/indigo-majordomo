"""`unless` and the list comparisons, through the real validator and the real `evaluate` (no hand-made trees)."""

import itertools
import json
from datetime import datetime

import pytest

from engine_conditions import conditions_of, evaluate
from engine_world import CannotRead
from spec_validation import validate_spec

NOW = datetime(2026, 12, 12, 9, 0, 0)
STATES = ("true", "false", "unknown")
DISH = {"id": 1, "name": "Dishwasher Connect"}
FLAG = {"id": 2, "name": "guests_staying"}
OTHER = {"id": 3, "name": "away"}


class World:
    def __init__(self, devices=None, variables=None):
        self.devices, self.variables = devices or {}, variables or {}

    def read_device_state(self, device_id, state):
        value = self.devices[(device_id, state)]
        if isinstance(value, Exception):
            raise value
        return value

    def read_variable(self, variable_id):
        value = self.variables[variable_id]
        if isinstance(value, Exception):
            raise value
        return value

    def sun_times(self, day):
        raise CannotRead("no sun")


def spec_of(**parts):
    data = {"id": "r", "name": "R", "when": [{"time": "20:30"}], "then": [{"log": "x"}]}
    data.update(parts)
    return data


def verdict_of(spec, world):
    assert validate_spec(spec) == [], [str(p) for p in validate_spec(spec)]
    return evaluate(conditions_of(spec), world, NOW)


def var(n, name="v"):
    return {"variable": {"id": n, "name": f"{name}{n}"}, "equals": "a"}


def world_with(states):
    """Variable n reads "a" (the check holds), "b" (it does not) or cannot be read."""
    w = World()
    for n, state in states.items():
        w.variables[n] = {"true": "a", "false": "b"}.get(state, CannotRead("gone"))
    return w


# -- equivalence with not(any(...)) ---------------------------------------------------------------------------------


@pytest.mark.parametrize("a, b, cond", itertools.product(STATES, STATES, STATES + ("none",)))
def test_unless_is_the_same_verdict_as_a_not_over_an_any_for_every_combination(a, b, cond):
    w = world_with({1: a, 2: b, 3: cond})
    items = [var(3)] if cond != "none" else []
    with_unless = spec_of(unless=[var(1), var(2)], **({"if": items} if items else {}))
    written_out = spec_of(**{"if": items + [{"not": {"any": [var(1), var(2)]}}]})
    got, tree = verdict_of(with_unless, w)
    want, _ = verdict_of(written_out, w)
    assert got == want
    # and the tree is exactly the written-out one, plus the marker on the `not`
    _, other = verdict_of(written_out, w)
    assert _strip(tree) == _strip(other)


def _strip(node):
    node = {k: v for k, v in node.items() if k != "unless"}
    if "children" in node:
        node["children"] = [_strip(c) for c in node["children"]]
    return node


def test_unless_alone_is_allowed_and_it_is_the_only_condition():
    got, tree = verdict_of(spec_of(unless=[var(1)]), world_with({1: "false"}))
    assert got == "true" and len(tree["children"]) == 1


def test_the_tree_carries_the_equivalent_not_over_any_and_marks_the_not():
    _, tree = verdict_of(spec_of(**{"if": [var(3)], "unless": [var(1), var(2)]}), world_with({1: "true", 2: "false", 3: "true"}))
    first, second = tree["children"]
    assert "unless" not in first
    assert (second["kind"], second["unless"], second["children"][0]["kind"]) == ("not", True, "any")
    assert second["verdict"] == "false"


def test_an_unless_item_that_cannot_be_read_is_unknown_unless_something_else_decides_it_false():
    got, _ = verdict_of(spec_of(unless=[var(1)]), world_with({1: "unknown"}))
    assert got == "unknown"
    got, _ = verdict_of(spec_of(**{"if": [var(3)], "unless": [var(1)]}), world_with({1: "unknown", 3: "false"}))
    assert got == "false"
    got, _ = verdict_of(spec_of(unless=[var(1), var(2)]), world_with({1: "unknown", 2: "true"}))
    assert got == "false"  # a held item decides it, whatever the unreadable one is


def test_conditions_of_does_not_change_the_spec_and_adds_nothing_without_unless():
    data = spec_of(**{"if": [var(3)]})
    before = json.dumps(data)
    assert conditions_of(data) == data["if"] and json.dumps(data) == before
    assert conditions_of(spec_of()) == []
    both = spec_of(**{"if": [var(3)], "unless": [var(1)]})
    assert len(conditions_of(both)) == 2 and json.dumps(both) == json.dumps(spec_of(**{"if": [var(3)], "unless": [var(1)]}))


# -- one_of / not_one_of / not_equals -------------------------------------------------------------------------------

LISTS = ["Run", "DelayedStart", "Pause", "Finished"]


def dish(**cmp):
    return {"device": DISH, "state": "operationState", **cmp}


@pytest.mark.parametrize("value, one_of, not_one_of, not_equals", [
    ("Run", "true", "false", "false"),
    ("Ready", "false", "true", "true"),
    ("Finished", "true", "false", "true"),
])
def test_the_comparisons_on_a_device_string(value, one_of, not_one_of, not_equals):
    w = World({(1, "operationState"): value})
    assert verdict_of(spec_of(**{"if": [dish(one_of=LISTS)]}), w)[0] == one_of
    assert verdict_of(spec_of(**{"if": [dish(not_one_of=LISTS)]}), w)[0] == not_one_of
    assert verdict_of(spec_of(**{"if": [dish(not_equals="Run")]}), w)[0] == not_equals


@pytest.mark.parametrize("value, target, expect", [
    (5, [5, 6], "true"), (5.0, [5], "true"), (7, [5, 6], "false"), (True, [True], "true"),
    (True, [1], "unknown"), (1, [True], "unknown"), ("5", [5], "unknown"), (5, ["5"], "unknown"),
    (False, [True, False], "true"),
])
def test_one_of_uses_exactly_the_equality_of_equals(value, target, expect):
    w = World({(1, "operationState"): value})
    assert verdict_of(spec_of(**{"if": [dish(one_of=target)]}), w)[0] == expect
    singles = [verdict_of(spec_of(**{"if": [dish(equals=t)]}), w)[0] for t in target]
    # one_of is true when some single equals is, unknown when any is of another kind, else false
    assert expect == ("unknown" if "unknown" in singles else "true" if "true" in singles else "false")


@pytest.mark.parametrize("value, expect", [(5, "false"), (7, "true"), ("5", "unknown"), (True, "unknown")])
def test_not_equals_is_the_opposite_of_equals_on_a_number(value, expect):
    w = World({(1, "operationState"): value})
    assert verdict_of(spec_of(**{"if": [dish(not_equals=5)]}), w)[0] == expect


def test_the_comparisons_on_a_variable_are_strings():
    w = World(variables={2: "away"})
    var_item = lambda **c: {"variable": FLAG, **c}
    assert verdict_of(spec_of(**{"if": [var_item(one_of=["away", "home"])]}), w)[0] == "true"
    assert verdict_of(spec_of(**{"if": [var_item(not_one_of=["away", "home"])]}), w)[0] == "false"
    assert verdict_of(spec_of(**{"if": [var_item(not_equals="home")]}), w)[0] == "true"
    assert verdict_of(spec_of(**{"if": [var_item(not_equals="away")]}), w)[0] == "false"


@pytest.mark.parametrize("cmp", [{"one_of": LISTS}, {"not_one_of": LISTS}, {"not_equals": "Run"}])
@pytest.mark.parametrize("failure", [CannotRead("offline"), KeyError("gone"), RuntimeError("boom")])
def test_an_unreadable_device_is_unknown_for_all_three_never_true(cmp, failure):
    """The adversarial case: nothing was read, so `not_one_of` and `not_equals` must not be true."""
    got, tree = verdict_of(spec_of(**{"if": [dish(**cmp)]}), World({(1, "operationState"): failure}))
    assert got == "unknown"
    leaf = tree["children"][0]
    assert leaf["verdict"] == "unknown" and "observed" not in leaf and "cannot read" in leaf["reason"]


@pytest.mark.parametrize("cmp", [{"one_of": ["a", "b"]}, {"not_one_of": ["a", "b"]}, {"not_equals": "a"}])
def test_a_missing_variable_is_unknown_for_all_three(cmp):
    got, _ = verdict_of(spec_of(**{"if": [{"variable": FLAG, **cmp}]}), World(variables={2: CannotRead("no variable")}))
    assert got == "unknown"


@pytest.mark.parametrize("cmp", [{"one_of": LISTS}, {"not_one_of": LISTS}, {"not_equals": "Run"}])
def test_an_unreadable_one_of_inside_unless_does_not_let_the_rule_run(cmp):
    got, _ = verdict_of(spec_of(unless=[dish(**cmp)]), World({(1, "operationState"): CannotRead("offline")}))
    assert got == "unknown"


def test_the_node_keeps_the_op_and_the_whole_target_list_and_what_was_read():
    _, tree = verdict_of(spec_of(**{"if": [dish(not_one_of=LISTS)]}), World({(1, "operationState"): "Ready"}))
    leaf = tree["children"][0]
    assert (leaf["op"], leaf["target"], leaf["observed"], leaf["verdict"]) == ("not_one_of", LISTS, "Ready", "true")


def test_a_comparison_that_raises_is_unknown_not_false_or_true(monkeypatch):
    import engine_conditions

    def explode(a, b):
        raise RuntimeError("cannot compare")

    monkeypatch.setattr(engine_conditions, "same_value", explode)
    for cmp in ({"one_of": LISTS}, {"not_one_of": LISTS}, {"not_equals": "Run"}):
        got, tree = verdict_of(spec_of(**{"if": [dish(**cmp)]}), World({(1, "operationState"): "Ready"}))
        assert got == "unknown" and "cannot compare" in tree["children"][0]["reason"]


# -- the example, through the engine ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("dishwasher, guests, outcome, notified", [
    ("Ready", "false", "ran", 1),
    ("Run", "false", "conditions_false", 0),
    ("Ready", "true", "conditions_false", 0),
    (None, "false", "conditions_unknown", 0),  # None: nothing to read, the fake world raises CannotRead
    ("Ready", None, "conditions_unknown", 0),
])
def test_the_dishwasher_example_notifies_only_when_it_is_not_running_and_nobody_is_staying(dishwasher, guests, outcome, notified):
    from engine_fakes import FakeWorld, at, engine_with, load_example, outcomes
    world = FakeWorld()
    if dishwasher is not None:
        world.devices[(1300000013, "operationState")] = dishwasher
    if guests is not None:
        world.variables[1300000012] = guests
    engine, _ = engine_with(load_example("dishwasher-not-running.json"), world=world, now=at(20, 29))
    engine.tick(at(20, 30))
    assert outcomes(engine, "dishwasher-not-running") == [outcome] and len(world.executed) == notified
