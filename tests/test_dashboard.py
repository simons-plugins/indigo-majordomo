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


def entry(rule_id, name=None, switch="on", spec=None, error=""):
    spec = dict(spec or SPEC, id=rule_id)
    return Entry(id=rule_id, name=name or rule_id, file=f"{rule_id}.json", spec_text=json.dumps(spec),
                 switch=switch, summary_line=f"summary of {rule_id}", error=error)


def trace(rule="r", outcome="ran", minute=0, steps=None, fired_by=None, conditions=None, detail=None):
    t = Trace(rule, datetime(2026, 12, 7, 12, minute), fired_by or {"when_index": 0, "kind": "time", "time": "07:00"},
              steps if steps is not None else SPEC["then"])
    t.outcome, t.conditions, t.detail = outcome, conditions, detail
    return t


def record(rule="r", outcome="ran", minute=0, **kw):
    return compact_trace(trace(rule, outcome, minute, **kw).to_dict(), rule.upper(), SPEC)


def build(entries=(), records=(), view=None, names=None, failed=(), problems=(), lost=None, running=True, facts=None,
          began=""):
    view = view if view is not None else {e.id: {"switch": e.switch, "summary": "", "problem": ""} for e in entries}
    return build_dashboard(snapshot=snapshot(entries, failed), view=view, names=names or {}, records=list(records),
                           now=NOW, running=running, plugin_version="9.9", history_lost=lost, plugin_problems=problems,
                           facts=facts, history_began=began)


def names_of(doc):
    return [r["name"] for r in doc["rules"]]


# -- ordering, counting ---------------------------------------------------------------------------------------------


def test_rules_are_ordered_problem_waiting_off_then_running_by_most_recent_run():
    entries = [entry("on_old", "On old"), entry("on_new", "On new"), entry("on_never", "On never"),
               entry("off", "Off", switch="off"),
               entry("wait", "Waiting", switch="waiting"), entry("bad", "Bad", switch="problem")]
    records = [record("on_new", minute=30), record("on_old", minute=10)]
    doc = build(entries, records)
    assert names_of(doc) == ["Bad", "Waiting", "Off", "On new", "On old", "On never"]
    assert [r["status"] for r in doc["rules"]] == ["problem", "waiting", "off", "on", "on", "on"]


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


def test_off_counts_as_off_in_the_headline_and_there_is_no_disabled_status():
    doc = build([entry("a"), entry("b", switch="off"), entry("c", switch="off")])
    assert doc["headline"] == "3 rules · 1 on · 2 off"
    assert "disabled" not in doc["counts"] and "disabled" not in dashboard.STATUSES


def test_a_rule_running_without_a_device_is_on_and_counts_as_on():
    doc = build([entry("a", switch="on_no_device"), entry("b", switch="off")])
    assert [r["status"] for r in doc["rules"]] == ["off", "on"] and doc["counts"]["on"] == 1
    assert doc["headline"] == "2 rules · 1 on · 1 off"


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
    assert h.records == []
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


# -- review round: per-rule facts outside the cap --------------------------------------------------------------------


def aware_for(when):
    """A naive time as text with a UTC offset (the tests' clock is UTC)."""
    return when.replace(tzinfo=timezone.utc).isoformat(timespec="seconds")


def test_a_rules_last_run_does_not_depend_on_the_capped_list(tmp_path, monkeypatch):
    monkeypatch.setattr(run_history, "MAX_STORED", 4)
    h = RunHistory(str(tmp_path / "h.json"))
    h.observe(["a", "b", "c"], NOW)
    h.ingest_all([("a", "A", [trace("a", "ran", 0)], None)], aware_for)
    for minute in range(1, 40):  # two other rules alternate, pushing a's run out of the 4 records kept
        rule = "b" if minute % 2 else "c"
        h.ingest_all([(rule, rule.upper(), [trace(rule, "conditions_false", minute)], None)], aware_for)
    assert all(r["rule_id"] != "a" for r in h.records)
    doc = build([entry("a"), entry("b"), entry("c")], h.records, facts=h.facts)
    rule = next(r for r in doc["rules"] if r["id"] == "a")
    assert rule["last_run"] == {"when": "2026-12-07T12:00:00+00:00", "result": "ok"}
    assert rule["runs_total"] == 1 and rule["runs_kept"] == 0 and "no longer kept" in rule["runs_note"]


def test_a_rule_that_was_only_checked_says_so_and_one_never_seen_say_since_when():
    entries = [entry("c", "Checked"), entry("n", "Never")]
    entries[1] = entry("n", "Never")
    doc = build(entries, [record("c", "conditions_false", 5)], facts=None, began="2026-12-01T00:00:00+00:00")
    checked = next(r for r in doc["rules"] if r["id"] == "c")
    never = next(r for r in doc["rules"] if r["id"] == "n")
    assert checked["last_run"] is None and checked["last_check"] == {"when": "2026-12-07T12:05:00+00:00"}
    assert never["last_run"] is None and never["last_check"] is None
    assert never["tracked_since"] == "2026-12-01T00:00:00+00:00"
    assert never["runs_note"] == ""


