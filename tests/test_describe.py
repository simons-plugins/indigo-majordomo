"""The one-line plain-English summary of a rule, and the step wording explain shares."""

import glob
import json
import os

import pytest

from describe import MAX_SUMMARY, describe_step, summarise
from spec_validation import validate_spec

LAMP = {"id": 5, "name": "Kitchen lights"}
HALL = {"id": 6, "name": "Hall lights"}
TEMP = {"id": 7, "name": "Freezer"}
VAR = {"id": 9, "name": "house_mode"}


def rule(when, then=None, if_=None):
    data = {"id": "r", "name": "R", "when": when, "then": then or [{"log": "x"}]}
    if if_ is not None:
        data["if"] = if_
    return data


def test_the_example_line_from_the_design():
    data = rule([{"time": "09:00"}], [{"device": LAMP, "turn": "off"}, {"device": HALL, "turn": "off"}],
                [{"calendar": {"weekday": ["weekdays"]}}])
    assert summarise(data) == "At 09:00 on weekdays: turn off Kitchen lights and Hall lights."


@pytest.mark.parametrize("when, text", [
    ({"time": "09:00"}, "At 09:00: log"),
    ({"time": "sunset-20m"}, "At sunset-20m: log"),
    ({"every": "10m"}, "Every 10m: log"),
    ({"device": TEMP, "state": "temp", "above": 25}, "When Freezer temp goes above 25: log"),
    ({"device": TEMP, "state": "temp", "below": 0}, "When Freezer temp goes below 0: log"),
    ({"device": TEMP, "state": "temp", "at_least": 3}, "When Freezer temp reaches 3 or more: log"),
    ({"device": TEMP, "state": "temp", "at_most": 3}, "When Freezer temp falls to 3 or less: log"),
    ({"device": LAMP, "state": "onState", "becomes": True}, "When Kitchen lights onState becomes true: log"),
    ({"device": LAMP, "state": "onState", "changes": True}, "When Kitchen lights onState changes: log"),
    ({"device": TEMP, "state": "temp", "above": 25, "for": "5m"}, "When Freezer temp goes above 25 for 5m: log"),
    ({"variable": VAR, "becomes": "away"}, "When variable house_mode becomes 'away': log"),
    ({"variable": VAR, "above": 3}, "When variable house_mode goes above 3: log"),
])
def test_each_kind_of_when(when, text):
    assert summarise(rule([when], [{"log": "x"}])).replace("write to the log", "log") == text + "."


def test_several_whens_are_joined_with_or():
    line = summarise(rule([{"time": "09:00"}, {"device": LAMP, "state": "onState", "changes": True}]))
    assert line.startswith("At 09:00 or when Kitchen lights onState changes: ")


@pytest.mark.parametrize("cond, text", [
    ({"device": LAMP, "state": "onState", "equals": False}, ", if Kitchen lights onState is false"),
    ({"device": TEMP, "state": "temp", "above": 5}, ", if Freezer temp is above 5"),
    ({"device": TEMP, "state": "temp", "below": 5}, ", if Freezer temp is below 5"),
    ({"device": TEMP, "state": "temp", "at_least": 5}, ", if Freezer temp is at least 5"),
    ({"device": TEMP, "state": "temp", "at_most": 5}, ", if Freezer temp is at most 5"),
    ({"variable": VAR, "equals": "home"}, ", if variable house_mode is 'home'"),
    ({"after": "22:00"}, ", if it is after 22:00"),
    ({"before": "06:00"}, ", if it is before 06:00"),
    ({"after": "22:00", "before": "06:00"}, ", if it is between 22:00 and 06:00"),
    ({"sun": "down"}, ", if the sun is down"),
    ({"any": [{"sun": "up"}, {"after": "22:00"}]}, ", if (the sun is up or it is after 22:00)"),
    ({"all": [{"sun": "up"}, {"before": "10:00"}]}, ", if (the sun is up and it is before 10:00)"),
    ({"not": {"sun": "up"}}, ", if the sun is not up"),
])
def test_each_kind_of_condition(cond, text):
    assert summarise(rule([{"time": "09:00"}], if_=[cond])).startswith("At 09:00" + text + ": ")


