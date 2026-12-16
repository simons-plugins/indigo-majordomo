"""The data behind the redesigned dashboard: lead sentences, other rules, version history and diffs, which version a run
used, and what changed in a waiting rule (ADR-0010 for the page's one control)."""

import json
from datetime import datetime, timezone

import pytest

import dashboard
import dashboard_detail
import run_history
from agent_snapshot import Entry, Snapshot
from dashboard import add_record, build_dashboard, compact_trace
from dashboard_detail import DashboardVersions
from describe import MAX_SUMMARY, device_refs, lead
from engine_trace import Trace
from run_history import RunHistory
from spec_versions import SpecVersions, VersionError

NOW = datetime(2026, 12, 9, 17, 0, 0, tzinfo=timezone.utc)
LAMP, FAN = {"id": 11, "name": "Lamp"}, {"id": 12, "name": "Fan"}


def spec_of(rule_id="r", name="R", **parts):
    spec = {"id": rule_id, "name": name, "when": [{"time": "07:00"}], "then": [{"device": LAMP, "turn": "on"}]}
    spec.update(parts)
    return spec


def text_of(spec):
    return json.dumps(spec, indent=2)


def snapshot(entries):
    return Snapshot(built_at="", started_at="", built_mono=0.0, plugin_version="x", folder="", folder_error="",
                    dropped_events=0, entries=tuple(entries), failed_files=(), ignored_files=(), problems=(),
                    pending_files=(), first_scan_done=True)


def entry(spec, switch="on"):
    return Entry(id=spec["id"], name=spec["name"], file=f"{spec['id']}.json", spec_text=text_of(spec), switch=switch,
                 summary_line="", error="")


def build(entries, tmp_path=None, versions=None, records=(), facts=None, device_ids=None):
    view = {e.id: {"switch": e.switch, "summary": "", "problem": "", "deviceId": (device_ids or {}).get(e.id, 0)}
            for e in entries}
    return build_dashboard(snapshot=snapshot(entries), view=view, names={}, records=list(records), now=NOW, running=True,
                           plugin_version="9", facts=facts, versions=versions)


def rule_of(doc, rule_id):
    return next(r for r in doc["rules"] if r["id"] == rule_id)


def keep(store, spec, minute, source="apply", reason="why", text=None):
    store.save(spec["id"], text if text is not None else text_of(spec),
               datetime(2026, 12, 9, 9, minute, tzinfo=timezone.utc), source, reason)


# -- the lead sentence -----------------------------------------------------------------------------------------------


def test_the_lead_is_a_sentence_made_only_from_the_spec_and_is_not_capped():
    spec = spec_of(when=[{"time": "06:30"}, {"time": "17:30"}], **{"if": [{"calendar": {"weekday": ["weekdays"]}}]})
    assert lead(spec) == "At 06:30 or at 17:30, only on weekdays, it will turn on Lamp."
    long_steps = [{"device": {"id": 100 + i, "name": f"Device number {i} with a long name"}, "brightness": 10 + i}
                  for i in range(12)]
    text = lead(spec_of(then=long_steps))
    assert len(text) > MAX_SUMMARY and "Device number 11" in text and text.endswith(".")


def test_the_lead_ignores_the_authors_description():
    spec = spec_of(description="Switches on the SECRET thing")
    assert "SECRET" not in lead(spec)


def test_the_lead_names_variables_and_leaves_an_unnamed_reference_as_its_id():
    spec = spec_of(when=[{"variable": {"id": 5, "name": "mode"}, "becomes": "go"}],
                   then=[{"device": {"id": 77}, "turn": "off"}])
    assert lead(spec) == "When variable mode becomes 'go', it will turn off id 77."


def test_the_lead_of_a_spec_it_cannot_read_raises_so_the_caller_can_say_so():
    with pytest.raises(Exception):
        lead({"when": [{"nonsense": 1}], "then": []})


def test_device_refs_find_devices_in_starts_conditions_steps_and_plugin_actions_but_not_props():
    spec = spec_of(
        when=[{"device": {"id": 1, "name": "A"}, "state": "s", "changes": True}, {"time": "07:00"}],
        **{"if": [{"not": {"any": [{"device": {"id": 2, "name": "B"}, "state": "s", "equals": 1},
                                  {"variable": {"id": 9, "name": "v"}, "equals": 1}]}}]},
        then=[{"device": {"id": 3, "name": "C"}, "turn": "on"},
              {"plugin_action": {"plugin_id": "p", "action_id": "a", "device": {"id": 4, "name": "D"},
                                 "props": {"other_device": 5}}},
              {"action_group": {"id": 6, "name": "G"}}])
    assert device_refs(spec) == {1: "A", 2: "B", 3: "C", 4: "D"}


