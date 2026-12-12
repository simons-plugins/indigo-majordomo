"""The plain words of a run's checks (check_words.py): what each check needs, what was found, why the rule did or did not
run. Every tree here comes from the engine's own evaluation, so the wording is tied to what the engine records."""

import json
import re
from datetime import date, datetime, time

import pytest

from check_words import explain_checks, started_by
from engine_conditions import evaluate
from engine_world import CannotRead

DISH = {"id": 1717661374, "name": "Dishwasher Connect"}
LAMP = {"id": 2200, "name": "Lamp"}
HEAT = {"id": 3300, "name": "Thermostat"}
MODE = {"id": 4400, "name": "houseMode"}
SAT = datetime(2026, 12, 12, 9, 0, 0)  # a Saturday
FRI = datetime(2026, 12, 11, 9, 0, 0)
MON_NOV = datetime(2026, 11, 2, 9, 0, 0)


class World:
    def __init__(self, devices=None, variables=None, sun=(time(7, 0), time(17, 0))):
        self.devices, self.variables, self.sun = devices or {}, variables or {}, sun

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
        if self.sun is None:
            raise CannotRead("no sun times")
        return datetime.combine(day, self.sun[0]), datetime.combine(day, self.sun[1])


def tree_of(items, world=None, now=SAT, day=None):
    return evaluate(items, world or World(), now, day)[1]


def words(items, world=None, now=SAT, outcome=None, day=None):
    tree = tree_of(items, world, now, day)
    outcome = outcome or {"true": "ran", "false": "conditions_false", "unknown": "conditions_unknown"}[tree["verdict"]]
    return explain_checks(outcome, tree)


def req(text, found, met, depth=0):
    return {"text": text, "found": found, "met": met, "depth": depth}


def dev(state, value, **comparison):
    return {"device": HEAT, "state": state, **comparison}, World({(HEAT["id"], state): value})


# -- the two cards the owner could not read ----------------------------------------------------------------------------


def test_a_weekday_only_rule_on_a_saturday():
    why, reqs = words([{"calendar": {"weekday": ["weekdays"]}}], day=date(2026, 12, 12))
    assert why == "it only runs on weekdays, and it was Saturday."
    assert reqs == [req("Must be a weekday.", "It was Saturday.", "no")]


def test_the_dishwasher_rule_that_ran():
    items = [{"not": {"any": [{"device": DISH, "state": "operationState", "equals": v}
                              for v in ("Run", "DelayedStart", "Pause", "Finished")]}}]
    why, reqs = words(items, World({(DISH["id"], "operationState"): "Ready"}))
    assert why == "Dishwasher Connect was Ready."
    assert reqs == [req("Dishwasher Connect operationState must not be Run, DelayedStart, Pause or Finished.",
                        "It was Ready.", "yes")]
    why, reqs = words(items, World({(DISH["id"], "operationState"): "Run"}))
    assert why == "Dishwasher Connect was Run, and it must not be." and reqs[0]["met"] == "no"
    assert reqs[0]["found"] == "It was Run."


# -- every kind of check, met and not met ------------------------------------------------------------------------------


def test_a_device_state_that_is_on_or_off():
    item = {"device": LAMP, "state": "onOffState", "equals": True}
    assert words([item], World({(LAMP["id"], "onOffState"): True})) == (
        "Lamp was on.", [req("Lamp onOffState must be on.", "It was on.", "yes")])
    assert words([item], World({(LAMP["id"], "onOffState"): False})) == (
        "Lamp was off, and it must be on.", [req("Lamp onOffState must be on.", "It was off.", "no")])


@pytest.mark.parametrize("op,target,value,phrase", [("above", 20, 15, "above 20"), ("below", 20, 25, "below 20"),
                                                    ("at_least", 20, 15, "at least 20"), ("at_most", 20, 25, "at most 20")])
def test_a_number_compared_each_way_not_met_and_met(op, target, value, phrase):
    item, world = dev("temp", value, **{op: target})
    assert words([item], world) == (f"Thermostat was {value}, and it must be {phrase}.",
                                    [req(f"Thermostat temp must be {phrase}.", f"It was {value}.", "no")])
    good = {"above": 25, "below": 15, "at_least": 20, "at_most": 20}[op]
    item, world = dev("temp", good, **{op: target})
    why, reqs = words([item], world)
    assert why == f"Thermostat was {good}." and reqs == [req(f"Thermostat temp must be {phrase}.", f"It was {good}.", "yes")]


