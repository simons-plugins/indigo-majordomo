"""Plain words for a step that runs another plugin's action: the lookup (indigo_world.PluginActionNames), the
wording (describe.py) and where it reaches the dashboard data, the `list`/`get` summary line and `explain`."""

import dataclasses
import json
import logging
import os
import sys
import threading
import types
from datetime import datetime, timezone

import pytest

import dashboard
import indigo_world
from agent_snapshot import Entry, Snapshot
from conftest import FakePlugin
from describe import describe_step, lead, summarise
from engine_trace import Trace
from explain import ExplainWorld, explain
from indigo_world import IndigoReader, PluginActionNames
from test_agent_actions import call  # noqa: F401
from test_plugin import advance, clock, plugin, settle, write_spec, variable_spec  # noqa: F401

PID, AID = "com.example.messenger", "sendNote"
ACTIONS_XML = """<?xml version="1.0"?>
<Actions>
  <Action id="other"><Name>Something Else</Name></Action>
  <Action id="sendNote" deviceFilter="self"><Name>Send Note</Name><CallbackMethod>x</CallbackMethod></Action>
  <Action id="noName"><Name>   </Name></Action>
  <Action id="messy"><Name>  Two
   lines&#9;here  </Name></Action>
</Actions>
"""
STEP = {"plugin_action": {"plugin_id": PID, "action_id": AID}}
STEP_ON = {"plugin_action": {"plugin_id": PID, "action_id": AID, "device": {"id": 3, "name": "Door"}}}
OLD = f"run action {AID} of plugin {PID}"


def install(indigo, tmp_path, xml=ACTIONS_XML, name="Messenger", plugin_id=PID):
    """An installed plugin whose bundle folder is tmp_path/'<id>' with an Actions.xml holding `xml`."""
    folder = tmp_path / plugin_id
    (folder / "Contents" / "Server Plugin").mkdir(parents=True, exist_ok=True)
    if xml is not None:
        (folder / "Contents" / "Server Plugin" / "Actions.xml").write_text(xml, encoding="utf-8")
    fake = FakePlugin()
    fake.pluginDisplayName, fake.pluginFolderPath = name, str(folder)
    indigo.server.plugins[plugin_id] = fake
    return fake, folder / "Contents" / "Server Plugin" / "Actions.xml"


def names_of(indigo, plugin_id=PID, action_id=AID, **kwargs):
    return PluginActionNames(indigo, **kwargs)(plugin_id, action_id)


# -- the wording ------------------------------------------------------------------------------------------


def lookup(plugin_name="", action_name=""):
    return lambda plugin_id, action_id: (plugin_name, action_name)


@pytest.mark.parametrize("known, text, text_on", [
    (("Messenger", "Send Note"), 'run "Send Note" (Messenger)', 'run "Send Note" (Messenger) on Door'),
    (("Messenger", ""), f"run action {AID} of Messenger", f"run action {AID} of Messenger on Door"),
    (("", ""), OLD, OLD + " on Door"),
    (("", "Send Note"), f'run "Send Note" (plugin {PID})', f'run "Send Note" (plugin {PID}) on Door'),
])
def test_brief_wording_by_what_is_known(known, text, text_on):
    assert describe_step(STEP, brief=True, names=lookup(*known))[1] == text
    assert describe_step(STEP_ON, brief=True, names=lookup(*known))[1] == text_on


def test_without_a_lookup_the_wording_is_exactly_as_before():
    assert describe_step(STEP, brief=True)[1] == OLD
    assert describe_step(STEP_ON, brief=True)[1] == OLD + " on Door"
    assert describe_step(STEP)[1] == (f"ask plugin '{PID}' to run its action '{AID}' "
                                      "(Indigo does not say whether it acted)")


def test_the_full_wording_keeps_the_ids_and_adds_the_names_in_brackets():
    assert describe_step(STEP_ON, names=lookup("Messenger", "Send Note"))[1] == (
        f"ask plugin '{PID}' [Messenger] to run its action '{AID}' [\"Send Note\"] on device 'Door' (3) "
        "(Indigo does not say whether it acted)")
    assert describe_step(STEP, names=lookup("Messenger", ""))[1] == (
        f"ask plugin '{PID}' [Messenger] to run its action '{AID}' (Indigo does not say whether it acted)")
    assert describe_step(STEP, names=lookup())[1] == describe_step(STEP)[1]


