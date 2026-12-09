"""The device policy (ADR-0009): who is denied, and that unknown is never allowed."""

import pytest

import device_policy as dp
from reference_validation import LookupFailed, ReferenceNotFound

TEXECOM = "com.racarter.indigoplugin.texecom"


def facts(dev_id=5, name="Dev", plugin="", sub="", confirm=False, lock=False):
    return dp.DeviceFacts(dev_id, name, plugin, sub, confirm, lock)


def reader(table):
    def read(device_id):
        if device_id not in table:
            raise ReferenceNotFound(f"device {device_id} does not exist")
        item = table[device_id]
        if isinstance(item, Exception):
            raise item
        return item

    return read


def spec(*steps):
    return {"id": "r", "name": "R", "when": [{"every": "1h"}], "then": list(steps)}


def turn(dev_id, name="Dev"):
    return {"device": {"id": dev_id, "name": name}, "turn": "on"}


DEFAULT = dp.PolicySettings()


# -- settings ----------------------------------------------------------------------------------------------


def test_defaults_deny_the_texecom_plugin_and_nothing_else():
    for prefs in (None, {}, {"unrelated": "x"}):
        s = dp.parse_settings(prefs)
        assert s.denied_plugins == {TEXECOM} and not s.denied_devices and not s.exempt_devices


def test_a_setting_saved_empty_is_empty_not_the_default():
    assert dp.parse_settings({dp.PREF_DENIED_PLUGINS: ""}).denied_plugins == frozenset()


def test_ids_are_split_on_commas_and_spaces():
    s = dp.parse_settings({dp.PREF_DENIED_DEVICES: "12, 34 56;78", dp.PREF_EXEMPT_DEVICES: "9",
                           dp.PREF_DENIED_PLUGINS: "com.a.b,com.c.d  com.e.f"})
    assert s.denied_devices == {12, 34, 56, 78} and s.exempt_devices == {9}
    assert s.denied_plugins == {"com.a.b", "com.c.d", "com.e.f"}


@pytest.mark.parametrize("prefs, mentions", [
    ({dp.PREF_DENIED_DEVICES: "12, abc"}, "Denied device ids"),
    ({dp.PREF_EXEMPT_DEVICES: "1.5"}, "Exempt device ids"),
    ({dp.PREF_DENIED_PLUGINS: "com.ok, no/slash"}, "Denied plugin ids"),
    ({dp.PREF_DENIED_DEVICES: 12}, "Denied device ids"),
    ({dp.PREF_DENIED_PLUGINS: 7}, "Denied plugin ids"),
])
def test_a_setting_that_cannot_be_read_is_an_error_naming_it_never_a_shorter_list(prefs, mentions):
    with pytest.raises(dp.PolicySettingsError) as err:
        dp.parse_settings(prefs)
    assert mentions in str(err.value)


# -- who is denied -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("fact, word", [
    (facts(confirm=True), "MCPMustConfirm"),
    (facts(sub="Lock"), "lock"),
    (facts(sub="lock"), "lock"),
    (facts(lock=True), "lock"),
    (facts(sub="Garage Controller"), "garage or door"),
    (facts(sub="GarageController"), "garage or door"),
    (facts(sub="Door Controller"), "garage or door"),
    (facts(plugin=TEXECOM), "Denied plugin ids"),
])
def test_each_denial_has_its_own_reason(fact, word):
    problems = dp.check_spec(spec(turn(5)), reader({5: fact}), DEFAULT)
    assert len(problems) == 1 and problems[0].kind == dp.POLICY_DENIED and problems[0].path == "then[0].device"
    assert word in problems[0].message and "id 5" in problems[0].message and "'Dev'" in problems[0].message


@pytest.mark.parametrize("fact", [
    facts(), facts(sub="Plug-In"), facts(sub="Door/Window"), facts(sub="DoorBell"), facts(sub="Blind"),
    facts(plugin="com.simons-plugins.other"),
])
def test_ordinary_devices_are_allowed(fact):
    assert dp.check_spec(spec(turn(5)), reader({5: fact}), DEFAULT) == []


def test_the_denied_devices_setting_denies_a_device():
    s = dp.PolicySettings(denied_devices=frozenset({5}))
    problems = dp.check_spec(spec(turn(5)), reader({5: facts()}), s)
    assert "Denied device ids" in problems[0].message


