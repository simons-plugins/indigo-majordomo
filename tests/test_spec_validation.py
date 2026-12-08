"""Structural validation of automation specs."""

import copy
import glob
import json
import os

import pytest

from spec_validation import ROOT, TimeOfDay, parse_duration, parse_time, validate_spec, validate_spec_text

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
    message = only(validate_spec(spec), "enabled")
    assert "must be true or false" in message  # a non-boolean keeps its own error, not the retirement notice


def test_enabled_true_and_absent_are_accepted_and_have_no_effect():
    spec = good()
    assert "enabled" not in spec and validate_spec(spec) == []
    spec["enabled"] = True
    assert validate_spec(spec) == []


def test_enabled_false_is_refused_and_says_to_switch_the_device_off_instead():
    spec = good()
    spec["enabled"] = False
    message = only(validate_spec(spec), "enabled")
    assert "retired" in message and "switch its Indigo device off" in message and "delete" in message
    assert "must be true or false" not in message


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


@pytest.mark.parametrize("ok", ["00:00", "23:59", "07:05", "sunrise", "sunset", "sunset-20m", "sunrise+1h",
                                "sunset+90s"])
def test_good_times(ok):
    spec = good()
    spec["when"] = [{"time": ok}]
    assert validate_spec(spec) == []


@pytest.mark.parametrize("bad", ["24:00", "7:05", "12:60", "noon", "sunset-20", "sunset+0m", "sunset 20m",
                                 "sunset-20d", "sunset+", "10:00+5m", 1000, None, ""])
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
    spec = with_if({"device": DEV, "state": "s", "changes": True})
    assert sorted(paths(validate_spec(spec))) == ["if[0]", "if[0].changes"]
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


def test_deep_valid_nesting_up_to_the_limit():
    item = {"sun": "up"}
    for _ in range(8):
        item = {"not": {"any": [item]}}  # 16 groups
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
    {"device": DEV, "heat_setpoint": 18},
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


# ---- review fixes -------------------------------------------------------------

def nested(kind_chain, leaf=None):
    """Wrap `leaf` in the given chain of group kinds, innermost last."""
    item = leaf or {"sun": "up"}
    for kind in reversed(kind_chain):
        item = {kind: item if kind == "not" else [item]}
    return item


def group_path(kind_chain, count):
    path = "if[0]"
    for kind in kind_chain[:count]:
        path += f".{kind}" if kind == "not" else f".{kind}[0]"
    return path


# A1: a trailing newline must not slip past an anchor

@pytest.mark.parametrize("bad", ["porch\n", "\nporch", "porch\r\n"])
def test_id_with_newline_is_rejected(bad):
    spec = good()
    spec["id"] = bad
    only(validate_spec(spec), "id")


@pytest.mark.parametrize("bad", ["23:00\n", "sunset\n", "sunrise+1h\n", "sunset-20m\n"])
def test_time_with_trailing_newline_is_rejected(bad):
    spec = good()
    spec["when"] = [{"time": bad}]
    only(validate_spec(spec), "when[0].time")
    with pytest.raises(ValueError):
        parse_time(bad)


@pytest.mark.parametrize("bad", ["10m\n", "10m\r\n"])
def test_duration_with_trailing_newline_is_rejected(bad):
    with pytest.raises(ValueError):
        parse_duration(bad)
    spec = good()
    spec["when"] = [{"every": bad}]
    only(validate_spec(spec), "when[0].every")


# A2: crashes become problems

def test_nesting_beyond_the_limit_is_one_problem_at_the_cut_off():
    chain = ["not"] * 17
    problems = validate_spec(with_if(nested(chain)))
    assert paths(problems) == [group_path(chain, 16)]
    assert "16" in problems[0].message


def test_nesting_exactly_at_the_limit_is_fine_and_one_more_is_not():
    assert validate_spec(with_if(nested(["not"] * 16))) == []
    assert len(validate_spec(with_if(nested(["not"] * 17)))) == 1


def test_a_thousand_deep_mixed_groups_do_not_crash():
    chain = ["any", "all", "not"] * 334
    problems = validate_spec(with_if(nested(chain)))
    assert paths(problems) == [group_path(chain, 16)]


def test_nesting_limit_counts_each_branch_not_the_total():
    wide = {"all": [nested(["not"] * 10) for _ in range(30)]}
    assert validate_spec(with_if(wide)) == []


@pytest.mark.parametrize("text", ["[" * 100000, '{"a":' * 100000, "[" * 100000 + "]" * 100000])
def test_pathologically_deep_json_is_an_invalid_json_problem(text):
    problems = validate_spec_text(text)
    assert [(p.path, p.kind) for p in problems] == [(ROOT, "invalid_json")]