def test_the_lookup_is_asked_with_the_ids_and_only_for_plugin_action_steps():
    asked = []

    def spy(plugin_id, action_id):
        asked.append((plugin_id, action_id))
        return "", ""

    describe_step({"log": "x"}, brief=True, names=spy)
    assert asked == []
    describe_step(STEP, brief=True, names=spy)
    assert asked == [(PID, AID)]


SPEC = {"id": "r", "name": "R", "when": [{"time": "18:00"}], "then": [STEP]}


def test_the_summary_and_the_lead_carry_the_words():
    names = lookup("Messenger", "Send Note")
    assert summarise(SPEC, names=names) == 'At 18:00: run "Send Note" (Messenger).'
    assert lead(SPEC, names=names) == 'At 18:00, it will run "Send Note" (Messenger).'
    assert summarise(SPEC) == f"At 18:00: {OLD}."


# -- the lookup: what it finds ----------------------------------------------------------------------------


def test_both_names_are_found(indigo, tmp_path):
    install(indigo, tmp_path)
    assert names_of(indigo) == ("Messenger", "Send Note")


def test_a_name_is_one_line_and_clipped(indigo, tmp_path):
    install(indigo, tmp_path)
    assert names_of(indigo, action_id="messy") == ("Messenger", "Two lines here")
    install(indigo, tmp_path, xml="<Actions><Action id='a'><Name>%s</Name></Action></Actions>" % ("x" * 500),
            name="P\nq\x00r " + "y" * 500, plugin_id="com.long")
    plugin_name, action_name = names_of(indigo, "com.long", "a")
    assert action_name == "x" * (indigo_world.MAX_NAME - 3) + "..." and len(action_name) == indigo_world.MAX_NAME
    assert plugin_name == ("P q r " + "y" * 500)[:indigo_world.MAX_NAME - 3] + "..."


def test_a_name_that_fits_is_not_marked_and_one_cut_ends_in_dots(indigo, tmp_path):
    for length, shown in ((60, "n" * 60), (61, "n" * 57 + "...")):
        xml = "<Actions><Action id='a'><Name>%s</Name></Action></Actions>" % ("n" * length)
        install(indigo, tmp_path, xml=xml)
        assert PluginActionNames(indigo)(PID, "a")[1] == shown


def test_quotes_and_brackets_in_a_name_cannot_rewrite_the_sentence(indigo, tmp_path):
    xml = ("<Actions><Action id='a'><Name>Set \"Away\" mode</Name></Action>"
           "<Action id='b'><Name>X) and turn off \"Alarm</Name></Action></Actions>")
    install(indigo, tmp_path, xml=xml, name="Mess(en)ger \"x\"")
    assert names_of(indigo, action_id="a") == ("Mess[en]ger 'x'", "Set 'Away' mode")
    both = names_of(indigo, action_id="b")
    assert both[1] == "X] and turn off 'Alarm"
    assert describe_step({"plugin_action": {"plugin_id": PID, "action_id": "b"}}, brief=True,
                         names=lambda p, a: both)[1] == "run \"X] and turn off 'Alarm\" (Mess[en]ger 'x')"


def test_markup_is_kept_as_plain_text_and_control_characters_are_dropped(indigo, tmp_path):
    xml = "<Actions><Action id='a'><Name>&lt;b&gt;Hi&lt;/b&gt;\x07‮</Name></Action></Actions>"
    install(indigo, tmp_path, xml=xml.replace("\x07", ""), name="<i>P</i>\r\nx")
    assert names_of(indigo, action_id="a") == ("<i>P</i> x", "<b>Hi</b>‮".replace("‮", ""))


def test_only_the_plugin_name_is_known_when_the_action_is_not_in_the_file(indigo, tmp_path):
    install(indigo, tmp_path)
    assert names_of(indigo, action_id="missing") == ("Messenger", "")


# -- the lookup: every failure gives empty names and never raises ------------------------------------------


def test_plugin_not_installed(indigo):
    assert names_of(indigo) == ("", "")  # the fake's default plugin is not installed


def test_get_plugin_raises(indigo):
    def boom(plugin_id):
        raise RuntimeError("no server")

    indigo.server.getPlugin = boom
    assert names_of(indigo) == ("", "")


def test_folder_path_empty_keeps_the_plugin_name(indigo, tmp_path):
    fake, _ = install(indigo, tmp_path)
    fake.pluginFolderPath = ""
    assert names_of(indigo) == ("Messenger", "")