# -- the blocks, the author's note, the device id --------------------------------------------------------------------


def test_a_rule_carries_its_device_id_blocks_lead_and_the_authors_note_apart():
    spec = spec_of(description="Written by hand", **{"if": [{"sun": "down"}]})
    rule = rule_of(build([entry(spec)], device_ids={"r": 4242}), "r")
    assert rule["device_id"] == 4242
    assert rule["description"] == {"when": ["at 07:00"], "only_if": ["the sun is down"], "steps": ["turn on Lamp"]}
    assert rule["author_note"] == "Written by hand" and "Written by hand" not in rule["lead"]
    assert rule["lead"] == "At 07:00, if the sun is down, it will turn on Lamp."
    assert rule["trigger_summary"] == "at 07:00"


def test_a_rule_without_a_description_has_an_empty_authors_note_and_a_rule_without_a_device_has_id_zero():
    rule = rule_of(build([entry(spec_of())]), "r")
    assert rule["author_note"] == "" and rule["device_id"] == 0


def test_a_spec_that_cannot_be_described_says_so_instead_of_an_empty_lead():
    bad = spec_of(when=[{"nonsense": 1}])
    rule = rule_of(build([entry(bad)]), "r")
    assert rule["lead"] == "" and "could not be described" in rule["description_note"]


def test_a_rule_with_no_spec_has_no_lead_and_a_note():
    snap_entry = Entry(id="r", name="R", file="r.json", spec_text="", switch="problem", summary_line="", error="gone")
    rule = rule_of(build([snap_entry]), "r")
    assert rule["lead"] == "" and rule["author_note"] == ""


def test_the_format_version_is_three():
    assert dashboard.DASHBOARD_VERSION == 3


# -- other rules that use these devices -----------------------------------------------------------------------------


def test_other_rules_are_those_naming_the_same_device_with_name_status_and_the_limits_stated():
    a = spec_of("a", "A", then=[{"device": LAMP, "turn": "on"}])
    b = spec_of("b", "B", when=[{"device": LAMP, "state": "onState", "becomes": False}],
                then=[{"device": FAN, "turn": "off"}])
    c = spec_of("c", "C", then=[{"device": FAN, "turn": "on"}])
    doc = build([entry(a), entry(b, "waiting"), entry(c, "off")])
    only = rule_of(doc, "a")["others"]
    assert [(o["id"], o["name"], o["status"], o["devices"]) for o in only] == [("b", "B", "waiting", ["Lamp"])]
    assert only[0]["summary"]
    assert [o["id"] for o in rule_of(doc, "b")["others"]] == ["a", "c"]
    assert rule_of(doc, "c")["others"][0]["devices"] == ["Fan"]
    note = rule_of(doc, "a")["others_note"]
    assert "named directly" in note and "variables" in note and "action groups" in note and "another plugin" in note


def test_a_rule_that_shares_nothing_has_no_others_but_still_carries_the_note():
    doc = build([entry(spec_of("a", "A")), entry(spec_of("b", "B", then=[{"device": FAN, "turn": "on"}]))])
    assert rule_of(doc, "a")["others"] == [] and rule_of(doc, "a")["others_note"]


def test_a_rule_whose_spec_is_not_loaded_is_not_compared_and_the_note_says_the_list_may_be_incomplete():
    gone = Entry(id="g", name="G", file="g.json", spec_text="", switch="problem", summary_line="", error="gone")
    doc = build([entry(spec_of("a", "A")), gone])
    assert rule_of(doc, "a")["others"] == []
    assert "not loaded" in rule_of(doc, "a")["others_note"]


# -- version history ------------------------------------------------------------------------------------------------


def make_versions(tmp_path):
    store = SpecVersions(str(tmp_path / "versions"))
    return store, DashboardVersions(store.list)


def test_the_history_lists_versions_newest_first_with_a_diff_against_the_previous_one(tmp_path):
    store, versions = make_versions(tmp_path)
    one, two = spec_of(), spec_of(then=[{"device": LAMP, "turn": "off"}])
    keep(store, one, 1, "file", "first")
    keep(store, two, 2, "apply", "turn it off instead")
    history = rule_of(build([entry(two)], versions=versions), "r")["history"]
    assert [v["number"] for v in history["versions"]] == [2, 1]
    newest, oldest = history["versions"]
    assert (newest["source"], newest["reason"], newest["against"]) == ("apply", "turn it off instead", 1)
    assert '-      "turn": "on"' in newest["diff"] and '+      "turn": "off"' in newest["diff"]
    assert oldest["against"] == 0 and all(line.startswith("+") for line in oldest["diff"])
    assert newest["saved_at"].startswith("2026-12-09T09:02") and history["error"] == "" and history["kept"] == 2


