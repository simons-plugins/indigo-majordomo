"""The dashboard's data (dashboard.py), the run history (run_history.py) and the files it writes (dashboard_files.py)."""

import json
import os
import re
import shutil
import types
from datetime import datetime, timedelta, timezone

import pytest

import dashboard
import dashboard_files
import run_history
from agent_snapshot import Entry, FailedFile, Snapshot
from dashboard import build_dashboard, compact_trace, merge_adjacent
from dashboard_sample import SAMPLE_NOW, SPECS, build_sample
from engine_trace import Trace
from run_history import RunHistory
from spec_validation import validate_spec

NOW = datetime(2026, 12, 7, 17, 42, 0, tzinfo=timezone.utc)
SPEC = {"id": "r", "name": "R", "when": [{"time": "07:00"}], "then": [{"log": "hi"}, {"log": "again"}]}


def snapshot(entries=(), failed=(), first=True):
    return Snapshot(built_at="", started_at="", built_mono=0.0, plugin_version="x", folder="", folder_error="",
                    dropped_events=0, entries=tuple(entries), failed_files=tuple(failed), ignored_files=(),
                    problems=(), pending_files=(), first_scan_done=first)


def entry(rule_id, name=None, switch="on", enabled=True, spec=None, error=""):
    spec = dict(spec or SPEC, id=rule_id)
    return Entry(id=rule_id, name=name or rule_id, enabled=enabled, file=f"{rule_id}.json", spec_text=json.dumps(spec),
                 switch=switch, summary_line=f"summary of {rule_id}", error=error)


def trace(rule="r", outcome="ran", minute=0, steps=None, fired_by=None, conditions=None, detail=None):
    t = Trace(rule, datetime(2026, 12, 7, 12, minute), fired_by or {"when_index": 0, "kind": "time", "time": "07:00"},
              steps if steps is not None else SPEC["then"])
    t.outcome, t.conditions, t.detail = outcome, conditions, detail
    return t


def record(rule="r", outcome="ran", minute=0, **kw):
    return compact_trace(trace(rule, outcome, minute, **kw).to_dict(), rule.upper(), SPEC)


def build(entries=(), records=(), view=None, names=None, failed=(), problems=(), lost=None, running=True):
    view = view if view is not None else {e.id: {"switch": e.switch, "summary": "", "problem": ""} for e in entries}
    return build_dashboard(snapshot=snapshot(entries, failed), view=view, names=names or {}, records=list(records),
                           now=NOW, running=running, plugin_version="9.9", history_lost=lost, plugin_problems=problems)


def names_of(doc):
    return [r["name"] for r in doc["rules"]]


# -- ordering, counting ---------------------------------------------------------------------------------------------


def test_rules_are_ordered_problem_waiting_off_disabled_then_running_by_most_recent_run():
    entries = [entry("on_old", "On old"), entry("on_new", "On new"), entry("on_never", "On never"),
               entry("dis", "Disabled", enabled=False), entry("off", "Off", switch="off"),
               entry("wait", "Waiting", switch="waiting"), entry("bad", "Bad", switch="problem")]
    records = [record("on_new", minute=30), record("on_old", minute=10)]
    doc = build(entries, records)
    assert names_of(doc) == ["Bad", "Waiting", "Off", "Disabled", "On new", "On old", "On never"]
    assert [r["status"] for r in doc["rules"]] == ["problem", "waiting", "off", "disabled", "on", "on", "on"]


def test_a_failed_run_counts_as_the_most_recent_run_and_a_did_nothing_row_does_not():
    entries = [entry("a", "A"), entry("b", "B")]
    doc = build(entries, [record("a", minute=5), record("b", minute=20, outcome="conditions_false")])
    assert names_of(doc) == ["A", "B"]  # b only checked; a really ran
    doc = build(entries, [record("a", minute=5), record("b", minute=20, outcome="failed")])
    assert names_of(doc) == ["B", "A"] and doc["rules"][0]["last_run"]["result"] == "failed"


