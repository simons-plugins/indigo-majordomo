"""The `apply` and `delete` agent actions (ADR-0009): what they write, what they refuse, and how each can fail."""

import dataclasses
import json
import os
import shutil

import pytest

import agent_actions
import device_policy as dp
from bridge_check import assert_envelope
from test_agent_actions import Explodes, call, loaded  # noqa: F401
from test_plugin import (PLUGIN_ID, advance, block_replace, clock, plugin, settle, variable_spec,  # noqa: F401
                         write_spec)


def rule(rid="porch", device=5, name="Lamp", extra=None, **changes):
    data = {"id": rid, "name": rid.title(), "when": [{"variable": {"id": 9, "name": "v"}, "changes": True}],
            "then": [{"device": {"id": device, "name": name}, "turn": "on"}] + (extra or [])}
    data.update(changes)
    return json.dumps(data)


def folder(plugin):
    return plugin.store.folder


def files(plugin):
    return sorted(os.listdir(folder(plugin)))


def read(plugin, name):
    with open(os.path.join(folder(plugin), name), encoding="utf-8") as handle:
        return handle.read()


def kept(plugin, auto_id):
    return [(v.number, v.source, v.reason, v.text) for v in reversed(plugin._versions.list(auto_id).versions)]


def lock_device(indigo, dev_id=6, name="Back door"):
    dev = indigo.add_device(dev_id, name, "relay", onOffState=False)
    dev.subType = "Lock"
    return dev


# == apply: the writing ===========================================================================================


def test_a_new_rule_is_written_to_its_id_file_and_loads_with_a_version_from_the_agent(loaded, indigo, clock):
    text = rule()
    reply = assert_envelope(call(loaded, indigo, "apply", spec=text, reason="turn the lamp on"), True)
    assert reply["id"] == "porch" and reply["file"] == "porch.json" and reply["written"] is True
    assert reply["replaced"] is False and reply["valid"] is True and reply["problems"] == []
    assert read(loaded, "porch.json") == text
    assert not [f for f in files(loaded) if f.endswith(".tmp")]
    settle(loaded, clock)
    assert kept(loaded, "porch") == [(1, "apply", "turn the lamp on", text)]


def test_the_reply_does_not_guess_the_switch_and_says_the_rule_is_not_switched_on(loaded, indigo):
    reply = assert_envelope(call(loaded, indigo, "apply", spec=rule()), True)
    assert reply["switch"] == ""
    assert "not known yet" in reply["note"] and "does not switch" in reply["note"]
    assert "list" in reply["note"] and "failedFiles" in reply["note"]


def test_apply_never_switches_a_rule_device_on_and_a_rule_that_controls_devices_waits(plugin, indigo, clock):
    plugin.pluginPrefs.clear()  # the default settings: a new rule that controls devices starts off, waiting
    indigo.add_variable(9, "v", "x")
    indigo.add_device(5, "Lamp", onOffState=False)
    settle(plugin, clock)
    assert_envelope(call(plugin, indigo, "apply", spec=rule()), True)
    settle(plugin, clock)
    advance(plugin, clock, 1, 3)
    listed = call(plugin, indigo, "list")
    mine = next(a for a in listed["automations"] if a["id"] == "porch")
    assert mine["switch"] == "waiting"
    assert not [c for c in indigo.calls if c[0].startswith("device.turn")]
    assert not [w for w in indigo.state_writes if w[1] == ["onOffState"] and w[2][0]["value"] is True]


def test_a_changed_rule_is_written_to_its_existing_file_and_only_that_rule_reloads(loaded, indigo, clock):
    before = {a["id"]: a["loadedAt"] for a in call(loaded, indigo, "list")["automations"]}
    other = read(loaded, "123.json")
    text = json.dumps(variable_spec("a", then=[{"log": "second"}]))
    reply = assert_envelope(call(loaded, indigo, "apply", spec=text, reason="say second"), True)
    assert reply["replaced"] is True and reply["file"] == "a.json" and reply["written"] is True
    settle(loaded, clock)
    assert read(loaded, "123.json") == other
    assert [(n, s, r) for n, s, r, _t in kept(loaded, "a")] == [(1, "file", ""), (2, "apply", "say second")]
    assert json.loads(call(loaded, indigo, "get", id="a")["specJson"])["then"] == [{"log": "second"}]
    assert [m for m in loaded.engine.summary("123") if m] and call(loaded, indigo, "list")["count"] == 2
    assert before["123"] == call(loaded, indigo, "list")["automations"][0]["loadedAt"]


def test_text_identical_to_the_loaded_text_writes_nothing_and_says_so(loaded, indigo):
    text = call(loaded, indigo, "get", id="a")["specJson"]
    path = os.path.join(folder(loaded), "a.json")
    os.utime(path, ns=(1, 1))
    reply = assert_envelope(call(loaded, indigo, "apply", spec=text, reason="nothing"), True)
    assert reply["written"] is False and "identical" in reply["note"] and reply["replaced"] is True
    assert os.stat(path).st_mtime_ns == 1


def test_identical_text_is_still_written_when_the_file_on_disk_has_a_pending_edit(loaded, indigo, clock):
    text = call(loaded, indigo, "get", id="a")["specJson"]
    write_spec(loaded, "a", variable_spec("a", then=[{"log": "by hand"}]))
    advance(loaded, clock, 5, 1)  # the scan sees the edit, which is not processed yet
    assert "a.json" in call(loaded, indigo, "list")["pendingFiles"][0]["file"]
    reply = assert_envelope(call(loaded, indigo, "apply", spec=text), True)
    assert reply["written"] is True and read(loaded, "a.json") == text


# == apply: what it refuses ========================================================================================


def assert_nothing_written(plugin, before):
    assert files(plugin) == before
    assert not [f for f in files(plugin) if f.endswith(".tmp")]


@pytest.mark.parametrize("text, kind", [
    (json.dumps({"id": "x", "bogus": 1}), None),
    (rule(device=77), "not_found"),
    (rule(name="Wrong name"), "name_mismatch"),
    (rule(then=[{"turn": "on"}]), None),
])
def test_a_spec_validate_would_reject_is_not_written_and_the_problems_have_validates_shape(loaded, indigo, text, kind):
    before = files(loaded)
    validated = call(loaded, indigo, "validate", spec=text)
    reply = assert_envelope(call(loaded, indigo, "apply", spec=text), False)
    assert_nothing_written(loaded, before)
    assert reply["written"] is False and reply["valid"] is False and "nothing was written" in reply["error"]
    assert reply["problems"] == validated["problems"] and reply["problemCount"] == validated["problemCount"] > 0
    assert {"path", "kind", "message"} == set(reply["problems"][0])
    if kind:
        assert reply["problems"][0]["kind"] == kind


def test_text_that_is_not_json_is_a_failed_call_and_nothing_is_written(loaded, indigo):
    before = files(loaded)
    reply = assert_envelope(call(loaded, indigo, "apply", spec="{ nope"), False)
    assert "Fix the JSON text" in reply["error"] and reply["written"] is False
    assert_nothing_written(loaded, before)