def test_huge_integers_are_problems_not_overflow_errors():
    spec = good()
    spec["when"][0] = {"device": DEV, "state": "s", "above": 10 ** 400}
    message = only(validate_spec(spec), "when[0].above")
    assert "finite" in message
    spec = with_then({"device": DEV, "heat_setpoint": 10 ** 400})
    assert "finite" in only(validate_spec(spec), "then[0].heat_setpoint")
    text = '{"id": "a", "name": "A", "when": [{"device": {"id": 1, "name": "x"}, "state": "s", "above": %s}], ' \
           '"then": [{"log": "x"}]}' % ("9" * 400)
    problems = validate_spec_text(text)
    assert paths(problems) == ["when[0].above"]


def test_huge_integer_in_becomes_is_a_problem_too():
    spec = good()
    spec["when"][0]["becomes"] = 10 ** 400
    only(validate_spec(spec), "when[0].becomes")


@pytest.mark.parametrize("value", [None, 5, b"{}", ["{}"], {"id": "a"}])
def test_non_text_input_is_a_problem_not_an_exception(value):
    problems = validate_spec_text(value)
    assert len(problems) == 1 and problems[0].path == ROOT


# A3: the echoed value is bounded and never raises

def test_echoed_value_is_truncated():
    spec = good()
    spec["name"] = ["x" * 5000]
    message = only(validate_spec(spec), "name")
    assert len(message) < 250 and "..." in message


class _Bomb:
    def __repr__(self):
        raise RuntimeError("no repr")

    __str__ = __repr__


def _circular():
    items = []
    items.append(items)
    return items


@pytest.mark.parametrize("value", [_Bomb(), _circular(), [[]] * 1, {"a": {_Bomb(): 1}}])
def test_echo_never_raises(value):
    spec = good()
    spec["name"] = value
    only(validate_spec(spec), "name")


def test_echo_survives_deeply_nested_values():
    deep = []
    for _ in range(5000):
        deep = [deep]
    spec = good()
    spec["name"] = deep
    only(validate_spec(spec), "name")


# A4: non-finite numbers say so

@pytest.mark.parametrize("number", [float("nan"), float("inf"), float("-inf")])
@pytest.mark.parametrize("build,path", [
    (lambda n: {"when": [{"device": DEV, "state": "s", "above": n}]}, "when[0].above"),
    (lambda n: {"when": [{"variable": VAR, "at_most": n}]}, "when[0].at_most"),
    (lambda n: {"when": [{"device": DEV, "state": "s", "becomes": n}]}, "when[0].becomes"),
    (lambda n: {"if": [{"device": DEV, "state": "s", "below": n}]}, "if[0].below"),
    (lambda n: {"if": [{"device": DEV, "state": "s", "equals": n}]}, "if[0].equals"),
    (lambda n: {"then": [{"device": DEV, "heat_setpoint": n}]}, "then[0].heat_setpoint"),
    (lambda n: {"then": [{"device": DEV, "cool_setpoint": n}]}, "then[0].cool_setpoint"),
])
def test_non_finite_numbers_are_rejected_through_text(number, build, path):
    spec = good()
    spec.update(build(number))
    problems = validate_spec_text(json.dumps(spec))  # json writes NaN / Infinity / -Infinity
    assert paths(problems) == [path]
    assert "finite" in problems[0].message and "(a number)" not in problems[0].message


# A5: variables hold text

@pytest.mark.parametrize("value", [True, False, 5, 2.5])
@pytest.mark.parametrize("item,path", [
    ({"variable": VAR, "becomes": None}, "when[0].becomes"),
])
def test_variable_becomes_must_be_a_string(value, item, path):
    spec = good()
    spec["when"] = [dict(item, becomes=value)]
    message = only(validate_spec(spec), path)
    assert "string" in message and "quote" in message


@pytest.mark.parametrize("value", [True, False, 5, 2.5])
def test_if_variable_equals_must_be_a_string(value):
    message = only(validate_spec(with_if({"variable": VAR, "equals": value})), "if[0].equals")
    assert "string" in message and "quote" in message


def test_variable_comparisons_with_strings_and_numeric_operators_are_fine():
    spec = good()
    spec["when"] = [{"variable": VAR, "becomes": "true"}, {"variable": VAR, "becomes": ""},
                    {"variable": VAR, "above": 5}, {"variable": VAR, "at_most": -1.5},
                    {"variable": VAR, "changes": True}]
    spec["if"] = [{"variable": VAR, "equals": "5"}, {"variable": VAR, "below": 3}, {"variable": VAR, "at_least": 0}]
    assert validate_spec(spec) == []