def test_display_name_that_cannot_be_read_keeps_the_action_name(indigo, tmp_path):
    fake, _ = install(indigo, tmp_path)
    del fake.pluginDisplayName
    assert names_of(indigo) == ("", "Send Note")


def test_file_missing(indigo, tmp_path):
    install(indigo, tmp_path, xml=None)
    assert names_of(indigo) == ("Messenger", "")


def test_file_unreadable(indigo, tmp_path):
    _, path = install(indigo, tmp_path)

    def unreadable(p):
        raise PermissionError("denied")

    assert names_of(indigo, read_file=unreadable) == ("Messenger", "")
    path.unlink()
    path.mkdir()  # a directory where the file should be
    assert names_of(indigo, "com.example.messenger", "go") == ("Messenger", "")


ENTITY = "<!DOCTYPE a [<!ENTITY e 'boom'>]><Actions><Action id='sendNote'><Name>&e;</Name></Action></Actions>"


@pytest.mark.parametrize("xml", ["<Actions><Action id='x'>", "not xml at all", "", ENTITY])
def test_malformed_xml(indigo, tmp_path, xml):
    install(indigo, tmp_path, xml=xml)
    assert names_of(indigo) == ("Messenger", "")


def test_oversized_file(indigo, tmp_path):
    padding = "x" * (indigo_world.MAX_ACTIONS_BYTES + 1)
    big = f"<Actions><Action id='sendNote'><Name>Send Note</Name></Action><!--{padding}--></Actions>"
    install(indigo, tmp_path, xml=big)
    assert names_of(indigo) == ("Messenger", "")


def test_empty_name(indigo, tmp_path):
    install(indigo, tmp_path)
    assert names_of(indigo, action_id="noName") == ("Messenger", "")


def test_a_file_outside_the_plugin_folder_is_not_followed(indigo, tmp_path):
    _, path = install(indigo, tmp_path)
    outside = tmp_path / "elsewhere.xml"
    outside.write_text(ACTIONS_XML, encoding="utf-8")
    path.unlink()
    path.symlink_to(outside)
    assert names_of(indigo) == ("Messenger", "")


# -- the lookup: the cache --------------------------------------------------------------------------------


def test_a_second_call_does_not_read_the_file(indigo, tmp_path):
    install(indigo, tmp_path)
    reads = []

    def once(path):
        if reads:
            raise AssertionError("the file was read twice")
        reads.append(path)
        return open(path, "rb").read()

    names = PluginActionNames(indigo, read_file=once)
    assert names(PID, AID) == ("Messenger", "Send Note")
    assert names(PID, AID) == ("Messenger", "Send Note") and len(reads) == 1


def test_a_failure_is_cached_briefly_then_tried_again(indigo, tmp_path):
    now = [0.0]
    names = PluginActionNames(indigo, clock=lambda: now[0])
    assert names(PID, AID) == ("", "")
    install(indigo, tmp_path)
    assert names(PID, AID) == ("", "")  # not asked again yet
    now[0] += indigo_world.FAILURE_TTL + 1
    assert names(PID, AID) == ("Messenger", "Send Note")


def test_a_found_name_is_asked_again_after_the_ttl_and_the_cache_is_bounded(indigo, tmp_path):
    _, path = install(indigo, tmp_path)
    now = [0.0]
    names = PluginActionNames(indigo, clock=lambda: now[0])
    assert names(PID, AID) == ("Messenger", "Send Note")
    path.write_text(ACTIONS_XML.replace("Send Note", "Send A Note"), encoding="utf-8")
    assert names(PID, AID)[1] == "Send Note"
    now[0] += indigo_world.FOUND_TTL + 1
    assert names(PID, AID)[1] == "Send A Note"
    for i in range(indigo_world.MAX_CACHED + 50):
        names(PID, f"id{i}")
    assert len(names._cache) <= indigo_world.MAX_CACHED


# -- where the words arrive -------------------------------------------------------------------------------


def snapshot_of(spec):
    entry = Entry(id=spec["id"], name=spec["name"], file="r.json", spec_text=json.dumps(spec), switch="on",
                  summary_line="", error="")
    return Snapshot(built_at="", started_at="", built_mono=0.0, plugin_version="x", folder="", folder_error="",
                    dropped_events=0, entries=(entry,), failed_files=(), ignored_files=(), problems=(),
                    pending_files=(), first_scan_done=True)


NOW = datetime(2026, 12, 7, 17, 42, tzinfo=timezone.utc)


