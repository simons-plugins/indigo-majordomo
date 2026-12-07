"""The Indigo-backed World and Resolver, against the fake `indigo`."""

from datetime import date, datetime, timezone

import pytest

from engine_world import CannotRead
from indigo_world import IndigoResolver, IndigoWorld
from reference_validation import DeviceInfo, LookupFailed, ReferenceNotFound

REF = {"id": 5, "name": "Lamp"}


@pytest.fixture
def world(indigo):
    indigo.add_device(5, "Lamp", onOffState=True, brightnessLevel=40)
    indigo.add_variable(9, "flag", "yes")
    return IndigoWorld(indigo)


@pytest.fixture
def resolver(indigo):
    indigo.add_device(5, "Lamp", onOffState=True)
    indigo.add_variable(9, "flag", "yes")
    indigo.actionGroups[3] = type("G", (), {"name": "Evening"})()
    return IndigoResolver(indigo)


# -- reads ---------------------------------------------------------------------------------------


def test_reads_return_values(world):
    assert world.read_device_state(5, "brightnessLevel") == 40
    assert world.read_device_state(5, "onOffState") is True
    assert world.read_variable(9) == "yes"


def test_missing_device_missing_state_and_failed_lookup_have_distinct_reasons(world, indigo):
    indigo.devices.broken.add(6)
    with pytest.raises(CannotRead) as gone:
        world.read_device_state(404, "onOffState")
    with pytest.raises(CannotRead) as nostate:
        world.read_device_state(5, "nope")
    with pytest.raises(CannotRead) as broke:
        world.read_device_state(6, "onOffState")
    reasons = [gone.value.reason, nostate.value.reason, broke.value.reason]
    assert "does not exist" in reasons[0]
    assert "has no state 'nope'" in reasons[1] and "Lamp" in reasons[1]
    assert "failed" in reasons[2] and "database unavailable" in reasons[2] and "does not exist" not in reasons[2]
    assert len(set(reasons)) == 3


def test_variable_missing_and_failed_differ(world, indigo):
    indigo.variables.broken.add(10)
    with pytest.raises(CannotRead) as gone:
        world.read_variable(404)
    with pytest.raises(CannotRead) as broke:
        world.read_variable(10)
    assert "does not exist" in gone.value.reason
    assert "failed" in broke.value.reason and "does not exist" not in broke.value.reason


def test_disabled_device_is_still_readable(world, indigo):
    indigo.devices[5].enabled = False
    indigo.devices[5].errorState = "comms"
    assert world.read_device_state(5, "onOffState") is True


def test_sun_times_are_naive_local_datetimes(world):
    rise, sets = world.sun_times(date(2026, 12, 7))
    assert rise == datetime(2026, 12, 7, 7, 0) and sets == datetime(2026, 12, 7, 16, 0)
    assert rise.tzinfo is None and sets.tzinfo is None


def test_sun_times_failure_is_cannot_read(world, indigo):
    indigo.server.sun_error = RuntimeError("no location set")
    with pytest.raises(CannotRead, match="no location set"):
        world.sun_times(date(2026, 12, 7))


def test_sun_times_aware_result_is_made_naive_and_a_non_time_is_refused(world, indigo):
    aware = datetime(2026, 12, 7, 7, 0, tzinfo=timezone.utc)
    indigo.server.calculateSunrise = lambda day: aware
    assert world.sun_times(date(2026, 12, 7))[0].tzinfo is None
    indigo.server.calculateSunrise = lambda day: None
    with pytest.raises(CannotRead):
        world.sun_times(date(2026, 12, 7))


# -- steps -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("step, call", [
    ({"device": REF, "turn": "on"}, ("device.turnOn", (5,), {})),
    ({"device": REF, "turn": "off"}, ("device.turnOff", (5,), {})),
    ({"device": REF, "turn": "toggle"}, ("device.toggle", (5,), {})),
    ({"device": REF, "brightness": 30}, ("dimmer.setBrightness", (5,), {"value": 30})),
    ({"device": REF, "heat_setpoint": 19.5}, ("thermostat.setHeatSetpoint", (5,), {"value": 19.5})),
    ({"device": REF, "cool_setpoint": 24}, ("thermostat.setCoolSetpoint", (5,), {"value": 24})),
    ({"variable": {"id": 9, "name": "flag"}, "set": "no"}, ("variable.updateValue", (9,), {"value": "no"})),
    ({"action_group": {"id": 3, "name": "Evening"}}, ("actionGroup.execute", (3,), {})),
])
def test_each_step_calls_exactly_the_expected_function(world, indigo, step, call):
    result = world.execute(step)
    assert indigo.calls == [call]
    assert isinstance(result, str) and result


@pytest.mark.parametrize("step, name", [
    ({"device": REF, "turn": "on"}, "device.turnOn"),
    ({"device": REF, "brightness": 30}, "dimmer.setBrightness"),
    ({"device": REF, "heat_setpoint": 19}, "thermostat.setHeatSetpoint"),
    ({"variable": {"id": 9, "name": "flag"}, "set": "no"}, "variable.updateValue"),
    ({"action_group": {"id": 3, "name": "Evening"}}, "actionGroup.execute"),
])
def test_failure_inside_indigo_propagates_naming_the_step(world, indigo, step, name):
    indigo.fail[name] = KeyError(5)
    with pytest.raises(RuntimeError) as err:
        world.execute(step)
    assert "failed" in str(err.value) and "KeyError" in str(err.value)
    assert any(key in str(err.value) for key in ("Lamp", "flag", "Evening"))


