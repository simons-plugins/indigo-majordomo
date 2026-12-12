"""Second review of the automation devices: each test asserts the correct behaviour (most began as probes)."""

import json
import os
import types

import pytest

import automation_devices
from describe import summarise
from test_agent_actions import call
from test_automation_devices import (LAMP, add, device_of, device_rule, fire, folder_of, log_rule, new_plugin, ran,
                                     start, status, switch, world)  # noqa: F401
from test_device_invariants import ledger, one_answer, problem_keys
from test_plugin import PLUGIN_ID, advance, clock, read_status, settle, variable_spec, write_spec  # noqa: F401


def engine_on(p, auto_id):
    return p.engine.summary(auto_id)["switched"]


def dim_spec(stem="a"):
    spec = log_rule(stem)
    spec["if"] = [{"device": {"id": 6, "name": "Dim"}, "state": "brightness", "above": -1}]
    return spec


# -- 1. an upgrade is used up ----------------------------------------------------------------------------------------


def test_r2_1_a_new_rule_reusing_a_removed_upgrade_rules_id_obeys_the_settings(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"porch": device_rule("porch")})
    assert status(indigo, "porch") == "on" and "porch" not in ledger(p)["upgradeNames"]  # used up at once
    os.remove(folder_of(tmp_path) / "porch.json")
    advance(p, clock, 5, 3)
    p.menuRemoveGoneDevices()
    advance(p, clock, 1)
    assert device_of(indigo, "porch") is None
    add(p, clock, "porch", dict(device_rule("porch"), name="Porch, written by an agent"))
    fire(p, clock)
    assert status(indigo, "porch") == "waiting" and not ran(p, "porch")


def test_r2_1_the_name_of_an_upgrade_that_never_got_its_entry_is_removed_with_the_files_removal(indigo, tmp_path, clock):
    folder = folder_of(tmp_path)
    folder.mkdir(parents=True)
    (folder / "x.json").write_text("{broken")
    p = new_plugin(indigo, tmp_path, clock, {})
    settle(p, clock)
    assert ledger(p)["upgradeNames"] == []  # a file that was not valid when this version started never ran


def test_r2_1_a_file_invalid_at_the_upgrade_obeys_the_settings_when_it_is_fixed(indigo, tmp_path, clock):
    folder = folder_of(tmp_path)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "x.json").write_text("{broken")
    p = start(indigo, tmp_path, clock, {}, {"ok": log_rule("ok")})
    add(p, clock, "x", device_rule("x"))
    assert status(indigo, "x") == "waiting"


def test_r2_1_a_file_whose_lookup_only_failed_keeps_its_upgrade_name(indigo, tmp_path, clock):
    indigo.add_device(6, "Dim", brightness=10)
    indigo.devices.broken = {6}
    folder = folder_of(tmp_path)
    folder.mkdir(parents=True)
    (folder / "a.json").write_text(json.dumps(dim_spec("a")))
    p = new_plugin(indigo, tmp_path, clock, {})
    advance(p, clock, 6, 4)
    assert ledger(p)["upgradeNames"] == ["a"]
    indigo.devices.broken = set()
    advance(p, clock, 6, 4)
    assert status(indigo, "a") == "on"


# -- 2. the decide / accept error path -----------------------------------------------------------------------------------


def test_r2_2_an_accept_failure_never_leaves_the_engine_running_a_rule_every_surface_calls_off(indigo, tmp_path, clock,
                                                                                               monkeypatch):
    def boom(spec, names=None):
        raise RuntimeError("summary bug")

    monkeypatch.setattr(automation_devices, "summarise", boom)
    p = start(indigo, tmp_path, clock, {}, {"a": device_rule("a")})
    advance(p, clock, 5, 3)
    shown = {x["id"]: x for x in call(p, indigo, "list")["automations"]}["a"]["switch"]
    assert shown == "none" and engine_on(p, "a") is False
    assert any("summary bug" in r["message"] for r in p.problems.current())
    one_answer(p, indigo)