def test_a_missing_spec_prop_is_a_failed_call(loaded, indigo):
    assert "missing prop 'spec'" in assert_envelope(call(loaded, indigo, "apply"), False)["error"]


@pytest.mark.parametrize("reason", ["two\nlines", "x" * 201])
def test_a_reason_that_is_not_one_short_line_is_refused_before_anything_is_written(loaded, indigo, reason):
    before = files(loaded)
    assert "reason" in assert_envelope(call(loaded, indigo, "apply", spec=rule(), reason=reason), False)["error"]
    assert_nothing_written(loaded, before)


def test_an_over_large_spec_is_refused(loaded, indigo):
    big = rule(extra=[{"log": "x" * agent_actions.MAX_SPEC_CHARS}])
    assert "too large" in assert_envelope(call(loaded, indigo, "apply", spec=big), False)["error"]


def test_apply_before_the_plugin_knows_what_is_loaded_is_refused(plugin, indigo):
    indigo.add_variable(9, "v", "x")
    indigo.add_device(5, "Lamp", onOffState=False)
    before = files(plugin)
    reply = assert_envelope(call(plugin, indigo, "apply", spec=rule()), False)
    assert "first snapshot" in reply["error"] and "nothing was written" in reply["error"]
    assert files(plugin) == before


def test_an_automations_folder_that_is_gone_is_a_failure_and_is_not_recreated_by_apply(loaded, indigo):
    shutil.rmtree(folder(loaded))
    reply = assert_envelope(call(loaded, indigo, "apply", spec=rule()), False)
    assert "folder" in reply["error"] and "nothing was written" in reply["error"]
    assert not os.path.exists(folder(loaded))


def test_an_entry_loaded_from_a_file_not_named_for_its_id_is_refused(loaded, indigo):
    snap = loaded._snapshot
    entries = tuple(dataclasses.replace(e, file="other.json") if e.id == "a" else e for e in snap.entries)
    loaded._snapshot = dataclasses.replace(snap, entries=entries)
    before = files(loaded)
    reply = assert_envelope(call(loaded, indigo, "apply", spec=json.dumps(variable_spec("a"))), False)
    assert "other.json" in reply["error"] and "a.json" in reply["error"]
    assert files(loaded) == before


def test_an_entry_whose_state_could_not_be_read_is_refused(loaded, indigo):
    snap = loaded._snapshot
    entries = tuple(dataclasses.replace(e, error="could not be read") if e.id == "a" else e for e in snap.entries)
    loaded._snapshot = dataclasses.replace(snap, entries=entries)
    reply = assert_envelope(call(loaded, indigo, "apply", spec=json.dumps(variable_spec("a", then=[{"log": "z"}]))),
                            False)
    assert "could not be read" in reply["error"] and "nothing was written" in reply["error"]


def test_another_file_holding_the_same_id_is_left_alone(loaded, indigo, clock):
    write_spec(loaded, "dup", variable_spec("a"))
    settle(loaded, clock)
    assert [f["file"] for f in call(loaded, indigo, "list")["failedFiles"]] == ["dup.json"]
    dup = read(loaded, "dup.json")
    assert_envelope(call(loaded, indigo, "apply", spec=json.dumps(variable_spec("a", then=[{"log": "z"}]))), True)
    assert read(loaded, "dup.json") == dup and "z" in read(loaded, "a.json")


# == apply: the device policy ======================================================================================


def test_a_lock_is_refused_with_the_device_and_the_reason_and_nothing_is_written(loaded, indigo):
    lock_device(indigo)
    before = files(loaded)
    reply = assert_envelope(call(loaded, indigo, "apply", spec=rule(device=6, name="Back door")), False)
    assert_nothing_written(loaded, before)
    problem = reply["problems"][0]
    assert problem["kind"] == dp.POLICY_DENIED and problem["path"] == "then[0].device"
    assert "Back door" in problem["message"] and "id 6" in problem["message"] and "lock" in problem["message"]
    assert reply["valid"] is False and reply["written"] is False


def test_every_denied_device_is_named_not_just_the_first(loaded, indigo):
    lock_device(indigo)
    indigo.add_device(7, "Alarm", "relay", onOffState=False).pluginId = dp.DEFAULT_DENIED_PLUGINS[0]
    text = rule(device=6, name="Back door", extra=[{"device": {"id": 7, "name": "Alarm"}, "turn": "off"}])
    reply = assert_envelope(call(loaded, indigo, "apply", spec=text), False)
    assert [p["path"] for p in reply["problems"]] == ["then[0].device", "then[1].device"]


def test_a_spec_that_is_both_invalid_and_denied_reports_the_policy_too(loaded, indigo):
    lock_device(indigo)
    text = rule(device=6, name="Back door", extra=[{"device": {"id": 77, "name": "Ghost"}, "turn": "on"}])
    reply = assert_envelope(call(loaded, indigo, "apply", spec=text), False)
    assert sorted(p["kind"] for p in reply["problems"]) == ["not_found", dp.POLICY_DENIED]


def test_mustconfirm_and_garage_controllers_and_denied_ids_are_refused(loaded, indigo):
    indigo.add_device(6, "Safe", "relay", onOffState=False).props = {"MCPMustConfirm": True}
    indigo.add_device(7, "Garage", "relay", onOffState=False).subType = "Garage Controller"
    indigo.add_device(8, "Heater", "relay", onOffState=False)
    loaded.pluginPrefs[dp.PREF_DENIED_DEVICES] = "8"
    for dev_id, name in ((6, "Safe"), (7, "Garage"), (8, "Heater")):
        reply = assert_envelope(call(loaded, indigo, "apply", spec=rule(device=dev_id, name=name)), False)
        assert reply["problems"][0]["kind"] == dp.POLICY_DENIED, name


def test_an_exempt_device_is_allowed(loaded, indigo, clock):
    lock_device(indigo)
    loaded.pluginPrefs[dp.PREF_EXEMPT_DEVICES] = "6"
    assert_envelope(call(loaded, indigo, "apply", spec=rule(device=6, name="Back door")), True)


def test_the_default_denies_the_texecom_plugin_and_clearing_the_setting_allows_it(loaded, indigo):
    indigo.add_device(7, "Alarm", "relay", onOffState=False).pluginId = dp.DEFAULT_DENIED_PLUGINS[0]
    text = rule(device=7, name="Alarm")
    assert_envelope(call(loaded, indigo, "apply", spec=text), False)
    loaded.pluginPrefs[dp.PREF_DENIED_PLUGINS] = ""
    assert_envelope(call(loaded, indigo, "apply", spec=text), True)


def test_a_policy_lookup_that_fails_refuses_the_spec_and_writes_nothing(loaded, indigo):
    indigo.devices[5].broken["globalProps"] = RuntimeError("props unavailable")
    before = files(loaded)
    reply = assert_envelope(call(loaded, indigo, "apply", spec=rule()), False)
    assert_nothing_written(loaded, before)
    problem = reply["problems"][0]
    assert problem["kind"] == dp.POLICY_UNREADABLE and "props unavailable" in problem["message"]
    assert "Unknown is not allowed" in problem["message"]


