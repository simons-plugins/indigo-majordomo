"""Each automation as an Indigo device: creation, the switch, the settings, the upgrade, deletion, and honesty."""

import json
import os
import re
import types
import xml.etree.ElementTree as ET

import pytest

import automation_devices
import plugin as plugin_module
from bridge_check import assert_envelope
from describe import summarise
from test_agent_actions import Explodes, call
from test_plugin import PLUGIN_ID, advance, clock, read_status, settle, variable_spec, write_spec  # noqa: F401

BUNDLE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "Majordomo.indigoPlugin", "Contents",
                      "Server Plugin")
LAMP = {"id": 5, "name": "Lamp"}


def log_rule(stem="logonly", **extra):
    return dict(variable_spec(stem), **extra)


def device_rule(stem="ctrl", **extra):
    return dict(variable_spec(stem, then=[{"device": LAMP, "turn": "on"}]), **extra)


def variable_rule(stem="setvar"):
    return variable_spec(stem, then=[{"variable": {"id": 9, "name": "v"}, "set": "x"}])


@pytest.fixture(autouse=True)
def world(indigo):
    indigo.add_variable(9, "v", "x")
    indigo.add_device(5, "Lamp")
    return indigo


def folder_of(tmp_path):
    return tmp_path / "Preferences" / "Plugins" / PLUGIN_ID / "automations"


def new_plugin(indigo, tmp_path, clock, prefs=None):
    indigo.server.install_folder = str(tmp_path)
    p = plugin_module.Plugin(PLUGIN_ID, "Majordomo", "2026.5.0", dict(prefs or {}))
    p._clock, p._mono = clock, clock.monotonic
    assert p.startup() is None
    return p


def start(indigo, tmp_path, clock, prefs=None, files=None):
    """A plugin started with `files` (stem -> spec) already in the folder, and settled."""
    folder = folder_of(tmp_path)
    folder.mkdir(parents=True, exist_ok=True)
    for stem, data in (files or {}).items():
        (folder / f"{stem}.json").write_text(json.dumps(data))
    p = new_plugin(indigo, tmp_path, clock, prefs)
    if files:
        settle(p, clock)
    else:
        advance(p, clock, 5, 1)
    return p


def add(p, clock, stem, data):
    write_spec(p, stem, data)
    settle(p, clock)


def device_of(indigo, auto_id):
    found = [d for d in indigo.devices.values() if getattr(d, "pluginId", None) and
             d.pluginProps.get("automationId") == auto_id]
    assert len(found) <= 1
    return found[0] if found else None


def status(indigo, auto_id):
    dev = device_of(indigo, auto_id)
    return dev.states["status"] if dev else None


def fire(p, clock, new="b", old="a"):
    p.variableUpdated(types.SimpleNamespace(id=9, value=old), types.SimpleNamespace(id=9, value=new))
    advance(p, clock, 1)


def ran(p, auto_id):
    return [t for t in p.engine.traces(auto_id) if t.outcome == "ran"]


def switch(p, clock, indigo, auto_id, how):
    dev = device_of(indigo, auto_id)
    action = types.SimpleNamespace(deviceAction=getattr(indigo.kDeviceAction, how))
    p.actionControlDevice(action, dev)
    advance(p, clock, 0.2)


# -- the device ------------------------------------------------------------------------------------------------------


def test_a_rule_gets_a_relay_device_in_the_majordomo_folder_named_after_it_and_linked_by_id(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock)
    add(p, clock, "logonly", log_rule(name="Porch light"))
    dev = device_of(indigo, "logonly")
    assert dev.name == "Rule: Porch light" and dev.deviceTypeId == "automation"
    assert dev.pluginProps["automationId"] == "logonly" and dev.pluginProps["specHash"]
    assert dev.folderId == next(f.id for f in indigo.devices.folders if f.name == "Majordomo")
    assert dev.states["onOffState"] is True and dev.states["status"] == "on"
    assert dev.states["summary"] == summarise(log_rule(name="Porch light"))
    assert (dev.states["runCount"], dev.states["lastFired"], dev.states["lastResult"]) == (0, "", "")


def test_the_four_statuses_and_how_they_map_to_the_relay(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {})
    add(p, clock, "r", log_rule("r"))
    add(p, clock, "x", device_rule("x"))

    def shown(auto_id):
        dev = device_of(indigo, auto_id)
        ui = [w for w in indigo.state_writes if w[0] == dev.id and "onOffState" in w[1]][-1][2][0]["uiValue"]
        return dev.states["status"], dev.states["onOffState"], ui

    assert shown("r") == ("on", True, "on")
    assert shown("x") == ("waiting", False, "waiting")
    switch(p, clock, indigo, "r", "TurnOff")
    assert shown("r") == ("off", False, "off")
    os.remove(folder_of(tmp_path) / "x.json")
    advance(p, clock, 5, 3)
    assert shown("x") == ("problem", False, "problem")


def test_a_name_that_is_taken_gets_the_automation_id_added(indigo, tmp_path, clock):
    indigo.add_device(77, "Rule: Porch", kind="relay")
    p = start(indigo, tmp_path, clock)
    add(p, clock, "logonly", log_rule(name="Porch"))
    assert device_of(indigo, "logonly").name == "Rule: Porch (logonly)"