def test_a_changed_denied_plugins_setting_replaces_the_default():
    s = dp.PolicySettings(denied_plugins=frozenset({"com.other.alarm"}))
    assert dp.check_spec(spec(turn(5)), reader({5: facts(plugin=TEXECOM)}), s) == []
    assert dp.check_spec(spec(turn(5)), reader({5: facts(plugin="com.other.alarm")}), s)


def test_all_the_reasons_a_device_is_denied_are_given_not_just_the_first():
    problems = dp.check_spec(spec(turn(5)), reader({5: facts(sub="Lock", confirm=True, plugin=TEXECOM)}), DEFAULT)
    assert all(w in problems[0].message for w in ("MCPMustConfirm", "lock", "Denied plugin ids"))


def test_an_exempt_device_is_allowed_whatever_denies_it_and_is_not_even_looked_up():
    s = dp.PolicySettings(denied_devices=frozenset({5}), exempt_devices=frozenset({5}))

    def explodes(device_id):
        raise AssertionError("an exempt device was looked up")

    assert dp.check_spec(spec(turn(5)), explodes, s) == []


# -- unknown is not allowed --------------------------------------------------------------------------------


@pytest.mark.parametrize("error", [RuntimeError("database unavailable"), LookupFailed("broke"), OSError("io"),
                                   AttributeError("no props")])
def test_a_device_that_cannot_be_read_is_refused_and_the_failure_is_named(error):
    problems = dp.check_spec(spec(turn(5)), reader({5: error}), DEFAULT)
    assert len(problems) == 1 and problems[0].kind == dp.POLICY_UNREADABLE
    assert type(error).__name__ in problems[0].message and "Unknown is not allowed" in problems[0].message


def test_a_device_that_does_not_exist_is_refused_with_a_different_message():
    problems = dp.check_spec(spec(turn(5)), reader({}), DEFAULT)
    assert problems[0].kind == dp.POLICY_UNREADABLE and "no such device" in problems[0].message
    assert "Unknown is not allowed" not in problems[0].message


def test_a_reader_that_returns_a_non_answer_is_a_refusal_not_a_pass():
    problems = dp.check_spec(spec(turn(5)), lambda device_id: None, DEFAULT)
    assert problems and problems[0].kind == dp.POLICY_UNREADABLE


def test_a_failure_for_one_device_does_not_hide_a_denial_of_another():
    problems = dp.check_spec(spec(turn(5), turn(6, "Lock")),
                             reader({5: RuntimeError("x"), 6: facts(6, "Lock", sub="Lock")}), DEFAULT)
    assert [p.kind for p in problems] == [dp.POLICY_UNREADABLE, dp.POLICY_DENIED]


# -- which steps are covered -------------------------------------------------------------------------------


def test_every_device_control_step_and_a_plugin_actions_device_are_checked():
    locked = facts(sub="Lock")
    steps = [turn(1), {"device": {"id": 2, "name": "D"}, "brightness": 50},
             {"device": {"id": 3, "name": "D"}, "heat_setpoint": 20}, {"device": {"id": 4, "name": "D"},
                                                                       "cool_setpoint": 20},
             {"plugin_action": {"plugin_id": "p.q", "action_id": "x", "device": {"id": 7, "name": "D"}}}]
    table = {i: locked for i in (1, 2, 3, 4, 7)}
    problems = dp.check_spec(spec(*steps), reader(table), DEFAULT)
    assert [p.path for p in problems] == ["then[0].device", "then[1].device", "then[2].device", "then[3].device",
                                          "then[4].plugin_action.device"]


def test_devices_that_are_only_watched_or_not_controlled_are_not_looked_up():
    s = {"id": "r", "name": "R", "when": [{"device": {"id": 8, "name": "D"}, "state": "onState", "becomes": True}],
         "if": [{"device": {"id": 9, "name": "D"}, "state": "onState", "equals": True}],
         "then": [{"log": "x"}, {"variable": {"id": 1, "name": "v"}, "set": "1"},
                  {"plugin_action": {"plugin_id": "p.q", "action_id": "x"}}, {"delay": "1m"}]}

    def explodes(device_id):
        raise AssertionError(f"device {device_id} was looked up")

    assert dp.check_spec(s, explodes, DEFAULT) == []


