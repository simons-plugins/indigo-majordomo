"""Every spec that existed before `unless` and the list comparisons still validates, evaluates and reads the same.

`fixtures/pre_unless_golden.json` was made from the code before that change: for each spec in the corpus (every file in
`examples/` and a table of `if` shapes), the structural problems, the condition tree the engine builds, the words of the
checks (the one-line verdict is not kept here: its wording for a failed `equals` changed on purpose), and (for a spec with no `not`, whose sentence is allowed to change) its lead and summary line.
"""

import glob
import json
import os
from datetime import datetime, time

import pytest

from check_words import explain_checks
from describe import lead, summarise
from engine_conditions import evaluate
from spec_validation import validate_spec

HERE = os.path.dirname(os.path.abspath(__file__))
GOLDEN = os.path.join(HERE, "fixtures", "pre_unless_golden.json")
NOW = datetime(2026, 12, 12, 9, 0, 0)  # a Saturday

DEV = {"id": 1717661374, "name": "Dishwasher Connect"}
VAR = {"id": 4400, "name": "houseMode"}
STATE = {"device": DEV, "state": "operationState"}


def _equals(value):
    return dict(STATE, equals=value)


IF_TABLE = {
    "none": None,
    "equals": [_equals("Run")],
    "numbers": [{"device": DEV, "state": "power", "above": 5}, {"device": DEV, "state": "power", "at_most": 9}],
    "variable": [{"variable": VAR, "equals": "away"}],
    "any": [{"any": [_equals("Run"), _equals("Pause")]}],
    "all": [{"all": [_equals("Run"), {"variable": VAR, "equals": "away"}]}],
    "not": [{"not": _equals("Run")}],
    "not_any": [{"not": {"any": [_equals("Run"), _equals("Pause"), _equals("Finished")]}}],
    "not_not": [{"not": {"not": _equals("Run")}}],
    "not_all": [{"not": {"all": [_equals("Run"), {"variable": VAR, "equals": "away"}]}}],
    "calendar": [{"calendar": {"weekday": ["weekends"]}}],
    "sun": [{"sun": "down"}],
    "window": [{"after": "22:00", "before": "06:00"}],
    "mixed": [{"calendar": {"weekday": ["weekdays"]}}, {"sun": "up"}, _equals("Ready"),
              {"any": [{"variable": VAR, "equals": "home"}, {"after": "17:00"}]}],
}


class World:
    def read_device_state(self, device_id, state):
        return {"operationState": "Ready", "power": 7}[state]

    def read_variable(self, variable_id):
        return "home"

    def sun_times(self, day):
        return datetime.combine(day, time(7, 0)), datetime.combine(day, time(17, 0))


def corpus() -> dict:
    out = {}
    for path in sorted(glob.glob(os.path.join(HERE, "..", "examples", "*.json"))):
        with open(path, encoding="utf-8") as handle:
            out["example:" + os.path.basename(path)] = json.load(handle)
    for name, items in IF_TABLE.items():
        spec = {"id": "r", "name": "R", "when": [{"time": "20:30"}, {"time": "22:00"}],
                "then": [{"device": {"id": 5, "name": "Lamp"}, "turn": "on"}]}
        if items is not None:
            spec["if"] = items
        out["table:" + name] = spec
    return out


def snapshot(spec: dict) -> dict:
    items = spec.get("if", [])
    verdict, tree = evaluate(items, World(), NOW)
    why, requirements = explain_checks("ran" if verdict == "true" else "conditions_false", tree)
    out = {"problems": [str(p) for p in validate_spec(spec)], "verdict": verdict, "tree": tree, "why": why,
           "requirements": requirements}
    if "not" not in json.dumps(items):
        out["lead"], out["summary"] = lead(spec), summarise(spec)
    return out


with open(GOLDEN, encoding="utf-8") as _handle:
    _GOLDEN = json.load(_handle)  # made from the old code; an example added later has no entry and is not compared


def test_the_golden_covers_the_corpus_it_was_made_from():
    assert len(_GOLDEN) >= 20 and set(_GOLDEN) <= set(corpus())


@pytest.mark.parametrize("name", sorted(_GOLDEN))
def test_a_spec_from_before_validates_evaluates_and_reads_as_it_did(name):
    assert json.loads(json.dumps(snapshot(corpus()[name]))) == _GOLDEN[name]