def test_a_variable_and_a_not_over_one_check():
    item = {"variable": MODE, "equals": "home"}
    assert words([item], World(variables={MODE["id"]: "away"})) == (
        "houseMode was away, and it must be home.", [req("houseMode must be home.", "It was away.", "no")])
    negated = {"not": {"variable": MODE, "equals": "away"}}
    assert words([negated], World(variables={MODE["id"]: "away"})) == (
        "houseMode was away, and it must not be.", [req("houseMode must not be away.", "It was away.", "no")])
    assert words([negated], World(variables={MODE["id"]: "home"})) == (
        "houseMode was home.", [req("houseMode must not be away.", "It was home.", "yes")])
    above = {"not": {"device": HEAT, "state": "temp", "above": 20}}
    assert words([above], World({(HEAT["id"], "temp"): 25})) == (
        "Thermostat was 25, and it must not be above 20.", [req("Thermostat temp must not be above 20.", "It was 25.", "no")])


@pytest.mark.parametrize("value,now,text,found,why", [
    ({"weekday": ["weekdays"]}, FRI, "Must be a weekday.", "It was Friday.", None),
    ({"weekday": ["weekends"]}, FRI, "Must be Saturday or Sunday.", "It was Friday.",
     "it only runs on Saturday or Sunday, and it was Friday."),
    ({"weekday": ["sat", "sun"]}, FRI, "Must be Saturday or Sunday.", "It was Friday.",
     "it only runs on Saturday or Sunday, and it was Friday."),
    ({"weekday": ["mon", "wed", "fri"]}, SAT, "Must be Monday, Wednesday or Friday.", "It was Saturday.",
     "it only runs on Monday, Wednesday or Friday, and it was Saturday."),
    ({"month": ["dec", "jan"]}, MON_NOV, "Must be in December or January.", "It was November.",
     "it only runs in December or January, and it was November."),
    ({"monthday": [1, "last"]}, SAT, "Must be on the 1st or the last day of the month.", "It was the 12th.",
     "it only runs on the 1st or the last day of the month, and it was the 12th."),
    ({"between": {"from": "12-01", "to": "01-06"}}, datetime(2026, 6, 12, 9, 0), "Must be between 1 December and 6 January.",
     "It was 12 June.", "it only runs between 1 December and 6 January, and it was 12 June."),
    ({"weekday": ["weekdays"], "month": ["jun", "jul", "aug"]}, SAT, "Must be a weekday and in June, July or August.",
     "It was Saturday.", "it only runs on weekdays and in June, July or August, and it was Saturday."),
])
def test_every_part_of_a_calendar_check(value, now, text, found, why):
    result = words([{"calendar": value}], now=now, day=now.date())
    if why is None:  # the case where it was met
        assert result == ("it was Friday.", [req(text, found, "yes")])
    else:
        assert result == (why, [req(text, found, "no")])


def test_the_sun_before_after_and_during_the_day():
    down = {"sun": "down"}
    assert words([down], now=datetime(2026, 12, 12, 12, 0)) == (
        "it only runs while the sun is down, and it was daytime.", [req("The sun must be down.", "It was daytime.", "no")])
    assert words([down], now=datetime(2026, 12, 12, 20, 0)) == ("it was after sunset.", [req("The sun must be down.", "It was after sunset.", "yes")])
    up = {"sun": "up"}
    assert words([up], now=datetime(2026, 12, 12, 5, 0))[1] == [req("The sun must be up.", "It was before sunrise.", "no")]


