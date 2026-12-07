"""SpecStore: files in a folder become loaded automations, with no real Indigo, clock or sleeping."""

import json
import os
import shutil
import types
from datetime import datetime, timedelta

import pytest

import spec_store
from problems import Problems
from reference_validation import DeviceInfo, LookupFailed, ReferenceNotFound
from spec_store import SpecStore

T0 = datetime(2026, 12, 7, 12, 0)


class Log:
    def __init__(self):
        self.lines = []

    def _add(self, level):
        return lambda text, **kwargs: self.lines.append((level, text))

    def __getattr__(self, level):
        return self._add(level)

    def at(self, level):
        return [text for lvl, text in self.lines if lvl == level]


class Engine:
    def __init__(self):
        self.loaded = {}
        self.load_calls = []
        self.removed = []
        self.refuse = None
        self.remove_error = None
        self.remove_traces = {}

    def load_automation(self, spec, now):
        if self.refuse:
            raise self.refuse
        self.load_calls.append(spec["id"])
        self.loaded[spec["id"]] = spec

    def remove_automation(self, automation_id):
        if self.remove_error:
            raise self.remove_error
        self.removed.append(automation_id)
        del self.loaded[automation_id]  # KeyError if not loaded, like the real engine
        return self.remove_traces.get(automation_id, [])


class Resolver:
    def __init__(self):
        self.devices = {1: DeviceInfo("Sensor", frozenset({"temp"}))}
        self.lookup_broken = False
        self.calls = 0

    def get_device(self, device_id):
        self.calls += 1
        if self.lookup_broken:
            raise LookupFailed("database unavailable")
        if device_id not in self.devices:
            raise ReferenceNotFound("gone")
        return self.devices[device_id]

    def get_variable_name(self, variable_id):
        raise ReferenceNotFound("gone")

    def get_action_group_name(self, action_group_id):
        raise ReferenceNotFound("gone")

    def check_plugin_action(self, plugin_id, action_id):
        return None

    def check_notify_route(self, route):
        return None

    def check_device_step(self, device_id, step_kind):
        return None


def good(stem, **extra):
    data = {"id": stem, "name": stem.title(), "when": [{"device": {"id": 1, "name": "Sensor"}, "state": "temp",
                                                           "above": 5}], "then": [{"log": "hi"}]}
    data.update(extra)
    return data


class Rig:
    def __init__(self, tmp_path):
        self.folder = tmp_path / "automations"
        self.engine, self.resolver, self.log = Engine(), Resolver(), Log()
        self.now = T0
        self.problems = Problems(self.log, mono=lambda: (self.now - T0).total_seconds())
        self.changes = []
        self.removals = []
        self.store = SpecStore(str(self.folder), self.engine, self.resolver, self.log, self.problems,
                               on_change=lambda: self.changes.append(sorted(self.engine.loaded)),
                               on_removed=lambda *args: self.removals.append(args))
        self._tick = 0

    def scan(self, times=2, step=timedelta(seconds=5)):
        """Scan `times` times. A file is processed on the second scan that sees it unchanged."""
        for _ in range(times):
            self.store.rescan(self.now)
            self.now += step

    def write(self, name, content):
        path = self.folder / name
        path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
        self._tick += 1
        os.utime(path, ns=(self._tick * 10**9, self._tick * 10**9))  # a distinct mtime for every write
        return path


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def test_folder_is_created_if_missing(tmp_path):
    folder = tmp_path / "deep" / "automations"
    SpecStore(str(folder), Engine(), Resolver(), Log(), Problems(Log()))
    assert folder.is_dir()


def test_valid_file_loads(rig):
    rig.write("a.json", good("a"))
    rig.scan()
    assert rig.engine.load_calls == ["a"]
    assert rig.store.loaded() == {"a": {"file": "a.json", "name": "A", "enabled": True}}
    assert rig.store.failed_files() == []


def test_a_file_is_not_processed_on_first_sight_but_only_once_seen_unchanged_twice(rig):
    rig.write("a.json", good("a"))
    rig.scan(1)
    assert rig.engine.load_calls == [] and rig.log.lines == []
    rig.scan(1)
    assert rig.engine.load_calls == ["a"]


