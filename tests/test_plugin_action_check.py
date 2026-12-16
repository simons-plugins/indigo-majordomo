"""ADR-0014: `validate`, `apply` and `rollback` check a `plugin_action` step against the other plugin's own
Actions.xml: a wrong action id is refused, an unknown prop name or a missing device is a warning, and everything that
could not be checked is a visible `notChecked` entry. Never "not found" for a file that could not be read, never
"fine" for one either."""

import json
import logging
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
  <Action id="sep1"/>
  <Action id="sendMail"><Name>Send Mail</Name><CallbackMethod>m</CallbackMethod></Action>
  <Action id="pauseDevice" deviceFilter="self"><Name>Pause</Name><CallbackMethod>p</CallbackMethod></Action>
  <Action id="onlyLabel"><Name>Only a label</Name><CallbackMethod>l</CallbackMethod>
    <ConfigUI><Field id="note" type="label"><Label>Nothing to set.</Label></Field></ConfigUI>
  </Action>
  <Action id="withDevice" deviceFilter="self"><Name>With device</Name><CallbackMethod>w</CallbackMethod>
    <ConfigUI><Field id="level" type="textfield"/></ConfigUI></Action>
</Actions>
"""
ROOM = {"id": 5, "name": "Lamp"}
NUL_REASON = "it holds a NUL byte (it may be in a wide encoding such as UTF-16), and is not read"
DEVICE_NOT_CHECKED = {"path": "then[0].plugin_action.device",
                      "reason": "only that the device exists is checked, not that this plugin's action accepts it"}
VALUES = ("the values of a plugin action's props, and which of its fields it needs, are not checked: Indigo's files "
          "do not say")


def warn_note(count):
    what = "1 warning" if count == 1 else f"{count} warnings"
    return (f"{what} in `warnings`: the plugin could not confirm something about a plugin action step. "
            f"Read {'it' if count == 1 else 'them'} and tell the person; the rule may already be running.")


WARN_NOTE = warn_note(1)
LOOKUP = ("Correct action_id and try again (if the MCP Lite plugin is installed, its tool list_plugin_actions lists a "
          "plugin's actions and field names)")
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

NOT_FOUND = ("plugin 'com.example.messenger' (Messenger) lists no action 'sendNot'. The closest id it lists is "
             "'sendNote'. " + LOOKUP)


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
        "plugin 'com.example.messenger' (Messenger) lists no action 'zzzz'. It lists: 'act0', 'act1', 'act2', 'act3', "
        "'act4', 'act5', 'act6', 'act7', 'act8', 'act9' and 3 more. " + LOOKUP)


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
    assert "The closest id it lists is 'sendNotice'." in reply["problems"][0]["message"]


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
    assert_not_refused(loaded, indigo, "it declares a DOCTYPE or an entity, and is not read")


def test_a_file_with_a_nul_byte(loaded, indigo, tmp_path):
    install(indigo, tmp_path, "<Actions>\x00</Actions>")
    assert_not_refused(loaded, indigo, NUL_REASON)


def test_a_utf16_file_is_said_to_be_in_a_wide_encoding_not_to_declare_a_doctype(loaded, indigo, tmp_path):
    _, xml = install(indigo, tmp_path, XML)
    xml.write_bytes(XML.encode("utf-16"))
    assert_not_refused(loaded, indigo, NUL_REASON)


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
    assert only(reply["notChecked"], AT + ".action_id") == [unreadable("LookupError: unknown encoding: nonsense-9")]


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
                   "declares: 'title', 'message'. A plugin ignores a prop it does not read, so check the spelling; "
                   "it is a warning because a plugin may read a prop it does not declare"}]
    assert reply["sentence"] == ("When variable v changes, it will run \"Send Note\" (Messenger) with settings (titel 'x', message 'y').")
    assert reply["note"] == WARN_NOTE + " " + SHOW
    assert only(reply["notChecked"], AT + ".props") == [{"path": AT + ".props", "reason": VALUES}]


def test_an_unknown_prop_with_nothing_close_lists_the_declared_fields_only(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    reply = validate(loaded, indigo, step("sendNote", props={"zzz": 1}))
    assert reply["warnings"][0]["message"] == (
        "prop 'zzz' is not one of the fields action 'sendNote' declares. It declares: 'title', 'message'. A plugin "
        "ignores a prop it does not read, so check the spelling; it is a warning because a plugin may read a prop it "
        "does not declare")


def test_declared_fields_are_capped_at_twenty(loaded, indigo, tmp_path):
    fields = "".join(f'<Field id="f{n:02d}" type="textfield"/>' for n in range(25))
    install(indigo, tmp_path, f'<Actions><Action id="a"><Name>A</Name><ConfigUI>{fields}</ConfigUI></Action></Actions>')
    reply = validate(loaded, indigo, step("a", props={"zzz": 1}))
    listed = ", ".join(f"'f{n:02d}'" for n in range(20))
    assert reply["warnings"][0]["message"] == (
        f"prop 'zzz' is not one of the fields action 'a' declares. It declares: {listed} and 5 more. A plugin "
        "ignores a prop it does not read, so check the spelling; it is a warning because a plugin may read a prop it "
        "does not declare")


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
    assert reply["note"] == WARN_NOTE + " " + SHOW


def test_no_warning_when_the_step_names_the_device(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    reply = validate(loaded, indigo, step("pauseDevice", device=ROOM))
    assert reply["warnings"] == [] and reply["note"] == SHOW
    assert only(reply["notChecked"], AT + ".device") == [DEVICE_NOT_CHECKED]


def test_no_device_warning_for_an_action_with_no_filter(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    assert validate(loaded, indigo, step("sendMail"))["warnings"] == []


# -- a plugin that is not installed or not enabled: its file is not read ----------------------------------------------


@pytest.mark.parametrize("installed, enabled, kind", [(False, False, "not_found"), (True, False, "lookup_failed")])
def test_an_uninstalled_or_disabled_plugin_keeps_its_old_problem_and_its_file_is_not_read(
        loaded, indigo, tmp_path, monkeypatch, installed, enabled, kind):
    fake, _ = install(indigo, tmp_path, XML)
    fake.installed, fake.enabled = installed, enabled
    reads = []  # a raising stand-in would be swallowed by the reader's broad except, so record and assert instead
    monkeypatch.setattr(indigo_world, "_read_capped", lambda path: reads.append(path) or b"<Actions/>")
    reply = validate(loaded, indigo, step("sendNot", props={"zz": 1}))
    assert reads == []
    assert [(p["path"], p["kind"]) for p in reply["problems"]] == [(AT, kind)]
    assert reply["valid"] is False and reply["warnings"] == []
    assert only(reply["notChecked"], AT + ".action_id") == [{
        "path": AT + ".action_id", "reason": "the plugin did not pass the check above (see problems), so its "
                                             "actions were not read"}]
    assert only(reply["notChecked"], AT + ".props") == [
        {"path": AT + ".props", "reason": "the plugin did not pass the check above, so prop names are not checked"},
        {"path": AT + ".props", "reason": VALUES}]


# -- the warnings key, on every reply shape ---------------------------------------------------------------------------


def test_every_reply_of_the_three_actions_carries_exactly_the_warnings_it_should(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    unknown = [(AT + ".props.zzz", "unknown_prop")]
    shapes = [
        (call(loaded, indigo, "validate", spec="{not json"), []),
        (call(loaded, indigo, "validate", spec=json.dumps({"id": "x", "bogus": 1})), []),
        (call(loaded, indigo, "validate", spec=spec_of(step("sendNote"))), []),
        (call(loaded, indigo, "validate", spec=spec_of(step("sendNote", props={"zzz": 1}))), unknown),
        (call(loaded, indigo, "apply", spec="{not json"), []),
        (call(loaded, indigo, "apply", spec=json.dumps({"id": "x", "bogus": 1})), []),
        (call(loaded, indigo, "apply", spec=spec_of(step("sendNot"))), []),
        (call(loaded, indigo, "apply", spec=spec_of(step("sendNote", props={"zzz": 1}), rid="warned")), unknown),
        (call(loaded, indigo, "rollback", id="nope", number=1), []),
        (call(loaded, indigo, "rollback", id="a"), []),
    ]
    for reply, expected in shapes:
        assert [(w["path"], w["kind"]) for w in reply["warnings"]] == expected
        assert all(set(w) == {"path", "kind", "message"} for w in reply["warnings"])


def test_an_applied_rule_with_a_warning_is_written_and_keeps_its_sentence(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    reply = assert_envelope(call(loaded, indigo, "apply", spec=spec_of(step("sendNote", props={"titel": "x"}),
                                                                       rid="warned")), True)
    assert reply["written"] is True and reply["valid"] is True and reply["problems"] == []
    assert [w["kind"] for w in reply["warnings"]] == ["unknown_prop"]
    assert reply["sentence"] == "When variable v changes, it will run \"Send Note\" (Messenger) with settings (titel 'x')."
    assert reply["note"].startswith(WARN_NOTE + " warned.json is written.") and reply["note"].endswith(SHOW)
    assert "warned.json" in files(loaded)


def test_rollback_to_a_version_with_a_warning_reports_it(loaded, indigo, tmp_path, clock):
    install(indigo, tmp_path, XML)
    write_spec(loaded, "viaplugin", variable_spec("viaplugin", then=[step("sendNote", props={"titel": "x"})]))
    settle(loaded, clock)
    reply = assert_envelope(call(loaded, indigo, "rollback", id="viaplugin", number=1), True)
    assert [w["kind"] for w in reply["warnings"]] == ["unknown_prop"]
    assert reply["note"].startswith(WARN_NOTE + " The text of version 1 was put through the same checks as apply.")
    assert reply["note"].endswith(SHOW)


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
    assert reply["sentence"] == "" and reply["note"] == WARN_NOTE + " " + agent_actions.NO_SENTENCE


def test_warnings_on_a_refused_spec_are_still_shown(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    reply = validate(loaded, indigo, step("sendNote", props={"titel": "x"}),
                     {"device": {"id": 77, "name": "Gone"}, "turn": "on"})
    assert reply["valid"] is False and [p["kind"] for p in reply["problems"]] == ["not_found"]
    assert [w["kind"] for w in reply["warnings"]] == ["unknown_prop"]
    assert reply["note"] == ""


# -- explain and the spec loader are not changed ----------------------------------------------------------------------


def test_explain_of_a_spec_carries_the_warnings_and_has_no_note(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    reply = assert_envelope(call(loaded, indigo, "explain", spec=spec_of(step("sendNote", props={"titel": "x"}))), True)
    assert [(w["path"], w["kind"]) for w in reply["warnings"]] == [(AT + ".props.titel", "unknown_prop")]
    assert "note" not in reply


def test_explain_of_a_spec_with_a_wrong_action_id_is_refused_and_still_has_warnings(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    reply = assert_envelope(call(loaded, indigo, "explain", spec=spec_of(
        step("sendNote", props={"titel": "x"}), step("sendNot"))), False)
    assert [p["path"] for p in reply["problems"]] == ["then[1].plugin_action.action_id"]
    assert [w["kind"] for w in reply["warnings"]] == ["unknown_prop"]


def test_explain_of_a_loaded_rule_has_an_empty_warnings_list_because_it_is_not_reviewed(loaded, indigo, tmp_path,
                                                                                         clock):
    install(indigo, tmp_path, XML)
    write_spec(loaded, "viaplugin", variable_spec("viaplugin", then=[step("sendNote", props={"titel": "x"})]))
    settle(loaded, clock)
    reply = assert_envelope(call(loaded, indigo, "explain", id="viaplugin"), True)
    assert reply["warnings"] == []


def test_every_explain_failure_carries_warnings(loaded, indigo):
    reply = assert_envelope(call(loaded, indigo, "explain"), False)
    assert reply["warnings"] == []


def test_a_spec_file_with_a_wrong_action_id_still_loads(loaded, indigo, tmp_path, clock):
    install(indigo, tmp_path, XML)
    write_spec(loaded, "viaplugin", variable_spec("viaplugin", then=[step("sendNot")]))
    settle(loaded, clock)
    assert "viaplugin" in [a["id"] for a in call(loaded, indigo, "list")["automations"]]


# -- a separator is not an action -----------------------------------------------------------------------------------


def test_a_separator_is_not_an_action_and_a_step_naming_it_is_refused(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    reply = validate(loaded, indigo, step("sep1"))
    assert reply["valid"] is False
    message = reply["problems"][0]["message"]
    assert message.startswith("plugin 'com.example.messenger' (Messenger) lists no action 'sep1'.")
    assert "'sep1'." in message and "sep1'," not in message


def test_a_separator_is_never_suggested_or_listed(loaded, indigo, tmp_path):
    xml = ('<Actions><Action id="sep1"/><Action id="sep2"/><Action id="real"><Name>R</Name>'
           '<CallbackMethod>r</CallbackMethod></Action></Actions>')
    install(indigo, tmp_path, xml)
    reply = validate(loaded, indigo, step("sep"))
    assert "'sep1'" not in reply["problems"][0]["message"].split("lists no action 'sep'.")[1]
    assert "It lists: 'real'." in reply["problems"][0]["message"]


def test_a_file_with_only_separators_lists_no_actions_and_is_not_a_refusal(loaded, indigo, tmp_path):
    install(indigo, tmp_path, '<Actions><Action id="sep1"/><Action id="sep2"/></Actions>')
    reply = validate(loaded, indigo, step("sep1"))
    assert reply["valid"] is True and reply["problems"] == []
    assert only(reply["notChecked"], AT + ".action_id") == [{
        "path": AT + ".action_id", "reason": "the plugin's Actions.xml lists no actions, so whether action "
                                             "'sep1' exists is not checked"}]


def test_an_action_with_a_callback_but_no_name_is_still_an_action(loaded, indigo, tmp_path):
    install(indigo, tmp_path, '<Actions><Action id="quiet"><CallbackMethod>q</CallbackMethod></Action></Actions>')
    assert validate(loaded, indigo, step("quiet"))["problems"] == []


def test_the_names_lookup_gives_an_empty_action_name_for_a_separator(indigo, tmp_path):
    install(indigo, tmp_path, XML)
    assert indigo_world.PluginActionNames(indigo)(PID, "sep1") == ("Messenger", "")


# -- messages ---------------------------------------------------------------------------------------------------------


def test_listed_ids_are_quoted_so_a_space_shows(loaded, indigo, tmp_path):
    install(indigo, tmp_path, '<Actions><Action id=" sendNote"><Name>S</Name><CallbackMethod>s</CallbackMethod>'
                              '</Action></Actions>')
    reply = validate(loaded, indigo, step("sendNote"))
    assert reply["problems"][0]["message"] == (
        "plugin 'com.example.messenger' (Messenger) lists no action 'sendNote'. The closest id it lists is "
        "' sendNote'. The id ' sendNote' it lists differs only in spaces. " + LOOKUP)


def test_an_id_that_differs_only_in_case_says_so(loaded, indigo, tmp_path):
    install(indigo, tmp_path, '<Actions><Action id="SendNote"><Name>S</Name><CallbackMethod>s</CallbackMethod>'
                              '</Action></Actions>')
    reply = validate(loaded, indigo, step("sendNote"))
    assert reply["problems"][0]["message"] == (
        "plugin 'com.example.messenger' (Messenger) lists no action 'sendNote'. The closest id it lists is "
        "'SendNote'. The id 'SendNote' it lists differs only in upper and lower case. " + LOOKUP)


def test_several_close_ids_are_plural(loaded, indigo, tmp_path):
    many = "".join(f'<Action id="send{n}"><Name>S</Name><CallbackMethod>s</CallbackMethod></Action>' for n in "ab")
    install(indigo, tmp_path, f"<Actions>{many}</Actions>")
    message = validate(loaded, indigo, step("sendc"))["problems"][0]["message"]
    assert "The closest ids it lists are 'sendb', 'senda'." in message


# -- the note: warnings first, with the true count ---------------------------------------------------------------


def test_the_warning_note_comes_first_with_the_count_in_validate_apply_and_rollback(loaded, indigo, tmp_path, clock):
    install(indigo, tmp_path, XML)
    two = step("sendNote", props={"titel": "x", "mesage": "y"})
    v = assert_envelope(call(loaded, indigo, "validate", spec=spec_of(two)), True)
    assert v["note"] == warn_note(2) + " " + SHOW
    a = assert_envelope(call(loaded, indigo, "apply", spec=spec_of(two, rid="two")), True)
    assert a["note"].startswith(
        "2 warnings in `warnings`: the plugin could not confirm something about a plugin action step. Read them and "
        "tell the person; the rule may already be running. two.json is written.")
    write_spec(loaded, "viaplugin", variable_spec("viaplugin", then=[two]))
    settle(loaded, clock)
    r = assert_envelope(call(loaded, indigo, "rollback", id="viaplugin", number=1), True)
    assert r["note"].startswith(warn_note(2) + " The text of version 1 was put through the same checks as apply.")


def test_the_identical_text_no_op_names_the_warning_first_too(loaded, indigo, tmp_path, clock):
    install(indigo, tmp_path, XML)
    write_spec(loaded, "viaplugin", variable_spec("viaplugin", then=[step("sendNote", props={"titel": "x"})]))
    settle(loaded, clock)
    reply = assert_envelope(call(loaded, indigo, "apply", spec=read(loaded, "viaplugin.json")), True)
    assert reply["written"] is False and reply["note"].startswith(WARN_NOTE + " The text is identical")


def test_the_warning_list_is_capped_at_twenty_and_the_note_has_the_true_total(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    props = {f"p{n:02d}": n for n in range(23)}
    reply = validate(loaded, indigo, step("sendNote", props=props))
    assert len(reply["warnings"]) == 21
    assert [w["kind"] for w in reply["warnings"][:20]] == ["unknown_prop"] * 20
    assert reply["warnings"][20] == {"path": "then", "kind": "more_warnings",
                                     "message": "3 more warnings were left out; correct these and validate again "
                                                "to see them"}
    assert reply["note"] == warn_note(23) + " " + SHOW


def test_exactly_twenty_warnings_have_no_more_item(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    reply = validate(loaded, indigo, step("sendNote", props={f"p{n:02d}": n for n in range(20)}))
    assert len(reply["warnings"]) == 20 and reply["warnings"][-1]["kind"] == "unknown_prop"


# -- one step failing unexpectedly does not discard the others ---------------------------------------------------


def test_a_step_whose_review_raises_keeps_what_other_steps_found(loaded, indigo, tmp_path, monkeypatch, caplog):
    import plugin_action_check
    install(indigo, tmp_path, XML)
    real = plugin_action_check._review_found

    def boom(review, here, action, info, props):
        if action["action_id"] == "sendMail":
            raise RuntimeError("bad step")
        return real(review, here, action, info, props)

    monkeypatch.setattr(plugin_action_check, "_review_found", boom)
    reply = validate(loaded, indigo, step("sendNot"), step("sendMail", props={"a": 1}),
                     step("sendNote", props={"x": 1}))
    assert [p["path"] for p in reply["problems"]] == ["then[0].plugin_action.action_id"]
    assert [w["path"] for w in reply["warnings"]] == ["then[2].plugin_action.props.x"]
    assert only(reply["notChecked"], "then[1].plugin_action") == [{
        "path": "then[1].plugin_action", "reason": "this step's action could not be checked: the check failed "
                                                   "unexpectedly (RuntimeError: bad step)"}]
    records = [r for r in caplog.records if r.exc_info]
    assert [(r.levelno, r.getMessage()) for r in records] == [(
        logging.ERROR, "rule 'fresh': then[1].plugin_action: checking plugin 'com.example.messenger' action "
                       "'sendMail' failed unexpectedly")]


def test_a_step_after_a_failing_one_is_still_reviewed(loaded, indigo, tmp_path, monkeypatch):
    import plugin_action_check
    install(indigo, tmp_path, XML)
    real = plugin_action_check._review_found

    def boom(review, here, action, info, props):
        if action["action_id"] == "sendMail":
            raise RuntimeError("bad step")
        return real(review, here, action, info, props)

    monkeypatch.setattr(plugin_action_check, "_review_found", boom)
    reply = validate(loaded, indigo, step("sendMail", props={"a": 1}), step("sendNote", props={"x": 1}))
    assert [w["path"] for w in reply["warnings"]] == ["then[1].plugin_action.props.x"]
    assert reply["valid"] is True


# -- an unexpected unreadable file is logged, an expected one is not -------------------------------------------------


def warnings_logged(caplog):
    import logging
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and "Actions.xml" in r.getMessage()]


def test_an_unexpected_read_failure_is_logged_once_per_call_naming_the_plugin(loaded, indigo, tmp_path, monkeypatch,
                                                                              caplog):
    install(indigo, tmp_path, XML)

    def broken(path):
        raise RuntimeError("boom")

    monkeypatch.setattr(indigo_world, "_read_capped", broken)
    validate(loaded, indigo, step("sendNote"), step("sendMail"))
    assert warnings_logged(caplog) == [
        "plugin 'com.example.messenger': its Actions.xml could not be read, so its actions were not checked "
        "(RuntimeError: boom)"]


def test_an_unexpected_failure_of_asking_indigo_is_logged(loaded, indigo, tmp_path, monkeypatch, caplog):
    install(indigo, tmp_path, XML)
    real = indigo.server.getPlugin
    calls = []

    def flaky(plugin_id):
        calls.append(plugin_id)
        if len(calls) > 1:
            raise RuntimeError("server busy")
        return real(plugin_id)

    monkeypatch.setattr(indigo.server, "getPlugin", flaky)
    validate(loaded, indigo, step("sendNote"))
    assert len(warnings_logged(caplog)) == 1 and "server busy" in warnings_logged(caplog)[0]


@pytest.mark.parametrize("make", [lambda f, x: x.unlink(), lambda f, x: x.write_text("not xml <"),
                                  lambda f, x: setattr(f, "pluginFolderPath", None)])
def test_an_expected_unreadable_file_is_not_logged(loaded, indigo, tmp_path, caplog, make):
    fake, xml = install(indigo, tmp_path, XML)
    make(fake, xml)
    validate(loaded, indigo, step("sendNote"))
    assert warnings_logged(caplog) == []


# -- the last review pass: guards, shapes of real files, and what a mutation review found loose ---------------------


def test_the_outer_guard_keeps_the_reference_result_and_says_so(loaded, indigo, tmp_path, monkeypatch, caplog):
    install(indigo, tmp_path, XML)

    def boom(*args, **kwargs):
        raise RuntimeError("review broke")

    monkeypatch.setattr(agent_actions, "review_plugin_actions", boom)
    gone = {"device": {"id": 77, "name": "Gone"}, "turn": "on"}
    with caplog.at_level(logging.WARNING):
        reply = validate(loaded, indigo, step("sendNote"), gone)
    assert reply["valid"] is False and reply["referencesChecked"] is True and reply["warnings"] == []
    assert [(p["path"], p["kind"]) for p in reply["problems"]] == [("then[1].device", "not_found")]
    assert reply["notChecked"] == [{"path": "(document)", "reason": "the plugin actions were not checked: the check "
                                                                   "failed unexpectedly (RuntimeError: review broke)"}]
    assert [(r.levelno, r.getMessage()) for r in caplog.records if "review broke" in r.getMessage()] == [
        (logging.WARNING, "checking plugin actions failed unexpectedly (RuntimeError: review broke)")]


def test_an_outer_failure_on_a_clean_spec_is_still_valid_with_the_root_entry(loaded, indigo, tmp_path, monkeypatch):
    install(indigo, tmp_path, XML)
    monkeypatch.setattr(agent_actions, "review_plugin_actions", lambda *a, **k: 1 / 0)
    reply = validate(loaded, indigo, step("sendNote"))
    assert reply["valid"] is True and reply["problems"] == []
    assert reply["notChecked"] == [{"path": "(document)", "reason": "the plugin actions were not checked: the check "
                                                                   "failed unexpectedly (ZeroDivisionError: division "
                                                                   "by zero)"}]


def test_a_refused_apply_still_carries_the_steps_warnings(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    gone = {"device": {"id": 77, "name": "Gone"}, "turn": "on"}
    reply = assert_envelope(call(loaded, indigo, "apply", spec=spec_of(step("sendNote", props={"titel": "x"}), gone,
                                                                       rid="refused")), False)
    assert reply["written"] is False and [p["kind"] for p in reply["problems"]] == ["not_found"]
    assert [(w["path"], w["kind"]) for w in reply["warnings"]] == [(AT + ".props.titel", "unknown_prop")]
    assert "refused.json" not in files(loaded)


def test_a_refused_rollback_still_carries_the_steps_warnings(loaded, indigo, tmp_path, clock):
    install(indigo, tmp_path, XML)
    write_spec(loaded, "viaplugin", variable_spec("viaplugin", then=[
        step("sendNote", props={"titel": "x"}), {"device": {"id": 5, "name": "Lamp"}, "turn": "on"}]))
    settle(loaded, clock)
    indigo.devices[5].name = "Renamed"  # the name is checked at apply time, so the old version is refused now
    reply = assert_envelope(call(loaded, indigo, "rollback", id="viaplugin", number=1), False)
    assert reply["written"] is False and [p["kind"] for p in reply["problems"]] == ["name_mismatch"]
    assert [(w["path"], w["kind"]) for w in reply["warnings"]] == [(AT + ".props.titel", "unknown_prop")]


def test_the_second_plugin_action_step_is_checked_too(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    reply = validate(loaded, indigo, step("sendNote"), {"log": "between"}, step("sendNot"))
    assert [(p["path"], p["kind"]) for p in reply["problems"]] == [("then[2].plugin_action.action_id", "not_found")]
    reply = validate(loaded, indigo, step("sendNote"), step("sendNote", props={"titel": "x"}))
    assert [(w["path"], w["kind"]) for w in reply["warnings"]] == [("then[1].plugin_action.props.titel",
                                                                    "unknown_prop")]


def test_a_reader_that_raises_something_else_is_a_per_step_not_checked(loaded, indigo, tmp_path, monkeypatch):
    install(indigo, tmp_path, XML)

    def broken(plugin, read=None):
        raise RuntimeError("boom")

    monkeypatch.setattr(indigo_world, "read_actions_file", broken)
    reply = validate(loaded, indigo, step("sendNote"), step("sendMail", props={"a": 1}))
    assert reply["valid"] is True and reply["problems"] == [] and reply["warnings"] == []
    why = "the plugin's Actions.xml could not be read (RuntimeError: boom)"
    assert reply["notChecked"] == [
        {"path": "then[0].plugin_action.action_id", "reason": why + ", so whether action 'sendNote' exists is not "
                                                                     "checked"},
        {"path": "then[1].plugin_action.action_id", "reason": why + ", so whether action 'sendMail' exists is not "
                                                                     "checked"},
        {"path": "then[1].plugin_action.props", "reason": why + ", so prop names are not checked"},
        {"path": "then[1].plugin_action.props", "reason": VALUES}]


def test_two_steps_of_one_plugin_read_its_file_once(loaded, indigo, tmp_path, monkeypatch):
    install(indigo, tmp_path, XML)
    real, reads = indigo_world._read_capped, []

    def counting(path):
        reads.append(path)
        return real(path)

    monkeypatch.setattr(indigo_world, "_read_capped", counting)
    reply = validate(loaded, indigo, step("sendNote"), step("sendMail"))
    assert reply["problems"] == [] and len(reads) == 1


def test_the_unexpected_failure_is_logged_once_for_two_steps_even_when_asked_twice(loaded, indigo, tmp_path,
                                                                                   monkeypatch, caplog):
    install(indigo, tmp_path, XML)

    def broken(plugin, read=None):
        raise RuntimeError("boom")

    monkeypatch.setattr(indigo_world, "read_actions_file", broken)
    validate(loaded, indigo, step("sendNote"), step("sendMail"))
    assert warnings_logged(caplog) == [
        "plugin 'com.example.messenger': its Actions.xml could not be read, so its actions were not checked "
        "(RuntimeError: boom)"]


def test_up_to_three_close_ids_are_listed(loaded, indigo, tmp_path):
    ids = ("sendNote", "sendNotes", "sendNoted", "sendNoteX")
    many = "".join(f'<Action id="{i}"><Name>N</Name><CallbackMethod>c</CallbackMethod></Action>' for i in ids)
    install(indigo, tmp_path, f"<Actions>{many}</Actions>")
    message = validate(loaded, indigo, step("sendNot"))["problems"][0]["message"]
    assert message == ("plugin 'com.example.messenger' (Messenger) lists no action 'sendNot'. The closest ids it lists "
                       "are 'sendNote', 'sendNotes', 'sendNoted'. " + LOOKUP)


def test_a_field_with_no_id_is_not_declared(loaded, indigo, tmp_path):
    install(indigo, tmp_path, '<Actions><Action id="a"><Name>A</Name><ConfigUI><Field id="title" type="textfield"/>'
                              '<Field type="textfield"/></ConfigUI></Action></Actions>')
    message = validate(loaded, indigo, step("a", props={"zzz": 1}))["warnings"][0]["message"]
    assert "It declares: 'title'. A plugin" in message


def test_an_empty_props_object_has_no_props_entry(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    reply = validate(loaded, indigo, step("sendNote", props={}), step("sendMail", props={}))
    assert reply["notChecked"] == [] and reply["warnings"] == []


def test_an_id_with_a_newline_and_runs_of_spaces_is_shown_on_one_line(loaded, indigo, tmp_path):
    install(indigo, tmp_path, '<Actions><Action id="go&#10;   now"><Name>G</Name></Action></Actions>')
    message = validate(loaded, indigo, step("zzzz"))["problems"][0]["message"]
    assert "It lists: 'go\\n   now'." in message and "\n" not in message


def test_explain_of_a_spec_with_a_wrong_action_id_is_refused_with_the_problem(loaded, indigo, tmp_path):
    install(indigo, tmp_path, XML)
    reply = assert_envelope(call(loaded, indigo, "explain", spec=spec_of(step("sendNot"))), False)
    assert [(p["path"], p["kind"]) for p in reply["problems"]] == [(AT + ".action_id", "not_found")]
    assert reply["problems"][0]["message"] == NOT_FOUND and reply["problemCount"] == 1


# -- real file shapes through the check path ---------------------------------------------------------------------------


def test_a_utf8_file_with_a_bom_and_an_encoding_declaration_is_read(loaded, indigo, tmp_path):
    _, xml = install(indigo, tmp_path, XML)
    xml.write_bytes(b"\xef\xbb\xbf" + XML.replace('<?xml version="1.0"?>',
                                                     '<?xml version="1.0" encoding="UTF-8"?>').encode("utf-8"))
    reply = validate(loaded, indigo, step("sendNote", props={"title": "t"}))
    assert reply["problems"] == [] and reply["warnings"] == []
    assert validate(loaded, indigo, step("sendNot"))["problems"][0]["kind"] == "not_found"


def test_an_iso_8859_1_file_is_read(loaded, indigo, tmp_path):
    _, xml = install(indigo, tmp_path, XML)
    text = XML.replace('<?xml version="1.0"?>', '<?xml version="1.0" encoding="ISO-8859-1"?>')
    xml.write_bytes(text.replace("Send Note", "Caf\u00e9 Note").encode("iso-8859-1"))
    assert validate(loaded, indigo, step("sendNote", props={"title": "t"}))["problems"] == []
    assert indigo_world.PluginActionNames(indigo)(PID, "sendNote") == ("Messenger", "Caf\u00e9 Note")


def test_an_action_with_a_hidden_ui_path_is_accepted(loaded, indigo, tmp_path):
    install(indigo, tmp_path, '<Actions><Action id="hid" uiPath="hidden"><Name>H</Name>'
                              '<CallbackMethod>h</CallbackMethod></Action></Actions>')
    reply = validate(loaded, indigo, step("hid"))
    assert reply["valid"] is True and reply["problems"] == [] and reply["warnings"] == []


def test_a_menu_field_with_a_nested_list_is_one_field(loaded, indigo, tmp_path):
    install(indigo, tmp_path, '<Actions><Action id="m"><Name>M</Name><ConfigUI><Field id="mode" type="menu"><Label>M'
                              '</Label><List><Option value="a">A</Option><Option value="b">B</Option></List></Field>'
                              '</ConfigUI></Action></Actions>')
    message = validate(loaded, indigo, step("m", props={"zzz": 1}))["warnings"][0]["message"]
    assert "It declares: 'mode'. A plugin" in message


def test_the_first_of_two_actions_with_one_id_is_used(loaded, indigo, tmp_path):
    install(indigo, tmp_path, '<Actions><Action id="dup"><Name>First</Name><ConfigUI><Field id="one" '
                              'type="textfield"/></ConfigUI></Action><Action id="dup"><Name>Second</Name><ConfigUI>'
                              '<Field id="two" type="textfield"/></ConfigUI></Action></Actions>')
    reply = validate(loaded, indigo, step("dup", props={"one": 1, "two": 2}))
    assert [w["path"] for w in reply["warnings"]] == [AT + ".props.two"]
    assert "It declares: 'one'. A plugin" in reply["warnings"][0]["message"]


def test_the_closest_field_search_stops_once_no_more_warnings_will_be_listed(loaded, indigo, tmp_path, monkeypatch):
    import plugin_action_check
    import agent_actions
    assert plugin_action_check.MAX_HINTED == agent_actions.MAX_WARNINGS  # one limit, held in two modules
    install(indigo, tmp_path, XML)
    real, calls = plugin_action_check.difflib.get_close_matches, []

    def counting(*args, **kwargs):
        calls.append(args[0])
        return real(*args, **kwargs)

    monkeypatch.setattr(plugin_action_check.difflib, "get_close_matches", counting)
    reply = validate(loaded, indigo, step("sendNote", props={f"titel{i:02d}": 1 for i in range(30)}))
    assert len(reply["warnings"]) == 21 and reply["warnings"][-1]["kind"] == "more_warnings"
    assert calls == [f"titel{i:02d}" for i in range(20)]
    assert all("The closest is 'title'." in w["message"] for w in reply["warnings"][:20])

