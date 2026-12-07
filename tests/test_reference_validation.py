"""Reference validation against a fake resolver."""

import pytest

from reference_validation import (DeviceInfo, LOOKUP_FAILED, LookupFailed, NAME_MISMATCH, NOT_FOUND, UNKNOWN_STATE,
                                  ReferenceNotFound, UNSUPPORTED, Unsupported, check_references)
from spec_validation import validate_spec

DEV = {"id": 10, "name": "Lamp"}
VAR = {"id": 20, "name": "mode"}
AG = {"id": 30, "name": "Group"}
STATES = frozenset({"onOffState", "brightnessLevel"})


class FakeResolver:
    def __init__(self, devices=None, variables=None, groups=None, plugin_actions=None, routes=None):
        self.devices = devices or {}
        self.variables = variables or {}
        self.groups = groups or {}
        self.plugin_actions = plugin_actions or set()
        self.routes = routes or set()
        self.step_checks = []
        self.unsupported = set()

    def get_device(self, device_id):
        try:
            return self.devices[device_id]
        except KeyError:
            raise ReferenceNotFound(device_id) from None

    def get_variable_name(self, variable_id):
        try:
            return self.variables[variable_id]
        except KeyError:
            raise ReferenceNotFound(variable_id) from None

    def get_action_group_name(self, action_group_id):
        try:
            return self.groups[action_group_id]
        except KeyError:
            raise ReferenceNotFound(action_group_id) from None

    def check_plugin_action(self, plugin_id, action_id):
        if (plugin_id, action_id) not in self.plugin_actions:
            raise ReferenceNotFound((plugin_id, action_id))

    def check_notify_route(self, route):
        if route not in self.routes:
            raise ReferenceNotFound(route)

    def check_device_step(self, device_id, step_kind):
        self.step_checks.append((device_id, step_kind))
        if (device_id, step_kind) in self.unsupported:
            raise Unsupported(f"no {step_kind}")


class FailingResolver:
    """Every lookup fails: nothing is known about anything."""

    def get_device(self, device_id):
        raise LookupFailed("server busy")

    get_variable_name = get_action_group_name = get_device

    def check_plugin_action(self, plugin_id, action_id):
        raise LookupFailed("server busy")

    def check_device_step(self, device_id, step_kind):
        raise LookupFailed("server busy")

    def check_notify_route(self, route):
        raise LookupFailed("server busy")


class ExplodingResolver:
    """Raises if ANY method is touched: asserts no lookup happened."""

    def __getattr__(self, name):
        raise AssertionError(f"resolver.{name} was touched")


def spec():
    s = {
        "id": "a", "name": "A",
        "when": [{"device": DEV, "state": "onOffState", "becomes": True}, {"variable": VAR, "changes": True}],
        "if": [{"any": [{"not": {"device": DEV, "state": "brightnessLevel", "above": 3}}]}],
        "then": [{"device": DEV, "turn": "on"}, {"variable": VAR, "set": "x"}, {"action_group": AG},
                 {"plugin_action": {"plugin_id": "p", "action_id": "a", "device": DEV}},
                 {"notify": {"message": "m", "via": ["domio", "mail"]}},
                 {"notify": {"message": "m", "via": "telegram"}},
                 {"notify": {"message": "m"}}],
    }
    assert validate_spec(s) == []
    return s


ALL_PATHS = [
    "when[0].device", "when[1].variable", "if[0].any[0].not.device", "then[0].device", "then[1].variable",
    "then[2].action_group", "then[3].plugin_action", "then[3].plugin_action.device", "then[4].notify.via[0]",
    "then[4].notify.via[1]", "then[5].notify.via",
]


def healthy():
    return FakeResolver({10: DeviceInfo("Lamp", STATES)}, {20: "mode"}, {30: "Group"}, {("p", "a")},
                        {"domio", "mail", "telegram"})


def pairs(problems):
    return [(p.path, p.kind) for p in problems]


def test_everything_resolves_gives_no_problems():
    assert check_references(spec(), healthy()) == []


def test_not_found_for_each_kind_with_paths():
    assert pairs(check_references(spec(), FakeResolver())) == [(path, NOT_FOUND) for path in ALL_PATHS]


def test_name_mismatch_states_both_names():
    resolver = healthy()
    resolver.devices[10] = DeviceInfo("Kitchen lamp", STATES)
    problems = check_references(spec(), resolver)
    assert {p.kind for p in problems} == {NAME_MISMATCH}
    assert "Kitchen lamp" in problems[0].message and "Lamp" in problems[0].message