def test_a_time_window_in_clock_times_and_sun_times():
    both = {"after": "22:00", "before": "06:00"}
    assert words([both], now=datetime(2026, 12, 12, 9, 0)) == (
        "it only runs between 22:00 and 06:00, and it was 09:00.",
        [req("The time must be between 22:00 and 06:00.", "It was 09:00.", "no")])
    assert words([both], now=datetime(2026, 12, 12, 23, 0))[1] == [req("The time must be between 22:00 and 06:00.", "It was 23:00.", "yes")]
    assert words([{"after": "sunset-20m"}], now=datetime(2026, 12, 12, 9, 0))[1][0]["text"] == \
        "The time must be after 20 minutes before sunset."
    assert words([{"before": "sunrise+1h"}], now=datetime(2026, 12, 12, 9, 0))[1][0]["text"] == \
        "The time must be before 1 hour after sunrise."


# -- groups and marks ---------------------------------------------------------------------------------------------------


def test_a_not_over_a_mixed_any_is_one_must_not_line_per_check_at_the_same_depth():
    mixed = {"not": {"any": [{"device": DISH, "state": "operationState", "equals": "Run"},
                             {"variable": MODE, "equals": "away"}]}}
    held = World({(DISH["id"], "operationState"): "Run"}, {MODE["id"]: "home"})
    why, reqs = words([mixed], held)
    assert why == "Dishwasher Connect was Run, and it must not be."
    assert reqs == [req("Dishwasher Connect operationState must not be Run.", "It was Run.", "no"),
                    req("houseMode must not be away.", "It was home.", "yes")]
    clear = World({(DISH["id"], "operationState"): "Ready"}, {MODE["id"]: "home"})
    why, reqs = words([mixed], clear)
    assert [r["met"] for r in reqs] == ["yes", "yes"] and why == "Dishwasher Connect was Ready and houseMode was home."


def test_the_owners_alarm_case_never_puts_a_tick_beside_a_statement_that_could_read_as_true():
    item = {"not": {"any": [{"variable": MODE, "equals": "away"}, {"variable": {"id": 4401, "name": "alarmArmed"},
                                                                    "equals": "true"}]}}
    world = World(variables={MODE["id"]: "away", 4401: "false"})
    why, reqs = words([item], world)
    assert why == "houseMode was away, and it must not be."
    assert reqs == [req("houseMode must not be away.", "It was away.", "no"),
                    req("alarmArmed must not be true.", "It was false.", "yes")]


def test_an_any_lists_its_alternatives_one_level_in_and_says_why_none_held():
    item = {"any": [{"calendar": {"weekday": ["weekends"]}}, {"variable": MODE, "equals": "party"}]}
    why, reqs = words([item], World(variables={MODE["id"]: "home"}), now=FRI, day=FRI.date())
    assert reqs == [req("At least one of these must be true:", "", "no"),
                    req("Today is Saturday or Sunday.", "It was Friday.", "no", 1),
                    req("houseMode is party.", "It was home.", "no", 1)]
    assert why == "none of these were met: it only runs on Saturday or Sunday, and it was Friday; houseMode was home, and it must be party."
    why, reqs = words([item], World(variables={MODE["id"]: "party"}), now=FRI, day=FRI.date())
    assert [r["met"] for r in reqs] == ["yes", "no", "yes"] and why == "houseMode was party."


def test_deeper_nesting_uses_the_same_phrases_with_more_depth():
    item = {"any": [{"all": [{"variable": MODE, "equals": "home"}, {"sun": "down"}]}, {"not": {"any": [
        {"variable": MODE, "equals": "away"}, {"device": LAMP, "state": "onOffState", "equals": True}]}}]}
    world = World({(LAMP["id"], "onOffState"): False}, {MODE["id"]: "home"})
    reqs = words([item], world, now=datetime(2026, 12, 12, 12, 0))[1]
    assert [(r["text"], r["depth"]) for r in reqs][:3] == [("At least one of these must be true:", 0),
                                                           ("All of these must be true:", 1),
                                                           ("houseMode is home.", 2)]
    pairs = [(r["text"], r["depth"]) for r in reqs]
    assert ("All of these must hold:", 1) in pairs  # inside an either/or group a "must not" list keeps one header
    assert ("houseMode must not be away.", 2) in pairs and ("Lamp onOffState must not be on.", 2) in pairs


