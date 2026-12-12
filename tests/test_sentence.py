"""ADR-0013: `validate`, `apply` and `rollback` reply with the plugin's own sentence (`describe.lead`), under `sentence`,
and a note telling the agent to show it as given."""

import json

import pytest

import agent_actions
import device_policy as dp
from bridge_check import assert_envelope
from describe import lead
from test_agent_actions import call, loaded  # noqa: F401
from test_apply_delete import lock_device, read, rule  # noqa: F401
from test_plugin import advance, clock, plugin, settle, variable_spec, write_spec  # noqa: F401
from test_plugin_action_words import AID, PID, STEP, install

SHOW = "Show the person `sentence` exactly as given: do not paraphrase it, and do not switch the rule on unless they ask."
LOG = "When variable v changes, it will write to the log."
ACTIONS = ("validate", "apply", "rollback")


def fresh(**changes):
    spec = variable_spec("fresh")
    spec.update(changes)
    return json.dumps(spec)


def raiser(*args, **kwargs):
    raise RuntimeError("cannot describe")


# -- validate -----------------------------------------------------------------------------------------------


def test_validate_of_a_valid_spec_carries_the_sentence_and_the_note(loaded, indigo):
    reply = assert_envelope(call(loaded, indigo, "validate", spec=fresh()), True)
    assert reply["valid"] is True
    assert reply["sentence"] == lead(json.loads(fresh()), None) == LOG
    assert reply["note"] == SHOW


def test_validate_names_a_plugin_action_by_its_display_names_when_known(loaded, indigo, tmp_path):
    install(indigo, tmp_path)
    reply = call(loaded, indigo, "validate", spec=json.dumps(variable_spec("fresh", then=[STEP])))
    assert reply["valid"] is True
    assert reply["sentence"] == 'When variable v changes, it will run "Send Note" (Messenger).'


def test_validate_falls_back_to_the_ids_when_no_name_is_found(loaded, indigo):
    reply = call(loaded, indigo, "validate", spec=json.dumps(variable_spec("fresh", then=[STEP])))
    assert reply["valid"] is False  # the plugin is not installed, so the reference fails; the sentence is still given
    assert reply["sentence"] == f"When variable v changes, it will run action {AID} of plugin {PID}."


def test_validate_of_invalid_json_is_a_failed_call_with_an_empty_sentence(loaded, indigo):
    reply = assert_envelope(call(loaded, indigo, "validate", spec="{not json"), False)
    assert reply["sentence"] == "" and reply["note"] == ""


def test_a_spec_that_fails_structural_validation_has_no_sentence_and_no_note(loaded, indigo):
    reply = assert_envelope(call(loaded, indigo, "validate", spec=json.dumps({"id": "x", "bogus": 1})), True)
    assert reply["valid"] is False and reply["sentence"] == "" and reply["note"] == ""


def test_validate_with_a_failed_reference_still_has_the_sentence_but_not_the_note(loaded, indigo):
    reply = assert_envelope(call(loaded, indigo, "validate", spec=fresh(when=[
        {"variable": {"id": 77, "name": "v"}, "changes": True}])), True)
    assert reply["valid"] is False and reply["problemCount"] == 1
    assert reply["sentence"] == LOG and reply["note"] == ""


def test_validate_with_a_device_the_policy_would_refuse_is_still_valid_and_has_the_sentence(loaded, indigo):
    lock_device(indigo)
    reply = assert_envelope(call(loaded, indigo, "validate", spec=rule(device=6, name="Back door")), True)
    assert reply["sentence"].startswith("When variable v changes, it will ")


# -- apply --------------------------------------------------------------------------------------------------


def test_apply_success_carries_the_sentence_and_ends_its_note_with_the_instruction(loaded, indigo):
    reply = assert_envelope(call(loaded, indigo, "apply", spec=fresh()), True)
    assert reply["written"] is True and reply["sentence"] == LOG
    assert reply["note"].endswith(" " + SHOW)


def test_apply_of_the_identical_text_writes_nothing_and_still_has_the_sentence(loaded, indigo):
    text = json.dumps(variable_spec("a"))
    reply = assert_envelope(call(loaded, indigo, "apply", spec=text), True)
    assert reply["written"] is False and reply["sentence"] == LOG
    assert reply["note"].endswith(" " + SHOW)


def test_apply_refused_for_a_failed_reference_writes_nothing_and_keeps_the_sentence(loaded, indigo, monkeypatch):
    monkeypatch.setattr(agent_actions, "_write_atomic", lambda *a: pytest.fail("a file was written"))
    text = fresh(then=[{"device": {"id": 77, "name": "Gone"}, "turn": "on"}])
    reply = assert_envelope(call(loaded, indigo, "apply", spec=text), False)
    assert reply["written"] is False and reply["problemCount"] == 1
    assert reply["sentence"] == "When variable v changes, it will turn on Gone."
    assert reply["note"] == ""


def test_apply_refused_by_the_device_policy_writes_nothing_and_keeps_the_sentence(loaded, indigo, monkeypatch):
    monkeypatch.setattr(agent_actions, "_write_atomic", lambda *a: pytest.fail("a file was written"))
    lock_device(indigo)
    reply = assert_envelope(call(loaded, indigo, "apply", spec=rule(device=6, name="Back door")), False)
    assert reply["written"] is False and reply["problems"]
    assert reply["sentence"] == "When variable v changes, it will turn on Back door."
    assert reply["note"] == ""


