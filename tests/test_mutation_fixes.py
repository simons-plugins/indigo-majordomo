"""Exact-output tests for the wording and the history, from a mutation review: each pins one behaviour that a change to
the code could silently break."""

import json
import os
import shutil
import subprocess
from datetime import datetime, timedelta

import pytest

import check_words
import run_history
from check_words import explain_checks, plain_value
from engine_world import CannotRead
from run_history import RunHistory, split_by_limit
from test_check_words import DISH, HEAT, MODE, SAT, World, req, words
from test_check_words_fixes import A, B, var, vworld
from test_run_history_per_rule import NOW, v1_record
from test_runs_dropped import file_of, stored_record, facts_entry

PAGE = os.path.join(os.path.dirname(__file__), "..", "Majordomo.indigoPlugin", "Contents", "Resources", "pages",
                    "majordomo.html")
NOON = datetime(2026, 12, 12, 12, 0)


# -- 2. a calendar with several parts names the one that failed ----------------------------------------------------------------


def test_a_calendar_with_several_parts_names_the_part_that_failed():
    why, reqs = words([{"calendar": {"weekday": ["weekends"], "month": ["jun"]}}], now=SAT, day=SAT.date())
    assert reqs == [req("Must be Saturday or Sunday and in June.", "It was December.", "no")]
    assert why == "it only runs on Saturday or Sunday and in June, and it was December."
    ok, ok_reqs = words([{"calendar": {"weekday": ["weekends"], "month": ["dec"]}}], now=SAT, day=SAT.date())
    assert ok == "it was Saturday." and ok_reqs[0]["met"] == "yes" and ok_reqs[0]["found"] == "It was Saturday."


# -- 3. which failing check the why names ------------------------------------------------------------------------------------


def test_with_several_unreadable_top_checks_the_why_names_the_first():
    world = World({(DISH["id"], "operationState"): CannotRead("dishwasher offline")},
                  {MODE["id"]: CannotRead("variable missing")})
    item_dish = {"device": DISH, "state": "operationState", "equals": "Ready"}
    assert words([var(MODE, "x"), item_dish], world)[0] == "houseMode could not be read: variable missing."
    assert words([item_dish, var(MODE, "x")], world)[0] == "Dishwasher Connect operationState could not be read: dishwasher offline."


def test_an_any_whose_children_are_all_unknown_names_the_first():
    world = World(variables={A["id"]: CannotRead("a is gone"), B["id"]: CannotRead("b is gone")})
    assert words([{"any": [var(A, "x"), var(B, "x")]}], world)[0] == "Alpha could not be read: a is gone."


def test_an_any_of_an_all_and_a_check_lists_each_alternatives_first_failure_in_order():
    item = {"any": [{"all": [var(MODE, "x"), {"sun": "down"}]}, var(MODE, "y")]}
    why = words([item], World(variables={MODE["id"]: "home"}), now=NOON)[0]
    assert why == ("none of these were met: houseMode was home, and it must be x; "
                   "houseMode was home, and it must be y.")


# -- 4. weekday names -----------------------------------------------------------------------------------------------------------


def test_four_named_weekdays_are_listed_not_called_a_weekday():
    reqs = words([{"calendar": {"weekday": ["mon", "tue", "wed", "thu"]}}], now=SAT, day=SAT.date())[1]
    assert reqs[0]["text"] == "Must be Monday, Tuesday, Wednesday or Thursday."
    reqs = words([{"calendar": {"weekday": ["mon", "tue", "wed", "thu", "fri"]}}], now=SAT, day=SAT.date())[1]
    assert reqs[0]["text"] == "Must be a weekday."


# -- 5. what the history records as dropped -------------------------------------------------------------------------------------


def test_the_file_safety_bound_records_when_the_newest_dropped_run_last_ran(tmp_path, monkeypatch):
    monkeypatch.setattr(run_history, "MAX_FILE_RECORDS", 3)
    path = tmp_path / "h.json"
    records = [stored_record(hour) for hour in range(1, 6)]
    path.write_text(file_of(records, {}))
    h = RunHistory(str(path))
    assert h.load(NOW) == ""
    assert h.facts["r"]["dropped"] == 2 and h.facts["r"]["dropped_until"] == records[1]["last_when"]


def test_the_dropped_records_are_oldest_first_whichever_limit_dropped_them(monkeypatch):
    monkeypatch.setattr(run_history, "MAX_FILE_RECORDS", 6)
    monkeypatch.setattr(run_history, "MAX_ACTED_PER_RULE", 1)
    records = [dict(stored_record(hour), trigger=str(hour)) for hour in range(1, 9)]  # 8 records, a bound of 6
    keep, dropped = split_by_limit(records)
    assert [r["trigger"] for r in keep] == ["8"]
    assert [r["trigger"] for r in dropped] == ["1", "2", "3", "4", "5", "6", "7"]  # the cut two, then the over-limit five


# -- 6. wording branches --------------------------------------------------------------------------------------------------------


def test_a_double_not_inside_an_any_words_the_inner_check_as_a_statement():
    item = {"any": [{"not": {"not": var(MODE, "home")}}, {"sun": "up"}]}
    reqs = words([item], World(variables={MODE["id"]: "home"}), now=NOON)[1]
    assert [(r["text"], r["found"], r["met"], r["depth"]) for r in reqs] == [
        ("At least one of these must be true:", "", "yes", 0),
        ("houseMode is home.", "It was home.", "yes", 1),
        ("The sun is up.", "It was daytime.", "yes", 1)]


