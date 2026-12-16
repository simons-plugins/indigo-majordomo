"""ADR-0013: `validate`, `apply` and `rollback` reply with the plugin's own sentence (`describe.lead`), under
`sentence`, and a note telling the agent to show it as given. Only a spec the plugin accepts gets one."""

import json
from datetime import datetime, timezone

import pytest

import agent_actions
import device_policy as dp
from bridge_check import assert_envelope
from describe import MAX_LEAD, lead
from test_agent_actions import call, loaded  # noqa: F401
from test_apply_delete import lock_device, read, rule  # noqa: F401
from test_plugin import advance, clock, plugin, settle, variable_spec, write_spec  # noqa: F401
from test_plugin_action_words import AID, PID, STEP, install

SHOW = ("Show the person `sentence` exactly as given: do not paraphrase it, and do not switch the rule on unless "
        "they ask.")
NONE = ("The plugin could not put this rule into words (details in the Indigo event log). Do not describe it "
        "yourself: tell the person, and have them read the rule on the page or with `explain` before it is "
        "switched on.")
ROOM = {"id": 5, "name": "Lamp"}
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


def test_validate_of_invalid_json_is_a_failed_call_with_an_empty_sentence(loaded, indigo):
    reply = assert_envelope(call(loaded, indigo, "validate", spec="{not json"), False)
    assert reply["sentence"] == "" and reply["note"] == ""


def test_a_spec_that_fails_structural_validation_has_no_sentence_and_no_note(loaded, indigo):
    reply = assert_envelope(call(loaded, indigo, "validate", spec=json.dumps({"id": "x", "bogus": 1})), True)
    assert reply["valid"] is False and reply["sentence"] == "" and reply["note"] == ""


def test_validate_falls_back_to_the_ids_when_no_name_is_found(loaded, indigo):
    # the plugin is installed but its Actions.xml cannot be read, so only ids are known
    from conftest import FakePlugin
    indigo.server.plugins[PID] = FakePlugin(installed=True, enabled=True)
    reply = call(loaded, indigo, "validate", spec=json.dumps(variable_spec("fresh", then=[STEP])))
    assert reply["valid"] is True
    assert reply["sentence"] == f"When variable v changes, it will run action {AID} of plugin {PID}."


# -- no sentence for a spec the plugin does not accept ---------------------------------------------------------------

BAD = {
    "name_mismatch": lambda: fresh(then=[{"device": {"id": 5, "name": "Hall light"}, "turn": "off"}]),
    "not_found": lambda: fresh(then=[{"device": {"id": 77, "name": "Gone"}, "turn": "on"}]),
    "lookup_failed": lambda: fresh(),
    "policy_denied": lambda: rule(device=6, name="Back door"),
}


def make_bad(kind, indigo):
    if kind == "lookup_failed":
        indigo.variables.broken.add(9)
    if kind == "policy_denied":
        lock_device(indigo)
    return BAD[kind]()


@pytest.mark.parametrize("kind", ["name_mismatch", "not_found", "lookup_failed"])
def test_validate_of_a_spec_with_a_problem_has_no_sentence_and_no_note(loaded, indigo, kind):
    reply = assert_envelope(call(loaded, indigo, "validate", spec=make_bad(kind, indigo)), True)
    assert reply["valid"] is False and reply["problemCount"] == 1 and [p["kind"] for p in reply["problems"]] == [kind]
    assert reply["sentence"] == "" and reply["note"] == ""


@pytest.mark.parametrize("kind", ["name_mismatch", "not_found", "lookup_failed", "policy_denied"])
def test_apply_of_a_spec_the_plugin_refuses_writes_nothing_and_has_no_sentence(loaded, indigo, monkeypatch, kind):
    monkeypatch.setattr(agent_actions, "_write_atomic", lambda *a: pytest.fail("a file was written"))
    reply = assert_envelope(call(loaded, indigo, "apply", spec=make_bad(kind, indigo)), False)
    assert reply["written"] is False and reply["problems"]
    assert reply["sentence"] == "" and reply["note"] == ""


