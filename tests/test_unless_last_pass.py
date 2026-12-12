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


# -- survivors of the mutation review ------------------------------------------------------------------------------------------


def test_a_not_over_a_calendar_keeps_its_not_in_the_lead_and_the_page_line():
    spec = rule(**{"if": [{"not": {"calendar": {"weekday": ["weekends"]}}}]})
    assert lead(spec) == "At 20:30, if not on weekends, it will write to the log."
    assert only_if_lines(spec) == ["not on weekends"]
    weekdays = rule(**{"if": [{"not": {"calendar": {"weekday": ["weekdays"]}}}]})
    assert only_if_lines(weekdays) == ["not on weekdays"]


LOADED = ["test_agent_actions", "test_plugin"]


def test_explain_marks_the_not_built_from_unless_and_only_that_one(loaded, indigo):
    from bridge_check import assert_envelope
    from test_agent_actions import call
    data = rule(id="mark", **{"if": [{"not": {"any": [{"variable": VAR, "equals": "a"}]}}]},
                unless=[{"variable": VAR, "equals": "b"}])
    top = json.loads(assert_envelope(call(loaded, indigo, "explain", spec=json.dumps(data)), True)["conditionsJson"])
    assert [(c["path"], c["kind"], c.get("unless")) for c in top["children"]] == [("if[0]", "not", None),
                                                                                     ("unless", "not", True)]


def test_a_damaged_record_with_a_list_comparison_whose_target_is_not_a_list_is_worded_from_its_own_text():
    for target in ("Run", [], None):
        tree = {"kind": "all", "verdict": "false", "children": [{
            "kind": "device", "verdict": "false", "name": "Dishwasher Connect", "state": "operationState", "op": "one_of",
            "target": target, "observed": "Idle", "subject": "S", "detail": "device 1 one_of damaged"}]}
        fault: list = []
        why, reqs = explain_checks("conditions_false", tree, fault)
        assert fault == []
        assert why == "device 1 one_of damaged did not hold."
        assert reqs == [{"text": "device 1 one_of damaged.", "found": "", "met": "no", "depth": 0}]


def test_a_top_level_not_over_any_in_if_reads_unless_in_the_lead_and_the_page_lines():
    spec = rule(**{"if": [{"not": {"any": [{"variable": VAR, "equals": "a"}, {"variable": {"id": 10, "name": "w"}, "equals": "b"}]}}]})
    assert lead(spec) == "At 20:30, unless variable v is 'a' or variable w is 'b', it will write to the log."
    assert only_if_lines(spec) == ["unless variable v is 'a' or variable w is 'b'"]
    assert summarise(spec) == "At 20:30, unless variable v is 'a' or variable w is 'b': write to the log."


from test_agent_actions import loaded  # noqa: E402,F401
from test_plugin import clock, plugin  # noqa: E402,F401