def test_dashboard_data_has_the_words_in_the_does_list_the_lead_and_the_summary():
    doc = dashboard.build_dashboard(snapshot=snapshot_of(SPEC), view={}, names={}, records=[], now=NOW, running=True,
                                    plugin_version="x", action_names=lookup("Messenger", "Send Note"))
    rule = doc["rules"][0]
    assert rule["description"]["steps"] == ['run "Send Note" (Messenger)']
    assert rule["lead"] == 'At 18:00, it will run "Send Note" (Messenger).'
    assert rule["summary"] == 'At 18:00: run "Send Note" (Messenger).'
    plain = dashboard.build_dashboard(snapshot=snapshot_of(SPEC), view={}, names={}, records=[], now=NOW, running=True,
                                      plugin_version="x")
    assert plain["rules"][0]["description"]["steps"] == [OLD]


def test_a_new_run_record_has_the_words_and_a_stored_one_keeps_its_text():
    spec = dict(SPEC, then=[STEP])
    trace = Trace("r", datetime(2026, 12, 7, 12, 0), {"when_index": 0, "kind": "time", "time": "18:00"}, spec["then"])
    trace.steps[0]["status"] = "ok"
    new = dashboard.compact_trace(trace.to_dict(), "R", spec, action_names=lookup("Messenger", "Send Note"))
    old = dashboard.compact_trace(trace.to_dict(), "R", spec)
    assert [s["text"] for s in new["steps"]] == ['run "Send Note" (Messenger)']
    assert [s["text"] for s in old["steps"]] == [OLD]
    # building the page from a stored record never rewrites it
    doc = dashboard.build_dashboard(snapshot=snapshot_of(spec), view={}, names={}, records=[old], now=NOW,
                                    running=True, plugin_version="x", action_names=lookup("Messenger", "Send Note"))
    assert old["steps"][0]["text"] == OLD
    assert [s["text"] for s in doc["rules"][0]["runs"][0]["steps"]] == [OLD]


def test_explain_keeps_the_ids_and_adds_the_names(indigo):
    reader = IndigoReader(indigo)
    payload = explain(SPEC, ExplainWorld(reader), datetime(2026, 12, 7, 18, 0), False,
                      action_names=lookup("Messenger", "Send Note"))
    assert json.loads(payload["stepsJson"])[0]["description"] == (
        f"ask plugin '{PID}' [Messenger] to run its action '{AID}' [\"Send Note\"] "
        "(Indigo does not say whether it acted)")


def test_the_running_plugin_keeps_ids_in_stored_summaries_and_names_on_the_page(plugin, indigo, clock, tmp_path):
    indigo.add_variable(9, "v", "x")
    install(indigo, tmp_path)
    write_spec(plugin, "pa", variable_spec("pa", then=[STEP]))
    settle(plugin, clock)
    ids_line = f"When variable v changes: run action {AID} of plugin {PID}."
    assert call(plugin, indigo, "list")["automations"][0]["summaryLine"] == ids_line
    assert call(plugin, indigo, "get", id="pa")["summaryLine"] == ids_line
    assert plugin._devices.rules["pa"].summary == ids_line  # the device's summary state and description
    doc = plugin._dashboard_document(clock(), True)
    rule = doc["rules"][0]
    assert rule["description"]["steps"] == ['run "Send Note" (Messenger)']
    assert rule["summary"] == 'When variable v changes: run "Send Note" (Messenger).'
    assert rule["lead"] == 'When variable v changes, it will run "Send Note" (Messenger).'
    spec_text = call(plugin, indigo, "get", id="pa")["specJson"]
    assert PID in spec_text and AID in spec_text  # the spec itself still names the ids


def test_the_page_summary_is_made_live_so_a_stored_one_cannot_go_stale():
    stale = Entry(id="r", name="R", file="r.json", spec_text=json.dumps(SPEC), switch="on",
                  summary_line=f"At 18:00: {OLD}.", error="")
    snap = dataclasses.replace(snapshot_of(SPEC), entries=(stale,))
    doc = dashboard.build_dashboard(snapshot=snap, view={}, names={}, records=[], now=NOW, running=True,
                                    plugin_version="x", action_names=lookup("Messenger", "Send Note"))
    assert doc["rules"][0]["summary"] == 'At 18:00: run "Send Note" (Messenger).'
    kept = dashboard.build_dashboard(snapshot=snap, view={}, names={}, records=[], now=NOW, running=True,
                                     plugin_version="x")
    assert kept["rules"][0]["summary"] == f"At 18:00: {OLD}."  # no lookup: the stored line, as before