def test_a_setting_that_cannot_be_read_refuses_the_call_before_anything_else(loaded, indigo):
    loaded.pluginPrefs[dp.PREF_DENIED_DEVICES] = "12, oops"
    before = files(loaded)
    reply = assert_envelope(call(loaded, indigo, "apply", spec=rule()), False)
    assert "Denied device ids" in reply["error"] and "nothing was written" in reply["error"]
    assert files(loaded) == before


def test_the_policy_is_not_consulted_when_the_spec_does_not_even_parse_or_has_structural_problems(loaded, indigo):
    loaded._agent._policy_reader = Explodes()  # touching it would be an "internal error", which assert_envelope refuses
    assert_envelope(call(loaded, indigo, "apply", spec="{ nope"), False)
    reply = assert_envelope(call(loaded, indigo, "apply", spec=json.dumps({"id": "x", "bogus": 1})), False)
    assert reply["problems"]


def test_validate_does_not_apply_the_policy(loaded, indigo):
    lock_device(indigo)
    loaded._agent._policy_reader = Explodes()
    assert call(loaded, indigo, "validate", spec=rule(device=6, name="Back door"))["valid"] is True


def test_an_action_group_step_is_allowed_and_the_reply_says_the_policy_could_not_look_inside(loaded, indigo):
    loaded_group = indigo.actionGroups
    loaded_group[3] = type("G", (), {"id": 3, "name": "Doors"})()
    text = rule(extra=[{"action_group": {"id": 3, "name": "Doors"}}])
    reply = assert_envelope(call(loaded, indigo, "apply", spec=text), True)
    entry = next(n for n in reply["notChecked"] if n["path"] == "then[1].action_group")
    assert "cannot inspect" in entry["reason"] and "denied device" in entry["reason"]


def test_a_plugin_actions_device_is_checked(loaded, indigo):
    lock_device(indigo)
    indigo.server.plugins["com.example.p"] = type("P", (), {"isInstalled": lambda s: True,
                                                            "isEnabled": lambda s: True})()
    step = {"plugin_action": {"plugin_id": "com.example.p", "action_id": "go", "device": {"id": 6, "name": "Back door"}}}
    text = json.dumps({"id": "viaplugin", "name": "V", "when": [{"every": "1h"}], "then": [step]})
    reply = assert_envelope(call(loaded, indigo, "apply", spec=text), False)
    assert reply["problems"][0]["path"] == "then[0].plugin_action.device"


def test_hand_edited_files_are_not_policy_checked(loaded, indigo, clock):
    lock_device(indigo)
    write_spec(loaded, "byhand", json.loads(rule(rid="byhand", device=6, name="Back door")))
    settle(loaded, clock)
    assert "byhand" in [a["id"] for a in call(loaded, indigo, "list")["automations"]]


# == apply: how a write can fail ====================================================================================


def test_a_write_that_fails_after_the_temp_file_is_made_changes_nothing_and_leaves_no_litter(loaded, indigo,
                                                                                            monkeypatch):
    original = read(loaded, "a.json")
    before = files(loaded)

    def cannot(src, dst):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(agent_actions.os, "replace", cannot)
    reply = assert_envelope(call(loaded, indigo, "apply", spec=json.dumps(variable_spec("a", then=[{"log": "z"}]))),
                            False)
    assert "No space left" in reply["error"] and "nothing was changed" in reply["error"]
    assert reply["written"] is False and read(loaded, "a.json") == original and files(loaded) == before


def test_a_write_that_fails_halfway_through_the_temp_file_changes_nothing(loaded, indigo, monkeypatch):
    original = read(loaded, "a.json")
    before = files(loaded)

    def cannot(fd):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(agent_actions.os, "fsync", cannot)
    reply = assert_envelope(call(loaded, indigo, "apply", spec=json.dumps(variable_spec("a", then=[{"log": "z"}]))),
                            False)
    assert "Input/output error" in reply["error"]
    assert read(loaded, "a.json") == original and files(loaded) == before


def test_a_failed_write_leaves_no_claim_that_the_agent_wrote_a_later_identical_file(loaded, indigo, clock,
                                                                                    monkeypatch):
    text = json.dumps(variable_spec("a", then=[{"log": "z"}]))
    with monkeypatch.context() as m:
        m.setattr(agent_actions.os, "replace", lambda s, d: (_ for _ in ()).throw(OSError(28, "full")))
        assert_envelope(call(loaded, indigo, "apply", spec=text, reason="never happened"), False)
    with open(os.path.join(folder(loaded), "a.json"), "w", encoding="utf-8") as handle:
        handle.write(text)  # a person writes the same text by hand
    settle(loaded, clock)
    assert [(n, s, r) for n, s, r, _t in kept(loaded, "a")][-1] == (2, "file", "")


def test_the_loop_finds_a_spec_from_apply_by_its_exact_text_not_by_its_id(loaded, indigo, clock):
    assert_envelope(call(loaded, indigo, "apply", spec=json.dumps(variable_spec("a", then=[{"log": "one"}])),
                         reason="mine"), True)
    write_spec(loaded, "a", variable_spec("a", then=[{"log": "by hand"}]))  # overwrites it before it was loaded
    settle(loaded, clock)
    assert [(n, s, r) for n, s, r, _t in kept(loaded, "a")][-1] == (2, "file", "")
    assert loaded._applied.pending() == ["a"]  # a claim for a text that never loaded stays until replaced or forgotten


def test_two_applies_before_the_first_loads_keep_only_the_last_with_its_own_reason(loaded, indigo, clock):
    assert_envelope(call(loaded, indigo, "apply", spec=json.dumps(variable_spec("a", then=[{"log": "one"}])),
                         reason="first"), True)
    assert_envelope(call(loaded, indigo, "apply", spec=json.dumps(variable_spec("a", then=[{"log": "two"}])),
                         reason="second"), True)
    settle(loaded, clock)
    assert [(n, s, r) for n, s, r, _t in kept(loaded, "a")][1:] == [(2, "apply", "second")]


def test_a_spec_written_but_refused_at_load_is_reported_by_list_not_by_the_apply_reply(loaded, indigo, clock):
    text = rule()
    reply = assert_envelope(call(loaded, indigo, "apply", spec=text), True)
    assert reply["written"] is True
    del indigo.devices[5]  # the device goes before the plugin loads the file
    settle(loaded, clock)
    listed = call(loaded, indigo, "list")
    assert "porch.json" in [f["file"] for f in listed["failedFiles"]]
    assert "porch" not in [a["id"] for a in listed["automations"]]
    assert "failedFiles" in reply["note"]
    assert kept(loaded, "porch") == []


def test_a_version_that_cannot_be_saved_after_the_file_is_written_is_retried_and_keeps_its_source(loaded, indigo,
                                                                                                   clock, monkeypatch):
    block_replace(monkeypatch)
    text = rule()
    reply = assert_envelope(call(loaded, indigo, "apply", spec=text, reason="lamp"), True)
    assert reply["written"] is True
    settle(loaded, clock)
    assert "porch" in [a["id"] for a in call(loaded, indigo, "list")["automations"]]
    assert any(p["key"] == "spec versions:porch" for p in call(loaded, indigo, "list")["problems"])
    assert kept(loaded, "porch") == []
    monkeypatch.undo()
    advance(loaded, clock, 6, 2)
    assert kept(loaded, "porch") == [(1, "apply", "lamp", text)]


