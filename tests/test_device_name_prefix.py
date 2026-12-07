"""The name prefix on automation devices (ADR-0005): new devices, the once-only rename of existing ones, a changed
setting, a person's own rename, and a rename that fails."""

import json
import os

import pytest

from test_automation_devices import (add, device_of, device_rule, fire, folder_of, log_rule, new_plugin, ran,  # noqa: F401
                                     start, status, switch, world)
from test_device_invariants import ledger, problem_keys
from test_plugin import advance, clock, settle  # noqa: F401

RULE = "Rule: "


def names(indigo):
    return {d.pluginProps["automationId"]: d.name for d in indigo.devices.values() if getattr(d, "pluginId", None)}


def forget_prefix(p):
    """Make the ledger look as it did before this feature: no entry says a prefix was applied."""
    path = p._devices.ledger.path
    data = json.load(open(path, encoding="utf-8"))
    for entry in data["rules"].values():
        entry.pop("prefix", None)
    json.dump(data, open(path, "w", encoding="utf-8"))


def restart(indigo, tmp_path, clock, prefs=None):
    p = new_plugin(indigo, tmp_path, clock, prefs or {})
    settle(p, clock)
    advance(p, clock, 5, 3)
    return p


def upgraded(indigo, tmp_path, clock, name="Xmas trees on"):
    """A rule whose device was made without a prefix by the old version; returns the plugin that made it, stopped."""
    p = start(indigo, tmp_path, clock, {"namePrefix": ""}, {"a": log_rule("a", name=name)})
    assert names(indigo) == {"a": name}
    forget_prefix(p)
    return p


def test_a_new_device_is_named_with_the_prefix_and_the_ledger_says_so(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"namePrefix": "Auto: "})
    add(p, clock, "a", log_rule("a", name="Porch light"))
    assert names(indigo) == {"a": "Auto: Porch light"}
    assert ledger(p)["rules"]["a"]["prefix"] == "Auto: "
    assert indigo.replace_calls == []  # made with its name: no rename


def test_the_default_applies_when_the_pref_is_missing_or_odd(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {})
    add(p, clock, "a", log_rule("a", name="One"))
    assert names(indigo)["a"] == "Rule: One"


def test_a_pref_that_is_not_text_gets_the_default(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"namePrefix": None})
    add(p, clock, "b", log_rule("b", name="Two"))
    assert names(indigo)["b"] == "Rule: Two"


def test_a_blank_prefix_means_no_prefix_and_no_rename(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"namePrefix": ""}, {"a": log_rule("a", name="Plain")})
    add(p, clock, "b", log_rule("b", name="Also plain"))
    advance(p, clock, 5, 3)
    assert names(indigo) == {"a": "Plain", "b": "Also plain"}
    assert indigo.replace_calls == [] and ledger(p)["rules"]["a"]["prefix"] == ""


def test_an_existing_device_is_renamed_once_at_upgrade_and_the_ledger_records_it(indigo, tmp_path, clock, caplog):
    upgraded(indigo, tmp_path, clock)
    caplog.set_level("INFO")
    p = restart(indigo, tmp_path, clock)
    assert names(indigo) == {"a": "Rule: Xmas trees on"}
    assert ledger(p)["rules"]["a"]["prefix"] == RULE
    assert len(indigo.replace_calls) == 1
    lines = [r.getMessage() for r in caplog.records if "renamed the device" in r.getMessage()]
    assert lines == ["renamed the device of automation 'Xmas trees on' (a) to 'Rule: Xmas trees on'"]
    advance(p, clock, 5, 4)
    assert len(indigo.replace_calls) == 1


def test_a_name_that_already_has_the_prefix_is_recorded_not_doubled(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {"namePrefix": ""}, {"a": log_rule("a", name="Rule: Mine")})
    forget_prefix(p)
    p = restart(indigo, tmp_path, clock)
    assert names(indigo) == {"a": "Rule: Mine"} and indigo.replace_calls == []
    assert ledger(p)["rules"]["a"]["prefix"] == RULE


def test_a_rename_by_hand_is_respected_across_passes_and_a_restart(indigo, tmp_path, clock):
    upgraded(indigo, tmp_path, clock)
    p = restart(indigo, tmp_path, clock)
    dev = device_of(indigo, "a")
    dev.name = "Xmas trees on"  # the person removes the prefix
    advance(p, clock, 5, 4)
    p2 = restart(indigo, tmp_path, clock)
    advance(p2, clock, 5, 4)
    assert names(indigo) == {"a": "Xmas trees on"} and len(indigo.replace_calls) == 1


