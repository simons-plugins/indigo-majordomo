"""The `remove_devices` agent action (ADR-0016): the menu item's own code, asked for by an agent."""

import json
import os
import threading

import pytest

import agent_actions
from bridge_check import assert_envelope
from test_agent_actions import call, loaded, props  # noqa: F401
from test_plugin import PLUGIN_ID, advance, clock, plugin, settle, variable_spec, write_spec  # noqa: F401


def device_of(indigo, auto_id):
    return next((d for d in indigo.devices.values()
                 if getattr(d, "pluginId", "") == PLUGIN_ID and d.pluginProps.get("automationId") == auto_id), None)


def deletes(indigo):
    return [m for m in indigo.managed if m[0] == "device.delete"]


def gone(plugin, clock, *ids):
    """Delete these rules' files and let the plugin notice, as after a delete action or a hand delete."""
    for auto_id in ids:
        os.remove(os.path.join(plugin.store.folder, f"{auto_id}.json"))
    settle(plugin, clock)
    advance(plugin, clock, 1, 3)


def remove(plugin, indigo, clock, **kwargs):
    """Call the action the way Indigo does, on another thread, while this thread runs the plugin's loop."""
    box = {}
    thread = threading.Thread(target=lambda: box.update(reply=call(plugin, indigo, "remove_devices", **kwargs)))
    thread.start()
    for _ in range(200):
        if not thread.is_alive():
            break
        advance(plugin, clock, 0.2)
        thread.join(0.01)
    thread.join(5)
    assert not thread.is_alive(), "the action never answered"
    return box["reply"]


def ledger(plugin):
    with open(plugin._devices.ledger.path, encoding="utf-8") as handle:
        return json.load(handle)["rules"]


# -- what it removes --------------------------------------------------------------------------------------------


def test_with_no_id_it_removes_every_leftover_device_and_reports_each(loaded, indigo, clock):
    kept = device_of(indigo, "a")
    victim = device_of(indigo, "123")
    victim_id, victim_name = victim.id, victim.name
    gone(loaded, clock, "123")
    reply = assert_envelope(remove(loaded, indigo, clock), True)
    assert reply["removed"] == [{"id": "123", "deviceId": victim_id, "deviceName": victim_name}]
    assert reply["removedCount"] == 1 and reply["failed"] == [] and reply["failedCount"] == 0
    assert "refer to nothing" in reply["note"]
    assert device_of(indigo, "123") is None and device_of(indigo, "a") is kept
    assert "123" not in ledger(loaded) and "a" in ledger(loaded)
    assert deletes(indigo) == [("device.delete", victim_id)]


def test_with_an_id_it_removes_only_that_rules_device(loaded, indigo, clock):
    gone(loaded, clock, "a", "123")
    reply = assert_envelope(remove(loaded, indigo, clock, id="a"), True)
    assert [r["id"] for r in reply["removed"]] == ["a"] and reply["id"] == "a"
    assert device_of(indigo, "a") is None and device_of(indigo, "123") is not None
    assert "123" in ledger(loaded)
    again = assert_envelope(remove(loaded, indigo, clock), True)  # the other one is still a leftover
    assert [r["id"] for r in again["removed"]] == ["123"]


def test_nothing_to_remove_is_ok_with_empty_lists_and_says_so(loaded, indigo, clock):
    reply = assert_envelope(remove(loaded, indigo, clock), True)
    assert reply["removed"] == [] and reply["failed"] == [] and reply["forgotten"] == []
    assert reply["removedCount"] == 0 and "nothing was removed" in reply["note"].lower()
    assert deletes(indigo) == []


def test_a_rule_whose_device_was_already_deleted_by_hand_is_forgotten_not_reported_as_removed(loaded, indigo, clock):
    dev = device_of(indigo, "a")
    del indigo.devices[dev.id]
    loaded.deviceDeleted(dev)
    advance(loaded, clock, 1, 3)
    gone(loaded, clock, "a")
    reply = assert_envelope(remove(loaded, indigo, clock, id="a"), True)
    assert reply["removed"] == [] and reply["forgotten"] == [{"id": "a"}] and reply["forgottenCount"] == 1
    assert deletes(indigo) == [] and "a" not in ledger(loaded)