@pytest.mark.parametrize("kind", ["name_mismatch", "not_found", "lookup_failed", "policy_denied"])
def test_rollback_to_a_text_the_plugin_refuses_writes_nothing_and_has_no_sentence(loaded, indigo, monkeypatch, kind):
    text = make_bad(kind, indigo)
    loaded._versions.save("fresh", text, datetime(2026, 12, 9, tzinfo=timezone.utc), "file", "")
    number = loaded._versions.list("fresh").versions[0].number
    monkeypatch.setattr(agent_actions, "_write_atomic", lambda *a: pytest.fail("a file was written"))
    reply = assert_envelope(call(loaded, indigo, "rollback", id="fresh", number=number), False)
    assert reply["written"] is False and reply["sentence"] == "" and reply["note"] == ""


def test_apply_refused_on_a_stale_snapshot_has_no_sentence_and_writes_nothing(loaded, indigo, clock, monkeypatch):
    monkeypatch.setattr(agent_actions, "_write_atomic", lambda *a: pytest.fail("a file was written"))
    clock.move(agent_actions.STALE_AFTER_SECONDS + 1)
    reply = assert_envelope(call(loaded, indigo, "apply", spec=fresh()), False)
    assert "stale" in reply["error"].lower()
    assert reply["written"] is False and reply["sentence"] == "" and reply["note"] == ""


def test_rollback_to_a_version_naming_a_device_that_is_gone_has_no_sentence_and_writes_nothing(
        loaded, indigo, monkeypatch):
    gone = json.dumps(variable_spec("a", then=[{"device": {"id": 77, "name": "Gone"}, "turn": "on"}]))
    loaded._versions.save("a", gone, datetime(2026, 12, 9, tzinfo=timezone.utc), "file", "")
    number = loaded._versions.list("a").versions[0].number
    monkeypatch.setattr(agent_actions, "_write_atomic", lambda *a: pytest.fail("a file was written"))
    reply = assert_envelope(call(loaded, indigo, "rollback", id="a", number=number), False)
    assert [p["kind"] for p in reply["problems"]] == ["not_found"]
    assert reply["written"] is False and reply["sentence"] == "" and reply["note"] == ""


def test_a_write_that_fails_after_the_checks_has_no_sentence(loaded, indigo, monkeypatch):
    def cannot(*args):
        raise OSError(28, "full")

    monkeypatch.setattr(agent_actions, "_write_atomic", cannot)
    reply = assert_envelope(call(loaded, indigo, "apply", spec=fresh()), False)
    assert reply["sentence"] == ""


def test_the_policy_is_not_part_of_validate_so_a_lock_rule_is_valid_and_has_its_sentence(loaded, indigo):
    lock_device(indigo)
    reply = assert_envelope(call(loaded, indigo, "validate", spec=rule(device=6, name="Back door")), True)
    assert reply["valid"] is True and reply["problems"] == []
    assert reply["sentence"] == "When variable v changes, it will turn on Back door."
    assert reply["note"] == SHOW


# -- a spec `lead` can describe but the structure check refuses ----------------------------------------------------


def test_a_describable_spec_with_an_unknown_key_gets_no_sentence_so_the_guard_is_not_a_swallowed_error(
        loaded, indigo, monkeypatch):
    spec = dict(variable_spec("fresh"), bogus=1)
    assert lead(spec, None) == LOG  # the describer is happy with it: only the structure check refuses
    text = json.dumps(spec)
    validated = assert_envelope(call(loaded, indigo, "validate", spec=text), True)
    assert validated["valid"] is False and validated["referencesChecked"] is False
    assert validated["sentence"] == "" and validated["note"] == ""
    monkeypatch.setattr(agent_actions, "_write_atomic", lambda *a: pytest.fail("a file was written"))
    applied = assert_envelope(call(loaded, indigo, "apply", spec=text), False)
    assert applied["written"] is False and applied["problemCount"] >= 1
    assert applied["sentence"] == "" and applied["note"] == ""


# -- apply --------------------------------------------------------------------------------------------------