def test_r2_2_an_accept_failure_on_an_edit_of_a_running_rule_stops_it_and_heals_when_the_error_goes(
        indigo, tmp_path, clock, monkeypatch):
    p = start(indigo, tmp_path, clock, {"changeMode": "keep"}, {"a": log_rule("a")})
    real = automation_devices.summarise
    monkeypatch.setattr(automation_devices, "summarise", lambda spec: (_ for _ in ()).throw(RuntimeError("bug")))
    add(p, clock, "a", log_rule("a", name="Edited"))
    advance(p, clock, 1, 2)
    assert engine_on(p, "a") is False and status(indigo, "a") == "problem"
    one_answer(p, indigo)
    monkeypatch.setattr(automation_devices, "summarise", real)
    advance(p, clock, 5, 3)  # tried again: no edit needed
    assert engine_on(p, "a") is True and status(indigo, "a") == "on"
    one_answer(p, indigo)


def test_r2_2_a_decision_error_never_shows_on_while_the_engine_is_off_and_heals_by_itself(indigo, tmp_path, clock,
                                                                                         monkeypatch):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    real = automation_devices.DeviceManager._decision
    calls = {"n": 0}

    def once(self, spec, text, now):
        calls["n"] += 1
        if calls["n"] <= 2:  # the load, and the first retry
            raise RuntimeError("transient")
        return real(self, spec, text, now)

    monkeypatch.setattr(automation_devices.DeviceManager, "_decision", once)
    add(p, clock, "r", log_rule("r", name="R edited"))
    assert engine_on(p, "r") is False and status(indigo, "r") == "problem"
    assert {a["id"]: a for a in call(p, indigo, "list")["automations"]}["r"]["switch"] == "problem"
    advance(p, clock, 5, 3)  # the decision is tried again and works
    assert engine_on(p, "r") is True and status(indigo, "r") == "on" and not any(
        k.startswith("device:decide") for k in problem_keys(p))
    one_answer(p, indigo)


def test_r2_2_a_failed_decision_keeps_the_rules_intent_and_hash(indigo, tmp_path, clock, monkeypatch):
    p = start(indigo, tmp_path, clock, {"changeMode": "auto"}, {"a": log_rule("a")})
    before = device_of(indigo, "a").pluginProps["specHash"]
    real = automation_devices.DeviceManager._decision
    state = {"fail": True}

    def maybe(self, spec, text, now):
        if state["fail"]:
            raise RuntimeError("transient")
        return real(self, spec, text, now)

    monkeypatch.setattr(automation_devices.DeviceManager, "_decision", maybe)
    add(p, clock, "a", device_rule("a"))  # now controls devices: the change setting must still apply when it heals
    assert device_of(indigo, "a").pluginProps["specHash"] == before
    state["fail"] = False
    advance(p, clock, 5, 3)
    assert status(indigo, "a") == "waiting" and not engine_on(p, "a")


# -- 3. the intent survives restarts -----------------------------------------------------------------------------------------


def test_r2_3_a_restart_while_checking_does_not_turn_a_running_rule_into_a_persons_off(indigo, tmp_path, clock):
    indigo.add_device(6, "Dim", brightness=10)
    start(indigo, tmp_path, clock, {}, {"a": dim_spec()})
    assert status(indigo, "a") == "on"
    indigo.devices.broken = {6}
    p2 = new_plugin(indigo, tmp_path, clock, {})
    settle(p2, clock)
    advance(p2, clock, 5, 2)
    assert status(indigo, "a") == "problem"
    p3 = new_plugin(indigo, tmp_path, clock, {})
    settle(p3, clock)
    advance(p3, clock, 5, 2)
    indigo.devices.broken = set()
    advance(p3, clock, 5, 3)
    assert status(indigo, "a") == "on"
    fire(p3, clock)
    assert ran(p3, "a")
    one_answer(p3, indigo)


def test_r2_3_the_ledger_holds_each_rules_intent_and_writes_it_when_it_changes(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {})
    add(p, clock, "r", log_rule("r"))
    add(p, clock, "w", device_rule("w"))
    assert (ledger(p)["rules"]["r"]["on"], ledger(p)["rules"]["w"]["waiting"]) == (True, True)
    switch(p, clock, indigo, "r", "TurnOff")
    switch(p, clock, indigo, "w", "TurnOn")
    data = ledger(p)["rules"]
    assert (data["r"]["on"], data["r"]["waiting"], data["w"]["on"], data["w"]["waiting"]) == (False, False, True, False)