def test_name_mismatch_skipped_when_names_not_checked():
    resolver = healthy()
    resolver.variables[20] = "renamed"
    assert check_references(spec(), resolver, check_names=False) == []
    assert pairs(check_references(spec(), resolver)) == [("when[1].variable", NAME_MISMATCH),
                                                         ("then[1].variable", NAME_MISMATCH)]


def test_action_group_name_mismatch():
    resolver = healthy()
    resolver.groups[30] = "Renamed group"
    problems = check_references(spec(), resolver)
    assert pairs(problems) == [("then[2].action_group", NAME_MISMATCH)]
    assert "Renamed group" in problems[0].message and "Group" in problems[0].message


def test_missing_state_lists_available_states():
    resolver = healthy()
    resolver.devices[10] = DeviceInfo("Lamp", frozenset({"onOffState"}))
    problems = check_references(spec(), resolver)
    assert pairs(problems) == [("if[0].any[0].not.state", UNKNOWN_STATE)]
    assert "brightnessLevel" in problems[0].message and "onOffState" in problems[0].message


def test_unknown_state_on_a_when_device_trigger_is_reported_at_when_state():
    resolver = healthy()
    resolver.devices[10] = DeviceInfo("Lamp", frozenset({"brightnessLevel"}))
    assert pairs(check_references(spec(), resolver)) == [("when[0].state", UNKNOWN_STATE)]


def test_not_found_and_lookup_failed_are_reported_differently():
    class Mixed(FakeResolver):
        def get_variable_name(self, variable_id):
            raise LookupFailed("boom")

    resolver = Mixed(devices=healthy().devices, groups={30: "Group"}, plugin_actions={("p", "a")},
                     routes={"domio", "mail", "telegram"})
    assert pairs(check_references(spec(), resolver)) == [("when[1].variable", LOOKUP_FAILED),
                                                         ("then[1].variable", LOOKUP_FAILED)]
    gone = FakeResolver(devices=healthy().devices, groups={30: "Group"}, plugin_actions={("p", "a")},
                        routes={"domio", "mail", "telegram"})
    assert pairs(check_references(spec(), gone)) == [("when[1].variable", NOT_FOUND), ("then[1].variable", NOT_FOUND)]


def test_failed_lookups_are_never_swallowed_or_called_missing():
    problems = check_references(spec(), FailingResolver())
    assert problems, "a resolver that cannot answer must not yield an empty (valid) result"
    assert pairs(problems) == [(path, LOOKUP_FAILED) for path in ALL_PATHS]
    for p in problems:
        assert "does not exist" not in p.message and "no device" not in p.message
        assert "could not check" in p.message and "server busy" in p.message


def test_unexpected_exception_is_not_swallowed():
    class Broken(FakeResolver):
        def get_device(self, device_id):
            raise RuntimeError("bug")

    with pytest.raises(RuntimeError):
        check_references(spec(), Broken())


def test_state_check_is_skipped_when_device_lookup_failed():
    class OnlyDevicesFail(FakeResolver):
        def get_device(self, device_id):
            raise LookupFailed("devices busy")

    resolver = OnlyDevicesFail(variables={20: "mode"}, groups={30: "Group"}, plugin_actions={("p", "a")},
                               routes={"domio", "mail", "telegram"})
    assert pairs(check_references(spec(), resolver)) == [
        ("when[0].device", LOOKUP_FAILED), ("if[0].any[0].not.device", LOOKUP_FAILED),
        ("then[0].device", LOOKUP_FAILED), ("then[3].plugin_action.device", LOOKUP_FAILED)]


def test_empty_state_list_message():
    resolver = healthy()
    resolver.devices[10] = DeviceInfo("Lamp", frozenset())
    problems = check_references(spec(), resolver)
    assert pairs(problems) == [("when[0].state", UNKNOWN_STATE), ("if[0].any[0].not.state", UNKNOWN_STATE)]
    assert all("(none)" in p.message for p in problems)


# ---- nested groups ------------------------------------------------------------