def test_apply_never_calls_the_engine_or_the_store(loaded, indigo):
    loaded.engine, loaded.store = Explodes(), Explodes()
    assert_envelope(call(loaded, indigo, "apply", spec=rule()), True)
    assert_envelope(call(loaded, indigo, "delete", id="a"), True)


def test_apply_and_delete_replies_have_the_same_keys_whether_they_succeed_or_fail(loaded, indigo):
    ok, bad = call(loaded, indigo, "apply", spec=rule()), call(loaded, indigo, "apply", spec="{ no")
    assert set(ok) == set(bad)
    ok, bad = call(loaded, indigo, "delete", id="a"), call(loaded, indigo, "delete", id="a")
    assert set(ok) == set(bad)


# == delete =========================================================================================================


def device_of(indigo, auto_id):
    return next(d for d in indigo.devices.values()
                if getattr(d, "pluginId", "") == PLUGIN_ID and d.pluginProps.get("automationId") == auto_id)


def test_delete_removes_the_file_only_and_keeps_the_versions_and_the_device(loaded, indigo, clock):
    versions_before = kept(loaded, "a")
    device_id = device_of(indigo, "a").id
    reply = assert_envelope(call(loaded, indigo, "delete", id="a"), True)
    assert reply["id"] == "a" and reply["file"] == "a.json" and reply["deleted"] is True and reply["loaded"] is True
    assert "a.json" not in files(loaded) and "123.json" in files(loaded)
    assert "device stays" in reply["note"] and "Remove Devices of Deleted Automations" in reply["note"]
    settle(loaded, clock)
    advance(loaded, clock, 1, 3)
    assert kept(loaded, "a") == versions_before
    assert device_of(indigo, "a").id == device_id
    assert "a" not in [x["id"] for x in call(loaded, indigo, "list")["automations"]]
    assert call(loaded, indigo, "versions", id="a")["loaded"] is False
    assert not [m for m in indigo.managed if m[0] == "device.delete"]


def test_the_device_of_a_deleted_rule_shows_problem_exactly_as_after_a_hand_delete(loaded, indigo, clock):
    os.remove(os.path.join(folder(loaded), "123.json"))
    assert_envelope(call(loaded, indigo, "delete", id="a"), True)
    settle(loaded, clock)
    advance(loaded, clock, 1, 3)
    assert device_of(indigo, "a").states["status"] == device_of(indigo, "123").states["status"] == "problem"


def test_an_unknown_id_is_a_failed_call_that_says_what_is_loaded_and_deletes_nothing(loaded, indigo):
    before = files(loaded)
    reply = assert_envelope(call(loaded, indigo, "delete", id="nope"), False)
    assert "nope" in reply["error"] and "list" in reply["error"] and reply["deleted"] is False
    assert files(loaded) == before


def record_removals(monkeypatch):
    removed = []
    real = os.remove

    def remove(path, *args, **kwargs):
        removed.append(str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(agent_actions.os, "remove", remove)
    return removed


def test_an_id_that_is_a_path_never_reaches_the_disk_and_a_file_beside_the_folder_survives(loaded, indigo,
                                                                                         monkeypatch):
    victim = os.path.join(os.path.dirname(folder(loaded)), "victim.json")
    with open(victim, "w") as handle:
        handle.write("{}")
    removed = record_removals(monkeypatch)
    reply = assert_envelope(call(loaded, indigo, "delete", id="../victim"), False)
    assert "'../victim'" in reply["error"] and "not a valid automation id" in reply["error"]
    assert os.path.exists(victim) and removed == []


@pytest.mark.parametrize("bad", ["A", "a/b", "x" * 300, "a.json", "a b"])
def test_an_id_that_is_not_a_valid_id_never_reaches_the_disk(loaded, indigo, monkeypatch, bad):
    removed = record_removals(monkeypatch)
    reply = assert_envelope(call(loaded, indigo, "delete", id=bad), False)
    assert removed == [] and "a.json" in files(loaded)
    if bad != "x" * 300:  # a long id of letters is a valid id: it is simply not there
        assert repr(bad) in reply["error"]


def test_a_missing_id_prop_is_a_failed_call_and_removes_nothing(loaded, indigo, monkeypatch):
    removed = record_removals(monkeypatch)
    assert "missing prop 'id'" in assert_envelope(call(loaded, indigo, "delete"), False)["error"]
    assert removed == []


def test_a_file_that_failed_to_load_can_be_deleted_and_the_reply_says_it_was_not_loaded(loaded, indigo, clock):
    write_spec(loaded, "bad", {"id": "bad"})
    settle(loaded, clock)
    reply = assert_envelope(call(loaded, indigo, "delete", id="bad"), True)
    assert reply["loaded"] is False and "bad.json" not in files(loaded)


def test_a_delete_that_fails_says_so_and_the_file_stays(loaded, indigo, monkeypatch):
    def cannot(path):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(agent_actions.os, "remove", cannot)
    reply = assert_envelope(call(loaded, indigo, "delete", id="a"), False)
    assert "Permission denied" in reply["error"] and reply["deleted"] is False
    assert "a.json" in files(loaded)


def test_a_file_that_vanished_between_the_check_and_the_delete_is_a_failure_not_a_success(loaded, indigo):
    os.remove(os.path.join(folder(loaded), "a.json"))
    reply = assert_envelope(call(loaded, indigo, "delete", id="a"), False)
    assert "a.json" in reply["error"] and reply["deleted"] is False


def test_delete_forgets_a_pending_claim_that_the_agent_wrote_the_file(loaded, indigo):
    assert_envelope(call(loaded, indigo, "apply", spec=rule(), reason="r"), True)
    assert loaded._applied.pending()
    assert_envelope(call(loaded, indigo, "delete", id="porch"), True)
    assert not loaded._applied.pending()


def test_delete_before_the_plugin_has_a_snapshot_is_refused(plugin, indigo):
    reply = assert_envelope(call(plugin, indigo, "delete", id="a"), False)
    assert "first snapshot" in reply["error"]


# == the settings dialog ============================================================================================


def test_the_policy_settings_the_code_reads_are_fields_of_the_config_dialog_with_the_documented_defaults():
    import xml.etree.ElementTree as ET
    bundle = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "Majordomo.indigoPlugin", "Contents",
                          "Server Plugin")
    fields = {f.get("id"): f for f in ET.parse(os.path.join(bundle, "PluginConfig.xml")).getroot().findall("Field")}
    for key in (dp.PREF_DENIED_DEVICES, dp.PREF_DENIED_PLUGINS, dp.PREF_EXEMPT_DEVICES):
        assert fields[key].get("type") == "textfield" and fields[key].findtext("Label").strip()
    assert fields[dp.PREF_DENIED_PLUGINS].get("defaultValue") == ",".join(dp.DEFAULT_DENIED_PLUGINS)
    assert dp.parse_settings({k: f.get("defaultValue") for k, f in fields.items() if f.get("defaultValue") is not None}
                             ) == dp.PolicySettings()