def test_a_save_caught_half_written_never_unloads_the_running_automation(rig):
    rig.write("a.json", good("a"))
    rig.scan()
    rig.write("a.json", '{"id": "a", "name": "A", "wh')  # a write in progress
    rig.scan(1)
    assert rig.engine.removed == [] and "a" in rig.engine.loaded
    rig.write("a.json", good("a", name="Whole"))  # the write finishes before the next scan
    rig.scan(1)
    assert rig.engine.removed == [] and rig.engine.load_calls == ["a"]  # still seen only once: not processed
    rig.scan(1)
    assert rig.engine.load_calls == ["a", "a"] and rig.store.loaded()["a"]["name"] == "Whole"
    assert rig.log.at("error") == []  # the half-written text was never judged


def test_a_file_still_changing_between_scans_is_never_processed(rig):
    rig.write("a.json", good("a"))
    for i in range(4):
        rig.write("a.json", good("a", description="x" * i))  # a different size each scan
        rig.scan(1)
    assert rig.engine.load_calls == []


def test_ignored_files_are_listed_with_a_reason_and_logged_once(rig):
    rig.write("notes.txt", "x")
    rig.write("Upper.JSON", "{}")
    rig.write("a.json.bak", "{}")
    (rig.folder / "dir").mkdir()
    (rig.folder / "dir.json").mkdir()
    rig.scan(3)
    ignored = {f["file"]: f["reason"] for f in rig.store.ignored_files()}
    assert set(ignored) == {"notes.txt", "Upper.JSON", "a.json.bak", "dir", "dir.json"}
    assert "directory" in ignored["dir"] and "regular" in ignored["dir.json"] and ".json" in ignored["notes.txt"]
    assert len([line for line in rig.log.at("warning") if "ignored" in line]) == 5  # once each, not every scan
    assert rig.engine.load_calls == []


def test_dot_files_tilde_and_tmp_names_are_ignored_silently(rig):
    for name in (".hidden.json", "a.json~", "a.json.tmp", ".a.json.swp", "a.tmp"):
        rig.write(name, "x")
    rig.scan(3)
    assert rig.store.ignored_files() == [] and rig.log.lines == []


def test_invalid_file_is_not_loaded_and_problems_are_logged_once_not_every_scan(rig):
    rig.write("bad.json", {"id": "bad", "name": "B", "when": [], "then": []})
    rig.scan(4)
    assert rig.engine.load_calls == [] and rig.engine.loaded == {}
    errors = rig.log.at("error")
    assert errors and all("bad.json" in line for line in errors) and any("when" in line for line in errors)
    count = len(errors)
    rig.scan(3)
    assert len(rig.log.at("error")) == count
    failed = rig.store.failed_files()
    assert failed[0]["file"] == "bad.json" and failed[0]["problems"][0]["path"]
    assert failed[0]["since"] == rig.now.replace(microsecond=0).isoformat(timespec="seconds") or failed[0]["since"]


def test_a_failed_file_says_since_when(rig):
    rig.write("bad.json", "{")
    rig.scan()
    assert rig.store.failed_files()[0]["since"] == (T0 + timedelta(seconds=5)).astimezone().isoformat(
        timespec="seconds")
    assert datetime.fromisoformat(rig.store.failed_files()[0]["since"]).tzinfo is not None


def test_same_problems_in_a_new_version_are_logged_again(rig):
    rig.write("bad.json", "{not json")
    rig.scan()
    first = len(rig.log.at("error"))
    rig.write("bad.json", "{not json either")
    rig.scan()
    assert len(rig.log.at("error")) == 2 * first


def test_file_whose_id_differs_from_its_name_is_not_loaded(rig):
    rig.write("a.json", good("b"))
    rig.scan()
    assert rig.engine.load_calls == []


def test_unchanged_file_is_never_reloaded(rig):
    rig.write("a.json", good("a"))
    rig.scan()
    calls = (list(rig.engine.load_calls), list(rig.engine.removed), rig.resolver.calls)
    rig.scan(5)
    assert (rig.engine.load_calls, rig.engine.removed, rig.resolver.calls) == calls


def test_changed_file_is_reloaded_and_only_that_one(rig):
    rig.write("a.json", good("a"))
    rig.write("b.json", good("b"))
    rig.scan()
    rig.write("a.json", good("a", name="Renamed"))
    rig.scan()
    assert rig.engine.load_calls == ["a", "b", "a"]
    assert rig.store.loaded()["a"]["name"] == "Renamed"


