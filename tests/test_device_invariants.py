"""The invariants of the automation devices (docs/running.md, "The model"), and the faults reviews proved.

Each test names the invariant it guards. Most were written from probes against the first version of the devices.
"""

import json
import os
import types

import pytest

import automation_devices
import engine as engine_module
import spec_store
from bridge_check import assert_envelope
from describe import MAX_SUMMARY, summarise
from test_agent_actions import call
from test_automation_devices import (LAMP, add, device_of, device_rule, fire, folder_of, log_rule, new_plugin, ran,
                                     start, status, switch, world)  # noqa: F401
from test_plugin import PLUGIN_ID, advance, clock, read_status, settle, variable_spec, write_spec  # noqa: F401


def own_devices(indigo):
    return [d for d in indigo.devices.values() if getattr(d, "pluginId", None)]


def problem_keys(p):
    return [r["key"] for r in p.problems.current()]


def ledger(p):
    with open(p._devices.ledger.path, encoding="utf-8") as handle:
        return json.load(handle)


def one_answer(p, indigo):
    """I1: for every loaded rule the engine switch, the device, status.json and the agent replies agree."""
    listed = {a["id"]: a for a in call(p, indigo, "list")["automations"]}
    saved = p._status(True)["automations"]
    for auto_id in p.store.loaded():
        summary = p.engine.summary(auto_id)
        running = summary["switched"] and not summary["tripped"]
        shown = listed[auto_id]["switch"]
        assert saved[auto_id]["switch"] == shown, (auto_id, saved[auto_id]["switch"], shown)
        assert running == (shown in ("on", "on_no_device")), (auto_id, summary, shown)
        dev = device_of(indigo, auto_id)
        if shown in ("none", "on_no_device"):
            assert dev is None and listed[auto_id]["deviceId"] == 0
        elif dev is not None and getattr(dev, "enabled", True) and dev.states.get("status"):
            assert dev.states["status"] == shown, (auto_id, dev.states["status"], shown)
            assert dev.states["onOffState"] is (shown == "on" or (shown == "problem" and summary["switched"]))
    return listed


# -- I1 one answer -----------------------------------------------------------------------------------------------------


def test_i1_an_upgrade_rule_that_runs_without_a_device_says_so_everywhere(indigo, tmp_path, clock):
    indigo.fail["device.create"] = RuntimeError("Indigo says no")
    p = start(indigo, tmp_path, clock, {}, {"a": device_rule("a")})
    fire(p, clock)
    assert ran(p, "a") and any(c[0] == "device.turnOn" for c in indigo.calls)
    listed = {a["id"]: a for a in call(p, indigo, "list")["automations"]}["a"]
    assert listed["switch"] == "on_no_device" and listed["deviceId"] == 0
    explained = assert_envelope(call(p, indigo, "explain", id="a"), True)
    assert explained["switch"] == "on_no_device" and explained["wouldAct"] is True
    assert explained["outcome"] == "would_run" and "no device yet" in explained["summary"]
    assert read_status(p)["automations"]["a"]["switch"] == "on_no_device"
    assert p.engine.summary("a")["switched"] is True
    one_answer(p, indigo)



