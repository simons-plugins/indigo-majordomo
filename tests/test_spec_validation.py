"""Structural validation of automation specs."""

import copy
import glob
import json
import os

import pytest

from spec_validation import parse_duration, validate_spec, validate_spec_text

EXAMPLES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "examples")
EXAMPLE_FILES = sorted(glob.glob(os.path.join(EXAMPLES, "*.json")))

DEV = {"id": 10, "name": "Lamp"}
VAR = {"id": 20, "name": "mode"}


def good():
    return {
        "id": "porch",
        "name": "Porch",
        "when": [{"device": DEV, "state": "onOffState", "becomes": True}],
        "then": [{"log": "hi"}],
    }


def paths(problems):
    return [p.path for p in problems]


def only(problems, path):
    assert paths(problems) == [path], [str(p) for p in problems]
    return problems[0].message


def test_there_are_example_files():
    assert len(EXAMPLE_FILES) >= 6


@pytest.mark.parametrize("path", EXAMPLE_FILES, ids=os.path.basename)
def test_every_example_passes(path):
    stem = os.path.basename(path)[: -len(".json")]
    with open(path, encoding="utf-8") as handle:
        problems = validate_spec_text(handle.read(), stem)
    assert problems == [], [str(p) for p in problems]


def test_minimal_spec_is_valid():
    assert validate_spec(good()) == []


# ---- top level --------------------------------------------------------------

def test_unknown_top_level_key_is_an_error_naming_allowed_keys():
    spec = good()
    spec["becoms"] = 1
    message = only(validate_spec(spec), "becoms")
    assert "unknown key" in message and "when" in message


def test_unknown_key_nested_in_when_item():
    spec = good()
    spec["when"][0]["becoms"] = True
    only(validate_spec(spec), "when[0].becoms")


def test_non_object_document():
    assert paths(validate_spec([1])) == ["(document)"]


def test_invalid_json_is_a_problem_not_an_exception():
    problems = validate_spec_text("{not json")
    assert len(problems) == 1 and problems[0].kind == "invalid_json"


def test_duplicate_json_key_is_reported():
    problems = validate_spec_text('{"id": "a", "id": "b"}')
    assert any("duplicate key 'id'" in p.message for p in problems)


@pytest.mark.parametrize("bad", ["Porch", "a_b", "a--b", "-a", "a-", "", "a b", 5, None])
def test_bad_id(bad):
    spec = good()
    spec["id"] = bad
    only(validate_spec(spec), "id")


def test_missing_id_name_when_then_all_reported_together():
    problems = validate_spec({})
    assert sorted(paths(problems)) == ["id", "name", "then", "when"]


def test_id_must_match_file_name():
    message = only(validate_spec(good(), "other"), "id")
    assert "'other'" in message and "'porch'" in message


def test_id_matching_file_name_passes():
    assert validate_spec(good(), "porch") == []


def test_empty_name():
    spec = good()
    spec["name"] = "  "
    only(validate_spec(spec), "name")


def test_description_must_be_string_but_may_be_empty():
    spec = good()
    spec["description"] = ""
    assert validate_spec(spec) == []
    spec["description"] = 3
    only(validate_spec(spec), "description")


def test_enabled_must_be_bool():
    spec = good()
    spec["enabled"] = "yes"
    only(validate_spec(spec), "enabled")


@pytest.mark.parametrize("mode", ["skip", "restart", "queue"])
def test_valid_modes(mode):
    spec = good()
    spec["mode"] = mode
    assert validate_spec(spec) == []


def test_bad_mode_names_allowed_values():
    spec = good()
    spec["mode"] = "parallel"
    message = only(validate_spec(spec), "mode")
    assert "skip" in message and "restart" in message and "queue" in message


def test_empty_when_is_an_error():
    spec = good()
    spec["when"] = []
    only(validate_spec(spec), "when")


def test_empty_then_is_an_error():
    spec = good()
    spec["then"] = []
    only(validate_spec(spec), "then")


def test_when_must_be_a_list():
    spec = good()
    spec["when"] = {"time": "10:00"}
    only(validate_spec(spec), "when")


def test_empty_if_list_is_allowed():
    spec = good()
    spec["if"] = []
    assert validate_spec(spec) == []


# ---- references -------------------------------------------------------------

