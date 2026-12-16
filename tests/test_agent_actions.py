"""The read-only agent actions: what they return, that they answer from a snapshot, and that they fail honestly."""

import dataclasses
import json
import os
import types
import xml.etree.ElementTree as ET
from datetime import datetime

import pytest

import agent_actions
import plugin as plugin_module
from bridge_check import assert_bridge_safe, assert_envelope
from test_plugin import (PLUGIN_ID, T0, advance, block_replace, clock, error_records, in_versions, plugin,  # noqa: F401
                         settle, variable_spec, write_spec)

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
BUNDLE = os.path.join(ROOT, "Majordomo.indigoPlugin", "Contents", "Server Plugin")


class Explodes:
    """Stands in for the engine or the store: touching it at all is the failure."""

    def __getattr__(self, name):
        raise AssertionError(f"an action callback touched {name!r}")


def props(indigo, **kwargs):
    return types.SimpleNamespace(props=indigo.Dict(kwargs))


def call(plugin, indigo, name, **kwargs):
    method = getattr(plugin, f"action_{name}")
    return method(props(indigo, **kwargs))


@pytest.fixture
def loaded(plugin, indigo, clock):
    """A running plugin with automations `123` (a numeric id) and `a`, and a first snapshot published."""
    indigo.add_variable(9, "v", "x")
    indigo.add_device(5, "Lamp", on=False)
    write_spec(plugin, "123", variable_spec("123"))
    write_spec(plugin, "a", variable_spec("a"))
    settle(plugin, clock)
    return plugin


# -- spec_reference ---------------------------------------------------------------------------------------


def test_the_bundled_spec_reference_is_the_docs_copy():
    with open(os.path.join(ROOT, "docs", "spec-reference.md"), "rb") as docs:
        with open(os.path.join(BUNDLE, "spec-reference.md"), "rb") as bundled:
            assert docs.read() == bundled.read(), (
                "the copy in the bundle differs from docs/spec-reference.md (the source): "
                "cp docs/spec-reference.md 'Majordomo.indigoPlugin/Contents/Server Plugin/spec-reference.md'")


def test_spec_reference_returns_the_text(loaded, indigo):
    reply = assert_envelope(call(loaded, indigo, "spec_reference"), True)
    with open(os.path.join(ROOT, "docs", "spec-reference.md"), encoding="utf-8") as docs:
        assert reply["text"] == docs.read()
    assert reply["format"] == "markdown" and reply["pluginVersion"]


def test_spec_reference_that_cannot_be_read_is_a_failure_not_empty_text(indigo, tmp_path):
    indigo.server.install_folder = str(tmp_path)
    p = plugin_module.Plugin(PLUGIN_ID, "Majordomo", "2026.2.0", {})
    p.pluginFolderPath = str(tmp_path / "nowhere.indigoPlugin")
    assert p.startup() is None
    reply = assert_envelope(call(p, indigo, "spec_reference"), False)
    assert reply["text"] == "" and "could not read the spec reference" in reply["error"]
    assert any(r["key"] == "spec reference" for r in p.problems.current())


# -- before there is a snapshot ----------------------------------------------------------------------------


@pytest.mark.parametrize("name, extra", [("list", {}), ("get", {"id": "a"}), ("traces", {"id": "a"})])
def test_no_snapshot_yet_is_said_not_answered_with_nothing(plugin, indigo, name, extra):
    assert plugin._snapshot is None
    reply = assert_envelope(call(plugin, indigo, name, **extra), False)
    assert "first snapshot" in reply["error"] and "not an empty list" in reply["error"]


def test_a_plugin_that_failed_to_start_answers_with_a_failure(indigo, tmp_path):
    (tmp_path / "Preferences").write_text("a file, not a folder")
    indigo.server.install_folder = str(tmp_path)
    p = plugin_module.Plugin(PLUGIN_ID, "Majordomo", "2026.2.0", {})
    assert p.startup()
    for name in ("spec_reference", "list", "get", "traces", "validate"):
        assert "still starting, or failed to start" in assert_envelope(call(p, indigo, name), False)["error"]


# -- list ----------------------------------------------------------------------------------------------------


def test_list_returns_every_automation_as_an_object_with_fixed_letter_keys(loaded, indigo):
    reply = assert_envelope(call(loaded, indigo, "list"), True)
    assert [a["id"] for a in reply["automations"]] == ["123", "a"] and reply["count"] == 2
    first = reply["automations"][0]
    assert first["file"] == "123.json" and "enabled" not in first and first["tripped"] is False
    assert first["lastProblem"] == {"outcome": "", "detail": "", "when": ""} and first["error"] == ""
    assert reply["snapshotAt"] and reply["stale"] is False and reply["folder"].endswith("automations")


def test_list_reports_a_failed_file_with_its_problems_and_ignored_files(loaded, indigo, clock):
    write_spec(loaded, "bad", {"id": "bad"})
    with open(os.path.join(loaded.store.folder, "notes.txt"), "w") as handle:
        handle.write("x")
    settle(loaded, clock)
    reply = assert_envelope(call(loaded, indigo, "list"), True)
    assert reply["failedFileCount"] == 1 and reply["failedFiles"][0]["file"] == "bad.json"
    assert {"path", "kind", "message"} == set(reply["failedFiles"][0]["problems"][0])
    assert [i["file"] for i in reply["ignoredFiles"]] == ["notes.txt"]


def test_list_carries_the_plugins_current_problems(loaded, indigo, clock):
    loaded.problems.failed("something", "something is wrong", clock())
    advance(loaded, clock, 1)
    reply = assert_envelope(call(loaded, indigo, "list"), True)
    assert reply["problems"][0]["key"] == "something" and reply["problemCount"] == 1


def test_list_shows_the_last_trace_and_last_problem(loaded, indigo, clock):
    indigo.variables[9].value = "y"
    loaded.variableUpdated(types.SimpleNamespace(id=9, value="x"), types.SimpleNamespace(id=9, value="y"))
    advance(loaded, clock, 1)
    first = call(loaded, indigo, "list")["automations"][0]
    assert first["lastTrace"]["outcome"] == "ran" and first["lastTrace"]["when"] and first["kept"] == 1


def test_an_automation_that_cannot_be_read_is_listed_with_an_error_and_the_others_survive(loaded, indigo, clock):
    real = loaded.engine.summary

    def summary(auto_id):
        if auto_id == "a":
            raise RuntimeError("boom")
        return real(auto_id)

    loaded.engine.summary = summary
    advance(loaded, clock, 1)
    reply = assert_envelope(call(loaded, indigo, "list"), True)
    by_id = {a["id"]: a for a in reply["automations"]}
    assert "boom" in by_id["a"]["error"] and by_id["123"]["error"] == ""
    assert "boom" in assert_envelope(call(loaded, indigo, "get", id="a"), False)["error"]