def test_i1_a_rule_that_does_not_run_and_has_no_device_is_none_everywhere(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    indigo.fail["device.create"] = RuntimeError("no")
    add(p, clock, "r", log_rule("r"))
    assert call(p, indigo, "explain", id="r")["outcome"] == "no_device"
    assert {a["id"]: a for a in call(p, indigo, "list")["automations"]}["r"]["switch"] == "none"
    assert p.engine.summary("r")["switched"] is False
    one_answer(p, indigo)



def test_i1_a_tripped_rule_is_a_problem_with_the_reason_and_switching_off_and_on_clears_it(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    for i in range(40):
        fire(p, clock, str(i), str(i - 1))
    assert p.engine.summary("a")["tripped"]
    advance(p, clock, 11, 2)
    dev = device_of(indigo, "a")
    assert dev.states["status"] == "problem" and "runaway" in dev.errorState
    assert call(p, indigo, "list")["automations"][0]["switch"] == "problem"
    assert read_status(p)["automations"]["a"]["switch"] == "problem"
    switch(p, clock, indigo, "a", "TurnOff")
    switch(p, clock, indigo, "a", "TurnOn")
    advance(p, clock, 1, 2)
    assert not p.engine.summary("a")["tripped"] and status(indigo, "a") == "on" and dev.errorState == ""
    one_answer(p, indigo)



def test_i1_the_engine_and_every_surface_agree_through_a_sequence_of_changes(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a"), "b": device_rule("b")})
    one_answer(p, indigo)
    switch(p, clock, indigo, "b", "TurnOff")
    one_answer(p, indigo)
    add(p, clock, "c", device_rule("c"))
    one_answer(p, indigo)
    os.remove(folder_of(tmp_path) / "a.json")
    advance(p, clock, 5, 3)
    listed = {a["id"]: a for a in call(p, indigo, "list")["automations"]}
    assert "a" not in listed and status(indigo, "a") == "problem"


# -- I2 fail closed ------------------------------------------------------------------------------------------------------------


def test_i2_a_decide_step_that_raises_loads_the_rule_switched_off_with_a_named_problem(indigo, tmp_path, clock, monkeypatch):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))

    def boom(self, spec, text, now):
        raise RuntimeError("decide exploded")

    monkeypatch.setattr(automation_devices.DeviceManager, "_decision", boom)
    add(p, clock, "r", device_rule("r"))
    fire(p, clock)
    assert not ran(p, "r") and p.engine.summary("r")["switched"] is False
    assert any("decide exploded" in r["message"] for r in p.problems.current())
    one_answer(p, indigo)



def test_i2_a_failed_lookup_of_the_rules_own_device_while_it_reloads_means_off_never_run(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    dev_id = device_of(indigo, "a").id
    (folder_of(tmp_path) / "a.json").write_text(json.dumps(device_rule("a")))
    advance(p, clock, 5)
    indigo.devices.broken = {dev_id}
    advance(p, clock, 5)  # the reload happens while the device lookup fails with something other than KeyError
    assert p.engine.summary("a")["switched"] is False
    assert any(r["key"] == "device:a" and "could not check" in r["message"] for r in p.problems.current())
    indigo.devices.broken = set()
    advance(p, clock, 5, 3)
    fire(p, clock)
    assert not ran(p, "a") and status(indigo, "a") == "waiting"  # the change setting applied: it now controls devices
    one_answer(p, indigo)



def test_i2_a_lookup_that_fails_is_neither_exists_nor_deleted(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    indigo.devices.broken = {device_of(indigo, "a").id}
    p._devices.dirty = True
    advance(p, clock, 5, 2)
    assert not any("deleted" in r["message"] for r in p.problems.current())
    assert [m for m in indigo.managed if m[0] == "device.create"] == [m for m in indigo.managed
                                                                      if m[0] == "device.create"][:1]  # none new


# -- I3 the ledger -------------------------------------------------------------------------------------------------------------
    one_answer(p, indigo)



def test_i3_discovery_writes_a_found_devices_id_into_an_entry_that_lacks_it(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"}, {"r": device_rule("r")})
    data = ledger(p)
    data["rules"]["r"]["deviceId"] = None  # the process died after device.create, before the ledger write
    open(p._devices.ledger.path, "w").write(json.dumps(data))
    p2 = new_plugin(indigo, tmp_path, clock, {"startMode": "on"})
    settle(p2, clock)
    assert ledger(p2)["rules"]["r"]["deviceId"] == device_of(indigo, "r").id
    dev = device_of(indigo, "r")
    del indigo.devices[dev.id]
    p2.deviceDeleted(dev)
    advance(p2, clock, 6, 3)
    assert device_of(indigo, "r") is None and not ran(p2, "r")
    assert "device:r" in problem_keys(p2)
    one_answer(p2, indigo)



def test_i3_a_failed_device_listing_at_start_is_retried_not_read_as_no_devices(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    real_iter = type(indigo.devices).iter
    state = {"n": 0}

    def flaky(self, filter=""):
        state["n"] += 1
        if state["n"] == 1:
            raise RuntimeError("server busy")
        return real_iter(self, filter)

    type(indigo.devices).iter = flaky
    try:
        p2 = new_plugin(indigo, tmp_path, clock, {})
    finally:
        pass
    try:
        advance(p2, clock, 0.2, 3)
        assert p2.engine.summary("a")["switched"] is False if "a" in p2.store.loaded() else True
        assert not any("deleted" in r["message"] for r in p2.problems.current())
        settle(p2, clock)
        advance(p2, clock, 5, 3)
    finally:
        type(indigo.devices).iter = real_iter
    fire(p2, clock)
    assert ran(p2, "a") and not any("deleted" in r["message"] for r in p2.problems.current())
    p2.menuRecreateDevices()
    advance(p2, clock, 1)
    assert len(own_devices(indigo)) == 1  # nothing was duplicated


@pytest.mark.parametrize("damage", ["corrupt", "unreadable_shape", "newer_version", "deleted_file"])
def test_i3_a_lost_or_bad_ledger_never_brings_back_a_deleted_device_or_switches_a_waiting_rule_on(
        indigo, tmp_path, clock, damage):
    p = start(indigo, tmp_path, clock, {"startMode": "off"}, {"a": log_rule("a"), "b": device_rule("b")})
    add(p, clock, "w", device_rule("w"))  # a new rule: waiting
    assert status(indigo, "w") == "waiting"
    gone = device_of(indigo, "b")
    del indigo.devices[gone.id]
    p.deviceDeleted(gone)
    advance(p, clock, 1)
    path = p._devices.ledger.path
    original = open(path).read()
    if damage == "deleted_file":
        os.remove(path)
    else:
        damaged = {"corrupt": "{bad", "unreadable_shape": '{"rules": 5}',
                   "newer_version": json.dumps({"version": 99, "rules": {}})}[damage]
        open(path, "w").write(damaged)
    (folder_of(tmp_path) / "late.json").write_text(json.dumps(log_rule("late")))  # added while the plugin was down
    p2 = new_plugin(indigo, tmp_path, clock, {"startMode": "off"})
    settle(p2, clock)
    advance(p2, clock, 5, 3)
    assert device_of(indigo, "b") is None and device_of(indigo, "late") is None  # nothing was made by itself
    assert status(indigo, "a") == "on" and status(indigo, "w") == "waiting"
    fire(p2, clock)
    assert ran(p2, "a") and not ran(p2, "w") and not ran(p2, "b") and not ran(p2, "late")
    assert {"device:b", "device:late"} <= set(problem_keys(p2))
    if damage != "deleted_file":
        assert open(path + ".bad").read() == damaged  # the bad file is kept exactly as it was found
        assert json.load(open(path))["version"] == automation_devices.LEDGER_VERSION  # and a good one was written
    p2.menuRecreateDevices()
    advance(p2, clock, 1, 2)
    assert status(indigo, "b") == "waiting" and status(indigo, "late") == "waiting"
    one_answer(p2, indigo)



def test_i3_a_bad_ledger_is_kept_aside_and_a_second_one_does_not_overwrite_the_first(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    path = p._devices.ledger.path
    open(path, "w").write("{first bad")
    p2 = new_plugin(indigo, tmp_path, clock, {})
    settle(p2, clock)
    open(path, "w").write("{second bad")
    p3 = new_plugin(indigo, tmp_path, clock, {})
    settle(p3, clock)
    assert open(path + ".bad").read() == "{first bad" and open(path + ".bad.1").read() == "{second bad"
    assert json.load(open(path))["rules"]["a"]["deviceId"] == device_of(indigo, "a").id
    one_answer(p3, indigo)



def test_i3_with_several_devices_for_one_rule_the_ledgers_id_wins_and_the_rest_are_marked_and_reported(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    first = device_of(indigo, "r")
    copy = indigo.device.create(protocol="plugin", name="copy", deviceTypeId="automation",
                                props={"automationId": "r", "specHash": "x"})
    older = indigo.device.create(protocol="plugin", name="older", deviceTypeId="automation",
                                 props={"automationId": "r", "specHash": "x"})
    p2 = new_plugin(indigo, tmp_path, clock, {})
    advance(p2, clock, 5, 3)
    assert p2._devices.rules["r"].dev_id == first.id
    assert "device:duplicate:r" in problem_keys(p2)
    assert copy.errorState and "not used" in copy.errorState and older.errorState
    assert first.errorState == ""
    del indigo.devices[copy.id]
    del indigo.devices[older.id]
    advance(p2, clock, 5, 3)
    assert "device:duplicate:r" not in problem_keys(p2)


# -- I4 deciding is pure, creating follows acceptance ----------------------------------------------------------------------------
    one_answer(p2, indigo)



def test_i4_a_spec_the_engine_refuses_leaves_no_device_no_ledger_entry_and_no_loaded_rule(indigo, tmp_path, clock, monkeypatch):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})

    def refuse(self, spec, now):
        raise RuntimeError("refused")

    monkeypatch.setattr(engine_module.Engine, "load_automation", refuse)
    add(p, clock, "r", log_rule("r"))
    assert device_of(indigo, "r") is None and "r" not in ledger(p)["rules"]
    assert [m for m in indigo.managed if m[0] == "device.create"] == []
    assert not any(a["id"] == "r" for a in call(p, indigo, "list")["automations"])
    one_answer(p, indigo)



def test_i4_a_refused_new_version_does_not_move_the_stored_hash(indigo, tmp_path, clock, monkeypatch):
    p = start(indigo, tmp_path, clock, {"startMode": "on", "changeMode": "auto"})
    add(p, clock, "r", log_rule("r"))
    before = device_of(indigo, "r").pluginProps["specHash"]
    real = engine_module.Engine.load_automation

    def refuse(self, spec, now):
        if len(spec["then"]) > 1:
            raise RuntimeError("refused")
        return real(self, spec, now)

    monkeypatch.setattr(engine_module.Engine, "load_automation", refuse)
    add(p, clock, "r", log_rule("r", then=[{"log": "a"}, {"log": "b"}]))
    advance(p, clock, 1, 3)
    assert device_of(indigo, "r").pluginProps["specHash"] == before
    monkeypatch.undo()
    add(p, clock, "r", log_rule("r", then=[{"log": "a"}, {"log": "b"}]))  # the same text accepted later
    assert device_of(indigo, "r").pluginProps["specHash"] != before
    one_answer(p, indigo)



def test_i4_deciding_creates_nothing_and_writes_nothing(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    manager = p._devices
    spec = log_rule("fresh")
    before = (list(indigo.managed), json.dumps(ledger(p)), len(indigo.state_writes))
    manager.decide(spec, json.dumps(spec), clock())
    assert (list(indigo.managed), json.dumps(ledger(p)), len(indigo.state_writes)) == before
    assert "fresh" not in manager.rules or manager.rules["fresh"].dev_id is None
    one_answer(p, indigo)



def test_i4_a_device_deleted_without_a_callback_is_found_on_a_reload_that_runs_before_reconcile(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    old = device_of(indigo, "a")
    (folder_of(tmp_path) / "a.json").write_text(json.dumps(device_rule("a")))
    advance(p, clock, 5)
    del indigo.devices[old.id]
    advance(p, clock, 5)
    assert device_of(indigo, "a") is None  # not recreated
    assert "device:a" in problem_keys(p)
    fire(p, clock)
    assert not ran(p, "a") and not any(c[0] == "device.turnOn" for c in indigo.calls)


# -- I5 upgrade by recorded names -------------------------------------------------------------------------------------------------
    one_answer(p, indigo)



def test_i5_the_files_present_at_the_first_start_are_recorded_and_are_the_upgrade_whenever_they_load(indigo, tmp_path, clock):
    folder = folder_of(tmp_path)
    folder.mkdir(parents=True)
    (folder / "b.json").write_text(json.dumps(device_rule("b")))
    p = new_plugin(indigo, tmp_path, clock, {"startMode": "off"})
    assert ledger(p)["upgradeNames"] == ["b"]  # recorded before anything loads
    advance(p, clock, 0.2, 60)  # the real loop cadence
    assert status(indigo, "b") == "on"
    one_answer(p, indigo)



def test_i5_a_transient_lookup_failure_on_first_load_does_not_turn_an_upgrade_rule_into_a_new_one(indigo, tmp_path, clock, monkeypatch):
    folder = folder_of(tmp_path)
    folder.mkdir(parents=True)
    (folder / "a.json").write_text(json.dumps(device_rule("a")))
    real = spec_store.check_references
    state = {"fail": True}

    def flaky(spec, resolver, **kw):
        if state["fail"]:
            return [spec_store.Problem("when", "server busy", spec_store.LOOKUP_FAILED)]
        return real(spec, resolver, **kw)

    monkeypatch.setattr(spec_store, "check_references", flaky)
    p = new_plugin(indigo, tmp_path, clock, {})
    advance(p, clock, 6, 4)
    state["fail"] = False
    advance(p, clock, 6, 4)
    assert status(indigo, "a") == "on" and ledger(p)["rules"]["a"]["origin"] == "upgrade"
    fire(p, clock)
    assert ran(p, "a")
    one_answer(p, indigo)



def test_i5_a_rule_added_after_the_first_start_is_new_however_early(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {})
    add(p, clock, "late", device_rule("late"))
    assert status(indigo, "late") == "waiting" and "late" not in ledger(p)["upgradeNames"]


# -- I6 loaded, failing and absent --------------------------------------------------------------------------------------------------
    one_answer(p, indigo)



def test_i6_a_spec_deleted_while_the_plugin_was_down_is_a_problem_and_off_after_the_restart(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    os.remove(folder_of(tmp_path) / "a.json")
    p2 = new_plugin(indigo, tmp_path, clock, {})
    settle(p2, clock)
    advance(p2, clock, 5, 4)
    dev = device_of(indigo, "a")
    assert dev.states["status"] == "problem" and dev.states["onOffState"] is False and dev.errorState
    assert read_status(p2)["device_mismatches"][0]["automation"] == "a"
    assert "device:gone:a" in problem_keys(p2)
    one_answer(p2, indigo)



def test_i6_a_spec_that_does_not_load_at_start_is_a_problem_and_off(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    (folder_of(tmp_path) / "a.json").write_text("{not json")
    p2 = new_plugin(indigo, tmp_path, clock, {})
    settle(p2, clock)
    advance(p2, clock, 5, 2)
    assert status(indigo, "a") == "problem" and read_status(p2)["device_mismatches"]
    one_answer(p2, indigo)



def test_i6_remove_deleted_devices_never_touches_a_spec_that_is_present_but_failing(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a"), "gone": log_rule("gone")})
    (folder_of(tmp_path) / "a.json").write_text("{typo")
    os.remove(folder_of(tmp_path) / "gone.json")
    settle(p, clock)
    advance(p, clock, 5, 2)
    p.menuRemoveGoneDevices()
    advance(p, clock, 1)
    assert device_of(indigo, "a") is not None and device_of(indigo, "gone") is None
    assert (folder_of(tmp_path) / "a.json").exists()
    one_answer(p, indigo)



def test_i6_remove_deleted_devices_does_nothing_before_the_first_complete_scan(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a"), "b": device_rule("b")})
    p2 = new_plugin(indigo, tmp_path, clock, {})
    p2.menuRemoveGoneDevices()
    advance(p2, clock, 0.2, 2)
    assert device_of(indigo, "a") is not None and device_of(indigo, "b") is not None
    settle(p2, clock)
    assert device_of(indigo, "a") is not None and status(indigo, "a") == "on"


@pytest.mark.parametrize("change_mode, expected", [("keep", "on"), ("auto", "on"), ("off", "waiting")])
def test_i6_a_transient_could_not_be_checked_on_an_edit_costs_the_rule_neither_its_switch_nor_its_device(
        indigo, tmp_path, clock, change_mode, expected):
    indigo.add_device(6, "Dim", brightness=10)
    spec = log_rule("a")
    spec["if"] = [{"device": {"id": 6, "name": "Dim"}, "state": "brightness", "above": -1}]
    p = start(indigo, tmp_path, clock, {"changeMode": change_mode}, {"a": spec})
    assert status(indigo, "a") == "on"
    (folder_of(tmp_path) / "a.json").write_text(json.dumps(dict(spec, name="A renamed")))
    advance(p, clock, 5)
    indigo.devices.broken = {6}
    advance(p, clock, 5, 2)
    assert status(indigo, "a") == "problem" and "device:gone:a" not in problem_keys(p)
    p.menuRemoveGoneDevices()
    advance(p, clock, 1)
    assert device_of(indigo, "a") is not None  # not treated as removed
    indigo.devices.broken = set()
    advance(p, clock, 5, 3)
    assert status(indigo, "a") == expected
    one_answer(p, indigo)



def test_i6_a_person_cannot_switch_on_a_device_whose_spec_is_failing_or_absent(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a"), "b": log_rule("b")})
    (folder_of(tmp_path) / "a.json").write_text("{typo")
    os.remove(folder_of(tmp_path) / "b.json")
    settle(p, clock)
    advance(p, clock, 5, 2)
    for auto_id in ("a", "b"):
        switch(p, clock, indigo, auto_id, "TurnOn")
        assert status(indigo, auto_id) == "problem" and device_of(indigo, auto_id).states["onOffState"] is False


# -- I7 the breaker and the gate cannot be bypassed from inside ------------------------------------------------------------------------


@pytest.mark.parametrize("step", [
    lambda dev: {"device": dev, "turn": "on"}, lambda dev: {"device": dev, "turn": "toggle"},
    lambda dev: {"device": dev, "brightness": 10}, lambda dev: {"device": dev, "heat_setpoint": 20},
    lambda dev: {"plugin_action": {"plugin_id": "com.x.y", "action_id": "go", "device": dev}}])
def test_i7_a_rule_cannot_switch_a_majordomo_device_its_own_or_another(indigo, tmp_path, clock, step):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "other", log_rule("other"))
    target = device_of(indigo, "other")
    ref = {"id": target.id, "name": target.name}
    attack = log_rule("attacker", then=[step(ref)])
    reply = assert_envelope(call(p, indigo, "validate", spec=json.dumps(attack)), True)
    assert reply["valid"] is False and any("Majordomo automation device" in x["message"] for x in reply["problems"])
    add(p, clock, "attacker", attack)
    assert "attacker" not in p.store.loaded() and device_of(indigo, "attacker") is None
    one_answer(p, indigo)



def test_i7_watching_another_rules_device_is_allowed_and_watching_your_own_is_refused(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "other", log_rule("other"))
    other = device_of(indigo, "other")
    watcher = log_rule("watcher")
    watcher["when"] = [{"device": {"id": other.id, "name": other.name}, "state": "runCount", "changes": True}]
    assert assert_envelope(call(p, indigo, "validate", spec=json.dumps(watcher)), True)["valid"] is True
    add(p, clock, "watcher", watcher)
    own = device_of(indigo, "watcher")
    selfish = dict(watcher, when=[{"device": {"id": own.id, "name": own.name}, "state": "runCount", "changes": True}])
    reply = assert_envelope(call(p, indigo, "validate", spec=json.dumps(selfish)), True)
    assert reply["valid"] is False and any("its own device" in x["message"] for x in reply["problems"])
    also = dict(watcher, **{"if": [{"device": {"id": own.id, "name": own.name}, "state": "lastResult", "equals": "x"}]})
    assert not assert_envelope(call(p, indigo, "validate", spec=json.dumps(also)), True)["valid"]


# -- the other fixes -----------------------------------------------------------------------------------------------------------------
    one_answer(p, indigo)



def test_summary_keeps_the_steps_when_cut_and_says_it_was_cut():
    triggers = [{"device": {"id": i + 1, "name": f"Sensor number {i}"}, "state": "motion", "becomes": True}
                for i in range(12)]
    spec = variable_spec("r", then=[{"device": {"id": 5, "name": "Front door lock"}, "turn": "off"}])
    spec["when"] = triggers
    line = summarise(spec)
    assert len(line) <= MAX_SUMMARY and "turn off Front door lock" in line and line.endswith(".")
    assert "..." in line.split(": ")[0]  # the cut is in the part that says when, and it shows


def test_summary_that_is_all_steps_is_cut_with_a_visible_marker_and_never_drops_the_head():
    steps = [{"device": {"id": i + 1, "name": f"Light number {i}"}, "brightness": 10} for i in range(40)]
    line = summarise(variable_spec("r", then=steps))
    assert len(line) <= MAX_SUMMARY and "more steps" in line and line.endswith(".")
    assert line.startswith("When variable v changes: ")


def test_summary_says_a_calendar_applies_to_every_trigger():
    spec = variable_spec("r", then=[{"log": "x"}])
    spec["when"] = [{"time": "09:00"}, {"device": {"id": 1, "name": "Motion"}, "state": "motion", "becomes": True}]
    spec["if"] = [{"calendar": {"weekday": ["weekends"]}}]
    assert summarise(spec).startswith("At 09:00 or when Motion motion becomes true, only on weekends: ")
    single = dict(spec, when=[{"time": "09:00"}])
    assert summarise(single).startswith("At 09:00 on weekends: ")


def test_a_restart_does_not_blank_the_run_states_and_the_last_run_is_the_one_shown(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    fire(p, clock, "1", "0")
    advance(p, clock, 11, 2)
    fire(p, clock, "2", "1")
    advance(p, clock, 11, 3)
    dev = device_of(indigo, "a")
    assert dev.states["runCount"] == 2
    second = p.engine.traces("a")[-1].when.astimezone().isoformat(timespec="seconds")
    assert dev.states["lastFired"] == second
    p2 = new_plugin(indigo, tmp_path, clock, {})
    settle(p2, clock)
    advance(p2, clock, 11, 3)
    assert (dev.states["runCount"], dev.states["lastResult"], dev.states["lastFired"]) == (2, "ran", second)
    fire(p2, clock, "3", "2")
    advance(p2, clock, 11, 3)
    assert dev.states["runCount"] == 3
    one_answer(p2, indigo)



def test_a_failed_run_state_write_is_retried(indigo, tmp_path, clock, monkeypatch):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    dev = device_of(indigo, "a")
    real = type(dev).updateStatesOnServer
    state = {"fail": 1}

    def flaky(self, changes):
        if state["fail"] and any(c["key"] == "runCount" for c in changes):
            state["fail"] = 0
            raise RuntimeError("server busy")
        return real(self, changes)

    monkeypatch.setattr(type(dev), "updateStatesOnServer", flaky)
    fire(p, clock)
    advance(p, clock, 11, 5)
    assert dev.states["runCount"] == 1 and dev.states["lastResult"] == "ran"
    one_answer(p, indigo)



def test_a_problem_stays_visible_after_any_state_write(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    os.remove(folder_of(tmp_path) / "a.json")
    advance(p, clock, 5, 3)
    dev = device_of(indigo, "a")
    assert dev.errorState
    p._devices.rules["a"].written.pop("summary", None)
    p._devices.rules["a"].summary = "something else"
    p._devices.dirty = True
    advance(p, clock, 1, 2)
    assert dev.states["summary"] == "something else" and dev.errorState
    one_answer(p, indigo)



def test_a_discovered_error_state_is_known_so_a_cleared_problem_is_cleared(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    dev = device_of(indigo, "a")
    dev.errorState = "left over from an earlier session"
    p2 = new_plugin(indigo, tmp_path, clock, {})
    settle(p2, clock)
    advance(p2, clock, 5, 2)
    assert dev.errorState == ""
    one_answer(p2, indigo)



def test_control_events_survive_a_flood_of_value_updates_and_the_overflow_message_stays_accurate(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    for i in range(plugin_max() + 50):
        p._enqueue(("variable", 9, str(i)))
    p.actionControlDevice(types.SimpleNamespace(deviceAction=indigo.kDeviceAction.TurnOff), device_of(indigo, "r"))
    for i in range(plugin_max()):
        p._enqueue(("variable", 9, f"more{i}"))
    advance(p, clock, 0.2, 2)
    assert status(indigo, "r") == "off"
    assert p._dropped >= 100 and any("were dropped" in r["message"] and str(p._dropped) in r["message"]
                                     for r in p.problems.current())


def plugin_max():
    import plugin as plugin_module
    return plugin_module.MAX_QUEUE
    one_answer(p, indigo)



def test_a_disabled_device_means_the_rule_does_not_run_with_its_own_reason_and_no_state_writes(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    dev = device_of(indigo, "r")
    dev.enabled = False
    p.deviceStopComm(dev)
    advance(p, clock, 1, 2)
    fire(p, clock)
    assert not ran(p, "r") and p.engine.summary("r")["switched"] is False
    assert any(r["key"] == "device:r" and "disabled" in r["message"] for r in p.problems.current())
    writes = len(indigo.state_writes)
    advance(p, clock, 1, 15)
    assert len(indigo.state_writes) == writes
    dev.enabled = True
    p.deviceStartComm(dev)
    advance(p, clock, 1, 3)
    fire(p, clock, "d", "c")
    assert ran(p, "r") and status(indigo, "r") == "on"
    one_answer(p, indigo)



def test_two_toggles_in_one_pass_cancel(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    dev = device_of(indigo, "r")
    action = types.SimpleNamespace(deviceAction=indigo.kDeviceAction.Toggle)
    p.actionControlDevice(action, dev)
    p.actionControlDevice(action, dev)
    advance(p, clock, 0.2)
    assert status(indigo, "r") == "on"
    p.actionControlDevice(action, dev)
    advance(p, clock, 0.2)
    assert status(indigo, "r") == "off"
    one_answer(p, indigo)



def test_the_config_dialog_explains_each_menu_with_a_label_field_not_a_description():
    import xml.etree.ElementTree as ET
    root = ET.parse(os.path.join(os.path.dirname(automation_devices.__file__), "PluginConfig.xml")).getroot()
    fields = list(root.iter("Field"))
    # <Description> is documented only for checkboxes (plugin-dev/reference/xml/configui/checkbox.md)
    assert not [d for f in fields if f.get("type") != "checkbox" for d in f.iter("Description")]
    menus = [f for f in fields if f.get("type") == "menu"]
    labels = {f.get("id"): f for f in fields if f.get("type") == "label"}
    assert [m.get("id") for m in menus] == ["startMode", "changeMode", "variablesControl"]
    for menu in menus:
        help_field = labels[menu.get("id") + "Help"]
        assert len(help_field.findtext("Label")) > 40
        assert list(root).index(help_field) == list(root).index(menu) + 1


def test_the_folder_is_found_by_the_documented_lookup(indigo, tmp_path, clock):
    indigo.devices.folder.create("Majordomo")
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    assert device_of(indigo, "r").folderId == next(f.id for f in indigo.devices.folders if f.name == "Majordomo")
    one_answer(p, indigo)



def test_changing_the_spec_hash_does_not_restart_the_device(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    dev = device_of(indigo, "r")
    old = types.SimpleNamespace(deviceTypeId="automation", pluginProps={"automationId": "r", "specHash": "a"})
    new = types.SimpleNamespace(deviceTypeId="automation", pluginProps={"automationId": "r", "specHash": "b"})
    assert p.didDeviceCommPropertyChange(old, new) is False
    other_old = types.SimpleNamespace(deviceTypeId="other", pluginProps={"x": 1})
    other_new = types.SimpleNamespace(deviceTypeId="other", pluginProps={"x": 2})
    assert p.didDeviceCommPropertyChange(other_old, other_new) is True and dev
    one_answer(p, indigo)



def test_a_new_waiting_rule_whose_device_was_never_written_starts_waiting_after_a_restart(indigo, tmp_path, clock, monkeypatch):
    p = start(indigo, tmp_path, clock, {})
    monkeypatch.setattr(automation_devices.DeviceManager, "reconcile", lambda self, *a, **k: None)
    add(p, clock, "w", device_rule("w"))  # the device is created, and the plugin stops before the first state write
    assert device_of(indigo, "w").states.get("status") is None
    monkeypatch.undo()
    p2 = new_plugin(indigo, tmp_path, clock, {})
    settle(p2, clock)
    assert status(indigo, "w") == "waiting"
    fire(p2, clock)
    assert not ran(p2, "w")
    one_answer(p2, indigo)



def test_recreate_missing_during_a_failing_upgrade_creation_does_not_stop_a_rule_meant_to_keep_running(indigo, tmp_path, clock):
    indigo.fail["device.create"] = RuntimeError("Indigo says no")
    p = start(indigo, tmp_path, clock, {}, {"a": device_rule("a")})
    p.menuRecreateDevices()
    advance(p, clock, 1, 2)
    fire(p, clock)
    assert ran(p, "a") and p.engine.summary("a")["switched"] is True


# == mutants the first version of these tests let through =======================================================
    one_answer(p, indigo)



def test_i2_a_rule_that_loads_while_the_device_listing_fails_is_off_then_decided_as_the_upgrade_when_it_works(
        indigo, tmp_path, clock):
    folder = folder_of(tmp_path)
    folder.mkdir(parents=True)
    (folder / "a.json").write_text(json.dumps(device_rule("a")))
    real_iter = type(indigo.devices).iter
    state = {"fail": True}

    def flaky(self, filter=""):
        if state["fail"]:
            raise RuntimeError("server busy")
        return real_iter(self, filter)

    type(indigo.devices).iter = flaky
    try:
        p = new_plugin(indigo, tmp_path, clock, {"startMode": "off"})
        advance(p, clock, 1, 8)
        assert "a" in p.store.loaded() and p.engine.summary("a")["switched"] is False
        assert [m for m in indigo.managed if m[0] == "device.create"] == []
        assert "devices list" in problem_keys(p)
        state["fail"] = False
        advance(p, clock, 1, 4)
    finally:
        type(indigo.devices).iter = real_iter
    assert status(indigo, "a") == "on" and p.engine.summary("a")["switched"] is True
    assert ledger(p)["rules"]["a"]["origin"] == "upgrade" and "devices list" not in problem_keys(p)
    one_answer(p, indigo)



def test_a_switch_event_for_a_device_the_plugin_does_not_know_is_a_warning_not_an_error(indigo, tmp_path, clock, caplog):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    p._control_event(("switch", 424242, True))
    advance(p, clock, 0.2, 2)
    assert "does not know which automation" in caplog.text and p.problems.current() == []
    one_answer(p, indigo)



def test_i6_a_refused_switch_on_leaves_no_intent_behind_so_the_spec_coming_back_is_waiting(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    good = (folder_of(tmp_path) / "a.json").read_text()
    (folder_of(tmp_path) / "a.json").write_text("{typo")
    settle(p, clock)
    advance(p, clock, 5, 2)
    switch(p, clock, indigo, "a", "TurnOn")  # refused
    (folder_of(tmp_path) / "a.json").write_text(good)
    settle(p, clock)
    advance(p, clock, 5, 2)
    assert status(indigo, "a") == "waiting"
    fire(p, clock)
    assert not ran(p, "a")
    one_answer(p, indigo)



def test_i1_switching_on_a_device_that_is_already_on_restarts_a_tripped_rule(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    for i in range(40):
        fire(p, clock, str(i), str(i - 1))
    assert p.engine.summary("a")["tripped"]
    switch(p, clock, indigo, "a", "TurnOn")
    assert not p.engine.summary("a")["tripped"]
    advance(p, clock, 1, 2)
    assert status(indigo, "a") == "on"
    one_answer(p, indigo)



def test_i6_the_removal_menu_waits_for_the_first_complete_scan_even_if_the_store_knows_no_files(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    p2 = new_plugin(indigo, tmp_path, clock, {})
    p2.store._files.clear()  # nothing seen yet: every file would look absent
    p2.store.first_scan_complete = False
    p2.menuRemoveGoneDevices()
    advance(p2, clock, 0.2, 2)
    assert device_of(indigo, "a") is not None
    one_answer(p2, indigo)



def test_recreate_missing_leaves_a_rule_whose_device_is_only_waiting_to_be_made_alone(indigo, tmp_path, clock):
    indigo.fail["device.create"] = RuntimeError("Indigo says no")
    p = start(indigo, tmp_path, clock, {}, {"a": device_rule("a")})
    del indigo.fail["device.create"]
    p.menuRecreateDevices()  # before the retry has had its turn
    advance(p, clock, 0.2, 2)
    assert p.engine.summary("a")["switched"] is True
    advance(p, clock, 5, 2)
    assert status(indigo, "a") == "on"  # made by the retry, as an upgrade: on
    fire(p, clock)
    assert ran(p, "a")
    one_answer(p, indigo)



def test_a_disabled_device_is_not_written_to_at_all_from_the_moment_it_is_disabled(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    advance(p, clock, 1, 3)
    dev = device_of(indigo, "r")
    writes = len(indigo.state_writes), len(indigo.error_writes), len(indigo.prop_writes)
    dev.enabled = False
    p.deviceStopComm(dev)
    advance(p, clock, 1, 15)
    assert (len(indigo.state_writes), len(indigo.error_writes), len(indigo.prop_writes)) == writes
    assert p.engine.summary("r")["switched"] is False
    one_answer(p, indigo)
