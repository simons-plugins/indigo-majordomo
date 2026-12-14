"""ADR-0014: `validate`, `apply` and `rollback` check a `plugin_action` step against the other plugin's own
Actions.xml: a wrong action id is refused, an unknown prop name or a missing device is a warning, and everything that
could not be checked is a visible `notChecked` entry. Never "not found" for a file that could not be read, never
"fine" for one either."""

import json
import os

import pytest

import agent_actions
import indigo_world
from bridge_check import assert_envelope
from conftest import FakePlugin
from test_agent_actions import call, loaded  # noqa: F401
from test_apply_delete import files, read  # noqa: F401
from test_plugin import advance, clock, plugin, settle, variable_spec, write_spec  # noqa: F401
from test_plugin_action_words import PID, install

XML = """<?xml version="1.0"?>
<Actions>
  <Action id="sendNote"><Name>Send Note</Name><CallbackMethod>x</CallbackMethod>
    <ConfigUI>
      <Field id="intro" type="label"><Label>Sends a note.</Label></Field>
      <Field id="rule" type="separator"/>
      <Field id="title" type="textfield"><Label>Title</Label></Field>
      <Field id="message" type="textfield"><Label>Message</Label></Field>
    </ConfigUI>
  </Action>
  <Action id="sendMail"><Name>Send Mail</Name></Action>
  <Action id="pauseDevice" deviceFilter="self"><Name>Pause</Name></Action>
  <Action id="onlyLabel"><Name>Only a label</Name>
    <ConfigUI><Field id="note" type="label"><Label>Nothing to set.</Label></Field></ConfigUI>
  </Action>
  <Action id="withDevice" deviceFilter="self"><Name>With device</Name>
    <ConfigUI><Field id="level" type="textfield"/></ConfigUI></Action>
</Actions>
"""
ROOM = {"id": 5, "name": "Lamp"}
VALUES = ("the values of a plugin action's props, and which of its fields it needs, are not checked: Indigo's files "
          "do not say")
WARN_NOTE = ("`warnings` lists what the plugin could not confirm about a plugin action step: read it and tell the "
             "person before the rule is switched on.")
SHOW = agent_actions.SHOW_SENTENCE
ACTIONS = ("validate", "apply", "rollback")


def step(action_id="sendNote", **rest):
    return {"plugin_action": dict({"plugin_id": PID, "action_id": action_id}, **rest)}


def spec_of(*steps, rid="fresh"):
    return json.dumps(variable_spec(rid, then=list(steps)))


def validate(loaded, indigo, *steps):
    return assert_envelope(call(loaded, indigo, "validate", spec=spec_of(*steps)), True)


def only(entries, path):
    return [e for e in entries if e["path"] == path]


AT = "then[0].plugin_action"


# -- a wrong action id is refused ----------------------------------------------------------------------------------

NOT_FOUND = ("plugin 'com.example.messenger' (Messenger) lists no action 'sendNot'. Closest ids it lists: sendNote. "
             "Look the action up (the MCP Lite tool list_plugin_actions lists a plugin's actions and field names), "
             "correct action_id and try again")


