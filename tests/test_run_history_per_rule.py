"""Per-rule run history: separate limits for runs that acted and runs that did nothing, merging only runs that are
close together and identical, the version 1 file, and what the dashboard publishes from it."""

import json
from datetime import datetime, timedelta, timezone

import pytest

import dashboard
import run_history
from dashboard import build_dashboard, compact_trace
from engine_trace import Trace
from run_history import RunHistory
from test_dashboard import SPEC, build, entry, snapshot

NOW = datetime(2026, 12, 7, 23, 0, 0, tzinfo=timezone.utc)
SUBJECT = "Dishwasher Connect (1717661374) state operationState"


def aware_of(when):
    return when.replace(tzinfo=timezone.utc).isoformat(timespec="seconds")


def leaf(observed, verdict, target="Ready"):
    return {"kind": "device", "detail": f"device {SUBJECT} equals {target!r}", "subject": SUBJECT, "op": "equals",
            "target": target, "observed": observed, "verdict": verdict}


def tree(observed="Run", verdict="false"):
    return {"kind": "all", "verdict": verdict, "children": [leaf(observed, verdict)]}


def at(rule="r", outcome="ran", when=datetime(2026, 12, 7, 20, 30), trigger_time="20:30", conditions=None, steps=None):
    t = Trace(rule, when, {"when_index": 0, "kind": "time", "time": trigger_time},
              steps if steps is not None else SPEC["then"])
    t.outcome, t.conditions = outcome, conditions
    return t


def feed(history, *traces, rule="r"):
    history.ingest(rule, rule.upper(), list(traces), None, aware_of)


def day(hour, minute, second=0):
    return datetime(2026, 12, 7, hour, minute, second)


# -- merging only runs that are close together and identical ---------------------------------------------------------