# -- get -----------------------------------------------------------------------------------------------------


def test_get_returns_the_spec_as_loaded_its_file_and_summary(loaded, indigo):
    reply = assert_envelope(call(loaded, indigo, "get", id="a"), True)
    with open(os.path.join(loaded.store.folder, "a.json"), encoding="utf-8") as handle:
        assert reply["specJson"] == handle.read()
    assert json.loads(reply["specJson"])["id"] == "a"
    assert reply["file"] == "a.json" and reply["name"] == "A" and reply["summary"]["kept"] == 0
    assert "enabled" not in reply  # the spec field is retired: the reply has no always-true key either


def test_get_an_unknown_id_is_a_failure_that_names_the_loaded_ids(loaded, indigo):
    reply = assert_envelope(call(loaded, indigo, "get", id="nope"), False)
    assert "'nope'" in reply["error"] and "123, a" in reply["error"] and "list action" in reply["error"]
    assert reply["specJson"] == "" and reply["id"] == ""


@pytest.mark.parametrize("kwargs, fragment", [({}, "missing prop 'id'"), ({"id": ""}, "missing prop 'id'"),
                                              ({"idd": "a"}, "props received: ['idd']"),
                                              ({"id": 5}, "must be text")])
def test_get_a_bad_call_says_how_to_fix_it(loaded, indigo, kwargs, fragment):
    assert fragment in assert_envelope(call(loaded, indigo, "get", **kwargs), False)["error"]


# -- traces --------------------------------------------------------------------------------------------------


def fire(plugin, clock, value):
    plugin.variableUpdated(types.SimpleNamespace(id=9, value="old"), types.SimpleNamespace(id=9, value=value))
    advance(plugin, clock, 1)


def test_traces_are_newest_first_as_json_text_in_one_key(loaded, indigo, clock):
    for value in ("1", "2", "3"):
        fire(loaded, clock, value)
    reply = assert_envelope(call(loaded, indigo, "traces", id="a"), True)
    traces = json.loads(reply["tracesJson"])
    assert reply["total"] == 3 and reply["returned"] == 3
    assert [t["fired_by"]["new"] for t in traces] == ["3", "2", "1"]
    assert traces[0]["automation_id"] == "a" and "steps" in traces[0]


@pytest.mark.parametrize("limit, returned", [(2, 2), ("2", 2), (" 1 ", 1), (50, 3)])
def test_traces_limit(loaded, indigo, clock, limit, returned):
    for value in ("1", "2", "3"):
        fire(loaded, clock, value)
    reply = assert_envelope(call(loaded, indigo, "traces", id="a", limit=limit), True)
    assert reply["returned"] == returned and len(json.loads(reply["tracesJson"])) == returned


@pytest.mark.parametrize("limit", [0, 51, -1, "x", "1.5", True, 2.5])
def test_traces_a_bad_limit_is_refused_not_clamped(loaded, indigo, limit):
    reply = assert_envelope(call(loaded, indigo, "traces", id="a", limit=limit), False)
    assert "'limit'" in reply["error"]


def test_traces_of_an_unknown_id_fail_and_of_a_quiet_automation_are_an_honest_empty(loaded, indigo):
    assert_envelope(call(loaded, indigo, "traces", id="nope"), False)
    reply = assert_envelope(call(loaded, indigo, "traces", id="a"), True)
    assert reply["tracesJson"] == "[]" and reply["total"] == 0


# -- validate ------------------------------------------------------------------------------------------------


def spec_text(**changes):
    spec = variable_spec("fresh")
    spec.update(changes)
    return json.dumps(spec)


def test_validate_a_good_spec(loaded, indigo):
    reply = assert_envelope(call(loaded, indigo, "validate", spec=spec_text()), True)
    assert reply["valid"] is True and reply["referencesChecked"] is True and reply["problems"] == []


def test_validate_reports_every_structural_problem_and_says_references_were_not_checked(loaded, indigo):
    reply = assert_envelope(call(loaded, indigo, "validate", spec=json.dumps({"id": "x", "bogus": 1})), True)
    assert reply["valid"] is False and reply["referencesChecked"] is False and reply["problemCount"] >= 2
    assert all(set(p) == {"path", "kind", "message"} for p in reply["problems"])


def test_validate_a_reference_to_something_missing(loaded, indigo):
    spec = variable_spec("fresh", var_id=77)
    reply = assert_envelope(call(loaded, indigo, "validate", spec=json.dumps(spec)), True)
    assert reply["valid"] is False and reply["referencesChecked"] is True
    assert [p["kind"] for p in reply["problems"]] == ["not_found"]


def test_validate_a_name_that_differs_is_a_problem(loaded, indigo):
    spec = variable_spec("fresh")
    spec["when"][0]["variable"]["name"] = "wrong"
    reply = call(loaded, indigo, "validate", spec=json.dumps(spec))
    assert [p["kind"] for p in reply["problems"]] == ["name_mismatch"]


def test_validate_a_lookup_that_fails_is_never_a_pass(loaded, indigo):
    indigo.variables.broken.add(9)
    reply = assert_envelope(call(loaded, indigo, "validate", spec=spec_text()), True)
    assert reply["valid"] is False and [p["kind"] for p in reply["problems"]] == ["lookup_failed"]
    assert "does not mean it is missing" in reply["problems"][0]["message"]


def test_validate_a_resolver_that_breaks_in_an_unclassified_way_is_never_a_pass(loaded, indigo):
    class Broken:
        def get_variable_name(self, variable_id):
            raise TypeError("unclassified")

    loaded._agent._resolver = Broken()
    reply = assert_envelope(call(loaded, indigo, "validate", spec=spec_text()), True)
    assert reply["valid"] is False and [p["kind"] for p in reply["problems"]] == ["lookup_failed"]


@pytest.mark.parametrize("spec, fragment", [("{not json", "not valid JSON"), ("", "missing prop 'spec'"),
                                            (None, "missing prop 'spec'")])
def test_validate_bad_json_or_a_missing_spec_is_a_failed_call(loaded, indigo, spec, fragment):
    kwargs = {} if spec is None else {"spec": spec}
    reply = assert_envelope(call(loaded, indigo, "validate", **kwargs), False)
    assert fragment in reply["error"] and reply["valid"] is False


def test_validate_a_spec_given_as_an_object_instead_of_text_is_refused(loaded, indigo):
    reply = assert_envelope(agent(loaded).run("validate", {"spec": variable_spec("fresh")}), False)
    assert "must be text" in reply["error"]