def test_references_inside_nested_groups_are_found():
    s = {
        "id": "n", "name": "N", "when": [{"time": "10:00"}], "then": [{"log": "x"}],
        "if": [
            {"all": [{"sun": "up"}, {"device": {"id": 11, "name": "A"}, "state": "s", "equals": "x"}]},
            {"any": [{"sun": "up"}, {"device": {"id": 12, "name": "B"}, "state": "s", "equals": "x"}]},
            {"all": [{"sun": "up"}, {"not": {"device": {"id": 13, "name": "C"}, "state": "s", "equals": "x"}}]},
        ],
    }
    assert validate_spec(s) == []
    assert pairs(check_references(s, FakeResolver())) == [
        ("if[0].all[1].device", NOT_FOUND), ("if[1].any[1].device", NOT_FOUND),
        ("if[2].all[1].not.device", NOT_FOUND)]


# ---- run-time mode (check_names=False) -----------------------------------------

def test_run_time_mode_missing_everything_is_not_found():
    problems = check_references(spec(), FakeResolver(), check_names=False)
    assert pairs(problems) == [(path, NOT_FOUND) for path in ALL_PATHS]


def test_run_time_mode_all_failing_is_lookup_failed():
    problems = check_references(spec(), FailingResolver(), check_names=False)
    assert pairs(problems) == [(path, LOOKUP_FAILED) for path in ALL_PATHS]


def test_run_time_mode_missing_state_is_still_reported_and_names_never_are():
    resolver = FakeResolver({10: DeviceInfo("Renamed lamp", frozenset({"onOffState"}))}, {20: "other"}, {30: "Other"},
                            {("p", "a")}, {"domio", "mail", "telegram"})
    problems = check_references(spec(), resolver, check_names=False)
    assert pairs(problems) == [("if[0].any[0].not.state", UNKNOWN_STATE)]


def test_plugin_action_and_notify_route_are_checked_even_without_names():
    class Picky(FakeResolver):
        def check_plugin_action(self, plugin_id, action_id):
            raise LookupFailed("plugin list unreadable")

        def check_notify_route(self, route):
            if route == "mail":
                raise ReferenceNotFound(route)

    resolver = Picky(healthy().devices, {20: "mode"}, {30: "Group"})
    for names in (True, False):
        problems = check_references(spec(), resolver, check_names=names)
        assert pairs(problems) == [("then[3].plugin_action", LOOKUP_FAILED), ("then[4].notify.via[1]", NOT_FOUND)]
    assert "plugin list unreadable" in problems[0].message


def test_mixed_partial_failure_in_one_run():
    class Mixed(FakeResolver):
        def get_device(self, device_id):
            if device_id == 10:
                raise LookupFailed("device 10 unreadable")
            return super().get_device(device_id)

    s = {
        "id": "m", "name": "M",
        "when": [{"device": DEV, "state": "s", "becomes": True},
                 {"device": {"id": 11, "name": "Gone"}, "state": "s", "becomes": True}],
        "then": [{"device": DEV, "turn": "on"}, {"variable": VAR, "set": "x"}, {"action_group": AG}],
    }
    assert validate_spec(s) == []
    problems = check_references(s, Mixed(variables={20: "other"}, groups={30: "Group"}))
    assert pairs(problems) == [("when[0].device", LOOKUP_FAILED), ("when[1].device", NOT_FOUND),
                               ("then[0].device", LOOKUP_FAILED), ("then[1].variable", NAME_MISMATCH)]


def test_spec_without_references_never_touches_the_resolver():
    s = {
        "id": "plain", "name": "Plain",
        "when": [{"time": "10:00"}, {"every": "5m"}],
        "if": [{"sun": "down"}, {"after": "sunset", "before": "23:00"},
               {"any": [{"sun": "up"}, {"not": {"sun": "up"}}]}],
        "then": [{"log": "x"}, {"delay": "5s"}, {"notify": {"message": "m"}}],
    }
    assert validate_spec(s) == []
    assert check_references(s, ExplodingResolver()) == []
    assert check_references(s, ExplodingResolver(), check_names=False) == []


# ---- caller bugs raise ---------------------------------------------------------

def test_invalid_spec_raises_naming_count_and_first_problem():
    s = spec()
    s["when"][0]["device"] = {"name": "x"}
    s["then"][0]["turn"] = "sideways"
    with pytest.raises(ValueError) as caught:
        check_references(s, ExplodingResolver())
    assert "2 problem" in str(caught.value) and "when[0].device.id" in str(caught.value)


def test_non_dict_spec_raises():
    with pytest.raises(ValueError):
        check_references([], ExplodingResolver())