@pytest.mark.parametrize("ref,path", [
    ({"id": 1}, "when[0].device.name"),
    ({"name": "x"}, "when[0].device.id"),
    ({"id": 0, "name": "x"}, "when[0].device.id"),
    ({"id": -3, "name": "x"}, "when[0].device.id"),
    ({"id": "7", "name": "x"}, "when[0].device.id"),
    ({"id": True, "name": "x"}, "when[0].device.id"),
    ({"id": 1.5, "name": "x"}, "when[0].device.id"),
    ({"id": 1, "name": ""}, "when[0].device.name"),
    ({"id": 1, "name": "x", "extra": 1}, "when[0].device.extra"),
])
def test_bad_reference(ref, path):
    spec = good()
    spec["when"][0]["device"] = ref
    only(validate_spec(spec), path)


def test_reference_must_be_object():
    spec = good()
    spec["when"][0]["device"] = 12
    only(validate_spec(spec), "when[0].device")


# ---- when -------------------------------------------------------------------

def test_when_item_with_no_kind():
    spec = good()
    spec["when"] = [{}]
    only(validate_spec(spec), "when[0]")


def test_when_item_with_two_kinds():
    spec = good()
    spec["when"] = [{"time": "10:00", "every": "5m"}]
    only(validate_spec(spec), "when[0]")


def test_when_two_comparisons_at_once():
    spec = good()
    spec["when"][0]["above"] = 3
    message = only(validate_spec(spec), "when[0]")
    assert "exactly one comparison" in message


def test_when_zero_comparisons():
    spec = good()
    del spec["when"][0]["becomes"]
    only(validate_spec(spec), "when[0]")


def test_when_missing_state():
    spec = good()
    del spec["when"][0]["state"]
    only(validate_spec(spec), "when[0].state")


@pytest.mark.parametrize("value", [True, "x", 3, 2.5, 0])
def test_becomes_takes_any_scalar(value):
    spec = good()
    spec["when"][0]["becomes"] = value
    assert validate_spec(spec) == []


@pytest.mark.parametrize("value", [None, [1], {"a": 1}])
def test_becomes_rejects_non_scalars(value):
    spec = good()
    spec["when"][0]["becomes"] = value
    only(validate_spec(spec), "when[0].becomes")


@pytest.mark.parametrize("key", ["above", "below", "at_least", "at_most"])
@pytest.mark.parametrize("value", ["5", True, None])
def test_numeric_comparisons_reject_non_numbers(key, value):
    spec = good()
    del spec["when"][0]["becomes"]
    spec["when"][0][key] = value
    only(validate_spec(spec), f"when[0].{key}")


def test_numeric_comparison_accepts_negative_and_float():
    spec = good()
    del spec["when"][0]["becomes"]
    spec["when"][0]["above"] = -12.5
    assert validate_spec(spec) == []


def test_changes_must_be_true():
    spec = good()
    del spec["when"][0]["becomes"]
    spec["when"][0]["changes"] = False
    only(validate_spec(spec), "when[0].changes")
    spec["when"][0]["changes"] = True
    assert validate_spec(spec) == []


def test_variable_when():
    spec = good()
    spec["when"] = [{"variable": VAR, "changes": True, "for": "2h"}]
    assert validate_spec(spec) == []
    spec["when"][0]["state"] = "x"
    only(validate_spec(spec), "when[0].state")


def test_time_when_rejects_for():
    spec = good()
    spec["when"] = [{"time": "10:00", "for": "5m"}]
    only(validate_spec(spec), "when[0].for")


def test_interval_when():
    spec = good()
    spec["when"] = [{"every": "10m"}]
    assert validate_spec(spec) == []
    spec["when"] = [{"every": "10 minutes"}]
    only(validate_spec(spec), "when[0].every")


@pytest.mark.parametrize("bad", ["10", "0m", "-5m", "5d", "1.5h", " 5m", "5 m", "05m", "m", "", 5, None, "5M"])
def test_bad_duration(bad):
    spec = good()
    spec["when"][0]["for"] = bad
    message = only(validate_spec(spec), "when[0].for")
    assert "s, m or h" in message


@pytest.mark.parametrize("text,seconds", [("90s", 90), ("10m", 600), ("2h", 7200), ("1s", 1)])
def test_parse_duration(text, seconds):
    assert parse_duration(text) == seconds


@pytest.mark.parametrize("bad", ["0s", "5", "m", "-1m", 5, None])
def test_parse_duration_rejects(bad):
    with pytest.raises(ValueError):
        parse_duration(bad)


@pytest.mark.parametrize("ok", ["00:00", "23:59", "07:05", "sunrise", "sunset", "sunset-20m", "sunrise+1h", "sunset+90s"])
def test_good_times(ok):
    spec = good()
    spec["when"] = [{"time": ok}]
    assert validate_spec(spec) == []