def test_a_folder_that_cannot_be_made_does_not_stop_the_device(indigo, tmp_path, clock, caplog):
    indigo.fail["folder.create"] = RuntimeError("no folders today")
    p = start(indigo, tmp_path, clock)
    add(p, clock, "logonly", log_rule())
    assert device_of(indigo, "logonly").folderId == 0 and "could not make the device folder" in caplog.text


def test_an_existing_folder_is_reused(indigo, tmp_path, clock):
    indigo.devices.folder.create("Majordomo")
    p = start(indigo, tmp_path, clock)
    add(p, clock, "a", log_rule("a"))
    add(p, clock, "b", log_rule("b"))
    assert [m for m in indigo.managed if m[0] == "folder.create"] == [("folder.create", "Majordomo")]
    assert device_of(indigo, "a").folderId == device_of(indigo, "b").folderId


# -- new rules and the first setting -----------------------------------------------------------------------------------


@pytest.mark.parametrize("start_mode, spec_fn, expected", [
    ("auto", log_rule, "on"), ("auto", device_rule, "waiting"), ("auto", variable_rule, "waiting"),
    ("on", log_rule, "on"), ("on", device_rule, "on"), ("off", log_rule, "waiting"), ("off", device_rule, "waiting"),
    (None, log_rule, "on"), (None, device_rule, "waiting"), ("nonsense", device_rule, "waiting")])
def test_new_automations_start_according_to_setting_one(indigo, tmp_path, clock, start_mode, spec_fn, expected):
    p = start(indigo, tmp_path, clock, {"startMode": start_mode} if start_mode else {})
    add(p, clock, "r", spec_fn("r"))
    assert status(indigo, "r") == expected
    fire(p, clock)
    assert bool(ran(p, "r")) is (expected == "on")


@pytest.mark.parametrize("variables_control, expected", [("yes", "waiting"), ("no", "on"), (None, "waiting")])
def test_setting_a_variable_counts_as_controlling_devices_per_setting_three(indigo, tmp_path, clock,
                                                                             variables_control, expected):
    prefs = {"variablesControl": variables_control} if variables_control else {}
    p = start(indigo, tmp_path, clock, prefs)
    add(p, clock, "setvar", variable_rule())
    assert status(indigo, "setvar") == expected


@pytest.mark.parametrize("then, controls", [
    ([{"log": "x"}], False), ([{"notify": {"message": "m"}}], False), ([{"delay": "5s"}], False),
    ([{"log": "x"}, {"delay": "5s"}, {"notify": {"message": "m"}}], False),
    ([{"device": LAMP, "turn": "on"}], True), ([{"device": LAMP, "brightness": 5}], True),
    ([{"action_group": {"id": 3, "name": "g"}}], True), ([{"log": "x"}, {"device": LAMP, "turn": "off"}], True),
    ([{"plugin_action": {"plugin_id": "a.b", "action_id": "go"}}], True)])
def test_what_controls_devices_means_any_step_other_than_log_notify_or_delay(then, controls):
    spec = variable_spec("r", then=then)
    assert automation_devices.controls_devices(spec, True) is controls
    assert automation_devices.controls_devices(spec, False) is controls


def test_a_variable_write_is_the_only_step_the_third_setting_changes():
    spec = variable_rule()
    assert automation_devices.controls_devices(spec, True) and not automation_devices.controls_devices(spec, False)


def test_a_new_rule_that_starts_waiting_says_so_in_the_log(indigo, tmp_path, clock, caplog):
    caplog.set_level("INFO")
    p = start(indigo, tmp_path, clock)
    add(p, clock, "ctrl", device_rule())
    assert "starts switched off" in caplog.text and "'Ctrl'" in caplog.text and "controls devices" in caplog.text


# -- the upgrade: rules already there the first time ----------------------------------------------------------------------


def test_rules_already_present_on_the_first_run_start_on_whatever_the_settings_say(indigo, tmp_path, clock):
    prefs = {"startMode": "off"}
    p = start(indigo, tmp_path, clock, prefs, {"a": log_rule("a"), "b": device_rule("b")})
    assert (status(indigo, "a"), status(indigo, "b")) == ("on", "on")
    fire(p, clock)
    assert ran(p, "a") and ran(p, "b")
    add(p, clock, "c", device_rule("c"))  # a rule added afterwards follows the setting
    assert status(indigo, "c") == "waiting"
    ledger = json.loads(open(p._devices.ledger.path).read())
    assert ledger["upgradeNames"] == []  # used up: the rules have their entries
    assert {k: v["origin"] for k, v in ledger["rules"].items()} == {"a": "upgrade", "b": "upgrade", "c": "new"}


class Crash(BaseException):
    """Stands in for the process dying: not an Exception, so nothing in the plugin catches it."""