def agent(plugin):
    return plugin._agent


def test_validate_loads_nothing_saves_nothing_and_commands_nothing(loaded, indigo, clock):
    before = (sorted(loaded.store.loaded()), sorted(os.listdir(loaded.store.folder)))
    call(loaded, indigo, "validate", spec=spec_text())
    advance(loaded, clock, 6, 2)
    assert (sorted(loaded.store.loaded()), sorted(os.listdir(loaded.store.folder))) == before
    assert indigo.calls == [] and "fresh" not in loaded.engine._autos


# -- threading and the bridge ---------------------------------------------------------------------------------


def test_the_actions_answer_from_the_snapshot_and_never_touch_the_engine_or_the_store(loaded, indigo, clock):
    fire(loaded, clock, "1")
    loaded.engine, loaded.store = Explodes(), Explodes()
    for name, kwargs in [("spec_reference", {}), ("list", {}), ("get", {"id": "a"}), ("traces", {"id": "a"}),
                         ("validate", {"spec": spec_text()})]:
        assert_envelope(call(loaded, indigo, name, **kwargs), True)


def test_the_loop_republishes_when_something_changes(loaded, indigo, clock):
    assert call(loaded, indigo, "traces", id="a")["total"] == 0
    fire(loaded, clock, "1")
    assert call(loaded, indigo, "traces", id="a")["total"] == 1
    os.remove(os.path.join(loaded.store.folder, "a.json"))
    settle(loaded, clock)
    assert "'a'" in call(loaded, indigo, "get", id="a")["error"]


def test_a_snapshot_cannot_be_changed(loaded):
    snap = loaded._snapshot
    assert isinstance(snap.entries, tuple) and isinstance(snap.entries[0].traces, tuple)
    with pytest.raises(dataclasses.FrozenInstanceError):
        snap.entries = ()
    with pytest.raises(dataclasses.FrozenInstanceError):
        snap.entries[0].name = "x"


def test_a_snapshot_the_loop_stopped_refreshing_is_marked_stale(loaded, indigo, clock):
    clock.mono += 31
    reply = assert_envelope(call(loaded, indigo, "list"), True)
    assert reply["stale"] is True
    assert call(loaded, indigo, "get", id="a")["stale"] is True


def test_a_failed_publish_keeps_the_last_snapshot_and_is_a_problem(loaded, indigo, clock, monkeypatch):
    monkeypatch.setattr(plugin_module, "build_snapshot", lambda *a, **k: 1 / 0)
    loaded._snapshot_dirty = True
    advance(loaded, clock, 1)
    assert [a["id"] for a in call(loaded, indigo, "list")["automations"]] == ["123", "a"]
    assert any(p["key"] == "publishing the agent snapshot" for p in loaded.problems.current())


class Mistaken(agent_actions.AgentActions):
    def _list(self, props):
        return {"automations": {"123": {"name": "keyed by id"}}}


def test_a_reply_that_indigo_could_not_carry_becomes_a_failure_instead_of_a_hang(loaded):
    mistaken = Mistaken(lambda: loaded._snapshot, None, ("t", ""), lambda: 0.0, loaded.logger, "1")
    reply = mistaken.run("list", {})
    assert_envelope(reply, False, internal=True)
    assert "internal error" in reply["error"] and "'123'" in reply["error"]


@pytest.mark.parametrize("bad", [{"1": 1}, {"a_b": 1}, {"a": {"x y": 1}}, {"a": [{"9": 1}]}, {"a": None},
                                 {"a": (1,)}, {"a": float("nan")}, {"a": object()}, {1: 1}, {"a": "x\x00y"}])
def test_the_test_helper_rejects_what_indigo_would_refuse(bad):
    with pytest.raises(AssertionError):
        assert_bridge_safe(bad)


def test_the_plugins_own_check_rejects_the_same():
    for bad in [{"1": 1}, {"a_b": 1}, {"a": [{"9": 1}]}, {"a": None}, {"a": (1,)}, {"a": float("inf")}]:
        with pytest.raises(ValueError):
            agent_actions.check_bridge(bad)


def test_characters_xml_cannot_hold_are_replaced():
    assert agent_actions._clean({"a": ["x\x00y\x1fz", "ok\n\t"]}) == {"a": ["x�y�z", "ok\n\t"]}


def test_every_reply_is_one_object_with_the_same_keys_whether_it_succeeds_or_fails(loaded, indigo):
    for name, good, bad in [("spec_reference", {}, None), ("list", {}, None), ("get", {"id": "a"}, {"id": "x"}),
                            ("traces", {"id": "a"}, {"id": "x"}), ("validate", {"spec": spec_text()}, {})]:
        ok = call(loaded, indigo, name, **good)
        if bad is not None:
            assert set(call(loaded, indigo, name, **bad)) == set(ok)


# -- the declaration ---------------------------------------------------------------------------------------------


def test_actions_xml_declares_the_eleven_hidden_actions_with_their_callbacks_and_help():
    tree = ET.parse(os.path.join(BUNDLE, "Actions.xml"))
    actions = {a.get("id"): a for a in tree.getroot().findall("Action")}
    assert set(actions) == {"spec_reference", "list", "get", "traces", "validate", "explain", "versions", "apply",
                            "delete", "rollback", "remove_devices"}
    declared = {"get": {"id"}, "traces": {"id", "limit"}, "validate": {"spec"},
                "explain": {"id", "spec", "at", "assume"}, "versions": {"id", "number"}, "apply": {"spec", "reason"},
                "delete": {"id"}, "remove_devices": {"id"}, "rollback": {"id", "number", "reason"}}
    for action_id, el in actions.items():
        assert el.get("uiPath") == "hidden"  # the documented reserved value
        assert el.findtext("Name").strip()
        assert callable(getattr(plugin_module.Plugin, el.findtext("CallbackMethod")))
        fields = el.findall("ConfigUI/Field")
        assert any(f.get("type") == "label" and len(f.findtext("Label")) > 40 for f in fields)
        assert {f.get("id") for f in fields if f.get("type") != "label"} == declared.get(action_id, set())


def test_the_plugin_source_does_not_use___file__():
    for name in os.listdir(BUNDLE):
        if name.endswith(".py"):
            with open(os.path.join(BUNDLE, name), encoding="utf-8") as handle:
                assert "__file__" not in handle.read(), name


# == fix round: loading, what validate skipped, history start, snapshot cost, bridge text, mutants =============