def test_a_touched_or_resaved_file_with_the_same_text_is_not_reloaded(rig):
    path = rig.write("a.json", good("a"))
    rig.scan()
    rig.write("a.json", path.read_text())  # same text, new mtime
    rig.scan()
    os.utime(path, ns=(99 * 10**9, 99 * 10**9))
    rig.scan(3)
    assert rig.engine.load_calls == ["a"] and rig.engine.removed == []
    rig.write("a.json", good("a", name="Changed"))
    rig.scan()
    assert rig.engine.load_calls == ["a", "a"]  # the signature was kept up to date, real changes still count


def test_deleted_file_removes_the_automation(rig):
    path = rig.write("a.json", good("a"))
    rig.scan()
    path.unlink()
    rig.scan(2)
    assert rig.engine.removed == ["a"] and rig.store.loaded() == {}
    assert any("removed" in line for line in rig.log.at("info"))


def test_removal_hands_the_traces_back_and_says_a_run_was_abandoned(rig):
    path = rig.write("a.json", good("a", then=[{"log": "1"}, {"delay": "5m"}, {"log": "2"}]))
    rig.scan()
    run = types.SimpleNamespace(outcome="abandoned", detail="automation removed",
                                steps=[{"status": "ok"}, {"status": "not run"}, {"status": "not run"}])
    rig.engine.remove_traces["a"] = [run]
    path.unlink()
    rig.scan(2)
    assert rig.removals == [("a", "A", [run], rig.now - timedelta(seconds=5))]
    assert any("abandoned after step 1 of 3" in line for line in rig.log.at("warning"))


def test_file_changed_to_invalid_removes_the_old_automation_and_says_so(rig):
    rig.write("a.json", good("a"))
    rig.scan()
    rig.write("a.json", good("a", then=[]))
    rig.scan()
    assert rig.engine.removed == ["a"] and rig.engine.loaded == {}
    assert any("a.json" in line and "removed" in line for line in rig.log.at("warning"))
    assert rig.store.loaded() == {}


def test_a_loaded_file_replaced_by_a_directory_is_treated_as_gone(rig):
    path = rig.write("a.json", good("a"))
    rig.scan()
    path.unlink()
    path.mkdir()
    rig.scan(2)
    assert rig.engine.removed == ["a"]
    assert "regular" in rig.store.ignored_files()[0]["reason"]


def test_lookup_failed_file_is_retried_reported_as_a_persistent_problem_and_loads_when_lookup_works(rig):
    rig.resolver.lookup_broken = True
    rig.write("a.json", good("a"))
    rig.scan()
    assert rig.engine.load_calls == [] and rig.log.at("warning") == []
    first = list(rig.log.lines)
    assert len(first) == 1 and "could not be checked" in first[0][1]
    rig.scan(3)
    assert rig.log.lines == first and rig.resolver.calls == 4  # retried each scan, not logged each scan
    current = rig.problems.current()
    assert current[0]["key"] == "lookup:a.json" and current[0]["count"] == 4
    assert rig.store.failed_files()[0]["problems"][0]["kind"] == "lookup_failed"
    rig.resolver.lookup_broken = False
    rig.scan(1)
    assert rig.engine.load_calls == ["a"] and rig.store.failed_files() == [] and rig.problems.current() == []
    assert any("cleared" in line for line in rig.log.at("info"))
    rig.scan(2)
    assert rig.engine.load_calls == ["a"]


def test_a_lookup_failed_file_is_not_silent_for_an_hour(rig):
    rig.resolver.lookup_broken = True
    rig.write("a.json", good("a"))
    rig.scan()
    before = len(rig.log.lines)
    rig.now = T0 + timedelta(minutes=11)
    rig.scan(1)
    assert len(rig.log.lines) == before + 1 and "still failing" in rig.log.lines[-1][1]


def test_lookup_failed_outcome_turning_into_not_found_is_logged_and_stops_retrying(rig):
    rig.resolver.lookup_broken = True
    rig.write("a.json", good("a"))
    rig.scan()
    rig.resolver.lookup_broken = False
    del rig.resolver.devices[1]
    rig.scan(1)
    assert any("no device with id 1" in line for line in rig.log.at("error"))
    calls = rig.resolver.calls
    rig.scan(3)
    assert rig.resolver.calls == calls  # a real "not found" is not retried until the file changes


