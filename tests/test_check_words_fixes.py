"""Review fixes for the plain words: groups keep their meaning, `why` names what decided, started_by from the real
trigger classes, values are never rewritten, a wording fault is not a claim. Trees come from the real `evaluate`."""

import json
import random
import re
from datetime import date, datetime, timedelta

import pytest

import check_words
from check_words import explain_checks, started_by
from engine_conditions import combine_all, combine_any, evaluate
from engine_triggers import make_trigger
from engine_world import CannotRead
from test_check_words import DISH, HEAT, LAMP, MODE, SAT, World, req, words

A, B, C = ({"id": 5001, "name": "Alpha"}, {"id": 5002, "name": "Bravo"}, {"id": 5003, "name": "Charlie"})
HALL, PORCH = {"id": 5004, "name": "Hall Lamp"}, {"id": 5005, "name": "Porch"}


def var(ref, value):
    return {"variable": ref, "equals": value}


def vworld(**values):
    return World(variables={ref["id"]: values[ref["name"]] for ref in (A, B, C) if ref["name"] in values})


# -- 1. an either/or group keeps its meaning --------------------------------------------------------------------------------


def test_a_not_over_a_list_inside_an_either_or_group_is_one_group_line_with_the_checks_one_level_in():
    item = {"any": [{"not": {"any": [var(A, "x"), var(B, "x")]}}, var(C, "x")]}
    why, reqs = words([item], vworld(Alpha="x", Bravo="n", Charlie="n"))
    assert reqs == [req("At least one of these must be true:", "", "no"),
                    req("All of these must hold:", "", "no", 1),
                    req("Alpha must not be x.", "It was x.", "no", 2),
                    req("Bravo must not be x.", "It was n.", "yes", 2),
                    req("Charlie is x.", "It was n.", "no", 1)]
    assert why == "none of these were met: Alpha was x, and it must not be; Charlie was n, and it must be x."


def test_a_not_over_an_all_whose_check_is_a_not_over_a_list():
    item = {"not": {"all": [{"any": [var(A, "x"), var(B, "x")]}, var(C, "n")]}}
    reqs = words([item], vworld(Alpha="x", Bravo="n", Charlie="n"))[1]
    assert [(r["text"], r["met"], r["depth"]) for r in reqs] == [
        ("At least one of these must be true:", "no", 0),
        ("All of these must hold:", "no", 1),
        ("Alpha must not be x.", "no", 2), ("Bravo must not be x.", "yes", 2),
        ("Charlie is not n.", "no", 1)]


def test_at_the_top_a_not_over_a_list_stays_flat_and_header_less():
    reqs = words([{"not": {"any": [var(A, "x"), var(B, "x")]}}], vworld(Alpha="x", Bravo="n"))[1]
    assert reqs == [req("Alpha must not be x.", "It was x.", "no"), req("Bravo must not be x.", "It was n.", "yes")]


def random_tree(rng, depth):
    if depth == 0 or rng.random() < 0.3:
        return {"variable": rng.choice((A, B, C)), "equals": rng.choice(("x", "y"))}
    kind = rng.choice(("all", "any", "not"))
    if kind == "not":
        return {"not": random_tree(rng, depth - 1)}
    return {kind: [random_tree(rng, depth - 1) for _ in range(rng.randint(1, 3))]}


def random_world(rng):
    values = {}
    for ref in (A, B, C):
        values[ref["id"]] = rng.choice(("x", "y", "z", CannotRead("no such variable")))
    return World(variables=values)


MET = {"true": "yes", "false": "no", "unknown": "unknown"}
HEADS = {"At least one of these must be true:": combine_any, "All of these must be true:": combine_all,
         "All of these must hold:": combine_all}


def check_marks(reqs, top):
    """Every group header's mark follows its children under the header's own words, and the marks at depth 0 AND to
    the engine's verdict."""
    for i, row in enumerate(reqs):
        if row["text"] in HEADS:
            kids = []
            for later in reqs[i + 1:]:
                if later["depth"] <= row["depth"]:
                    break
                if later["depth"] == row["depth"] + 1:
                    kids.append(later["met"])
            back = {"yes": "true", "no": "false", "unknown": "unknown"}
            assert row["met"] == MET[HEADS[row["text"]]([back[k] for k in kids])], (row, kids)
    marks = [{"yes": "true", "no": "false", "unknown": "unknown"}[r["met"]] for r in reqs if r["depth"] == 0]
    assert (combine_all(marks) if marks else "true") == top


