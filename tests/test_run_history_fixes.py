"""Fixes after review: what makes two runs one row, three kinds of record per rule, every kept row published, unique row
ids, records of deleted rules, and the load path."""

import json
from datetime import datetime, timedelta, timezone

import pytest

import dashboard
import run_history
from dashboard import compact_trace
from engine_trace import Trace
from run_history import RunHistory
from test_dashboard import SPEC, build, entry
from test_automation_devices import world  # noqa: F401  (a fixture)
from test_plugin import clock  # noqa: F401  (a fixture)
from test_run_history_per_rule import (NOW, SUBJECT, aware_of, at, day, feed, leaf, stored, tree, v1_file, v1_record)

HOUSE = {"id": 7, "name": "House"}


def two_checks(mode, level, mode_verdict="false", level_verdict="true"):
    """Two checks: houseMode (the deciding one) and a level that keeps moving."""
    first = {"kind": "variable", "detail": "variable houseMode (7) equals 'home'", "subject": "variable houseMode (7)",
             "op": "equals", "target": "home", "observed": mode, "verdict": mode_verdict}
    second = {"kind": "device", "detail": "device Lamp (3) state level above 10", "subject": "Lamp (3) state level",
              "op": "above", "target": 10, "observed": level, "verdict": level_verdict}
    top = "false" if "false" in (mode_verdict, level_verdict) else "true"
    return {"kind": "all", "verdict": top, "children": [first, second]}


def device_fired(when, value, conditions, outcome="conditions_false", detail=None):
    t = Trace("r", when, {"when_index": 0, "kind": "device", "device": 5, "state": "s", "new": value,
                          "previous": value - 1}, SPEC["then"])
    t.outcome, t.conditions, t.detail = outcome, conditions, detail
    return t


# -- what makes two runs one row -------------------------------------------------------------------------------------