def test_a_nested_all_at_the_top_is_flattened_and_never_printed():
    item = {"all": [{"variable": MODE, "equals": "home"}, {"sun": "down"}]}
    reqs = words([item], World(variables={MODE["id"]: "home"}), now=datetime(2026, 12, 12, 20, 0))[1]
    assert [r["text"] for r in reqs] == ["houseMode must be home.", "The sun must be down."]
    assert not any("all of these" in r["text"].lower() for r in reqs)


def test_a_not_over_all_asks_for_at_least_one_to_fail():
    item = {"not": {"all": [{"variable": MODE, "equals": "away"}, {"sun": "down"}]}}
    reqs = words([item], World(variables={MODE["id"]: "away"}), now=datetime(2026, 12, 12, 20, 0))[1]
    assert reqs[0] == req("At least one of these must be true:", "", "no")
    assert [r["text"] for r in reqs[1:]] == ["houseMode is not away.", "The sun is not down."]
    assert [r["met"] for r in reqs[1:]] == ["no", "no"]


# -- honest edges ---------------------------------------------------------------------------------------------------------


def test_a_value_that_could_not_be_read_is_unknown_never_a_guess():
    item = {"device": DISH, "state": "operationState", "equals": "Ready"}
    why, reqs = words([item], World({(DISH["id"], "operationState"): CannotRead("no such device")}))
    assert why == "Dishwasher Connect operationState could not be read: no such device."
    assert reqs == [req("Dishwasher Connect operationState must be Ready.", "could not be read: no such device.", "unknown")]


def test_a_number_that_is_not_a_number_is_unknown_and_says_what_was_read():
    item, world = dev("temp", "warm", above=20)
    why, reqs = words([item], world)
    assert reqs == [req("Thermostat temp must be above 20.", "It was warm, which is not a number.", "unknown")]
    assert why == "Thermostat temp was warm, which is not a number."


def test_a_rule_with_no_checks_and_one_with_many():
    assert words([]) == ("it has no checks.", [])
    many = [{"variable": MODE, "equals": "home"}] * 3
    why, reqs = words(many, World(variables={MODE["id"]: "home"}))
    assert why == "all 3 checks were met." and len(reqs) == 3
    two = [{"variable": MODE, "equals": "home"}, {"sun": "up"}]
    assert words(two, World(variables={MODE["id"]: "home"}), now=datetime(2026, 12, 12, 12, 0))[0] == \
        "houseMode was home and it was daytime."


def test_outcomes_that_are_not_about_the_checks_say_so_in_the_why():
    item = {"variable": MODE, "equals": "home"}
    world = World(variables={MODE["id"]: "home"})
    assert words([item], world, outcome="skipped_busy")[0] == "it was still busy with an earlier run."
    assert words([item], world, outcome="tripped")[0] == "it started too many times in a minute, so it was stopped."
    assert words([item], world, outcome="engine_error")[0] == "an internal error stopped it."
    assert words([item], world, outcome="trigger_unknown")[0] == "it could not tell whether it should start."
    assert words([item], world, outcome="skipped_busy")[1][0]["met"] == "yes"


def test_a_tree_it_cannot_word_falls_back_to_the_nodes_own_text_without_brackets_or_ids():
    odd = {"kind": "all", "verdict": "false", "children": [
        {"kind": "mystery", "detail": "something (1234) odd [with a note]", "verdict": "false"}]}
    why, reqs = explain_checks("conditions_false", odd)
    assert reqs[0]["text"] == "something (1234) odd [with a note]." and reqs[0]["met"] == "no"
    assert why == "something (1234) odd [with a note] did not hold."  # the node's own text, as the engine made it


def test_no_tree_at_all_gives_nothing_to_say():
    assert explain_checks("ran", None) == ("", [])
    assert explain_checks("conditions_false", None) == ("it did not run, and the check that stopped it was not recorded.", [])


def test_a_long_list_of_checks_is_cut_and_says_so():
    items = [{"variable": MODE, "equals": f"v{i}"} for i in range(40)]
    why, reqs = words(items, World(variables={MODE["id"]: "home"}))
    assert len(reqs) == 31 and reqs[-1]["text"] == "10 more checks are not shown." and reqs[-1]["met"] == "none"


# -- nothing a person should not see, across every case ----------------------------------------------------------------


HEADERS = {"At least one of these must be true:", "All of these must be true:"}