# == review fixes ===================================================================================================

TEXECOM = dp.DEFAULT_DENIED_PLUGINS[0]


def plugin_action_spec(plugin_id=TEXECOM, device=None, rid="viaplugin", props=None):
    action = {"plugin_id": plugin_id, "action_id": "pauseConnection"}
    if device:
        action["device"] = device
    if props:
        action["props"] = props
    return json.dumps({"id": rid, "name": "V", "when": [{"every": "1h"}], "then": [{"plugin_action": action}]})


def install_plugin(indigo, plugin_id):
    import conftest
    indigo.server.plugins[plugin_id] = conftest.FakePlugin()


def test_an_action_of_a_denied_plugin_is_refused_even_when_it_names_no_device(loaded, indigo):
    install_plugin(indigo, TEXECOM)
    before = files(loaded)
    reply = assert_envelope(call(loaded, indigo, "apply", spec=plugin_action_spec()), False)
    assert_nothing_written(loaded, before)
    problem = reply["problems"][0]
    assert problem["kind"] == dp.POLICY_DENIED and problem["path"] == "then[0].plugin_action.plugin_id"
    assert TEXECOM in problem["message"]


def test_an_action_of_a_denied_plugin_is_refused_for_an_exempt_device_too(loaded, indigo):
    install_plugin(indigo, TEXECOM)
    loaded.pluginPrefs[dp.PREF_EXEMPT_DEVICES] = "5"
    reply = assert_envelope(call(loaded, indigo, "apply",
                                 spec=plugin_action_spec(device={"id": 5, "name": "Lamp"})), False)
    assert [p["path"] for p in reply["problems"]] == ["then[0].plugin_action.plugin_id"]


def test_clearing_the_denied_plugins_setting_allows_that_plugins_actions(loaded, indigo):
    install_plugin(indigo, TEXECOM)
    loaded.pluginPrefs[dp.PREF_DENIED_PLUGINS] = ""
    assert_envelope(call(loaded, indigo, "apply", spec=plugin_action_spec()), True)


def test_an_action_that_names_no_device_is_said_to_be_unknown_to_the_policy(loaded, indigo):
    install_plugin(indigo, "com.example.p")
    reply = assert_envelope(call(loaded, indigo, "apply", spec=plugin_action_spec("com.example.p")), True)
    entry = next(n for n in reply["notChecked"] if n["path"] == "then[0].plugin_action")
    assert "does not know what this action controls" in entry["reason"]


# -- a stale snapshot ---------------------------------------------------------------------------------------------


def test_apply_and_delete_refuse_to_act_on_a_stale_snapshot(loaded, indigo, clock):
    before = files(loaded)
    clock.move(agent_actions.STALE_AFTER_SECONDS + 1)  # the loop is not running: nothing refreshes the snapshot
    applied = assert_envelope(call(loaded, indigo, "apply", spec=rule()), False)
    deleted = assert_envelope(call(loaded, indigo, "delete", id="a"), False)
    assert "nothing was written" in applied["error"] and "stale" in applied["error"].lower()
    assert "nothing was deleted" in deleted["error"] and "stale" in deleted["error"].lower()
    assert files(loaded) == before and deleted["deleted"] is False


def test_a_fresh_snapshot_is_not_refused(loaded, indigo, clock):
    clock.move(agent_actions.STALE_AFTER_SECONDS - 1)
    assert_envelope(call(loaded, indigo, "apply", spec=rule()), True)


# -- overwriting a file that had not loaded --------------------------------------------------------------------------


def test_replacing_a_file_that_failed_to_load_is_allowed_and_said(loaded, indigo, clock):
    write_spec(loaded, "porch", {"id": "porch"})  # a failed earlier apply, say
    settle(loaded, clock)
    assert "porch.json" in [f["file"] for f in call(loaded, indigo, "list")["failedFiles"]]
    reply = assert_envelope(call(loaded, indigo, "apply", spec=rule()), True)
    assert reply["written"] is True and reply["replaced"] is False and reply["overwroteUnloaded"] is True
    assert "had not loaded" in reply["note"] and "no version" in reply["note"]
    assert read(loaded, "porch.json") == rule()


def test_replacing_a_pending_hand_edit_over_a_loaded_rule_is_said_and_it_is_still_a_replacement(loaded, indigo,
                                                                                               clock):
    write_spec(loaded, "a", variable_spec("a", then=[{"log": "by hand"}]))
    advance(loaded, clock, 5, 1)
    reply = assert_envelope(call(loaded, indigo, "apply", spec=json.dumps(variable_spec("a", then=[{"log": "x"}]))),
                            True)
    assert reply["replaced"] is True and reply["overwroteUnloaded"] is True and "had not loaded" in reply["note"]


def test_an_ordinary_apply_does_not_claim_to_have_overwritten_anything(loaded, indigo):
    assert assert_envelope(call(loaded, indigo, "apply", spec=rule()), True)["overwroteUnloaded"] is False
    text = json.dumps(variable_spec("a", then=[{"log": "x"}]))
    reply = assert_envelope(call(loaded, indigo, "apply", spec=text), True)
    assert reply["overwroteUnloaded"] is False and "had not loaded" not in reply["note"]


def test_the_note_says_that_a_file_that_fails_to_load_stops_the_version_that_was_running(loaded, indigo):
    note = assert_envelope(call(loaded, indigo, "apply", spec=rule()), True)["note"]
    assert "stops" in note and "not running" in note and "failedFiles" in note
    assert "cannot be read" in note and "keeps running" in note  # split by cause: unreadable does not stop it


def test_identical_text_is_written_when_the_file_on_disk_is_failing(loaded, indigo, clock):
    text = call(loaded, indigo, "get", id="a")["specJson"]
    with open(os.path.join(folder(loaded), "a.json"), "wb") as handle:
        handle.write(b"\xff\xfe not text")
    settle(loaded, clock)
    assert "a.json" in [f["file"] for f in call(loaded, indigo, "list")["failedFiles"]]
    assert "a" in [a["id"] for a in call(loaded, indigo, "list")["automations"]]  # still loaded, file now unreadable
    reply = assert_envelope(call(loaded, indigo, "apply", spec=text), True)
    assert reply["written"] is True and read(loaded, "a.json") == text


# -- the claim that the agent wrote a file -------------------------------------------------------------------------


def failing_replace(monkeypatch, error=OSError(28, "full")):
    def cannot(src, dst):
        raise error

    monkeypatch.setattr(agent_actions.os, "replace", cannot)