# -- it never raises --------------------------------------------------------------------------------------


BOGUS_ENCODING = '<?xml version="1.0" encoding="x-mac-bogus"?>' + ACTIONS_XML.split("?>", 1)[1]


def test_an_unknown_encoding_in_the_xml_declaration_gives_the_plugin_name_only(indigo, tmp_path):
    install(indigo, tmp_path, xml=BOGUS_ENCODING)
    assert names_of(indigo) == ("Messenger", "")


def test_any_unexpected_failure_gives_empty_names_and_is_logged_once_at_debug(indigo, tmp_path, caplog):
    install(indigo, tmp_path)
    now = [0.0]

    def broken(path):
        raise MemoryError("odd")

    log = logging.getLogger("names-test")
    names = PluginActionNames(indigo, read_file=broken, clock=lambda: now[0], logger=log)
    with caplog.at_level(logging.DEBUG, logger="names-test"):
        assert names(PID, AID) == ("Messenger", "")
        now[0] += indigo_world.FAILURE_TTL + 1
        assert names(PID, AID) == ("Messenger", "")
    messages = [r.getMessage() for r in caplog.records if r.name == "names-test"]
    assert len(messages) == 1 and "odd" in messages[0] and all(r.levelno == logging.DEBUG for r in caplog.records)


def test_expected_failures_are_silent(indigo, tmp_path, caplog):
    install(indigo, tmp_path, xml=None)
    log = logging.getLogger("names-quiet")
    names = PluginActionNames(indigo, logger=log)
    with caplog.at_level(logging.DEBUG, logger="names-quiet"):
        names(PID, AID)
        names("com.not.installed", "x")
        install(indigo, tmp_path)
        PluginActionNames(indigo, logger=log)(PID, "missing")
    assert [r for r in caplog.records if r.name == "names-quiet"] == []


def test_a_lookup_that_raises_is_treated_as_no_names_by_describe_and_summarise():
    def broken(plugin_id, action_id):
        raise RuntimeError("lookup bug")

    assert describe_step(STEP, brief=True, names=broken)[1] == OLD
    assert describe_step(STEP, names=broken)[1] == describe_step(STEP)[1]
    assert summarise(SPEC, names=broken) == f"At 18:00: {OLD}."
    assert lead(SPEC, names=broken) == f"At 18:00, it will {OLD}."


def test_the_running_plugin_with_an_unknown_encoding_still_loads_the_rule_and_explains(plugin, indigo, clock, tmp_path):
    indigo.add_variable(9, "v", "x")
    install(indigo, tmp_path, xml=BOGUS_ENCODING)
    write_spec(plugin, "pa", variable_spec("pa", then=[STEP]))
    settle(plugin, clock)
    assert call(plugin, indigo, "list")["automations"][0]["switch"] == "on"
    reply = call(plugin, indigo, "explain", id="pa")
    assert reply["ok"] is True
    assert json.loads(reply["stepsJson"])[0]["description"] == (
        f"ask plugin '{PID}' [Messenger] to run its action '{AID}' (Indigo does not say whether it acted)")
    assert plugin._dashboard_document(clock(), True)["rules"][0]["description"]["steps"] == [
        f"run action {AID} of Messenger"]


def test_threads_at_the_cache_bound_never_raise(indigo, tmp_path):
    install(indigo, tmp_path)
    names = PluginActionNames(indigo)
    errors = []

    def work(seed):
        try:
            for i in range(300):
                names(PID, f"id{seed}-{i}")
        except BaseException as exc:  # the test records anything at all
            errors.append(exc)

    before = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    finally:
        sys.setswitchinterval(before)
    assert errors == [] and len(names._cache) <= indigo_world.MAX_CACHED


def test_the_first_of_two_actions_with_one_id_wins_and_only_top_level_actions_count(indigo, tmp_path):
    xml = ("<Actions><Action id='dup'><Name>First</Name></Action><Action id='dup'><Name>Second</Name></Action>"
           "<Wrapper><Action id='deep'><Name>Hidden</Name></Action></Wrapper></Actions>")
    install(indigo, tmp_path, xml=xml)
    assert names_of(indigo, action_id="dup") == ("Messenger", "First")
    assert names_of(indigo, action_id="deep") == ("Messenger", "")