def test_two_identical_runs_ninety_minutes_apart_are_two_records_with_their_own_times_and_triggers(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    feed(h, at(when=day(20, 30), trigger_time="20:30"), at(when=day(22, 0), trigger_time="22:00"))
    assert [(r["count"], r["first_when"][11:16], r["trigger"]) for r in h.records] == \
        [(1, "20:30", "At 20:30"), (1, "22:00", "At 22:00")]


def test_identical_runs_fourteen_minutes_apart_are_one_record_and_exactly_fifteen_is_not(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    feed(h, at(when=day(20, 0)), at(when=day(20, 14, 59)))
    assert [(r["count"], r["first_when"][11:19], r["last_when"][11:19]) for r in h.records] == [(2, "20:00:00", "20:14:59")]
    g = RunHistory(str(tmp_path / "g.json"))
    feed(g, at(when=day(20, 0)), at(when=day(20, 15, 0)))
    assert [r["count"] for r in g.records] == [1, 1]
    assert dashboard.MERGE_WITHIN == timedelta(minutes=15)


def test_the_gap_is_from_the_last_time_of_the_previous_record_so_a_steady_burst_stays_one_record(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    feed(h, *[at(when=day(20, 0) + timedelta(minutes=10 * i)) for i in range(5)])
    assert [r["count"] for r in h.records] == [5]


def test_a_different_check_stopping_the_rule_or_a_different_value_read_is_not_merged_even_inside_the_window(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    feed(h, at("r", "conditions_false", day(20, 0), conditions=tree("Run")),
         at("r", "conditions_false", day(20, 1), conditions=tree("Run")),
         at("r", "conditions_false", day(20, 2), conditions=tree("Pause")))
    assert [r["count"] for r in h.records] == [2, 1]
    other = tree("Pause")
    other["children"][0]["subject"] = "Another thing state x"
    other["children"][0]["detail"] = "device Another thing state x equals 'Ready'"
    feed(h, at("r", "conditions_false", day(20, 3), conditions=other))
    assert [r["count"] for r in h.records] == [2, 1, 1]


def test_a_different_trigger_step_result_or_outcome_is_not_merged(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    failing = at(when=day(20, 3))
    failing.outcome = "failed"
    failing.steps[0]["status"] = "failed"
    feed(h, at(when=day(20, 0), trigger_time="20:00"), at(when=day(20, 1), trigger_time="20:01"),
         at(when=day(20, 2), trigger_time="20:01"), failing)
    assert [(r["outcome"], r["count"]) for r in h.records] == [("ran", 1), ("ran", 2), ("failed", 1)]


# -- limits per rule -------------------------------------------------------------------------------------------------


def varied(n, start=day(0, 0)):
    """n runs that did nothing, each with a different value read, so none merges."""
    return [at("r", "conditions_false", start + timedelta(minutes=20 * i), conditions=tree(f"v{i}")) for i in range(n)]


def test_the_two_limits_are_named_constants():
    assert run_history.MAX_ACTED_PER_RULE == 20 and run_history.MAX_NOTHING_PER_RULE == 20


def test_five_hundred_did_nothing_firings_cannot_push_out_acted_records_or_another_rules_records(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    feed(h, *[at("r", "ran", day(1, 0) + timedelta(hours=i)) for i in range(3)])
    feed(h, *[at("s", "ran", day(1, 30) + timedelta(hours=i)) for i in range(3)], rule="s")
    feed(h, *[at("s", "conditions_false", day(10, 0) + timedelta(minutes=20 * i), conditions=tree(f"s{i}"))
              for i in range(30)], rule="s")
    feed(h, *varied(500, start=datetime(2026, 12, 6, 0, 0)))
    mine = [r for r in h.records if r["rule_id"] == "r"]
    assert sum(r["outcome"] == "ran" for r in mine) == 3
    assert sum(r["outcome"] == "conditions_false" for r in mine) == run_history.MAX_NOTHING_PER_RULE
    theirs = [r for r in h.records if r["rule_id"] == "s"]
    assert sum(r["outcome"] == "ran" for r in theirs) == 3
    assert sum(r["outcome"] == "conditions_false" for r in theirs) == run_history.MAX_NOTHING_PER_RULE
    kept = [r["conditions"][1]["reading"] for r in mine if r["outcome"] == "conditions_false"]
    assert kept == [f"'v{i}'" for i in range(480, 500)]  # the newest twenty


def test_acted_records_are_capped_at_twenty_per_rule_without_touching_did_nothing_ones(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    feed(h, *varied(5))
    feed(h, *[at("r", "ran", day(12, 0) + timedelta(hours=i), trigger_time=f"{i}") for i in range(30)])
    kinds = [r["outcome"] for r in h.records]
    assert kinds.count("ran") == 20 and kinds.count("conditions_false") == 5
    assert [r["trigger"] for r in h.records if r["outcome"] == "ran"][-1] == "At 29"


def test_failed_missed_and_unknown_outcomes_count_with_the_acted_ones(tmp_path):
    assert run_history.kind_of({"outcome": "conditions_false"}) == "nothing"
    for outcome in ("ran", "failed", "missed", "conditions_unknown", "skipped_busy", "abandoned", "interrupted"):
        assert run_history.kind_of({"outcome": outcome}) == "acted"


def test_totals_and_last_run_facts_do_not_depend_on_the_capped_lists(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    feed(h, at("r", "ran", day(1, 0)))
    feed(h, *varied(500, start=datetime(2026, 12, 6, 0, 0)))
    fact = h.facts["r"]
    assert fact["total"] == 501 and fact["acted"]["when"].startswith("2026-12-07T01:00") and fact["checked"]


def test_a_file_cannot_make_the_history_unbounded(tmp_path, monkeypatch):
    monkeypatch.setattr(run_history, "MAX_FILE_RECORDS", 50)
    path = tmp_path / "h.json"
    h = RunHistory(str(path))
    base = compact_trace(at("r", "ran", day(1, 0)).to_dict(), "R", None, "2026-12-07T01:00:00+00:00")
    records = [dict(base, rule_id=f"rule{i}") for i in range(500)]
    path.write_text(json.dumps({"version": 2, "records": records, "rules": {}}))
    g = RunHistory(str(path))
    assert g.load(NOW) == "" and len(g.records) == 50 and g.records[-1]["rule_id"] == "rule499"


# -- version 1 ---------------------------------------------------------------------------------------------------------


def v1_record(rule="r", count=1, first="2026-12-07T08:00:00+00:00", last="2026-12-07T08:30:00+00:00", outcome="ran"):
    rec = compact_trace(at(rule, outcome, day(8, 0)).to_dict(), rule.upper(), None, first)
    rec.pop("verdict", None)
    rec.update(count=count, first_when=first, last_when=last)
    return rec


def v1_file(records, facts=None):
    return json.dumps({"version": 1, "saved_at": "x", "began": "2026-12-01T00:00:00+00:00", "lost": None,
                       "records": records, "rules": facts or {}, "open_runs": []})


def test_a_version_one_file_loads_keeps_merged_records_merged_and_is_written_as_version_two(tmp_path):
    path = tmp_path / "h.json"
    path.write_text(v1_file([v1_record(count=14)], {"r": {"acted": {"when": "2026-12-07T08:30:00+00:00",
                                                                     "outcome": "ran"}, "checked": None,
                                                              "failed": None, "total": 40,
                                                              "since": "2026-12-01T00:00:00+00:00"}}))
    h = RunHistory(str(path))
    assert h.load(NOW) == "" and h.lost is None
    assert [(r["count"], r["first_when"], r["last_when"]) for r in h.records] == \
        [(14, "2026-12-07T08:00:00+00:00", "2026-12-07T08:30:00+00:00")]
    assert h.facts["r"]["total"] == 40 and h.facts["r"]["acted"]["outcome"] == "ran"
    assert h.dirty and h.urgent
    h.save(NOW)
    saved = json.loads(path.read_text())
    assert saved["version"] == run_history.HISTORY_VERSION == 2 and saved["records"][0]["count"] == 14
    assert not (tmp_path / "h.json.bad").exists()


def test_a_version_one_file_over_the_new_limits_is_trimmed_not_lost(tmp_path):
    path = tmp_path / "h.json"
    records = [v1_record("r", outcome="conditions_false", first=f"2026-12-07T{h:02d}:{m:02d}:00+00:00",
                         last=f"2026-12-07T{h:02d}:{m:02d}:00+00:00") for h in range(10) for m in (0, 30)]
    path.write_text(v1_file(records))
    h = RunHistory(str(path))
    assert h.load(NOW) == "" and len(h.records) == run_history.MAX_NOTHING_PER_RULE and h.lost is None
    assert h.records[-1]["last_when"].startswith("2026-12-07T09:30")


def test_a_version_one_run_is_not_given_times_it_never_stored(tmp_path):
    path = tmp_path / "h.json"
    path.write_text(v1_file([v1_record(count=5)]))
    h = RunHistory(str(path))
    h.load(NOW)
    assert h.records[0]["count"] == 5 and "times" not in h.records[0] and "verdict" not in h.records[0]


@pytest.mark.parametrize("content", ["not json", json.dumps({"version": 3, "records": []}),
                                     json.dumps({"version": 0, "records": []}),
                                     json.dumps({"version": 1, "records": [{"rule_id": 1}]})])
def test_a_file_that_cannot_be_read_is_kept_aside_as_before_and_says_history_was_lost(tmp_path, content):
    path = tmp_path / "h.json"
    path.write_text(content)
    h = RunHistory(str(path))
    problem = h.load(NOW)
    assert "could not be used" in problem and h.lost and h.records == []
    assert (tmp_path / "h.json.bad").read_text() == content


def test_a_bad_file_that_cannot_be_kept_aside_is_never_overwritten(tmp_path, monkeypatch):
    path = tmp_path / "h.json"
    path.write_text("junk")
    monkeypatch.setattr(RunHistory, "_keep_aside", lambda self: None)
    h = RunHistory(str(path))
    h.load(NOW)
    with pytest.raises(OSError):
        h.save(NOW)
    assert path.read_text() == "junk"


# -- what the record says ---------------------------------------------------------------------------------------------


def test_a_did_nothing_record_says_which_check_stopped_it_and_the_value_read(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    feed(h, at("r", "conditions_false", day(20, 0), conditions=tree("Run")))
    assert h.records[0]["verdict"] == f"Stopped at: {SUBJECT} was 'Run', not 'Ready'"
    assert h.records[0]["conditions"][1]["reading"] == "'Run'"


def test_an_unread_value_is_unknown_in_the_record_not_a_guess():
    unread = {"kind": "device", "detail": "device D (1) state s equals 1", "verdict": "unknown", "reason": "cannot read: gone"}
    rec = compact_trace(at("r", "conditions_unknown", day(1, 0),
                           conditions={"kind": "all", "verdict": "unknown", "children": [unread]}).to_dict(), "R")
    assert rec["conditions"][1]["reading"] is None and " was " not in rec["verdict"]
    assert rec["verdict"].startswith("Could not decide")


def test_a_record_without_conditions_that_did_nothing_still_has_a_reason(tmp_path):
    rec = compact_trace(at("r", "conditions_false", day(1, 0)).to_dict(), "R")
    assert rec["verdict"] == "Stopped at: the check that stopped it was not recorded"


# -- what the dashboard publishes -------------------------------------------------------------------------------------


def records_of(h):
    return list(h.records)


def test_the_dashboard_is_version_three_and_publishes_twenty_rows_per_rule_mixing_both_kinds_by_time(tmp_path):
    assert dashboard.DASHBOARD_VERSION == 3 and dashboard.MAX_RULE_RUNS == 20
    h = RunHistory(str(tmp_path / "h.json"))
    for i in range(30):
        feed(h, at("r", "ran" if i % 2 else "conditions_false", day(0, 0) + timedelta(minutes=20 * i),
                   conditions=tree(f"v{i}")))
    doc = build([entry("r")], records_of(h), facts=h.facts)
    runs = doc["rules"][0]["runs"]
    assert len(runs) == 20
    stamps = [r["when"] for r in runs]
    assert stamps == sorted(stamps, reverse=True) and {r["kind"] for r in runs} == {"ran", "nothing"}
    assert runs[0]["when"].startswith("2026-12-07T09:40")


def test_each_row_has_its_verdict_checks_flag_and_exact_time_and_the_conditions_carry_readings(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    feed(h, at("r", "conditions_false", day(20, 30), conditions=tree("Run")),
         at("r", "ran", day(22, 0), trigger_time="22:00", conditions=tree("Ready", "true")))
    rows = build([entry("r")], records_of(h), facts=h.facts)["rules"][0]["runs"]
    assert [r["checks"] for r in rows] == ["passed", "stopped"]
    assert rows[1]["verdict"].startswith("Stopped at: ") and rows[0]["verdict"].startswith("Passed: ")
    assert rows[1]["conditions"][1]["reading"] == "'Run'"
    assert rows[0]["count"] == 1 and rows[0]["first_when"] == rows[0]["when"]


def test_an_old_record_without_a_verdict_still_gets_an_honest_one():
    old = v1_record(outcome="conditions_false")
    old["conditions"] = [{"depth": 0, "text": "all of these", "verdict": "false", "reason": ""},
                         {"depth": 1, "text": "device D state s equals 1", "verdict": "false", "reason": ""}]
    row = build([entry("r")], [old])["rules"][0]["runs"][0]
    assert row["verdict"] == "Stopped at: device D state s equals 1 (the value read was not recorded)"
    assert row["checks"] == "stopped"


def test_rows_without_checks_have_no_verdict_and_no_checks_flag():
    rec = v1_record(outcome="missed")
    rec["missed"] = {"kind": "unrecorded", "due": ""}
    row = build([entry("r")], [rec])["rules"][0]["runs"][0]
    assert row["verdict"] == "" and row["checks"] == ""


def test_the_totals_and_the_note_are_truthful_when_records_were_dropped_or_rows_cut():
    recs = [dict(v1_record(first=f"2026-12-07T{h:02d}:00:00+00:00", last=f"2026-12-07T{h:02d}:00:00+00:00"),
                 trigger=str(h), count=1) for h in range(23)]
    doc = build([entry("r")], recs, facts={"r": {"acted": None, "checked": None, "failed": None, "total": 60,
                                               "since": "x"}})
    rule = doc["rules"][0]
    assert (rule["runs_total"], rule["runs_kept"], len(rule["runs"])) == (60, 23, 20)
    assert "Earlier runs are no longer kept." in rule["runs_note"] and "newest 20" in rule["runs_note"]
    quiet = build([entry("r")], recs[:3], facts={"r": {"acted": None, "checked": None, "failed": None, "total": 3,
                                                       "since": "x"}})["rules"][0]
    assert quiet["runs_note"] == ""


def test_merged_rows_keep_count_first_when_and_when():
    a = dict(v1_record(first="2026-12-07T08:00:00+00:00", last="2026-12-07T08:00:00+00:00"), trigger="t")
    b = dict(a, first_when="2026-12-07T08:10:00+00:00", last_when="2026-12-07T08:10:00+00:00")
    row = build([entry("r")], [a, b])["rules"][0]["runs"][0]
    assert (row["count"], row["first_when"], row["when"]) == (2, "2026-12-07T08:00:00+00:00", "2026-12-07T08:10:00+00:00")
    far = dict(a, first_when="2026-12-07T09:00:00+00:00", last_when="2026-12-07T09:00:00+00:00")
    assert len(build([entry("r")], [a, far])["rules"][0]["runs"]) == 2


def test_a_record_carried_over_from_version_one_does_not_promise_its_runs_were_close_together(tmp_path):
    path = tmp_path / "h.json"
    path.write_text(v1_file([v1_record(count=14)]))
    h = RunHistory(str(path))
    h.load(NOW)
    assert h.records[0]["loose"] is True
    row = build([entry("r")], h.records)["rules"][0]["runs"][0]
    assert row["count"] == 14 and row["close_together"] is False
    fresh = RunHistory(str(tmp_path / "g.json"))
    feed(fresh, at(when=day(20, 0)), at(when=day(20, 1)))
    assert build([entry("r")], fresh.records)["rules"][0]["runs"][0]["close_together"] is True


def test_a_verdict_that_is_not_text_is_a_lost_history_not_a_crash(tmp_path):
    path = tmp_path / "h.json"
    bad = dict(v1_record(), verdict=5)
    path.write_text(json.dumps({"version": 2, "records": [bad], "rules": {}}))
    h = RunHistory(str(path))
    assert "could not be used" in h.load(NOW) and h.lost


def test_a_loose_record_merged_with_a_new_one_stays_loose():
    old = dict(v1_record(count=3, first="2026-12-07T08:00:00+00:00", last="2026-12-07T08:05:00+00:00"), loose=True,
               trigger="t")
    new = dict(old, count=1, first_when="2026-12-07T08:06:00+00:00", last_when="2026-12-07T08:06:00+00:00")
    new.pop("loose")
    assert dashboard.same_group(old, new)
    merged = dashboard.merge_pair(old, new)
    assert merged["count"] == 4 and merged["loose"] is True
