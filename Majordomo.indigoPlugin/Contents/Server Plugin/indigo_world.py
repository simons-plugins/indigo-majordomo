"""The engine's `World` and the reference `Resolver`, both implemented against Indigo.

`indigo` is passed to the constructors, never imported here, so the tests hand in a fake.

Two ways a lookup can end are kept apart everywhere (CONTRIBUTING.md, "Failing honestly"): Indigo collections
raise `KeyError` for "no such object", and may raise anything else when the lookup itself failed. The `World`
reports both as `CannotRead` with different reasons; the `Resolver` reports them as `ReferenceNotFound` and
`LookupFailed`.

Every step that changes something goes through `IndigoWorld._apply`, so a safety policy (milestone M3) has one
place to go. There is no policy here.
"""

import os
import threading
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime
from typing import Any, Callable, Optional, Tuple

from device_policy import DeviceFacts, is_set
from engine_world import CannotRead, device_unreadable
from reference_validation import DeviceInfo, LookupFailed, ReferenceNotFound, Unsupported

LOG_ROUTE = "log"
SUN_CACHE_DAYS = 4
SENT = "(accepted by Indigo; the effect is not checked)"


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


OWN_PLUGIN_ID = "com.simons-plugins.indigo-majordomo"


def _automation_of(dev) -> str:
    """The automation id when `dev` is one of this plugin's automation devices, else empty."""
    if getattr(dev, "pluginId", "") == OWN_PLUGIN_ID and getattr(dev, "deviceTypeId", "") == "automation":
        return str(dev.pluginProps.get("automationId", ""))
    return ""


def _naive_local(moment: Any, what: str) -> datetime:
    if not isinstance(moment, datetime):
        raise CannotRead(f"{what} returned {moment!r}, not a time")
    if moment.tzinfo is not None:
        moment = moment.astimezone().replace(tzinfo=None)
    return moment


MAX_ACTIONS_BYTES = 256 * 1024  # an Actions.xml larger than this is not read
MAX_NAME = 60  # characters of a display name shown to people
MAX_CACHED = 256  # (plugin id, action id) pairs kept
FOUND_TTL = 600.0  # seconds a name that was found is trusted
FAILURE_TTL = 30.0  # seconds a lookup that found nothing is trusted, so a plugin that starts later shows soon


# The wording puts an action name inside double quotes and the plugin name inside round brackets, so an action name
# may hold no double quote (its own round brackets are harmless) and a plugin name no double quote or round bracket.
_ACTION_SAFE = str.maketrans({'"': "'"})
_PLUGIN_SAFE = str.maketrans({'"': "'", "(": "[", ")": "]"})


def _clean_name(value: Any, plugin: bool = False) -> str:
    """Display text from another plugin: one line, no control characters, `"` shown as `'` (and, in a plugin's name,
    round brackets as square ones), at most MAX_NAME characters (a name that is cut ends in `...`). Markup is left as it is (the page
    shows every text as text)."""
    if not isinstance(value, str):
        return ""
    text = " ".join("".join(ch if ch.isprintable() or ch.isspace() else " " for ch in value).split())
    text = text.translate(_PLUGIN_SAFE if plugin else _ACTION_SAFE)
    return text if len(text) <= MAX_NAME else text[:MAX_NAME - 3].rstrip() + "..."


def _read_capped(path: str) -> bytes:
    """The file's bytes, or OSError / ValueError when it is not a readable file within MAX_ACTIONS_BYTES."""
    with open(path, "rb") as handle:
        data = handle.read(MAX_ACTIONS_BYTES + 1)
    if len(data) > MAX_ACTIONS_BYTES:
        raise ValueError("file is too large")
    return data