def start_with_files(indigo, tmp_path, clock, stems=("porch", "hall")):
    indigo.server.install_folder = str(tmp_path)
    folder = tmp_path / "Preferences" / "Plugins" / PLUGIN_ID / "automations"
    folder.mkdir(parents=True)
    indigo.add_variable(9, "v", "x")
    for stem in stems:
        (folder / f"{stem}.json").write_text(json.dumps(variable_spec(stem)))
    p = plugin_module.Plugin(PLUGIN_ID, "Majordomo", "2026.2.0", {"startMode": "on", "changeMode": "keep"})
    p._clock, p._mono = clock, clock.monotonic
    assert p.startup() is None
    return p


def test_list_get_and_traces_do_not_answer_empty_while_files_are_still_loading(indigo, tmp_path, clock):
    p = start_with_files(indigo, tmp_path, clock)
    advance(p, clock, 0.2)  # the first pass: both files seen, neither loaded yet
    for name, kwargs in [("list", {}), ("get", {"id": "porch"}), ("traces", {"id": "porch"})]:
        reply = assert_envelope(call(p, indigo, name, **kwargs), False)
        assert "still loading 2 files; try again in a few seconds" in reply["error"], name
    assert agent_actions_pending(p) == ["hall.json", "porch.json"]
    advance(p, clock, 5)  # the scan that finds them unchanged loads them
    reply = assert_envelope(call(p, indigo, "list"), True)
    assert reply["count"] == 2 and reply["pendingFileCount"] == 0 and reply["pendingFiles"] == []


def agent_actions_pending(p):
    return p.store.pending_files()


def test_one_file_is_said_in_the_singular(indigo, tmp_path, clock):
    p = start_with_files(indigo, tmp_path, clock, ("porch",))
    advance(p, clock, 0.2)
    assert "still loading 1 file;" in call(p, indigo, "list")["error"]


def test_a_file_pending_after_the_first_complete_scan_is_listed_and_does_not_fail_the_call(loaded, indigo, clock):
    write_spec(loaded, "b", variable_spec("b"))
    advance(loaded, clock, 5)  # first sight of b.json only
    reply = assert_envelope(call(loaded, indigo, "list"), True)
    assert reply["pendingFileCount"] == 1 and reply["pendingFiles"] == [{"file": "b.json"}]
    assert [a["id"] for a in reply["automations"]] == ["123", "a"]
    assert_envelope(call(loaded, indigo, "get", id="a"), True)
    advance(loaded, clock, 5)
    assert call(loaded, indigo, "list")["pendingFileCount"] == 0


def test_a_file_that_never_settles_does_not_hold_the_first_scan_open_forever(indigo, tmp_path, clock):
    p = start_with_files(indigo, tmp_path, clock, ("porch",))
    path = os.path.join(p.store.folder, "porch.json")
    for i in range(8):  # rewritten with a different size before every scan
        with open(path, "w") as handle:
            handle.write(json.dumps(variable_spec("porch")) + " " * i)
        advance(p, clock, 5)
    assert p.store.first_scan_complete
    assert_envelope(call(p, indigo, "list"), True)


def test_an_unlistable_folder_with_nothing_loaded_is_a_failure_naming_it(indigo, tmp_path, clock, monkeypatch):
    indigo.server.install_folder = str(tmp_path)
    folder = tmp_path / "Preferences" / "Plugins" / PLUGIN_ID / "automations"
    folder.mkdir(parents=True)
    real = os.listdir

    def listdir(path="."):
        if str(path) == str(folder):
            raise PermissionError("denied")
        return real(path)

    monkeypatch.setattr(os, "listdir", listdir)
    p = plugin_module.Plugin(PLUGIN_ID, "Majordomo", "2026.2.0", {})
    p._clock, p._mono = clock, clock.monotonic
    assert p.startup() is None
    advance(p, clock, 5, 2)
    reply = assert_envelope(call(p, indigo, "list"), False)
    assert "cannot be listed" in reply["error"] and "denied" in reply["error"] and str(folder) in reply["error"]


def test_a_folder_that_cannot_be_listed_later_still_answers_with_what_is_loaded(loaded, indigo, clock, monkeypatch):
    real = os.listdir
    monkeypatch.setattr(os, "listdir", lambda path=".": (_ for _ in ()).throw(OSError("gone"))
                        if str(path) == loaded.store.folder else real(path))
    advance(loaded, clock, 5)
    reply = assert_envelope(call(loaded, indigo, "list"), True)
    assert reply["count"] == 2 and "gone" in reply["folderError"]


# -- validate: what it did not check ---------------------------------------------------------------------


def plugin_action_spec(**action):
    step = {"plugin_action": dict({"plugin_id": "com.x.y", "action_id": "noSuchAction"}, **action)}
    return variable_spec("fresh", then=[{"log": "first"}, step])


def test_validate_says_a_plugin_actions_id_and_props_were_not_checked(loaded, indigo):
    from conftest import FakePlugin
    indigo.server.plugins["com.x.y"] = FakePlugin(installed=True, enabled=True)
    spec = plugin_action_spec(props={"a": 1})
    reply = assert_envelope(call(loaded, indigo, "validate", spec=json.dumps(spec)), True)
    assert reply["valid"] is True and reply["referencesChecked"] is True
    assert [n["path"] for n in reply["notChecked"]] == ["then[1].plugin_action.action_id",
                                                        "then[1].plugin_action.props",
                                                        "then[1].plugin_action.props"]
    assert all(set(n) == {"path", "reason"} and n["reason"] for n in reply["notChecked"])
    assert reply["notChecked"][0]["reason"] == (
        "the plugin's Actions.xml could not be read (the plugin reports no folder for its files), so whether action "
        "'noSuchAction' exists is not checked")


def test_validate_a_spec_with_nothing_skipped_has_an_empty_not_checked(loaded, indigo):
    reply = call(loaded, indigo, "validate", spec=spec_text())
    assert reply["notChecked"] == []


def test_validate_says_when_no_reference_was_checked_at_all(loaded, indigo):
    reply = call(loaded, indigo, "validate", spec=json.dumps({"id": "x", "bogus": 1}))
    assert [n["path"] for n in reply["notChecked"]] == ["(document)"]


def test_validate_says_whether_it_replaces_a_loaded_automation_and_the_file_name(loaded, indigo):
    fresh = assert_envelope(call(loaded, indigo, "validate", spec=spec_text()), True)
    assert fresh["replaces"] is False and fresh["fileName"] == "fresh.json"
    same = call(loaded, indigo, "validate", spec=json.dumps(variable_spec("a")))
    assert same["replaces"] is True and same["fileName"] == "a.json"
    bad_id = call(loaded, indigo, "validate", spec=json.dumps(dict(variable_spec("x"), id="../x")))
    assert bad_id["replaces"] is False and bad_id["fileName"] == ""