def test_device_state_comparisons_still_take_any_scalar():
    spec = with_if({"device": DEV, "state": "s", "equals": True}, {"device": DEV, "state": "s", "equals": 5})
    spec["when"][0]["becomes"] = 7
    assert validate_spec(spec) == []


# A6: windows

def test_window_with_equal_bounds_is_an_error():
    for same in ("18:00", "sunset", "sunrise+1h"):
        message = only(validate_spec(with_if({"after": same, "before": same})), "if[0]")
        assert "empty" in message


def test_window_with_different_bounds_is_fine_including_wrapping_midnight():
    assert validate_spec(with_if({"after": "22:00", "before": "06:00"})) == []
    assert validate_spec(with_if({"after": "06:00", "before": "22:00"})) == []
    assert validate_spec(with_if({"after": "sunset", "before": "sunset+1m"})) == []


def test_window_with_equal_but_invalid_bounds_reports_only_the_bad_times():
    problems = validate_spec(with_if({"after": "25:00", "before": "25:00"}))
    assert sorted(paths(problems)) == ["if[0].after", "if[0].before"]


# A7: upper bounds

@pytest.mark.parametrize("ok", ["168h", "10080m", "604800s", "1s"])
def test_durations_up_to_seven_days_are_accepted(ok):
    spec = with_then({"delay": ok})
    spec["when"] = [{"every": ok}, {"device": DEV, "state": "s", "becomes": True, "for": ok}]
    assert validate_spec(spec) == []


@pytest.mark.parametrize("bad", ["169h", "10081m", "604801s", "99999h"])
def test_durations_over_seven_days_are_problems_naming_the_limit(bad):
    for spec, path in ((with_then({"delay": bad}), "then[0].delay"),
                       (dict(good(), when=[{"every": bad}]), "when[0].every"),
                       (dict(good(), when=[{"device": DEV, "state": "s", "becomes": True, "for": bad}]),
                        "when[0].for")):
        message = only(validate_spec(spec), path)
        assert "7 days" in message and "168h" in message


def test_parse_duration_itself_does_not_cap():
    assert parse_duration("999h") == 999 * 3600


@pytest.mark.parametrize("ok", ["sunset+12h", "sunrise-12h", "sunset+43200s", "sunset-720m"])
def test_sun_offsets_up_to_twelve_hours_are_accepted(ok):
    spec = good()
    spec["when"] = [{"time": ok}]
    assert validate_spec(spec) == []


@pytest.mark.parametrize("bad", ["sunset+13h", "sunrise-13h", "sunset+43201s", "sunset-721m"])
def test_sun_offsets_over_twelve_hours_are_problems_naming_the_limit(bad):
    spec = good()
    spec["when"] = [{"time": bad}]
    message = only(validate_spec(spec), "when[0].time")
    assert "12h" in message


# A8: parse_time

@pytest.mark.parametrize("text,expected", [
    ("00:00", TimeOfDay("clock", 0, 0, 0)),
    ("23:59", TimeOfDay("clock", 23, 59, 0)),
    ("sunrise", TimeOfDay("sunrise", None, None, 0)),
    ("sunset", TimeOfDay("sunset", None, None, 0)),
    ("sunset-20m", TimeOfDay("sunset", None, None, -1200)),
    ("sunrise+1h", TimeOfDay("sunrise", None, None, 3600)),
    ("sunset+90s", TimeOfDay("sunset", None, None, 90)),
])
def test_parse_time(text, expected):
    assert parse_time(text) == expected


@pytest.mark.parametrize("bad", ["24:00", "noon", "sunset+0m", "", None, 1000, "sunset-20"])
def test_parse_time_rejects(bad):
    with pytest.raises(ValueError):
        parse_time(bad)


def test_time_of_day_is_frozen():
    with pytest.raises(AttributeError):
        parse_time("10:00").hour = 3


# C: gaps found by mutation testing

def test_nested_duplicate_key_is_reported_at_document_level():
    text = '{"id": "a", "name": "A", "when": [{"time": "10:00"}], "then": [{"log": "x", "log": "y"}]}'
    problems = validate_spec_text(text)
    assert [(p.path, p.kind) for p in problems] == [(ROOT, "invalid")]
    assert "'log'" in problems[0].message


def test_for_is_rejected_on_an_if_device_condition():
    only(validate_spec(with_if({"device": DEV, "state": "s", "equals": "x", "for": "5m"})), "if[0].for")


def test_bad_for_on_a_when_variable_trigger():
    spec = good()
    spec["when"] = [{"variable": VAR, "changes": True, "for": "5"}]
    only(validate_spec(spec), "when[0].for")