def test_a_device_triggered_rule_firing_every_second_for_a_minute_is_one_record_and_never_urgent_again(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    start = day(11, 0, 0)
    feed(h, device_fired(start, 0, two_checks("away", 0)))
    assert h.urgent is True
    h.urgent = False
    for i in range(1, 60):  # the trigger's value and the level read both change, the deciding check does not
        feed(h, device_fired(start + timedelta(seconds=i), i, two_checks("away", i)))
    assert h.urgent is False
    assert [r["count"] for r in h.records] == [60]
    record = h.records[0]
    assert "(now 59)" in record["trigger"] and record["conditions"][2]["reading"] == "59"  # the newest values
    assert record["verdict"] == "Stopped at: variable houseMode (7) was 'away', and it must be 'home'"


def test_when_a_verdict_flips_or_the_detail_differs_it_is_a_new_row(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    feed(h, device_fired(day(11, 0, 0), 0, two_checks("away", 0)),
         device_fired(day(11, 0, 1), 1, two_checks("away", 1, level_verdict="false")))
    assert [r["count"] for r in h.records] == [1, 1]
    g = RunHistory(str(tmp_path / "g.json"))
    feed(g, device_fired(day(11, 0, 0), 0, None, "engine_error", "boom one"),
         device_fired(day(11, 0, 1), 1, None, "engine_error", "boom two"),
         device_fired(day(11, 0, 2), 2, None, "engine_error", "boom two"))
    assert [(r["detail"], r["count"]) for r in g.records] == [("boom one", 1), ("boom two", 2)]


def test_the_trigger_key_is_which_when_item_fired_not_the_value_it_carried(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    other = device_fired(day(11, 0, 1), 1, two_checks("away", 1))
    other.fired_by = dict(other.fired_by, when_index=1)
    feed(h, device_fired(day(11, 0, 0), 0, two_checks("away", 0)), other)
    assert [r["count"] for r in h.records] == [1, 1]
    keys = {r["trigger_key"] for r in h.records}
    assert len(keys) == 2 and not any("now" in k for k in keys)


def test_the_stored_keys_are_computed_when_the_record_is_made():
    rec = compact_trace(device_fired(day(11, 0, 0), 5, two_checks("away", 5)).to_dict(), "R")
    assert isinstance(rec["trigger_key"], str) and isinstance(rec["shape"], str) and rec["shape"]
    same = compact_trace(device_fired(day(11, 0, 1), 6, two_checks("away", 6)).to_dict(), "R")
    assert same["shape"] == rec["shape"] and same["trigger_key"] == rec["trigger_key"]
    flipped = compact_trace(device_fired(day(11, 0, 1), 6, two_checks("home", 6, mode_verdict="true")).to_dict(), "R")
    assert flipped["shape"] != rec["shape"]


def test_a_gap_that_is_negative_or_a_time_that_cannot_be_read_never_merges():
    older = compact_trace(at("r", "ran", day(10, 0)).to_dict(), "R", None, "2026-12-07T10:10:00+00:00")
    older["last_when"] = "2026-12-07T10:10:00+00:00"
    newer = dict(older, first_when="2026-12-07T10:05:00+00:00", last_when="2026-12-07T10:05:00+00:00")
    assert dashboard.same_group(older, newer) is False
    assert dashboard.same_group(older, dict(newer, first_when="garbage")) is False
    assert dashboard.same_group(older, dict(newer, first_when="2026-12-07T10:11:00+00:00")) is True
    assert dashboard.same_group(older, dict(newer, first_when="2026-12-07T10:25:00+00:00")) is False  # exactly 15


def test_a_record_stored_without_the_new_keys_is_compared_on_what_it_does_have():
    a = v1_record(first="2026-12-07T08:00:00+00:00", last="2026-12-07T08:00:00+00:00")
    b = dict(a, first_when="2026-12-07T08:05:00+00:00", last_when="2026-12-07T08:05:00+00:00")
    assert dashboard.same_group(a, b) is True
    assert dashboard.same_group(a, dict(b, conditions=[{"depth": 0, "text": "x", "verdict": "true", "reason": ""}])) \
        is False
    new = compact_trace(at("r", "ran", day(8, 6)).to_dict(), "R", None, "2026-12-07T08:06:00+00:00")
    assert dashboard.same_group(b, new) is False  # an old record never merges into a new one on a guess


# -- three kinds of record per rule ----------------------------------------------------------------------------------


def firing(rule, outcome, n, **extra):
    stamp = (datetime(2026, 12, 7, 0, 0, tzinfo=timezone.utc) + timedelta(minutes=20 * n)).isoformat()
    rec = dict(v1_record(rule, first=stamp, last=stamp, outcome=outcome), trigger=f"t{n}")
    if outcome == "missed":
        rec["missed"] = {"kind": "unrecorded", "due": ""}
    rec.update(extra)
    return rec


def facts_of(dropped):
    return {"r": {"acted": None, "checked": None, "failed": None, "dropped": dropped, "since": "x"}}


def test_the_third_kind_has_its_own_named_limit_of_twenty():
    assert run_history.MAX_OTHER_PER_RULE == 20


def test_fifteen_missed_reports_cannot_evict_ten_real_runs_and_the_counts_say_so():
    records = [firing("r", "ran", n) for n in range(10)] + [firing("r", "missed", 10 + n) for n in range(15)]
    kept = run_history.limit_per_rule(records)
    assert [r["outcome"] for r in kept].count("ran") == 10
    rule = build([entry("r")], kept, facts=facts_of(0))["rules"][0]
    assert (rule["runs_total"], rule["runs_kept"], rule["runs_note"]) == (10, 10, "")  # missed are not firings


def test_a_real_run_that_is_no_longer_kept_always_gets_the_note_even_with_missed_records_present(monkeypatch):
    monkeypatch.setattr(run_history, "MAX_ACTED_PER_RULE", 5)
    records = [firing("r", "ran", n) for n in range(10)] + [firing("r", "missed", 10 + n) for n in range(15)]
    kept, dropped = run_history.split_by_limit(records)
    assert [r["outcome"] for r in kept].count("ran") == 5
    assert [r["outcome"] for r in dropped] == ["ran"] * 5  # the missed reports fit their own limit
    rule = build([entry("r")], kept, facts=facts_of(5))["rules"][0]  # the history counts the five runs, not the missed
    assert (rule["runs_total"], rule["runs_kept"]) == (10, 5)
    assert rule["runs_note"] == "5 earlier runs are no longer kept."


# -- every kept row is published --------------------------------------------------------------------------------------


def test_five_runs_then_twenty_did_nothing_rows_all_five_runs_are_still_published(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    feed(h, *[at("r", "ran", day(1, 0) + timedelta(hours=i), trigger_time=str(i)) for i in range(5)])
    feed(h, *[at("r", "conditions_false", day(10, 0) + timedelta(minutes=20 * i), conditions=tree(f"v{i}"))
              for i in range(20)])
    runs = build([entry("r")], h.records, facts=h.facts)["rules"][0]["runs"]
    assert [r["kind"] for r in runs].count("ran") == 5 and [r["kind"] for r in runs].count("nothing") == 20
    stamps = [r["when"] for r in runs]
    assert stamps == sorted(stamps, reverse=True)


# -- row ids ------------------------------------------------------------------------------------------------------------


def test_two_rows_of_one_rule_in_the_same_second_get_different_stable_ids(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    same_second = day(11, 0, 5)
    first = at("r", "conditions_false", same_second, trigger_time="a", conditions=tree("Run"))
    second = at("r", "conditions_false", same_second, trigger_time="b", conditions=tree("Run"))
    feed(h, first, second)
    assert len(h.records) == 2
    doc = build([entry("r")], h.records, facts=h.facts)
    ids = [r["id"] for r in doc["rules"][0]["runs"]]
    assert len(set(ids)) == 2 and ids[1].endswith("|2") is False and any(i.endswith("|2") for i in ids)
    assert [r["id"] for r in doc["recent"]] == ids
    again = build([entry("r")], h.records, facts=h.facts)
    assert [r["id"] for r in again["rules"][0]["runs"]] == ids  # stable across rebuilds


# -- records of deleted rules ------------------------------------------------------------------------------------------


def test_pruning_the_facts_of_a_deleted_rule_drops_its_records_too_and_keeps_the_others(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    h.observe(["keep", "gone"], NOW)
    feed(h, at("keep", "ran", day(1, 0)), rule="keep")
    feed(h, at("gone", "ran", day(1, 5)), rule="gone")
    h.prune_facts({"keep"})
    assert [r["rule_id"] for r in h.records] == ["keep"] and list(h.facts) == ["keep"] and h.dirty


def test_a_rule_switched_off_or_failing_to_load_keeps_its_records_until_it_has_no_file_and_no_device(
        indigo, tmp_path, clock):
    from test_dashboard_plugin import PLUGIN_ID, advance, device_rule, fire, started
    p = started(indigo, tmp_path, clock, files={"r": device_rule("r")})
    fire(p, clock)
    advance(p, clock, 2)
    assert [r["rule_id"] for r in p._history.records] == ["r"]
    os.remove(tmp_path / "Preferences" / "Plugins" / PLUGIN_ID / "automations" / "r.json")
    advance(p, clock, 5, 4)  # the file is gone, the rule's device is not
    assert [r["rule_id"] for r in p._history.records] == ["r"]
    p.menuRemoveGoneDevices()
    advance(p, clock, 5, 3)
    assert p._history.records == [] and "r" not in p._history.facts


import os  # noqa: E402  (used above)


# -- the load path ------------------------------------------------------------------------------------------------------


def nothing_record(minute, rule="r"):
    stamp = f"2026-12-07T{minute // 60:02d}:{minute % 60:02d}:00+00:00"
    rec = compact_trace(at(rule, "conditions_false", day(0, 0)).to_dict(), rule.upper(), None, stamp)
    rec.update(trigger=f"t{minute}", first_when=stamp, last_when=stamp)
    return rec


def test_a_version_two_file_over_the_limit_is_trimmed_on_load_marked_for_saving_and_saved_trimmed(tmp_path):
    path = tmp_path / "h.json"
    records = [nothing_record(20 * i) for i in range(25)]
    path.write_text(json.dumps({"version": 2, "began": "2026-12-01T00:00:00+00:00", "lost": None, "records": records,
                                "rules": {}, "open_runs": []}))
    h = RunHistory(str(path))
    assert h.load(NOW) == "" and len(h.records) == 20
    assert h.dirty is True and h.urgent is True
    h.save(NOW)
    assert len(json.loads(path.read_text())["records"]) == 20
    assert h.records[0]["trigger"] == "t100"  # the oldest five were the ones dropped


def test_open_runs_left_by_a_stopped_plugin_become_records_within_the_per_rule_limit(tmp_path):
    path = tmp_path / "h.json"
    opens = []
    for i in range(25):
        stamp = f"2026-12-07T{(20 * i) // 60:02d}:{(20 * i) % 60:02d}:00+00:00"
        rec = compact_trace(at("r", "running", day(0, 0)).to_dict(), "R", None, stamp)
        rec.update(trigger=f"t{i}", outcome="interrupted", was="running", detail="")
        opens.append(rec)
    path.write_text(json.dumps({"version": 2, "began": "2026-12-01T00:00:00+00:00", "lost": None, "records": [],
                                "rules": {}, "open_runs": opens}))
    h = RunHistory(str(path))
    assert h.load(NOW) == ""
    assert len(h.records) == run_history.MAX_ACTED_PER_RULE == 20 and h.dirty and h.urgent
    assert [r["outcome"] for r in h.records] == ["interrupted"] * 20 and h.records[-1]["trigger"] == "t24"


# -- the checks flag follows what the trace recorded -----------------------------------------------------------------


def test_a_skipped_busy_run_whose_checks_passed_is_marked_passed_and_a_run_with_no_checks_is_not(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    feed(h, device_fired(day(11, 0, 0), 0, two_checks("home", 0, mode_verdict="true"), outcome="skipped_busy"))
    bare = device_fired(day(12, 0, 0), 0, None, outcome="skipped_busy")
    feed(h, bare)
    rows = build([entry("r")], h.records, facts=h.facts)["rules"][0]["runs"]
    passed, none = rows[1], rows[0]
    assert passed["checks"] == "passed" and passed["verdict"].startswith("Passed:")
    assert none["checks"] == "" and none["verdict"] == ""


def test_checks_follow_the_recorded_verdicts_for_every_outcome_that_has_a_tree(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    feed(h, device_fired(day(11, 0, 0), 0, two_checks("away", 0), outcome="trigger_unknown"),
         device_fired(day(12, 0, 0), 0, two_checks("home", 0, "unknown", "true") | {"verdict": "unknown"},
                      outcome="conditions_unknown"))
    rows = build([entry("r")], h.records, facts=h.facts)["rules"][0]["runs"]
    assert [r["checks"] for r in rows] == ["unknown", "stopped"]