def test_validate_does_not_claim_replaces_false_when_it_cannot_know(plugin, indigo):
    indigo.add_variable(9, "v", "x")
    assert plugin._snapshot is None
    reply = assert_envelope(call(plugin, indigo, "validate", spec=spec_text()), True)
    assert reply["replaces"] is False and "id" in [n["path"] for n in reply["notChecked"]]
    assert reply["fileName"] == "fresh.json"


def test_actions_xml_does_not_claim_validate_checks_a_plugin_actions_id():
    el = next(a for a in ET.parse(os.path.join(BUNDLE, "Actions.xml")).getroot() if a.get("id") == "validate")
    label = " ".join(f.findtext("Label") for f in el.findall("ConfigUI/Field") if f.get("type") == "label")
    assert "notChecked" in label and "action_id" in label and "replaces" in label


# -- history start and plugin start ------------------------------------------------------------------------


def test_replies_carry_loaded_at_and_started_at(loaded, indigo, clock):
    listed = assert_envelope(call(loaded, indigo, "list"), True)
    assert listed["startedAt"].startswith("2026-12-07T12:00:00")
    assert listed["automations"][0]["loadedAt"].startswith("2026-12-07T12:00:1")
    for name in ("get", "traces"):
        reply = call(loaded, indigo, name, id="a")
        assert reply["loadedAt"] == listed["automations"][1]["loadedAt"] and reply["startedAt"] == listed["startedAt"]


def test_a_replacement_keeps_loaded_at_and_a_file_that_stopped_loading_starts_a_new_history(loaded, indigo, clock):
    first = call(loaded, indigo, "get", id="a")["loadedAt"]
    write_spec(loaded, "a", dict(variable_spec("a"), name="Renamed"))
    settle(loaded, clock)
    assert call(loaded, indigo, "get", id="a")["name"] == "Renamed"
    assert call(loaded, indigo, "get", id="a")["loadedAt"] == first
    write_spec(loaded, "a", {"id": "a"})  # no longer loads: its history ends
    settle(loaded, clock)
    write_spec(loaded, "a", variable_spec("a"))
    settle(loaded, clock)
    assert call(loaded, indigo, "get", id="a")["loadedAt"] > first


# -- snapshot cost -----------------------------------------------------------------------------------------


class FakeStore:
    folder, folder_error, first_scan_complete = "/x", None, True

    def __init__(self, ids):
        self.ids = ids

    def loaded(self):
        return {i: {"file": i + ".json", "name": i} for i in self.ids}

    def loaded_texts(self):
        return {i: "{}" for i in self.ids}

    def loaded_times(self):
        return {i: "2026-12-07T12:00:00+00:00" for i in self.ids}

    def failed_files(self):
        return []

    def ignored_files(self):
        return []

    def pending_files(self):
        return []


class FakeEngine:
    def __init__(self, traces):
        self.by_id = traces

    def summary(self, auto_id):
        return {"kept": len(self.by_id[auto_id]), "dropped": {}, "last_problem": None, "tripped": False}

    def traces(self, auto_id):
        return list(self.by_id[auto_id])


def make_trace(auto_id, outcome):
    from engine_trace import Trace
    trace = Trace(auto_id, T0, {"kind": "variable", "variable": 9}, [{"log": "x"}])
    trace.outcome = outcome
    return trace


def build(store, engine, cache, problems=None):
    import agent_snapshot
    return agent_snapshot.build_snapshot(store, engine, problems or types.SimpleNamespace(current=lambda: []), T0,
                                         0.0, 0, "v", "start", cache)


def test_a_second_build_serialises_only_new_and_live_traces(monkeypatch):
    import agent_snapshot
    calls = []
    real = agent_snapshot._dumps
    monkeypatch.setattr(agent_snapshot, "_dumps", lambda *a, **k: calls.append(a) or real(*a, **k))
    done = [make_trace("a", "ran") for _ in range(5)]
    live = make_trace("a", "running")
    engine, cache = FakeEngine({"a": done + [live]}), agent_snapshot.TraceTexts()
    build(FakeStore(["a"]), engine, cache)
    assert len(calls) == 6
    calls.clear()
    build(FakeStore(["a"]), engine, cache)
    assert len(calls) == 1  # only the running one
    live.outcome = "ran"
    calls.clear()
    snap = build(FakeStore(["a"]), engine, cache)
    assert len(calls) == 1  # it finished: serialised once more, then cached
    engine.by_id["a"].append(make_trace("a", "queued"))
    calls.clear()
    build(FakeStore(["a"]), engine, cache)
    build(FakeStore(["a"]), engine, cache)
    assert len(calls) == 2  # a queued trace is never cached
    assert len(snap.entries[0].traces) == 6


def test_the_cache_never_serves_a_trace_that_changed_while_it_was_running(monkeypatch):
    import agent_snapshot
    live = make_trace("a", "running")
    engine, cache = FakeEngine({"a": [live]}), agent_snapshot.TraceTexts()
    before = build(FakeStore(["a"]), engine, cache).entries[0].traces[0]
    live.steps[0]["status"] = "ok"
    live.outcome = "ran"
    after = build(FakeStore(["a"]), engine, cache).entries[0].traces[0]
    assert json.loads(before)["outcome"] == "running" and json.loads(after)["outcome"] == "ran"
    assert json.loads(after)["steps"][0]["status"] == "ok"


def test_the_cache_does_not_keep_traces_alive():
    import gc
    import agent_snapshot
    trace = make_trace("a", "ran")
    cache = agent_snapshot.TraceTexts()
    cache.text(trace)
    assert len(cache) == 1
    del trace
    gc.collect()
    assert len(cache) == 0


def test_an_event_alone_does_not_rebuild_the_snapshot_before_the_next_second(loaded, indigo, clock):
    loaded._next_snapshot = loaded._mono() + 100
    loaded.variableUpdated(types.SimpleNamespace(id=9, value="old"), types.SimpleNamespace(id=9, value="1"))
    advance(loaded, clock, 0.2)
    assert call(loaded, indigo, "traces", id="a")["total"] == 0  # the cadence is one second, not every event
    loaded._next_snapshot = 0
    advance(loaded, clock, 0.2)
    assert call(loaded, indigo, "traces", id="a")["total"] == 1