def test_the_banners_count_waiting_and_problem_rules_and_point_at_the_first_of_each():
    entries = [entry("w1", "W1", switch="waiting"), entry("w2", "W2", switch="waiting"),
               entry("p", "P", switch="problem"), entry("ok", "OK")]
    doc = build(entries)
    assert doc["attention"] == [
        {"kind": "waiting", "count": 2, "rule_id": "w1", "text": "2 waiting to be switched on"},
        {"kind": "problem", "count": 1, "rule_id": "p", "text": "1 problem"}]
    assert doc["headline"] == "4 rules · 1 on · 2 waiting · 1 problem"
    assert doc["counts"]["total"] == 4 and doc["counts"]["waiting"] == 2


def test_no_banner_when_nothing_needs_attention_and_an_empty_install_has_a_headline():
    assert build([entry("a")])["attention"] == []
    empty = build([])
    assert empty["headline"] == "No rules yet" and empty["rules"] == [] and empty["recent"] == []


def test_plugin_problems_are_a_banner_row_and_listed():
    doc = build([entry("a")], problems=[{"key": "k", "message": "it broke", "since": "t", "count": 4}])
    assert doc["attention"][-1] == {"kind": "plugin", "count": 1, "rule_id": "", "text": "1 plugin problem"}
    assert doc["plugin_problems"] == [{"key": "k", "message": "it broke", "since": "t"}]


def test_off_and_disabled_both_count_as_off_in_the_headline():
    doc = build([entry("a"), entry("b", switch="off"), entry("c", enabled=False)])
    assert doc["headline"] == "3 rules · 1 on · 2 off"


def test_the_stopped_flag_and_version_fields():
    doc = build([entry("a")], running=False)
    assert doc["running"] is False and doc["version"] == dashboard.DASHBOARD_VERSION and doc["plugin_version"] == "9.9"


# -- collapsing -----------------------------------------------------------------------------------------------------


def test_consecutive_runs_of_one_rule_with_one_outcome_are_one_row_with_a_count_and_a_range():
    records = [record("r", minute=m) for m in (0, 1, 2)]
    doc = build([entry("r")], records)
    assert len(doc["recent"]) == 1
    row = doc["recent"][0]
    assert row["count"] == 3 and row["text"] == "ran 3 times"
    assert row["first_when"] < row["when"] and row["steps"]  # the latest one's detail


def test_a_different_outcome_between_two_runs_keeps_them_apart():
    doc = build([entry("r")], [record("r", minute=0), record("r", "failed", minute=1), record("r", minute=2)])
    assert [r["kind"] for r in doc["recent"]] == ["ran", "failed", "ran"]


def test_a_run_of_another_rule_between_two_runs_keeps_them_apart_in_recent_but_not_in_the_rule_list():
    entries = [entry("r"), entry("s")]
    doc = build(entries, [record("r", minute=0), record("s", minute=1), record("r", minute=2)])
    assert [r["rule_id"] for r in doc["recent"]] == ["r", "s", "r"]
    rule_r = next(r for r in doc["rules"] if r["id"] == "r")
    assert len(rule_r["runs"]) == 1 and rule_r["runs"][0]["count"] == 2  # within the rule they are consecutive


def test_merge_adjacent_does_not_change_its_input_and_is_idempotent():
    records = [record("r", minute=0), record("r", minute=1)]
    before = json.dumps(records)
    once = merge_adjacent(records)
    assert json.dumps(records) == before and merge_adjacent(once) == once and once[0]["count"] == 2


# -- rows and their detail ------------------------------------------------------------------------------------------