@pytest.mark.parametrize("item", ["time", ["device"], 3, None])
def test_non_object_when_and_if_items_are_reported(item):
    spec = good()
    spec["when"] = [item]
    only(validate_spec(spec), "when[0]")
    spec = with_if(item)
    only(validate_spec(spec), "if[0]")


@pytest.mark.parametrize("value", [1, "true", 0, None])
def test_changes_must_be_exactly_true(value):
    spec = good()
    del spec["when"][0]["becomes"]
    spec["when"][0]["changes"] = value
    only(validate_spec(spec), "when[0].changes")


@pytest.mark.parametrize("value", [1, 0, "true", None])
def test_enabled_must_be_a_real_boolean(value):
    spec = good()
    spec["enabled"] = value
    only(validate_spec(spec), "enabled")


# reference positions: a malformed reference is caught everywhere one can appear

def _position(kind):
    def build(ref):
        spec = good()
        if kind == "when.device":
            spec["when"] = [{"device": ref, "state": "s", "becomes": True}]
        elif kind == "when.variable":
            spec["when"] = [{"variable": ref, "changes": True}]
        elif kind == "if.device":
            spec["if"] = [{"device": ref, "state": "s", "equals": "x"}]
        elif kind == "if.variable":
            spec["if"] = [{"variable": ref, "equals": "x"}]
        elif kind == "then.device":
            spec["then"] = [{"device": ref, "turn": "on"}]
        elif kind == "then.variable":
            spec["then"] = [{"variable": ref, "set": "x"}]
        elif kind == "then.action_group":
            spec["then"] = [{"action_group": ref}]
        else:
            spec["then"] = [{"plugin_action": {"plugin_id": "p", "action_id": "a", "device": ref}}]
        return spec
    return build


POSITIONS = {
    "when.device": "when[0].device", "when.variable": "when[0].variable", "if.device": "if[0].device",
    "if.variable": "if[0].variable", "then.device": "then[0].device", "then.variable": "then[0].variable",
    "then.action_group": "then[0].action_group", "then.plugin_action.device": "then[0].plugin_action.device",
}


@pytest.mark.parametrize("position", sorted(POSITIONS))
@pytest.mark.parametrize("ref", [{"name": "x"}, {"id": "7", "name": "x"}], ids=["no-id", "string-id"])
def test_malformed_reference_is_rejected_at_every_position(position, ref):
    only(validate_spec(_position(position)(ref)), POSITIONS[position] + ".id")
    assert validate_spec(_position(position)({"id": 7, "name": "x"})) == []


# -- setpoints are whole numbers for now; props follow what indigo.Dict accepts -----------------------------------


@pytest.mark.parametrize("key", ["heat_setpoint", "cool_setpoint"])
@pytest.mark.parametrize("value, ok", [(20, True), (20.0, True), (-5, True), (19.5, False), (0.1, False)])
def test_setpoints_must_be_whole_numbers(key, value, ok):
    problems = validate_spec(with_then({"device": DEV, key: value}))
    assert (problems == []) is ok
    if not ok:
        assert f"then[0].{key}" == problems[0].path and "whole number" in problems[0].message
        assert "integer" in problems[0].message


def props_problems(props):
    step = {"plugin_action": {"plugin_id": "com.x", "action_id": "go", "props": props}}
    return validate_spec(with_then(step))


def test_props_with_indigo_dict_values_are_accepted_nested():
    assert props_problems({"a": 1, "b": 1.5, "c": True, "d": "x", "e": [1, "two", {"f": 3}], "g": {"h": [True]}}) == []


@pytest.mark.parametrize("props, path", [
    ({"a": None}, "a"),
    ({"a": [1, None]}, "a[1]"),
    ({"a": {"b": None}}, "a.b"),
    ({"has space": 1}, "has space"),
    ({"1abc": 1}, "1abc"),
    ({"_x": 1}, "_x"),
    ({"xmlThing": 1}, "xmlThing"),
    ({"XMLthing": 1}, "XMLthing"),
    ({"caf\u00e9": 1}, "caf\u00e9"),
    ({"a": {"1b": 1}}, "a.1b"),
])
def test_props_indigo_would_refuse_are_reported_with_their_path(props, path):
    problems = props_problems(props)
    assert [p.path for p in problems] == [f"then[0].plugin_action.props.{path}"]


def test_props_nested_too_deeply_are_reported():
    deep = value = {}
    for _ in range(12):
        value["a"] = {}
        value = value["a"]
    assert any("too deeply" in p.message for p in props_problems(deep))
