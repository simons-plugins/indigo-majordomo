"""The `rollback` agent action: a kept version's text goes through the same validate-and-apply path as `apply`
(ADR-0007, ADR-0009), and nothing else writes."""

import json
import os
from datetime import datetime, timezone

import pytest

import agent_actions
import device_policy as dp
from bridge_check import assert_envelope
from test_agent_actions import call, loaded  # noqa: F401
from test_apply_delete import (failing_replace, files, folder, kept, lock_device, read, rule,  # noqa: F401
                               assert_nothing_written)
from test_plugin import advance, clock, plugin, settle, variable_spec, write_spec  # noqa: F401

APPLY_KEYS = set(agent_actions._EMPTY["apply"])
WHEN = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)


def text_of(log):
    return json.dumps(variable_spec("a", then=[{"log": log}]), indent=2)


def history(plugin, indigo, clock, *logs):
    """Rule `a` applied once per text in `logs`, each loaded; returns the texts. The fixture's own version 1 is kept."""
    texts = [text_of(log) for log in logs]
    for log, text in zip(logs, texts):
        assert_envelope(call(plugin, indigo, "apply", spec=text, reason=f"set {log}"), True)
        settle(plugin, clock)
    return texts


def keep_directly(plugin, auto_id, text, source="file"):
    """A kept version that was never loaded, for a text that apply could not have written (a gone device, a lock)."""
    plugin._versions.save(auto_id, text, WHEN, source, "")
    return plugin._versions.list(auto_id).versions[0].number


@pytest.fixture
def never_written(monkeypatch):
    """Make any write fatal: a refusal must come before the file is touched."""
    def boom(*args, **kwargs):
        raise AssertionError("a file was written")

    monkeypatch.setattr(agent_actions, "_write_atomic", boom)


def assert_keys(reply):
    assert set(reply) == {"ok", "error"} | APPLY_KEYS | {"fromNumber"}


# == the happy path ==================================================================================================


def test_rollback_restores_an_older_text_and_the_version_it_saves_says_where_it_came_from(loaded, indigo, clock):
    one, two = history(loaded, indigo, clock, "one", "two")
    reply = assert_envelope(call(loaded, indigo, "rollback", id="a", number=2, reason="two was wrong"), True)
    assert_keys(reply)
    assert reply["written"] is True and reply["replaced"] is True and reply["file"] == "a.json"
    assert reply["id"] == "a" and reply["fromNumber"] == 2 and reply["switch"] == ""
    assert reply["valid"] is True and reply["problems"] == [] and "version 2" in reply["note"]
    assert read(loaded, "a.json") == one
    settle(loaded, clock)
    assert [(n, s, r) for n, s, r, _t in kept(loaded, "a")] == [
        (1, "file", ""), (2, "apply", "set one"), (3, "apply", "set two"),
        (4, "rollback", "rollback to version 2: two was wrong")]
    assert kept(loaded, "a")[-1][3] == one
    assert loaded._applied.pending() == []


def test_without_a_reason_the_reason_is_just_where_it_came_from(loaded, indigo, clock):
    history(loaded, indigo, clock, "one")
    assert_envelope(call(loaded, indigo, "rollback", id="a", number="1"), True)  # a numeric string is accepted
    settle(loaded, clock)
    assert [(s, r) for _n, s, r, _t in kept(loaded, "a")][-1] == ("rollback", "rollback to version 1")


def test_apply_still_labels_its_versions_apply(loaded, indigo, clock):
    history(loaded, indigo, clock, "one")
    assert [s for _n, s, _r, _t in kept(loaded, "a")] == ["file", "apply"]


def test_a_deleted_rule_is_restored_from_its_kept_versions(loaded, indigo, clock):
    one, two = history(loaded, indigo, clock, "one", "two")
    assert_envelope(call(loaded, indigo, "delete", id="a"), True)
    settle(loaded, clock)
    assert "a.json" not in files(loaded)
    reply = assert_envelope(call(loaded, indigo, "rollback", id="a", number=2), True)
    assert reply["written"] is True and reply["replaced"] is False and read(loaded, "a.json") == one
    settle(loaded, clock)
    assert json.loads(call(loaded, indigo, "get", id="a")["specJson"]) == json.loads(one)
    assert [(n, s) for n, s, _r, _t in kept(loaded, "a")][-1] == (4, "rollback")