def test_a_run_a_did_nothing_check_and_a_failure_read_differently_and_carry_their_detail():
    tree = {"kind": "all", "verdict": "false", "children": [
        {"kind": "device", "detail": "Lamp brightness is above 50", "verdict": "false"}]}
    failed_steps = [{"log": "a"}, {"log": "b"}]
    t_fail = trace("r", "failed", 3, steps=failed_steps)
    t_fail.steps[0]["status"], t_fail.steps[1]["status"], t_fail.steps[1]["error"] = "ok", "failed", "boom"
    t_ran = trace("r", "ran", 1)
    for rec in t_ran.steps:
        rec["status"] = "ok"
    records = [compact_trace(t.to_dict(), "R", SPEC) for t in (
        t_ran, trace("r", "conditions_false", 2, conditions=tree), t_fail)]
    rows = list(reversed(build([entry("r")], records)["recent"]))
    assert [r["text"] for r in rows] == ["ran · 2 steps", "checked, did nothing", "failed at step 2"]
    assert [r["kind"] for r in rows] == ["ran", "nothing", "failed"]
    assert rows[0]["steps"][0] == {"index": 0, "text": "write to the log", "status": "ok", "error": ""}
    assert rows[1]["conditions"] == [{"depth": 0, "text": "all of these", "verdict": "false", "reason": ""},
                                     {"depth": 1, "text": "Lamp brightness is above 50", "verdict": "false",
                                      "reason": ""}]
    assert rows[2]["steps"][1]["status"] == "failed" and rows[2]["steps"][1]["error"] == "boom"
    assert rows[0]["trigger"] == "At 07:00"


def test_an_unknown_verdict_stays_unknown_and_keeps_its_reason():
    tree = {"kind": "all", "verdict": "unknown", "children": [
        {"kind": "device", "detail": "Lamp is on", "verdict": "unknown", "reason": "cannot read: offline"},
        {"kind": "variable", "detail": "v is 1"}]}  # no verdict at all: also unknown, never false
    row = build([entry("r")], [record("r", "conditions_unknown", conditions=tree)])["recent"][0]
    assert row["text"] == "checked, could not decide" and row["kind"] == "attention"
    assert [(c["verdict"], c["reason"]) for c in row["conditions"][1:]] == [("unknown", "cannot read: offline"),
                                                                           ("unknown", "")]


def test_a_single_step_is_not_pluralised_and_every_outcome_has_words():
    one = compact_trace(trace("r", "ran", steps=[{"log": "x"}]).to_dict(), "R", SPEC)
    assert dashboard.outcome_text(one) == "ran · 1 step"
    for outcome in ("skipped_busy", "abandoned", "trigger_unknown", "missed", "engine_error", "tripped", "failed"):
        text = dashboard.outcome_text(dict(one, outcome=outcome))
        assert text and "_" not in text


def test_what_set_a_run_off_uses_the_specs_wording_and_falls_back_without_a_spec():
    fired = {"when_index": 0, "kind": "device", "device": 5, "state": "a", "new": "x"}
    spec = {"when": [{"device": {"id": 5, "name": "Lamp"}, "state": "a", "changes": True}], "then": [{"log": "x"}]}
    with_spec = compact_trace(trace(fired_by=fired).to_dict(), "R", spec)
    assert with_spec["trigger"] == "When Lamp a changes (now 'x')"
    assert compact_trace(trace(fired_by=fired).to_dict(), "R", None)["trigger"] == "A device changed (now 'x')"
    assert compact_trace(trace(fired_by={"kind": "every", "every": "5m"}).to_dict(), "R", None)["trigger"] == "Every 5m"


# -- caps -----------------------------------------------------------------------------------------------------------


def test_recent_is_capped_and_newest_first():
    records = [record("r" if i % 2 else "s", minute=i % 60) for i in range(dashboard.MAX_RECENT + 50)]
    doc = build([entry("r"), entry("s")], records)
    assert len(doc["recent"]) == dashboard.MAX_RECENT
    assert doc["recent"][0]["rule_id"] != doc["recent"][1]["rule_id"]


def test_a_rule_lists_at_most_five_runs():
    records = [record("r", "ran" if i % 2 else "failed", minute=i) for i in range(12)]
    rule = build([entry("r")], records)["rules"][0]
    assert len(rule["runs"]) == dashboard.MAX_RULE_RUNS == 5