def test_each_device_is_looked_up_once_however_often_it_is_used():
    calls = []

    def read(device_id):
        calls.append(device_id)
        return facts(device_id)

    dp.check_spec(spec(turn(5), turn(5), turn(5)), read, DEFAULT)
    assert calls == [5]


def test_skipped_paths_are_not_reported_twice():
    problems = dp.check_spec(spec(turn(5)), reader({}), DEFAULT, skip_paths={"then[0].device"})
    assert problems == []


def test_what_the_policy_could_not_inspect_is_said():
    s = spec({"action_group": {"id": 3, "name": "G"}},
             {"plugin_action": {"plugin_id": "p.q", "action_id": "x", "device": {"id": 5, "name": "D"},
                                "props": {"dev": 5}}},
             {"plugin_action": {"plugin_id": "p.q", "action_id": "x"}},
             {"plugin_action": {"plugin_id": "p.q", "action_id": "x", "props": {"dev": 5}}}, turn(5))
    found = dp.not_inspected(s)
    assert [f["path"] for f in found] == ["then[0].action_group", "then[1].plugin_action.props",
                                          "then[2].plugin_action", "then[3].plugin_action"]
    assert "action group" in found[0]["reason"] and "may control a denied device" in found[0]["reason"]
    assert "does not know what" in found[2]["reason"] and "names no device" in found[2]["reason"]
    assert dp.not_inspected(spec(turn(5))) == []


def test_every_plugin_action_that_names_no_device_is_said_to_be_unknown_to_the_policy():
    found = dp.not_inspected(spec({"plugin_action": {"plugin_id": "p.q", "action_id": "x"}}))
    assert [f["path"] for f in found] == ["then[0].plugin_action"]


# -- a denied plugin's own actions -------------------------------------------------------------------------


def action(plugin_id=TEXECOM, **extra):
    return {"plugin_action": dict({"plugin_id": plugin_id, "action_id": "pauseConnection"}, **extra)}


def test_an_action_of_a_denied_plugin_is_refused_with_or_without_a_device():
    for step in (action(), action(device={"id": 5, "name": "D"})):
        problems = dp.check_spec(spec(step), reader({5: facts()}), DEFAULT)
        assert problems[0].kind == dp.POLICY_DENIED and problems[0].path == "then[0].plugin_action.plugin_id"
        assert TEXECOM in problems[0].message and "Denied plugin ids" in problems[0].message


def test_a_denied_plugins_action_is_refused_even_for_an_exempt_device_because_exemption_is_per_device():
    s = dp.PolicySettings(exempt_devices=frozenset({5}))
    problems = dp.check_spec(spec(action(device={"id": 5, "name": "D"})), reader({5: facts()}), s)
    assert [p.path for p in problems] == ["then[0].plugin_action.plugin_id"]
    assert "exempt" in problems[0].message.lower()


def test_an_action_of_a_plugin_that_is_not_denied_is_not_refused_for_its_plugin():
    assert dp.check_spec(spec(action("com.other.plugin")), reader({}), DEFAULT) == []


def test_the_plugin_setting_is_what_decides_which_plugins_actions_are_refused():
    s = dp.PolicySettings(denied_plugins=frozenset({"com.other.alarm"}))
    assert dp.check_spec(spec(action(TEXECOM)), reader({}), s) == []
    assert dp.check_spec(spec(action("com.other.alarm")), reader({}), s)


def test_a_denied_plugins_action_does_not_need_the_device_to_be_readable():
    problems = dp.check_spec(spec(action()), reader({}), DEFAULT)  # no device named: nothing is looked up
    assert [p.kind for p in problems] == [dp.POLICY_DENIED]


# -- how a property counts as set ----------------------------------------------------------------------------


@pytest.mark.parametrize("value, expected", [
    (True, True), (False, False), (None, False), ("true", True), ("True", True), ("false", False), ("", False),
    ("0", False), ("1", True), (1, True), (0, False), ("yes", True), ("anything else", True), ([], False),
    ({"a": 1}, True)])
def test_a_property_counts_as_set_unless_clearly_false(value, expected):
    assert dp.is_set(value) is expected