def test_validate_refuses_a_wrong_action_id_and_says_what_is_close(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    reply = validate(loaded, indigo, step("sendNot"))
    assert reply["valid"] is False and reply["problemCount"] == 1
    assert reply["problems"] == [{"path": AT + ".action_id", "kind": "not_found", "message": NOT_FOUND}]
    assert reply["sentence"] == "" and reply["note"] == "" and reply["warnings"] == []


def test_a_wrong_id_with_nothing_close_lists_ten_ids_and_how_many_more(loaded, indigo, tmp_path):
    many = "".join(f'<Action id="act{n}"><Name>A{n}</Name></Action>' for n in range(13))
    install(indigo, tmp_path, f"<Actions>{many}</Actions>")
    reply = validate(loaded, indigo, step("zzzz"))
    assert reply["problems"][0]["message"] == (
        "plugin 'com.example.messenger' (Messenger) lists no action 'zzzz'. It lists: act0, act1, act2, act3, act4, "
        "act5, act6, act7, act8, act9 and 3 more. Look the action up (the MCP Lite tool list_plugin_actions lists a "
        "plugin's actions and field names), correct action_id and try again")


def test_a_wrong_id_names_the_plugin_by_id_only_when_its_display_name_is_unknown(loaded, indigo, tmp_path):
    fake, _ = install(indigo, tmp_path, XML)
    del fake.pluginDisplayName
    reply = validate(loaded, indigo, step("sendNot"))
    assert reply["problems"][0]["message"].startswith("plugin 'com.example.messenger' lists no action 'sendNot'.")


def test_apply_refuses_a_wrong_action_id_and_writes_nothing(loaded, indigo, tmp_path, monkeypatch):
    install(indigo, tmp_path, XML)

    def fatal(*args, **kwargs):
        raise AssertionError("a file was written for a spec with a wrong action id")

    monkeypatch.setattr(agent_actions, "_write_atomic", fatal)
    before = files(loaded)
    reply = assert_envelope(call(loaded, indigo, "apply", spec=spec_of(step("sendNot"))), False)
    assert files(loaded) == before
    assert reply["written"] is False and reply["valid"] is False
    assert reply["problems"] == [{"path": AT + ".action_id", "kind": "not_found", "message": NOT_FOUND}]
    assert reply["warnings"] == []


def test_rollback_refuses_a_version_whose_action_id_is_wrong_now(loaded, indigo, tmp_path, monkeypatch, clock):
    _, xml = install(indigo, tmp_path, XML)
    write_spec(loaded, "viaplugin", variable_spec("viaplugin", then=[step("sendNote")]))
    settle(loaded, clock)
    xml.write_text(XML.replace('id="sendNote"', 'id="sendNotice"'), encoding="utf-8")

    def fatal(*args, **kwargs):
        raise AssertionError("a file was written for a version with a wrong action id")

    monkeypatch.setattr(agent_actions, "_write_atomic", fatal)
    reply = assert_envelope(call(loaded, indigo, "rollback", id="viaplugin", number=1), False)
    assert reply["written"] is False
    assert [(p["path"], p["kind"]) for p in reply["problems"]] == [(AT + ".action_id", "not_found")]
    assert "Closest ids it lists: sendNotice." in reply["problems"][0]["message"]


def test_a_right_action_id_passes_with_no_problem_and_no_warning(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    reply = validate(loaded, indigo, step("sendNote", props={"title": "t", "message": "m"}))
    assert reply["valid"] is True and reply["problems"] == [] and reply["warnings"] == []
    assert reply["note"] == SHOW


# -- a file that cannot be read is never "not found" and never "fine" -----------------------------------------------


def unreadable(why):
    return {"path": AT + ".action_id", "reason": f"the plugin's Actions.xml could not be read ({why}), so whether "
                                                  "action 'sendNote' exists is not checked"}


def assert_not_refused(loaded, indigo, why, with_props=False):
    s = step("sendNote", props={"title": "t"}) if with_props else step("sendNote")
    reply = validate(loaded, indigo, s)
    assert reply["valid"] is True and reply["problems"] == [] and reply["warnings"] == []
    entries = only(reply["notChecked"], AT + ".action_id")
    assert entries == [unreadable(why)]
    if with_props:
        assert only(reply["notChecked"], AT + ".props")[0] == {
            "path": AT + ".props", "reason": f"the plugin's Actions.xml could not be read ({why}), so prop names "
                                             "are not checked"}
    assert reply["notChecked"], "an unreadable file must never leave notChecked empty"
    return reply


def test_a_plugin_folder_that_does_not_exist(loaded, indigo, tmp_path):
    fake, _ = install(indigo, tmp_path, XML)
    fake.pluginFolderPath = str(tmp_path / "nowhere")
    assert_not_refused(loaded, indigo, "it has no Actions.xml")


def test_a_plugin_with_no_folder_path(loaded, indigo, tmp_path):
    indigo.server.plugins[PID] = FakePlugin()
    assert_not_refused(loaded, indigo, "the plugin reports no folder for its files")


def test_a_missing_actions_file(loaded, indigo, tmp_path):
    _, xml = install(indigo, tmp_path, XML)
    xml.unlink()
    assert_not_refused(loaded, indigo, "it has no Actions.xml")


def test_a_file_that_is_too_big(loaded, indigo, tmp_path):
    install(indigo, tmp_path, "<Actions>" + " " * (indigo_world.MAX_ACTIONS_BYTES + 1) + "</Actions>")
    assert_not_refused(loaded, indigo, "it is larger than 256 KB")


def test_a_file_that_is_not_xml(loaded, indigo, tmp_path):
    install(indigo, tmp_path, "this is not xml <")
    assert_not_refused(loaded, indigo, "it is not valid XML")


@pytest.mark.parametrize("xml", ['<!DOCTYPE a [<!ENTITY x "y">]><Actions/>', '<Actions><!DOCTYPE x></Actions>',
                                 '<Actions>&#x0;<!ENTITY a "b"></Actions>'])
def test_a_file_with_a_doctype_or_entity(loaded, indigo, tmp_path, xml):
    install(indigo, tmp_path, xml)
    assert_not_refused(loaded, indigo, "it declares a DOCTYPE or an entity, or holds a NUL, and is not read")


def test_a_file_with_a_nul_byte(loaded, indigo, tmp_path):
    install(indigo, tmp_path, "<Actions>\x00</Actions>")
    assert_not_refused(loaded, indigo, "it declares a DOCTYPE or an entity, or holds a NUL, and is not read")


def test_an_actions_file_that_is_a_link_out_of_the_plugin_folder(loaded, indigo, tmp_path):
    _, xml = install(indigo, tmp_path, XML)
    outside = tmp_path / "outside.xml"
    outside.write_text(XML, encoding="utf-8")
    xml.unlink()
    os.symlink(outside, xml)
    assert_not_refused(loaded, indigo, "it is not inside the plugin's own folder")


def test_a_read_that_raises_oserror(loaded, indigo, tmp_path, monkeypatch):
    install(indigo, tmp_path, XML)

    def denied(path):
        raise PermissionError("nope")

    monkeypatch.setattr(indigo_world, "_read_capped", denied)
    assert_not_refused(loaded, indigo, "PermissionError: nope")


def test_an_unexpected_exception_while_reading(loaded, indigo, tmp_path, monkeypatch):
    install(indigo, tmp_path, XML)

    def broken(path):
        raise RuntimeError("boom")

    monkeypatch.setattr(indigo_world, "_read_capped", broken)
    assert_not_refused(loaded, indigo, "RuntimeError: boom", with_props=True)


def test_an_unknown_encoding_in_the_xml_declaration(loaded, indigo, tmp_path):
    install(indigo, tmp_path, '<?xml version="1.0" encoding="nonsense-9"?><Actions/>')
    reply = validate(loaded, indigo, step())
    assert reply["valid"] is True and reply["problems"] == []
    assert only(reply["notChecked"], AT + ".action_id")[0]["reason"].startswith(
        "the plugin's Actions.xml could not be read (")


def test_asking_indigo_for_the_plugin_raising_is_not_a_missing_action(loaded, indigo, tmp_path, monkeypatch):
    install(indigo, tmp_path, XML)
    real = indigo.server.getPlugin
    calls = []

    def flaky(plugin_id):
        calls.append(plugin_id)
        if len(calls) > 1:  # the installed-and-enabled check passes, then Indigo fails
            raise RuntimeError("server busy")
        return real(plugin_id)

    monkeypatch.setattr(indigo.server, "getPlugin", flaky)
    reply = validate(loaded, indigo, step())
    assert reply["problems"] == []
    assert only(reply["notChecked"], AT + ".action_id") == [unreadable("asking Indigo about the plugin failed "
                                                                       "(RuntimeError: server busy)")]


def test_a_file_that_lists_no_actions_is_not_a_refusal(loaded, indigo, tmp_path):
    install(indigo, tmp_path, "<Actions/>")
    reply = validate(loaded, indigo, step("sendNote"))
    assert reply["valid"] is True and reply["problems"] == []
    assert only(reply["notChecked"], AT + ".action_id") == [{
        "path": AT + ".action_id", "reason": "the plugin's Actions.xml lists no actions, so whether action "
                                             "'sendNote' exists is not checked"}]


# -- the shared reader and the names lookup agree --------------------------------------------------------------------


def test_the_names_lookup_still_gives_empty_names_for_every_unreadable_case(indigo, tmp_path):
    for xml in ("not xml <", '<!DOCTYPE a><Actions/>', "<Actions>\x00</Actions>"):
        install(indigo, tmp_path, xml)
        assert indigo_world.PluginActionNames(indigo)(PID, "sendNote") == ("Messenger", "")
    install(indigo, tmp_path, XML)
    assert indigo_world.PluginActionNames(indigo)(PID, "sendNote") == ("Messenger", "Send Note")


# -- props ------------------------------------------------------------------------------------------------------


def test_a_misspelt_prop_is_a_warning_and_the_rule_is_still_valid_with_its_sentence(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    reply = validate(loaded, indigo, step("sendNote", props={"titel": "x", "message": "y"}))
    assert reply["valid"] is True and reply["problems"] == []
    assert reply["warnings"] == [{
        "path": AT + ".props.titel", "kind": "unknown_prop",
        "message": "prop 'titel' is not one of the fields action 'sendNote' declares. The closest is 'title'. It "
                   "declares: title, message. A plugin drops a prop it does not read, so check the spelling; it is "
                   "a warning because a plugin may read a prop it does not declare"}]
    assert reply["sentence"] == 'When variable v changes, it will run "Send Note" (Messenger) with 2 settings.'
    assert reply["note"] == SHOW + " " + WARN_NOTE
    assert only(reply["notChecked"], AT + ".props") == [{"path": AT + ".props", "reason": VALUES}]


def test_an_unknown_prop_with_nothing_close_lists_the_declared_fields_only(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    reply = validate(loaded, indigo, step("sendNote", props={"zzz": 1}))
    assert reply["warnings"][0]["message"] == (
        "prop 'zzz' is not one of the fields action 'sendNote' declares. It declares: title, message. A plugin drops "
        "a prop it does not read, so check the spelling; it is a warning because a plugin may read a prop it does "
        "not declare")


def test_declared_fields_are_capped_at_twenty(loaded, indigo, tmp_path):
    fields = "".join(f'<Field id="f{n:02d}" type="textfield"/>' for n in range(25))
    install(indigo, tmp_path, f'<Actions><Action id="a"><Name>A</Name><ConfigUI>{fields}</ConfigUI></Action></Actions>')
    reply = validate(loaded, indigo, step("a", props={"zzz": 1}))
    message = reply["warnings"][0]["message"]
    assert message.count("f") >= 20 and "f19" in message and "f20" not in message and "and 5 more" in message


def test_labels_and_separators_are_not_input_fields(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    reply = validate(loaded, indigo, step("sendNote", props={"intro": 1, "rule": 2}))
    assert [w["path"] for w in reply["warnings"]] == [AT + ".props.intro", AT + ".props.rule"]


def test_an_action_that_declares_no_fields_gets_a_not_checked_and_no_warning(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    for action in ("sendMail", "onlyLabel"):
        reply = validate(loaded, indigo, step(action, props={"spec": "x", "id": "y"}))
        assert reply["warnings"] == [] and reply["problems"] == []
        assert only(reply["notChecked"], AT + ".props") == [
            {"path": AT + ".props", "reason": "this action declares no fields, so its prop names cannot be checked"},
            {"path": AT + ".props", "reason": VALUES}]
        assert reply["note"] == SHOW


def test_a_step_with_no_props_has_no_props_entry(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    reply = validate(loaded, indigo, step("sendNote"))
    assert reply["notChecked"] == []


# -- the device ----------------------------------------------------------------------------------------------------


def test_an_action_set_up_on_a_device_warns_when_the_step_names_none(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    reply = validate(loaded, indigo, step("pauseDevice"))
    assert reply["valid"] is True
    assert reply["warnings"] == [{
        "path": AT, "kind": "needs_device",
        "message": "this action is set up on a device (filter 'self') and the step names none; name the device in "
                   "`device`"}]
    assert reply["note"] == SHOW + " " + WARN_NOTE


def test_no_warning_when_the_step_names_the_device(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    reply = validate(loaded, indigo, step("pauseDevice", device=ROOM))
    assert reply["warnings"] == [] and reply["note"] == SHOW
    assert only(reply["notChecked"], AT + ".device")[0]["path"] == AT + ".device"


def test_no_device_warning_for_an_action_with_no_filter(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    assert validate(loaded, indigo, step("sendMail"))["warnings"] == []


# -- a plugin that is not installed or not enabled: its file is not read ----------------------------------------------


def fatal_read(path):
    raise AssertionError(f"read {path} of a plugin that is not installed and enabled")


@pytest.mark.parametrize("installed, enabled, kind", [(False, False, "not_found"), (True, False, "lookup_failed")])
def test_an_uninstalled_or_disabled_plugin_keeps_its_old_problem_and_its_file_is_not_read(
        loaded, indigo, tmp_path, monkeypatch, installed, enabled, kind):
    fake, _ = install(indigo, tmp_path, XML)
    fake.installed, fake.enabled = installed, enabled
    monkeypatch.setattr(indigo_world, "_read_capped", fatal_read)
    reply = validate(loaded, indigo, step("sendNot", props={"zz": 1}))
    assert [(p["path"], p["kind"]) for p in reply["problems"]] == [(AT, kind)]
    assert reply["valid"] is False and reply["warnings"] == []
    assert only(reply["notChecked"], AT + ".action_id") == [{
        "path": AT + ".action_id", "reason": "the plugin did not pass the check above (see problems), so its "
                                             "actions were not read"}]


# -- the warnings key, on every reply shape ---------------------------------------------------------------------------


def test_every_reply_of_the_three_actions_carries_warnings(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    shapes = [
        call(loaded, indigo, "validate", spec="{not json"),
        call(loaded, indigo, "validate", spec=json.dumps({"id": "x", "bogus": 1})),
        call(loaded, indigo, "validate", spec=spec_of(step("sendNote"))),
        call(loaded, indigo, "apply", spec="{not json"),
        call(loaded, indigo, "apply", spec=json.dumps({"id": "x", "bogus": 1})),
        call(loaded, indigo, "apply", spec=spec_of(step("sendNot"))),
        call(loaded, indigo, "apply", spec=spec_of(step("sendNote", props={"zzz": 1}), rid="warned")),
        call(loaded, indigo, "rollback", id="nope", number=1),
        call(loaded, indigo, "rollback", id="a"),
    ]
    for reply in shapes:
        assert reply["warnings"] == [] or all(set(w) == {"path", "kind", "message"} for w in reply["warnings"])
        assert isinstance(reply["warnings"], list)


def test_an_applied_rule_with_a_warning_is_written_and_keeps_its_sentence(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    reply = assert_envelope(call(loaded, indigo, "apply", spec=spec_of(step("sendNote", props={"titel": "x"}),
                                                                       rid="warned")), True)
    assert reply["written"] is True and reply["valid"] is True and reply["problems"] == []
    assert [w["kind"] for w in reply["warnings"]] == ["unknown_prop"]
    assert reply["sentence"] == 'When variable v changes, it will run "Send Note" (Messenger) with 1 setting.'
    assert reply["note"].endswith(SHOW + " " + WARN_NOTE)
    assert "warned.json" in files(loaded)


def test_rollback_to_a_version_with_a_warning_reports_it(loaded, indigo, tmp_path, clock):
    install(indigo, tmp_path, XML)
    write_spec(loaded, "viaplugin", variable_spec("viaplugin", then=[step("sendNote", props={"titel": "x"})]))
    settle(loaded, clock)
    reply = assert_envelope(call(loaded, indigo, "rollback", id="viaplugin", number=1), True)
    assert [w["kind"] for w in reply["warnings"]] == ["unknown_prop"]
    assert reply["note"].endswith(SHOW + " " + WARN_NOTE)


def test_an_identical_text_no_op_still_reports_its_warnings(loaded, indigo, tmp_path, clock):
    install(indigo, tmp_path, XML)
    text = spec_of(step("sendNote", props={"titel": "x"}), rid="viaplugin")
    write_spec(loaded, "viaplugin", json.loads(text))
    settle(loaded, clock)
    reply = assert_envelope(call(loaded, indigo, "apply", spec=read(loaded, "viaplugin.json")), True)
    assert reply["written"] is False and [w["kind"] for w in reply["warnings"]] == ["unknown_prop"]


def test_no_warning_note_when_there_is_no_warning(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    reply = assert_envelope(call(loaded, indigo, "apply", spec=spec_of(step("sendNote", props={"title": "x"}),
                                                                       rid="clean")), True)
    assert reply["warnings"] == [] and WARN_NOTE not in reply["note"]


def test_a_warning_is_added_when_the_sentence_is_missing_too(loaded, indigo, tmp_path, monkeypatch):
    install(indigo, tmp_path, XML)

    def cannot(*args, **kwargs):
        raise RuntimeError("cannot describe")

    monkeypatch.setattr(agent_actions, "clipped_lead", cannot)
    reply = validate(loaded, indigo, step("sendNote", props={"titel": "x"}))
    assert reply["sentence"] == "" and reply["note"] == agent_actions.NO_SENTENCE + " " + WARN_NOTE


def test_warnings_on_a_refused_spec_are_still_shown(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    reply = validate(loaded, indigo, step("sendNote", props={"titel": "x"}),
                     {"device": {"id": 77, "name": "Gone"}, "turn": "on"})
    assert reply["valid"] is False and [p["kind"] for p in reply["problems"]] == ["not_found"]
    assert [w["kind"] for w in reply["warnings"]] == ["unknown_prop"]
    assert reply["note"] == ""


# -- explain and the spec loader are not changed ----------------------------------------------------------------------


def test_explain_has_no_warnings_key(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    reply = assert_envelope(call(loaded, indigo, "explain", spec=spec_of(step("sendNote", props={"titel": "x"}))), True)
    assert "warnings" not in reply


def test_a_spec_file_with_a_wrong_action_id_still_loads(loaded, indigo, tmp_path, clock):
    install(indigo, tmp_path, XML)
    write_spec(loaded, "viaplugin", variable_spec("viaplugin", then=[step("sendNot")]))
    settle(loaded, clock)
    assert "viaplugin" in [a["id"] for a in call(loaded, indigo, "list")["automations"]]
