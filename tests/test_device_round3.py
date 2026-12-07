"""Third review: an off is always accepted, the device and the ledger disagree towards off, a file that never settles."""

import json
import os
import shutil
import types

import pytest

import automation_devices
from test_agent_actions import call  # noqa: E402
from test_automation_devices import (add, device_of, device_rule, fire, folder_of, log_rule, new_plugin, ran, start,
                                     status, switch, world)  # noqa: F401
from test_device_invariants import ledger, one_answer, problem_keys
from test_plugin import advance, clock, read_status, settle  # noqa: F401


def engine_on(p, auto_id):
    return p.engine.summary(auto_id)["switched"]


def person(p, indigo, how, auto_id="a"):
    p.actionControlDevice(types.SimpleNamespace(deviceAction=getattr(indigo.kDeviceAction, how)),
                          device_of(indigo, auto_id))
    advance(p, clock_of(p), 0.2)


def clock_of(p):
    return p._clock


def dim_spec(stem="a"):
    spec = log_rule(stem)
    spec["if"] = [{"device": {"id": 6, "name": "Dim"}, "state": "brightness", "above": -1}]
    return spec


# -- 1. an off is always accepted --------------------------------------------------------------------------------------


def test_r3_1_an_off_during_a_failed_lookup_past_the_bound_is_kept_through_recovery_and_a_restart(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": device_rule("a")})
    dev = device_of(indigo, "a")
    indigo.devices.broken = {dev.id}
    advance(p, clock, 1, 40)  # past the 30 s grace: stopped, with a problem
    assert not engine_on(p, "a") and "device:a" in problem_keys(p)
    p.actionControlDevice(types.SimpleNamespace(deviceAction=indigo.kDeviceAction.TurnOff), dev)
    advance(p, clock, 0.2)
    assert ledger(p)["rules"]["a"]["on"] is False
    indigo.devices.broken = set()
    advance(p, clock, 1, 10)
    fire(p, clock)
    assert not ran(p, "a") and status(indigo, "a") == "off"
    p2 = new_plugin(indigo, tmp_path, clock, {})
    settle(p2, clock)
    advance(p2, clock, 5, 2)
    fire(p2, clock)
    assert not ran(p2, "a") and status(indigo, "a") == "off"
    one_answer(p2, indigo)


def test_r3_1_an_off_inside_the_grace_stops_the_rule_and_stays_stopped(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": device_rule("a")})
    dev = device_of(indigo, "a")
    indigo.devices.broken = {dev.id}
    advance(p, clock, 1, 3)
    p.actionControlDevice(types.SimpleNamespace(deviceAction=indigo.kDeviceAction.TurnOff), dev)
    advance(p, clock, 0.2)
    assert not engine_on(p, "a")
    indigo.devices.broken = set()
    advance(p, clock, 1, 10)
    fire(p, clock)
    assert not ran(p, "a")


@pytest.mark.parametrize("state", ["device_unknown", "device_disabled", "spec_failing", "spec_absent",
                                   "spec_checking", "decision_error"])
def test_r3_1_an_off_is_accepted_and_recorded_in_every_non_present_or_non_loaded_state(indigo, tmp_path, clock, state,
                                                                                      monkeypatch):
    indigo.add_device(6, "Dim", brightness=10)
    p = start(indigo, tmp_path, clock, {}, {"a": dim_spec("a")})
    dev = device_of(indigo, "a")
    path = folder_of(tmp_path) / "a.json"
    if state == "device_unknown":
        indigo.devices.broken = {dev.id}
        advance(p, clock, 1, 40)
    elif state == "device_disabled":
        dev.enabled = False
        p.deviceStopComm(dev)
        advance(p, clock, 1, 2)
    elif state == "spec_failing":
        path.write_text("{typo")
        settle(p, clock)
        advance(p, clock, 5, 2)
    elif state == "spec_absent":
        os.remove(path)
        advance(p, clock, 5, 3)
    elif state == "spec_checking":
        indigo.devices.broken = {6}
        path.write_text(json.dumps(dict(dim_spec("a"), name="Edited")))
        advance(p, clock, 5, 3)
    else:
        monkeypatch.setattr(automation_devices.DeviceManager, "_decision",
                            lambda self, spec, text, now: (_ for _ in ()).throw(RuntimeError("bug")))
        path.write_text(json.dumps(dict(dim_spec("a"), name="Edited")))
        advance(p, clock, 5, 3)
    p.actionControlDevice(types.SimpleNamespace(deviceAction=indigo.kDeviceAction.TurnOff), dev)
    advance(p, clock, 0.2, 2)
    assert ledger(p)["rules"]["a"]["on"] is False and ledger(p)["rules"]["a"]["waiting"] is False
    assert p._devices.rules["a"].on is False and not engine_on(p, "a") if "a" in p.store.loaded() else True
    monkeypatch.undo()
    indigo.devices.broken = set()
    dev.enabled = True
    if state == "device_disabled":
        p.deviceStartComm(dev)
    if state in ("spec_failing", "spec_absent"):
        path.write_text(json.dumps(dim_spec("a")))
    advance(p, clock, 5, 6)
    p2 = new_plugin(indigo, tmp_path, clock, {})
    settle(p2, clock)
    advance(p2, clock, 5, 3)
    fire(p2, clock)
    assert not ran(p2, "a") and not ran(p, "a")
    assert status(indigo, "a") in ("off", "waiting")


def test_r3_1_only_a_switch_on_is_refused_when_the_spec_or_device_cannot_be_used(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    dev = device_of(indigo, "a")
    indigo.devices.broken = {dev.id}
    advance(p, clock, 1, 40)
    p.actionControlDevice(types.SimpleNamespace(deviceAction=indigo.kDeviceAction.TurnOff), dev)
    advance(p, clock, 0.2)
    p.actionControlDevice(types.SimpleNamespace(deviceAction=indigo.kDeviceAction.TurnOn), dev)
    advance(p, clock, 0.2)
    assert p._devices.rules["a"].on is False  # the on was refused: the device cannot be used


# -- 2. the device and the ledger disagree towards off --------------------------------------------------------------------------


def test_r3_2_a_persons_off_survives_a_restart_when_the_ledger_write_failed(indigo, tmp_path, clock, monkeypatch, caplog):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    real = os.replace
    monkeypatch.setattr(automation_devices.os, "replace", lambda a, b: (_ for _ in ()).throw(OSError("full")))
    switch(p, clock, indigo, "a", "TurnOff")
    advance(p, clock, 1, 2)
    assert status(indigo, "a") == "off"
    monkeypatch.setattr(automation_devices.os, "replace", real)
    p2 = new_plugin(indigo, tmp_path, clock, {})
    assert ledger(p2)["rules"]["a"]["on"] is False  # written to match at once, before anything else could
    settle(p2, clock)
    advance(p2, clock, 5, 2)
    assert status(indigo, "a") == "off" and not engine_on(p2, "a")
    assert caplog.text.count("disagree") == 1


def test_r3_2_an_older_ledger_restored_from_backup_does_not_switch_a_persons_off_rule_on(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": device_rule("a")})
    path = p._devices.ledger.path
    shutil.copyfile(path, path + ".backup")
    switch(p, clock, indigo, "a", "TurnOff")
    advance(p, clock, 1, 2)
    shutil.copyfile(path + ".backup", path)
    p2 = new_plugin(indigo, tmp_path, clock, {})
    settle(p2, clock)
    advance(p2, clock, 5, 2)
    fire(p2, clock)
    assert not ran(p2, "a") and status(indigo, "a") == "off"


def test_r3_2_a_device_that_says_waiting_keeps_the_waiting_distinction_when_the_ledger_says_on(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {})
    add(p, clock, "a", device_rule("a"))
    assert status(indigo, "a") == "waiting"
    data = ledger(p)
    data["rules"]["a"]["on"], data["rules"]["a"]["waiting"] = True, False
    open(p._devices.ledger.path, "w").write(json.dumps(data))
    p2 = new_plugin(indigo, tmp_path, clock, {})
    settle(p2, clock)
    advance(p2, clock, 5, 2)
    assert status(indigo, "a") == "waiting" and ledger(p2)["rules"]["a"]["waiting"] is True


def test_r3_2_a_device_that_says_on_and_a_ledger_that_says_off_or_waiting_means_off(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {})
    add(p, clock, "off", log_rule("off"))
    add(p, clock, "wait", device_rule("wait"))
    switch(p, clock, indigo, "off", "TurnOff")
    for auto_id in ("off", "wait"):  # the devices are made to say on
        dev = device_of(indigo, auto_id)
        dev.states._data.update({"status": "on", "onOffState": True})
    p2 = new_plugin(indigo, tmp_path, clock, {})
    settle(p2, clock)
    advance(p2, clock, 5, 2)
    assert (status(indigo, "off"), status(indigo, "wait")) == ("off", "waiting")


def test_r3_2_where_the_device_could_not_show_the_truth_the_ledger_still_decides(indigo, tmp_path, clock):
    indigo.add_device(6, "Dim", brightness=10)
    start(indigo, tmp_path, clock, {}, {"a": dim_spec("a")})
    indigo.devices.broken = {6}
    p2 = new_plugin(indigo, tmp_path, clock, {})
    settle(p2, clock)
    advance(p2, clock, 5, 2)
    assert status(indigo, "a") == "problem"  # the device now says problem and off
    p3 = new_plugin(indigo, tmp_path, clock, {})
    settle(p3, clock)
    indigo.devices.broken = set()
    advance(p3, clock, 5, 3)
    assert status(indigo, "a") == "on" and engine_on(p3, "a")


# -- 3. a file that never settles --------------------------------------------------------------------------------------------------


def test_r3_3_a_device_does_not_show_on_forever_for_a_rule_that_never_loads(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    assert status(indigo, "a") == "on"
    p2 = new_plugin(indigo, tmp_path, clock, {})
    path = folder_of(tmp_path) / "a.json"
    for i in range(30):
        path.write_text(json.dumps(log_rule("a", name="A" + "x" * i)))
        advance(p2, clock, 5)
    assert "a" not in p2.store.loaded()
    assert status(indigo, "a") == "problem"
    assert "device:checking:a" in problem_keys(p2)


def test_r3_3_a_file_that_is_only_new_is_still_pending_and_the_device_is_left_alone(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    switch(p, clock, indigo, "a", "TurnOff")
    advance(p, clock, 1, 2)
    p2 = new_plugin(indigo, tmp_path, clock, {})
    advance(p2, clock, 0.2, 2)
    assert p2.store.file_state("a.json") == "pending" and status(indigo, "a") == "off"


# -- the live bug: finding an existing folder used an API that does not exist ------------------------------------------------


def folder_ids(indigo):
    return [f.id for f in indigo.devices.folders if f.name == "Majordomo"]


def test_the_fake_has_no_device_folders_attribute_as_the_real_module_has_none(indigo):
    with pytest.raises(AttributeError):
        indigo.device.folders  # noqa: B018
    with pytest.raises(AttributeError):
        indigo.devices.folders.getId("x")


def test_a_second_device_made_after_the_folder_exists_lands_in_the_folder(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "first", log_rule("first"))
    add(p, clock, "second", log_rule("second"))
    new_p = new_plugin(indigo, tmp_path, clock, {"startMode": "on"})  # a fresh manager: it must find the folder
    settle(new_p, clock)
    add(new_p, clock, "third", log_rule("third"))
    folder = folder_ids(indigo)
    assert len(folder) == 1
    assert [device_of(indigo, r).folderId for r in ("first", "second", "third")] == folder * 3
    assert [m for m in indigo.managed if m[0] == "folder.create"] == [("folder.create", "Majordomo")]


def test_a_device_found_outside_the_folder_is_not_moved_and_later_devices_are_filed_properly(indigo, tmp_path, clock, caplog):
    indigo.fail["folder.create"] = RuntimeError("no folders today")
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "early", log_rule("early"))
    assert device_of(indigo, "early").folderId == 0 and "could not make the device folder" in caplog.text
    del indigo.fail["folder.create"]
    p2 = new_plugin(indigo, tmp_path, clock, {"startMode": "on"})
    settle(p2, clock)
    add(p2, clock, "late", log_rule("late"))
    assert device_of(indigo, "early").folderId == 0  # a person may have moved it on purpose: left alone
    assert device_of(indigo, "late").folderId == folder_ids(indigo)[0]
    assert not [m for m in indigo.managed if "move" in m[0]]


# -- the display text on a phone tile is one short word -------------------------------------------------------------------------


def ui_values(indigo):
    return {w[2][0]["uiValue"] for w in indigo.state_writes if "onOffState" in w[1]
            for c in [w[2][0]] if "uiValue" in c}


def test_every_display_text_the_code_can_produce_is_one_short_word():
    texts = set(automation_devices.STATUS_TEXT.values()) | {automation_devices.DISABLED_TEXT}
    assert texts == {"on", "off", "waiting", "problem", "disabled"}
    assert all(len(t) <= 12 and " " not in t for t in texts)


def test_the_display_texts_written_to_a_device_in_every_state_are_short_and_a_disabled_rule_does_not_say_on(
        indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {})
    add(p, clock, "on", log_rule("on"))
    add(p, clock, "wait", device_rule("wait"))
    add(p, clock, "off", log_rule("off"))
    add(p, clock, "dis", log_rule("dis", enabled=False))
    add(p, clock, "bad", log_rule("bad"))
    switch(p, clock, indigo, "off", "TurnOff")
    os.remove(folder_of(tmp_path) / "bad.json")
    advance(p, clock, 5, 3)
    shown = {}
    for auto_id in ("on", "wait", "off", "dis", "bad"):
        dev = device_of(indigo, auto_id)
        shown[auto_id] = [w[2][0]["uiValue"] for w in indigo.state_writes
                          if w[0] == dev.id and "onOffState" in w[1]][-1]
    assert shown == {"on": "on", "wait": "waiting", "off": "off", "dis": "disabled", "bad": "problem"}
    assert all(len(t) <= 12 for t in ui_values(indigo))
    dis = device_of(indigo, "dis")  # the real values and the status are unchanged by the shorter text
    assert dis.states["onOffState"] is True and dis.states["status"] == "on" and dis.states["specEnabled"] is False
    assert {a["id"]: a for a in call(p, indigo, "list")["automations"]}["dis"]["switch"] == "on"