def test_the_upgrade_survives_a_crash_half_way_through_creating_devices(indigo, tmp_path, clock, monkeypatch):
    prefs = {"startMode": "off"}
    folder = folder_of(tmp_path)
    folder.mkdir(parents=True)
    for stem in ("a", "b", "c"):
        (folder / f"{stem}.json").write_text(json.dumps(device_rule(stem)))
    p = new_plugin(indigo, tmp_path, clock, prefs)
    real = automation_devices.DeviceManager._create
    made = []

    def crashing(self, rule, entry, now, force_off=False):
        if made:
            raise Crash()  # the process dies while the second device is being made
        made.append(rule.auto_id)
        return real(self, rule, entry, now, force_off)

    monkeypatch.setattr(automation_devices.DeviceManager, "_create", crashing)
    with pytest.raises(Crash):
        settle(p, clock)
    ledger = json.loads(open(os.path.join(p._prefs_folder, automation_devices.LEDGER_FILE)).read())
    assert ledger["upgradeNames"] == ["c"]  # recorded before anything was made; a and b have their entries
    assert ledger["rules"][made[0]]["deviceId"] and any(v["deviceId"] is None for v in ledger["rules"].values())
    assert len([d for d in indigo.devices.values() if getattr(d, "pluginId", None)]) == 1
    monkeypatch.undo()
    # restart: the rest are made, all on, and a spec that appears now is new
    clock.mono += 1000
    p2 = new_plugin(indigo, tmp_path, clock, prefs)
    settle(p2, clock)
    assert [status(indigo, s) for s in ("a", "b", "c")] == ["on", "on", "on"]
    assert len([d for d in indigo.devices.values() if getattr(d, "pluginId", None)]) == 3
    add(p2, clock, "d", device_rule("d"))
    assert status(indigo, "d") == "waiting"