def test_restoring_the_newest_kept_text_of_a_deleted_rule_brings_it_back_without_a_duplicate_version(
        loaded, indigo, clock):
    history(loaded, indigo, clock, "one")
    assert_envelope(call(loaded, indigo, "delete", id="a"), True)
    settle(loaded, clock)
    assert_envelope(call(loaded, indigo, "rollback", id="a", number=2), True)
    settle(loaded, clock)
    assert call(loaded, indigo, "get", id="a")["id"] == "a"
    assert len(kept(loaded, "a")) == 2 and loaded._applied.pending() == []  # the store saves an unchanged text once


def test_rolling_back_to_the_loaded_version_writes_nothing_and_stages_no_claim(loaded, indigo, clock):
    history(loaded, indigo, clock, "one")
    path = os.path.join(folder(loaded), "a.json")
    os.utime(path, ns=(1, 1))
    reply = assert_envelope(call(loaded, indigo, "rollback", id="a", number=2), True)
    assert_keys(reply)
    assert reply["written"] is False and "identical" in reply["note"] and reply["fromNumber"] == 2
    assert os.stat(path).st_mtime_ns == 1 and loaded._applied.pending() == []


def test_it_never_switches_the_rule_on(plugin, indigo, clock):
    plugin.pluginPrefs.clear()  # the default settings: a changed rule that controls devices is switched off, waiting
    indigo.add_variable(9, "v", "x")
    indigo.add_device(5, "Lamp", on=False)
    settle(plugin, clock)
    first, second = rule(), rule(extra=[{"log": "more"}])
    for text in (first, second):
        assert_envelope(call(plugin, indigo, "apply", spec=text), True)
        settle(plugin, clock)
    assert_envelope(call(plugin, indigo, "rollback", id="porch", number=1), True)
    settle(plugin, clock)
    advance(plugin, clock, 1, 3)
    mine = next(a for a in call(plugin, indigo, "list")["automations"] if a["id"] == "porch")
    assert mine["switch"] == "waiting"
    assert not [c for c in indigo.calls if c[0].startswith("device.turn")]


# == it is the same path as apply: what it refuses ====================================================================


def test_a_text_that_names_a_gone_device_is_refused_with_applys_problems_and_nothing_is_written(
        loaded, indigo, never_written):
    number = keep_directly(loaded, "a", rule(rid="a", device=77))
    before = files(loaded)
    reply = assert_envelope(call(loaded, indigo, "rollback", id="a", number=number), False)
    assert_keys(reply)
    assert files(loaded) == before and reply["written"] is False and reply["valid"] is False
    assert reply["problemCount"] == 1 and reply["problems"][0]["kind"] == "not_found"
    assert reply["fromNumber"] == number and reply["id"] == "a" and "nothing was written" in reply["error"]
    assert "rollback" in reply["error"] and loaded._applied.pending() == []


def test_the_device_policy_applies_to_a_rollback(loaded, indigo, never_written):
    lock_device(indigo)
    number = keep_directly(loaded, "a", rule(rid="a", device=6, name="Back door"))
    reply = assert_envelope(call(loaded, indigo, "rollback", id="a", number=number), False)
    assert_keys(reply)
    assert reply["problems"][0]["kind"] == dp.POLICY_DENIED and "lock" in reply["problems"][0]["message"]
    assert reply["written"] is False and loaded._applied.pending() == []


def test_a_policy_setting_that_cannot_be_read_stops_a_rollback_before_anything_else(loaded, indigo, never_written):
    number = keep_directly(loaded, "a", rule(rid="a"))
    loaded.pluginPrefs[dp.PREF_DENIED_DEVICES] = "12, oops"
    reply = assert_envelope(call(loaded, indigo, "rollback", id="a", number=number), False)
    assert_keys(reply)
    assert "nothing was written" in reply["error"]


def test_a_stale_snapshot_refuses_a_rollback(loaded, indigo, clock, never_written):
    number = keep_directly(loaded, "a", rule(rid="a"))
    clock.move(agent_actions.STALE_AFTER_SECONDS + 1)
    reply = assert_envelope(call(loaded, indigo, "rollback", id="a", number=number), False)
    assert_keys(reply)
    assert "stale" in reply["error"].lower() and "nothing was written" in reply["error"]
    assert reply["fromNumber"] == number


def test_a_version_file_holding_another_rules_text_is_refused_and_nothing_is_written(loaded, indigo, never_written):
    number = keep_directly(loaded, "a", rule(rid="porch"))  # a damaged or hand-made version file
    before = files(loaded)
    reply = assert_envelope(call(loaded, indigo, "rollback", id="a", number=number), False)
    assert_keys(reply)
    assert files(loaded) == before and "'porch'" in reply["error"] and "'a'" in reply["error"]