# -- what it refuses ----------------------------------------------------------------------------------------------


def test_a_rule_that_still_exists_is_refused_and_its_device_is_never_deleted(loaded, indigo, clock):
    indigo.fail["device.delete"] = RuntimeError("must not be called")  # a call would be recorded and reported
    before = device_of(indigo, "a").id
    reply = assert_envelope(remove(loaded, indigo, clock, id="a"), False)
    assert "still exists" in reply["error"] and "delete" in reply["error"]
    assert reply["removed"] == [] and reply["failed"] == []
    assert deletes(indigo) == [] and device_of(indigo, "a").id == before
    assert assert_envelope(remove(loaded, indigo, clock), True)["removed"] == []  # and none without an id either
    assert deletes(indigo) == []


def test_a_file_that_is_there_but_fails_to_load_is_a_rule_that_still_exists(loaded, indigo, clock):
    with open(os.path.join(loaded.store.folder, "a.json"), "w", encoding="utf-8") as handle:
        handle.write("{ not json")
    settle(loaded, clock)
    advance(loaded, clock, 1, 3)
    reply = assert_envelope(remove(loaded, indigo, clock, id="a"), False)
    assert "still exists" in reply["error"] and deletes(indigo) == [] and device_of(indigo, "a") is not None
    assert remove(loaded, indigo, clock)["removed"] == []
    assert deletes(indigo) == []


def test_an_id_with_no_leftover_device_is_a_refusal_not_a_quiet_success(loaded, indigo, clock):
    reply = assert_envelope(remove(loaded, indigo, clock, id="never-existed"), False)
    assert "never-existed" in reply["error"] and "no leftover" in reply["error"]
    assert deletes(indigo) == [] and reply["removed"] == []


def test_an_id_that_is_not_an_id_is_refused_before_anything_is_asked_of_the_loop(loaded, indigo):
    loaded._control_event = lambda item: pytest.fail("the loop was asked")
    reply = assert_envelope(call(loaded, indigo, "remove_devices", id="../x"), False)
    assert "not a valid automation id" in reply["error"]


@pytest.mark.parametrize("how", ["folder", "loading", "devices"])
@pytest.mark.parametrize("target", [None, "a"])
def test_when_it_cannot_tell_what_is_left_over_it_refuses_and_deletes_nothing(loaded, indigo, clock, how, target):
    gone(loaded, clock, "a")
    indigo.fail["device.delete"] = RuntimeError("must not be called")
    if how == "folder":
        loaded.store.folder_error = "could not list the folder: Permission denied"
    elif how == "loading":
        loaded.store.first_scan_complete = False
    else:
        loaded._devices.discovery_ok = False
    kwargs = {} if target is None else {"id": target}
    reply = assert_envelope(remove(loaded, indigo, clock, **kwargs), False)
    assert "nothing was removed" in reply["error"]
    assert reply["removed"] == [] and reply["removedCount"] == 0
    assert deletes(indigo) == []
    assert device_of(indigo, "a") is not None and "a" in ledger(loaded)


def test_the_reason_it_cannot_tell_is_named(loaded, indigo, clock):
    loaded.store.folder_error = "could not list the folder: Permission denied"
    assert "Permission denied" in remove(loaded, indigo, clock)["error"]
    loaded.store.folder_error = None
    loaded.store.first_scan_complete = False
    assert "still loading" in remove(loaded, indigo, clock)["error"]


def test_a_loop_that_does_not_answer_is_a_failed_call_and_the_request_is_withdrawn(loaded, indigo, clock, monkeypatch):
    gone(loaded, clock, "a")
    monkeypatch.setattr(agent_actions, "REMOVE_CLAIM_WAIT", 0.05)
    reply = assert_envelope(call(loaded, indigo, "remove_devices"), False)  # nothing runs the loop meanwhile
    assert "withdrawn" in reply["error"] and "nothing was removed" in reply["error"]
    advance(loaded, clock, 0.2, 3)  # the loop gets to the queued request afterwards: it must not act on it
    assert deletes(indigo) == [] and device_of(indigo, "a") is not None