class PluginActionNames:
    """`describe`'s lookup: `(plugin id, action id) -> (the plugin's display name, the action's name)`, either empty.

    Display text only, so it never raises: anything that goes wrong (the plugin is not installed, Indigo cannot say,
    Actions.xml is missing, unreadable, too big, malformed or does not list the action, or the name is empty) gives
    the empty name. Indigo has no call for another plugin's action names, so they are read from
    `<pluginFolderPath>/Contents/Server Plugin/Actions.xml`, only when that resolves inside the plugin's folder.

    Only the root's own `<Action>` children are looked at, and when two share an id the first wins.

    Answers are cached per pair, a found name for FOUND_TTL seconds and an empty one for FAILURE_TTL, and at most
    MAX_CACHED pairs are kept (the oldest goes first); a lock guards the cache, not the lookup. Whatever goes wrong,
    even something unexpected, gives empty names; an unexpected one is logged once per pair at debug level (the
    expected ones, a plugin that is not installed, a file that is not there, an action not listed, are silent).
    `read_file` and `clock` are for the tests.
    """

    def __init__(self, indigo, read_file: Optional[Callable] = None, clock: Callable = time.monotonic, logger=None):
        self._indigo = indigo
        self._log = logger
        self._lock = threading.Lock()
        self._reported: set = set()  # pairs already logged
        self._read = read_file or _read_capped
        self._clock = clock
        self._cache: dict = {}  # (plugin id, action id) -> (expires, (plugin name, action name))

    def __call__(self, plugin_id: str, action_id: str) -> tuple:
        key = (plugin_id, action_id)
        try:
            now = self._clock()
            with self._lock:
                hit = self._cache.get(key)
            if hit is not None and now < hit[0]:
                return hit[1]
            try:
                names = self._look(plugin_id, action_id)
            except Exception as exc:  # display text only: nothing may escape
                names = "", ""
                self._unexpected(key, exc)
            with self._lock:
                self._cache.pop(key, None)
                self._cache[key] = (now + (FOUND_TTL if all(names) else FAILURE_TTL), names)
                while len(self._cache) > MAX_CACHED:
                    del self._cache[next(iter(self._cache))]
            return names
        except Exception as exc:  # the clock or the cache itself failed
            self._unexpected(key, exc)
            return "", ""

    def _unexpected(self, key: tuple, exc: BaseException) -> None:
        """Say once per pair, at debug level, that the lookup failed in a way nobody expected."""
        try:
            if self._log is not None and key not in self._reported:
                if len(self._reported) < 4 * MAX_CACHED:
                    self._reported.add(key)
                self._log.debug(f"no display names for action {key[1]!r} of plugin {key[0]!r}: {_what(exc)}")
        except Exception:  # a logger that fails must not break the lookup either
            return

    def _look(self, plugin_id: str, action_id: str) -> tuple:
        try:
            plugin = self._indigo.server.getPlugin(plugin_id)
            if not plugin.isInstalled():
                return "", ""
        except Exception:  # whatever Indigo does, this is only a label
            return "", ""
        try:
            plugin_name = _clean_name(plugin.pluginDisplayName, plugin=True)
        except Exception:
            plugin_name = ""
        try:
            folder = plugin.pluginFolderPath
        except Exception:
            folder = ""
        return plugin_name, self._action_name(plugin_id, folder, action_id)

    def _action_name(self, plugin_id: str, folder: Any, action_id: str) -> str:
        if not isinstance(folder, str) or not folder:
            return ""
        try:
            root = os.path.realpath(folder)
            path = os.path.realpath(os.path.join(root, "Contents", "Server Plugin", "Actions.xml"))
            if os.path.commonpath([root, path]) != root:
                return ""  # a link out of the plugin's folder is not followed
            data = self._read(path)
            if b"<!DOCTYPE" in data or b"<!ENTITY" in data or b"\x00" in data:
                return ""  # no declarations; a NUL means a wide encoding, which would hide one from this check
            tree = ET.fromstring(data)
        except (OSError, ValueError, ET.ParseError):  # unreadable, too big, or not XML: expected, silent
            return ""
        except Exception as exc:  # e.g. LookupError for an unknown encoding in the XML declaration
            self._unexpected((plugin_id, action_id), exc)
            return ""
        for action in tree.findall("Action"):
            if action.get("id") == action_id:
                return _clean_name(action.findtext("Name"))
        return ""


class IndigoReader:
    """The reading half of `engine_world.World` against Indigo: it has no way to change anything.

    `IndigoWorld` adds the steps. The explain action uses a reader of its own (a new one per call, because of the
    sun cache), so what it can reach is what this class holds and nothing that commands a device.
    """

    def __init__(self, indigo):
        self._indigo = indigo
        self._sun: dict = {}  # date -> (sunrise, sunset); successes only, the newest SUN_CACHE_DAYS days

    # -- reads -----------------------------------------------------------

    def _read(self, collection, key: int, kind: str):
        try:
            return _fetch(collection, key, kind)
        except (_Missing, _Broke) as exc:
            raise CannotRead(str(exc)) from None

    def read_device_state(self, device_id: int, state: str) -> Any:
        dev = self._read(self._indigo.devices, device_id, "device")
        try:
            name, enabled, error = dev.name, dev.enabled, dev.errorState
            present = state in dev.states
            value = dev.states[state] if present else None
        except Exception as exc:
            raise CannotRead(f"reading state {state!r} of device {device_id} failed ({_what(exc)})") from exc
        why = device_unreadable(device_id, name, enabled, error)
        if why:
            raise CannotRead(why)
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
        if day in self._sun:
            return self._sun[day]
        server = self._indigo.server
        try:
            rise, sets = server.calculateSunrise(day), server.calculateSunset(day)
        except Exception as exc:
            raise CannotRead(f"Indigo's sunrise/sunset calculation failed ({_what(exc)})") from exc
        times = _naive_local(rise, "calculateSunrise"), _naive_local(sets, "calculateSunset")
        self._sun[day] = times
        while len(self._sun) > SUN_CACHE_DAYS:
            del self._sun[next(iter(self._sun))]
        return times