def test_the_last_failure_is_kept_apart_from_the_last_run(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    h.ingest_all([("r", "R", [trace("r", "failed", 1), trace("r", "ran", 2)], None)], aware_for)
    rule = build([entry("r")], h.records, facts=h.facts)["rules"][0]
    assert rule["last_run"]["result"] == "ok" and rule["last_failure"]["outcome"] == "failed"


def test_facts_survive_a_restart_and_are_dropped_for_rules_that_no_longer_exist(tmp_path):
    path = str(tmp_path / "h.json")
    h = RunHistory(path)
    h.load(NOW)  # a first run: the history begins now
    h.observe(["keep", "gone"], NOW)
    h.ingest_all([("keep", "K", [trace("keep", "ran", 1)], None), ("gone", "G", [trace("gone", "ran", 2)], None)],
                 aware_for)
    h.prune_facts({"keep"})
    h.save(NOW)
    again = RunHistory(path)
    assert again.load(NOW) == "" and set(again.facts) == {"keep"} and again.facts["keep"]["acted"]["outcome"] == "ran"
    assert again.facts["keep"]["since"] == h.facts["keep"]["since"] and again.began == h.began


def test_a_run_that_raised_the_count_of_a_merged_record_still_counts_in_the_total(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    h.ingest_all([("r", "R", [trace("r", "conditions_false", m) for m in range(5)], None)], aware_for)
    assert h.facts["r"]["total"] == 5 and h.records[0]["count"] == 5


# -- review round: a file that cannot be parsed never raises ---------------------------------------------------------


def good_file(**changes):
    data = {"version": 1, "saved_at": "t", "lost": None, "records": [], "rules": {}, "began": "2026-12-07T10:00:00+00:00"}
    data.update(changes)
    return json.dumps(data)


@pytest.mark.parametrize("content", [
    good_file(lost={"since": "garbage", "message": "m"}),
    good_file(lost={"since": "2026-12-07T10:00:00", "message": "m"}),  # naive: cannot be compared
    good_file(began="garbage"),
    good_file(rules=[1]),
    good_file(rules={"r": {"acted": {"when": "garbage", "outcome": "ran"}, "checked": None, "failed": None,
                           "total": 1, "since": "2026-12-07T10:00:00+00:00"}}),
    good_file(rules={"r": {"acted": None, "checked": None, "failed": None, "total": -1, "since": "x"}}),
])
def test_unparseable_times_and_facts_are_lost_history_not_an_exception(tmp_path, content):
    path = tmp_path / "h.json"
    path.write_text(content)
    h = RunHistory(str(path))
    problem = h.load(NOW)
    assert "could not be used" in problem and h.records == [] and h.lost and (tmp_path / "h.json.bad").exists()


def test_a_record_with_an_unparseable_time_is_lost_history(tmp_path):
    bad = dict(record("r"), last_when="garbage")
    path = tmp_path / "h.json"
    path.write_text(good_file(records=[bad]))
    assert "could not be used" in RunHistory(str(path)).load(NOW)


# -- review round: the order of one pass ---------------------------------------------------------------------------


def test_one_pass_across_rules_is_recorded_in_time_order_and_merges_only_what_is_adjacent(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    batch = [("a", "A", [trace("a", "ran", 0), trace("a", "ran", 2)], None), ("b", "B", [trace("b", "ran", 1)], None)]
    h.ingest_all(batch, aware_for)
    assert [(r["rule_id"], r["count"]) for r in h.records] == [("a", 1), ("b", 1), ("a", 1)]
    doc = build([entry("a"), entry("b")], h.records)
    assert [r["rule_id"] for r in doc["recent"]] == ["a", "b", "a"]  # newest first: a at 12:02


# -- review round: privacy -------------------------------------------------------------------------------------------

SECRET_SPEC = {"id": "s", "name": "S", "when": [{"time": "07:00"}], "then": [
    {"plugin_action": {"plugin_id": "com.example.notify", "action_id": "send", "device": {"id": 5, "name": "Hub"},
                       "props": {"webhook": "https://hooks.example.invalid/SECRET1", "nested": {"token": "SECRET2"},
                                 "list": ["SECRET3"], "n": 42}}}]}


def test_plugin_action_settings_are_hidden_everywhere_in_the_file_but_their_names_stay():
    e = entry("s", spec=SECRET_SPEC)
    steps = [{"plugin_action": SECRET_SPEC["then"][0]["plugin_action"]}]
    t = trace("s", "failed", 1, steps=steps)
    t.steps[0]["status"], t.steps[0]["error"] = "failed", "it did not answer"
    doc = build([e], [compact_trace(t.to_dict(), "S", SECRET_SPEC)])
    text = json.dumps(doc)
    for secret in ("SECRET1", "SECRET2", "SECRET3", "42,"):
        assert secret not in text
    rule = doc["rules"][0]
    for key in ("webhook", "nested", "token", "list", '"n"'):
        assert key in rule["spec"]
    assert "hidden" in rule["spec_note"] and "get" in rule["spec_note"]
    shown = json.loads(rule["spec"])["then"][0]["plugin_action"]["props"]
    assert shown == {"webhook": "…", "nested": {"token": "…"}, "list": ["…"], "n": "…"}


def test_a_spec_with_no_action_settings_has_no_hidden_note_and_a_spec_that_will_not_parse_is_not_shown_raw():
    assert build([entry("r")])["rules"][0]["spec_note"] == ""
    broken = Entry(id="r", name="R", file="r.json", spec_text='{"props": {"k": "SECRET"', switch="on")
    rule = build([broken])["rules"][0]
    assert rule["spec"] == "" and "SECRET" not in json.dumps(rule) and rule["spec_note"]


def test_a_spec_that_will_not_describe_says_so():
    odd = entry("r", spec={"when": "nonsense", "then": 3})
    rule = build([odd])["rules"][0]
    assert rule["description"] == {"when": [], "only_if": [], "steps": []}
    assert "could not be described" in rule["description_note"] and rule["spec"]
    assert build([entry("r")])["rules"][0]["description_note"] == ""


# -- review round: files ---------------------------------------------------------------------------------------------


def test_a_failed_data_write_leaves_no_temp_file_in_the_served_folder(tmp_path, monkeypatch):
    files = dashboard_files.DashboardFiles(str(tmp_path), None, Log())

    def boom(src, dst):
        raise OSError("denied")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        files.write_data({"a": 1}, 1.0)
    assert os.listdir(files.directory) == []


def test_a_failed_page_copy_leaves_no_temp_file_in_the_served_folder(tmp_path, monkeypatch):
    files = dashboard_files.DashboardFiles(str(tmp_path / "i"), bundle(tmp_path), Log())

    def boom(src, dst):
        raise OSError("denied")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        files.sync_page(True)
    assert os.listdir(files.directory) == []


def test_a_change_that_only_moves_counts_waits_for_the_heartbeat_but_a_new_row_does_not(tmp_path):
    files = dashboard_files.DashboardFiles(str(tmp_path), None, Log())
    row = {"id": "r|t|ran", "count": 1}
    doc = {"recent": [row], "rules": [], "running": True}
    assert files.write_data(doc, 100.0, stable=dashboard.skeleton(doc)) is True
    busier = {"recent": [dict(row, count=9)], "rules": [], "running": True}
    assert files.write_data(busier, 102.0, stable=dashboard.skeleton(busier)) is False
    assert files.write_data(busier, 100.0 + dashboard_files.HEARTBEAT, stable=dashboard.skeleton(busier)) is True
    assert json.load(open(files.data_path))["recent"][0]["count"] == 9
    newer = {"recent": [{"id": "r|t2|failed", "count": 1}, row], "rules": [], "running": True}
    assert files.write_data(newer, 140.0, stable=dashboard.skeleton(newer)) is True


# -- review round: the page --------------------------------------------------------------------------------------


def test_the_page_polls_with_one_timer_and_not_while_hidden():
    html = page_text()
    assert "pollTimer" in html and "clearTimeout(pollTimer)" in html
    assert not re.search(r"setTimeout\(poll", html)  # every schedule goes through the one timer
    handler = html[html.index('addEventListener("visibilitychange"'):]
    handler = handler[:handler.index("});")]
    assert "load()" not in handler and "schedule" in handler


def test_the_page_words_old_data_as_not_updated_and_a_clean_stop_as_stopped():
    html = page_text()
    assert "Majordomo has not updated this page since" in html and "the Indigo event log will say" in html
    assert "Majordomo is not running; this is how things stood at" in html


def test_the_page_keeps_focus_and_open_spec_scroll_and_skips_an_unchanged_render():
    html = page_text()
    assert "aria-live" in html and "aria-controls" in html
    assert "document.activeElement" in html and "scrollTop" in html and "signature" in html


# -- review round: two tabs ----------------------------------------------------------------------------------------


def test_recently_and_rules_are_two_tabs_with_the_right_roles_and_a_hash_to_remember_the_choice():
    html = page_text()
    assert 'role="tablist"' in html and html.count('role="tab"') == 2 and html.count('role="tabpanel"') == 2
    assert "aria-selected" in html and re.search(r'role="tab"[^>]*aria-controls="panel-recently"', html)
    assert re.search(r'role="tab"[^>]*aria-controls="panel-rules"', html)
    assert "aria-labelledby" in html and "ArrowRight" in html and "ArrowLeft" in html
    assert 'location.hash' in html and '"recently"' in html and '"rules"' in html and "hashchange" in html
    assert "localStorage" not in html and "sessionStorage" not in html and "document.cookie" not in html


def test_the_tab_bar_is_sticky_and_both_panels_show_side_by_side_on_a_wide_screen():
    html = page_text()
    assert "position: sticky" in html and "safe-area-inset-top" in html
    assert "min-width: 900px" in html and "grid-template-columns: 1fr 1fr" in html
    wide = html[html.index("@media (min-width: 900px)"):]
    assert ".tabbar { display: none; }" in wide


def test_the_banner_switches_to_the_rules_tab_and_highlights_the_rule():
    html = page_text()
    assert "function goToRule" in html and 'setTab("rules"' in html and "flash" in html


# -- a "missed" outcome is judged from the persisted history ---------------------------------------------------------

DUE = datetime(2026, 12, 7, 12, 0, 30)  # a time trigger due at 12:00:30
LOADED = datetime(2026, 12, 7, 12, 14, 0)  # the engine loaded 13.5 minutes later


def fired(rule="r", when=DUE, outcome="ran"):
    t = Trace(rule, when, {"when_index": 0, "kind": "time", "time": "12:00", "occurrence": DUE.isoformat()}, SPEC["then"])
    t.outcome = outcome
    return t


def missed(rule="r", due=DUE, loaded=LOADED):
    fired_by = {"when_index": 0, "kind": "time", "time": "12:00"}
    if due is not None:
        fired_by["occurrence"] = due.isoformat()
    t = Trace(rule, loaded, fired_by, SPEC["then"])
    t.outcome = "missed"
    t.detail = f"due {due}, before the engine loaded at {loaded}; it may already have run, so it was not fired"
    return t


def at_utc(*args):
    return datetime(*args, tzinfo=timezone.utc)


def session(path, now, batch=None, save=True):
    """One run of the plugin: load the history, note the rule, ingest what the engine reports, save."""
    h = RunHistory(str(path))
    problem = h.load(now)
    h.observe(["r"], now)
    if batch:
        h.ingest_all(batch, aware_for)
    if save:
        h.save(now)
    return h, problem


def rows_of(h):
    return build([entry("r")], h.records, facts=h.facts, began=h.began)["recent"]


def test_a_rule_that_ran_at_the_due_time_gets_no_missed_row_after_a_restart(tmp_path):
    path = tmp_path / "h.json"
    session(path, at_utc(2026, 12, 7, 11, 0), [("r", "R", [fired()], None)])  # ran at 12:00:30 ... saved
    h, _ = session(path, at_utc(2026, 12, 7, 12, 14), [("r", "R", [missed()], None)])
    assert [r["outcome"] for r in h.records] == ["ran"] and h.facts["r"]["total"] == 1  # nothing added, nothing counted


@pytest.mark.parametrize("outcome", ["ran", "failed", "conditions_false", "conditions_unknown", "skipped_busy",
                                     "tripped", "abandoned", "engine_error"])
def test_any_outcome_that_means_the_trigger_was_handled_counts(tmp_path, outcome):
    path = tmp_path / "h.json"
    session(path, at_utc(2026, 12, 7, 11, 0), [("r", "R", [fired(outcome=outcome)], None)])
    h, _ = session(path, at_utc(2026, 12, 7, 12, 14), [("r", "R", [missed()], None)])
    assert [r["outcome"] for r in h.records] == [outcome]


def test_a_trigger_that_could_not_be_read_does_not_count_as_handled(tmp_path):
    path = tmp_path / "h.json"
    session(path, at_utc(2026, 12, 7, 11, 0), [("r", "R", [fired(outcome="trigger_unknown")], None)])
    h, _ = session(path, at_utc(2026, 12, 7, 12, 14), [("r", "R", [missed()], None)])
    assert [r["outcome"] for r in h.records] == ["trigger_unknown", "missed"]


def test_history_that_covers_the_due_time_with_no_record_says_it_was_stopped(tmp_path):
    path = tmp_path / "h.json"
    session(path, at_utc(2026, 12, 7, 11, 0))  # the plugin ran from 11:00 and stopped before 12:00:30
    h, _ = session(path, at_utc(2026, 12, 7, 12, 14), [("r", "R", [missed()], None)])
    row = rows_of(h)[0]
    assert row["text"] == "due 12:00 while Majordomo was stopped or stalled; no run is recorded" and row["kind"] == "attention"
    assert row["outcome"] == "missed" and h.facts["r"]["total"] == 0


def test_history_that_began_after_the_due_time_says_it_may_have_run(tmp_path):
    h, _ = session(tmp_path / "h.json", at_utc(2026, 12, 7, 12, 14), [("r", "R", [missed()], None)])  # first ever start
    row = rows_of(h)[0]
    assert row["text"] == "due 12:00, before run history began; it may have run" and row["kind"] == "nothing"
    assert "stopped" not in row["text"] and "not running" not in row["text"]


def test_lost_history_never_claims_the_plugin_was_stopped(tmp_path):
    path = tmp_path / "h.json"
    path.write_text("{garbage")
    h, problem = session(path, at_utc(2026, 12, 7, 12, 14), [("r", "R", [missed()], None)], save=False)
    assert "could not be used" in problem and h.lost
    assert rows_of(h)[0]["text"] == "due 12:00, before run history began; it may have run"


def test_a_rule_first_seen_after_the_due_time_may_have_run_whatever_the_history_covers(tmp_path):
    path = tmp_path / "h.json"
    session(path, at_utc(2026, 12, 7, 11, 0))  # the history is old, but "r" was not in it
    h = RunHistory(str(path))
    h.load(at_utc(2026, 12, 7, 12, 14))
    h.facts.pop("r")  # as if the rule's facts had been dropped and it came back
    h.observe(["r"], at_utc(2026, 12, 7, 12, 14))
    h.ingest_all([("r", "R", [missed()], None)], aware_for)
    assert rows_of(h)[0]["text"] == "due 12:00, before this rule was loaded or changed; not run"


def test_a_missed_trace_without_a_due_time_is_worded_without_one(tmp_path):
    h, _ = session(tmp_path / "h.json", at_utc(2026, 12, 7, 12, 14), [("r", "R", [missed(due=None)], None)])
    assert rows_of(h)[0]["text"] == "due earlier, before run history began; it may have run"


def test_with_two_time_triggers_only_the_missed_one_is_judged_missed(tmp_path):
    path = tmp_path / "h.json"
    evening = datetime(2026, 12, 7, 18, 0, 30)
    session(path, at_utc(2026, 12, 7, 11, 0), [("r", "R", [fired()], None)])  # the 12:00 trigger ran
    h, _ = session(path, at_utc(2026, 12, 7, 18, 14), [("r", "R", [missed(due=evening, loaded=evening.replace(minute=14))],
                                                         None)])
    assert [r["outcome"] for r in h.records] == ["ran", "missed"]
    assert rows_of(h)[0]["text"] == "due 18:00 while Majordomo was stopped or stalled; no run is recorded"


def test_several_missed_due_times_at_one_load_are_separate_rows_with_distinct_ids(tmp_path):
    path = tmp_path / "h.json"
    session(path, at_utc(2026, 12, 7, 11, 0))
    later = datetime(2026, 12, 7, 12, 5, 0)
    h, _ = session(path, at_utc(2026, 12, 7, 12, 14), [("r", "R", [missed(), missed(due=later)], None)])
    rows = rows_of(h)
    assert len(rows) == 2 and len({r["id"] for r in rows}) == 2
    assert {r["text"] for r in rows} == {"due 12:00 while Majordomo was stopped or stalled; no run is recorded",
                                         "due 12:05 while Majordomo was stopped or stalled; no run is recorded"}


def test_a_missed_row_does_not_count_as_a_run_or_a_check_and_the_last_line_is_unchanged(tmp_path):
    h, _ = session(tmp_path / "h.json", at_utc(2026, 12, 7, 12, 14), [("r", "R", [missed()], None)])
    rule = build([entry("r")], h.records, facts=h.facts, began=h.began)["rules"][0]
    assert rule["last_run"] is None and rule["last_check"] is None and rule["last_failure"] is None
    assert h.facts["r"]["acted"] is None and h.facts["r"]["checked"] is None


def test_the_wording_is_decided_once_and_stored_with_the_record(tmp_path):
    path = tmp_path / "h.json"
    session(path, at_utc(2026, 12, 7, 11, 0))
    h, _ = session(path, at_utc(2026, 12, 7, 12, 14), [("r", "R", [missed()], None)])
    first = rows_of(h)[0]["text"]
    later = RunHistory(str(path))
    assert later.load(at_utc(2027, 1, 1, 0, 0)) == ""
    later.began = "2027-01-01T00:00:00+00:00"  # even a history that now says it began later does not reword the row
    assert rows_of(later)[0]["text"] == first and later.records[0]["missed"] == {"kind": "stopped",
                                                                                 "due": "2026-12-07T12:00:30+00:00"}


def test_missed_records_of_one_rule_are_never_merged(tmp_path):
    h, _ = session(tmp_path / "h.json", at_utc(2026, 12, 7, 12, 14),
                   [("r", "R", [missed(), missed(loaded=LOADED + timedelta(seconds=1))], None)])
    assert len(h.records) == 2 and all(r["count"] == 1 for r in h.records)


def test_a_stored_missed_record_with_a_malformed_decision_is_lost_history(tmp_path):
    h, _ = session(tmp_path / "h.json", at_utc(2026, 12, 7, 12, 14), [("r", "R", [missed()], None)])
    bad = dict(h.records[0], missed={"kind": 3})
    path = tmp_path / "bad.json"
    path.write_text(good_file(records=[bad]))
    assert "could not be used" in RunHistory(str(path)).load(NOW)


def test_a_missed_record_from_before_the_decision_existed_is_not_called_stopped():
    old = dict(record("r", "ran"), outcome="missed")  # no decision stored
    assert "stopped" not in build([entry("r")], [old])["recent"][0]["text"]


def test_the_comparison_uses_instants_so_the_repeated_hour_of_a_clock_change_is_not_confused(tmp_path):
    first_130, second_130 = at_utc(2026, 10, 25, 0, 30), at_utc(2026, 10, 25, 1, 30)  # London: BST then GMT

    def aware_of(when):
        return (second_130 if when.second == 1 else first_130).isoformat(timespec="seconds")

    ran_in_second = Trace("r", datetime(2026, 10, 25, 1, 30, 1), {"when_index": 0, "kind": "time"}, SPEC["then"])
    ran_in_second.outcome = "ran"
    miss = missed(due=datetime(2026, 10, 25, 1, 30, 0), loaded=datetime(2026, 10, 25, 1, 44, 0))  # due: first 01:30
    h = RunHistory(str(tmp_path / "h.json"))
    h.load(at_utc(2026, 10, 24, 12, 0))
    h.observe(["r"], at_utc(2026, 10, 24, 12, 0))
    h.ingest_all([("r", "R", [ran_in_second], None)], aware_of)
    h.ingest_all([("r", "R", [miss], None)], lambda d: aware_of(d) if d.second == 1 else first_130.isoformat(
        timespec="seconds"))
    assert [r["outcome"] for r in h.records] == ["ran", "missed"]  # the run an hour later is not the due time's run


# -- a "missed" report is matched to the due time it is about, not to a time window ------------------------------------


def device_run(minute, second, outcome="ran"):
    """A run set off by something other than the time trigger (a variable that changed)."""
    t = Trace("r", datetime(2026, 12, 7, 12, minute, second), {"when_index": 1, "kind": "variable", "variable": 7},
              SPEC["then"])
    t.outcome = outcome
    return t


def missed_rows(h):
    return [r for r in rows_of(h) if r["outcome"] == "missed"]


def restart_after(path, batch, now=at_utc(2026, 12, 7, 12, 6)):
    """A restart at `now` where the engine reports the 12:00:30 time trigger missed."""
    h, _ = session(path, now, batch)
    return h


def test_a_busy_rule_does_not_lose_the_time_firing_from_the_record(tmp_path):
    path = tmp_path / "h.json"
    chatter = [device_run(1 + i // 12, (i * 5) % 60) for i in range(60)]  # 60 more runs, merged into counted records
    session(path, at_utc(2026, 12, 7, 11, 0), [("r", "R", [fired()] + chatter, None)])
    h = restart_after(path, [("r", "R", [missed(loaded=datetime(2026, 12, 7, 12, 6))], None)])
    assert not [r for r in h.records if r["outcome"] == "missed"]


def test_a_firing_up_to_the_engines_grace_late_handled_the_due_time(tmp_path):
    path = tmp_path / "h.json"
    session(path, at_utc(2026, 12, 7, 11, 0), [("r", "R", [fired(when=DUE + timedelta(seconds=120))], None)])  # 12:02:30
    h = restart_after(path, [("r", "R", [missed(loaded=datetime(2026, 12, 7, 12, 6))], None)])
    assert not missed_rows(h)


def test_another_trigger_of_the_rule_in_the_window_does_not_stand_for_the_time_trigger(tmp_path):
    path = tmp_path / "h.json"
    session(path, at_utc(2026, 12, 7, 11, 0), [("r", "R", [device_run(0, 40)], None)])
    h = restart_after(path, [("r", "R", [missed(loaded=datetime(2026, 12, 7, 12, 6))], None)])
    assert [r["kind"] for r in missed_rows(h)] == ["attention"]


def test_a_different_due_time_is_not_matched(tmp_path):
    path = tmp_path / "h.json"
    session(path, at_utc(2026, 12, 7, 11, 0), [("r", "R", [fired()], None)])
    later = datetime(2026, 12, 7, 12, 5, 0)
    h = restart_after(path, [("r", "R", [missed(due=later, loaded=datetime(2026, 12, 7, 12, 6))], None)])
    assert len(missed_rows(h)) == 1


def test_the_due_time_matches_despite_a_second_of_clock_rounding(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    h.load(at_utc(2026, 12, 7, 11, 0))
    h.observe(["r"], at_utc(2026, 12, 7, 11, 0))
    h.ingest_all([("r", "R", [fired()], None)], lambda when: (when.replace(tzinfo=timezone.utc)
                                                              - timedelta(seconds=1)).isoformat(timespec="seconds"))
    h.ingest_all([("r", "R", [missed(loaded=datetime(2026, 12, 7, 12, 6))], None)], aware_for)
    assert not missed_rows(h)


def test_old_occurrences_are_forgotten_by_age_not_by_count(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    h.load(at_utc(2026, 12, 1, 11, 0))
    h.observe(["r"], at_utc(2026, 12, 1, 11, 0))
    for day in range(1, 8):
        t = Trace("r", datetime(2026, 12, day, 12, 0, 0), {"when_index": 0, "kind": "time", "time": "12:00",
                                                          "occurrence": datetime(2026, 12, day, 12, 0, 0).isoformat()},
                  SPEC["then"])
        t.outcome = "ran"
        h.ingest_all([("r", "R", [t], None)], aware_for)
    assert 2 <= len(h.facts["r"]["occurrences"]) <= 3  # about 48 hours of a daily trigger


# -- a rule loaded while the plugin was running -----------------------------------------------------------------------


def test_a_rule_reloaded_while_the_plugin_ran_does_not_claim_it_was_stopped(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    h.load(at_utc(2026, 12, 7, 11, 0))  # the plugin started at 11:00 and ran all along
    h.observe(["r"], at_utc(2026, 12, 7, 11, 0))
    h.ingest_all([("r", "R", [missed(loaded=datetime(2026, 12, 7, 12, 10))], None)], aware_for)  # edited at 12:10
    row = missed_rows(h)[0]
    assert row["text"] == "due 12:00, before this rule was loaded or changed; not run" and row["kind"] == "nothing"
    assert "stopped" not in row["text"] and "history began" not in row["text"]


def test_a_rule_added_while_the_plugin_ran_says_it_was_not_loaded_yet(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    h.load(at_utc(2026, 12, 7, 11, 0))
    h.observe(["other"], at_utc(2026, 12, 7, 11, 0))
    h.observe(["r"], at_utc(2026, 12, 7, 12, 10))  # first seen at 12:10
    h.ingest_all([("r", "R", [missed(loaded=datetime(2026, 12, 7, 12, 10))], None)], aware_for)
    assert missed_rows(h)[0]["text"] == "due 12:00, before this rule was loaded or changed; not run"


def test_a_late_notice_while_the_plugin_ran_is_still_stopped_or_stalled(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    h.load(at_utc(2026, 12, 7, 11, 0))
    h.observe(["r"], at_utc(2026, 12, 7, 11, 0))
    h.ingest_all([("r", "R", [missed(loaded=datetime(2026, 12, 7, 12, 40))], None)], aware_for)  # seen 40 min late
    assert missed_rows(h)[0]["text"] == "due 12:00 while Majordomo was stopped or stalled; no run is recorded"


# -- a history file from the previous build ---------------------------------------------------------------------------


def legacy_file(path, fired_times=None, record_times=()):
    """A history as the previous build wrote it: facts have a `fired` list or none, and no occurrences."""
    h, _ = session(path, at_utc(2026, 12, 7, 11, 0), [("r", "R", [fired(when=w, outcome="ran") for w in record_times],
                                                      None)], save=False)
    for fact in h.facts.values():
        fact.pop("occurrences", None)
        fact.pop("legacy_before", None)
        if fired_times is not None:
            fact["fired"] = fired_times
    h.save(at_utc(2026, 12, 7, 11, 0))
    data = json.loads(path.read_text())
    for fact in data["rules"].values():
        fact.pop("occurrences", None)
        fact.pop("legacy_before", None)
        if fired_times is None:
            fact.pop("fired", None)
    path.write_text(json.dumps(data))


def test_a_previous_build_file_without_a_fired_list_finds_the_run_in_the_records(tmp_path):
    path = tmp_path / "h.json"
    legacy_file(path, record_times=[DUE])
    assert "fired" not in json.loads(path.read_text())["rules"]["r"]
    h = restart_after(path, [("r", "R", [missed(loaded=datetime(2026, 12, 7, 12, 6))], None)])
    assert not missed_rows(h) and [r["outcome"] for r in h.records] == ["ran"]


def test_a_previous_build_file_with_no_run_at_the_due_time_still_warns(tmp_path):
    path = tmp_path / "h.json"
    legacy_file(path, record_times=[DUE + timedelta(minutes=20)])
    h = restart_after(path, [("r", "R", [missed(loaded=datetime(2026, 12, 7, 12, 6))], None)])
    assert len(missed_rows(h)) == 1


@pytest.mark.parametrize("offset, handled", [(-1, False), (0, True), (900, True), (901, False)])
def test_a_previous_build_file_matches_a_firing_from_the_due_time_to_the_engines_grace(tmp_path, offset, handled):
    path = tmp_path / "h.json"
    legacy_file(path, fired_times=[(DUE + timedelta(seconds=offset)).replace(tzinfo=timezone.utc).isoformat()])
    h = restart_after(path, [("r", "R", [missed(loaded=datetime(2026, 12, 7, 12, 6))], None)])
    assert (not [r for r in h.records if r["outcome"] == "missed"]) is handled


def test_a_previous_build_files_window_does_not_reach_due_times_after_the_upgrade(tmp_path):
    path = tmp_path / "h.json"
    legacy_file(path, fired_times=[DUE.replace(tzinfo=timezone.utc).isoformat()])
    h, _ = session(path, at_utc(2026, 12, 7, 11, 30))  # the new build starts at 11:30 and saves
    assert h.facts["r"]["legacy_before"] == "2026-12-07T11:30:00+00:00"
    h2, _ = session(path, at_utc(2026, 12, 7, 12, 6), [("r", "R", [missed(loaded=datetime(2026, 12, 7, 12, 6))], None)])
    assert [r["outcome"] for r in h2.records] == ["missed"]  # 12:00:30 is after the upgrade: only occurrences count


# -- failing to decide never reads as "nothing to see" ------------------------------------------------------------------


def test_malformed_facts_give_a_muted_row_not_no_row(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    h.load(at_utc(2026, 12, 7, 11, 0))
    h.facts["r"] = {"acted": None, "checked": None, "failed": None, "total": 0, "since": 5,
                    "occurrences": "not a list", "fired": [None, 3, "garbage"], "legacy_before": []}
    h.ingest_all([("r", "R", [missed(loaded=datetime(2026, 12, 7, 12, 10))], None)], aware_for)
    row = missed_rows(h)[0]
    assert row["outcome"] == "missed" and row["kind"] == "nothing" and "may have run" in row["text"]


def test_a_judgement_that_raises_gives_a_muted_row_not_no_row(tmp_path, monkeypatch):
    h = RunHistory(str(tmp_path / "h.json"))
    h.load(at_utc(2026, 12, 7, 11, 0))
    h.observe(["r"], at_utc(2026, 12, 7, 11, 0))

    def boom(*args, **kwargs):
        raise RuntimeError("cannot decide")

    monkeypatch.setattr(RunHistory, "_handled", boom)
    h.ingest_all([("r", "R", [missed(loaded=datetime(2026, 12, 7, 12, 10))], None)], aware_for)
    row = missed_rows(h)[0]
    assert row["outcome"] == "missed" and row["kind"] == "nothing" and "may have run" in row["text"]


def test_a_fatal_aware_clock_gives_a_muted_row_not_no_row(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    h.load(at_utc(2026, 12, 7, 11, 0))
    h.observe(["r"], at_utc(2026, 12, 7, 11, 0))

    def aware_of(when):
        if when.second == 30:
            raise OverflowError("no")
        return aware_for(when)

    h.ingest_all([("r", "R", [missed(loaded=datetime(2026, 12, 7, 12, 10))], None)], aware_of)
    row = missed_rows(h)[0]
    assert row["kind"] == "nothing" and "may have run" in row["text"]


# -- a file whose marks are over-long or odd keeps the rest of the history --------------------------------------------


def test_an_overlong_fired_list_is_trimmed_not_a_lost_history(tmp_path):
    path = tmp_path / "h.json"
    times = [(datetime(2026, 12, 6, 0, 0, 0) + timedelta(minutes=i)).replace(tzinfo=timezone.utc).isoformat()
             for i in range(80)]
    path.write_text(good_file(rules={"r": {"acted": None, "checked": None, "failed": None, "total": 3,
                                           "since": "2026-12-07T10:00:00+00:00", "fired": times}}))
    h = RunHistory(str(path))
    assert h.load(NOW) == "" and h.lost is None
    assert h.facts["r"]["fired"] == times[-run_history.MAX_FIRED:]


def test_odd_marks_are_ignored_not_a_lost_history(tmp_path):
    path = tmp_path / "h.json"
    path.write_text(good_file(rules={"r": {"acted": None, "checked": None, "failed": None, "total": 3,
                                           "since": "2026-12-07T10:00:00+00:00",
                                           "fired": "nope", "occurrences": [{"due": "2026-12-07T12:00:30", "at": "2026-12-07T12:00:30+00:00"},
                                                              7, "x", {"due": "bad", "at": "x"}]}}))
    h = RunHistory(str(path))
    assert h.load(NOW) == "" and h.lost is None
    assert h.facts["r"]["fired"] == [] and h.facts["r"]["occurrences"] == [
        {"due": "2026-12-07T12:00:30", "at": "2026-12-07T12:00:30+00:00"}]


# -- second review: matching on the engine's own due time -------------------------------------------------------------


def slow(seconds):
    """An aware clock whose reading drifts by a few seconds (a pass whose steps took that long)."""
    return lambda when: (when.replace(tzinfo=timezone.utc) + timedelta(seconds=seconds)).isoformat(timespec="seconds")


def test_a_firing_whose_pass_took_seconds_still_matches_its_due_time_after_a_restart(tmp_path):
    path = tmp_path / "h.json"
    first = RunHistory(str(path))
    first.load(at_utc(2026, 12, 7, 11, 0))
    first.observe(["r"], at_utc(2026, 12, 7, 11, 0))
    first.ingest_all([("r", "R", [fired(when=DUE + timedelta(seconds=3))], None)], slow(3))  # stored 12:00:33
    first.save(at_utc(2026, 12, 7, 12, 5))
    h = restart_after(path, [("r", "R", [missed(loaded=datetime(2026, 12, 7, 12, 6))], None)])  # computes 12:00:30
    assert not missed_rows(h)


def test_old_occurrences_that_hold_only_an_aware_time_are_dropped_not_a_crash(tmp_path):
    path = tmp_path / "h.json"
    path.write_text(good_file(rules={"r": {"acted": None, "checked": None, "failed": None, "total": 0,
                                           "since": "2026-12-07T10:00:00+00:00",
                                           "occurrences": ["2026-12-07T12:00:30+00:00"]}}))
    h = RunHistory(str(path))
    assert h.load(NOW) == "" and h.facts["r"]["occurrences"] == []


# -- second review: a run still open when the plugin stopped ----------------------------------------------------------


def open_runs(h):
    return list(h.open_runs)


def test_an_open_run_is_listed_while_it_is_open_and_saved_promptly(tmp_path):
    path = tmp_path / "h.json"
    h = RunHistory(str(path))
    h.load(at_utc(2026, 12, 7, 11, 0))
    h.observe(["r"], at_utc(2026, 12, 7, 11, 0))
    live = fired(outcome="running")
    h.urgent = False
    h.ingest_all([("r", "R", [live], None)], aware_for)
    assert [e["was"] for e in h.open_runs] == ["running"] and h.urgent
    h.save(at_utc(2026, 12, 7, 12, 1))
    assert len(json.loads(path.read_text())["open_runs"]) == 1
    live.outcome = "queued"  # (the state can change while it is open)
    h.ingest_all([("r", "R", [live], None)], aware_for)
    assert [e["was"] for e in h.open_runs] == ["queued"]
    live.outcome = "ran"
    h.urgent = False
    h.ingest_all([("r", "R", [live], None)], aware_for)
    assert h.open_runs == [] and h.urgent and [r["outcome"] for r in h.records] == ["ran"]


def test_a_run_that_was_running_at_shutdown_is_recorded_as_cut_short_at_the_next_load(tmp_path):
    path = tmp_path / "h.json"
    session(path, at_utc(2026, 12, 7, 11, 0), [("r", "R", [fired(outcome="running")], None)])
    h = restart_after(path, [("r", "R", [missed(loaded=datetime(2026, 12, 7, 12, 6))], None)])
    assert not missed_rows(h) and h.open_runs == []
    row = rows_of(h)[0]
    assert row["outcome"] == "interrupted" and row["kind"] == "attention"
    assert row["text"] == "cut short: Majordomo stopped during this run"
    assert h.facts["r"]["failed"] is None and h.facts["r"]["total"] == 1  # an ordinary restart is not a failure
    assert h.facts["r"]["acted"]["outcome"] == "interrupted"  # as for "abandoned": it started, and did not finish
    assert json.loads(path.read_text())["open_runs"] == []  # cleared once recorded (saved by the restart session)


def test_a_run_that_was_queued_at_shutdown_never_started(tmp_path):
    path = tmp_path / "h.json"
    session(path, at_utc(2026, 12, 7, 11, 0), [("r", "R", [fired(outcome="queued")], None)])
    h = restart_after(path, [("r", "R", [missed(loaded=datetime(2026, 12, 7, 12, 6))], None)])
    assert rows_of(h)[0]["text"] == "never started: Majordomo stopped while it was queued"
    assert not missed_rows(h)


def test_an_open_run_of_any_trigger_kind_is_kept(tmp_path):
    path = tmp_path / "h.json"
    session(path, at_utc(2026, 12, 7, 11, 0), [("r", "R", [device_run(0, 40, outcome="running")], None)])
    h, _ = session(path, at_utc(2026, 12, 7, 12, 6))
    assert [r["outcome"] for r in h.records] == ["interrupted"]


def test_an_open_run_of_a_rule_that_no_longer_exists_still_gets_its_record(tmp_path):
    path = tmp_path / "h.json"
    session(path, at_utc(2026, 12, 7, 11, 0), [("r", "R", [fired(outcome="running")], None)])
    h = RunHistory(str(path))
    h.load(at_utc(2026, 12, 7, 12, 6))  # the rule is not observed at all
    assert [(r["rule_id"], r["rule_name"], r["outcome"]) for r in h.records] == [("r", "R", "interrupted")]


def test_a_malformed_open_runs_list_is_tidied_not_a_lost_history(tmp_path):
    path = tmp_path / "h.json"
    h, _ = session(path, at_utc(2026, 12, 7, 11, 0), [("r", "R", [fired(outcome="running")], None)])
    good = json.loads(path.read_text())
    keep = good["open_runs"][0]
    for bad in ("nope", [3, {"rule_id": 5}, dict(keep, was="sideways"), dict(keep, first_when="garbage"), keep]):
        good["open_runs"] = bad
        path.write_text(json.dumps(good))
        loaded = RunHistory(str(path))
        assert loaded.load(at_utc(2026, 12, 7, 12, 6)) == "" and loaded.lost is None
        assert [r["outcome"] for r in loaded.records] == ([] if bad == "nope" else ["interrupted"])


def test_interrupted_records_are_never_merged_and_validate(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    h.load(at_utc(2026, 12, 7, 11, 0))
    h.open_runs = [dict(compact_trace(fired(outcome="running").to_dict(), "R", None, "2026-12-07T12:00:30+00:00"),
                        outcome="interrupted", was="running") for _ in range(2)]
    h.save(at_utc(2026, 12, 7, 12, 1))
    again = RunHistory(str(tmp_path / "h.json"))
    again.load(at_utc(2026, 12, 7, 12, 6))
    assert len(again.records) == 2 and all(r["count"] == 1 for r in again.records)
    assert len(build([entry("r")], again.records)["recent"]) == 2


# -- second review: was the plugin up when the rule was loaded --------------------------------------------------------


def test_a_plugin_still_starting_when_the_time_passed_says_stopped(tmp_path):
    path = tmp_path / "h.json"
    session(path, at_utc(2026, 12, 7, 11, 0))
    due = datetime(2026, 12, 7, 12, 1, 0)
    h = RunHistory(str(path))
    h.load(at_utc(2026, 12, 7, 12, 0, 55))  # restarted at 12:00:55 ...
    h.observe(["r"], at_utc(2026, 12, 7, 12, 1, 5))  # ... and the rule was loaded at 12:01:05
    h.ingest_all([("r", "R", [missed(due=due, loaded=datetime(2026, 12, 7, 12, 1, 5))], None)], aware_for)
    assert missed_rows(h)[0]["text"] == "due 12:01 while Majordomo was stopped or stalled; no run is recorded"


def test_a_rule_loaded_in_the_same_second_as_the_due_time_is_stopped_not_changed(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    h.load(at_utc(2026, 12, 7, 12, 0, 40))
    h.observe(["r"], at_utc(2026, 12, 7, 12, 0, 30, 400000))  # seen in the due second (12:00:30)
    h.facts["r"]["since"] = "2026-12-07T11:00:00+00:00"
    h.began = "2026-12-07T11:00:00+00:00"
    h.ingest_all([("r", "R", [missed(loaded=datetime(2026, 12, 7, 12, 0, 31))], None)], aware_for)
    assert "stopped or stalled" in missed_rows(h)[0]["text"]


def test_a_rule_already_observed_at_the_due_time_is_loaded_or_changed(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    h.load(at_utc(2026, 12, 7, 11, 0))
    h.observe(["r"], at_utc(2026, 12, 7, 11, 0))
    h.observe(["r"], at_utc(2026, 12, 7, 12, 10))  # observing again later does not move the first time
    h.ingest_all([("r", "R", [missed(loaded=datetime(2026, 12, 7, 12, 10))], None)], aware_for)
    row = missed_rows(h)[0]
    assert row["text"] == "due 12:00, before this rule was loaded or changed; not run" and row["kind"] == "nothing"


@pytest.mark.parametrize("since, text", [
    ("2026-12-07T12:00:30+00:00", "stopped or stalled"),  # first seen exactly at the due time: it was known
    ("2026-12-07T12:00:31+00:00", "before this rule was loaded or changed"),
])
def test_the_rule_first_seen_after_the_due_time_boundary(tmp_path, since, text):
    path = tmp_path / "h.json"
    session(path, at_utc(2026, 12, 7, 11, 0))
    h = RunHistory(str(path))
    h.load(at_utc(2026, 12, 7, 12, 14))
    h.facts["r"]["since"] = since
    h.ingest_all([("r", "R", [missed()], None)], aware_for)  # not observed in this process: only `since` decides
    assert text in missed_rows(h)[0]["text"]


# -- second review: smaller things ------------------------------------------------------------------------------------


def test_a_previous_build_merged_record_counts_by_both_its_times(tmp_path):
    path = tmp_path / "h.json"
    legacy_file(path, record_times=[datetime(2026, 12, 7, 12, 1, 0), datetime(2026, 12, 7, 12, 3, 0)])
    data = json.loads(path.read_text())
    assert [r["count"] for r in data["records"]] == [2]
    h = restart_after(path, [("r", "R", [missed(loaded=datetime(2026, 12, 7, 12, 10))], None)],
                      now=at_utc(2026, 12, 7, 12, 10))
    assert not missed_rows(h)


def test_one_future_dated_occurrence_does_not_stop_later_ones_being_noted(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    h.load(at_utc(2026, 12, 7, 11, 0))
    h.observe(["r"], at_utc(2026, 12, 7, 11, 0))
    for year in (2027, 2026):
        t = fired()
        t.fired_by["occurrence"] = datetime(year, 12, 7, 12, 0, 30).isoformat()
        h.ingest_all([("r", "R", [t], None)], lambda when, y=year: when.replace(tzinfo=timezone.utc).isoformat())
    assert len(h.facts["r"]["occurrences"]) == 1 and h.facts["r"]["occurrences"][0]["due"].startswith("2026")


def test_a_trace_that_left_the_engine_is_forgotten_by_the_noticed_set(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    h.load(at_utc(2026, 12, 7, 11, 0))
    h.observe(["r"], at_utc(2026, 12, 7, 11, 0))
    t = fired()
    h.ingest_all([("r", "R", [t], None)], aware_for)
    assert id(t) in h._noticed
    h.forget_except(set(), {"r"})
    assert not h._noticed


def test_noting_a_due_time_makes_the_history_due_for_a_prompt_save(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    h.load(at_utc(2026, 12, 7, 11, 0))
    h.observe(["r"], at_utc(2026, 12, 7, 11, 0))
    h.dirty = h.urgent = False
    h._note_occurrence("r", DUE.isoformat(), "2026-12-07T12:00:30+00:00")
    assert h.dirty and h.urgent


# -- third review ------------------------------------------------------------------------------------------------------


def _fresh(tmp_path, now=at_utc(2026, 12, 7, 11, 0)):
    h = RunHistory(str(tmp_path / "h.json"))
    h.load(now)
    h.observe(["r"], now)
    return h


def test_an_open_run_keeps_the_latest_steps_it_was_seen_with(tmp_path):
    h = _fresh(tmp_path)
    live = device_run(0, 40, outcome="running")
    h.ingest_all([("r", "R", [live], None)], aware_for)
    assert [x["status"] for x in h.open_runs[0]["steps"]] == ["not_run", "not_run"]
    live.steps[0]["status"] = "ok"
    h.dirty = h.urgent = False
    h.ingest_all([("r", "R", [live], None)], aware_for)
    assert [x["status"] for x in h.open_runs[0]["steps"]] == ["ok", "not_run"] and h.dirty and not h.urgent
    h.dirty = False
    h.ingest_all([("r", "R", [live], None)], aware_for)  # nothing changed: nothing to save
    assert not h.dirty
    assert h.open_runs[0]["outcome"] == "interrupted" and h.open_runs[0]["was"] == "running"
    assert h.open_runs[0]["detail"] == ""


def test_listing_and_closing_an_open_run_each_make_a_prompt_save_due(tmp_path):
    h = _fresh(tmp_path)
    h.ingest_all([("r", "R", [device_run(0, 10, outcome="conditions_false")], None)], aware_for)
    live = device_run(0, 40, outcome="running")
    h.urgent = False
    h.ingest_all([("r", "R", [live], None)], aware_for)
    assert h.urgent
    live.outcome = "conditions_false"  # merges into the record before it: only closing the open run makes it urgent
    h.urgent = False
    h.ingest_all([("r", "R", [live], None)], aware_for)
    assert len(h.records) == 1 and h.records[0]["count"] == 2 and h.urgent


def test_a_cut_short_row_sits_at_the_time_it_started_not_at_the_end(tmp_path):
    path = tmp_path / "h.json"
    later = device_run(5, 0, outcome="conditions_false")
    session(path, at_utc(2026, 12, 7, 11, 0), [("r", "R", [device_run(0, 40, outcome="running"), later], None)])
    h, _ = session(path, at_utc(2026, 12, 7, 12, 10))
    assert [r["outcome"] for r in h.records] == ["interrupted", "conditions_false"]


def test_an_odd_trace_does_not_raise_out_of_ingest_and_is_still_listed(tmp_path):
    h = _fresh(tmp_path)
    odd = device_run(0, 40, outcome="running")

    def boom():
        raise RuntimeError("odd")

    odd.to_dict = boom
    h.ingest_all([("r", "R", [odd], None)], aware_for)
    assert [(e["rule_id"], e["rule_name"], e["was"]) for e in h.open_runs] == [("r", "R", "running")]
    h.save(at_utc(2026, 12, 7, 12, 1))
    assert RunHistory(str(tmp_path / "h.json")).load(at_utc(2026, 12, 7, 12, 6)) == ""


def test_the_same_due_time_noted_twice_is_kept_once(tmp_path):
    h = _fresh(tmp_path)
    h.ingest_all([("r", "R", [fired(), fired(outcome="ran", when=DUE + timedelta(seconds=5))], None)], aware_for)
    assert len(h.facts["r"]["occurrences"]) == 1


def test_a_due_time_is_noted_even_when_the_aware_clock_cannot_convert_it(tmp_path):
    path = tmp_path / "h.json"
    first = _fresh(tmp_path)

    def aware_of(when):
        if when.second == 30:
            raise OverflowError("no")
        return aware_for(when)

    first.ingest_all([("r", "R", [fired(when=DUE + timedelta(seconds=1))], None)], aware_of)
    assert len(first.facts["r"]["occurrences"]) == 1
    first.save(at_utc(2026, 12, 7, 12, 5))
    h = restart_after(path, [("r", "R", [missed(loaded=datetime(2026, 12, 7, 12, 6))], None)])
    assert not missed_rows(h)


def test_an_open_run_whose_trace_left_the_engine_unseen_is_closed_but_only_if_its_rule_is_loaded(tmp_path):
    h = _fresh(tmp_path)
    live = device_run(0, 40, outcome="running")
    h.ingest_all([("r", "R", [live], None)], aware_for)
    h.forget_except(set(), set())  # the rule is briefly not in the loaded set: nothing is concluded
    assert len(h.open_runs) == 1
    h.forget_except({id(live)}, {"r"})  # still in its ring
    assert len(h.open_runs) == 1
    h.urgent = False
    h.forget_except(set(), {"r"})  # the rule is loaded and its ring no longer holds the trace
    assert h.open_runs == [] and not h._open_by_trace and h.urgent


def test_occurrences_in_the_intermediate_build_shape_make_the_file_legacy(tmp_path):
    path = tmp_path / "h.json"
    path.write_text(good_file(rules={"r": {"acted": None, "checked": None, "failed": None, "total": 0,
                                           "since": "2026-12-07T10:00:00+00:00",
                                           "occurrences": ["2026-12-07T12:00:30+00:00"]}}))
    h = RunHistory(str(path))
    assert h.load(at_utc(2026, 12, 7, 12, 3)) == ""
    assert h.facts["r"]["occurrences"] == [] and h.facts["r"]["legacy_before"] == "2026-12-07T12:03:00+00:00"