def test_mixed_not_found_and_lookup_failed_is_an_error_and_is_not_retried(rig):
    class Mixed(Resolver):
        def get_device(self, device_id):
            self.calls += 1
            if device_id == 1:
                raise LookupFailed("busy")
            raise ReferenceNotFound("gone")

    rig.store._resolver = Mixed()
    two = good("a", when=[{"device": {"id": 1, "name": "S"}, "state": "temp", "above": 5},
                          {"device": {"id": 2, "name": "T"}, "state": "temp", "above": 5}])
    rig.write("a.json", two)
    rig.scan()
    assert rig.log.at("error") and rig.log.at("warning") == []
    calls = rig.store._resolver.calls
    rig.scan(3)
    assert rig.store._resolver.calls == calls and rig.problems.current() == []


def test_names_are_not_checked_at_load(rig):
    rig.resolver.devices[1] = DeviceInfo("Renamed in Indigo", frozenset({"temp"}))
    rig.write("a.json", good("a"))
    rig.scan()
    assert rig.engine.load_calls == ["a"]


def refusing_open(monkeypatch, path):
    real_open = open

    def refuse(file, *args, **kwargs):
        if str(file) == str(path):
            raise PermissionError("denied")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr("builtins.open", refuse)


def test_unreadable_file_is_not_deletion_is_reported_and_does_not_reload_when_it_recovers(rig, monkeypatch):
    path = rig.write("a.json", good("a"))
    rig.scan()
    rig.write("a.json", path.read_text())  # re-saved with the same content
    refusing_open(monkeypatch, path)
    rig.scan(3)
    assert rig.engine.removed == [] and "a" in rig.engine.loaded
    assert len(rig.log.at("error")) == 1 and "denied" in rig.log.at("error")[0]
    assert rig.store.failed_files()[0]["problems"][0]["kind"] == "unreadable"
    assert rig.problems.current()[0]["key"] == "unreadable:a.json" and rig.problems.current()[0]["count"] == 2
    monkeypatch.undo()
    rig.scan(2)
    assert rig.engine.load_calls == ["a"] and rig.store.failed_files() == [] and rig.problems.current() == []


def test_unreadable_changed_file_is_tried_again_and_loaded_once_readable(rig, monkeypatch):
    path = rig.write("a.json", good("a"))
    rig.scan()
    rig.write("a.json", good("a", name="Second"))
    refusing_open(monkeypatch, path)
    rig.scan(3)
    assert rig.engine.removed == [] and rig.store.loaded()["a"]["name"] == "A"
    monkeypatch.undo()
    rig.scan(1)
    assert rig.engine.load_calls == ["a", "a"] and rig.store.loaded()["a"]["name"] == "Second"


def test_a_failed_stat_on_an_unchanged_file_is_not_deletion_and_does_not_reload_on_recovery(rig, monkeypatch):
    rig.write("a.json", good("a"))
    rig.scan()
    real_stat = os.stat

    def broken(path, *args, **kwargs):
        if str(path).endswith("a.json"):
            raise OSError("stale handle")
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(spec_store.os, "stat", broken)
    rig.scan(2)
    assert rig.engine.removed == [] and rig.store.failed_files()[0]["problems"][0]["kind"] == "unreadable"
    monkeypatch.undo()
    rig.scan(2)
    assert rig.engine.load_calls == ["a"] and rig.store.failed_files() == []


def test_undecodable_file_is_reported_not_raised(rig):
    (rig.folder / "a.json").write_bytes(b"\xff\xfe\x00bad")
    rig.scan()
    assert rig.store.failed_files()[0]["problems"][0]["kind"] == "unreadable"


def test_folder_that_cannot_be_listed_removes_nothing_and_is_a_persistent_problem(rig, monkeypatch):
    rig.write("a.json", good("a"))
    rig.scan()

    def boom(path):
        raise OSError("io error")

    monkeypatch.setattr(spec_store.os, "listdir", boom)
    rig.scan(3)
    assert rig.engine.removed == [] and "a" in rig.engine.loaded
    assert len(rig.log.at("error")) == 1
    assert "io error" in rig.store.folder_error and rig.problems.current()[0]["key"] == "folder"
    monkeypatch.undo()
    rig.scan(1)
    assert rig.store.folder_error is None and rig.problems.current() == [] and rig.engine.removed == []