class IndigoWorld(IndigoReader):
    """`engine_world.World` against Indigo: the reads of `IndigoReader`, and the steps."""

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
                target = int(target)  # validation allows whole numbers only; Indigo documents an integer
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
        return f"sent: {label} {SENT}"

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
        return (f"dispatched: {label} (Indigo does not report whether the other plugin acted, "
                "or whether the action id exists)")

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
                         lambda dev: DeviceInfo(dev.name, frozenset(dev.states.to_dict()), _automation_of(dev)))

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

    def check_device_step(self, device_id: int, step_kind: str) -> None:
        """Dimmer for brightness, thermostat for setpoints, a device with an on state for on/off/toggle."""
        ind = self._indigo

        def check(dev):
            if step_kind == "brightness":
                if not isinstance(dev, ind.DimmerDevice):
                    raise Unsupported("a brightness step needs a dimmer device")
            elif step_kind in ("heat_setpoint", "cool_setpoint"):
                if not isinstance(dev, ind.ThermostatDevice):
                    raise Unsupported(f"a {step_kind.replace('_', ' ')} step needs a thermostat device")
            elif step_kind == "turn":
                if not dev.supportsOnState:
                    raise Unsupported("on, off and toggle need a device that has an on state")
            else:
                raise ValueError(f"unknown device step kind {step_kind!r}")

        try:
            dev = _fetch(ind.devices, device_id, "device")
        except _Missing as exc:
            raise ReferenceNotFound(str(exc)) from None
        except _Broke as exc:
            raise LookupFailed(str(exc)) from None
        try:
            check(dev)
        except Unsupported:
            raise
        except Exception as exc:
            raise LookupFailed(f"reading device {device_id} failed ({_what(exc)})") from exc

    def check_notify_route(self, route: str) -> None:
        if route != LOG_ROUTE:
            raise ReferenceNotFound(f"no notify route {route!r}; only {LOG_ROUTE!r} exists in this version")


class IndigoPolicyReader:
    """What the device policy needs to know about a device (`device_policy.DeviceFacts`). It has no way to change
    anything. `device_facts` raises `ReferenceNotFound` for "no such device" and `LookupFailed` for anything else, and
    a property that cannot be read is a failure, never "not set"."""

    MUST_CONFIRM = "MCPMustConfirm"
    LOCK = "IsLockSubType"

    def __init__(self, indigo):
        self._indigo = indigo

    def device_facts(self, device_id: int) -> DeviceFacts:
        try:
            dev = _fetch(self._indigo.devices, device_id, "device")
        except _Missing as exc:
            raise ReferenceNotFound(str(exc)) from None
        except _Broke as exc:
            raise LookupFailed(str(exc)) from None
        try:
            spaces = self._property_spaces(dev)
            return DeviceFacts(device_id, str(dev.name), str(dev.pluginId or ""),
                               str(getattr(dev, "subType", "") or ""),
                               any(is_set(space.get(self.MUST_CONFIRM)) for space in spaces),
                               any(is_set(space.get(self.LOCK)) for space in spaces))
        except Exception as exc:
            raise LookupFailed(f"reading device {device_id} failed ({_what(exc)})") from exc

    @staticmethod
    def _property_spaces(dev) -> list:
        """Every documented place a device property can live: the plugin's own, the shared ones, and each plugin's
        entry in globalProps. The docs say `MCPMustConfirm` is a plugin property set in the Web Server's advanced
        configuration but not in which of these, so all are read: the safe mistake is to find it twice."""
        spaces = [dev.pluginProps, dev.sharedProps]
        glob = dev.globalProps
        for key in glob:
            inner = glob[key]
            if hasattr(inner, "get"):
                spaces.append(inner)
        return spaces
