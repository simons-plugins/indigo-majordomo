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
    ({"not": {"sun": "up"}}, ", if not (the sun is up)"),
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