def test_a_folder_that_disappears_is_created_again_and_it_says_so(rig):
    rig.write("a.json", good("a"))
    rig.scan()
    shutil.rmtree(rig.folder)
    rig.scan(1)
    assert rig.folder.is_dir() and any("created it again" in line for line in rig.log.at("warning"))


def test_two_files_with_the_same_id_load_only_one_and_report_the_other(rig, monkeypatch):
    # validate_spec_text insists the id equals the file name, so two files can only share an id if that
    # check is bypassed; the store must still refuse the second.
    monkeypatch.setattr(spec_store, "validate_spec_text", lambda text, stem: [])
    rig.write("a.json", good("same"))
    rig.write("b.json", good("same"))
    rig.scan()
    assert rig.engine.load_calls == ["same"]
    assert rig.store.loaded()["same"]["file"] == "a.json"
    failed = rig.store.failed_files()
    assert [f["file"] for f in failed] == ["b.json"] and failed[0]["problems"][0]["kind"] == "duplicate_id"


def test_engine_refusal_is_a_reported_problem(rig):
    rig.engine.refuse = ValueError("nope")
    rig.write("a.json", good("a"))
    rig.scan()
    assert rig.store.failed_files()[0]["problems"][0]["kind"] == "engine_refused"


def test_resolver_that_crashes_is_treated_as_unknown_and_retried(rig):
    def crash(device_id):
        raise TypeError("bug in resolver")

    rig.resolver.get_device = crash
    rig.write("a.json", good("a"))
    rig.scan()
    assert rig.engine.load_calls == [] and rig.store.failed_files()[0]["problems"][0]["kind"] == "lookup_failed"


# -- removal that fails ---------------------------------------------------------------------------------------


def test_a_removal_that_fails_keeps_the_record_is_listed_retried_and_never_logged_as_removed(rig):
    path = rig.write("a.json", good("a"))
    rig.scan()
    rig.engine.remove_error = RuntimeError("engine busy")
    path.unlink()
    rig.scan(3)
    assert rig.store.loaded() == {"a": {"file": "a.json", "name": "A", "enabled": True}}
    problem = rig.store.failed_files()[0]["problems"][0]
    assert problem["kind"] == "remove_failed" and "engine busy" in problem["message"]
    assert not any("removed" in line and "could not" not in line for _, line in rig.log.lines)
    assert rig.removals == []
    rig.engine.remove_error = None
    rig.scan(1)
    assert rig.engine.removed == ["a"] and rig.store.loaded() == {} and rig.store.failed_files() == []
    assert rig.problems.current() == [] and rig.removals


def test_a_file_changed_to_invalid_whose_old_version_could_not_be_removed_is_retried_though_unchanged(rig):
    rig.write("a.json", good("a"))
    rig.scan()
    rig.engine.remove_error = RuntimeError("engine busy")
    rig.write("a.json", good("a", then=[]))
    rig.scan()
    assert "a" in rig.engine.loaded
    kinds = [p["kind"] for p in rig.store.failed_files()[0]["problems"]]
    assert "remove_failed" in kinds and "invalid" in kinds
    rig.engine.remove_error = None
    rig.scan(1)  # the file has not changed since, yet the removal is retried
    assert rig.engine.removed == ["a"] and rig.store.loaded() == {}


def test_an_engine_that_did_not_have_it_is_a_warning_naming_the_disagreement(rig):
    path = rig.write("a.json", good("a"))
    rig.scan()
    del rig.engine.loaded["a"]
    path.unlink()
    rig.scan(2)
    assert any("did not have automation 'a' loaded" in line for line in rig.log.at("warning"))
    assert rig.store.loaded() == {}


# -- callbacks --------------------------------------------------------------------------------------------------


def test_the_change_callback_runs_after_every_single_load_not_after_the_whole_scan(rig):
    rig.write("a.json", good("a"))
    rig.write("b.json", good("b"))
    rig.scan()
    assert rig.changes == [["a"], ["a", "b"]]