def test_a_node_of_an_unknown_kind_that_could_not_be_decided_says_what_and_why():
    tree = {"kind": "all", "verdict": "unknown", "children": [
        {"kind": "mystery", "detail": "the odd thing", "verdict": "unknown", "reason": "no data"}]}
    why, reqs = explain_checks("conditions_unknown", tree)
    assert why == "the odd thing could not be read: no data."
    assert reqs == [req("the odd thing.", "", "unknown")]


def test_a_deciding_row_with_no_why_of_its_own_falls_back_to_its_text():
    rows = [{"depth": 0, "met": "yes", "_why": "", "text": "A fine."}, {"depth": 0, "met": "no", "_why": "", "text": "Some text."}]
    assert check_words._make_why("false", rows) == "Some text."
    assert check_words._make_why("false", [{"depth": 1, "met": "no", "_why": "x", "text": "Deep."}]) == check_words.NOT_RECORDED


def test_a_single_check_with_nothing_to_quote_that_held_says_its_check_was_met():
    tree = {"kind": "all", "verdict": "true", "children": [{"kind": "mystery", "detail": "odd", "verdict": "true"}]}
    assert explain_checks("ran", tree)[0] == "its check was met."


# -- 7. a stored record with a bad new key loses the history --------------------------------------------------------------------


@pytest.mark.parametrize("bad", [
    {"requirements": [{"text": "x", "found": "", "met": "maybe", "depth": 0}]},
    {"requirements": [{"text": "x", "found": "", "met": "yes", "depth": 0}] * 41},
    {"why": 5}, {"words_fault": 5}, {"started_by": 5}])
def test_a_record_whose_new_keys_are_wrong_is_a_lost_history_kept_aside(tmp_path, bad):
    path = tmp_path / "h.json"
    text = json.dumps({"version": 2, "records": [dict(v1_record(), **bad)], "rules": {}})
    path.write_text(text)
    h = RunHistory(str(path))
    assert "could not be used" in h.load(NOW) and h.lost and h.records == []
    assert (tmp_path / "h.json.bad").read_text() == text


def test_forty_requirements_and_a_none_mark_are_valid(tmp_path):
    path = tmp_path / "h.json"
    lines = [{"text": "x", "found": "", "met": "yes", "depth": 0}] * 39 + [{"text": "1 more.", "found": "", "met": "none", "depth": 0}]
    path.write_text(json.dumps({"version": 2, "records": [dict(v1_record(), requirements=lines)], "rules": {}}))
    assert RunHistory(str(path)).load(NOW) == ""


# -- 8. small words -------------------------------------------------------------------------------------------------------------


def test_ordinals_and_whole_floats():
    assert [check_words._ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 14, 20, 21, 22, 23, 31)] == [
        "1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "14th", "20th", "21st", "22nd", "23rd", "31st"]
    assert plain_value(21.0) == "21" and plain_value(21.5) == "21.5" and plain_value(-0.0) == "0" and plain_value(3) == "3"
    assert not hasattr(check_words, "FLIP")


# -- 9. page logic, run in node ---------------------------------------------------------------------------------------------------


def page_function(name, end):
    html = open(PAGE, encoding="utf-8").read()
    return html[html.index(f"  function {name}"):html.index(f"  {end}")]


def run_node(script):
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout
    return json.loads(out)


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_retention_note_in_node():
    func = page_function("retentionNote", "function recentSection")
    script = ("function whenLong(x) { return '<' + x + '>'; }\n" + func +
              "\nconsole.log(JSON.stringify([retentionNote({}), retentionNote({runs_note:''}),"
              "retentionNote({runs_note:'1 earlier run is no longer kept.', runs_dropped_until:'T'}),"
              "retentionNote({runs_note:'30 earlier runs are no longer kept.', runs_dropped_until:'T'}),"
              "retentionNote({runs_note:'2 earlier runs are no longer kept.'})]))")
    assert run_node(script) == ["", "", "1 earlier run is no longer kept, the latest from <T>.",
                                "30 earlier runs are no longer kept, the latest from <T>.",
                                "2 earlier runs are no longer kept."]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_mark_of_a_requirement_in_node():
    html = open(PAGE, encoding="utf-8").read()
    marks = html[html.index("  var MARKS = "):html.index("\n", html.index("  var MARKS = "))]
    func = page_function("markOf", "function requirementsList")
    script = (marks + "\n" + func + "\nconsole.log(JSON.stringify(['yes','no','unknown','none','maybe','toString',undefined]"
              ".map(markOf)))")
    assert run_node(script) == [
        {"glyph": "✓", "label": "Met", "cls": "mk mk-yes"}, {"glyph": "✗", "label": "Not met", "cls": "mk mk-no"},
        {"glyph": "?", "label": "Could not be checked", "cls": "mk mk-unknown"}, None,
        {"glyph": "?", "label": "Could not be checked", "cls": "mk mk-unknown"},
        {"glyph": "?", "label": "Could not be checked", "cls": "mk mk-unknown"},
        {"glyph": "?", "label": "Could not be checked", "cls": "mk mk-unknown"}]
