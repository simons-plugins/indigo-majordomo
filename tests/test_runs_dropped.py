"""The page's "earlier runs are no longer kept" note comes from drops the history recorded when it removed records to
stay within its limits, never from comparing a firing counter with the records that happen to be stored."""

import json
from datetime import datetime, timedelta, timezone

import pytest

import dashboard
import run_history
from dashboard import compact_trace
from run_history import RunHistory
from test_dashboard import build, entry
from test_run_history_per_rule import at, aware_of, feed, NOW

START = datetime(2026, 12, 6, 0, 0)


def spaced(n, outcome="ran", start=START, hours=2):
    """n runs two hours apart: identical, but too far apart to merge, so n records."""
    return [at("r", outcome, start + timedelta(hours=hours * i)) for i in range(n)]


def rule_doc(history, rule="r"):
    doc = build([entry(rule)], history.records, facts=history.facts)
    return next(r for r in doc["rules"] if r["id"] == rule)


def facts_entry(**extra):
    base = {"acted": None, "checked": None, "failed": None, "since": "2026-12-01T00:00:00+00:00", "occurrences": []}
    base.update(extra)
    return base


def file_of(records=(), rules=None, version=2):
    return json.dumps({"version": version, "saved_at": "x", "began": "2026-12-01T00:00:00+00:00", "lost": None,
                       "records": list(records), "rules": rules if rules is not None else {}, "open_runs": []})


def stored_record(when_hour, outcome="ran", count=1, rule="r"):
    when = datetime(2026, 12, 7, when_hour, 0)
    rec = compact_trace(at(rule, outcome, when).to_dict(), rule.upper(), None, aware_of(when))
    rec["count"] = count
    return rec


# -- the live case: a drifted counter is not a drop -------------------------------------------------------------------


def test_a_stale_firing_counter_with_nothing_dropped_shows_no_note_and_total_equals_kept():
    recs = [dict(stored_record(h), trigger=str(h)) for h in range(4)]
    missed = dict(stored_record(5, "missed"), missed={"kind": "unrecorded", "due": ""})
    facts = {"r": facts_entry(total=5)}  # a file written by 2026.13.0: the counter says 5, four runs are stored
    rule = build([entry("r")], recs + [missed], facts=facts)["rules"][0]
    assert rule["runs_note"] == "" and rule["runs_total"] == 4 and rule["runs_kept"] == 4


# -- drops are recorded when they happen -------------------------------------------------------------------------------


