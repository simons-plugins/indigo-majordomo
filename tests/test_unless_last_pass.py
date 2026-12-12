"""Last pass: a sweep over every leaf kind and verdict, and the survivors of a mutation review."""

import json
from datetime import datetime, time

import pytest

from check_words import explain_checks, FAULT_WHY
from describe import lead, only_if_lines, summarise
from engine_conditions import conditions_of, evaluate
from engine_world import CannotRead
from spec_validation import validate_spec

NOW = datetime(2026, 12, 12, 9, 0, 0)  # a Saturday, 09:00
DISH = {"id": 1, "name": "Dishwasher Connect"}
VAR = {"id": 9, "name": "v"}


class SweepWorld:
    """Reads succeed with `value`, or raise CannotRead; sun times are 07:00 to 17:00, or raise."""

    def __init__(self, value="Ready", readable=True):
        self.value, self.readable = value, readable

    def read_device_state(self, device_id, state):
        if not self.readable:
            raise CannotRead("offline")
        return self.value

    def read_variable(self, variable_id):
        if not self.readable:
            raise CannotRead("gone")
        return self.value

    def sun_times(self, day):
        if not self.readable:
            raise CannotRead("no sun times")
        return datetime.combine(day, time(7, 0)), datetime.combine(day, time(17, 0))


def rule(**parts):
    data = {"id": "r", "name": "R", "when": [{"time": "20:30"}], "then": [{"log": "x"}]}
    data.update(parts)
    assert validate_spec(data) == [], [str(p) for p in validate_spec(data)]
    return data


def dev(**cmp):
    return {"device": DISH, "state": "operationState", **cmp}


# (item, the world that makes it true, false, unknown)
LEAVES = {
    "device equals": (dev(equals="Ready"), SweepWorld("Ready"), SweepWorld("Run"), SweepWorld(readable=False)),
    "device not_equals": (dev(not_equals="Run"), SweepWorld("Ready"), SweepWorld("Run"), SweepWorld(readable=False)),
    "device one_of": (dev(one_of=["Ready", "Idle"]), SweepWorld("Ready"), SweepWorld("Run"), SweepWorld(readable=False)),
    "device not_one_of": (dev(not_one_of=["Run", "Pause"]), SweepWorld("Ready"), SweepWorld("Run"),
                          SweepWorld(readable=False)),
    "device above": (dev(above=5), SweepWorld(7), SweepWorld(3), SweepWorld("x")),
    "device kind mismatch": (dev(equals="on"), None, None, SweepWorld(True)),
    "variable": ({"variable": VAR, "equals": "a"}, SweepWorld("a"), SweepWorld("b"), SweepWorld(readable=False)),
    "sun": ({"sun": "up"}, SweepWorld(), None, SweepWorld(readable=False)),
    "window": ({"after": "08:00", "before": "10:00"}, SweepWorld(), SweepWorld(), SweepWorld(readable=False)),
    "window with sun": ({"after": "sunrise", "before": "sunset"}, SweepWorld(), None, SweepWorld(readable=False)),
    "calendar": ({"calendar": {"weekday": ["weekends"]}}, SweepWorld(), SweepWorld(), None),
}


def cases():
    for name, (item, true, false, unknown) in LEAVES.items():
        for verdict, world in (("true", true), ("false", false), ("unknown", unknown)):
            if world is not None:
                yield name, item, verdict, world


def shapes(item):
    other = {"variable": VAR, "equals": "a"}
    return {"bare": [item], "under not": [{"not": item}], "in any": [{"any": [item, {"sun": "up"}]}],
            "in unless": None, "with a second leaf": [other, item]}


@pytest.mark.parametrize("name, item, verdict, world", list(cases()), ids=lambda v: v if isinstance(v, str) else "")
def test_every_leaf_kind_and_verdict_is_put_into_words_with_no_fault(name, item, verdict, world):
    for shape, items in shapes(item).items():
        spec = rule(unless=[item]) if items is None else rule(**{"if": items})
        got, tree = evaluate(conditions_of(spec), world, NOW)
        for outcome in ("ran", "conditions_false", "conditions_unknown"):
            fault: list = []
            why, reqs = explain_checks(outcome, tree, fault)
            assert fault == [], (name, verdict, shape, fault)
            assert why != FAULT_WHY and reqs, (name, verdict, shape, why)
            assert all(r["text"] for r in reqs)


@pytest.mark.parametrize("verdict", ["true", "false", "unknown"])
def test_a_node_of_a_kind_nobody_knows_is_worded_from_its_own_text_with_no_fault(verdict):
    tree = {"kind": "all", "verdict": verdict, "children": [{"kind": "mystery", "verdict": verdict, "detail": "a mystery"}]}
    fault: list = []
    why, reqs = explain_checks("conditions_false", tree, fault)
    assert fault == [] and why != FAULT_WHY and reqs[0]["text"] == "a mystery."


def test_the_regression_case_a_sun_leaf_that_cannot_be_read_beside_a_not_equals():
    spec = rule(**{"if": [{"any": [dev(not_equals="Run"), {"sun": "up"}]}]})
    verdict, tree = evaluate(conditions_of(spec), SweepWorld("Ready", readable=True), NOW)
    assert verdict == "true"

    class NoSun(SweepWorld):
        def sun_times(self, day):
            raise CannotRead("no sun times")

    verdict, tree = evaluate(conditions_of(spec), NoSun("Ready"), NOW)
    fault: list = []
    why, reqs = explain_checks("ran", tree, fault)
    assert fault == [] and verdict == "true"
    assert reqs[1] == {"text": "Dishwasher Connect operationState is not Run.", "found": "It was Ready.", "met": "yes",
                       "depth": 1}
    assert reqs[0]["text"] == "At least one of these must be true:" and reqs[2]["met"] == "unknown"
    spec = rule(**{"if": [{"any": [dev(not_one_of=["Run", "Pause"]), {"sun": "up"}]}]})
    _, tree = evaluate(conditions_of(spec), NoSun("Ready"), NOW)
    assert explain_checks("ran", tree)[1][1]["text"] == "Dishwasher Connect operationState is not Run or Pause."
