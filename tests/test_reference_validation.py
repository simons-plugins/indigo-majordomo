"""Reference validation against a fake resolver."""

import pytest

from reference_validation import (DeviceInfo, LOOKUP_FAILED, LookupFailed, NAME_MISMATCH, NOT_FOUND, UNKNOWN_STATE,
                                  ReferenceNotFound, check_references)
from spec_validation import validate_spec

DEV = {"id": 10, "name": "Lamp"}
VAR = {"id": 20, "name": "mode"}
AG = {"id": 30, "name": "Group"}


class FakeResolver:
    def __init__(self, devices=None, variables=None, groups=None):
        self.devices = devices or {}
        self.variables = variables or {}
        self.groups = groups or {}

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


class FailingResolver:
    """Every lookup fails: nothing is known about anything."""

    def get_device(self, device_id):
        raise LookupFailed("server busy")

    get_variable_name = get_action_group_name = get_device


def spec():
    s = {
        "id": "a", "name": "A",
        "when": [{"device": DEV, "state": "onOffState", "becomes": True}, {"variable": VAR, "changes": True}],
        "if": [{"any": [{"not": {"device": DEV, "state": "brightnessLevel", "above": 3}}]}],
        "then": [{"device": DEV, "turn": "on"}, {"variable": VAR, "set": "x"}, {"action_group": AG},
                 {"plugin_action": {"plugin_id": "p", "action_id": "a", "device": DEV}}],
    }
    assert validate_spec(s) == []
    return s


def healthy():
    return FakeResolver({10: DeviceInfo("Lamp", frozenset({"onOffState", "brightnessLevel"}))}, {20: "mode"}, {30: "Group"})


def test_everything_resolves_gives_no_problems():
    assert check_references(spec(), healthy()) == []


def test_not_found_for_each_kind_with_paths():
    problems = check_references(spec(), FakeResolver())
    assert all(p.kind == NOT_FOUND for p in problems)
    assert sorted(p.path for p in problems) == sorted([
        "when[0].device", "when[1].variable", "if[0].any[0].not.device", "then[0].device", "then[1].variable",
        "then[2].action_group", "then[3].plugin_action.device"])


def test_name_mismatch_states_both_names():
    resolver = healthy()
    resolver.devices[10] = DeviceInfo("Kitchen lamp", frozenset({"onOffState", "brightnessLevel"}))
    problems = check_references(spec(), resolver)
    assert {p.kind for p in problems} == {NAME_MISMATCH}
    assert "Kitchen lamp" in problems[0].message and "Lamp" in problems[0].message


def test_name_mismatch_skipped_when_names_not_checked():
    resolver = healthy()
    resolver.variables[20] = "renamed"
    assert check_references(spec(), resolver, check_names=False) == []
    assert [p.kind for p in check_references(spec(), resolver)] == [NAME_MISMATCH, NAME_MISMATCH]


def test_missing_state_lists_available_states():
    resolver = healthy()
    resolver.devices[10] = DeviceInfo("Lamp", frozenset({"onOffState"}))
    problems = check_references(spec(), resolver)
    assert [(p.path, p.kind) for p in problems] == [("if[0].any[0].not.state", UNKNOWN_STATE)]
    assert "brightnessLevel" in problems[0].message and "onOffState" in problems[0].message


def test_not_found_and_lookup_failed_are_reported_differently():
    class Mixed(FakeResolver):
        def get_variable_name(self, variable_id):
            raise LookupFailed("boom")

    problems = check_references(spec(), Mixed(devices=healthy().devices, groups={30: "Group"}))
    kinds = {p.path: p.kind for p in problems}
    assert kinds["when[1].variable"] == LOOKUP_FAILED
    assert set(kinds.values()) == {LOOKUP_FAILED}
    gone = check_references(spec(), FakeResolver(devices=healthy().devices, groups={30: "Group"}))
    assert {p.kind for p in gone} == {NOT_FOUND}


def test_failed_lookups_are_never_swallowed_or_called_missing():
    problems = check_references(spec(), FailingResolver())
    assert problems, "a resolver that cannot answer must not yield an empty (valid) result"
    assert {p.kind for p in problems} == {LOOKUP_FAILED}
    for p in problems:
        assert "does not exist" not in p.message and "no device" not in p.message
        assert "could not check" in p.message and "server busy" in p.message
    assert len(problems) == 7


def test_unexpected_exception_is_not_swallowed():
    class Broken(FakeResolver):
        def get_device(self, device_id):
            raise RuntimeError("bug")

    with pytest.raises(RuntimeError):
        check_references(spec(), Broken())


def test_state_check_is_skipped_when_device_lookup_failed():
    class OnlyDevicesFail(FailingResolver):
        pass

    problems = check_references(spec(), OnlyDevicesFail())
    assert UNKNOWN_STATE not in {p.kind for p in problems}


def test_empty_state_list_message():
    resolver = healthy()
    resolver.devices[10] = DeviceInfo("Lamp", frozenset())
    assert any("(none)" in p.message for p in check_references(spec(), resolver))