def test_apply_refused_after_the_checks_passed_still_has_the_sentence(loaded, indigo, monkeypatch):
    def cannot(*args):
        raise OSError(28, "full")

    monkeypatch.setattr(agent_actions, "_write_atomic", cannot)
    reply = assert_envelope(call(loaded, indigo, "apply", spec=fresh()), False)
    assert reply["sentence"] == LOG


@pytest.mark.parametrize("spec", ["{not json", json.dumps({"id": "x", "bogus": 1}), "[]"])
def test_apply_of_a_spec_that_is_not_valid_has_an_empty_sentence(loaded, indigo, spec):
    reply = assert_envelope(call(loaded, indigo, "apply", spec=spec), False)
    assert reply["sentence"] == ""


# -- rollback -----------------------------------------------------------------------------------------------


def test_rollback_describes_the_restored_version_not_the_current_one(loaded, indigo, clock):
    one = json.dumps(variable_spec("a", then=[{"device": {"id": 5, "name": "Lamp"}, "turn": "on"}]))
    two = json.dumps(variable_spec("a", then=[{"device": {"id": 5, "name": "Lamp"}, "turn": "off"}]))
    for text in (one, two):
        assert_envelope(call(loaded, indigo, "apply", spec=text), True)
        settle(loaded, clock)
    versions = {v["number"]: v for v in call(loaded, indigo, "versions", id="a")["versions"]}
    first = next(n for n in versions if call(loaded, indigo, "versions", id="a", number=n)["specJson"] == one)
    reply = assert_envelope(call(loaded, indigo, "rollback", id="a", number=first), True)
    assert reply["sentence"] == "When variable v changes, it will turn on Lamp."
    assert reply["note"].endswith(" " + SHOW)


def test_rollback_refused_by_the_policy_still_has_the_sentence_of_that_version(loaded, indigo, clock, monkeypatch):
    lock_device(indigo)
    text = rule(rid="a", device=6, name="Back door")
    loaded._versions.save("a", text, __import__("datetime").datetime(2026, 12, 9, tzinfo=__import__("datetime").timezone.utc),
                          "file", "")
    number = loaded._versions.list("a").versions[0].number
    monkeypatch.setattr(agent_actions, "_write_atomic", lambda *a: pytest.fail("a file was written"))
    reply = assert_envelope(call(loaded, indigo, "rollback", id="a", number=number), False)
    assert reply["sentence"] == "When variable v changes, it will turn on Back door."


# -- lead raising never fails the action -------------------------------------------------------------------------


def test_a_lead_that_raises_leaves_the_sentence_empty_and_changes_nothing_else(loaded, indigo, clock, monkeypatch):
    base_validate = call(loaded, indigo, "validate", spec=fresh())
    monkeypatch.setattr(agent_actions, "lead", raiser)
    validated = assert_envelope(call(loaded, indigo, "validate", spec=fresh()), True)
    assert validated["sentence"] == "" and validated["valid"] is True
    assert {k: v for k, v in validated.items() if k not in ("sentence", "note")} == {k: v for k, v in base_validate.items()
                                                                        if k not in ("sentence", "note")}
    applied = assert_envelope(call(loaded, indigo, "apply", spec=fresh()), True)
    assert applied["written"] is True and applied["sentence"] == ""
    assert read(loaded, "fresh.json") == fresh()
    settle(loaded, clock)
    other = json.dumps(variable_spec("fresh", then=[{"log": "other"}]))
    assert_envelope(call(loaded, indigo, "apply", spec=other), True)
    settle(loaded, clock)
    rolled = assert_envelope(call(loaded, indigo, "rollback", id="fresh", number=1), True)
    assert rolled["written"] is True and rolled["sentence"] == ""
    assert read(loaded, "fresh.json") == fresh()


# -- the page and the reply say the same words ----------------------------------------------------------------


def test_the_sentence_equals_the_lead_the_dashboard_gives_for_the_same_spec(plugin, indigo, clock, tmp_path):
    indigo.add_variable(9, "v", "x")
    install(indigo, tmp_path)
    settle(plugin, clock)
    text = json.dumps(variable_spec("pa", then=[STEP]))
    sentence = call(plugin, indigo, "validate", spec=text)["sentence"]
    assert_envelope(call(plugin, indigo, "apply", spec=text), True)
    settle(plugin, clock)
    doc = plugin._dashboard_document(clock(), True)
    assert sentence == doc["rules"][0]["lead"] == 'When variable v changes, it will run "Send Note" (Messenger).'


# -- every reply has the key --------------------------------------------------------------------------------------


@pytest.mark.parametrize("action", ACTIONS)
def test_every_reply_shape_has_the_sentence_key(action):
    assert agent_actions._EMPTY[action]["sentence"] == ""
    assert agent_actions.fail_reply(action, "x")["sentence"] == ""


@pytest.mark.parametrize("action, kwargs", [
    ("validate", {}), ("validate", {"spec": "{not json"}), ("apply", {}), ("apply", {"spec": "{not json"}),
    ("rollback", {}), ("rollback", {"id": "nope", "number": 1}), ("rollback", {"id": "Bad Id", "number": 1}),
])
def test_every_failed_call_carries_an_empty_sentence(loaded, indigo, action, kwargs):
    reply = assert_envelope(call(loaded, indigo, action, **kwargs), False)
    assert reply["sentence"] == ""