def test_a_file_loading_or_going_publishes_at_once(loaded, indigo, clock):
    loaded._next_snapshot = loaded._mono() + 1000
    write_spec(loaded, "late", variable_spec("late"))
    advance(loaded, clock, 5, 2)
    loaded._next_snapshot = loaded._mono() + 1000  # nothing but the dirty flag can publish from here
    assert "late" in [a["id"] for a in call(loaded, indigo, "list")["automations"]]
    os.remove(os.path.join(loaded.store.folder, "late.json"))
    loaded._next_snapshot = loaded._mono() + 1000
    advance(loaded, clock, 5, 2)
    assert "late" not in [a["id"] for a in call(loaded, indigo, "list")["automations"]]


def test_a_problem_appearing_or_going_publishes_at_once(loaded, indigo, clock):
    loaded._next_snapshot = loaded._mono() + 1000
    loaded.problems.failed("late problem", "it broke", clock())
    advance(loaded, clock, 0.2)
    assert call(loaded, indigo, "list")["problemCount"] == 1
    loaded._next_snapshot = loaded._mono() + 1000
    loaded.problems.resolved("late problem", clock())
    advance(loaded, clock, 0.2)
    assert call(loaded, indigo, "list")["problemCount"] == 0


# -- bridge text -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("bad", ["x\x00y", "a\x1fb", "a\ud800b", "a￾b"])
def test_the_plugins_own_check_rejects_text_xml_cannot_hold(bad):
    with pytest.raises(ValueError):
        agent_actions.check_bridge({"a": [bad]})


def test_a_control_character_in_a_name_is_replaced_in_list_and_get(loaded, indigo, clock):
    write_spec(loaded, "b", dict(variable_spec("b"), name="B\u0001\u001bx"))
    settle(loaded, clock)
    listed = assert_envelope(call(loaded, indigo, "list"), True)
    assert [a["name"] for a in listed["automations"] if a["id"] == "b"] == ["B��x"]
    got = assert_envelope(call(loaded, indigo, "get", id="b"), True)
    assert got["name"] == "B��x"
    assert "\\u0001" in got["specJson"]  # the file text itself holds only the escape, which is carried as it is


# -- mutants: what the summary says --------------------------------------------------------------------------


def test_last_trace_is_the_newest_firing(loaded, indigo, clock):
    for value in ("1", "2", "3"):
        fire(loaded, clock, value)
        clock.move(10)
    newest = json.loads(call(loaded, indigo, "traces", id="a", limit=1)["tracesJson"])[0]
    summary = call(loaded, indigo, "get", id="a")["summary"]
    assert summary["lastTrace"]["when"] == newest["when"]
    oldest = json.loads(call(loaded, indigo, "traces", id="a")["tracesJson"])[-1]
    assert oldest["when"] != newest["when"]


def test_last_problem_and_tripped_after_a_failing_step_and_a_tripped_breaker(loaded, indigo, clock):
    indigo.add_device(5, "Lamp", kind="relay", onState=False)
    step = {"device": {"id": 5, "name": "Lamp"}, "turn": "on"}
    write_spec(loaded, "bad", variable_spec("bad", then=[step]))
    settle(loaded, clock)
    indigo.fail["device.turnOn"] = RuntimeError("the lamp refused")
    fire(loaded, clock, "1")
    advance(loaded, clock, 1)
    entry = next(a for a in call(loaded, indigo, "list")["automations"] if a["id"] == "bad")
    assert entry["lastProblem"]["outcome"] == "failed" and entry["lastProblem"]["when"]
    assert entry["lastTrace"]["outcome"] == "failed" and entry["tripped"] is False
    indigo.fail.clear()
    for i in range(40):  # past the runaway limit within one minute
        fire(loaded, clock, f"v{i}")
    entry = next(a for a in call(loaded, indigo, "list")["automations"] if a["id"] == "123")
    assert entry["tripped"] is True and entry["lastProblem"]["outcome"] == "tripped"
    assert call(loaded, indigo, "get", id="123")["summary"]["tripped"] is True


def test_dropped_counts_what_fell_off_after_more_than_fifty_firings(loaded, indigo, clock):
    for i in range(55):
        fire(loaded, clock, str(i))
        clock.move(5)  # stay under the runaway limit
    summary = call(loaded, indigo, "get", id="a")["summary"]
    assert summary["kept"] == 50 and summary["dropped"] == [{"outcome": "ran", "count": 5}]
    assert call(loaded, indigo, "traces", id="a")["total"] == 50


def test_the_unknown_id_message_caps_the_ids_it_lists(plugin, indigo, clock):
    indigo.add_variable(9, "v", "x")
    for i in range(22):
        write_spec(plugin, f"auto-{i:02d}", variable_spec(f"auto-{i:02d}"))
    settle(plugin, clock)
    error = call(plugin, indigo, "get", id="nope")["error"]
    assert "auto-19" in error and "auto-20" not in error and "and 2 more" in error


def test_the_unknown_id_message_points_at_failed_files_only_when_there_are_some(loaded, indigo, clock):
    assert "failed to load" not in call(loaded, indigo, "get", id="nope")["error"]
    write_spec(loaded, "broken", {"id": "broken"})
    settle(loaded, clock)
    assert "see failedFiles in the list action" in call(loaded, indigo, "get", id="nope")["error"]


@pytest.mark.parametrize("content", ["", "  \n"])
def test_an_empty_spec_reference_file_is_a_failure(tmp_path, content):
    folder = tmp_path / "Contents" / "Server Plugin"
    folder.mkdir(parents=True)
    (folder / "spec-reference.md").write_text(content)
    text, error = agent_actions.read_spec_reference(str(tmp_path))
    assert text == "" and "is empty" in error
    assert agent_actions.read_spec_reference(None)[1]


# -- small things ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("limit", ["9" * 5000, "1234", "٥", "1" * 4], ids=["huge", "four", "unicode", "ones"])
def test_a_limit_text_that_is_too_long_is_refused_cleanly(loaded, indigo, limit):
    reply = assert_envelope(call(loaded, indigo, "traces", id="a", limit=limit), False)
    assert "'limit'" in reply["error"] and "internal error" not in reply["error"]


def test_bad_json_is_not_described_as_not_valid_json_twice(loaded, indigo):
    error = call(loaded, indigo, "validate", spec="{not json")["error"]
    assert error.count("not valid JSON") == 1


def test_validate_looks_each_reference_up_once_per_call(loaded, indigo):
    class Counting:
        def __init__(self):
            self.calls = []

        def get_variable_name(self, variable_id):
            self.calls.append(("variable", variable_id))
            return "v"

        def check_notify_route(self, route):
            self.calls.append(("route", route))

    counting = Counting()
    loaded._agent._resolver = counting
    spec = variable_spec("fresh", then=[{"notify": {"message": "m", "via": "log"}}] * 3)
    spec["when"] = [{"variable": {"id": 9, "name": "v"}, "changes": True},
                    {"variable": {"id": 9, "name": "v"}, "above": 3}]
    reply = call(loaded, indigo, "validate", spec=json.dumps(spec))
    assert reply["valid"] is True
    assert sorted(counting.calls) == [("route", "log"), ("variable", 9)]