@pytest.mark.parametrize("error, internal", [(OSError(28, "full"), False), (RuntimeError("boom"), True)])
def test_a_failed_write_puts_back_the_previous_claim_so_the_first_apply_still_loads_as_an_apply(
        loaded, indigo, clock, monkeypatch, error, internal):
    first = json.dumps(variable_spec("a", then=[{"log": "one"}]))
    assert_envelope(call(loaded, indigo, "apply", spec=first, reason="first"), True)
    with monkeypatch.context() as m:
        failing_replace(m, error)
        assert_envelope(call(loaded, indigo, "apply", spec=json.dumps(variable_spec("a", then=[{"log": "two"}])),
                             reason="second"), False, internal=internal)
    assert read(loaded, "a.json") == first
    settle(loaded, clock)
    assert [(n, s, r) for n, s, r, _t in kept(loaded, "a")][-1] == (2, "apply", "first")


def test_a_failed_write_that_never_recorded_a_claim_does_not_remove_an_earlier_one(loaded, indigo, clock,
                                                                                    monkeypatch):
    loaded_text = call(loaded, indigo, "get", id="a")["specJson"]
    first = json.dumps(variable_spec("a", then=[{"log": "one"}]))
    assert_envelope(call(loaded, indigo, "apply", spec=first, reason="first"), True)  # written, not yet loaded
    advance(loaded, clock, 5, 1)  # the scan has seen the new file, which is not processed yet
    with monkeypatch.context() as m:
        failing_replace(m)  # this apply is for the text that is loaded, and the file is pending: it writes, no claim
        assert_envelope(call(loaded, indigo, "apply", spec=loaded_text, reason="back"), False)
    assert loaded._applied.pending() == ["a"]
    settle(loaded, clock)
    assert [(n, s, r) for n, s, r, _t in kept(loaded, "a")][-1] == (2, "apply", "first")


def test_a_spec_with_crlf_line_endings_keeps_its_apply_provenance(loaded, indigo, clock):
    text = json.dumps(json.loads(rule()), indent=2).replace("\n", "\r\n")
    assert_envelope(call(loaded, indigo, "apply", spec=text, reason="crlf"), True)
    settle(loaded, clock)
    assert [(n, s, r) for n, s, r, _t in kept(loaded, "porch")] == [(1, "apply", "crlf")]


# -- the reason --------------------------------------------------------------------------------------------------------


def test_a_reason_with_a_bare_carriage_return_is_refused(loaded, indigo):
    before = files(loaded)
    assert "reason" in assert_envelope(call(loaded, indigo, "apply", spec=rule(), reason="a\rb"), False)["error"]
    assert files(loaded) == before


def test_a_reason_of_exactly_the_limit_is_accepted_and_kept(loaded, indigo, clock):
    reason = "r" * agent_actions.MAX_REASON_CHARS
    assert_envelope(call(loaded, indigo, "apply", spec=rule(), reason=reason), True)
    settle(loaded, clock)
    assert kept(loaded, "porch")[0][2] == reason


# -- the policy still runs when another problem is reported for the same device ---------------------------------------


def test_a_lock_with_a_wrong_name_gets_both_problems(loaded, indigo):
    lock_device(indigo)
    reply = assert_envelope(call(loaded, indigo, "apply", spec=rule(device=6, name="Wrong name")), False)
    assert sorted(p["kind"] for p in reply["problems"]) == ["name_mismatch", dp.POLICY_DENIED]


# -- the policy is set up, or the call fails closed ----------------------------------------------------------------------


def test_without_a_policy_reader_a_lock_is_not_applied_and_the_reason_is_not_an_internal_error(loaded, indigo):
    lock_device(indigo)
    loaded._agent._policy_reader = None
    before = files(loaded)
    reply = assert_envelope(call(loaded, indigo, "apply", spec=rule(device=6, name="Back door")), False)
    assert "no device policy set up" in reply["error"] and "nothing was written" in reply["error"]
    assert files(loaded) == before


def test_without_policy_settings_nothing_is_applied_and_the_reason_is_not_an_internal_error(loaded, indigo):
    loaded._agent._policy_settings = None
    before = files(loaded)
    reply = assert_envelope(call(loaded, indigo, "apply", spec=rule()), False)
    assert "no device policy set up" in reply["error"] and files(loaded) == before


def test_the_policy_settings_are_read_once_per_apply(loaded, indigo):
    reads = []
    real = loaded._agent._policy_settings

    def once():
        reads.append(1)
        if len(reads) > 1:
            raise RuntimeError("a second read failed differently")
        return real()

    loaded._agent._policy_settings = once
    assert_envelope(call(loaded, indigo, "apply", spec=rule()), True)
    assert reads == [1]


# -- delete: which file, and only inside the folder --------------------------------------------------------------------


def test_delete_removes_the_file_the_rule_was_loaded_from_and_leaves_another_file_holding_the_id(loaded, indigo):
    write_spec(loaded, "other", variable_spec("a"))
    snap = loaded._snapshot
    entries = tuple(dataclasses.replace(e, file="other.json") if e.id == "a" else e for e in snap.entries)
    loaded._snapshot = dataclasses.replace(snap, entries=entries)
    reply = assert_envelope(call(loaded, indigo, "delete", id="a"), True)
    assert reply["file"] == "other.json" and "other.json" not in files(loaded) and "a.json" in files(loaded)


def test_delete_refuses_a_path_that_is_not_inside_the_automations_folder(loaded, indigo, monkeypatch):
    victim = os.path.join(os.path.dirname(folder(loaded)), "victim.json")
    with open(victim, "w") as handle:
        handle.write("{}")
    snap = loaded._snapshot
    entries = tuple(dataclasses.replace(e, file="../victim.json") if e.id == "a" else e for e in snap.entries)
    loaded._snapshot = dataclasses.replace(snap, entries=entries)
    removed = record_removals(monkeypatch)
    reply = assert_envelope(call(loaded, indigo, "delete", id="a"), False)
    assert "not inside" in reply["error"] and os.path.exists(victim) and removed == []


def test_delete_with_the_folder_gone_says_so_and_not_that_someone_else_removed_the_file(loaded, indigo):
    shutil.rmtree(folder(loaded))
    reply = assert_envelope(call(loaded, indigo, "delete", id="a"), False)
    assert "folder" in reply["error"] and "someone else" not in reply["error"] and reply["deleted"] is False


# == the identical-text no-op trusts the disk, not the snapshot =========================================================


def test_a_revert_straight_after_an_apply_is_written_and_not_called_identical(loaded, indigo, clock):
    original = call(loaded, indigo, "get", id="a")["specJson"]
    changed = json.dumps(variable_spec("a", then=[{"log": "B"}]))
    assert_envelope(call(loaded, indigo, "apply", spec=changed, reason="change"), True)
    # the loop has not scanned: the snapshot still shows the original loaded and the changed file not even pending
    reply = assert_envelope(call(loaded, indigo, "apply", spec=original, reason="revert"), True)
    assert reply["written"] is True and read(loaded, "a.json") == original
    assert reply["overwroteUnloaded"] is True  # the file it replaced held the changed text, which never loaded
    assert "had not loaded" in reply["note"] and "no version of its previous text was kept" in reply["note"]
    assert loaded._applied.pending() == []  # the original is the loaded text, so nothing will load it: no claim
    settle(loaded, clock)
    assert call(loaded, indigo, "get", id="a")["specJson"] == original
    assert kept(loaded, "a") == [(1, "file", "", original)]


