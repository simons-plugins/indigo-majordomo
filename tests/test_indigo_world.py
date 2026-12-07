"""The Indigo-backed World and Resolver, against the fake `indigo`."""

import time
from datetime import date, datetime, timezone

import pytest

from engine_world import CannotRead
from indigo_world import IndigoResolver, IndigoWorld
from reference_validation import DeviceInfo, LookupFailed, ReferenceNotFound, Unsupported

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


def test_a_disabled_device_is_not_readable_and_the_reason_says_so(world, indigo):
    indigo.devices[5].enabled = False
    with pytest.raises(CannotRead, match="disabled"):
        world.read_device_state(5, "onOffState")


def test_a_device_with_an_error_state_is_not_readable_and_the_reason_says_so(world, indigo):
    indigo.devices[5].errorState = "no response"
    with pytest.raises(CannotRead, match="error state.*no response"):
        world.read_device_state(5, "onOffState")


def test_the_resolver_still_finds_a_disabled_device_because_it_exists(resolver, indigo):
    indigo.devices[5].enabled = False
    indigo.devices[5].errorState = "no response"
    assert resolver.get_device(5).name == "Lamp"


@pytest.mark.parametrize("attribute", ["name", "enabled", "errorState"])
def test_a_failure_reading_a_found_device_is_a_cannot_read_not_an_exception(world, indigo, attribute):
    class Broken:
        id, name, enabled, errorState = 7, "B", True, ""
        states = {"s": 1}

        def __getattribute__(self, key):
            if key == attribute:
                raise RuntimeError("attribute unavailable")
            return object.__getattribute__(self, key)

    indigo.devices[7] = Broken()
    with pytest.raises(CannotRead, match="attribute unavailable"):
        world.read_device_state(7, "s")


def test_a_failure_reading_a_found_variable_is_a_cannot_read(world, indigo):
    class Broken:
        @property
        def value(self):
            raise RuntimeError("value unavailable")

    indigo.variables[8] = Broken()
    with pytest.raises(CannotRead, match="value unavailable"):
        world.read_variable(8)


def test_sun_times_are_cached_per_date_successes_only_and_four_dates_are_kept(world, indigo):
    asked = []
    original = indigo.server.calculateSunrise
    indigo.server.calculateSunrise = lambda day: (asked.append(day), original(day))[1]
    world.sun_times(date(2026, 12, 7))
    world.sun_times(date(2026, 12, 7))
    assert asked == [date(2026, 12, 7)]
    for day in (8, 9, 10, 11):
        world.sun_times(date(2026, 12, day))
    asked.clear()
    world.sun_times(date(2026, 12, 7))  # the oldest was pushed out
    assert asked == [date(2026, 12, 7)]
    asked.clear()
    world.sun_times(date(2026, 12, 11))
    assert asked == []


def test_a_failed_sun_calculation_is_not_cached(world, indigo):
    indigo.server.sun_error = RuntimeError("no location set")
    with pytest.raises(CannotRead):
        world.sun_times(date(2026, 12, 7))
    indigo.server.sun_error = None
    assert world.sun_times(date(2026, 12, 7))[0] == datetime(2026, 12, 7, 7, 0)


def test_sun_times_are_naive_local_datetimes(world):
    rise, sets = world.sun_times(date(2026, 12, 7))
    assert rise == datetime(2026, 12, 7, 7, 0) and sets == datetime(2026, 12, 7, 16, 0)
    assert rise.tzinfo is None and sets.tzinfo is None


def test_sun_times_failure_is_cannot_read(world, indigo):
    indigo.server.sun_error = RuntimeError("no location set")
    with pytest.raises(CannotRead, match="no location set"):
        world.sun_times(date(2026, 12, 7))


def test_an_aware_sun_time_is_converted_to_the_right_local_wall_clock(world, indigo, monkeypatch):
    monkeypatch.setenv("TZ", "America/New_York")  # UTC-5 in December
    time.tzset()
    try:
        indigo.server.calculateSunrise = lambda day: datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
        rise = world.sun_times(date(2026, 12, 7))[0]
    finally:
        monkeypatch.undo()
        time.tzset()
    assert rise == datetime(2026, 12, 7, 7, 0) and rise.tzinfo is None


def test_a_sun_time_that_is_not_a_time_is_refused(world, indigo):
    indigo.server.calculateSunrise = lambda day: None
    with pytest.raises(CannotRead):
        world.sun_times(date(2026, 12, 7))