def test_a_restart_changes_nothing_for_rules_that_have_devices(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a"), "b": device_rule("b")})
    switch(p, clock, indigo, "b", "TurnOff")
    advance(p, clock, 1)
    writes = len(indigo.state_writes)
    p2 = new_plugin(indigo, tmp_path, clock, {"startMode": "off", "changeMode": "off"})
    settle(p2, clock)
    assert (status(indigo, "a"), status(indigo, "b")) == ("on", "off")  # a person's off stays off, on stays on
    assert len([d for d in indigo.devices.values() if getattr(d, "pluginId", None)]) == 2
    fire(p2, clock)
    assert ran(p2, "a") and not ran(p2, "b")
    assert len(indigo.state_writes) - writes <= 4  # a restart does not rewrite what is unchanged apart from a refresh






def test_a_device_that_cannot_be_made_during_the_upgrade_does_not_stop_a_running_rule(indigo, tmp_path, clock):
    indigo.fail["device.create"] = RuntimeError("Indigo says no")
    p = start(indigo, tmp_path, clock, {"startMode": "off"}, {"a": device_rule("a")})
    fire(p, clock)
    assert ran(p, "a") and device_of(indigo, "a") is None
    assert any(r["key"] == "device:create:a" for r in p.problems.current())
    assert p._devices.view(p.engine)["a"]["switch"] == "on_no_device"
    del indigo.fail["device.create"]
    advance(p, clock, 5)
    assert status(indigo, "a") == "on"  # made later, on, as an upgrade
    assert not any(r["key"] == "device:create:a" for r in p.problems.current())


def test_a_device_that_cannot_be_made_for_a_new_rule_means_the_rule_does_not_run_and_is_reported(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    indigo.fail["device.create"] = RuntimeError("Indigo says no")
    add(p, clock, "r", log_rule("r"))
    fire(p, clock)
    assert not ran(p, "r") and device_of(indigo, "r") is None
    assert any(r["key"] == "device:create:r" for r in p.problems.current())
    assert read_status(p)["problems"] and p._devices.view(p.engine)["r"]["switch"] == "none"
    del indigo.fail["device.create"]
    advance(p, clock, 5)
    assert status(indigo, "r") == "on"
    fire(p, clock, "c", "b")
    assert ran(p, "r")  # and once it has a device and is on, it runs


# -- changed rules and the second setting ----------------------------------------------------------------------------------


@pytest.mark.parametrize("change_mode, to_device_rule, expected", [
    ("auto", True, "waiting"), ("auto", False, "on"), ("keep", True, "on"), ("keep", False, "on"),
    ("off", True, "waiting"), ("off", False, "waiting"), (None, True, "waiting"), (None, False, "on")])
def test_a_changed_automation_follows_setting_two(indigo, tmp_path, clock, caplog, change_mode, to_device_rule, expected):
    caplog.set_level("INFO")
    prefs = {"startMode": "on"}
    if change_mode:
        prefs["changeMode"] = change_mode
    p = start(indigo, tmp_path, clock, prefs)
    add(p, clock, "r", log_rule("r"))
    assert status(indigo, "r") == "on"
    changed = device_rule("r") if to_device_rule else log_rule("r", name="Renamed")
    add(p, clock, "r", changed)
    assert status(indigo, "r") == expected
    if expected == "waiting":
        assert "was changed and is switched off" in caplog.text
    fire(p, clock)
    assert bool(ran(p, "r")) is (expected == "on")


def test_the_changed_and_switched_off_log_says_the_changed_rule_controls_devices_not_that_it_now_does(
        indigo, tmp_path, clock, caplog):
    caplog.set_level("INFO")
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    add(p, clock, "r", device_rule("r"))
    line = next(r.getMessage() for r in caplog.records if "was changed and is switched off" in r.getMessage())
    assert "the changed rule controls devices or runs actions" in line
    assert " now " not in line


def test_an_identical_text_touch_is_not_a_change_and_neither_is_a_restart(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on", "changeMode": "off"})
    add(p, clock, "r", device_rule("r"))
    assert status(indigo, "r") == "on"
    path = folder_of(tmp_path) / "r.json"
    os.utime(path, (1_800_000_000, 1_800_000_000))
    settle(p, clock)
    assert status(indigo, "r") == "on"
    p2 = new_plugin(indigo, tmp_path, clock, {"startMode": "on", "changeMode": "off"})
    settle(p2, clock)
    assert status(indigo, "r") == "on"


def test_a_spec_edited_while_the_plugin_was_down_is_a_change_when_it_comes_back(indigo, tmp_path, clock):
    prefs = {"startMode": "on", "changeMode": "auto"}
    p = start(indigo, tmp_path, clock, prefs)
    add(p, clock, "r", log_rule("r"))
    (folder_of(tmp_path) / "r.json").write_text(json.dumps(device_rule("r")))
    p2 = new_plugin(indigo, tmp_path, clock, prefs)
    settle(p2, clock)
    assert status(indigo, "r") == "waiting"


def test_a_change_leaves_a_rule_a_person_switched_off_as_off_not_waiting(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on", "changeMode": "auto"})
    add(p, clock, "r", log_rule("r"))
    switch(p, clock, indigo, "r", "TurnOff")
    assert status(indigo, "r") == "off"
    add(p, clock, "r", device_rule("r"))
    assert status(indigo, "r") == "off"


def test_a_waiting_rule_that_is_changed_again_stays_waiting_and_a_switched_on_one_is_not_forgotten(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "off", "changeMode": "keep"})
    add(p, clock, "r", device_rule("r"))
    assert status(indigo, "r") == "waiting"
    add(p, clock, "r", device_rule("r", name="Again"))
    assert status(indigo, "r") == "waiting"


# -- the switch -----------------------------------------------------------------------------------------------------------


def test_a_rule_with_its_device_off_does_not_run_and_on_it_does(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", device_rule("r"))
    switch(p, clock, indigo, "r", "TurnOff")
    assert status(indigo, "r") == "off" and device_of(indigo, "r").states["onOffState"] is False
    fire(p, clock, "b", "a")
    assert not ran(p, "r") and indigo.calls == []
    switch(p, clock, indigo, "r", "TurnOn")
    assert status(indigo, "r") == "on" and device_of(indigo, "r").states["onOffState"] is True
    fire(p, clock, "d", "c")
    assert len(ran(p, "r")) == 1 and indigo.calls[0][0] == "device.turnOn"


def test_switching_on_does_not_fire_from_a_change_made_while_off_or_a_time_that_passed(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    timed = variable_spec("timed", then=[{"log": "t"}])
    timed["when"] = [{"time": "12:30"}, {"variable": {"id": 9, "name": "v"}, "becomes": "go"}]
    add(p, clock, "timed", timed)
    switch(p, clock, indigo, "timed", "TurnOff")
    indigo.variables[9].value = "go"
    p.variableUpdated(types.SimpleNamespace(id=9, value="x"), types.SimpleNamespace(id=9, value="go"))
    advance(p, clock, 1)
    clock.move(31 * 60)  # 12:30 passes while it is off
    advance(p, clock, 0.2)
    switch(p, clock, indigo, "timed", "TurnOn")
    advance(p, clock, 1, 5)
    assert not ran(p, "timed")  # neither the earlier change nor the passed time fires it late
    assert not [t for t in p.engine.traces("timed") if t.outcome == "missed"]


def test_toggle_switches_the_other_way_and_a_person_switching_a_waiting_rule_on_clears_waiting(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {})
    add(p, clock, "r", device_rule("r"))
    assert status(indigo, "r") == "waiting"
    switch(p, clock, indigo, "r", "Toggle")
    assert status(indigo, "r") == "on"
    switch(p, clock, indigo, "r", "Toggle")
    assert status(indigo, "r") == "off"  # off by a person: not "waiting"


def test_a_spec_without_enabled_runs_when_its_device_is_on_and_not_when_it_is_off(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    assert status(indigo, "r") == "on"
    fire(p, clock)
    assert len(ran(p, "r")) == 1
    switch(p, clock, indigo, "r", "TurnOff")
    fire(p, clock, "c", "b")
    assert len(ran(p, "r")) == 1  # the device is the only switch: off stops it


@pytest.mark.parametrize("flag", [True, False])
def test_a_new_spec_with_an_enabled_key_is_refused_as_an_unknown_key_and_gets_no_device(indigo, tmp_path, clock, caplog,
                                                                                        flag):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r", enabled=flag))
    assert device_of(indigo, "r") is None and "r" not in p.store.loaded()
    failed = call(p, indigo, "list")["failedFiles"]
    assert [f["file"] for f in failed] == ["r.json"]
    message = failed[0]["problems"][0]["message"]
    assert failed[0]["problems"][0]["path"] == "enabled" and message.startswith("unknown key 'enabled'")
    assert "unknown key 'enabled'" in caplog.text  # the author is told in the log too


def test_a_running_rule_edited_to_add_an_enabled_line_stops_and_is_reported_never_left_running(indigo, tmp_path, clock):
    """The honest-failure case: the author believes they paused the rule. A file that no longer validates takes the
    old version out of the engine (the store's rule for every invalid edit), so it cannot go on running; its device
    says problem and the file is listed as failing with the reason. Any value of the line does it (an unknown key)."""
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    fire(p, clock)
    assert len(ran(p, "r")) == 1
    add(p, clock, "r", log_rule("r", enabled=True))
    assert "r" not in p.store.loaded()  # not in the engine
    with pytest.raises(KeyError):
        p.engine.traces("r")
    fire(p, clock, "c", "b")  # a trigger event arrives: nothing runs it
    assert status(indigo, "r") == "problem"
    dev = device_of(indigo, "r")
    assert dev is not None  # the device is kept: triggers and control pages may refer to it
    reasons = [x["message"] for x in p.problems.current()]
    assert any("r" in m for m in reasons)
    failed = call(p, indigo, "list")["failedFiles"]
    assert failed[0]["file"] == "r.json" and "unknown key 'enabled'" in failed[0]["problems"][0]["message"]
    assert not call(p, indigo, "list")["automations"]
    # the author takes the line out: the rule loads again, and (as after any failed edit) waits to be switched on
    add(p, clock, "r", log_rule("r"))
    assert "r" in p.store.loaded() and status(indigo, "r") == "waiting"
    fire(p, clock, "d", "c")
    assert not ran(p, "r")  # waiting does not run (and the engine began a fresh history)


def test_upgrade_a_restart_with_an_existing_on_device_and_a_file_still_carrying_enabled_true_fails_it_honestly(
        indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    dev = device_of(indigo, "r")
    assert dev.states["onOffState"] is True and status(indigo, "r") == "on"
    text = json.dumps(log_rule("r", enabled=True))  # the file as the previous version left it
    (folder_of(tmp_path) / "r.json").write_text(text)
    p2 = new_plugin(indigo, tmp_path, clock, {})  # the restart after installing the new version
    settle(p2, clock)
    assert status(indigo, "r") == "problem"
    assert dev.states["onOffState"] is False and dev.errorState  # not showing on, and the reason is set
    failed = call(p2, indigo, "list")["failedFiles"]
    assert [f["file"] for f in failed] == ["r.json"] and failed[0]["problems"][0]["path"] == "enabled"
    assert not call(p2, indigo, "list")["automations"] and "r" not in p2.store.loaded()
    fire(p2, clock)
    with pytest.raises(KeyError):
        p2.engine.traces("r")  # nothing is loaded, so nothing ran
    (folder_of(tmp_path) / "r.json").write_text(json.dumps(log_rule("r")))  # the line is taken out
    settle(p2, clock)
    assert status(indigo, "r") == "waiting" and dev.errorState == ""
    fire(p2, clock, "d", "c")
    assert not ran(p2, "r")


def test_a_device_that_still_carries_the_retired_specenabled_state_starts_cleanly(indigo, tmp_path, clock, caplog):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    dev = device_of(indigo, "r")
    dev.states._data["specEnabled"] = True  # a device made by the previous version
    before = len(indigo.state_writes)
    p2 = new_plugin(indigo, tmp_path, clock, {})
    settle(p2, clock)
    p2.deviceStartComm(dev)
    advance(p2, clock, 0.2)
    assert dev.id in indigo.state_list_refreshes  # the server re-reads the state list, which no longer has it
    switch(p2, clock, indigo, "r", "TurnOff")
    switch(p2, clock, indigo, "r", "TurnOn")
    written = {k for w in indigo.state_writes[before:] for k in w[1]}
    assert "specEnabled" not in written and "onOffState" in written
    assert status(indigo, "r") == "on" and dev.errorState == ""
    assert "specEnabled" not in caplog.text
    assert [r.getMessage() for r in caplog.records if r.levelname in ("ERROR", "WARNING")] == []
    fire(p2, clock)
    assert len(ran(p2, "r")) == 1


def test_the_switch_callback_only_enqueues_and_touches_nothing_else(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", device_rule("r"))
    dev = device_of(indigo, "r")
    p.engine, p.store, p._devices = Explodes(), Explodes(), Explodes()
    before = list(indigo.calls), list(indigo.managed), len(indigo.state_writes)
    for how in ("TurnOn", "TurnOff", "Toggle", "RequestStatus"):
        p.actionControlDevice(types.SimpleNamespace(deviceAction=getattr(indigo.kDeviceAction, how)), dev)
    p.deviceDeleted(dev)
    p.deviceStartComm(dev)
    p.menuRecreateDevices()
    p.menuRemoveGoneDevices()
    kinds = []
    while not p._control.empty():
        kinds.append(p._control.get_nowait()[:3])
    assert kinds == [("switch", dev.id, True), ("switch", dev.id, False), ("switch", dev.id, "toggle"),
                     ("deleted", dev.id, None), ("start", dev.id, None), ("menu", "recreate", None),
                     ("menu", "remove", None)]
    assert (list(indigo.calls), list(indigo.managed), len(indigo.state_writes)) == before
    assert "deviceDeleted" in p.base_calls  # the base class still stops the device


def test_other_devices_actions_and_other_types_are_ignored_by_the_callbacks(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {})
    p.actionControlDevice(types.SimpleNamespace(deviceAction=indigo.kDeviceAction.TurnOn), indigo.devices[5])
    p.deviceDeleted(indigo.devices[5])
    assert p._queue.empty() and p._control.empty()


# -- no feedback loop, few writes -----------------------------------------------------------------------------------------------


def test_the_plugins_own_state_writes_come_back_as_updates_that_queue_nothing(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    dev = device_of(indigo, "r")
    for _ in range(3):
        p.deviceUpdated(dev, dev)
    old = types.SimpleNamespace(id=dev.id, states={"status": "waiting", "onOffState": False})
    new = types.SimpleNamespace(id=dev.id, states={"status": "on", "onOffState": True})
    p.deviceUpdated(old, new)
    assert p._queue.empty()
    writes = len(indigo.state_writes)
    advance(p, clock, 1, 30)
    assert len(indigo.state_writes) == writes


def test_a_rule_may_watch_another_rules_device_and_that_is_queued_like_any_watched_state(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    dev = device_of(indigo, "r")
    watcher = variable_spec("watcher", then=[{"log": "seen"}])
    watcher["when"] = [{"device": {"id": dev.id, "name": dev.name}, "state": "onOffState", "changes": True}]
    add(p, clock, "watcher", watcher)
    switch(p, clock, indigo, "r", "TurnOff")  # the plugin writes the state; Indigo then calls deviceUpdated
    advance(p, clock, 1)
    flags = {"name": dev.name, "enabled": True, "errorState": ""}  # a real device always has these
    p.deviceUpdated(types.SimpleNamespace(id=dev.id, states={"onOffState": True}, **flags),
                    types.SimpleNamespace(id=dev.id, states={"onOffState": False}, **flags))
    advance(p, clock, 1)
    assert len(ran(p, "watcher")) == 1


def test_unchanged_states_are_not_written_again_and_changed_ones_are_written_once(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    advance(p, clock, 1, 10)
    count = len(indigo.state_writes)
    advance(p, clock, 1, 30)
    assert len(indigo.state_writes) == count and indigo.prop_writes == [] and indigo.error_writes == []
    add(p, clock, "r", log_rule("r", description="same rule, new text"))
    advance(p, clock, 1, 5)
    assert len(indigo.state_writes) == count  # same summary, same status: only the hash prop moved
    assert len(indigo.prop_writes) == 1
    add(p, clock, "r", log_rule("r", then=[{"log": "other"}, {"log": "more"}]))
    advance(p, clock, 1, 5)
    summary_writes = [w for w in indigo.state_writes[count:] if "summary" in w[1]]
    assert len(summary_writes) == 1 and len(indigo.state_writes) == count + 1


def test_run_related_states_are_written_at_most_every_ten_seconds_and_once_settled(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    advance(p, clock, 1, 3)
    base = len([w for w in indigo.state_writes if "runCount" in w[1]])
    for i in range(4):  # four runs inside a few seconds
        fire(p, clock, f"v{i + 1}", f"v{i}")
    mid = len([w for w in indigo.state_writes if "runCount" in w[1]])
    assert mid - base <= 1
    advance(p, clock, 1, 12)
    dev = device_of(indigo, "r")
    assert dev.states["runCount"] == 4 and dev.states["lastResult"] == "ran" and dev.states["lastFired"]
    assert len([w for w in indigo.state_writes if "runCount" in w[1]]) - base <= 2


def test_a_firing_whose_conditions_were_false_does_not_touch_the_device(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    data = log_rule("r")
    data["if"] = [{"variable": {"id": 9, "name": "v"}, "equals": "never"}]
    add(p, clock, "r", data)
    advance(p, clock, 1, 3)
    count = len(indigo.state_writes)
    for i in range(5):
        fire(p, clock, f"v{i + 1}", f"v{i}")
    advance(p, clock, 1, 15)
    assert len(indigo.state_writes) == count


# -- a deleted device -------------------------------------------------------------------------------------------------------------


def test_a_deleted_device_stops_the_rule_is_reported_and_is_not_recreated_and_the_menu_recreates_it_off(
        indigo, tmp_path, clock, caplog):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    dev = device_of(indigo, "r")
    del indigo.devices[dev.id]
    p.deviceDeleted(dev)
    advance(p, clock, 1)
    fire(p, clock)
    assert not ran(p, "r")
    assert any(r["key"] == "device:r" and "device was deleted" in r["message"] for r in p.problems.current())
    advance(p, clock, 5, 3)
    assert device_of(indigo, "r") is None  # not recreated by itself
    assert read_status(p)["device_mismatches"][0]["automation"] == "r"
    assert read_status(p)["automations"]["r"]["switch"] == "none"
    assert (folder_of(tmp_path) / "r.json").exists()
    p2 = new_plugin(indigo, tmp_path, clock, {"startMode": "on"})  # nor after a restart
    settle(p2, clock)
    assert device_of(indigo, "r") is None
    fire(p2, clock)
    assert not ran(p2, "r") and any(r["key"] == "device:r" for r in p2.problems.current())
    p2.menuRecreateDevices()
    advance(p2, clock, 1)
    assert status(indigo, "r") == "waiting" and device_of(indigo, "r").states["onOffState"] is False
    assert not any(r["key"] == "device:r" for r in p2.problems.current())
    fire(p2, clock, "e", "d")
    assert not ran(p2, "r")  # recreated off: it runs only when switched on
    switch(p2, clock, indigo, "r", "TurnOn")
    fire(p2, clock, "g", "f")
    assert len(ran(p2, "r")) == 1


def test_a_device_deleted_without_a_callback_is_noticed_on_the_next_pass(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    del indigo.devices[device_of(indigo, "r").id]
    p._devices.dirty = True
    advance(p, clock, 1)
    assert any(r["key"] == "device:r" for r in p.problems.current())
    fire(p, clock)
    assert not ran(p, "r")


def test_the_menu_with_nothing_missing_says_so_and_changes_nothing(indigo, tmp_path, clock, caplog):
    caplog.set_level("INFO")
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    before = len(indigo.managed)
    p.menuRecreateDevices()
    advance(p, clock, 1)
    assert "none were missing" in caplog.text and len(indigo.managed) == before


# -- a removed spec ---------------------------------------------------------------------------------------------------------------------


def test_a_removed_spec_leaves_its_device_marked_problem_and_off_and_a_menu_item_removes_it(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    add(p, clock, "keep", log_rule("keep"))
    os.remove(folder_of(tmp_path) / "r.json")
    advance(p, clock, 5, 3)
    dev = device_of(indigo, "r")
    assert dev is not None and dev.states["status"] == "problem" and dev.states["onOffState"] is False
    assert dev.errorState and "spec file" in dev.errorState
    assert any(r["key"] == "device:gone:r" for r in p.problems.current())
    assert read_status(p)["device_mismatches"][0]["automation"] == "r"
    switch(p, clock, indigo, "r", "TurnOn")  # a person cannot switch on a rule that is not there
    assert dev.states["status"] == "problem" and dev.states["onOffState"] is False
    p.menuRemoveGoneDevices()
    advance(p, clock, 1)
    assert device_of(indigo, "r") is None and device_of(indigo, "keep") is not None
    assert not any(r["key"].startswith("device") for r in p.problems.current())
    ledger = json.loads(open(p._devices.ledger.path).read())
    assert "r" not in ledger["rules"] and "keep" in ledger["rules"]
    assert not any(c[0] == "device.turnOn" for c in indigo.calls)


def test_a_spec_that_comes_back_is_waiting_until_switched_on(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    text = (folder_of(tmp_path) / "r.json").read_text()
    os.remove(folder_of(tmp_path) / "r.json")
    advance(p, clock, 5, 3)
    (folder_of(tmp_path) / "r.json").write_text(text)
    settle(p, clock)
    assert status(indigo, "r") == "waiting" and device_of(indigo, "r").errorState == ""
    fire(p, clock)
    assert not ran(p, "r")
    switch(p, clock, indigo, "r", "TurnOn")
    fire(p, clock, "d", "c")
    assert len(ran(p, "r")) == 1


def test_a_spec_that_comes_back_is_waiting_even_when_the_changed_setting_says_keep_it_on(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on", "changeMode": "keep"})
    add(p, clock, "r", device_rule("r"))
    assert status(indigo, "r") == "on"
    text = (folder_of(tmp_path) / "r.json").read_text()
    os.remove(folder_of(tmp_path) / "r.json")
    advance(p, clock, 5, 3)
    (folder_of(tmp_path) / "r.json").write_text(text)  # the same text, as a rollback of a deleted rule writes it
    settle(p, clock)
    assert status(indigo, "r") == "waiting"  # the intent was cleared when the file went; the setting is not consulted
    fire(p, clock)
    assert not ran(p, "r")


def test_a_spec_that_stops_loading_marks_the_device_problem(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    (folder_of(tmp_path) / "r.json").write_text("{not json")
    settle(p, clock)
    assert status(indigo, "r") == "problem"


# -- the summary and the agent actions -----------------------------------------------------------------------------------------------


def test_list_get_and_explain_report_the_device_side_truth_and_pass_the_bridge_check(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {})
    add(p, clock, "ctrl", device_rule("ctrl"))
    add(p, clock, "logonly", log_rule("logonly"))
    listing = assert_envelope(call(p, indigo, "list"), True)
    by_id = {a["id"]: a for a in listing["automations"]}
    assert by_id["ctrl"]["switch"] == "waiting" and by_id["logonly"]["switch"] == "on"
    assert by_id["ctrl"]["deviceId"] == device_of(indigo, "ctrl").id
    assert by_id["ctrl"]["summaryLine"] == summarise(device_rule("ctrl"))
    got = assert_envelope(call(p, indigo, "get", id="ctrl"), True)
    assert (got["switch"], got["deviceId"], got["summaryLine"]) == ("waiting", by_id["ctrl"]["deviceId"],
                                                                     by_id["ctrl"]["summaryLine"])
    waiting = assert_envelope(call(p, indigo, "explain", id="ctrl"), True)
    assert waiting["switch"] == "waiting" and waiting["wouldAct"] is False and waiting["outcome"] == "waiting"
    assert waiting["verdict"] == "true" and "waiting to be switched on" in waiting["summary"]
    assert waiting["summaryLine"] == got["summaryLine"]
    on = assert_envelope(call(p, indigo, "explain", id="logonly"), True)
    assert on["switch"] == "on" and on["wouldAct"] is True and on["outcome"] == "would_run"
    switch(p, clock, indigo, "logonly", "TurnOff")
    advance(p, clock, 1, 2)
    off = assert_envelope(call(p, indigo, "explain", id="logonly"), True)
    assert off["outcome"] == "switched_off" and off["wouldAct"] is False and off["switch"] == "off"
    spec = assert_envelope(call(p, indigo, "explain", spec=json.dumps(log_rule("fresh"))), True)
    assert spec["switch"] == "" and spec["summaryLine"] == summarise(log_rule("fresh")) and spec["wouldAct"] is True
    assert "no device yet" in {n["path"]: n["reason"] for n in spec["notChecked"]}["switch"]


def test_a_rule_without_a_device_is_reported_as_none_and_would_not_act(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    indigo.fail["device.create"] = RuntimeError("no")
    add(p, clock, "r", log_rule("r"))
    explained = assert_envelope(call(p, indigo, "explain", id="r"), True)
    assert explained["switch"] == "none" and explained["outcome"] == "no_device" and explained["wouldAct"] is False
    assert {a["id"]: a for a in call(p, indigo, "list")["automations"]}["r"]["deviceId"] == 0


def test_a_switched_off_rules_next_fire_is_empty_with_the_reason(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    timed = variable_spec("timed")
    timed["when"] = [{"time": "23:00"}]
    add(p, clock, "timed", timed)
    switch(p, clock, indigo, "timed", "TurnOff")
    advance(p, clock, 1, 2)
    reply = assert_envelope(call(p, indigo, "explain", id="timed"), True)
    item = json.loads(reply["whenJson"])[0]
    assert item["nextFire"] == "" and "switched off" in item["reason"]


def test_status_json_carries_the_switch_the_device_and_the_summary_of_every_rule(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {})
    add(p, clock, "ctrl", device_rule("ctrl"))
    advance(p, clock, 5, 2)
    entry = read_status(p)["automations"]["ctrl"]
    assert entry["switch"] == "waiting" and entry["device_id"] == device_of(indigo, "ctrl").id
    assert entry["plain_english"] == summarise(device_rule("ctrl")) and read_status(p)["device_mismatches"] == []


# -- the device files ------------------------------------------------------------------------------------------------------------------------


def test_devices_xml_declares_valid_state_ids_and_a_display_state_and_forbids_user_creation():
    root = ET.parse(os.path.join(BUNDLE, "Devices.xml")).getroot()
    device = root.find("Device")
    assert device.get("type") == "relay" and device.get("allowUserCreation") == "false"
    ids = [s.get("id") for s in device.iter("State")]
    assert ids == ["status", "summary", "lastFired", "lastResult", "runCount"]
    assert all(re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", i) for i in ids)  # camelCase ASCII, no underscore
    assert device.findtext("UiDisplayStateId") in ids
    options = [o.text for o in device.iter("Option")]
    assert options == ["on", "off", "waiting to be switched on", "problem"]
    hidden = {f.get("id") for f in device.iter("Field") if f.get("hidden") == "true"}
    assert hidden == {"automationId", "specHash"}


def test_menu_items_and_the_config_dialog_match_the_code():
    menu = ET.parse(os.path.join(BUNDLE, "MenuItems.xml")).getroot()
    for item in menu.iter("MenuItem"):
        assert item.get("id") and callable(getattr(plugin_module.Plugin, item.findtext("CallbackMethod")))
    assert [i.findtext("CallbackMethod") for i in menu.iter("MenuItem")] == ["menuRecreateDevices",
                                                                              "menuRemoveGoneDevices"]
    config = ET.parse(os.path.join(BUNDLE, "PluginConfig.xml")).getroot()
    menus = [f for f in config.iter("Field") if f.get("type") == "menu"]
    defaults = {f.get("id"): f.get("defaultValue") for f in menus}
    settings = automation_devices.Settings({})
    assert defaults == {"startMode": settings.start, "changeMode": settings.change, "variablesControl": "yes"}
    for field in menus:
        values = [o.get("value") for o in field.iter("Option")]
        assert defaults[field.get("id")] in values
        assert len(field.findtext("Label")) <= 24  # the longest Label sets the width of the label column
    assert [o.get("value") for o in config.find("Field[@id='startMode']").iter("Option")] == ["auto", "on", "off"]


def test_the_state_list_of_an_existing_device_is_refreshed_when_it_starts(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    dev = device_of(indigo, "r")
    p.deviceStartComm(dev)
    assert indigo.state_list_refreshes == []  # the callback only queued it
    advance(p, clock, 0.2)
    assert indigo.state_list_refreshes == [dev.id]


def test_two_devices_for_one_automation_are_reported_and_only_the_first_is_used(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    first = device_of(indigo, "r")
    indigo.device.create(protocol="plugin", name="copy", deviceTypeId="automation",
                         props={"automationId": "r", "specHash": "x"})
    p2 = new_plugin(indigo, tmp_path, clock, {})
    assert p2._devices.rules["r"].dev_id == first.id
    assert any(r["key"] == "device:duplicate:r" for r in p2.problems.current())


# == review of the tests themselves: behaviour nothing pinned ====================================================


def test_switching_a_rule_to_the_state_it_is_already_in_does_nothing(indigo, tmp_path, clock, caplog):
    caplog.set_level("INFO")
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    advance(p, clock, 1, 3)
    writes, lines = len(indigo.state_writes), caplog.text.count("switched on")
    switch(p, clock, indigo, "r", "TurnOn")
    advance(p, clock, 1, 3)
    assert len(indigo.state_writes) == writes and caplog.text.count("switched on") == lines




def test_the_menu_does_not_recreate_a_device_for_a_rule_whose_spec_is_gone(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    dev = device_of(indigo, "r")
    os.remove(folder_of(tmp_path) / "r.json")
    advance(p, clock, 5, 3)
    del indigo.devices[dev.id]
    p.deviceDeleted(dev)
    p.menuRecreateDevices()
    advance(p, clock, 1, 2)
    assert device_of(indigo, "r") is None


def test_a_device_of_another_plugin_with_the_same_type_id_is_ignored_by_the_delete_callback(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {})
    foreign = types.SimpleNamespace(id=1, pluginId="com.someone.else", deviceTypeId="automation")
    p.deviceDeleted(foreign)
    assert p._queue.empty() and p._control.empty()


def test_the_menu_removal_does_not_report_its_own_deletion_as_a_mismatch(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    dev = device_of(indigo, "r")
    os.remove(folder_of(tmp_path) / "r.json")
    advance(p, clock, 5, 3)
    p.menuRemoveGoneDevices()
    advance(p, clock, 1)
    p.deviceDeleted(dev)  # Indigo calls back for the device the plugin just deleted
    advance(p, clock, 1)
    assert p.problems.current() == []