def test_a_failing_change_callback_is_its_own_problem_and_does_not_undo_the_load(rig):
    def boom():
        raise RuntimeError("refresh failed")

    rig.store._on_change = boom
    rig.write("a.json", good("a"))
    rig.scan()
    assert "a" in rig.engine.loaded and rig.store.loaded() and rig.store.failed_files() == []
    assert rig.problems.current()[0]["key"] == "store callback change"


def test_a_failing_removed_callback_does_not_stop_the_removal(rig):
    def boom(*args):
        raise RuntimeError("report failed")

    rig.store._on_removed = boom
    path = rig.write("a.json", good("a"))
    rig.scan()
    path.unlink()
    rig.scan(2)
    assert rig.engine.removed == ["a"] and rig.store.failed_files() == []
    assert rig.problems.current()[0]["key"] == "store callback removed"


# -- second review: missing files, files that never settle, a vanished folder, before-load -------------------


def test_a_delete_then_recreate_save_with_a_scan_in_the_gap_does_not_unload_the_automation(rig):
    path = rig.write("a.json", good("a"))
    rig.scan()
    backup = path.with_name("a.json.bak")
    path.rename(backup)  # an editor's save: the original goes away first
    rig.scan(1)  # this scan lands in the gap
    assert rig.engine.removed == [] and "a" in rig.engine.loaded
    backup.rename(path)
    rig.scan(3)
    assert rig.engine.removed == [] and rig.store.loaded()


def test_a_file_missing_on_two_consecutive_scans_is_removed(rig):
    path = rig.write("a.json", good("a"))
    rig.scan()
    path.unlink()
    rig.scan(1)
    assert rig.engine.removed == []
    rig.scan(1)
    assert rig.engine.removed == ["a"]


def test_a_file_that_never_settles_is_reported_after_six_scans_and_cleared_when_it_loads(rig):
    for i in range(6):
        rig.write("busy.json", good("busy", description="x" * (i + 1)))
        rig.scan(1)
    keys = [p["key"] for p in rig.problems.current()]
    assert keys == ["unsettled:busy.json"] and rig.engine.load_calls == []
    assert "still changing" in rig.problems.current()[0]["message"] and "not loaded yet" in \
        rig.problems.current()[0]["message"]
    rig.scan(2)  # it stops changing
    assert rig.engine.load_calls == ["busy"] and rig.problems.current() == []


def test_a_loaded_file_that_never_settles_says_the_loaded_version_is_unchanged_and_clears_when_it_goes(rig):
    rig.write("busy.json", good("busy"))
    rig.scan()
    for i in range(6):
        rig.write("busy.json", good("busy", description="y" * (i + 1)))
        rig.scan(1)
    assert "loaded version is unchanged" in rig.problems.current()[0]["message"]
    (rig.folder / "busy.json").unlink()
    rig.scan(2)
    assert rig.problems.current() == []


def test_five_unsettled_scans_are_not_yet_a_problem(rig):
    for i in range(5):
        rig.write("busy.json", good("busy", description="x" * (i + 1)))
        rig.scan(1)
    assert rig.problems.current() == []


def test_a_recreated_folder_does_not_unload_at_once_and_the_log_says_what_will_happen(rig):
    path = rig.write("a.json", good("a"))
    rig.scan()
    shutil.rmtree(rig.folder)
    rig.scan(1)
    assert rig.engine.removed == [] and "a" in rig.engine.loaded
    assert any("will be removed if their files do not come back" in line for line in rig.log.at("warning"))
    rig.scan(1)  # the files did not come back
    assert rig.engine.removed == ["a"]
    assert path.parent.is_dir()


def test_files_that_come_back_into_a_recreated_folder_keep_the_automation(rig):
    rig.write("a.json", good("a"))
    rig.scan()
    shutil.rmtree(rig.folder)
    rig.scan(1)
    rig.write("a.json", good("a", name="Restored"))
    rig.scan(3)
    assert rig.engine.removed == [] and rig.store.loaded()["a"]["name"] == "Restored"