def test_a_failed_write_changes_nothing_and_leaves_no_claim(loaded, indigo, clock, monkeypatch):
    history(loaded, indigo, clock, "one")
    before = read(loaded, "a.json")
    with monkeypatch.context() as m:
        failing_replace(m)
        reply = assert_envelope(call(loaded, indigo, "rollback", id="a", number=1), False)
    assert_keys(reply)
    assert read(loaded, "a.json") == before and loaded._applied.pending() == []
    assert not [f for f in files(loaded) if f.endswith(".tmp")] and reply["fromNumber"] == 1


# == it is a failed call, never an empty or a quiet success ============================================================


def test_a_missing_version_number_says_which_numbers_exist(loaded, indigo, clock, never_written):
    keep_directly(loaded, "a", rule(rid="a"))
    reply = assert_envelope(call(loaded, indigo, "rollback", id="a", number=9), False)
    assert_keys(reply)
    assert "no readable version 9" in reply["error"] and "readable versions are 2, 1" in reply["error"]
    assert reply["written"] is False and reply["fromNumber"] == 0


def test_an_unreadable_version_is_a_failed_call_that_names_it_and_the_ones_that_can_be_read(
        loaded, indigo, clock, never_written):
    keep_directly(loaded, "a", rule(rid="a"))  # versions 1 (the fixture's) and 2
    with open(os.path.join(loaded._versions.root, "a", "000002.json"), "w", encoding="utf-8") as handle:
        handle.write("{ not json")
    reply = assert_envelope(call(loaded, indigo, "rollback", id="a", number=2), False)
    assert_keys(reply)
    assert "no readable version 2" in reply["error"] and "000002.json" in reply["error"]
    assert "readable versions are 1" in reply["error"] and reply["fromNumber"] == 0


def test_an_id_with_no_versions_is_a_failed_call(loaded, indigo, never_written):
    reply = assert_envelope(call(loaded, indigo, "rollback", id="nothing-here", number=1), False)
    assert_keys(reply)
    assert "has no readable version 1" in reply["error"] and "It has no readable version" in reply["error"]


@pytest.mark.parametrize("props, words", [
    ({"id": "../x", "number": 1}, "not a valid automation id"),
    ({"id": "Not Valid", "number": 1}, "not a valid automation id"),
    ({"number": 1}, "missing prop 'id'"),
    ({"id": "a"}, "missing prop 'number'"),
    ({"id": "a", "number": 0}, "whole number"),
    ({"id": "a", "number": "two"}, "whole number"),
    ({"id": "a", "number": 1, "reason": "x\ny"}, "one line"),
    ({"id": "a", "number": 1, "reason": "x" * 201}, "at most 200"),
])
def test_a_bad_prop_is_a_failed_call_with_every_key_present(loaded, indigo, never_written, props, words):
    reply = assert_envelope(call(loaded, indigo, "rollback", **props), False)
    assert_keys(reply)
    assert words in reply["error"] and reply["written"] is False and reply["fromNumber"] == 0


def test_every_key_is_present_and_letters_only_on_every_branch(loaded, indigo, clock):
    history(loaded, indigo, clock, "one")
    replies = [call(loaded, indigo, "rollback", id="a", number=1),   # written
               call(loaded, indigo, "rollback", id="a", number=1),   # identical: nothing written (not yet loaded: written)
               call(loaded, indigo, "rollback", id="a", number=99)]  # failed
    for reply in replies:
        assert_keys(reply)
    settle(loaded, clock)
    assert_keys(call(loaded, indigo, "rollback", id="a", number=1))  # the no-op


# == the claim carries its source ======================================================================================


def test_a_claim_carries_its_source_and_apply_is_the_default():
    applied = agent_actions.AppliedTexts()
    applied.expect("a", "A", "why")
    applied.expect("b", "B", "rollback to version 3", "rollback")
    assert applied.take("a", "A") == ("apply", "why")
    assert applied.take("b", "B") == ("rollback", "rollback to version 3")


def test_a_hand_edit_after_a_rollback_is_not_labelled_rollback(loaded, indigo, clock):
    history(loaded, indigo, clock, "one", "two")
    assert_envelope(call(loaded, indigo, "rollback", id="a", number=2), True)
    write_spec(loaded, "a", variable_spec("a", then=[{"log": "by hand"}]))  # before the loop loaded the rollback
    settle(loaded, clock)
    assert [s for _n, s, _r, _t in kept(loaded, "a")][-1] == "file"