@pytest.mark.parametrize("bad", ["24:00", "7:05", "12:60", "noon", "sunset-20", "sunset+0m", "sunset 20m", "sunset-20d",
                                 "sunset+", "10:00+5m", 1000, None, ""])
def test_bad_times(bad):
    spec = good()
    spec["when"] = [{"time": bad}]
    message = only(validate_spec(spec), "when[0].time")
    assert "HH:MM" in message and "sunset" in message


# ---- if ---------------------------------------------------------------------

def with_if(*items):
    spec = good()
    spec["if"] = list(items)
    return spec


def test_if_device_and_variable_equals():
    spec = with_if({"device": DEV, "state": "s", "equals": "x"}, {"variable": VAR, "equals": "true"})
    assert validate_spec(spec) == []


def test_if_rejects_becomes_and_changes_and_for():
    spec = with_if({"device": DEV, "state": "s", "becomes": 1})
    assert sorted(paths(validate_spec(spec))) == ["if[0]", "if[0].becomes"]  # unknown key, and no valid comparison left
    spec = with_if({"variable": VAR, "above": 1, "for": "5m"})
    only(validate_spec(spec), "if[0].for")


def test_if_two_comparisons():
    spec = with_if({"variable": VAR, "equals": "a", "above": 1})
    only(validate_spec(spec), "if[0]")


def test_if_time_window():
    assert validate_spec(with_if({"after": "18:00"})) == []
    assert validate_spec(with_if({"before": "sunrise"})) == []
    assert validate_spec(with_if({"after": "sunset", "before": "23:00"})) == []


def test_if_empty_time_window():
    only(validate_spec(with_if({})), "if[0]")


def test_if_time_window_bad_time_and_extra_key():
    spec = with_if({"after": "6pm", "before": "23:00", "x": 1})
    assert sorted(paths(validate_spec(spec))) == ["if[0].after", "if[0].x"]


def test_if_sun():
    assert validate_spec(with_if({"sun": "up"})) == []
    message = only(validate_spec(with_if({"sun": "set"})), "if[0].sun")
    assert "up" in message and "down" in message


def test_empty_any_and_all():
    only(validate_spec(with_if({"any": []})), "if[0].any")
    only(validate_spec(with_if({"all": []})), "if[0].all")


def test_any_must_be_list():
    only(validate_spec(with_if({"any": {"sun": "up"}})), "if[0].any")


def test_if_item_mixing_kinds():
    only(validate_spec(with_if({"sun": "up", "any": [{"sun": "up"}]})), "if[0]")


def test_not_takes_one_item_not_a_list():
    only(validate_spec(with_if({"not": [{"sun": "up"}]})), "if[0].not")


def test_nested_paths_at_depth_three():
    bad_variable = {"variable": {"id": -1, "name": "v"}, "equals": "x"}
    spec = with_if(
        {"sun": "up"},
        {"any": [{"sun": "down"}, {"all": [{"sun": "up"}, {"not": {"any": [{"sun": "up"}, bad_variable]}}]}]},
    )
    only(validate_spec(spec), "if[1].any[1].all[1].not.any[1].variable.id")


def test_nested_unknown_key_path():
    spec = with_if({"any": [{"all": [{"not": {"sun": "up", "x": 1}}]}]})
    only(validate_spec(spec), "if[0].any[0].all[0].not.x")


def test_deep_valid_nesting():
    item = {"sun": "up"}
    for _ in range(30):
        item = {"not": {"any": [item]}}
    assert validate_spec(with_if(item)) == []


# ---- then -------------------------------------------------------------------

def with_then(*steps):
    spec = good()
    spec["then"] = list(steps)
    return spec


@pytest.mark.parametrize("step", [
    {"device": DEV, "turn": "on"},
    {"device": DEV, "turn": "off"},
    {"device": DEV, "turn": "toggle"},
    {"device": DEV, "brightness": 0},
    {"device": DEV, "brightness": 100},
    {"device": DEV, "heat_setpoint": 18.5},
    {"device": DEV, "cool_setpoint": 24},
    {"variable": VAR, "set": "true"},
    {"action_group": {"id": 5, "name": "G"}},
    {"plugin_action": {"plugin_id": "com.x", "action_id": "go"}},
    {"plugin_action": {"plugin_id": "com.x", "action_id": "go", "device": DEV, "props": {"a": 1}}},
    {"delay": "30s"},
    {"log": "text"},
    {"notify": {"message": "m"}},
    {"notify": {"message": "m", "title": "t", "via": "domio"}},
    {"notify": {"message": "m", "via": ["a", "b"]}},
])
def test_every_step_kind_is_accepted(step):
    assert validate_spec(with_then(step)) == []