def test_a_failed_revert_puts_back_the_claim_of_the_apply_before_it(loaded, indigo, clock, monkeypatch):
    original = call(loaded, indigo, "get", id="a")["specJson"]
    changed = json.dumps(variable_spec("a", then=[{"log": "B"}]))
    assert_envelope(call(loaded, indigo, "apply", spec=changed, reason="change"), True)
    with monkeypatch.context() as m:
        failing_replace(m)
        assert_envelope(call(loaded, indigo, "apply", spec=original), False)
    settle(loaded, clock)
    assert [(n, s, r) for n, s, r, _t in kept(loaded, "a")][-1] == (2, "apply", "change")


def test_applying_the_loaded_text_again_straight_after_deleting_the_file_writes_it(loaded, indigo, clock):
    original = call(loaded, indigo, "get", id="a")["specJson"]
    assert_envelope(call(loaded, indigo, "delete", id="a"), True)
    reply = assert_envelope(call(loaded, indigo, "apply", spec=original), True)
    assert reply["written"] is True and read(loaded, "a.json") == original
    settle(loaded, clock)
    assert "a" in [x["id"] for x in call(loaded, indigo, "list")["automations"]]


def test_a_file_on_disk_that_cannot_be_read_is_written_over_not_called_identical(loaded, indigo):
    original = call(loaded, indigo, "get", id="a")["specJson"]
    with open(os.path.join(folder(loaded), "a.json"), "wb") as handle:
        handle.write(b"\xff\xfe not text")  # not yet seen by the loop
    reply = assert_envelope(call(loaded, indigo, "apply", spec=original), True)
    assert reply["written"] is True and read(loaded, "a.json") == original


def test_identical_text_with_the_same_file_on_disk_is_still_a_no_op(loaded, indigo):
    original = call(loaded, indigo, "get", id="a")["specJson"]
    reply = assert_envelope(call(loaded, indigo, "apply", spec=original), True)
    assert reply["written"] is False and "identical" in reply["note"]


# == line endings ===================================================================================================


def crlf(text):
    return text.replace("\n", "\r\n")


def multiline_loaded(plugin, indigo, clock, log="first"):
    """Rule `a` loaded from a multi-line text (the fixture's own files are one line), and that text."""
    text = json.dumps(variable_spec("a", then=[{"log": log}]), indent=2)
    assert_envelope(call(plugin, indigo, "apply", spec=text, reason="multi-line"), True)
    settle(plugin, clock)
    assert call(plugin, indigo, "get", id="a")["specJson"] == text
    return text


def test_a_crlf_copy_of_the_loaded_text_is_the_no_op_and_stages_no_claim(loaded, indigo, clock):
    text = multiline_loaded(loaded, indigo, clock)
    path = os.path.join(folder(loaded), "a.json")
    os.utime(path, ns=(1, 1))
    reply = assert_envelope(call(loaded, indigo, "apply", spec=crlf(text), reason="same"), True)
    assert reply["written"] is False and "identical" in reply["note"]
    assert os.stat(path).st_mtime_ns == 1 and loaded._applied.pending() == []
    write_spec(loaded, "a", variable_spec("a", then=[{"log": "by hand"}]))  # a hand edit away ...
    settle(loaded, clock)
    with open(path, "w", encoding="utf-8", newline="") as handle:  # ... and back to the loaded text
        handle.write(text)
    settle(loaded, clock)
    assert [(n, s) for n, s, _r, _t in kept(loaded, "a")] == [(1, "file"), (2, "apply"), (3, "file"), (4, "file")]


def test_a_crlf_file_on_disk_holding_the_loaded_text_is_still_the_no_op(loaded, indigo, clock):
    text = multiline_loaded(loaded, indigo, clock)
    path = os.path.join(folder(loaded), "a.json")
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(crlf(text))
    settle(loaded, clock)  # the store reads it with universal newlines: the loaded text is unchanged
    reply = assert_envelope(call(loaded, indigo, "apply", spec=text), True)
    assert reply["written"] is False and reply["overwroteUnloaded"] is False


def test_a_crlf_copy_is_still_written_when_the_file_on_disk_has_a_pending_edit(loaded, indigo, clock):
    text = multiline_loaded(loaded, indigo, clock)
    write_spec(loaded, "a", variable_spec("a", then=[{"log": "by hand"}]))
    advance(loaded, clock, 5, 1)
    reply = assert_envelope(call(loaded, indigo, "apply", spec=crlf(text)), True)
    assert reply["written"] is True and reply["overwroteUnloaded"] is True


def test_a_real_change_in_crlf_is_written_as_given_and_loads_as_an_apply_version(loaded, indigo, clock):
    changed = crlf(json.dumps(variable_spec("a", then=[{"log": "second"}]), indent=2))
    reply = assert_envelope(call(loaded, indigo, "apply", spec=changed, reason="crlf change"), True)
    assert reply["written"] is True
    with open(os.path.join(folder(loaded), "a.json"), encoding="utf-8", newline="") as handle:
        assert handle.read() == changed  # the file is the caller's bytes: line endings are not rewritten
    settle(loaded, clock)
    assert [(n, s, r) for n, s, r, _t in kept(loaded, "a")][-1] == (2, "apply", "crlf change")
    assert "\r" not in kept(loaded, "a")[-1][3]  # the kept version is the text as loaded (universal newlines)
    assert loaded._applied.pending() == []
    # and the same CRLF text again is now the no-op
    assert assert_envelope(call(loaded, indigo, "apply", spec=changed), True)["written"] is False


def test_file_state_compares_with_line_endings_normalised(tmp_path):
    path = tmp_path / "x.json"
    path.write_bytes(b'{\r\n "a": 1\r\n}')
    assert agent_actions._file_state(str(path), '{\n "a": 1\n}') == "same"
    assert agent_actions._file_state(str(path), '{\r\n "a": 1\r\n}') == "same"  # a CRLF `expected` too
    assert agent_actions._file_state(str(path), '{\n "a": 2\n}') == "different"


# == a claim is used up only by its own text ==========================================================================


def test_a_load_of_another_text_does_not_use_up_a_claim():
    applied = agent_actions.AppliedTexts()
    applied.expect("a", "B", "why B")
    assert applied.take("a", "A") is None
    assert applied.pending() == ["a"]  # still there: an older in-flight load of A must not take B's label
    assert applied.take("a", "B") == ("apply", "why B")
    assert applied.pending() == []
    assert applied.take("a", "B") is None  # used once


def test_a_claim_left_for_a_text_that_never_loads_is_replaced_forgotten_or_restored_normally():
    applied = agent_actions.AppliedTexts()
    applied.expect("a", "B", "rb")
    assert applied.take("a", "A") is None
    previous = applied.expect("a", "C", "rc")  # a newer apply replaces it, and returns it for a restore
    assert previous == ("B", "rb", "apply") and applied.take("a", "B") is None
    applied.restore("a", previous)
    assert applied.take("a", "B") == ("apply", "rb")
    applied.expect("a", "D", "rd")
    assert applied.forget("a") == ("D", "rd", "apply") and applied.pending() == [] and applied.forget("a") is None