def test_the_diff_shows_the_values_of_plugin_action_settings(tmp_path):
    store, versions = make_versions(tmp_path)
    old = {"plugin_action": {"plugin_id": "p", "action_id": "a", "props": {"token": "hunter2"}}}
    keep(store, spec_of(then=[old]), 1)
    new = {"plugin_action": {"plugin_id": "p", "action_id": "a", "props": {"token": "swordfish"}}}
    keep(store, spec_of(then=[new]), 2)
    top = rule_of(build([entry(spec_of(then=[new]))], versions=versions), "r")["history"]["versions"][0]
    assert '-          "token": "hunter2"' in top["diff"] and '+          "token": "swordfish"' in top["diff"]
    assert "…" not in json.dumps(top)


def test_a_version_that_is_not_json_is_listed_without_a_diff_and_says_why(tmp_path):
    store, versions = make_versions(tmp_path)
    keep(store, spec_of(), 1, text="{not json")
    keep(store, spec_of(), 2)
    versions_out = rule_of(build([entry(spec_of())], versions=versions), "r")["history"]["versions"]
    assert versions_out[1]["diff"] == [] and "not JSON" in versions_out[1]["diff_note"]
    assert versions_out[0]["against"] == 1 and versions_out[0]["diff"] == []
    assert "not JSON" in versions_out[0]["diff_note"]


def test_the_number_of_versions_and_the_diff_length_are_capped_and_the_cap_is_said(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard_detail, "MAX_VERSIONS", 3)
    monkeypatch.setattr(dashboard_detail, "MAX_DIFF_LINES", 10)
    store, versions = make_versions(tmp_path)
    for n in range(1, 6):
        keep(store, spec_of(then=[{"log": f"line {n}"}] * (n * 8)), n)
    history = rule_of(build([entry(spec_of())], versions=versions), "r")["history"]
    assert [v["number"] for v in history["versions"]] == [5, 4, 3] and history["kept"] == 5
    assert "newest 3 of 5" in history["note"]
    top = history["versions"][0]
    assert len(top["diff"]) == 10 and top["diff_capped"] > 0


def test_a_diff_line_is_clipped(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard_detail, "MAX_DIFF_TEXT", 30)
    store, versions = make_versions(tmp_path)
    keep(store, spec_of(then=[{"log": "x" * 500}]), 1)
    line = next(l for l in rule_of(build([entry(spec_of())], versions=versions), "r")["history"]["versions"][0]["diff"]
                if "xxx" in l)
    assert len(line) <= 31 and line.endswith("…")


def test_a_listing_that_fails_is_an_error_in_the_data_not_an_empty_history():
    def broken(_rule):
        raise VersionError("could not list the versions of 'r'")

    doc = build([entry(spec_of())], versions=DashboardVersions(broken))
    history = rule_of(doc, "r")["history"]
    assert history["versions"] == [] and "could not list" in history["error"]
    assert rule_of(doc, "r")["current_version"] == 0


def test_no_version_store_at_all_is_said_not_shown_as_an_empty_history():
    history = rule_of(build([entry(spec_of())], versions=None), "r")["history"]
    assert history["versions"] == [] and "not available" in history["error"]


def test_unreadable_version_files_are_counted_in_a_note(tmp_path):
    store, versions = make_versions(tmp_path)
    keep(store, spec_of(), 1)
    with open(tmp_path / "versions" / "r" / "000002.json", "w") as handle:
        handle.write("{broken")
    history = rule_of(build([entry(spec_of())], versions=versions), "r")["history"]
    assert "1 version file could not be read" in history["note"] and history["kept"] == 1


def test_the_current_version_is_the_kept_one_with_the_loaded_text(tmp_path):
    store, versions = make_versions(tmp_path)
    keep(store, spec_of(), 1)
    keep(store, spec_of(name="Renamed"), 2)
    assert rule_of(build([entry(spec_of(name="Renamed"))], versions=versions), "r")["current_version"] == 2
    unsaved = rule_of(build([entry(spec_of(name="Not kept yet"))], versions=versions), "r")
    assert unsaved["current_version"] == 0 and "not among" in unsaved["current_version_note"]


def test_the_history_is_cached_until_a_version_is_saved_and_invalidated(tmp_path):
    store, _ = make_versions(tmp_path)
    calls = []

    def counting(rule_id):
        calls.append(rule_id)
        return store.list(rule_id)

    versions = DashboardVersions(counting)
    keep(store, spec_of(), 1)
    for _ in range(3):
        build([entry(spec_of())], versions=versions)
    assert calls == ["r"]
    keep(store, spec_of(name="B"), 2)
    versions.invalidate("r")
    assert [v["number"] for v in rule_of(build([entry(spec_of(name="B"))], versions=versions), "r")
            ["history"]["versions"]] == [2, 1]
    assert calls == ["r", "r"]