def all_cases():
    cases = []
    sunny, night = datetime(2026, 12, 12, 12, 0), datetime(2026, 12, 12, 23, 0)
    world = World({(DISH["id"], "operationState"): "Run", (HEAT["id"], "temp"): 15, (LAMP["id"], "onOffState"): False},
                  {MODE["id"]: "away"})
    items = [
        {"calendar": {"weekday": ["weekdays"], "month": ["dec"], "monthday": [12, "last"],
                      "between": {"from": "12-01", "to": "01-06"}}},
        {"sun": "down"}, {"after": "22:00", "before": "06:00"}, {"after": "sunset-20m"},
        {"device": HEAT, "state": "temp", "above": 20}, {"device": HEAT, "state": "temp", "at_most": 20},
        {"device": LAMP, "state": "onOffState", "equals": True}, {"variable": MODE, "equals": "home"},
        {"not": {"variable": MODE, "equals": "away"}},
        {"not": {"any": [{"device": DISH, "state": "operationState", "equals": v} for v in ("Run", "Pause")]}},
        {"not": {"any": [{"device": DISH, "state": "operationState", "equals": "Run"}, {"sun": "up"}]}},
        {"any": [{"variable": MODE, "equals": "home"}, {"all": [{"sun": "up"}, {"not": {"sun": "down"}}]}]},
        {"not": {"all": [{"sun": "down"}, {"variable": MODE, "equals": "away"}]}},
        {"device": DISH, "state": "missing", "equals": 1},
    ]
    world.devices[(DISH["id"], "missing")] = CannotRead("it is offline")
    for item in items:
        for now in (sunny, night):
            for outcome in (None, "skipped_busy"):
                cases.append((item, world, now, outcome))
    return cases


def test_no_text_for_a_person_has_a_bracket_a_true_or_false_an_id_or_an_engine_note():
    for item, world, now, outcome in all_cases():
        why, reqs = words([item], world, now, outcome, day=now.date())
        texts = [why] + [t for r in reqs for t in (r["text"], r["found"]) if t not in HEADERS]
        for text in texts:
            assert not re.search(r"[\[\]]", text), text
            assert not re.search(r"\b(true|false)\b", text, re.I), text
            assert not re.search(r"\(\d+\)|\b\d{4,}\b(?!-)", text.replace("2026", "")), text
            assert "judged on" not in text and "handled" not in text, text
        assert all(r["met"] in ("yes", "no", "unknown") and isinstance(r["depth"], int) for r in reqs)
        json.dumps([why, reqs], allow_nan=False)


def test_marks_never_say_good_for_a_check_that_stopped_the_rule():
    for item, world, now, _outcome in all_cases():
        tree = tree_of([item], world, now, now.date())
        if tree["verdict"] != "false":
            continue
        why, reqs = explain_checks("conditions_false", tree)
        assert why and any(r["met"] in ("no", "unknown") for r in reqs), item


# -- what started it, in words ---------------------------------------------------------------------------------------------


def test_started_by_in_words_without_ids():
    spec = {"when": [{"time": "22:00"}, {"device": DISH, "state": "operationState", "becomes": "Run"},
                     {"variable": MODE, "becomes": "away"}, {"every": "5m"},
                     {"device": LAMP, "state": "onOffState", "changes": True}]}
    assert started_by({"when_index": 0, "kind": "time", "time": "22:00"}, spec) == "the 22:00 time"
    assert started_by({"when_index": 1, "kind": "device", "device": 1717661374, "state": "operationState",
                       "new": "Run", "previous": "Ready"}, spec) == "Dishwasher Connect operationState changed to Run"
    assert started_by({"when_index": 2, "kind": "variable", "new": "away"}, spec) == "houseMode changed to away"
    assert started_by({"when_index": 3, "kind": "interval", "every": "5m"}, spec) == "the 5m timer"
    assert started_by({"when_index": 4, "kind": "device", "new": True}, spec) == "Lamp onOffState changed to on"
    assert started_by({"when_index": 0, "kind": "time", "time": "22:00"}, None) == "the 22:00 time"
    assert started_by({"kind": "device", "new": 5}, None) == ""
    assert started_by({}, None) == ""