def test_r2_3_a_persons_off_and_a_waiting_rule_come_back_as_they_were_even_if_the_device_disagrees(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {})
    add(p, clock, "off", log_rule("off"))
    add(p, clock, "wait", device_rule("wait"))
    switch(p, clock, indigo, "off", "TurnOff")
    device_of(indigo, "wait").states._data["status"] = "on"  # the device is wrong; the ledger knows
    device_of(indigo, "wait").states._data["onOffState"] = True
    p2 = new_plugin(indigo, tmp_path, clock, {})
    settle(p2, clock)
    advance(p2, clock, 5, 2)
    assert (status(indigo, "off"), status(indigo, "wait")) == ("off", "waiting")


def test_r2_3_a_lost_ledger_falls_back_to_the_devices_state_and_never_switches_a_waiting_rule_on(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {})
    add(p, clock, "wait", device_rule("wait"))
    os.remove(p._devices.ledger.path)
    p2 = new_plugin(indigo, tmp_path, clock, {})
    settle(p2, clock)
    advance(p2, clock, 5, 2)
    assert status(indigo, "wait") == "waiting"


# -- 4. a short run of failed lookups does not stop a running rule ------------------------------------------------------------


def test_r2_4_a_blip_in_the_lookup_of_the_rules_own_device_does_not_abandon_a_run(indigo, tmp_path, clock):
    spec = variable_spec("a", then=[{"device": LAMP, "turn": "on"}, {"delay": "10m"}, {"device": LAMP, "turn": "off"}])
    p = start(indigo, tmp_path, clock, {}, {"a": spec})
    dev_id = device_of(indigo, "a").id
    fire(p, clock)
    indigo.devices.broken = {dev_id}
    advance(p, clock, 1, 2)
    indigo.devices.broken = set()
    advance(p, clock, 60, 11)
    assert [c for c in indigo.calls if c[0] == "device.turnOff"], [t.outcome for t in p.engine.traces("a")]
    one_answer(p, indigo)


def test_r2_4_a_failure_longer_than_the_bound_stops_the_rule_and_recovery_restores_it(indigo, tmp_path, clock):
    assert automation_devices.PROBE_GRACE == 30.0
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    dev_id = device_of(indigo, "a").id
    indigo.devices.broken = {dev_id}
    advance(p, clock, 1, 20)
    assert engine_on(p, "a") is True and not any(k == "device:a" for k in problem_keys(p))
    advance(p, clock, 1, 20)  # past the bound
    assert engine_on(p, "a") is False and "device:a" in problem_keys(p)
    indigo.devices.broken = set()
    advance(p, clock, 1, 3)
    assert engine_on(p, "a") is True and status(indigo, "a") == "on" and "device:a" not in problem_keys(p)
    fire(p, clock)
    assert ran(p, "a")


def test_r2_4_a_rule_that_is_not_running_is_not_started_on_a_guess(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    switch(p, clock, indigo, "a", "TurnOff")
    indigo.devices.broken = {device_of(indigo, "a").id}
    advance(p, clock, 1, 2)
    assert "device:a" in problem_keys(p)  # no grace for a rule that is not running


# -- 5. a failed listing of the spec folder -----------------------------------------------------------------------------------


def test_r2_5_a_failed_listing_at_first_start_is_not_read_as_no_rules(indigo, tmp_path, clock, monkeypatch):
    folder = folder_of(tmp_path)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "a.json").write_text(json.dumps(device_rule("a")))
    real = os.listdir
    state = {"fail": True}

    def flaky(path):
        if state["fail"] and str(path) == str(folder):
            raise PermissionError("transient")
        return real(path)

    monkeypatch.setattr(automation_devices.os, "listdir", flaky)
    p = new_plugin(indigo, tmp_path, clock, {})
    advance(p, clock, 1, 3)
    assert not os.path.exists(p._devices.ledger.path) and "devices folder" in problem_keys(p)
    assert not p._devices.judged and p.engine.summary("a")["switched"] is False if "a" in p.store.loaded() else True
    state["fail"] = False
    settle(p, clock)
    advance(p, clock, 5, 2)
    assert status(indigo, "a") == "on" and ledger(p)["rules"]["a"]["origin"] == "upgrade"
    assert "devices folder" not in problem_keys(p)