def test_a_run_detail_is_bounded():
    wide = {"kind": "all", "verdict": "true", "children": [{"kind": "x", "detail": "d" * 5000, "verdict": "true"}
                                                           for _ in range(60)]}
    many = [{"log": "s"}] * 50
    rec = compact_trace(trace(steps=many, conditions=wide).to_dict(), "R", SPEC)
    assert len(rec["conditions"]) == dashboard.MAX_CONDITION_NODES + 1 and rec["conditions"][-1]["verdict"] == ""
    assert "more not shown" in rec["conditions"][-1]["text"] and len(rec["steps"]) == dashboard.MAX_STEPS
    assert rec["step_count"] == 50 and max(len(c["text"]) for c in rec["conditions"]) <= dashboard.MAX_TEXT


# -- rules whose spec is gone or failing ---------------------------------------------------------------------------


def test_a_rule_whose_file_is_gone_is_a_problem_row_with_its_name_and_a_note_not_an_empty_row():
    view = {"gone": {"switch": "problem", "summary": "", "problem": "Its file is missing"}}
    doc = build([], view=view, names={"gone": "Folder demo"})
    rule = doc["rules"][0]
    assert (rule["name"], rule["status"], rule["problem"]) == ("Folder demo", "problem", "Its file is missing")
    assert rule["spec"] == "" and rule["spec_note"] and doc["attention"][0]["rule_id"] == "gone"


def test_a_rule_whose_file_fails_to_load_carries_the_loader_message_as_its_note():
    failed = [FailedFile("bad.json", "t", (("when", "invalid", "the 'when' list is empty"),))]
    view = {"bad": {"switch": "problem", "summary": "", "problem": "the spec does not load"}}
    rule = build([], view=view, failed=failed, names={"bad": "Bad"})["rules"][0]
    assert rule["spec_note"] == "the 'when' list is empty"


def test_a_rule_whose_entry_could_not_be_read_is_a_problem_with_the_error():
    rule = build([entry("r", error="could not be read just now")], view={"r": {"switch": "on"}})["rules"][0]
    assert rule["status"] == "problem" and "could not be read" in rule["problem"]


def test_the_spec_is_shown_pretty_printed_as_loaded_and_the_description_is_in_parts():
    rule = build([entry("r")])["rules"][0]
    assert rule["spec"].startswith("{\n  ") and '"then"' in rule["spec"]
    assert rule["description"] == {"when": ["at 07:00"], "only_if": [], "steps": ["write to the log"] * 2}


def test_a_spec_that_will_not_describe_is_listed_without_a_description_not_dropped():
    odd = entry("r", spec={"when": "nonsense", "then": 3})
    rule = build([odd])["rules"][0]
    assert rule["description"] == {"when": [], "only_if": [], "steps": []} and rule["spec"]


def test_starting_and_history_lost_are_carried():
    doc = build_dashboard(snapshot=snapshot([], first=False), view={}, names={}, records=[], now=NOW, running=True,
                          plugin_version="x", history_lost={"since": "t", "message": "lost"})
    assert doc["starting"] is True and doc["history_lost"] == {"since": "t", "message": "lost"}


# -- the file's shape -----------------------------------------------------------------------------------------------


def test_every_key_is_an_ordinary_identifier_and_the_file_is_strict_json():
    ident = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                assert ident.match(key), key
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    doc = build_sample()
    walk(doc)
    json.dumps(doc, allow_nan=False)


def test_the_sample_specs_are_valid_specs_and_the_fixture_is_what_the_builder_makes():
    for spec in SPECS.values():
        assert validate_spec(spec) == []
    path = os.path.join(os.path.dirname(__file__), "fixtures", "dashboard-sample.json")
    with open(path, encoding="utf-8") as handle:
        assert json.load(handle) == json.loads(json.dumps(build_sample(SAMPLE_NOW)))