@pytest.mark.parametrize("cal, text", [
    ({"weekday": ["weekdays"]}, "on weekdays"), ({"weekday": ["weekends"]}, "on weekends"),
    ({"weekday": ["mon", "wed"]}, "on Mon, Wed"), ({"month": ["dec", "jan"]}, "in Dec, Jan"),
    ({"monthday": [1, "last"]}, "on day 1 or the last day of the month"),
    ({"monthday": ["last"]}, "on the last day of the month"),
    ({"monthday": [1, 15]}, "on day 1, 15 of the month"),
    ({"between": {"from": "12-01", "to": "01-06"}}, "between 1 Dec and 6 Jan"),
    ({"weekday": ["mon"], "month": ["jun"]}, "on Mon in Jun")])
def test_each_kind_of_calendar_condition(cal, text):
    assert summarise(rule([{"time": "09:00"}], if_=[{"calendar": cal}])).startswith(f"At 09:00 {text}: ")


def test_a_calendar_inside_a_group_stays_in_the_group_and_others_follow_if():
    line = summarise(rule([{"time": "09:00"}], if_=[{"any": [{"calendar": {"weekday": ["sat"]}}, {"sun": "up"}]},
                                                       {"calendar": {"month": ["dec"]}}, {"sun": "down"}]))
    assert line.startswith("At 09:00 in Dec, if (on Sat or the sun is up) and the sun is down: ")


@pytest.mark.parametrize("step, text", [
    ({"device": LAMP, "turn": "on"}, "turn on Kitchen lights"),
    ({"device": LAMP, "turn": "toggle"}, "toggle Kitchen lights"),
    ({"device": LAMP, "brightness": 40}, "set Kitchen lights to 40%"),
    ({"device": HALL, "heat_setpoint": 20}, "set the heat setpoint of Hall lights to 20"),
    ({"device": HALL, "cool_setpoint": 25}, "set the cool setpoint of Hall lights to 25"),
    ({"variable": VAR, "set": "away"}, "set variable house_mode to 'away'"),
    ({"action_group": {"id": 3, "name": "Goodnight"}}, "run action group Goodnight"),
    ({"plugin_action": {"plugin_id": "com.x.y", "action_id": "go"}}, "run action go of plugin com.x.y"),
    ({"plugin_action": {"plugin_id": "com.x.y", "action_id": "go", "device": {"id": 3, "name": "Door"}}},
     "run action go of plugin com.x.y on Door"),
    ({"delay": "30s"}, "wait 30s"), ({"log": "hi"}, "write to the log"),
    ({"notify": {"message": "m"}}, "send a notification"),
])
def test_each_kind_of_step_in_brief(step, text):
    assert describe_step(step, brief=True)[1] == text
    assert summarise(rule([{"time": "09:00"}], [step])) == f"At 09:00: {text}."


def test_steps_are_joined_with_commas_and_and():
    line = summarise(rule([{"time": "09:00"}], [{"device": LAMP, "turn": "off"}, {"delay": "5s"}, {"log": "x"}]))
    assert line == "At 09:00: turn off Kitchen lights, wait 5s and write to the log."


def test_the_long_form_explain_uses_is_unchanged_and_carries_the_ids():
    assert describe_step({"device": LAMP, "turn": "on"}) == ("turn", "turn on device 'Kitchen lights' (5)")
    assert describe_step({"device": LAMP, "brightness": 40})[1] == "set the brightness of device 'Kitchen lights' (5) to 40"


