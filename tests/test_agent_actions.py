"""The read-only agent actions: what they return, that they answer from a snapshot, and that they fail honestly."""

import dataclasses
import json
import os
import types
import xml.etree.ElementTree as ET

import pytest

import agent_actions
import plugin as plugin_module
from bridge_check import assert_bridge_safe, assert_envelope
from test_plugin import PLUGIN_ID, T0, advance, clock, plugin, settle, variable_spec, write_spec  # noqa: F401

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
    assert first["file"] == "123.json" and first["enabled"] is True and first["tripped"] is False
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
    assert_envelope(reply, False)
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


def test_actions_xml_declares_the_five_hidden_actions_with_their_callbacks_and_help():
    tree = ET.parse(os.path.join(BUNDLE, "Actions.xml"))
    actions = {a.get("id"): a for a in tree.getroot().findall("Action")}
    assert set(actions) == {"spec_reference", "list", "get", "traces", "validate"}
    declared = {"get": {"id"}, "traces": {"id", "limit"}, "validate": {"spec"}}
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