def test_wrong_resolver_return_types_raise_type_error():
    class NoneVariable(FakeResolver):
        def get_variable_name(self, variable_id):
            return None

    class IntGroup(FakeResolver):
        def get_action_group_name(self, action_group_id):
            return 5

    class StrDevice(FakeResolver):
        def get_device(self, device_id):
            return "Lamp"

    class NoneDevice(FakeResolver):
        def get_device(self, device_id):
            return None

    base = healthy()
    for cls, method, value in ((NoneVariable, "get_variable_name", "None"), (IntGroup, "get_action_group_name", "5"),
                               (StrDevice, "get_device", "'Lamp'"), (NoneDevice, "get_device", "None")):
        resolver = cls(base.devices, base.variables, base.groups, base.plugin_actions, base.routes)
        with pytest.raises(TypeError) as caught:
            check_references(spec(), resolver)
        assert method in str(caught.value) and value in str(caught.value)


# ---- DeviceInfo ----------------------------------------------------------------

@pytest.mark.parametrize("name", ["", None, 5, b"x"])
def test_device_info_requires_a_non_empty_string_name(name):
    with pytest.raises((TypeError, ValueError)):
        DeviceInfo(name, frozenset())


def test_device_info_rejects_a_plain_string_for_state_ids():
    with pytest.raises(TypeError):
        DeviceInfo("Lamp", "onOffState")


def test_device_info_rejects_non_iterable_state_ids():
    with pytest.raises(TypeError):
        DeviceInfo("Lamp", 5)


def test_device_info_coerces_iterables_to_frozenset():
    for states in (["a", "b"], ("a", "b"), {"a", "b"}, (s for s in "ab"), {"a": 1, "b": 2}):
        info = DeviceInfo("Lamp", states)
        assert info.state_ids == frozenset({"a", "b"}) and isinstance(info.state_ids, frozenset)


# ---- LookupFailed text ---------------------------------------------------------

@pytest.mark.parametrize("exc", [LookupFailed(""), LookupFailed(), LookupFailed("  ")])
def test_empty_lookup_failed_message_has_a_default_reason(exc):
    class Silent(FailingResolver):
        def get_device(self, device_id):
            raise exc

    problems = check_references(spec(), Silent())
    assert problems and "()" not in problems[0].message and "no reason given" in problems[0].message


# -- device capability -------------------------------------------------------------------------------------


def step_spec(step):
    return {"id": "t", "name": "T", "when": [{"variable": VAR, "changes": True}], "then": [step]}


def lamp_resolver():
    return FakeResolver(devices={10: DeviceInfo("Lamp", STATES)}, variables={20: "mode"})


@pytest.mark.parametrize("step, kind", [
    ({"device": DEV, "turn": "on"}, "turn"),
    ({"device": DEV, "brightness": 50}, "brightness"),
    ({"device": DEV, "heat_setpoint": 20}, "heat_setpoint"),
    ({"device": DEV, "cool_setpoint": 24}, "cool_setpoint"),
])
def test_every_device_step_asks_the_resolver_whether_the_device_can_do_it(step, kind):
    resolver = lamp_resolver()
    assert check_references(step_spec(step), resolver) == []
    assert resolver.step_checks == [(10, kind)]


def test_an_unsupported_step_is_reported_at_the_step_with_its_own_kind():
    resolver = lamp_resolver()
    resolver.unsupported.add((10, "heat_setpoint"))
    problems = check_references(step_spec({"device": DEV, "heat_setpoint": 20}), resolver)
    assert [(p.path, p.kind) for p in problems] == [("then[0]", UNSUPPORTED)]
    assert "Lamp" in problems[0].message and "no heat_setpoint" in problems[0].message


def test_a_failed_capability_lookup_is_lookup_failed_not_unsupported():
    resolver = lamp_resolver()
    resolver.check_device_step = lambda device_id, kind: (_ for _ in ()).throw(LookupFailed("busy"))
    problems = check_references(step_spec({"device": DEV, "brightness": 5}), resolver)
    assert [p.kind for p in problems] == [LOOKUP_FAILED]


def test_a_device_already_reported_missing_is_not_also_asked_about_its_capability():
    resolver = FakeResolver(variables={20: "mode"})
    problems = check_references(step_spec({"device": DEV, "brightness": 5}), resolver)
    assert [p.kind for p in problems] == [NOT_FOUND] and resolver.step_checks == []


def test_steps_that_are_not_device_steps_are_not_asked():
    resolver = lamp_resolver()
    check_references(step_spec({"log": "x"}), resolver)
    assert resolver.step_checks == []
