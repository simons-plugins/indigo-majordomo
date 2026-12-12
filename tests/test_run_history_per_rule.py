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


def stored(*records):
    """What ingest would have stored for these records, oldest first."""
    out: list = []
    for record in records:
        dashboard.add_record(out, dict(record))
    return out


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


def test_a_different_check_stopping_the_rule_is_a_new_row_but_a_different_value_read_by_the_same_check_is_not(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    feed(h, at("r", "conditions_false", day(20, 0), conditions=tree("Run")),
         at("r", "conditions_false", day(20, 1), conditions=tree("Run")),
         at("r", "conditions_false", day(20, 2), conditions=tree("Pause")))
    assert [r["count"] for r in h.records] == [3]  # the same check decided each time; the value moved
    assert h.records[0]["conditions"][1]["reading"] == "'Pause'"  # the newest values are kept
    other = tree("Pause")
    other["children"][0]["subject"] = "Another thing state x"
    other["children"][0]["detail"] = "device Another thing state x equals 'Ready'"
    feed(h, at("r", "conditions_false", day(20, 3), conditions=other))
    assert [r["count"] for r in h.records] == [3, 1]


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


def test_there_are_three_kinds_acted_nothing_and_other(tmp_path):
    assert run_history.kind_of({"outcome": "conditions_false"}) == "nothing"
    for outcome in ("ran", "failed", "engine_error", "tripped", "abandoned", "interrupted"):
        assert run_history.kind_of({"outcome": outcome}) == "acted"
    for outcome in ("missed", "trigger_unknown", "skipped_busy", "conditions_unknown", "something_new"):
        assert run_history.kind_of({"outcome": outcome}) == "other"


def test_totals_and_last_run_facts_do_not_depend_on_the_capped_lists(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    feed(h, at("r", "ran", day(1, 0)))
    feed(h, *varied(500, start=datetime(2026, 12, 6, 0, 0)))
    fact = h.facts["r"]
    runs_kept = sum(r["count"] for r in h.records)
    assert runs_kept + fact["dropped"] == 501 and fact["acted"]["when"].startswith("2026-12-07T01:00") and fact["checked"]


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
    for key in ("verdict", "trigger_key", "shape", "why", "requirements", "started_by"):  # an old record has none of these
        rec.pop(key, None)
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
    assert "total" not in h.facts["r"] and h.facts["r"]["acted"]["outcome"] == "ran"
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
    assert h.records[0]["verdict"] == f"Stopped at: {SUBJECT} was 'Run', and it must be 'Ready'"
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


def test_the_dashboard_is_version_three_and_publishes_twenty_rows_of_each_kind_per_rule_mixed_by_time(tmp_path):
    assert dashboard.DASHBOARD_VERSION == 3 and dashboard.MAX_RULE_RUNS == 20
    h = RunHistory(str(tmp_path / "h.json"))
    for i in range(60):
        feed(h, at("r", "ran" if i % 2 else "conditions_false", day(0, 0) + timedelta(minutes=20 * i),
                   conditions=tree(f"v{i}"), trigger_time=str(i)))
    doc = build([entry("r")], h.records, facts=h.facts)
    runs = doc["rules"][0]["runs"]
    assert len(runs) == 40 and [r["kind"] for r in runs].count("ran") == 20  # twenty of each kind are kept and shown
    stamps = [r["when"] for r in runs]
    assert stamps == sorted(stamps, reverse=True) and {r["kind"] for r in runs} == {"ran", "nothing"}
    assert runs[0]["when"].startswith("2026-12-07T19:40")


def test_each_row_has_its_verdict_checks_flag_and_exact_time_and_the_conditions_carry_readings(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    feed(h, at("r", "conditions_false", day(20, 30), conditions=tree("Run")),
         at("r", "ran", day(22, 0), trigger_time="22:00", conditions=tree("Ready", "true")))
    rows = build([entry("r")], records_of(h), facts=h.facts)["rules"][0]["runs"]
    assert [r["checks"] for r in rows] == ["passed", "stopped"]
    assert rows[1]["verdict"].startswith("Stopped at: ") and rows[0]["verdict"].startswith("Passed: ")
    assert rows[1]["conditions"][1]["reading"] == "'Run'"
    assert rows[0]["count"] == 1 and rows[0]["first_when"] == rows[0]["when"]


def test_an_old_record_without_a_verdict_gets_a_fixed_honest_sentence_by_outcome_only():
    expected = {"conditions_false": "Stopped at: the check that stopped it was not recorded",
                "conditions_unknown": "Could not decide: the check was not recorded",
                "ran": "Passed: all checks", "failed": "Passed: all checks", "abandoned": "Passed: all checks",
                "missed": "", "interrupted": "", "skipped_busy": "", "engine_error": ""}
    for outcome, sentence in expected.items():
        old = v1_record(outcome=outcome)
        if outcome == "missed":
            old["missed"] = {"kind": "unrecorded", "due": ""}
        assert build([entry("r")], [old])["rules"][0]["runs"][0]["verdict"] == sentence, outcome
    old = v1_record(outcome="conditions_false")  # its flat list of checks is not read: nothing is guessed from it
    old["conditions"] = [{"depth": 0, "text": "all of these", "verdict": "false", "reason": ""},
                         {"depth": 1, "text": "device D state s equals 1", "verdict": "false", "reason": ""}]
    row = build([entry("r")], [old])["rules"][0]["runs"][0]
    assert row["verdict"] == "Stopped at: the check that stopped it was not recorded" and row["checks"] == "stopped"


def test_rows_without_checks_have_no_verdict_and_no_checks_flag():
    rec = v1_record(outcome="missed")
    rec["missed"] = {"kind": "unrecorded", "due": ""}
    row = build([entry("r")], [rec])["rules"][0]["runs"][0]
    assert row["verdict"] == "" and row["checks"] == ""


def test_the_totals_and_the_note_are_truthful_when_records_were_dropped():
    recs = [dict(v1_record(first=f"2026-12-07T{h:02d}:00:00+00:00", last=f"2026-12-07T{h:02d}:00:00+00:00"),
                 trigger=str(h), count=1) for h in range(23)]
    doc = build([entry("r")], recs, facts={"r": {"acted": None, "checked": None, "failed": None, "dropped": 37,
                                               "since": "x"}})
    rule = doc["rules"][0]
    assert (rule["runs_total"], rule["runs_kept"], len(rule["runs"])) == (60, 23, 20)
    assert rule["runs_note"] == "37 earlier runs are no longer kept."
    quiet = build([entry("r")], recs[:3], facts={"r": {"acted": None, "checked": None, "failed": None, "dropped": 0,
                                                       "since": "x"}})["rules"][0]
    assert quiet["runs_note"] == ""


def test_merged_rows_keep_count_first_when_and_when():
    a = dict(v1_record(first="2026-12-07T08:00:00+00:00", last="2026-12-07T08:00:00+00:00"), trigger="t")
    b = dict(a, first_when="2026-12-07T08:10:00+00:00", last_when="2026-12-07T08:10:00+00:00")
    row = build([entry("r")], stored(a, b))["rules"][0]["runs"][0]
    assert (row["count"], row["first_when"], row["when"]) == (2, "2026-12-07T08:00:00+00:00", "2026-12-07T08:10:00+00:00")
    far = dict(a, first_when="2026-12-07T09:00:00+00:00", last_when="2026-12-07T09:00:00+00:00")
    assert len(build([entry("r")], stored(a, far))["rules"][0]["runs"]) == 2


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


# -- merging is per rule: another rule's records in between do not keep a rule's runs apart --------------------------


def nothing(rule, when, observed="Run"):
    return at(rule, "conditions_false", when, conditions=tree(observed))


def pass_of(h, *items):
    """Ingest several rules' traces in one pass: (rule, trace) pairs."""
    h.ingest_all([(rule, rule.upper(), [t], None) for rule, t in items], aware_of)


def test_two_busy_rules_alternating_every_minute_for_an_hour_are_one_record_each(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    items = []
    for minute in range(60):
        items.append(("a", nothing("a", day(10, minute))))
        items.append(("b", nothing("b", day(10, minute, 30))))
    pass_of(h, *items)
    assert sorted((r["rule_id"], r["count"]) for r in h.records) == [("a", 60), ("b", 60)]


def test_another_rules_record_in_between_does_not_keep_a_rules_identical_runs_apart(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    pass_of(h, ("a", nothing("a", day(10, 0))), ("b", at("b", "ran", day(10, 2))), ("a", nothing("a", day(10, 5))))
    assert [(r["rule_id"], r["count"]) for r in h.records] == [("b", 1), ("a", 2)]


def test_a_different_outcome_of_the_same_rule_in_between_does_keep_them_apart(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    pass_of(h, ("a", nothing("a", day(10, 0))), ("a", at("a", "ran", day(10, 1))), ("a", nothing("a", day(10, 2))))
    assert [(r["rule_id"], r["outcome"], r["count"]) for r in h.records] == \
        [("a", "conditions_false", 1), ("a", "ran", 1), ("a", "conditions_false", 1)]
    g = RunHistory(str(tmp_path / "g.json"))  # the same across two passes
    pass_of(g, ("a", nothing("a", day(10, 0))))
    pass_of(g, ("a", at("a", "ran", day(10, 1))))
    pass_of(g, ("a", nothing("a", day(10, 2))))
    assert len(g.records) == 3


def test_a_merge_that_skips_over_other_rules_records_keeps_the_list_ordered_by_time_and_recent_newest_first(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    pass_of(h, ("a", nothing("a", day(10, 0))), ("b", at("b", "ran", day(10, 2))), ("c", at("c", "ran", day(10, 4))),
            ("a", nothing("a", day(10, 6))))
    assert [r["rule_id"] for r in h.records] == ["b", "c", "a"]
    stamps = [r["last_when"] for r in h.records]
    assert stamps == sorted(stamps) and h.records[-1]["first_when"].endswith("10:00:00+00:00")
    doc = build([entry("a"), entry("b"), entry("c")], h.records, facts=h.facts)
    assert [r["rule_id"] for r in doc["recent"]] == ["a", "c", "b"]
    assert [r["when"] for r in doc["recent"]] == sorted((r["when"] for r in doc["recent"]), reverse=True)


def test_a_merge_across_passes_moves_the_record_to_where_its_new_time_belongs(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    pass_of(h, ("a", nothing("a", day(10, 0))), ("b", at("b", "ran", day(10, 2))))
    pass_of(h, ("a", nothing("a", day(10, 3))))
    assert [(r["rule_id"], r["count"]) for r in h.records] == [("b", 1), ("a", 2)]
    assert h.dirty is True  # only a count moved: still saved at the next save, though not urgently
    h.urgent = False
    pass_of(h, ("a", nothing("a", day(10, 4))))
    assert h.urgent is False and h.records[-1]["count"] == 3  # a count alone is not an urgent save


def test_the_per_rule_limits_still_hold_when_rules_interleave(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    items = []
    for i in range(60):  # each firing reads a different value, so none merges
        items.append(("a", nothing("a", day(0, 0) + timedelta(minutes=20 * i), f"v{i}")))
        items.append(("b", nothing("b", day(0, 10) + timedelta(minutes=20 * i), f"w{i}")))
    pass_of(h, *items)
    for rule in ("a", "b"):
        mine = [r for r in h.records if r["rule_id"] == rule]
        assert len(mine) == run_history.MAX_NOTHING_PER_RULE
    stamps = [r["last_when"] for r in h.records]
    assert stamps == sorted(stamps)


def test_the_stored_records_are_never_merged_again_when_the_data_file_is_built():
    """Records are merged once, at ingest. Two did-nothing records with an acted one between them (since dropped, say)
    stay two rows: joining them would say nothing happened in between."""
    def rec(minute, outcome="conditions_false"):
        stamp = f"2026-12-07T10:{minute:02d}:00+00:00"
        return dict(v1_record("a", first=stamp, last=stamp, outcome=outcome), trigger="t")
    rows = build([entry("a")], [rec(0), rec(5)])["rules"][0]["runs"]
    assert [r["count"] for r in rows] == [1, 1]
    assert not hasattr(dashboard, "merge_adjacent")


# -- an odd trace --------------------------------------------------------------------------------------------------


def test_an_open_run_whose_trace_was_odd_still_says_something_honest_through_the_data_file(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    h.load(NOW)  # the plugin always loads first: that is what stamps the fallback record
    odd = at("r", "running", day(10, 0))
    odd.when = "not a time"  # compact_trace cannot read this: the fallback record is listed
    h.ingest_all([("r", "R", [odd], None)], aware_of)
    assert h.open_runs and "verdict" not in h.open_runs[0] and h.open_runs[0]["conditions"] == []
    h.save(NOW)
    g = RunHistory(str(tmp_path / "h.json"))
    assert g.load(NOW) == "" and [r["outcome"] for r in g.records] == ["interrupted"]
    row = build([entry("r")], g.records, facts=g.facts)["rules"][0]["runs"][0]
    assert row["outcome"] == "interrupted" and row["text"] == "cut short: Majordomo stopped during this run"
    assert row["verdict"] == ""  # no checks were ever seen for it: the words above are its whole statement
    assert row["checks"] == "" and row["conditions"] == []
    stopped = dict(g.records[0], outcome="conditions_false", conditions=[])
    said = build([entry("r")], [stopped])["rules"][0]["runs"][0]["verdict"]
    assert said == "Stopped at: the check that stopped it was not recorded"