# -- one failing device -------------------------------------------------------------------------------------------


def test_a_device_that_will_not_delete_is_reported_failed_and_does_not_stop_the_others(loaded, indigo, clock):
    gone(loaded, clock, "a", "123")
    stuck = device_of(indigo, "a").id
    real = indigo.device.delete

    def delete(dev_id):
        if dev_id == stuck:
            raise RuntimeError("Indigo refused")
        return real(dev_id)

    indigo.device.delete = delete
    reply = assert_envelope(remove(loaded, indigo, clock), False)
    assert [r["id"] for r in reply["removed"]] == ["123"]
    assert [(f["id"], f["deviceId"]) for f in reply["failed"]] == [("a", stuck)]
    assert "Indigo refused" in reply["failed"][0]["error"] and reply["failed"][0]["deviceName"]
    assert reply["removedCount"] == 1 and reply["failedCount"] == 1
    assert "1 of 2" in reply["error"] and "failed" in reply["error"]
    assert device_of(indigo, "a") is not None and device_of(indigo, "123") is None
    assert "a" in ledger(loaded) and "123" not in ledger(loaded)
    del indigo.device.delete  # the fault clears: asking again removes it
    again = assert_envelope(remove(loaded, indigo, clock), True)
    assert [r["id"] for r in again["removed"]] == ["a"] and device_of(indigo, "a") is None


# -- the menu item and the shared code ----------------------------------------------------------------------------


def test_the_menu_item_and_the_action_run_the_same_function(loaded, indigo, clock, monkeypatch):
    seen = []
    real = loaded._devices.remove_gone
    monkeypatch.setattr(loaded._devices, "remove_gone", lambda now, only=None: seen.append(only) or real(now, only))
    gone(loaded, clock, "a", "123")
    loaded.menuRemoveGoneDevices()
    advance(loaded, clock, 1)
    assert seen == [None] and device_of(indigo, "a") is None and device_of(indigo, "123") is None
    remove(loaded, indigo, clock, id="a")
    assert seen == [None, "a"]


def test_the_menu_item_gets_the_same_cannot_tell_guard(loaded, indigo, clock, caplog):
    gone(loaded, clock, "a")
    loaded.store.folder_error = "could not list the folder: Permission denied"
    loaded.menuRemoveGoneDevices()
    advance(loaded, clock, 1)
    assert deletes(indigo) == [] and device_of(indigo, "a") is not None
    assert "nothing was removed" in caplog.text and "Permission denied" in caplog.text


def test_the_menu_item_still_works_as_before(loaded, indigo, clock):
    gone(loaded, clock, "a")
    loaded.menuRemoveGoneDevices()
    advance(loaded, clock, 1)
    assert device_of(indigo, "a") is None and device_of(indigo, "123") is not None
    assert "a" not in ledger(loaded)


# -- the reply and the declaration ---------------------------------------------------------------------------------


def test_the_reply_has_the_same_keys_whatever_happens_and_no_key_is_an_id(loaded, indigo, clock):
    gone(loaded, clock, "123")
    ok = remove(loaded, indigo, clock)
    refused = remove(loaded, indigo, clock, id="123")  # already removed
    empty = remove(loaded, indigo, clock)
    assert ok["removed"][0]["id"] == "123"  # a numeric rule id is a value, never a key
    assert set(ok) == set(refused) == set(empty)
    for reply in (ok, refused, empty):
        assert_envelope(reply, reply["ok"])  # also walks every key at every depth: letters only


def test_before_the_plugin_has_started_it_is_a_failed_call(plugin, indigo):
    plugin._agent = None
    reply = plugin.action_remove_devices(props(indigo))
    assert reply["ok"] is False and reply["error"]


def test_the_delete_reply_says_the_device_can_be_removed_with_this_action(loaded, indigo):
    note = assert_envelope(call(loaded, indigo, "delete", id="a"), True)["note"]
    assert "remove_devices" in note and "Remove Devices of Deleted Automations" in note