def test_validate_does_not_cache_across_calls(loaded, indigo):
    indigo.variables.broken.add(9)
    assert call(loaded, indigo, "validate", spec=spec_text())["valid"] is False
    indigo.variables.broken.clear()
    assert call(loaded, indigo, "validate", spec=spec_text())["valid"] is True


def test_a_spec_over_256_kilobytes_is_refused_with_a_clear_message(loaded, indigo):
    reply = assert_envelope(call(loaded, indigo, "validate", spec=" " * (256 * 1024 + 1)), False)
    assert "256" in reply["error"] and "too large" in reply["error"]
    assert_envelope(call(loaded, indigo, "validate", spec=spec_text() + " " * 1000), True)


def test_contributing_describes_the_dict_reply_rule():
    with open(os.path.join(ROOT, "CONTRIBUTING.md"), encoding="utf-8") as handle:
        text = " ".join(handle.read().split())
    assert "must return a string, number, bool or `None`" not in text
    assert "letters-only" in text


# -- versions ------------------------------------------------------------------------------------------------


def edit_rule(plugin, clock, stem, log):
    write_spec(plugin, stem, variable_spec(stem, then=[{"log": log}]))
    settle(plugin, clock)


def test_versions_lists_the_kept_versions_newest_first_and_marks_the_one_loaded(loaded, indigo, clock):
    edit_rule(loaded, clock, "a", "second")
    reply = assert_envelope(call(loaded, indigo, "versions", id="a"), True)
    assert reply["id"] == "a" and reply["loaded"] is True and reply["count"] == 2 and reply["currentNumber"] == 2
    assert [v["number"] for v in reply["versions"]] == [2, 1]
    newest = reply["versions"][0]
    assert set(newest) == {"number", "savedAt", "source", "reason", "size", "current"}
    assert newest["source"] == "file" and newest["reason"] == "" and newest["current"] is True
    assert reply["versions"][1]["current"] is False and newest["size"] > 0
    assert reply["number"] == 0 and reply["specJson"] == "" and reply["unreadable"] == [] and reply["note"] == ""
    assert datetime.fromisoformat(newest["savedAt"]).utcoffset() is not None


def test_versions_works_for_a_numeric_id_which_is_only_ever_a_value(loaded, indigo):
    reply = assert_envelope(call(loaded, indigo, "versions", id="123"), True)
    assert reply["id"] == "123" and reply["versions"][0]["number"] == 1


def test_versions_with_a_number_returns_that_versions_spec_text(loaded, indigo, clock):
    edit_rule(loaded, clock, "a", "second")
    reply = assert_envelope(call(loaded, indigo, "versions", id="a", number="1"), True)
    assert reply["number"] == 1 and json.loads(reply["specJson"])["then"] == [{"log": "a ran"}]
    assert [v["number"] for v in reply["versions"]] == [2, 1]
    reply = assert_envelope(call(loaded, indigo, "versions", id="a", number=2), True)
    assert json.loads(reply["specJson"])["then"] == [{"log": "second"}]


def test_versions_never_calls_the_engine_or_the_store(loaded, indigo):
    loaded.engine, loaded.store = Explodes(), Explodes()
    assert_envelope(call(loaded, indigo, "versions", id="a"), True)
    assert_envelope(call(loaded, indigo, "versions", id="a", number="1"), True)


def test_versions_of_a_deleted_rule_are_still_listed(loaded, indigo, clock):
    os.remove(os.path.join(loaded.store.folder, "a.json"))
    advance(loaded, clock, 5, 2)
    assert "no automation" in call(loaded, indigo, "get", id="a")["error"]
    reply = assert_envelope(call(loaded, indigo, "versions", id="a"), True)
    assert reply["loaded"] is False and reply["currentNumber"] == 0 and reply["count"] == 1
    assert "not loaded" in reply["note"] and "deleted" in reply["note"]
    assert json.loads(call(loaded, indigo, "versions", id="a", number=1)["specJson"])["id"] == "a"


def test_an_id_with_no_versions_that_is_not_loaded_is_a_failure_not_an_empty_list(loaded, indigo):
    reply = assert_envelope(call(loaded, indigo, "versions", id="nope"), False)
    assert "nope" in reply["error"] and "no kept versions" in reply["error"] and reply["versions"] == []


@pytest.mark.parametrize("bad", ["../x", "a/b", "A", "/etc/passwd", "a b", "..", "-a"])
def test_a_bad_id_is_refused_before_the_disk_is_touched(loaded, indigo, tmp_path, bad):
    import spec_versions
    (tmp_path / "blocker").write_text("not a folder")
    loaded._agent._kept = spec_versions.SpecVersions(str(tmp_path / "blocker" / "versions"))
    reply = assert_envelope(call(loaded, indigo, "versions", id=bad), False)
    assert "not a valid automation id" in reply["error"]


def test_a_missing_id_says_what_to_pass(loaded, indigo):
    assert "missing prop 'id'" in assert_envelope(call(loaded, indigo, "versions"), False)["error"]


def test_a_loaded_rule_whose_version_could_not_be_saved_says_why_not_a_bare_empty_list(plugin, indigo, clock,
                                                                                       monkeypatch):
    block_replace(monkeypatch)
    indigo.add_variable(9, "v", "x")
    write_spec(plugin, "a", variable_spec("a"))
    settle(plugin, clock)
    reply = assert_envelope(call(plugin, indigo, "versions", id="a"), True)
    assert reply["loaded"] is True and reply["count"] == 0 and reply["versions"] == []
    assert "No space left" in reply["note"] and "No version" in reply["note"]


def test_a_loaded_rule_with_no_versions_and_no_known_reason_still_says_so(loaded, indigo):
    import shutil
    shutil.rmtree(os.path.join(loaded._prefs_folder, "versions"))
    reply = assert_envelope(call(loaded, indigo, "versions", id="a"), True)
    assert reply["count"] == 0 and "No version" in reply["note"]


def test_an_unreadable_version_is_reported_in_the_reply(loaded, indigo, clock):
    edit_rule(loaded, clock, "a", "second")
    path = os.path.join(loaded._prefs_folder, "versions", "a", "000001.json")
    with open(path, "w") as handle:
        handle.write("{ not json")
    reply = assert_envelope(call(loaded, indigo, "versions", id="a"), True)
    assert reply["unreadableCount"] == 1 and reply["unreadable"][0]["file"] == "000001.json"
    assert "not valid JSON" in reply["unreadable"][0]["reason"] and reply["count"] == 1
    failed = assert_envelope(call(loaded, indigo, "versions", id="a", number=1), False)
    assert "not valid JSON" in failed["error"]