def test_every_group_mark_follows_its_children_and_the_top_marks_and_to_the_engines_verdict():
    rng = random.Random(20261212)
    for _ in range(400):
        items = [random_tree(rng, 3) for _ in range(rng.randint(1, 3))]
        world = random_world(rng)
        verdict, tree = evaluate(items, world, SAT)
        outcome = {"true": "ran", "false": "conditions_false", "unknown": "conditions_unknown"}[verdict]
        why, reqs = explain_checks(outcome, tree)
        assert reqs and "could not be put into words" not in why, items
        check_marks(reqs, verdict)
        if verdict == "false":
            assert why and why != check_words.NOT_RECORDED, (items, why)


# -- 2. why names what decided -------------------------------------------------------------------------------------------


def test_why_names_the_check_that_stopped_the_rule_not_one_inside_a_group_that_held():
    item1 = {"any": [{"device": HALL, "state": "onOffState", "equals": True}, {"device": PORCH, "state": "onOffState", "equals": True}]}
    item2 = {"device": DISH, "state": "operationState", "equals": "Run"}
    world = World({(HALL["id"], "onOffState"): False, (PORCH["id"], "onOffState"): True,
                   (DISH["id"], "operationState"): "Idle"})
    why, reqs = words([item1, item2], world)
    assert why == "Dishwasher Connect was Idle, and it must be Run."
    assert [(r["met"], r["depth"]) for r in reqs] == [("yes", 0), ("no", 1), ("yes", 1), ("no", 0)]


def test_why_for_a_not_over_all_that_held_names_the_later_check_that_failed():
    items = [{"not": {"all": [var(A, "on"), var(B, "on")]}}, var(C, "on")]
    why, reqs = words(items, vworld(Alpha="on", Bravo="off", Charlie="off"))
    assert why == "Charlie was off, and it must be on." and reqs[0]["met"] == "yes"


def test_an_unknown_why_names_the_check_that_could_not_be_read():
    items = [{"any": [var(A, "x"), var(B, "x")]}, var(C, "x")]
    world = World(variables={A["id"]: "x", B["id"]: "n", C["id"]: CannotRead("no such variable")})
    why, reqs = words(items, world)
    assert why == "Charlie could not be read: no such variable." and reqs[0]["met"] == "yes"


def test_an_any_group_that_lists_only_some_of_its_children_says_how_many_more():
    item = {"any": [var(A, "x"), var(B, "x"), var(C, "x"), {"variable": {"id": 5006, "name": "Delta"}, "equals": "x"}]}
    world = World(variables={A["id"]: "n", B["id"]: "n", C["id"]: "n", 5006: "n"})
    why = words([item], world)[0]
    assert why.endswith("; and 2 more.") and why.startswith("none of these were met: Alpha was n")


# -- 3. started_by, from the real trigger classes ------------------------------------------------------------------------


T0 = datetime(2026, 12, 7, 21, 0)
SPEC = {"when": [{"time": "22:00"}, {"every": "5m"}, {"device": DISH, "state": "operationState", "becomes": "Run"},
                 {"device": DISH, "state": "operationState", "becomes": "Run", "for": "5m"},
                 {"variable": MODE, "changes": True}, {"device": HEAT, "state": "temp", "above": 5},
                 {"device": LAMP, "state": "onOffState", "becomes": True}, {"time": "sunset-20m"},
                 {"variable": MODE, "below": 3}, {"device": HEAT, "state": "temp", "at_most": 3, "for": "90s"}]}


def fired(index):
    """What the real trigger puts in `fired_by` for `SPEC["when"][index]`."""
    item = SPEC["when"][index]
    trigger = make_trigger(index, item, T0 if item.get("time") != "sunset-20m" else datetime(2026, 12, 7, 14, 0))
    world = World({(DISH["id"], "operationState"): "Run", (HEAT["id"], "temp"): 2}, {MODE["id"]: "away"})
    if "time" in item:
        return trigger.tick(_SunWorld(), datetime(2026, 12, 7, 22, 0, 5) if item["time"] == "22:00" else
                            datetime(2026, 12, 7, 15, 45))[0].info
    if "every" in item:
        return trigger.tick(world, T0 + timedelta(minutes=6))[0].info
    feed = {"device": {"operationState": ("Ready", "Run"), "temp": (1, 9), "onOffState": (False, True)},
            "variable": {MODE["id"]: ("a", "away")}}
    kind = "device" if "device" in item else "variable"
    old, new = feed[kind][item["state"] if kind == "device" else MODE["id"]]
    if kind == "variable" and "below" in item:
        old, new = "9", "2"
    if item.get("at_most"):
        old, new = 9, 2
    if "for" in item:
        trigger.on_value(old, T0)
        trigger.on_value(new, T0 + timedelta(minutes=1))
        return trigger.tick(world, T0 + timedelta(minutes=8))[0].info
    trigger.on_value(old, T0)
    return trigger.on_value(new, T0 + timedelta(minutes=1))[0].info


class _SunWorld(World):
    def sun_times(self, day):
        from datetime import time
        return datetime.combine(day, time(7)), datetime.combine(day, time(16, 5))


