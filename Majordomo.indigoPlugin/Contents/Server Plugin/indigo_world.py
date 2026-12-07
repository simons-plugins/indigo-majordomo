"""The engine's `World` and the reference `Resolver`, both implemented against Indigo.

`indigo` is passed to the constructors, never imported here, so the tests hand in a fake.

Two ways a lookup can end are kept apart everywhere (CONTRIBUTING.md, "Failing honestly"): Indigo collections
raise `KeyError` for "no such object", and may raise anything else when the lookup itself failed. The `World`
reports both as `CannotRead` with different reasons; the `Resolver` reports them as `ReferenceNotFound` and
`LookupFailed`.

Every step that changes something goes through `IndigoWorld._apply`, so a safety policy (milestone M3) has one
place to go. There is no policy here.
"""

from datetime import date, datetime
from typing import Any, Tuple

from engine_world import CannotRead
from reference_validation import DeviceInfo, LookupFailed, ReferenceNotFound

LOG_ROUTE = "log"


class _Missing(Exception):
    """The collection said there is no such object (a KeyError)."""


class _Broke(Exception):
    """The lookup itself failed (anything but a KeyError)."""


def _what(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def _fetch(collection, key: int, kind: str):
    try:
        return collection[key]
    except KeyError:
        raise _Missing(f"{kind} {key} does not exist") from None
    except Exception as exc:
        raise _Broke(f"lookup of {kind} {key} failed ({_what(exc)})") from exc


def _naive_local(moment: Any, what: str) -> datetime:
    if not isinstance(moment, datetime):
        raise CannotRead(f"{what} returned {moment!r}, not a time")
    if moment.tzinfo is not None:
        moment = moment.astimezone().replace(tzinfo=None)
    return moment


class IndigoWorld:
    """`engine_world.World` against Indigo."""

    def __init__(self, indigo):
        self._indigo = indigo

    # -- reads -----------------------------------------------------------

    def _read(self, collection, key: int, kind: str):
        try:
            return _fetch(collection, key, kind)
        except (_Missing, _Broke) as exc:
            raise CannotRead(str(exc)) from None

    def read_device_state(self, device_id: int, state: str) -> Any:
        dev = self._read(self._indigo.devices, device_id, "device")
        try:
            name = dev.name
            present = state in dev.states
            value = dev.states[state] if present else None
        except Exception as exc:
            raise CannotRead(f"reading state {state!r} of device {device_id} failed ({_what(exc)})") from exc
        if not present:
            raise CannotRead(f"device {device_id} ({name}) has no state {state!r}")
        return value

    def read_variable(self, variable_id: int) -> str:
        var = self._read(self._indigo.variables, variable_id, "variable")
        try:
            return var.value
        except Exception as exc:
            raise CannotRead(f"reading variable {variable_id} failed ({_what(exc)})") from exc

    def sun_times(self, day: date) -> Tuple[datetime, datetime]:
        server = self._indigo.server
        try:
            rise, sets = server.calculateSunrise(day), server.calculateSunset(day)
        except Exception as exc:
            raise CannotRead(f"Indigo's sunrise/sunset calculation failed ({_what(exc)})") from exc
        return _naive_local(rise, "calculateSunrise"), _naive_local(sets, "calculateSunset")

    # -- steps -----------------------------------------------------------

    def execute(self, step: dict) -> str:
        """Run one `then` step (never `delay`, which the engine handles). Raises on failure."""
        ind = self._indigo
        if "log" in step:
            ind.server.log(step["log"])
            return "logged"
        if "notify" in step:
            return self._notify(step["notify"])
        if "device" in step and "turn" in step:
            return self._turn(step)
        if "device" in step and "brightness" in step:
            dev = step["device"]
            level = step["brightness"]
            return self._apply(step, f"set brightness of {dev['name']!r} to {level}",
                               lambda: ind.dimmer.setBrightness(dev["id"], value=level))
        for key, call_name in (("heat_setpoint", "setHeatSetpoint"), ("cool_setpoint", "setCoolSetpoint")):
            if "device" in step and key in step:
                dev, target = step["device"], step[key]
                kind = "heat" if key == "heat_setpoint" else "cool"
                return self._apply(step, f"set {kind} setpoint of {dev['name']!r} to {target}",
                                   lambda: getattr(ind.thermostat, call_name)(dev["id"], value=target))
        if "variable" in step and "set" in step:
            var, text = step["variable"], step["set"]
            return self._apply(step, f"set variable {var['name']!r}",
                               lambda: ind.variable.updateValue(var["id"], value=text))
        if "action_group" in step:
            group = step["action_group"]
            return self._apply(step, f"run action group {group['name']!r}",
                               lambda: ind.actionGroup.execute(group["id"]))
        if "plugin_action" in step:
            return self._plugin_action(step)
        raise ValueError(f"cannot execute a step of this kind: {sorted(step)}")

    def _apply(self, step: dict, label: str, call) -> str:
        """The one place that changes anything in Indigo. A future safety policy checks `step` here.

        A failure inside Indigo is re-raised with the step named.
        """
        try:
            call()
        except Exception as exc:
            raise RuntimeError(f"{label} failed: {_what(exc)}") from exc
        return label

    def _turn(self, step: dict) -> str:
        dev, how = step["device"], step["turn"]
        func = {"on": self._indigo.device.turnOn, "off": self._indigo.device.turnOff,
                "toggle": self._indigo.device.toggle}[how]
        return self._apply(step, f"{how} {dev['name']!r}" if how == "toggle" else f"turn {how} {dev['name']!r}",
                           lambda: func(dev["id"]))

    def _plugin_action(self, step: dict) -> str:
        action = step["plugin_action"]
        plugin_id, action_id = action["plugin_id"], action["action_id"]
        label = f"dispatch action {action_id!r} of plugin {plugin_id!r}"

        def call():
            plugin = self._indigo.server.getPlugin(plugin_id)
            if not plugin.isEnabled():
                raise RuntimeError(f"plugin {plugin_id} is not enabled")
            kwargs = {"waitUntilDone": False}  # Indigo's default is to block until the other plugin finishes
            if "device" in action:
                kwargs["deviceId"] = action["device"]["id"]
            if "props" in action:
                props = self._indigo.Dict()
                for key, value in action["props"].items():
                    props[key] = value
                kwargs["props"] = props
            plugin.executeAction(action_id, **kwargs)

        self._apply(step, label, call)
        return f"{label}: dispatched (Indigo does not report whether the other plugin succeeded)"

    def _notify(self, notify: dict) -> str:
        via = notify.get("via", LOG_ROUTE)
        routes = via if isinstance(via, list) else [via]
        for route in routes:
            if route != LOG_ROUTE:
                raise RuntimeError(f"no such notify route {route!r}; only {LOG_ROUTE!r} exists in this version")
        title = notify.get("title")
        text = f"{title}: {notify['message']}" if title else notify["message"]
        self._indigo.server.log(text)
        return f"notified via {LOG_ROUTE}"


class IndigoResolver:
    """`reference_validation.Resolver` against Indigo."""

    def __init__(self, indigo):
        self._indigo = indigo

    def _get(self, collection, key: int, kind: str, build):
        try:
            obj = _fetch(collection, key, kind)
        except _Missing as exc:
            raise ReferenceNotFound(str(exc)) from None
        except _Broke as exc:
            raise LookupFailed(str(exc)) from None
        try:
            return build(obj)
        except Exception as exc:
            raise LookupFailed(f"reading {kind} {key} failed ({_what(exc)})") from exc

    def get_device(self, device_id: int) -> DeviceInfo:
        return self._get(self._indigo.devices, device_id, "device",
                         lambda dev: DeviceInfo(dev.name, frozenset(dev.states.to_dict())))

    def get_variable_name(self, variable_id: int) -> str:
        return self._get(self._indigo.variables, variable_id, "variable", lambda var: var.name)

    def get_action_group_name(self, action_group_id: int) -> str:
        return self._get(self._indigo.actionGroups, action_group_id, "action group", lambda group: group.name)

    def check_plugin_action(self, plugin_id: str, action_id: str) -> None:
        """Checks the plugin only: the docs give no way to list another plugin's action ids.

        A plugin that is installed but not enabled is `LookupFailed`, not "not found": its actions cannot be
        checked, and it may simply not have started yet.
        """
        try:
            plugin = self._indigo.server.getPlugin(plugin_id)
            installed, enabled = plugin.isInstalled(), plugin.isEnabled()
        except Exception as exc:
            raise LookupFailed(f"asking Indigo about plugin {plugin_id} failed ({_what(exc)})") from exc
        if not installed:
            raise ReferenceNotFound(f"plugin {plugin_id} is not installed")
        if not enabled:
            raise LookupFailed(f"plugin {plugin_id} is installed but not enabled, so its actions cannot be checked")

    def check_notify_route(self, route: str) -> None:
        if route != LOG_ROUTE:
            raise ReferenceNotFound(f"no notify route {route!r}; only {LOG_ROUTE!r} exists in this version")