def test_a_newer_claim_is_not_taken_by_an_older_load_in_the_loop(loaded, indigo, clock, monkeypatch):
    monkeypatch.setattr(loaded._devices, "accept", lambda *args: None)  # only the version step is under test
    first = json.dumps(variable_spec("a", then=[{"log": "one"}]))
    second = json.dumps(variable_spec("a", then=[{"log": "two"}]))
    loaded._applied.expect("a", second, "newer")
    loaded._spec_loaded(json.loads(first), first, clock())  # the loop finishes loading an older text
    loaded._spec_loaded(json.loads(second), second, clock())
    assert [(n, s, r) for n, s, r, _t in kept(loaded, "a")][-2:] == [(2, "file", ""), (3, "apply", "newer")]


# == review round: bounded read, what the write displaced, the label race, and which failures stop a rule ===============


class Spy:
    """A read-mode file handle that fails on a read of the whole file, and records how much each read asked for."""

    reads: list = []

    def __init__(self, handle):
        self._handle = handle

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._handle.close()

    def read(self, size=-1):
        Spy.reads.append(size)
        assert size is not None and size >= 0, "the whole file was read"
        return self._handle.read(size)


def spy_on_reads(monkeypatch):
    Spy.reads = []
    real = open

    def spy_open(path, mode="r", *args, **kwargs):
        handle = real(path, mode, *args, **kwargs)
        return Spy(handle) if mode == "r" else handle

    monkeypatch.setattr(agent_actions, "open", spy_open, raising=False)
    return Spy.reads


def test_a_huge_file_on_disk_is_not_read_whole_to_decide_the_text_is_identical(loaded, indigo, monkeypatch):
    original = call(loaded, indigo, "get", id="a")["specJson"]
    huge = json.dumps(variable_spec("a", then=[{"log": "x" * 5_000_000}]))
    with open(os.path.join(folder(loaded), "a.json"), "w", encoding="utf-8") as handle:
        handle.write(huge)  # a hand edit the loop has not seen yet
    reads = spy_on_reads(monkeypatch)
    reply = assert_envelope(call(loaded, indigo, "apply", spec=original), True)
    assert reply["written"] is True and read(loaded, "a.json") == original
    assert reads and max(reads) <= 2 * len(original) + 2  # never more than the text's length plus one, per file read


def test_a_file_that_is_exactly_the_text_is_still_a_no_op_with_the_bounded_read(loaded, indigo, monkeypatch):
    original = call(loaded, indigo, "get", id="a")["specJson"]
    reads = spy_on_reads(monkeypatch)
    assert assert_envelope(call(loaded, indigo, "apply", spec=original), True)["written"] is False
    assert reads and all(0 <= r <= len(original) + 1 for r in reads)


def test_a_file_that_is_the_text_plus_more_is_not_the_same(loaded, indigo):
    original = call(loaded, indigo, "get", id="a")["specJson"]
    with open(os.path.join(folder(loaded), "a.json"), "a", encoding="utf-8") as handle:
        handle.write(" ")
    assert assert_envelope(call(loaded, indigo, "apply", spec=original), True)["written"] is True


# -- what the write displaced --------------------------------------------------------------------------------------


def test_overwroteUnloaded_is_false_when_there_was_no_file(loaded, indigo):
    original = call(loaded, indigo, "get", id="a")["specJson"]
    assert_envelope(call(loaded, indigo, "delete", id="a"), True)
    reply = assert_envelope(call(loaded, indigo, "apply", spec=original), True)
    assert reply["written"] is True and reply["overwroteUnloaded"] is False
    assert "had not loaded" not in reply["note"]


def test_overwroteUnloaded_is_false_when_the_file_on_disk_held_the_loaded_text(loaded, indigo):
    changed = json.dumps(variable_spec("a", then=[{"log": "B"}]))
    reply = assert_envelope(call(loaded, indigo, "apply", spec=changed), True)
    assert reply["replaced"] is True and reply["overwroteUnloaded"] is False


def test_overwroteUnloaded_is_true_for_an_unreadable_file_the_loop_has_not_seen_yet(loaded, indigo):
    with open(os.path.join(folder(loaded), "a.json"), "wb") as handle:
        handle.write(b"\xff\xfe not text")
    original_changed = json.dumps(variable_spec("a", then=[{"log": "B"}]))
    reply = assert_envelope(call(loaded, indigo, "apply", spec=original_changed), True)
    assert reply["overwroteUnloaded"] is True


# -- why a revert over an unloaded change stages no claim ----------------------------------------------------------------


def test_the_store_does_not_load_or_version_a_file_whose_text_is_the_loaded_text(loaded, indigo, clock):
    original = call(loaded, indigo, "get", id="a")["specJson"]
    versions = kept(loaded, "a")
    path = os.path.join(folder(loaded), "a.json")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(original)  # rewritten with the loaded text: a new mtime, the same text
    settle(loaded, clock)
    assert kept(loaded, "a") == versions  # no load, no version: a claim staged for this text would never be used


def test_a_claim_that_nothing_uses_up_would_label_a_later_hand_edit_as_the_agents(loaded, indigo, clock):
    """Why `apply` stages no claim when it writes the loaded text back: the store skips a file whose text is the
    loaded one, so the claim would linger, and a later hand edit that happens to return to that text would be saved as
    an `apply` version with the agent's reason. Not staging it leaves, at worst, a version of an agent's write labelled
    `file`, which is the documented limit."""
    original = call(loaded, indigo, "get", id="a")["specJson"]
    loaded._applied.expect("a", original, "stale claim")  # what staging it would leave behind
    write_spec(loaded, "a", variable_spec("a", then=[{"log": "by hand"}]))
    settle(loaded, clock)
    write_spec(loaded, "a", json.loads(original))  # a person puts the original text back
    settle(loaded, clock)
    assert [(n, s, r) for n, s, r, _t in kept(loaded, "a")][-1] == (3, "apply", "stale claim")  # the mislabel


# -- which failures stop the running version ------------------------------------------------------------------------------


def test_a_replacement_that_is_read_but_does_not_load_stops_the_running_rule(loaded, indigo, clock):
    write_spec(loaded, "a", {"id": "a"})  # invalid
    settle(loaded, clock)
    assert "a" not in [x["id"] for x in call(loaded, indigo, "list")["automations"]]
    assert "a.json" in [f["file"] for f in call(loaded, indigo, "list")["failedFiles"]]


def test_a_replacement_that_cannot_be_read_leaves_the_running_version_running_and_the_file_listed(loaded, indigo,
                                                                                                  clock):
    with open(os.path.join(folder(loaded), "a.json"), "wb") as handle:
        handle.write(b"\xff\xfe not text")
    settle(loaded, clock)
    listed = call(loaded, indigo, "list")
    assert "a" in [x["id"] for x in listed["automations"]]  # still loaded and running
    failed = next(f for f in listed["failedFiles"] if f["file"] == "a.json")
    assert failed["problems"][0]["kind"] == "unreadable" and "keeps running" in failed["problems"][0]["message"]