def test_plugin_action_dispatches_with_device_and_props(world, indigo):
    plugin = indigo.server.plugins["com.x.y"] = type(indigo.server.getPlugin("a"))(True, True)
    step = {"plugin_action": {"plugin_id": "com.x.y", "action_id": "go", "device": REF, "props": {"a": 1}}}
    result = world.execute(step)
    action_id, kwargs = plugin.actions[0]
    assert action_id == "go" and kwargs["deviceId"] == 5 and kwargs["waitUntilDone"] is False
    assert dict(kwargs["props"]) == {"a": 1}
    assert "dispatched" in result and "succeeded" in result


def test_plugin_action_without_device_or_props_sends_neither(world, indigo):
    plugin = indigo.server.plugins["com.x.y"] = type(indigo.server.getPlugin("a"))(True, True)
    world.execute({"plugin_action": {"plugin_id": "com.x.y", "action_id": "go"}})
    assert plugin.actions == [("go", {"waitUntilDone": False})]


def test_disabled_target_plugin_raises_and_nothing_is_sent(world, indigo):
    plugin = indigo.server.plugins["com.x.y"] = type(indigo.server.getPlugin("a"))(True, False)
    with pytest.raises(RuntimeError, match="not enabled"):
        world.execute({"plugin_action": {"plugin_id": "com.x.y", "action_id": "go"}})
    assert plugin.actions == []


def test_log_step_writes_one_line_and_touches_no_device(world, indigo):
    assert world.execute({"log": "hello"}) == "logged"
    assert indigo.server.logged == ["hello"] and indigo.calls == []


def test_notify_default_and_log_route_write_title_and_message(world, indigo):
    world.execute({"notify": {"title": "Coffee", "message": "Refill"}})
    world.execute({"notify": {"message": "plain", "via": "log"}})
    world.execute({"notify": {"message": "both", "via": ["log", "log"]}})
    assert indigo.server.logged == ["Coffee: Refill", "plain", "both"]
    assert indigo.calls == []


@pytest.mark.parametrize("via", ["domio", ["log", "domio"]])
def test_unknown_notify_route_raises_and_logs_nothing(world, indigo, via):
    with pytest.raises(RuntimeError, match="no such notify route"):
        world.execute({"notify": {"message": "x", "via": via}})
    assert indigo.server.logged == [] and indigo.calls == []


def test_delay_is_not_executed_here(world, indigo):
    with pytest.raises(ValueError):
        world.execute({"delay": "5s"})
    assert indigo.calls == []


# -- resolver --------------------------------------------------------------------------------------


def test_resolver_finds_things(resolver):
    assert resolver.get_device(5) == DeviceInfo("Lamp", frozenset({"onOffState"}))
    assert resolver.get_variable_name(9) == "flag"
    assert resolver.get_action_group_name(3) == "Evening"


def test_resolver_not_found_vs_lookup_failed(resolver, indigo):
    indigo.devices.broken.add(6)
    indigo.variables.broken.add(10)
    indigo.actionGroups.broken.add(4)
    with pytest.raises(ReferenceNotFound):
        resolver.get_device(404)
    with pytest.raises(LookupFailed, match="database unavailable"):
        resolver.get_device(6)
    with pytest.raises(ReferenceNotFound):
        resolver.get_variable_name(404)
    with pytest.raises(LookupFailed):
        resolver.get_variable_name(10)
    with pytest.raises(ReferenceNotFound):
        resolver.get_action_group_name(404)
    with pytest.raises(LookupFailed):
        resolver.get_action_group_name(4)


def test_resolver_failure_while_reading_a_found_device_is_a_failed_lookup_not_missing(resolver, indigo):
    class Bad:
        id, name = 7, "Bad"

        @property
        def states(self):
            raise RuntimeError("states unavailable")

    indigo.devices[7] = Bad()
    with pytest.raises(LookupFailed, match="states unavailable"):
        resolver.get_device(7)


def test_plugin_check_installed_enabled_missing_and_failed(resolver, indigo):
    plugin_class = type(indigo.server.getPlugin("a"))
    indigo.server.plugins["on"] = plugin_class(True, True)
    indigo.server.plugins["off"] = plugin_class(True, False)
    assert resolver.check_plugin_action("on", "anything") is None
    with pytest.raises(LookupFailed, match="not enabled"):
        resolver.check_plugin_action("off", "x")
    with pytest.raises(ReferenceNotFound):
        resolver.check_plugin_action("never-installed", "x")
    indigo.server.plugin_error = RuntimeError("ipc down")
    with pytest.raises(LookupFailed, match="ipc down"):
        resolver.check_plugin_action("on", "x")


def test_notify_route_only_log_exists(resolver):
    assert resolver.check_notify_route("log") is None
    with pytest.raises(ReferenceNotFound):
        resolver.check_notify_route("domio")