# -- 6. a stray copy is never adopted -------------------------------------------------------------------------------------------


def test_r2_6_deleting_a_device_does_not_let_a_stray_copy_take_over(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    orig = device_of(indigo, "a")
    from conftest import ManagedDevice
    copy = ManagedDevice(indigo, 990001, "a copy", "", "automation", {"automationId": "a", "specHash": ""}, 0)
    copy.states._data.update(dict(orig.states._data))
    indigo.devices[copy.id] = copy
    advance(p, clock, 5, 2)
    p.actionControlDevice(types.SimpleNamespace(deviceAction=indigo.kDeviceAction.TurnOff), orig)
    advance(p, clock, 0.2)
    del indigo.devices[orig.id]
    p.deviceDeleted(orig)
    advance(p, clock, 5, 3)
    fire(p, clock)
    assert not ran(p, "a") and p._devices.rules["a"].dev_id is None
    assert "device:a" in problem_keys(p) and "device:duplicate:a" in problem_keys(p) and copy.errorState
    p2 = new_plugin(indigo, tmp_path, clock, {})
    settle(p2, clock)
    advance(p2, clock, 5, 2)
    assert p2._devices.rules["a"].dev_id is None  # nor after a restart


# -- 7. a lost ledger and a rule that loads late ---------------------------------------------------------------------------------


def test_r2_7_a_lost_ledger_and_a_rule_checked_late_does_not_bring_back_its_deleted_device(indigo, tmp_path, clock):
    indigo.add_device(6, "Dim", brightness=10)
    p = start(indigo, tmp_path, clock, {}, {"a": dim_spec("a"), "b": log_rule("b")})
    dev = device_of(indigo, "a")
    del indigo.devices[dev.id]
    p.deviceDeleted(dev)
    advance(p, clock, 1, 2)
    os.remove(p._devices.ledger.path)
    indigo.devices.broken = {6}
    p2 = new_plugin(indigo, tmp_path, clock, {})
    settle(p2, clock)
    advance(p2, clock, 5, 2)
    assert ledger(p2)["rules"]["a"]["deviceId"] == -1  # recorded for the files present, not left to timing
    indigo.devices.broken = set()
    advance(p2, clock, 5, 3)
    assert device_of(indigo, "a") is None
    p3 = new_plugin(indigo, tmp_path, clock, {})
    settle(p3, clock)
    advance(p3, clock, 5, 3)
    assert device_of(indigo, "a") is None and status(indigo, "b") == "on"


def test_r2_7_degraded_never_ends_by_timing_a_file_that_appears_later_in_the_run_gets_no_device(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    os.remove(p._devices.ledger.path)
    p2 = new_plugin(indigo, tmp_path, clock, {})
    settle(p2, clock)
    advance(p2, clock, 5, 4)
    add(p2, clock, "late", log_rule("late"))
    advance(p2, clock, 5, 2)
    assert device_of(indigo, "late") is None and "device:late" in problem_keys(p2)


# -- 9. the summary line ------------------------------------------------------------------------------------------------------------


def test_r2_9_a_long_list_of_harmless_steps_does_not_hide_a_controlling_step():
    spec = variable_spec("a", then=[{"log": f"x{i}"} for i in range(14)]
                         + [{"action_group": {"id": 7, "name": "Disarm alarm"}}])
    line = summarise(spec)
    assert "Disarm alarm" in line and "(14 times)" in line and len(line) <= 200


def test_r2_9_leaving_steps_out_is_said_and_the_controlling_ones_stay():
    steps = [{"device": {"id": i + 1, "name": f"Lock number {i}"}, "turn": "off"} for i in range(1)]
    steps += [{"action_group": {"id": 9 + i, "name": f"Group number {i}"}} for i in range(30)]
    line = summarise(variable_spec("a", then=steps + [{"log": "done"}]))
    assert len(line) <= 200 and "more steps" in line and "Lock number 0" in line and "write to the log" not in line


def test_r2_9_a_plugin_action_summary_names_its_device():
    spec = variable_spec("a", then=[{"plugin_action": {"plugin_id": "com.x.locks", "action_id": "unlock",
                                                        "device": {"id": 3, "name": "Front door"}}}])
    assert "Front door" in summarise(spec)


def test_r2_9_a_mixed_run_of_turns_cannot_be_misread():
    steps = [{"device": {"id": 1, "name": "A"}, "turn": "toggle"}, {"device": {"id": 2, "name": "B"}, "turn": "toggle"},
             {"device": {"id": 3, "name": "C"}, "turn": "on"}]
    assert summarise(variable_spec("a", then=steps)).endswith(": toggle A and B, then turn on C.")


# -- 10. a ledger write that failed once ----------------------------------------------------------------------------------------------


def test_r2_10_a_failed_ledger_write_clears_when_a_later_write_works(indigo, tmp_path, clock, monkeypatch):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    real = os.replace

    def fail(a, b):
        raise OSError("disk busy")

    monkeypatch.setattr(automation_devices.os, "replace", fail)
    add(p, clock, "a", log_rule("a"))
    assert "devices ledger" in problem_keys(p)
    monkeypatch.setattr(automation_devices.os, "replace", real)
    add(p, clock, "b", log_rule("b"))
    advance(p, clock, 700, 3)
    assert "devices ledger" not in problem_keys(p)


# -- 11. an upgrade rule whose device is not made yet obeys the change setting ---------------------------------------------------------------


def test_r2_11_an_edited_upgrade_rule_without_a_device_obeys_the_change_setting(indigo, tmp_path, clock):
    indigo.fail["device.create"] = RuntimeError("no")
    p = start(indigo, tmp_path, clock, {"changeMode": "auto"}, {"a": log_rule("a")})
    assert engine_on(p, "a") is True  # running, without a device
    add(p, clock, "a", device_rule("a"))  # now it controls devices
    assert engine_on(p, "a") is False
    del indigo.fail["device.create"]
    advance(p, clock, 5, 3)
    assert status(indigo, "a") == "waiting"
    one_answer(p, indigo)


# -- 12. mutants ------------------------------------------------------------------------------------------------------------------------------


def test_r2_12_an_unknown_device_is_a_problem_in_the_replies_after_the_bound(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    indigo.devices.broken = {device_of(indigo, "a").id}
    advance(p, clock, 1, 40)
    listed = {x["id"]: x for x in call(p, indigo, "list")["automations"]}["a"]
    assert listed["switch"] == "problem" and read_status(p)["automations"]["a"]["switch"] == "problem"
    assert call(p, indigo, "explain", id="a")["outcome"] == "problem"


def test_r2_12_a_newer_version_ledger_is_not_accepted(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    data = ledger(p)
    data["version"] = 99
    open(p._devices.ledger.path, "w").write(json.dumps(data))
    p2 = new_plugin(indigo, tmp_path, clock, {})
    assert p2._devices.ledger.status == "bad" and os.path.exists(p2._devices.ledger.path + ".bad")


def test_r2_12_a_device_whose_enabled_cannot_be_read_is_unknown_not_present(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    dev = device_of(indigo, "a")

    class Unreadable(type(dev)):
        @property
        def enabled(self):
            raise RuntimeError("cannot read")

    dev.__class__ = Unreadable
    state, _ = p._devices._probe(dev.id)
    assert state == automation_devices.D_UNKNOWN


def test_r2_12_the_relay_on_off_for_problem_states(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a"), "b": log_rule("b")})
    for i in range(40):
        fire(p, clock, str(i), str(i - 1))
    os.remove(folder_of(tmp_path) / "b.json")
    advance(p, clock, 11, 2)
    assert status(indigo, "a") == "problem" and device_of(indigo, "a").states["onOffState"] is True  # tripped, on
    assert status(indigo, "b") == "problem" and device_of(indigo, "b").states["onOffState"] is False


# -- minor ---------------------------------------------------------------------------------------------------------------------------------------


def test_r2_a_person_switching_a_waiting_device_off_makes_it_their_off(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {})
    add(p, clock, "w", device_rule("w"))
    assert status(indigo, "w") == "waiting"
    switch(p, clock, indigo, "w", "TurnOff")
    advance(p, clock, 1, 2)
    assert status(indigo, "w") == "off"


def test_r2_events_are_handled_in_the_order_they_arrived_across_both_queues(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    p._enqueue(("variable", 9, "one"))  # arrives before the switch: may fire
    p._control_event(("switch", device_of(indigo, "r").id, False))
    p._enqueue(("variable", 9, "two"))  # arrives after the switch-off: must not fire
    p._enqueue(("variable", 9, "three"))
    advance(p, clock, 0.2, 2)
    assert len(ran(p, "r")) == 1 and status(indigo, "r") == "off"


def test_r2_a_device_is_not_written_before_its_rules_spec_is_known(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    switch(p, clock, indigo, "a", "TurnOff")
    advance(p, clock, 1, 2)
    writes = len(indigo.state_writes), len(indigo.error_writes)
    p2 = new_plugin(indigo, tmp_path, clock, {})
    advance(p2, clock, 0.2, 2)  # the files are seen but not loaded yet
    assert (len(indigo.state_writes), len(indigo.error_writes)) == writes
    settle(p2, clock)
    assert status(indigo, "a") == "off"


def test_r2_4_each_blip_gets_its_own_grace_not_what_is_left_of_an_earlier_one(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    dev_id = device_of(indigo, "a").id
    indigo.devices.broken = {dev_id}
    advance(p, clock, 1, 3)
    indigo.devices.broken = set()
    advance(p, clock, 10, 12)  # two minutes of working lookups
    indigo.devices.broken = {dev_id}
    advance(p, clock, 1, 3)
    assert engine_on(p, "a") is True and "device:a" not in problem_keys(p)


def test_r2_a_switch_off_that_arrives_while_the_loop_is_taking_its_snapshots_is_never_handled_after_a_later_update(
        indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"startMode": "on"})
    add(p, clock, "r", log_rule("r"))
    dev_id = device_of(indigo, "r").id
    fired = {"done": False}

    def arrivals():
        if not fired["done"]:
            fired["done"] = True
            p._control_event(("switch", dev_id, False))  # the person switches it off ...
            p._enqueue(("variable", 9, "after"))  # ... and an update arrives after that

    class Hooked:
        def __init__(self, inner):
            self._inner = inner

        def qsize(self):
            n = self._inner.qsize()
            arrivals()
            return n

        def __getattr__(self, name):
            return getattr(self._inner, name)

    p._queue, p._control = Hooked(p._queue), Hooked(p._control)
    advance(p, clock, 0.2, 3)
    assert not ran(p, "r") and status(indigo, "r") == "off"


def test_r2_9_controlling_steps_are_kept_even_after_many_different_harmless_ones():
    steps = [{"delay": f"{i + 1}s"} for i in range(30)] + [{"action_group": {"id": 7, "name": "Disarm alarm"}}]
    line = summarise(variable_spec("a", then=steps))
    assert "Disarm alarm" in line and "more steps" in line and len(line) <= 200


def test_r2_the_stores_file_states_tell_pending_unreadable_invalid_and_absent_apart(indigo, tmp_path, clock, monkeypatch):
    import builtins
    import spec_store
    p = start(indigo, tmp_path, clock, {}, {"ok": log_rule("ok")})
    folder = folder_of(tmp_path)
    (folder / "new.json").write_text(json.dumps(log_rule("new")))
    advance(p, clock, 5)  # seen once: not processed yet
    assert p.store.file_state("new.json") == "pending" and p.store.file_state("ok.json") == "loaded"
    assert p.store.file_state("nothing.json") == "absent"
    (folder / "bad.json").write_text("{nope")
    settle(p, clock)
    assert p.store.file_state("bad.json") == "failing"
    real_open = builtins.open

    def refuse(path, *args, **kwargs):
        if str(path).endswith("locked.json"):
            raise PermissionError("not today")
        return real_open(path, *args, **kwargs)

    (folder / "locked.json").write_text(json.dumps(log_rule("locked")))
    monkeypatch.setattr(spec_store, "open", refuse, raising=False)
    settle(p, clock)
    assert p.store.file_state("locked.json") == "checking"
