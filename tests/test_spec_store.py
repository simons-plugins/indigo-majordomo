"""SpecStore: files in a folder become loaded automations, with no real Indigo, clock or sleeping."""

import json
import os
from datetime import datetime

import pytest

import spec_store
from reference_validation import DeviceInfo, LookupFailed, ReferenceNotFound
from spec_store import SpecStore

NOW = datetime(2026, 12, 7, 12, 0)


class Log:
    def __init__(self):
        self.lines = []

    def _add(self, level):
        return lambda text: self.lines.append((level, text))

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

    def load_automation(self, spec, now):
        if self.refuse:
            raise self.refuse
        self.load_calls.append(spec["id"])
        self.loaded[spec["id"]] = spec

    def remove_automation(self, automation_id):
        self.removed.append(automation_id)
        del self.loaded[automation_id]  # KeyError if not loaded, like the real engine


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


def good(stem, **extra):
    data = {"id": stem, "name": stem.title(), "when": [{"device": {"id": 1, "name": "Sensor"}, "state": "temp",
                                                           "above": 5}], "then": [{"log": "hi"}]}
    data.update(extra)
    return data


class Rig:
    def __init__(self, tmp_path):
        self.folder = tmp_path / "automations"
        self.engine, self.resolver, self.log = Engine(), Resolver(), Log()
        self.runs = 0
        self.store = SpecStore(str(self.folder), self.engine, self.resolver, self._run, self.log)
        self._tick = 0

    def _run(self, fn):
        self.runs += 1
        return fn(NOW)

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
    SpecStore(str(folder), Engine(), Resolver(), lambda fn: fn(NOW), Log())
    assert folder.is_dir()


def test_valid_file_loads(rig):
    rig.write("a.json", good("a"))
    rig.store.rescan()
    assert rig.engine.load_calls == ["a"]
    assert rig.store.loaded() == {"a": {"file": "a.json", "name": "A", "enabled": True}}
    assert rig.store.failed_files() == []


def test_non_json_hidden_and_directories_are_ignored(rig):
    rig.write("notes.txt", "x")
    rig.write(".hidden.json", "{")
    (rig.folder / "dir.json").mkdir()
    rig.store.rescan()
    assert rig.engine.load_calls == [] and rig.log.lines == []


def test_invalid_file_is_not_loaded_and_problems_are_logged_once_not_every_scan(rig):
    rig.write("bad.json", {"id": "bad", "name": "B", "when": [], "then": []})
    for _ in range(3):
        rig.store.rescan()
    assert rig.engine.load_calls == [] and rig.engine.loaded == {}
    errors = rig.log.at("error")
    assert errors and all("bad.json" in line for line in errors)
    assert any("when" in line for line in errors)
    count = len(errors)
    rig.store.rescan()
    assert len(rig.log.at("error")) == count
    failed = rig.store.failed_files()
    assert failed[0]["file"] == "bad.json" and failed[0]["problems"][0]["path"]


def test_same_problems_in_a_new_version_are_logged_again(rig):
    rig.write("bad.json", "{not json")
    rig.store.rescan()
    first = len(rig.log.at("error"))
    rig.write("bad.json", "{not json either")
    rig.store.rescan()
    assert len(rig.log.at("error")) == 2 * first


def test_file_whose_id_differs_from_its_name_is_not_loaded(rig):
    rig.write("a.json", good("b"))
    rig.store.rescan()
    assert rig.engine.load_calls == []


def test_unchanged_file_is_never_reloaded(rig):
    rig.write("a.json", good("a"))
    rig.store.rescan()
    runs = rig.runs
    for _ in range(5):
        rig.store.rescan()
    assert rig.engine.load_calls == ["a"] and rig.runs == runs  # the engine was not touched at all


def test_changed_file_is_reloaded_and_only_that_one(rig):
    rig.write("a.json", good("a"))
    rig.write("b.json", good("b"))
    rig.store.rescan()
    rig.write("a.json", good("a", name="Renamed"))
    rig.store.rescan()
    assert rig.engine.load_calls == ["a", "b", "a"]
    assert rig.store.loaded()["a"]["name"] == "Renamed"


def test_deleted_file_removes_the_automation(rig):
    path = rig.write("a.json", good("a"))
    rig.store.rescan()
    path.unlink()
    rig.store.rescan()
    assert rig.engine.removed == ["a"] and rig.store.loaded() == {}
    assert any("removed" in line for line in rig.log.at("info"))


def test_file_changed_to_invalid_removes_the_old_automation_and_says_so(rig):
    rig.write("a.json", good("a"))
    rig.store.rescan()
    rig.write("a.json", good("a", then=[]))
    rig.store.rescan()
    assert rig.engine.removed == ["a"] and rig.engine.loaded == {}
    assert any("a.json" in line and "removed" in line for line in rig.log.at("warning"))
    assert rig.store.loaded() == {}