def test_twenty_five_separate_runs_keep_twenty_and_record_five_dropped_with_the_newest_time(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    feed(h, *spaced(25))
    assert len(h.records) == 20 and h.facts["r"]["dropped"] == 5
    newest_dropped = START + timedelta(hours=2 * 4)
    assert h.facts["r"]["dropped_until"] == aware_of(newest_dropped)
    rule = rule_doc(h)
    assert rule["runs_total"] == 25 and rule["runs_kept"] == 20
    assert rule["runs_note"] == "5 earlier runs are no longer kept."
    assert rule["runs_dropped_until"] == aware_of(newest_dropped)


def test_the_drops_survive_save_and_reload_and_a_later_drop_adds_to_them(tmp_path):
    path = tmp_path / "h.json"
    h = RunHistory(str(path))
    feed(h, *spaced(25))
    h.save(NOW)
    again = RunHistory(str(path))
    assert again.load(NOW) == "" and again.facts["r"]["dropped"] == 5
    feed(again, *spaced(2, start=START + timedelta(days=3)))
    assert again.facts["r"]["dropped"] == 7
    assert again.facts["r"]["dropped_until"] == aware_of(START + timedelta(hours=2 * 6))
    assert rule_doc(again)["runs_total"] == 27


def test_one_dropped_singular_reads_as_one_run():
    recs = [stored_record(1)]
    facts = {"r": facts_entry(dropped=1, dropped_until="2026-12-06T10:00:00+00:00")}
    rule = build([entry("r")], recs, facts=facts)["rules"][0]
    assert rule["runs_note"] == "1 earlier run is no longer kept." and rule["runs_total"] == 2


def test_a_dropped_merged_record_adds_its_whole_count(tmp_path, monkeypatch):
    monkeypatch.setattr(run_history, "MAX_ACTED_PER_RULE", 1)
    h = RunHistory(str(tmp_path / "h.json"))
    feed(h, *[at("r", "ran", datetime(2026, 12, 7, 1, 0, s)) for s in range(7)])  # seven identical: one record, count 7
    assert [r["count"] for r in h.records] == [7] and "dropped" not in h.facts["r"]
    feed(h, at("r", "ran", datetime(2026, 12, 7, 5, 0)))
    assert h.facts["r"]["dropped"] == 7 and len(h.records) == 1


def test_dropped_missed_reports_are_not_runs_and_a_rule_that_only_lost_those_has_no_note(tmp_path, monkeypatch):
    monkeypatch.setattr(run_history, "MAX_OTHER_PER_RULE", 2)
    h = RunHistory(str(tmp_path / "h.json"))
    h.observe(["r"], NOW)
    feed(h, *spaced(6, "missed"))
    assert h.facts["r"].get("dropped", 0) == 0 and h.facts["r"].get("dropped_until") is None
    assert rule_doc(h)["runs_note"] == ""


def test_drops_on_the_load_path_are_counted(tmp_path):
    path = tmp_path / "h.json"
    records = [stored_record(h, count=2) for h in range(1, 23)]  # 22 stored, only 20 allowed
    for i, rec in enumerate(records):
        rec["trigger"] = str(i)
    path.write_text(file_of(records, {"r": facts_entry()}))
    h = RunHistory(str(path))
    assert h.load(NOW) == "" and len(h.records) == 20
    assert h.facts["r"]["dropped"] == 4 and h.facts["r"]["dropped_until"] == records[1]["last_when"]
    assert h.dirty and h.urgent


def test_the_file_safety_bound_drops_are_counted_for_a_rule_with_no_facts_yet(tmp_path, monkeypatch):
    monkeypatch.setattr(run_history, "MAX_FILE_RECORDS", 3)
    path = tmp_path / "h.json"
    path.write_text(file_of([stored_record(h) for h in range(1, 6)], {}))
    h = RunHistory(str(path))
    assert h.load(NOW) == "" and len(h.records) == 3 and h.facts["r"]["dropped"] == 2


def test_drops_on_the_interrupted_path_are_counted(tmp_path, monkeypatch):
    monkeypatch.setattr(run_history, "MAX_ACTED_PER_RULE", 1)
    path = tmp_path / "h.json"
    open_run = dict(stored_record(9), outcome="interrupted", was="running")
    path.write_text(json.dumps({"version": 2, "saved_at": "x", "began": "2026-12-01T00:00:00+00:00", "lost": None,
                                "records": [stored_record(1)], "rules": {"r": facts_entry()},
                                "open_runs": [open_run]}))
    h = RunHistory(str(path))
    assert h.load(NOW) == "" and [r["outcome"] for r in h.records] == ["interrupted"]
    assert h.facts["r"]["dropped"] == 1


# -- records that go for another reason are not drops ------------------------------------------------------------------


def test_a_deleted_rules_drops_go_with_it_and_do_not_come_back_for_a_new_rule_with_that_id(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    feed(h, *spaced(25))
    h.prune_facts(set())
    assert h.facts == {} and h.records == []
    h.observe(["r"], NOW)
    feed(h, *spaced(1, start=START + timedelta(days=5)))
    assert h.facts["r"].get("dropped", 0) == 0 and rule_doc(h)["runs_note"] == ""


def test_a_history_that_could_not_be_read_reports_lost_and_counts_no_drops(tmp_path):
    path = tmp_path / "h.json"
    path.write_text("{not json")
    h = RunHistory(str(path))
    assert "could not be used" in h.load(NOW) and h.lost and h.facts == {}
    assert all("dropped" not in f for f in h.facts.values())


# -- old and bad files -------------------------------------------------------------------------------------------------


def test_a_file_from_the_previous_build_reads_as_nothing_dropped_and_loses_its_counter(tmp_path):
    path = tmp_path / "h.json"
    path.write_text(file_of([stored_record(1)], {"r": facts_entry(total=5)}))
    h = RunHistory(str(path))
    assert h.load(NOW) == "" and h.lost is None
    assert "dropped" not in h.facts["r"] and "total" not in h.facts["r"]
    assert rule_doc(h)["runs_note"] == ""


@pytest.mark.parametrize("extra", [
    {"dropped": "5"}, {"dropped": -1}, {"dropped": 2.0}, {"dropped": True}, {"dropped": None},
    {"dropped": 1, "dropped_until": "garbage"}, {"dropped": 1, "dropped_until": "2026-12-07T10:00:00"},
    {"dropped": 1, "dropped_until": 5},
])
def test_a_bad_dropped_value_makes_the_file_unreadable_in_the_existing_way(tmp_path, extra):
    path = tmp_path / "h.json"
    path.write_text(file_of([], {"r": facts_entry(**extra)}))
    h = RunHistory(str(path))
    assert "could not be used" in h.load(NOW) and h.lost and h.facts == {}
    assert (tmp_path / "h.json.bad").exists()


def test_a_data_file_without_the_new_keys_still_builds_with_no_false_note():
    rule = build([entry("r")], [stored_record(1)], facts={"r": facts_entry(total=9)})["rules"][0]
    assert (rule["runs_note"], rule["runs_total"], rule["runs_kept"]) == ("", 1, 1)
    assert rule["runs_dropped_until"] == ""


def test_facts_made_from_records_alone_have_nothing_dropped():
    facts = dashboard.facts_from_records([stored_record(1)])
    assert "total" not in facts["r"] and facts["r"].get("dropped", 0) == 0
