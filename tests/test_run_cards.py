"""The Runs cards for a person: what a record keeps of the plain words, what the data file publishes, an old record, and
the card's time line."""

import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from dashboard import compact_trace
from engine_conditions import evaluate
from engine_trace import Trace
from run_history import RunHistory
from test_check_words import DISH, World
from test_dashboard import build, entry
from test_run_history_per_rule import NOW, aware_of, day, feed, v1_file, v1_record

PAGE = os.path.join(os.path.dirname(__file__), "..", "Majordomo.indigoPlugin", "Contents", "Resources", "pages",
                    "majordomo.html")
SPEC = {"id": "r", "name": "R", "when": [{"time": "20:30"}, {"time": "22:00"}],
        "if": [{"not": {"any": [{"device": DISH, "state": "operationState", "equals": "Run"}]}}],
        "then": [{"plugin_action": {"plugin_id": "com.simons-plugins.domio", "action_id": "send"}}]}


def run_at(when, state="Ready", outcome="ran"):
    tree = evaluate(SPEC["if"], World({(DISH["id"], "operationState"): state}), when)[1]
    t = Trace("r", when, {"when_index": 1, "kind": "time", "time": "22:00"}, SPEC["then"])
    t.outcome, t.conditions = outcome, tree
    return t


def test_a_new_record_keeps_the_plain_words_and_what_started_it():
    rec = compact_trace(run_at(day(22, 0)).to_dict(), "R", SPEC, "2026-12-07T22:00:00+00:00")
    assert rec["why"] == "Dishwasher Connect was Ready." and rec["started_by"] == "the 22:00 time"
    assert rec["requirements"] == [{"text": "Dishwasher Connect operationState must not be Run.",
                                    "found": "It was Ready.", "met": "yes", "depth": 0}]
    assert "verdict" in rec and "conditions" in rec  # the earlier keys are still there for other readers


def test_the_data_file_publishes_the_words_and_a_merged_record_keeps_the_latest_ones(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    h.ingest("r", "R", [run_at(day(22, 0), "Ready"), run_at(day(22, 5), "Ready")], json.dumps(SPEC), aware_of)
    row = build([entry("r", spec=SPEC)], h.records, facts=h.facts)["rules"][0]["runs"][0]
    assert row["count"] == 2 and row["why"] == "Dishwasher Connect was Ready." and row["started_by"] == "the 22:00 time"
    assert row["requirements"][0]["met"] == "yes"


def test_a_record_with_a_bad_requirements_list_is_a_lost_history_not_a_crash(tmp_path):
    path = tmp_path / "h.json"
    bad = dict(v1_record(), requirements=[{"text": 5}])
    path.write_text(json.dumps({"version": 2, "records": [bad], "rules": {}}))
    h = RunHistory(str(path))
    assert "could not be used" in h.load(NOW) and h.lost


def test_a_record_written_by_2026_13_shows_its_stored_sentence_as_the_reason_and_no_checks_list():
    old = dict(v1_record(outcome="conditions_false"), verdict="Stopped at: Must be calendar weekday [judged on 2026-12-12, "
                                                             "the date this time was due; handled 2026-12-12T09:00:00]")
    row = build([entry("r")], [old])["rules"][0]["runs"][0]
    assert row["why"] == "Stopped at: Must be calendar weekday" and "[" not in row["why"] and "judged" not in row["why"]
    assert row["requirements"] == [] and row["started_by"] == "" and row["verdict"] == old["verdict"]
    bare = dict(v1_record(outcome="conditions_false"))  # no stored sentence at all
    row = build([entry("r")], [bare])["rules"][0]["runs"][0]  # no stored sentence: no why, the page shows its text
    assert row["why"] == "" and row["text"] == "checked, did nothing"


def test_a_missed_row_and_a_row_with_nothing_to_say_have_an_empty_why():
    rec = dict(v1_record(outcome="missed"), missed={"kind": "unrecorded", "due": ""})
    row = build([entry("r")], [rec])["rules"][0]["runs"][0]
    assert row["why"] == "" and row["requirements"] == []


# -- the card's time line, run in node against the page's own function ---------------------------------------------------


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_time_line_for_one_two_and_five_runs():
    html = open(PAGE, encoding="utf-8").read()
    func = html[html.index("  function timeLine"):html.index("  function runCount")]
    script = ("var MERGE_MINUTES = 15; function whenSeconds(x) { return x; }\n" + func +
              "\nconsole.log(JSON.stringify([timeLine({count:1,first_when:'a',when:'b'}),"
              "timeLine({count:2,first_when:'A',when:'B',close_together:false}),"
              "timeLine({count:5,first_when:'A',when:'B',close_together:true}),"
              "timeLine({count:5,first_when:'A',when:'B',close_together:false})]))")
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == ["b", "A and B", "5 runs between A and B, each less than 15 minutes after the one before",
                               "5 runs between A and B"]