def test_lookup_failed_file_is_retried_without_new_logs_and_loads_once_lookup_works(rig):
    rig.resolver.lookup_broken = True
    rig.write("a.json", good("a"))
    rig.store.rescan()
    logged = list(rig.log.lines)
    assert rig.engine.load_calls == [] and len(rig.log.at("warning")) == 1 and rig.log.at("error") == []
    rig.store.rescan()
    rig.store.rescan()
    assert rig.log.lines == logged and rig.resolver.calls == 3  # retried each scan, not logged again
    assert rig.store.failed_files()[0]["problems"][0]["kind"] == "lookup_failed"
    rig.resolver.lookup_broken = False
    rig.store.rescan()
    assert rig.engine.load_calls == ["a"] and rig.store.failed_files() == []
    rig.store.rescan()
    assert rig.engine.load_calls == ["a"]


def test_lookup_failed_outcome_turning_into_not_found_is_logged_and_stops_retrying(rig):
    rig.resolver.lookup_broken = True
    rig.write("a.json", good("a"))
    rig.store.rescan()
    rig.resolver.lookup_broken = False
    del rig.resolver.devices[1]
    rig.store.rescan()
    assert any("no device with id 1" in line for line in rig.log.at("error"))
    calls = rig.resolver.calls
    rig.store.rescan()
    assert rig.resolver.calls == calls  # a real "not found" is not retried until the file changes


def test_names_are_not_checked_at_load(rig):
    rig.resolver.devices[1] = DeviceInfo("Renamed in Indigo", frozenset({"temp"}))
    rig.write("a.json", good("a"))
    rig.store.rescan()
    assert rig.engine.load_calls == ["a"]


def test_unreadable_file_is_not_treated_as_deletion_and_is_retried(rig, monkeypatch):
    path = rig.write("a.json", good("a"))
    rig.store.rescan()
    rig.write("a.json", good("a", name="Second"))
    real_open = open

    def refuse(file, *args, **kwargs):
        if str(file) == str(path):
            raise PermissionError("denied")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr("builtins.open", refuse)
    rig.store.rescan()
    rig.store.rescan()
    assert rig.engine.removed == [] and "a" in rig.engine.loaded
    assert len(rig.log.at("error")) == 1 and "denied" in rig.log.at("error")[0]
    assert rig.store.failed_files()[0]["problems"][0]["kind"] == "unreadable"
    monkeypatch.undo()
    rig.store.rescan()
    assert rig.engine.load_calls == ["a", "a"] and rig.store.loaded()["a"]["name"] == "Second"
    assert rig.store.failed_files() == []


def test_undecodable_file_is_reported_not_raised(rig):
    (rig.folder / "a.json").write_bytes(b"\xff\xfe\x00bad")
    rig.store.rescan()
    assert rig.store.failed_files()[0]["problems"][0]["kind"] == "unreadable"


def test_folder_that_cannot_be_listed_removes_nothing(rig, monkeypatch):
    rig.write("a.json", good("a"))
    rig.store.rescan()

    def boom(path):
        raise OSError("io error")

    monkeypatch.setattr(spec_store.os, "listdir", boom)
    rig.store.rescan()
    rig.store.rescan()
    assert rig.engine.removed == [] and "a" in rig.engine.loaded
    assert len(rig.log.at("error")) == 1


def test_two_files_with_the_same_id_load_only_one_and_report_the_other(rig, monkeypatch):
    # validate_spec_text insists the id equals the file name, so two files can only share an id if that
    # check is bypassed; the store must still refuse the second.
    monkeypatch.setattr(spec_store, "validate_spec_text", lambda text, stem: [])
    rig.write("a.json", good("same"))
    rig.write("b.json", good("same"))
    rig.store.rescan()
    assert rig.engine.load_calls == ["same"]
    assert rig.store.loaded()["same"]["file"] == "a.json"
    failed = rig.store.failed_files()
    assert [f["file"] for f in failed] == ["b.json"] and failed[0]["problems"][0]["kind"] == "duplicate_id"


def test_engine_refusal_is_a_reported_problem(rig):
    rig.engine.refuse = ValueError("nope")
    rig.write("a.json", good("a"))
    rig.store.rescan()
    assert rig.store.failed_files()[0]["problems"][0]["kind"] == "engine_refused"


def test_resolver_that_crashes_is_treated_as_unknown_and_retried(rig):
    def crash(device_id):
        raise TypeError("bug in resolver")

    rig.resolver.get_device = crash
    rig.write("a.json", good("a"))
    rig.store.rescan()
    assert rig.engine.load_calls == [] and rig.store.failed_files()[0]["problems"][0]["kind"] == "lookup_failed"