def test_a_version_that_does_not_exist_names_the_numbers_that_do(loaded, indigo):
    reply = assert_envelope(call(loaded, indigo, "versions", id="a", number="9"), False)
    assert "no version 9" in reply["error"] and "1" in reply["error"]


@pytest.mark.parametrize("bad", ["0", "abc", "-1", "1.5", "1234567890", " ", True])
def test_a_bad_number_is_refused_before_any_disk_access(loaded, indigo, bad):
    loaded._agent._kept = Explodes()  # any touch of the version store fails the test
    reply = assert_envelope(call(loaded, indigo, "versions", id="a", number=bad), False)
    assert "prop 'number' must be a whole number of 1 or more" in reply["error"]


def test_an_empty_number_means_not_given(loaded, indigo):
    reply = assert_envelope(call(loaded, indigo, "versions", id="a", number=""), True)
    assert reply["number"] == 0 and reply["specJson"] == ""


def test_a_version_folder_that_cannot_be_listed_is_a_failure_not_an_empty_list(loaded, indigo, monkeypatch):
    import spec_versions

    real = os.listdir

    def cannot(path):
        if in_versions(path):
            raise PermissionError(13, "Permission denied", path)
        return real(path)

    monkeypatch.setattr(spec_versions.os, "listdir", cannot)
    assert "could not list" in assert_envelope(call(loaded, indigo, "versions", id="a"), False)["error"]


def test_versions_before_the_first_snapshot_is_a_failure(plugin, indigo):
    assert "first snapshot" in assert_envelope(call(plugin, indigo, "versions", id="a"), False)["error"]


def test_versions_is_declared_hidden_and_read_only_in_actions_xml():
    root = ET.parse(os.path.join(BUNDLE, "Actions.xml")).getroot()
    action = next(a for a in root.findall("Action") if a.get("id") == "versions")
    assert action.get("uiPath") == "hidden" and action.findtext("CallbackMethod") == "action_versions"
    assert {f.get("id") for f in action.iter("Field")} >= {"id", "number"}


# -- the fix round: replies that must not look complete when they are not -------------------------------------


def unkept_edit(plugin, indigo, clock, monkeypatch, stem="a", log="unkept"):
    block_replace(monkeypatch)
    edit_rule(plugin, clock, stem, log)


def test_a_loaded_text_newer_than_the_newest_kept_version_has_no_current_and_says_so(loaded, indigo, clock,
                                                                                     monkeypatch):
    unkept_edit(loaded, indigo, clock, monkeypatch)
    reply = assert_envelope(call(loaded, indigo, "versions", id="a"), True)
    assert reply["currentNumber"] == 0 and [v["number"] for v in reply["versions"]] == [1]
    assert not any(v["current"] for v in reply["versions"])
    assert "newer than the newest kept version" in reply["note"] and "No space left" in reply["note"]


def test_an_entry_that_could_not_be_read_is_a_failed_call_not_a_loaded_rule_with_no_current(loaded, indigo):
    snap = loaded._snapshot
    entries = tuple(dataclasses.replace(e, error="could not be read just now", spec_text="") for e in snap.entries)
    loaded._snapshot = dataclasses.replace(snap, entries=entries)
    reply = assert_envelope(call(loaded, indigo, "versions", id="a"), False)
    assert "could not be read just now" in reply["error"] and "try again" in reply["error"]


def test_a_save_problem_reaches_the_reply_when_the_rule_is_deleted_after(loaded, indigo, clock, monkeypatch):
    unkept_edit(loaded, indigo, clock, monkeypatch)
    os.remove(os.path.join(loaded.store.folder, "a.json"))
    advance(loaded, clock, 5, 2)
    reply = assert_envelope(call(loaded, indigo, "versions", id="a"), True)
    assert reply["loaded"] is False and reply["count"] == 1
    assert "A newer text of it was not kept" in reply["note"] and "No space left" in reply["note"]


def test_a_rule_never_kept_and_not_loaded_is_told_its_versions_could_not_be_saved_not_to_check_the_id(
        loaded, indigo, clock, monkeypatch):
    block_replace(monkeypatch)
    edit_rule(loaded, clock, "fresh", "x")
    os.remove(os.path.join(loaded.store.folder, "fresh.json"))
    advance(loaded, clock, 5, 2)
    reply = assert_envelope(call(loaded, indigo, "versions", id="fresh"), False)
    assert "could not be saved" in reply["error"] and "No space left" in reply["error"]
    assert "Check the id" not in reply["error"]


def corrupt_first(plugin, auto_id="a"):
    with open(os.path.join(plugin._prefs_folder, "versions", auto_id, "000001.json"), "w") as handle:
        handle.write("{ not json")


def test_a_loaded_text_that_may_be_an_unreadable_version_is_not_called_unsaved(loaded, indigo):
    corrupt_first(loaded)
    reply = assert_envelope(call(loaded, indigo, "versions", id="a"), True)
    assert reply["count"] == 0 and reply["unreadableCount"] == 1 and reply["currentNumber"] == 0
    assert "may be one of the unreadable" in reply["note"] and "No version of this automation has been saved" \
        not in reply["note"]


def test_a_deleted_rule_whose_only_version_is_unreadable_succeeds_and_does_not_promise_restoring(loaded, indigo,
                                                                                                 clock):
    corrupt_first(loaded)
    os.remove(os.path.join(loaded.store.folder, "a.json"))
    advance(loaded, clock, 5, 2)
    reply = assert_envelope(call(loaded, indigo, "versions", id="a"), True)
    assert reply["loaded"] is False and reply["unreadableCount"] == 1 and reply["count"] == 0
    assert "none of its kept version files can be read" in reply["note"]
    assert "so that one can be restored" not in reply["note"]


def test_a_prune_problem_is_in_the_note(loaded, indigo, clock):
    loaded.problems.failed("spec versions prune:a", "could not remove old version 000001.json", clock())
    advance(loaded, clock, 1)
    reply = assert_envelope(call(loaded, indigo, "versions", id="a"), True)
    assert "Old versions could not be removed: could not remove old version 000001.json" in reply["note"]


def test_a_plugin_without_a_version_store_says_the_versions_are_not_available(loaded, indigo):
    loaded._agent._kept = None
    reply = assert_envelope(call(loaded, indigo, "versions", id="a"), False)
    assert "not available" in reply["error"]