# -- what changed, for a waiting rule -------------------------------------------------------------------------------


def test_a_waiting_rule_shows_what_changed_against_the_version_that_last_ran(tmp_path):
    store, versions = make_versions(tmp_path)
    keep(store, spec_of(then=[{"device": LAMP, "turn": "on"}]), 1)
    keep(store, spec_of(then=[{"device": LAMP, "turn": "off"}]), 2)
    current = spec_of(then=[{"device": LAMP, "brightness": 30}])
    keep(store, current, 3)
    facts = {"r": {"acted": {"when": "2026-12-09T10:00:00+00:00", "outcome": "ran", "spec_version": 1},
                   "checked": None, "failed": None, "total": 1, "since": ""}}
    change = rule_of(build([entry(current, "waiting")], versions=versions, facts=facts), "r")["pending_change"]
    assert (change["kind"], change["from"], change["to"]) == ("last_ran", 1, 3)
    assert '+      "brightness": 30' in change["diff"] and "version 1" in change["note"]


def test_without_a_known_last_run_version_it_is_the_previous_version_and_says_so(tmp_path):
    store, versions = make_versions(tmp_path)
    keep(store, spec_of(then=[{"device": LAMP, "turn": "off"}]), 1)
    current = spec_of(then=[{"device": LAMP, "turn": "on"}])
    keep(store, current, 2)
    change = rule_of(build([entry(current, "waiting")], versions=versions), "r")["pending_change"]
    assert (change["kind"], change["from"], change["to"]) == ("previous", 1, 2)
    assert "does not record which version was last switched on" in change["note"]


def test_a_waiting_rule_with_the_text_that_last_ran_is_unchanged_and_says_why_it_is_waiting(tmp_path):
    store, versions = make_versions(tmp_path)
    keep(store, spec_of(then=[{"device": LAMP, "turn": "off"}]), 1)
    current = spec_of()
    keep(store, current, 2)
    facts = {"r": {"acted": {"when": "t", "outcome": "ran", "spec_version": 2}, "checked": None, "failed": None,
                   "total": 1, "since": ""}}
    change = rule_of(build([entry(current, "waiting")], versions=versions, facts=facts), "r")["pending_change"]
    assert (change["kind"], change["from"], change["to"], change["diff"]) == ("unchanged", 2, 2, [])
    assert change["note"].startswith("Same text as version 2, which last ran.")
    assert "unloaded or failing, not because it changed" in change["note"]
    assert "does not record which version" not in change["note"]


def test_a_last_run_version_that_is_no_longer_kept_says_so_and_falls_back_to_the_previous(tmp_path):
    store, versions = make_versions(tmp_path)
    keep(store, spec_of(then=[{"device": LAMP, "turn": "off"}]), 1)
    current = spec_of()
    keep(store, current, 2)
    facts = {"r": {"acted": {"when": "t", "outcome": "ran", "spec_version": 7}, "checked": None, "failed": None,
                   "total": 1, "since": ""}}
    change = rule_of(build([entry(current, "waiting")], versions=versions, facts=facts), "r")["pending_change"]
    assert (change["kind"], change["from"]) == ("previous", 1)
    assert "Version 7, the last that ran, is not kept or cannot be read" in change["note"]


def test_the_previous_version_is_the_one_just_below_with_three_versions_kept(tmp_path):
    store, versions = make_versions(tmp_path)
    for n, name in enumerate(("One", "Two", "Three"), 1):
        keep(store, spec_of(name=name), n)
    change = rule_of(build([entry(spec_of(name="Three"), "waiting")], versions=versions), "r")["pending_change"]
    assert (change["kind"], change["from"], change["to"]) == ("previous", 2, 3)
    assert '-  "name": "Two",' in change["diff"] and '+  "name": "Three",' in change["diff"]


def test_a_rollback_text_is_current_as_the_new_number_and_its_previous_is_the_version_below(tmp_path):
    store, versions = make_versions(tmp_path)
    one, two = spec_of(), spec_of(name="Two")
    keep(store, one, 1)
    keep(store, two, 2)
    keep(store, one, 3, "rollback", "back to 1")  # the same text as version 1
    doc = build([entry(one, "waiting")], versions=versions)
    rule = rule_of(doc, "r")
    assert rule["current_version"] == 3 and rule["pending_change"]["from"] == 2
    assert rule["history"]["versions"][0]["against"] == 2