def test_the_sample_covers_every_status_and_every_kind_of_row():
    doc = build_sample()
    assert len(doc["rules"]) == 7 and {r["status"] for r in doc["rules"]} == set(dashboard.STATUSES)
    kinds = {r["kind"] for r in doc["recent"]}
    assert {"ran", "nothing", "failed", "attention"} <= kinds and 14 <= len(doc["recent"]) <= 18
    assert any(r["count"] > 1 for r in doc["recent"])
    assert any(c["verdict"] == "unknown" for r in doc["recent"] for c in r["conditions"])
    assert "Porch light" in json.dumps(doc)


# -- the run history ------------------------------------------------------------------------------------------------


def live(*traces):
    return list(traces)


def test_a_finished_trace_is_recorded_once_and_a_running_one_waits_for_its_outcome(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    running = trace("r", "running", 1)
    h.ingest("r", "R", live(running), json.dumps(SPEC))
    assert h.records == [] and not h.dirty
    running.outcome = "ran"
    h.ingest("r", "R", live(running), json.dumps(SPEC))
    h.ingest("r", "R", live(running), json.dumps(SPEC))  # the same trace again: not twice
    assert len(h.records) == 1 and h.records[0]["count"] == 1 and h.dirty


def test_identical_consecutive_runs_are_one_stored_record_so_a_busy_rule_cannot_flood_the_list(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    traces = [trace("r", "conditions_false", m) for m in range(5)]
    h.ingest("r", "R", traces, None)
    h.ingest("s", "S", [trace("s", "ran", 6)], None)
    h.ingest("r", "R", [trace("r", "conditions_false", 7)], None)
    assert [(r["rule_id"], r["count"]) for r in h.records] == [("r", 5), ("s", 1), ("r", 1)]


def test_the_stored_list_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(run_history, "MAX_STORED", 4)
    h = RunHistory(str(tmp_path / "h.json"))
    for i in range(10):
        h.ingest("r" if i % 2 else "s", "X", [trace("r" if i % 2 else "s", "ran", i)], None)
    assert len(h.records) == 4


def test_forget_drops_the_memory_of_traces_that_left_the_ring(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    t = trace("r", "ran")
    h.ingest("r", "R", [t], None)
    assert id(t) in h._seen
    h.forget_except(set(), set())
    assert h._seen == {} and h._specs == {}


def test_history_survives_a_restart(tmp_path):
    path = str(tmp_path / "h.json")
    h = RunHistory(path)
    h.ingest("r", "R", [trace("r", "ran", 1), trace("r", "failed", 2)], json.dumps(SPEC))
    h.save(NOW)
    again = RunHistory(path)
    assert again.load(NOW) == "" and again.records == h.records and again.lost is None


def test_a_missing_file_is_a_normal_first_run(tmp_path):
    h = RunHistory(str(tmp_path / "none.json"))
    assert h.load(NOW) == "" and h.records == [] and h.lost is None and not h.dirty


@pytest.mark.parametrize("content", [
    "{not json", "[]", '{"version": 1}', '{"version": 1, "records": [1]}', '{"version": 9, "records": []}',
    '{"version": 1, "records": [], "lost": 3}',
    json.dumps({"version": 1, "records": [{"rule_id": "r"}]}), ""])
def test_a_malformed_file_is_a_problem_kept_aside_with_an_empty_list_that_says_history_was_lost(tmp_path, content):
    path = tmp_path / "h.json"
    path.write_text(content)
    h = RunHistory(str(path))
    problem = h.load(NOW)
    assert problem and "could not be used" in problem and h.records == []
    assert (tmp_path / "h.json.bad").read_text() == content
    assert h.lost["since"] and "does not mean nothing happened" in h.lost["message"] and h.dirty


def test_a_second_bad_file_is_kept_beside_the_first_not_over_it(tmp_path):
    path = tmp_path / "h.json"
    path.write_text("one")
    RunHistory(str(path)).load(NOW)
    path.write_text("two")
    RunHistory(str(path)).load(NOW)
    assert (tmp_path / "h.json.bad").read_text() == "one" and (tmp_path / "h.json.bad.1").read_text() == "two"


def test_a_bad_file_that_cannot_be_kept_aside_is_never_overwritten(tmp_path, monkeypatch):
    path = tmp_path / "h.json"
    path.write_text("{broken")

    def boom(*a):
        raise OSError("disk full")

    monkeypatch.setattr(shutil, "copyfile", boom)
    h = RunHistory(str(path))
    assert "will not be overwritten" in h.load(NOW)
    h.ingest("r", "R", [trace("r", "ran")], None)
    with pytest.raises(OSError):
        h.save(NOW)
    assert path.read_text() == "{broken" and h.lost


def test_the_lost_notice_is_saved_shown_and_ends_after_a_week(tmp_path):
    path = tmp_path / "h.json"
    path.write_text("{bad")
    h = RunHistory(str(path))
    h.load(NOW)
    h.save(NOW)
    later = RunHistory(str(path))
    assert later.load(NOW + timedelta(days=1)) == "" and later.lost_notice(NOW + timedelta(days=1))
    assert RunHistory(str(path)).load(NOW + timedelta(days=8)) == ""
    ended = RunHistory(str(path))
    ended.load(NOW + timedelta(days=8))
    assert ended.lost is None and later.lost_notice(NOW + timedelta(days=8)) is None


def test_save_is_atomic_and_a_failed_write_leaves_the_old_file_and_stays_dirty(tmp_path, monkeypatch):
    path = tmp_path / "h.json"
    h = RunHistory(str(path))
    h.ingest("r", "R", [trace("r", "ran", 1)], None)
    h.save(NOW)
    good = path.read_text()
    h.ingest("r", "R", [trace("r", "failed", 2)], None)

    def boom(src, dst):
        raise OSError("no space")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        h.save(NOW)
    assert path.read_text() == good and h.dirty
    monkeypatch.undo()
    h.save(NOW)
    assert len(json.loads(path.read_text())["records"]) == 2 and not h.dirty


# -- the files ------------------------------------------------------------------------------------------------------


class Log:
    def __init__(self):
        self.lines = []

    def info(self, text):
        self.lines.append(text)


def bundle(tmp_path, html="<p>page</p>"):
    pages = tmp_path / "bundle.indigoPlugin" / "Contents" / "Resources" / "pages"
    pages.mkdir(parents=True)
    (pages / "majordomo.html").write_text(html)
    return str(tmp_path / "bundle.indigoPlugin")


def test_the_page_is_copied_when_missing_and_when_different_and_not_when_the_same(tmp_path, monkeypatch):
    log = Log()
    files = dashboard_files.DashboardFiles(str(tmp_path / "install"), bundle(tmp_path), log)
    files.sync_page(True)
    assert open(files.page_path).read() == "<p>page</p>" and len(log.lines) == 1
    assert "/static/pages/majordomo.html" in log.lines[0]
    files.sync_page(True)
    assert len(log.lines) == 1  # same: nothing written, nothing logged
    open(files.page_path, "w").write("old")
    files.sync_page(True)
    assert open(files.page_path).read() == "<p>page</p>" and len(log.lines) == 2

    def boom(*a):
        raise AssertionError("must not write an up-to-date page")

    monkeypatch.setattr(os, "replace", boom)
    files.sync_page(True)


def test_with_the_setting_off_the_page_is_not_copied_or_touched_and_that_is_said_once(tmp_path):
    log = Log()
    files = dashboard_files.DashboardFiles(str(tmp_path / "install"), bundle(tmp_path), log)
    files.sync_page(False)
    files.sync_page(False)
    assert not os.path.exists(files.page_path) and len(log.lines) == 1 and "no page is installed" in log.lines[0]
    os.makedirs(files.directory)
    open(files.page_path, "w").write("hand edited")
    again = dashboard_files.DashboardFiles(str(tmp_path / "install"), bundle(tmp_path / "b2"), log)
    again.sync_page(False)
    assert open(files.page_path).read() == "hand edited" and "left alone" in log.lines[-1]


@pytest.mark.parametrize("bundle_folder", [None, "missing"])
def test_a_missing_bundle_is_an_error_the_caller_reports(tmp_path, bundle_folder):
    folder = None if bundle_folder is None else str(tmp_path / bundle_folder)
    with pytest.raises(OSError):
        dashboard_files.DashboardFiles(str(tmp_path), folder, Log()).sync_page(True)


def test_an_empty_bundled_page_is_refused_not_installed(tmp_path):
    files = dashboard_files.DashboardFiles(str(tmp_path / "i"), bundle(tmp_path, ""), Log())
    with pytest.raises(OSError, match="empty"):
        files.sync_page(True)
    assert not os.path.exists(files.page_path)


def test_data_is_written_when_changed_not_when_unchanged_and_as_a_heartbeat(tmp_path):
    files = dashboard_files.DashboardFiles(str(tmp_path), None, Log())
    doc = {"a": 1, "written_at": "t1"}
    assert files.write_data(doc, 100.0) is True
    assert files.write_data(dict(doc, written_at="t2"), 110.0) is False  # only the time differs
    assert json.load(open(files.data_path))["written_at"] == "t1"
    assert files.write_data(dict(doc, a=2, written_at="t3"), 111.0) is True
    assert files.write_data(dict(doc, a=2, written_at="t4"), 111.0 + dashboard_files.HEARTBEAT) is True  # heartbeat
    assert json.load(open(files.data_path))["written_at"] == "t4"
    assert files.write_data(dict(doc, a=2), 1.0) is True  # the monotonic clock went backwards: write


def test_a_failed_data_write_raises_leaves_the_old_file_and_is_retried_next_time(tmp_path, monkeypatch):
    files = dashboard_files.DashboardFiles(str(tmp_path), None, Log())
    files.write_data({"a": 1}, 1.0)
    real = os.replace

    def boom(src, dst):
        raise OSError("read-only")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        files.write_data({"a": 2}, 2.0)
    assert json.load(open(files.data_path)) == {"a": 1}
    monkeypatch.setattr(os, "replace", real)
    assert files.write_data({"a": 2}, 2.5) is True and json.load(open(files.data_path)) == {"a": 2}


# -- the bundled page ----------------------------------------------------------------------------------------------

PAGE = os.path.join(os.path.dirname(__file__), "..", "Majordomo.indigoPlugin", "Contents", "Resources", "pages",
                    "majordomo.html")


def page_text():
    with open(PAGE, encoding="utf-8") as handle:
        return handle.read()


def test_the_page_exists_and_is_self_contained():
    html = page_text()
    assert "innerHTML" not in html and "outerHTML" not in html and "insertAdjacentHTML" not in html
    assert "eval(" not in html and "new Function" not in html and "document.write" not in html
    assert not re.search(r"https?://", html) and "//cdn" not in html
    assert not re.search(r"\bon[a-z]+\s*=\s*[\"']", html)  # no inline event handler attributes
    assert not re.search(r"<(link|img|iframe|object|embed)\b", html) and "@import" not in html and "url(" not in html
    assert not re.search(r"<script[^>]*\bsrc=", html)


def test_the_page_only_fetches_its_own_data_file_and_has_no_controls():
    html = page_text()
    assert len(re.findall(r"\bfetch\(", html)) == 1
    assert "/static/pages/majordomo-dashboard.json" in html
    for other in ("XMLHttpRequest", "sendBeacon", "WebSocket", "EventSource", 'method: "POST"', "<form", "<input"):
        assert other not in html


def test_the_page_carries_the_tags_apps_that_list_pages_read():
    html = page_text()
    assert '<meta name="indigo-page-name" content="Majordomo">' in html
    assert re.search(r'<meta name="indigo-page-icon" content="[a-z.]+">', html)
    assert re.search(r'<meta name="indigo-page-description" content="[^"]{10,}">', html)
    assert '<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=5.0">' in html
    assert "safe-area-inset-top" in html and "prefers-color-scheme: dark" in html