@pytest.mark.parametrize("index,text", [
    (0, "the 22:00 time"), (1, "the 5m timer"), (2, "Dishwasher Connect operationState changed to Run"),
    (3, "Dishwasher Connect operationState stayed at Run for 5m"), (4, "houseMode changed to away"),
    (5, "Thermostat temp changed to 9"), (6, "Lamp onOffState changed to on"), (7, "the sunset-20m time"),
    (8, "houseMode changed to 2"), (9, "Thermostat temp stayed at 2 for 90s")])
def test_started_by_for_every_kind_of_when_item(index, text):
    assert started_by(fired(index), SPEC) == text


def test_a_trigger_it_cannot_word_gives_nothing_so_the_page_uses_the_old_text():
    assert started_by({"kind": "engine", "where": "pending list"}, SPEC) == ""
    assert started_by({}, None) == ""
    assert started_by({"when_index": 2, "kind": "device", "new": 5}, None) == ""  # no spec: the name is not known
    assert started_by({"when_index": 99, "kind": "interval", "every": "5m"}, SPEC) == "the 5m timer"
    assert started_by(None, SPEC) == ""


# -- 4. values are never rewritten ------------------------------------------------------------------------------------------


def test_a_list_value_with_brackets_and_a_name_with_digits_in_brackets_are_kept_as_they_are():
    zones = {"device": {"id": 9, "name": "Zones"}, "state": "active", "equals": [1, 2]}
    world = World({(9, "active"): [3]})
    why, reqs = words([zones], world)
    assert reqs[0]["found"] == "It was [3]." and "must be [1, 2]." in reqs[0]["text"]
    assert why == "Zones was [3], and it must be [1, 2]."
    mode3, mode2 = {"id": 31, "name": "Mode (3)"}, {"id": 32, "name": "Mode (2)"}
    why, reqs = words([var(mode3, "a")], World(variables={31: "b"}))
    assert reqs[0]["text"] == "Mode (3) must be a." and why == "Mode (3) was b, and it must be a."
    lamp1 = words([{"device": {"id": 1, "name": "Lamp (1)"}, "state": "s", "equals": 1}], World({(1, "s"): 2}))[1][0]["text"]
    lamp2 = words([{"device": {"id": 2, "name": "Lamp (2)"}, "state": "s", "equals": 1}], World({(2, "s"): 2}))[1][0]["text"]
    assert lamp1 == "Lamp (1) s must be 1." and lamp2 == "Lamp (2) s must be 1."


def test_only_the_engines_judged_on_note_is_removed_by_its_exact_form():
    node = {"kind": "mystery", "verdict": "false",
            "detail": 'calendar weekday ["mon","tue"]: no [judged on 2026-12-12, the date this time was due; '
                      'handled 2026-12-12T09:00:00.386374]'}
    tree = {"kind": "all", "verdict": "false", "children": [node]}
    text = explain_checks("conditions_false", tree)[1][0]["text"]
    assert text == 'calendar weekday ["mon","tue"]: no.'


# -- 5. values that read wrong ------------------------------------------------------------------------------------------------


def test_an_empty_text_says_empty():
    item = {"variable": MODE, "equals": "home"}
    why, reqs = words([item], World(variables={MODE["id"]: ""}))
    assert reqs[0]["found"] == "It was empty." and why == "houseMode was empty, and it must be home."
    assert words([{"variable": MODE, "equals": ""}], World(variables={MODE["id"]: "x"}))[1][0]["text"] == \
        "houseMode must be empty."


def test_a_text_and_a_number_or_a_switch_that_read_the_same_are_unknown_and_say_what_kind_each_is():
    item = {"device": HEAT, "state": "level", "equals": 21}
    why, reqs = words([item], World({(HEAT["id"], "level"): "21"}))
    assert reqs[0]["found"] == "It was 21, which is text, and the rule gives a number."
    assert reqs[0]["text"] == "Thermostat level must be the number 21." and reqs[0]["met"] == "unknown"
    assert why == 'Thermostat level could not be compared: it is the text "21" and the rule gives the number 21.'
    item = {"device": LAMP, "state": "onOffState", "equals": "on"}
    why, reqs = words([item], World({(LAMP["id"], "onOffState"): True}))
    assert reqs[0]["found"] == "It was on, which is a switch, and the rule gives text."
    assert reqs[0]["text"] == 'Lamp onOffState must be the text "on".' and reqs[0]["met"] == "unknown"
    assert why == 'Lamp onOffState could not be compared: it is a switch (on) and the rule gives the text "on".'


def test_a_list_of_values_that_contain_a_comma_or_an_or_is_quoted():
    items = [{"not": {"any": [var(A, "a, b"), var(A, "c")]}}]
    assert words(items, vworld(Alpha="c"))[1][0]["text"] == 'Alpha must not be "a, b" or "c".'
    plain = [{"not": {"any": [var(A, "a"), var(A, "b")]}}]
    assert words(plain, vworld(Alpha="c"))[1][0]["text"] == "Alpha must not be a or b."