def test_a_changed_setting_swaps_the_old_prefix_for_the_new(indigo, tmp_path, clock):
    start(indigo, tmp_path, clock, {}, {"a": log_rule("a", name="Porch")})
    assert names(indigo) == {"a": "Rule: Porch"}
    p = restart(indigo, tmp_path, clock, {"namePrefix": "Auto: "})
    assert names(indigo) == {"a": "Auto: Porch"} and ledger(p)["rules"]["a"]["prefix"] == "Auto: "
    p = restart(indigo, tmp_path, clock, {"namePrefix": ""})
    assert names(indigo) == {"a": "Porch"} and ledger(p)["rules"]["a"]["prefix"] == ""


def test_a_changed_setting_after_a_hand_rename_only_prepends(indigo, tmp_path, clock):
    start(indigo, tmp_path, clock, {}, {"a": log_rule("a", name="Porch")})
    dev = device_of(indigo, "a")
    dev.name = "My porch rule"
    p = restart(indigo, tmp_path, clock, {"namePrefix": "Auto: "})
    assert names(indigo) == {"a": "Auto: My porch rule"}
    dev.name = "Mine again"
    p = restart(indigo, tmp_path, clock, {"namePrefix": ""})  # blank: nothing of the old prefix is left to strip
    assert names(indigo) == {"a": "Mine again"} and ledger(p)["rules"]["a"]["prefix"] == ""


def test_a_clash_with_another_device_gets_the_id_added(indigo, tmp_path, clock):
    upgraded(indigo, tmp_path, clock, name="Porch")
    indigo.add_device(77, "Rule: Porch", kind="relay")
    p = restart(indigo, tmp_path, clock)
    assert names(indigo) == {"a": "Rule: Porch (a)"} and ledger(p)["rules"]["a"]["prefix"] == RULE


def test_a_failed_rename_is_reported_not_recorded_retried_and_never_touches_the_rule(indigo, tmp_path, clock):
    p0 = start(indigo, tmp_path, clock, {"namePrefix": ""}, {"a": device_rule("a", name="Lamp on")})
    assert status(indigo, "a") == "on"  # present at the first start: an upgrade rule, on
    forget_prefix(p0)
    indigo.fail["device.replaceOnServer"] = RuntimeError("server busy")
    p = restart(indigo, tmp_path, clock)
    assert names(indigo) == {"a": "Lamp on"}  # the server's name is unchanged
    assert "prefix" not in ledger(p)["rules"]["a"]
    assert "device:rename:a" in problem_keys(p)
    assert len(indigo.replace_calls) >= 2  # tried again on a later pass
    # the rule is as it was: on, running, and answering to its trigger
    assert status(indigo, "a") == "on" and p.engine.summary("a")["switched"] is True
    assert p._devices.rules["a"].on is True and "device:a" not in problem_keys(p)
    fire(p, clock)
    assert ran(p, "a")
    del indigo.fail["device.replaceOnServer"]
    advance(p, clock, 5, 2)
    assert names(indigo) == {"a": "Rule: Lamp on"} and ledger(p)["rules"]["a"]["prefix"] == RULE
    assert "device:rename:a" not in problem_keys(p)
    assert status(indigo, "a") == "on" and p.engine.summary("a")["switched"] is True


def test_a_device_that_cannot_be_looked_up_is_left_alone(indigo, tmp_path, clock):
    upgraded(indigo, tmp_path, clock)
    dev = device_of(indigo, "a")
    indigo.devices.broken = {dev.id}
    p = restart(indigo, tmp_path, clock)
    assert "prefix" not in ledger(p)["rules"]["a"] and indigo.replace_calls == []
    assert "device:rename:a" not in problem_keys(p)
    indigo.devices.broken = set()
    advance(p, clock, 5, 3)
    assert names(indigo) == {"a": "Rule: Xmas trees on"}


def test_log_lines_name_the_rule_not_its_prefixed_device(indigo, tmp_path, clock, caplog):
    start(indigo, tmp_path, clock, {}, {"a": device_rule("a", name="Lamp on")})
    caplog.set_level("INFO")
    p = restart(indigo, tmp_path, clock)
    switch(p, clock, indigo, "a", "TurnOff")
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "automation 'Lamp on' (a) switched off" in text and "'Rule: Lamp on'" not in text
    assert p._devices.rules["a"].name == "Lamp on"