def test_a_run_of_the_same_turn_is_written_once_but_a_different_one_or_a_gap_is_not():
    on, off = {"device": LAMP, "turn": "on"}, {"device": HALL, "turn": "off"}
    assert summarise(rule([{"time": "09:00"}], [off, {"device": LAMP, "turn": "off"}, {"device": TEMP, "turn": "off"}])
                     ) == "At 09:00: turn off Hall lights, Kitchen lights and Freezer."
    assert summarise(rule([{"time": "09:00"}], [on, off])) == "At 09:00: turn on Kitchen lights and turn off Hall lights."
    assert summarise(rule([{"time": "09:00"}], [off, {"delay": "5s"}, off])
                     ) == "At 09:00: turn off Hall lights, wait 5s and turn off Hall lights."


def test_a_long_rule_is_cut_to_the_cap_and_says_so():
    many = [{"device": {"id": i + 1, "name": f"Light number {i}"}, "turn": "off"} for i in range(40)]
    line = summarise(rule([{"time": "09:00"}], many))
    assert len(line) <= MAX_SUMMARY and line.endswith("...")
    assert len(summarise(rule([{"time": "09:00"}], [{"log": "x"}]))) < MAX_SUMMARY


def test_it_is_deterministic_and_covers_every_shipped_example():
    for path in sorted(glob.glob(os.path.join(os.path.dirname(__file__), "..", "examples", "*.json"))):
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        assert validate_spec(data) == []
        line = summarise(data)
        assert line == summarise(json.loads(json.dumps(data))) and 10 < len(line) <= MAX_SUMMARY
        assert line.endswith((".", "...")) and "\n" not in line


# -- plugin-action settings, delays and run mode in the wording (ADR-0013) -----------------------------------------

NEST = {"plugin_id": "com.nest", "action_id": "setMode"}


def names_nest(plugin_id, action_id):
    return "Nest", "Set Mode"


@pytest.mark.parametrize("extra, count_tail, list_tail", [
    ({}, "", ""),
    ({"props": {}}, "", ""),
    ({"props": {"mode": "off"}}, " with 1 setting", " with settings (mode 'off')"),
    ({"props": {"mode": "heat", "setpoint": 35, "deviceId": 99, "a": 1, "b": 2}}, " with 5 settings",
     " with settings (mode 'heat', setpoint 35, deviceId 99, a 1, b 2)"),
    ({"device": TEMP, "props": {"mode": "off", "x": 1}}, " on Freezer with 2 settings",
     " on Freezer with settings (mode 'off', x 1)"),
])
def test_a_brief_plugin_action_says_how_many_settings_and_the_full_wording_lists_them(extra, count_tail, list_tail):
    step = {"plugin_action": dict(NEST, **extra)}
    # the one-line summary form (no `settings`) keeps the count, so its length limit is not at risk
    assert describe_step(step, brief=True, names=names_nest)[1] == f'run "Set Mode" (Nest){count_tail}'
    assert describe_step(step, brief=True, names=lambda p, a: ("Nest", ""))[1] == f"run action setMode of Nest{count_tail}"
    assert describe_step(step, brief=True)[1] == f"run action setMode of plugin com.nest{count_tail}"
    assert "heat" not in describe_step(step, brief=True)[1] and "35" not in describe_step(step, brief=True)[1]
    # the full wording names each setting and its value, in the spec's order
    assert describe_step(step, brief=True, names=names_nest, settings=True)[1] == f'run "Set Mode" (Nest){list_tail}'
    assert describe_step(step, brief=True, settings=True)[1] == f"run action setMode of plugin com.nest{list_tail}"