@pytest.mark.parametrize("step,path", [
    ({"device": DEV, "brightness": 101}, "then[0].brightness"),
    ({"device": DEV, "brightness": -1}, "then[0].brightness"),
    ({"device": DEV, "brightness": 50.5}, "then[0].brightness"),
    ({"device": DEV, "brightness": True}, "then[0].brightness"),
    ({"device": DEV, "brightness": "50"}, "then[0].brightness"),
    ({"device": DEV, "turn": "ON"}, "then[0].turn"),
    ({"device": DEV, "turn": True}, "then[0].turn"),
    ({"device": DEV}, "then[0]"),
    ({"device": DEV, "turn": "on", "brightness": 5}, "then[0]"),
    ({"device": DEV, "heat_setpoint": "18"}, "then[0].heat_setpoint"),
    ({"device": DEV, "cool_setpoint": None}, "then[0].cool_setpoint"),
    ({"variable": VAR}, "then[0].set"),
    ({"variable": VAR, "set": 1}, "then[0].set"),
    ({"variable": VAR, "set": True}, "then[0].set"),
    ({"action_group": 5}, "then[0].action_group"),
    ({"action_group": {"id": 5}}, "then[0].action_group.name"),
    ({"plugin_action": {"action_id": "go"}}, "then[0].plugin_action.plugin_id"),
    ({"plugin_action": {"plugin_id": "p"}}, "then[0].plugin_action.action_id"),
    ({"plugin_action": {"plugin_id": "p", "action_id": ""}}, "then[0].plugin_action.action_id"),
    ({"plugin_action": {"plugin_id": "p", "action_id": "a", "props": []}}, "then[0].plugin_action.props"),
    ({"plugin_action": {"plugin_id": "p", "action_id": "a", "device": 3}}, "then[0].plugin_action.device"),
    ({"plugin_action": {"plugin_id": "p", "action_id": "a", "x": 1}}, "then[0].plugin_action.x"),
    ({"delay": "0s"}, "then[0].delay"),
    ({"delay": 5}, "then[0].delay"),
    ({"log": ""}, "then[0].log"),
    ({"log": 5}, "then[0].log"),
    ({"notify": {}}, "then[0].notify.message"),
    ({"notify": {"message": ""}}, "then[0].notify.message"),
    ({"notify": {"message": "m", "title": 4}}, "then[0].notify.title"),
    ({"notify": {"message": "m", "via": []}}, "then[0].notify.via"),
    ({"notify": {"message": "m", "via": ["a", ""]}}, "then[0].notify.via[1]"),
    ({"notify": {"message": "m", "via": ""}}, "then[0].notify.via"),
    ({"notify": {"message": "m", "via": 3}}, "then[0].notify.via"),
    ({"notify": {"message": "m", "colour": "red"}}, "then[0].notify.colour"),
    ({"notify": "hello"}, "then[0].notify"),
    ({"log": "x", "delay": "5s"}, "then[0]"),
    ({}, "then[0]"),
    ({"if": []}, "then[0]"),
    ("log", "then[0]"),
])
def test_bad_step(step, path):
    only(validate_spec(with_then(step)), path)


def test_brightness_message_names_range():
    message = only(validate_spec(with_then({"device": DEV, "brightness": 101})), "then[0].brightness")
    assert "0 to 100" in message


# ---- many problems at once ----------------------------------------------------

def test_all_problems_are_collected_with_correct_paths():
    spec = {
        "id": "Bad Id",
        "name": "",
        "becoms": 1,
        "mode": "x",
        "when": [{"time": "25:00"}, {"every": "0m"}, {"device": {"id": 1}, "state": "s"}],
        "if": [{"any": []}],
        "then": [{"log": ""}, {"device": DEV, "brightness": 101}],
    }
    assert sorted(paths(validate_spec(spec))) == sorted([
        "id", "name", "becoms", "mode", "when[0].time", "when[1].every", "when[2].device.name", "when[2]",
        "if[0].any", "then[0].log", "then[1].brightness",
    ])


def test_validation_does_not_mutate_the_spec():
    spec = with_then({"device": DEV, "brightness": 101})
    before = copy.deepcopy(spec)
    validate_spec(spec)
    assert spec == before


def test_problem_messages_are_strings_for_an_agent():
    for p in validate_spec({"id": 1}):
        assert p.path and p.message and str(p) == f"{p.path}: {p.message}"


def test_text_roundtrip_matches_dict_validation():
    spec = with_then({"device": DEV, "brightness": 101})
    assert validate_spec_text(json.dumps(spec)) == validate_spec(spec)