# -- steps -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("step, call", [
    ({"device": REF, "turn": "on"}, ("device.turnOn", (5,), {})),
    ({"device": REF, "turn": "off"}, ("device.turnOff", (5,), {})),
    ({"device": REF, "turn": "toggle"}, ("device.toggle", (5,), {})),
    ({"device": REF, "brightness": 30}, ("dimmer.setBrightness", (5,), {"value": 30})),
    ({"device": REF, "heat_setpoint": 19}, ("thermostat.setHeatSetpoint", (5,), {"value": 19})),
    ({"device": REF, "heat_setpoint": 20.0}, ("thermostat.setHeatSetpoint", (5,), {"value": 20})),
    ({"device": REF, "cool_setpoint": 24}, ("thermostat.setCoolSetpoint", (5,), {"value": 24})),
    ({"variable": {"id": 9, "name": "flag"}, "set": "no"}, ("variable.updateValue", (9,), {"value": "no"})),
    ({"action_group": {"id": 3, "name": "Evening"}}, ("actionGroup.execute", (3,), {})),
])
def test_each_step_calls_exactly_the_expected_function(world, indigo, step, call):
    result = world.execute(step)
    assert indigo.calls == [call]
    assert result.startswith("sent: ") and "accepted by Indigo; the effect is not checked" in result


@pytest.mark.parametrize("step, name, named", [
    ({"device": REF, "turn": "on"}, "device.turnOn", "turn on 'Lamp'"),
    ({"device": REF, "turn": "off"}, "device.turnOff", "turn off 'Lamp'"),
    ({"device": REF, "turn": "toggle"}, "device.toggle", "toggle 'Lamp'"),
    ({"device": REF, "brightness": 30}, "dimmer.setBrightness", "set brightness of 'Lamp' to 30"),
    ({"device": REF, "heat_setpoint": 19}, "thermostat.setHeatSetpoint", "set heat setpoint of 'Lamp' to 19"),
    ({"device": REF, "cool_setpoint": 24}, "thermostat.setCoolSetpoint", "set cool setpoint of 'Lamp' to 24"),
    ({"variable": {"id": 9, "name": "flag"}, "set": "no"}, "variable.updateValue", "set variable 'flag'"),
    ({"action_group": {"id": 3, "name": "Evening"}}, "actionGroup.execute", "run action group 'Evening'"),
])
def test_failure_inside_indigo_propagates_naming_its_own_step(world, indigo, step, name, named):
    indigo.fail[name] = KeyError(5)
    with pytest.raises(RuntimeError) as err:
        world.execute(step)
    assert str(err.value).startswith(f"{named} failed:") and "KeyError" in str(err.value)


def test_plugin_action_dispatches_with_device_and_props(world, indigo):
    plugin = indigo.server.plugins["com.x.y"] = type(indigo.server.getPlugin("a"))(True, True)
    step = {"plugin_action": {"plugin_id": "com.x.y", "action_id": "go", "device": REF, "props": {"a": 1}}}
    result = world.execute(step)
    action_id, kwargs = plugin.actions[0]
    assert action_id == "go" and kwargs["deviceId"] == 5 and kwargs["waitUntilDone"] is False
    assert isinstance(kwargs["props"], indigo.Dict) and kwargs["props"].to_dict() == {"a": 1}
    assert result.startswith("dispatched: ") and "or whether the action id exists" in result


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


def test_plugin_check_installed_enabled_and_missing(resolver, indigo):
    plugin_class = type(indigo.server.getPlugin("a"))
    indigo.server.plugins["on"] = plugin_class(True, True)
    indigo.server.plugins["off"] = plugin_class(True, False)
    assert resolver.check_plugin_action("on", "anything") is None
    with pytest.raises(LookupFailed, match="not enabled"):
        resolver.check_plugin_action("off", "x")
    with pytest.raises(ReferenceNotFound):
        resolver.check_plugin_action("never-installed", "x")


def test_notify_route_only_log_exists(resolver):
    assert resolver.check_notify_route("log") is None
    with pytest.raises(ReferenceNotFound):
        resolver.check_notify_route("domio")