def test_apply_success_carries_the_sentence_and_ends_its_note_with_the_instruction(loaded, indigo):
    reply = assert_envelope(call(loaded, indigo, "apply", spec=fresh()), True)
    assert reply["written"] is True and reply["sentence"] == LOG
    assert reply["note"].endswith(" " + SHOW)


def test_apply_of_the_identical_text_writes_nothing_and_still_has_the_sentence(loaded, indigo):
    text = json.dumps(variable_spec("a"))
    reply = assert_envelope(call(loaded, indigo, "apply", spec=text), True)
    assert reply["written"] is False
    assert reply["sentence"] == LOG
    assert reply["note"].endswith(" " + SHOW)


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


# -- lead raising never fails the action -------------------------------------------------------------------------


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


# -- a sentence that could not be made says so ------------------------------------------------------------------


def test_a_lead_that_raises_says_so_in_the_note_on_all_three_actions_and_changes_nothing_else(
        loaded, indigo, clock, monkeypatch):
    base = call(loaded, indigo, "validate", spec=fresh())
    monkeypatch.setattr(agent_actions, "clipped_lead", raiser)
    validated = assert_envelope(call(loaded, indigo, "validate", spec=fresh()), True)
    assert validated["valid"] is True and validated["sentence"] == "" and validated["note"] == NONE
    assert {k: v for k, v in validated.items() if k not in ("sentence", "note")} == {
        k: v for k, v in base.items() if k not in ("sentence", "note")}
    applied = assert_envelope(call(loaded, indigo, "apply", spec=fresh()), True)
    assert applied["written"] is True and applied["sentence"] == ""
    assert applied["note"].endswith(" " + NONE) and SHOW not in applied["note"]
    assert read(loaded, "fresh.json") == fresh()
    settle(loaded, clock)
    other = json.dumps(variable_spec("fresh", then=[{"log": "other"}]))
    assert_envelope(call(loaded, indigo, "apply", spec=other), True)
    settle(loaded, clock)
    rolled = assert_envelope(call(loaded, indigo, "rollback", id="fresh", number=1), True)
    assert rolled["written"] is True and rolled["sentence"] == ""
    assert rolled["note"].endswith(" " + NONE) and SHOW not in rolled["note"]
    assert read(loaded, "fresh.json") == fresh()


def test_the_warning_for_a_rule_that_could_not_be_put_into_words_names_the_rule_and_the_exception(
        loaded, indigo, monkeypatch):
    seen = []
    monkeypatch.setattr(loaded._agent._log, "warning", lambda text, *a, **k: seen.append(text), raising=False)
    monkeypatch.setattr(agent_actions, "clipped_lead", raiser)
    call(loaded, indigo, "validate", spec=fresh())
    assert seen == ["rule 'fresh': could not put it into words for the reply's sentence "
                    "(RuntimeError: cannot describe)"]


# -- the sentence is bounded as the page's lead is --------------------------------------------------------------


def long_spec():
    return variable_spec("fresh", then=[{"turn": "on", "device": ROOM}] + [{"delay": f"{n}s"} for n in range(1, 120)])


def test_a_long_sentence_is_the_page_lead_clipped_and_so_equal_to_it(plugin, indigo, clock):
    indigo.add_variable(9, "v", "x")
    indigo.add_device(5, "Lamp", on=False)
    settle(plugin, clock)
    spec = long_spec()
    assert len(lead(spec)) > MAX_LEAD
    text = json.dumps(spec)
    reply = call(plugin, indigo, "validate", spec=text)
    assert reply["valid"] is True and len(reply["sentence"]) <= MAX_LEAD
    # too many steps: the ones that control something are kept first and the rest are counted, not cut blindly
    assert "turn on Lamp" in reply["sentence"] and " more steps." in reply["sentence"]
    assert_envelope(call(plugin, indigo, "apply", spec=text), True)
    settle(plugin, clock)
    assert reply["sentence"] == plugin._dashboard_document(clock(), True)["rules"][0]["lead"]
    assert call(plugin, indigo, "apply", spec=text)["sentence"] == reply["sentence"]