def test_a_late_time_firing_judged_on_the_day_it_was_due_says_so():
    item = {"calendar": {"weekday": ["weekdays"]}}
    sunday_late = datetime(2026, 12, 13, 0, 3)
    reqs = words([item], now=sunday_late, day=date(2026, 12, 12))[1]
    assert reqs == [req("Must be a weekday.", "It was Saturday (the day this time was due).", "no")]
    same_day = words([item], now=SAT, day=date(2026, 12, 12))[1]
    assert same_day[0]["found"] == "It was Saturday."


# -- 6. rows from 2026.13.x ------------------------------------------------------------------------------------------------------


def test_an_older_rows_stored_sentence_is_shown_as_stored_except_the_engines_judged_on_note():
    from test_dashboard import build, entry
    from test_run_history_per_rule import v1_record
    stored = 'Stopped at: calendar weekday ["mon","tue"]: no [judged on 2026-12-12, the date this time was due; handled 2026-12-12T09:00:00.386374]'
    row = build([entry("r")], [dict(v1_record(outcome="conditions_false"), verdict=stored)])["rules"][0]["runs"][0]
    assert row["why"] == 'Stopped at: calendar weekday ["mon","tue"]: no' and row["verdict"] == stored
    bare = build([entry("r")], [v1_record(outcome="conditions_false")])["rules"][0]["runs"][0]
    assert bare["why"] == "" and bare["text"] == "checked, did nothing"  # no sentence at all: the page shows its text


# -- 7. the overflow line -------------------------------------------------------------------------------------------------------


def test_the_overflow_line_has_its_own_value_and_no_mark():
    items = [var(MODE, f"v{i}") for i in range(40)]
    reqs = words(items, World(variables={MODE["id"]: "home"}))[1]
    assert reqs[-1] == req("10 more checks are not shown.", "", "none")


# -- 8. a wording fault is not a claim ------------------------------------------------------------------------------------------


BAD_CALENDAR = {"kind": "calendar", "verdict": "false", "calendar": {"weekday": ["xyz"]}, "date": "2026-12-12",
                "weekday": "sat", "parts": [{"name": "weekday", "ok": False}], "detail": "calendar weekday"}


def test_a_node_that_makes_the_wording_raise_is_reported_not_turned_into_a_claim():
    tree = {"kind": "all", "verdict": "false", "children": [BAD_CALENDAR]}
    fault: list = []
    why, reqs = explain_checks("conditions_false", tree, fault)
    assert why == "its checks could not be put into words" and reqs == []
    assert len(fault) == 1 and "ValueError" in fault[0]


def test_a_fault_is_stored_with_the_record_logged_once_per_rule_and_the_row_shows_its_stored_verdict():
    from dashboard import compact_trace
    from test_dashboard import build, build_dashboard, entry, snapshot
    from engine_trace import Trace
    t = Trace("r", SAT, {"when_index": 0, "kind": "time", "time": "09:00"}, [{"log": "x"}])
    t.outcome = "conditions_false"
    t.conditions = {"kind": "all", "verdict": "false", "children": [BAD_CALENDAR]}
    rec = compact_trace(t.to_dict(), "R", None, "2026-12-12T09:00:00+00:00")
    assert rec["why"] == "its checks could not be put into words" and rec["requirements"] == [] and rec["words_fault"]
    told = []
    doc = build_dashboard(snapshot=snapshot([entry("r")]), view={"r": {"switch": "on", "summary": "", "problem": ""}},
                          names={}, records=[rec, dict(rec, first_when="2026-12-12T10:00:00+00:00",
                                                       last_when="2026-12-12T10:00:00+00:00")],
                          now=SAT.replace(tzinfo=__import__("datetime").timezone.utc), running=True, plugin_version="x",
                          report=lambda key, message: told.append((key, message)))
    row = doc["rules"][0]["runs"][0]
    assert row["why"] == rec["verdict"] and row["requirements"] == []
    assert len(told) == 1 and told[0][0] == ("words", "r") and "could not be made" in told[0][1]


def test_the_leaf_no_longer_swallows_a_broken_node_into_the_fallback():
    with pytest.raises(ValueError):
        check_words.Leaf(BAD_CALENDAR)
    assert isinstance(check_words._leaf({"kind": "mystery", "verdict": "false", "detail": "odd"}), check_words.Fallback)


# -- 9. outcomes with no tree ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("outcome,sentence", sorted(check_words.OUTCOME_WHY.items()))
def test_each_fixed_sentence_is_reachable_without_a_condition_tree(outcome, sentence):
    assert explain_checks(outcome, None) == (sentence, [])