def test_nested_props_reach_execute_action_as_an_indigo_dict(world, indigo):
    plugin = indigo.server.plugins["com.x.y"] = type(indigo.server.getPlugin("a"))(True, True)
    props = {"a": [1, {"b": "c"}], "d": {"e": True}}
    world.execute({"plugin_action": {"plugin_id": "com.x.y", "action_id": "go", "props": props}})
    sent = plugin.actions[0][1]["props"]
    assert isinstance(sent, indigo.Dict) and sent.to_dict() == props


# -- the capability check ------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind, step_kind, ok", [
    ("dimmer", "brightness", True), ("relay", "brightness", False), ("thermostat", "brightness", False),
    ("thermostat", "heat_setpoint", True), ("thermostat", "cool_setpoint", True),
    ("dimmer", "heat_setpoint", False), ("relay", "cool_setpoint", False),
    ("dimmer", "turn", True), ("relay", "turn", True), ("speedcontrol", "turn", True), ("sensor", "turn", False),
    ("thermostat", "turn", False), ("speedcontrol", "brightness", False), ("sensor", "brightness", False),
])
def test_device_step_capability_by_device_class(resolver, indigo, kind, step_kind, ok):
    indigo.add_device(50, "Thing", kind=kind)
    if ok:
        assert resolver.check_device_step(50, step_kind) is None
    else:
        with pytest.raises(Unsupported):
            resolver.check_device_step(50, step_kind)


def test_capability_check_missing_device_vs_failed_lookup(resolver, indigo):
    indigo.devices.broken.add(51)
    with pytest.raises(ReferenceNotFound):
        resolver.check_device_step(404, "turn")
    with pytest.raises(LookupFailed, match="database unavailable"):
        resolver.check_device_step(51, "turn")


def test_capability_check_reading_a_property_that_fails_is_a_failed_lookup_not_unsupported(resolver, indigo):
    class Odd(indigo.Device):
        @property
        def supportsOnState(self):
            raise RuntimeError("property unavailable")

        @supportsOnState.setter
        def supportsOnState(self, value):
            pass

    indigo.devices[52] = Odd(52, "Odd", indigo.Dict(), False)
    with pytest.raises(LookupFailed, match="property unavailable"):
        resolver.check_device_step(52, "turn")


# -- the fake is no more forgiving than the documented API -------------------------------------------------------


def test_the_fake_has_only_documented_command_names(indigo):
    with pytest.raises(AttributeError):
        indigo.device.turnon(5)
    with pytest.raises(AttributeError):
        indigo.dimmer.setbrightness(5, value=1)
    with pytest.raises(AttributeError):
        indigo.thermostat.setHeatSetPoint(5, value=1)


@pytest.mark.parametrize("bad_key", ["has space", "1abc", "_x", "xmlThing", "XMLthing", "caf\u00e9", "", 5])
def test_the_fake_dict_refuses_keys_indigo_would(indigo, bad_key):
    with pytest.raises((ValueError, TypeError)):
        indigo.Dict()[bad_key] = 1


@pytest.mark.parametrize("bad_value", [None, object(), {1, 2}, [None], {"a": None}, b"x"])
def test_the_fake_dict_refuses_values_indigo_would(indigo, bad_value):
    with pytest.raises(TypeError):
        indigo.Dict()["a"] = bad_value


@pytest.mark.parametrize("method", ["pop", "popitem", "setdefault", "copy"])
def test_the_fake_dict_has_no_methods_indigo_lacks(indigo, method):
    assert not hasattr(indigo.Dict(), method)


def test_a_whole_float_setpoint_reaches_indigo_as_an_int(world, indigo):
    world.execute({"device": REF, "heat_setpoint": 20.0})
    world.execute({"device": REF, "cool_setpoint": 24.0})
    assert [type(call[2]["value"]) for call in indigo.calls] == [int, int]
    assert [call[2]["value"] for call in indigo.calls] == [20, 24]


def test_the_fake_device_classes_follow_the_documented_subclass_pages(indigo):
    # scripting/reference/device-subclasses/*.md describe the dimmer, relay, speed control, sensor and thermostat
    # classes separately; none says a dimmer is a relay, so the fake does not make it one.
    assert not issubclass(indigo.DimmerDevice, indigo.RelayDevice)
    assert not issubclass(indigo.RelayDevice, indigo.DimmerDevice)
    for name in ("RelayDevice", "DimmerDevice", "SensorDevice", "SpeedControlDevice", "ThermostatDevice"):
        assert issubclass(getattr(indigo, name), indigo.Device)