def test_a_waiting_rule_with_no_loaded_text_or_no_version_store_is_explicitly_unavailable(tmp_path):
    none = Entry(id="r", name="R", file="r.json", spec_text="", switch="waiting", summary_line="", error="")
    store, versions = make_versions(tmp_path)
    for kept, rule_entry in ((versions, none), (None, entry(spec_of(), "waiting"))):
        change = rule_of(build([rule_entry], versions=kept), "r")["pending_change"]
        assert change["kind"] == "unavailable" and "cannot be shown" in change["note"] and change["diff"] == []


def test_other_rules_match_on_the_device_id_not_its_name():
    a = spec_of("a", "A", then=[{"device": {"id": 11, "name": "Lamp"}, "turn": "on"}])
    renamed = spec_of("b", "B", then=[{"device": {"id": 11, "name": "Old lamp name"}, "turn": "on"}])
    same_name = spec_of("c", "C", then=[{"device": {"id": 99, "name": "Lamp"}, "turn": "on"}])
    doc = build([entry(a), entry(renamed), entry(same_name)])
    assert [o["id"] for o in rule_of(doc, "a")["others"]] == ["b"]
    assert rule_of(doc, "a")["others"][0]["devices"] == ["Old lamp name"]


def test_a_listing_that_fails_once_is_not_remembered_and_the_next_read_recovers(tmp_path):
    store, _ = make_versions(tmp_path)
    keep(store, spec_of(), 1)
    state = {"fail": True}

    def flaky(rule_id):
        if state["fail"]:
            raise VersionError("disk trouble")
        return store.list(rule_id)

    versions = DashboardVersions(flaky)
    assert "disk trouble" in versions.history("r")["error"]
    assert versions.number_for("r", text_of(spec_of())) is None
    state["fail"] = False
    assert versions.history("r")["error"] == "" and versions.number_for("r", text_of(spec_of())) == 1


def test_with_the_versions_capped_the_oldest_one_shown_is_diffed_against_its_real_predecessor(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard_detail, "MAX_VERSIONS", 2)
    store, versions = make_versions(tmp_path)
    for n in range(1, 5):
        keep(store, spec_of(name=f"N{n}"), n)
    shown = rule_of(build([entry(spec_of(name="N4"))], versions=versions), "r")["history"]["versions"]
    assert [(v["number"], v["against"]) for v in shown] == [(4, 3), (3, 2)]
    assert '-  "name": "N2",' in shown[1]["diff"]


def test_a_cut_diff_says_how_many_lines_were_left_out_in_its_note(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard_detail, "MAX_DIFF_LINES", 10)
    store, versions = make_versions(tmp_path)
    keep(store, spec_of(then=[{"log": "a"}] * 30), 1)
    top = rule_of(build([entry(spec_of())], versions=versions), "r")["history"]["versions"][0]
    assert top["diff_capped"] > 0 and f"{top['diff_capped']} more lines not shown." in top["diff_note"]


def test_the_facts_of_a_rule_keep_the_version_of_the_run_that_acted():
    rec = compact_trace(trace().to_dict(), "R", spec_of(), version=5)
    assert dashboard.facts_from_records([rec])["r"]["acted"]["spec_version"] == 5


@pytest.mark.parametrize("bad", ["3", 0, -2, True, 1.5])
def test_a_fact_mark_with_a_malformed_version_is_a_bad_file(tmp_path, bad):
    h = RunHistory(str(tmp_path / "h.json"))
    h.ingest_all([("r", "R", [trace()], None)], aware_for)
    h.facts["r"]["acted"]["spec_version"] = bad
    h.save(NOW)
    assert "not valid" in RunHistory(str(tmp_path / "h.json")).load(NOW)