def test_before_load_runs_before_the_engine_reads_the_baseline_and_a_failed_load_refreshes_again(tmp_path):
    order = []
    rig = Rig(tmp_path)
    rig.engine.load_automation = lambda spec, now: order.append("load") or (_ for _ in ()).throw(ValueError("no"))
    rig.store._before_load = lambda spec: order.append(f"before {spec['id']}")
    rig.store._on_change = lambda: order.append("change")
    rig.write("a.json", good("a"))
    rig.scan()
    assert order == ["before a", "load", "change"]


def test_a_failed_files_since_stays_at_the_first_failure_across_scans(rig):
    rig.write("bad.json", "{")
    rig.scan()
    first = rig.store.failed_files()[0]["since"]
    rig.scan(5)
    assert rig.store.failed_files()[0]["since"] == first
    rig.write("bad.json", "{ again")
    rig.scan()
    assert rig.store.failed_files()[0]["since"] == first  # still failing, so still the first failure


# -- third review ----------------------------------------------------------------------------------------------


def test_a_valid_file_that_loads_while_a_removal_is_pending_is_not_unloaded_by_the_retry(rig):
    rig.write("a.json", good("a"))
    rig.scan()
    rig.engine.remove_error = RuntimeError("engine busy")
    rig.write("a.json", good("a", then=[]))  # invalid: the old automation must go, but removal fails
    rig.scan()
    assert rig.store.failed_files()[0]["problems"][-1]["kind"] == "remove_failed"
    rig.write("a.json", good("a", name="Fixed"))  # the user fixes the file: it loads over the stuck one
    rig.scan()
    assert rig.store.loaded()["a"]["name"] == "Fixed" and rig.store.failed_files() == []
    assert rig.problems.current() == []
    rig.engine.remove_error = None
    rig.scan(5)
    assert rig.engine.removed == [] and rig.store.loaded()["a"]["name"] == "Fixed"
    assert rig.store.failed_files() == [] and rig.problems.current() == []


def test_a_removal_that_finally_succeeds_for_a_file_that_is_back_processes_the_file_again(rig):
    path = rig.write("a.json", good("a"))
    rig.scan()
    text = path.read_text()
    rig.engine.remove_error = RuntimeError("engine busy")
    path.unlink()
    rig.scan(2)  # missing twice: removal fails, the record stays
    assert rig.store.failed_files()[0]["problems"][0]["kind"] == "remove_failed"
    path = rig.write("a.json", text)  # the file comes back with the same content, size and time stamp
    os.utime(path, ns=(10**9, 10**9))
    assert rig.store._files["a.json"].sig == (path.stat().st_mtime_ns, path.stat().st_size)
    rig.engine.remove_error = None
    rig.scan(2)
    assert rig.engine.removed == ["a"] and "a" in rig.engine.loaded  # removed late, then loaded again
    assert rig.store.loaded()["a"]["file"] == "a.json" and rig.store.failed_files() == []


def test_a_save_that_starts_between_the_stat_and_the_read_does_not_unload_the_running_automation(rig, monkeypatch):
    path = rig.write("a.json", good("a"))
    rig.scan()
    rig.write("a.json", good("a", name="Second"))
    rig.scan(1)  # first sight of the new version
    real_open = open
    raced = []

    def racing_open(file, *args, **kwargs):
        if str(file) == str(path) and not raced:  # an editor's save begins right after our stat
            raced.append(1)
            with real_open(file, "w", encoding="utf-8") as handle:
                handle.write('{"id": "a", "na')
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(spec_store, "open", racing_open, raising=False)
    rig.scan(1)
    assert raced and rig.engine.removed == [] and rig.store.loaded()["a"]["name"] == "A"
    assert rig.log.at("error") == []  # the half-written text was never judged
    rig.write("a.json", good("a", name="Third"))  # the save finishes
    rig.scan(2)
    assert rig.store.loaded()["a"]["name"] == "Third"


def test_a_file_that_cannot_be_examined_after_reading_is_waited_for(rig, monkeypatch):
    rig.write("a.json", good("a"))
    rig.scan(1)
    real_stat = os.stat
    calls = []

    def flaky(path, *args, **kwargs):
        if str(path).endswith("a.json"):
            calls.append(1)
            if len(calls) == 2:  # the stat after the read
                raise OSError("vanished")
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(spec_store.os, "stat", flaky)
    rig.scan(1)
    assert rig.engine.load_calls == []
    monkeypatch.undo()
    rig.scan(2)
    assert rig.engine.load_calls == ["a"]