def test_a_ledger_entry_with_a_prefix_that_is_not_text_is_refused(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a")})
    path = p._devices.ledger.path
    data = json.load(open(path, encoding="utf-8"))
    data["rules"]["a"]["prefix"] = 5
    json.dump(data, open(path, "w", encoding="utf-8"))
    p2 = new_plugin(indigo, tmp_path, clock, {})
    assert p2._devices.ledger.status == "bad"


# -- review fixes ------------------------------------------------------------------------------------------------------


def failing_rename(indigo, tmp_path, clock):
    upgraded(indigo, tmp_path, clock)
    indigo.fail["device.replaceOnServer"] = RuntimeError("server busy")
    p = restart(indigo, tmp_path, clock)
    assert "device:rename:a" in problem_keys(p)
    return p


def test_a_failing_rename_problem_clears_when_the_device_is_deleted(indigo, tmp_path, clock):
    p = failing_rename(indigo, tmp_path, clock)
    del indigo.devices[device_of(indigo, "a").id]
    advance(p, clock, 5, 3)
    assert "device:rename:a" not in problem_keys(p)


def test_a_failing_rename_problem_clears_when_the_rule_is_removed_with_its_device(indigo, tmp_path, clock):
    p = failing_rename(indigo, tmp_path, clock)
    os.remove(folder_of(tmp_path) / "a.json")
    advance(p, clock, 5, 3)
    del indigo.fail["device.replaceOnServer"]
    p.menuRemoveGoneDevices()
    advance(p, clock, 5, 2)
    assert device_of(indigo, "a") is None
    assert "device:rename:a" not in problem_keys(p)


def test_a_device_whose_spec_is_gone_is_renamed_too(indigo, tmp_path, clock):
    upgraded(indigo, tmp_path, clock)
    os.remove(folder_of(tmp_path) / "a.json")
    restart(indigo, tmp_path, clock)
    assert names(indigo) == {"a": "Rule: Xmas trees on"}


def test_a_lost_ledger_takes_the_devices_found_as_already_prefixed_so_a_hand_rename_stays(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a", name="Porch")})
    device_of(indigo, "a").name = "My porch"
    os.remove(p._devices.ledger.path)
    p = restart(indigo, tmp_path, clock)
    assert names(indigo) == {"a": "My porch"} and indigo.replace_calls == []
    assert ledger(p)["rules"]["a"]["prefix"] == RULE


def test_an_unwinnable_clash_finds_a_free_name_comparing_case_insensitively(indigo, tmp_path, clock):
    upgraded(indigo, tmp_path, clock, name="Porch")
    indigo.add_device(77, "Rule: Porch", kind="relay")
    indigo.add_device(78, "rule: porch (a)", kind="relay")
    p = restart(indigo, tmp_path, clock)
    assert names(indigo) == {"a": "Rule: Porch (a 2)"}
    assert ledger(p)["rules"]["a"]["prefix"] == RULE and "device:rename:a" not in problem_keys(p)
    assert len(indigo.replace_calls) == 1


def test_a_new_device_also_finds_a_free_name(indigo, tmp_path, clock):
    indigo.add_device(77, "Rule: Porch", kind="relay")
    indigo.add_device(78, "Rule: Porch (a)", kind="relay")
    p = start(indigo, tmp_path, clock)
    add(p, clock, "a", log_rule("a", name="Porch"))
    assert names(indigo) == {"a": "Rule: Porch (a 2)"}


def test_a_name_set_on_a_fetched_device_is_not_seen_by_others_until_replace_on_server_works(indigo, tmp_path, clock):
    p = start(indigo, tmp_path, clock, {}, {"a": log_rule("a", name="Porch")})
    fetched = indigo.devices[device_of(indigo, "a").id]
    fetched.name = "Elsewhere"
    assert device_of(indigo, "a").name == "Rule: Porch" and indigo.devices[fetched.id].name == "Rule: Porch"
    indigo.fail["device.replaceOnServer"] = RuntimeError("no")
    with pytest.raises(RuntimeError):
        fetched.replaceOnServer()
    assert device_of(indigo, "a").name == "Rule: Porch"
    del indigo.fail["device.replaceOnServer"]
    fetched.replaceOnServer()
    assert device_of(indigo, "a").name == "Elsewhere"


def test_a_lookup_that_fails_inside_the_rename_leaves_everything_alone_and_is_retried(indigo, tmp_path, clock):
    prefs = {"namePrefix": ""}
    p = start(indigo, tmp_path, clock, prefs, {"a": log_rule("a", name="Porch")})
    dev = device_of(indigo, "a")
    p.pluginPrefs["namePrefix"] = RULE
    rule = p._devices.rules["a"]
    assert rule.device == "present"  # the gate in front of the lookup is passed
    indigo.devices.broken = {dev.id}
    p._devices._apply_prefix(rule, clock())
    assert indigo.replace_calls == [] and ledger(p)["rules"]["a"]["prefix"] == ""
    assert "device:rename:a" not in problem_keys(p)
    indigo.devices.broken = set()
    advance(p, clock, 5, 3)
    assert names(indigo) == {"a": "Rule: Porch"}