def test_a_run_seen_going_keeps_the_version_it_was_listed_with_when_it_finishes_later(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    live = trace(outcome="running")
    h.ingest_all([("r", "R", [live], json.dumps(spec_of()))], aware_for, version_of=lambda rid, text: 1)
    live.outcome = "abandoned"
    h.ingest_all([("r", "R", [live], json.dumps(spec_of(name="New")))], aware_for, version_of=lambda rid, text: 2)
    assert [r["spec_version"] for r in h.records] == [1]


def test_a_run_seen_going_with_no_known_version_is_not_given_one_when_it_finishes(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    live = trace(outcome="running")
    h.ingest_all([("r", "R", [live], json.dumps(spec_of()))], aware_for, version_of=lambda rid, text: None)
    live.outcome = "ran"
    h.ingest_all([("r", "R", [live], json.dumps(spec_of()))], aware_for, version_of=lambda rid, text: 2)
    assert "spec_version" not in h.records[0]
def test_a_brand_new_waiting_rule_shows_the_whole_rule_as_new(tmp_path):
    store, versions = make_versions(tmp_path)
    current = spec_of()
    keep(store, current, 1)
    change = rule_of(build([entry(current, "waiting")], versions=versions), "r")["pending_change"]
    assert (change["kind"], change["from"], change["to"]) == ("new", 0, 1)
    assert change["diff"] and all(line.startswith("+") for line in change["diff"])


def test_a_waiting_rule_whose_loaded_text_is_not_kept_says_the_comparison_is_unavailable(tmp_path):
    store, versions = make_versions(tmp_path)
    keep(store, spec_of(), 1)
    change = rule_of(build([entry(spec_of(name="Unsaved"), "waiting")], versions=versions), "r")["pending_change"]
    assert change["kind"] == "unavailable" and change["diff"] == [] and "cannot be shown" in change["note"]


def test_a_waiting_rule_with_a_failing_listing_is_unavailable_with_the_reason():
    def broken(_rule):
        raise VersionError("disk trouble")

    change = rule_of(build([entry(spec_of(), "waiting")], versions=DashboardVersions(broken)), "r")["pending_change"]
    assert change["kind"] == "unavailable" and "disk trouble" in change["note"]


def test_only_waiting_rules_have_a_pending_change(tmp_path):
    store, versions = make_versions(tmp_path)
    keep(store, spec_of(), 1)
    for switch in ("on", "off", "problem"):
        assert rule_of(build([entry(spec_of(), switch)], versions=versions), "r")["pending_change"] is None


def test_the_pending_diff_shows_plugin_action_values(tmp_path):
    store, versions = make_versions(tmp_path)
    current = spec_of(then=[{"plugin_action": {"plugin_id": "p", "action_id": "a", "props": {"k": "visible"}}}])
    keep(store, current, 1)
    change = rule_of(build([entry(current, "waiting")], versions=versions), "r")["pending_change"]
    assert '+          "k": "visible"' in change["diff"] and "…" not in json.dumps(change)


# -- which version produced each run ---------------------------------------------------------------------------------


def trace(rule="r", outcome="ran", minute=0):
    t = Trace(rule, datetime(2026, 12, 9, 12, minute), {"when_index": 0, "kind": "time", "time": "07:00"},
              spec_of()["then"])
    t.outcome = outcome
    return t


def aware_for(when):
    return when.replace(tzinfo=timezone.utc).isoformat(timespec="seconds")


def test_a_record_carries_the_version_that_produced_it_and_rows_say_zero_when_not_recorded():
    with_version = compact_trace(trace().to_dict(), "R", spec_of(), version=4)
    without = compact_trace(trace().to_dict(), "R", spec_of())
    assert with_version["spec_version"] == 4 and "spec_version" not in without
    rows = [dashboard.make_row(r) for r in (with_version, without)]
    assert [r["version"] for r in rows] == [4, 0]


def test_runs_of_different_versions_are_not_one_row():
    a = compact_trace(trace(minute=1).to_dict(), "R", spec_of(), version=1)
    b = compact_trace(trace(minute=2).to_dict(), "R", spec_of(), version=2)
    c = compact_trace(trace(minute=3).to_dict(), "R", spec_of(), version=2)
    d = compact_trace(trace(minute=4).to_dict(), "R", spec_of())  # an older record: no version
    merged: list = []
    for record in (a, b, c, d):
        add_record(merged, dict(record))
    assert [(m.get("spec_version"), m["count"]) for m in merged] == [(1, 1), (2, 2), (None, 1)]


def test_the_history_records_the_version_a_run_used_and_keeps_it_across_a_restart(tmp_path):
    path = str(tmp_path / "h.json")
    h = RunHistory(path)
    h.load(NOW)
    h.ingest_all([("r", "R", [trace()], json.dumps(spec_of()))], aware_for, version_of=lambda rid, text: 7)
    assert h.records[0]["spec_version"] == 7 and h.facts["r"]["acted"]["spec_version"] == 7
    h.save(NOW)
    again = RunHistory(path)
    assert again.load(NOW) == "" and again.records[0]["spec_version"] == 7


def test_a_version_that_cannot_be_found_leaves_the_run_unversioned_not_guessed(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    h.ingest_all([("r", "R", [trace()], json.dumps(spec_of()))], aware_for, version_of=lambda rid, text: None)
    assert "spec_version" not in h.records[0] and "spec_version" not in h.facts["r"]["acted"]


def test_a_history_file_from_before_versions_loads_and_its_runs_say_version_not_recorded(tmp_path):
    path = tmp_path / "h.json"
    h = RunHistory(str(path))
    h.ingest_all([("r", "R", [trace()], None)], aware_for)  # no version_of: as before this build
    h.save(NOW)
    again = RunHistory(str(path))
    assert again.load(NOW) == ""
    doc = build([entry(spec_of())], records=again.records, facts=again.facts)
    assert rule_of(doc, "r")["runs"][0]["version"] == 0


@pytest.mark.parametrize("bad", ["3", 0, -1, True, 2.5])
def test_a_record_with_a_malformed_version_marks_the_file_as_not_what_the_plugin_wrote(tmp_path, bad):
    h = RunHistory(str(tmp_path / "h.json"))
    h.ingest_all([("r", "R", [trace()], None)], aware_for)
    h.records[0]["spec_version"] = bad
    h.save(NOW)
    assert "not valid" in RunHistory(str(tmp_path / "h.json")).load(NOW)


def test_the_number_for_a_text_comes_from_the_cached_listing(tmp_path):
    store, versions = make_versions(tmp_path)
    keep(store, spec_of(), 1)
    keep(store, spec_of(name="B"), 2)
    assert versions.number_for("r", text_of(spec_of())) == 1
    assert versions.number_for("r", text_of(spec_of(name="B"))) == 2
    assert versions.number_for("r", "never saved") is None


def test_the_number_for_a_text_is_none_when_the_listing_fails():
    def broken(_rule):
        raise VersionError("nope")

    assert DashboardVersions(broken).number_for("r", "x") is None


def test_a_run_row_in_a_rule_carries_its_version():
    rec = compact_trace(trace().to_dict(), "R", spec_of(), version=3)
    rule = rule_of(build([entry(spec_of())], records=[rec]), "r")
    assert rule["runs"][0]["version"] == 3


# -- what is swallowed is said once ------------------------------------------------------------------------------------


def test_a_reporter_says_each_thing_once():
    said = []
    report = dashboard_detail.Reporter(said.append)
    for _ in range(3):
        report(("lead", "r"), "no lead for r")
    report(("lead", "s"), "no lead for s")
    assert said == ["no lead for r", "no lead for s"]


def test_a_spec_that_cannot_be_described_is_logged_once_across_many_builds():
    said = []
    report = dashboard_detail.Reporter(said.append)
    bad = spec_of(when=[{"nonsense": 1}])
    for _ in range(3):
        build_dashboard(snapshot=snapshot([entry(bad)]), view={"r": {"switch": "on", "summary": "", "problem": ""}},
                        names={}, records=[], now=NOW, running=True, plugin_version="9", report=report)
    assert len(said) == 2 and "'r'" in said[0]  # the lead, and the trigger summary
    assert any("lead" in m for m in said) and any("what starts" in m for m in said)


def test_a_failing_listing_is_logged_once_when_the_number_of_a_version_cannot_be_found():
    said = []

    def broken(_rule):
        raise VersionError("disk trouble")

    versions = DashboardVersions(broken, report=dashboard_detail.Reporter(said.append))
    for _ in range(3):
        assert versions.number_for("r", "x") is None
    assert len(said) == 1 and "disk trouble" in said[0] and "'r'" in said[0]


# -- a change only in plugin action settings is an ordinary changed line ---------------------------------------------


def action_spec(**props):
    return spec_of(then=[{"log": "first"}, {"plugin_action": {"plugin_id": "p", "action_id": "a", "props": props}}])


def test_a_change_only_in_a_setting_is_an_ordinary_changed_line_not_a_special_note(tmp_path):
    store, versions = make_versions(tmp_path)
    keep(store, action_spec(token="hunter2"), 1)
    keep(store, action_spec(token="swordfish"), 2)
    top = rule_of(build([entry(action_spec(token="swordfish"))], versions=versions), "r")["history"]["versions"][0]
    assert '-          "token": "hunter2"' in top["diff"] and '+          "token": "swordfish"' in top["diff"]
    assert top["diff_note"] == "" and "hidden" not in json.dumps(top)


def test_a_setting_changed_for_a_waiting_rule_is_in_what_changed(tmp_path):
    store, versions = make_versions(tmp_path)
    keep(store, action_spec(token="hunter2"), 1)
    current = action_spec(token="swordfish")
    keep(store, current, 2)
    change = rule_of(build([entry(current, "waiting")], versions=versions), "r")["pending_change"]
    assert change["kind"] == "previous" and change["diff"]
    assert '+          "token": "swordfish"' in change["diff"] and "only its layout" not in change["note"]
    assert "hidden" not in change["note"]


def test_a_changed_setting_beside_a_visible_change_shows_both(tmp_path):
    store, versions = make_versions(tmp_path)
    keep(store, action_spec(token="hunter2"), 1)
    keep(store, spec_of(name="Renamed", then=action_spec(token="swordfish")["then"]), 2)
    top = rule_of(build([entry(spec_of())], versions=versions), "r")["history"]["versions"][0]
    assert '+  "name": "Renamed",' in top["diff"] and '+          "token": "swordfish"' in top["diff"]


def test_a_setting_that_changed_in_two_steps_shows_both_lines(tmp_path):
    def two(a, b):
        act = lambda v: {"plugin_action": {"plugin_id": "p", "action_id": "a", "props": {"k": v}}}
        return spec_of(then=[act(a), {"log": "x"}, act(b)])

    store, versions = make_versions(tmp_path)
    keep(store, two("a1", "b1"), 1)
    keep(store, two("a2", "b2"), 2)
    top = rule_of(build([entry(two("a2", "b2"))], versions=versions), "r")["history"]["versions"][0]
    shown = [line for line in top["diff"] if line.startswith(("+", "-"))]
    assert [l[0] + l[1:].strip() for l in shown] == ['-"k": "a1"', '+"k": "a2"', '-"k": "b1"', '+"k": "b2"']


def test_a_true_layout_only_change_keeps_the_layout_message(tmp_path):
    store, versions = make_versions(tmp_path)
    keep(store, spec_of(), 1)
    keep(store, spec_of(), 2, text=json.dumps(spec_of()))  # the same rule, written without indentation
    top = rule_of(build([entry(spec_of())], versions=versions), "r")["history"]["versions"][0]
    assert top["diff"] == [] and "only its layout in the file" in top["diff_note"]


# -- a rule whose runs fell out of the capped history ------------------------------------------------------------------


def test_a_rule_with_a_last_run_but_no_runs_kept_carries_the_totals_that_say_so(tmp_path, monkeypatch):
    monkeypatch.setattr(run_history, "MAX_ACTED_PER_RULE", 0)  # no run is kept: each one ingested is dropped, and counted
    h = RunHistory(str(tmp_path / "h.json"))
    h.observe(["a", "b"], NOW)
    h.ingest_all([("a", "A", [trace("a", "ran", 0)], None)], aware_for)
    for minute in range(1, 6):
        h.ingest_all([("b", "B", [trace("b", "ran", minute)], None)], aware_for)
        h.ingest_all([("a" if minute % 2 else "b", "X", [], None)], aware_for)
    rule = rule_of(build([entry(spec_of("a", "A")), entry(spec_of("b", "B"))], records=h.records, facts=h.facts), "a")
    assert rule["runs"] == [] and rule["runs_total"] == 1 and rule["runs_kept"] == 0
    assert rule["last_run"] is not None and "no longer kept" in rule["runs_note"]


def test_a_run_seen_going_keeps_its_version_when_the_rule_is_removed_and_ingested_with_no_text(tmp_path):
    h = RunHistory(str(tmp_path / "h.json"))
    live = trace(outcome="running")
    h.ingest_all([("r", "R", [live], json.dumps(spec_of()))], aware_for, version_of=lambda rid, text: 3)
    live.outcome = "abandoned"
    h.ingest("r", "R", [live], None, aware_for)  # what the plugin does for a removed rule: no text, no lookup
    assert [r["spec_version"] for r in h.records] == [3]
    never_seen = trace(minute=5)
    h.ingest("r", "R", [never_seen], None, aware_for)
    assert "spec_version" not in h.records[-1]


# -- review round: a changed line longer than the diff shows ----------------------------------------------------------


def test_a_value_that_changes_only_past_the_line_limit_still_shows_what_changed():
    url = "https://hooks.example.invalid/" + "a" * 200
    old = {"plugin_action": {"plugin_id": "p", "action_id": "a", "props": {"url": url + "OLD"}}}
    new = {"plugin_action": {"plugin_id": "p", "action_id": "a", "props": {"url": url + "NEW"}}}
    block = dashboard_detail._diff_block(text_of(spec_of(then=[old])), text_of(spec_of(then=[new])), 1)
    minus = [l for l in block["diff"] if l.startswith("-") and "OLD" in l]
    plus = [l for l in block["diff"] if l.startswith("+") and "NEW" in l]
    assert len(minus) == len(plus) == 1 and "NEW" not in minus[0] and "OLD" not in plus[0]
    assert len(minus[0]) <= dashboard_detail.MAX_DIFF_TEXT + 2 and "\u2026" in minus[0]


def test_a_short_changed_value_is_rendered_exactly_as_it_was():
    lines, capped = dashboard_detail.diff_lines(['  "k": "a"'], ['  "k": "b"'])
    assert lines == ['@@ -1 +1 @@', '-  "k": "a"', '+  "k": "b"'] and capped == 0


def test_a_clipped_pair_that_still_reads_identically_says_so():
    pair = ["-" + "x" * 199 + "\u2026", "+" + "x" * 199 + "\u2026"]
    assert "get" in dashboard_detail._identical_pair_note(pair)
    assert dashboard_detail._identical_pair_note(["-a", "+b"]) == ""