def test_the_lead_lists_the_settings_and_the_summary_line_keeps_the_count():
    from describe import lead
    a = rule([{"time": "20:30"}], [{"plugin_action": dict(NEST, props={"mode": "heat", "setpoint": 35, "d": 99})}])
    b = rule([{"time": "20:30"}], [{"plugin_action": dict(NEST, props={"mode": "off"})}])
    assert lead(a, names_nest) == "At 20:30, it will run \"Set Mode\" (Nest) with settings (mode 'heat', setpoint 35, d 99)."
    assert lead(b, names_nest) == "At 20:30, it will run \"Set Mode\" (Nest) with settings (mode 'off')."
    assert summarise(a, names_nest) == 'At 20:30: run "Set Mode" (Nest) with 3 settings.'
    assert summarise(b, names_nest) == 'At 20:30: run "Set Mode" (Nest) with 1 setting.'


def test_the_lead_states_every_kind_of_setting_value():
    from describe import lead
    props = {"title": "Tumble dryer", "body": "The tumble dryer has finished.", "targetDevice": "Kitchen phone",
             "playSound": True, "quiet": False, "volume": 0.5, "count": 3, "tags": ["a", "b"],
             "extra": {"k": {"j": 1}}, "nothing": None}
    data = rule([{"time": "20:30"}], [{"plugin_action": dict(NEST, props=props)}])
    assert lead(data, names_nest) == (
        "At 20:30, it will run \"Set Mode\" (Nest) with settings (title 'Tumble dryer', body 'The tumble dryer has finished.', "
        "targetDevice 'Kitchen phone', playSound true, quiet false, volume 0.5, count 3, tags [\"a\",\"b\"], "
        "extra {\"k\":{\"j\":1}}, nothing null).")


def test_one_long_setting_value_is_clipped_so_it_cannot_blow_the_sentence_up():
    from describe import MAX_LEAD, clipped_lead, lead
    long_text, long_list = "x" * 5000, list(range(5000))
    data = rule([{"time": "20:30"}], [{"plugin_action": dict(NEST, props={"body": long_text, "ids": long_list,
                                                                          "after": "kept"})}])
    text = lead(data, names_nest)
    assert "body '" + "x" * 117 + "\u2026', ids [0,1,2" in text and "x" * 118 not in text
    assert "\u2026, after 'kept')." in text and len(text) < 400
    assert len(clipped_lead(data, names_nest)) <= MAX_LEAD
    assert len(summarise(data, names_nest)) <= MAX_SUMMARY  # the one-liner keeps the count and stays within its limit


def test_a_settings_value_that_cannot_be_written_as_json_is_still_stated_never_dropped():
    from describe import lead
    weird = {1, 2}  # not JSON; validation refuses it, but the wording must not raise or go quiet
    data = rule([{"time": "20:30"}], [{"plugin_action": dict(NEST, props={"k": [weird]})}])
    assert "with settings (k [{" in lead(data, names_nest)


def test_the_explain_wording_of_a_plugin_action_lists_its_settings_too():
    step = {"plugin_action": dict(NEST, props={"mode": "off", "x": 1})}
    text = describe_step(step, names=names_nest)[1]
    assert ", with settings (mode 'off', x 1) (Indigo does not say whether it acted)" in text
    assert "props" not in text
    bare = describe_step({"plugin_action": dict(NEST)}, names=names_nest)[1]
    assert bare.endswith("['Set Mode'] (Indigo does not say whether it acted)".replace("'Set Mode'", '"Set Mode"'))


def test_delays_are_never_merged_or_moved():
    from describe import lead
    on, off, fan = ({"device": LAMP, "turn": "on"}, {"device": LAMP, "turn": "off"}, {"device": HALL, "turn": "on"})
    wait = {"delay": "5m"}
    data = rule([{"time": "20:30"}], [on, wait, off, wait, fan])
    assert lead(data) == ("At 20:30, it will turn on Kitchen lights, wait 5m, turn off Kitchen lights, wait 5m and "
                          "turn on Hall lights.")
    twice = rule([{"time": "20:30"}], [wait, wait])
    assert lead(twice) == "At 20:30, it will wait 5m and wait 5m."


def test_a_repeated_log_is_not_merged_across_a_delay():
    from describe import lead
    data = rule([{"time": "20:30"}], [{"log": "a"}, {"delay": "5m"}, {"log": "b"}, {"device": LAMP, "turn": "on"},
                                      {"log": "c"}])
    assert lead(data) == ("At 20:30, it will write to the log, wait 5m, write to the log (2 times) and turn on "
                          "Kitchen lights.")


@pytest.mark.parametrize("mode, extra", [
    ("restart", " If it fires again while still running, it starts over."),
    ("queue", " If it fires again while still running, the new run waits its turn."),
    ("skip", ""), (None, ""),
])
def test_the_lead_says_the_run_mode_only_when_it_is_not_the_default(mode, extra):
    from describe import lead
    data = rule([{"time": "20:30"}], [{"device": LAMP, "turn": "on"}])
    if mode:
        data["mode"] = mode
    assert lead(data) == "At 20:30, it will turn on Kitchen lights." + extra


# -- review round: the sentence a person approves must never lose a device step to a long settings list ---------------


def test_a_long_settings_list_never_pushes_a_later_device_step_out_of_the_sentence():
    from describe import clipped_lead
    props = {f"k{i}": "y" * 300 for i in range(5)}
    data = rule([{"time": "20:30"}], [{"plugin_action": dict(NEST, props=props)},
                                      {"device": {"id": 1, "name": "Front door lock"}, "turn": "off"}])
    assert "Front door lock" in clipped_lead(data, names_nest)


def test_a_step_with_many_settings_lists_some_and_counts_the_rest():
    from describe import lead
    props = {f"k{i}": "y" * 300 for i in range(5)}
    text = lead(rule([{"time": "20:30"}], [{"plugin_action": dict(NEST, props=props)}]), names_nest)
    shown = text.count(" 'y")
    assert 1 <= shown < 5 and text.endswith(f", and {5 - shown} more settings).")
    one_left = {f"k{i}": "y" * 150 for i in range(3)}
    text = lead(rule([{"time": "20:30"}], [{"plugin_action": dict(NEST, props=one_left)}]), names_nest)
    assert text.count(" 'y") == 2 and text.endswith(", and 1 more setting).")


def test_the_ordinary_notification_sentence_lists_all_four_settings_in_brackets():
    from describe import lead
    props = {"title": "Tumble dryer", "body": "The tumble dryer has finished.", "targetDevice": "Kitchen phone",
             "playSound": True}
    text = lead(rule([{"time": "20:30"}], [{"plugin_action": dict(NEST, props=props)}]), names_nest)
    assert text == ("At 20:30, it will run \"Set Mode\" (Nest) with settings (title 'Tumble dryer', body 'The tumble "
                    "dryer has finished.', targetDevice 'Kitchen phone', playSound true).")


def test_settings_in_brackets_cannot_be_read_as_the_next_step():
    from describe import lead
    data = rule([{"time": "20:30"}], [{"plugin_action": dict(NEST, props={"a": 1, "b": 2})},
                                      {"device": LAMP, "turn": "off"}, {"log": "x"}])
    assert "with settings (a 1, b 2), turn off Kitchen lights" in lead(data, names_nest)


def test_a_clipped_settings_value_ends_with_an_ellipsis_and_keeps_its_closing_quote():
    from describe import lead
    text = lead(rule([{"time": "20:30"}], [{"plugin_action": dict(NEST, props={"body": "a" * 500})}]), names_nest)
    assert "body '" + "a" * 100 in text and "\u2026')" in text and "a" * 200 not in text


def test_too_many_steps_keep_controlling_steps_and_count_the_rest_in_the_clipped_lead():
    from describe import MAX_LEAD, clipped_lead
    steps = [{"plugin_action": dict(NEST, props={f"k{i}": "y" * 300 for i in range(5)})} for _ in range(8)]
    text = clipped_lead(rule([{"time": "20:30"}], steps), names_nest)
    assert len(text) <= MAX_LEAD and " more step" in text and not text.endswith("\u2026")
