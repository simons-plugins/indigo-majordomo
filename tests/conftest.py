"""Fake `indigo`, installed before the plugin is imported.

One module-level fake is shared; the `indigo` fixture resets it for each test. Every command records
`(name, args, kwargs)` in `indigo.calls`; `indigo.fail["name"] = exc` makes that command raise.
"""

import copy
import logging
import os
import re
import sys
import types
from datetime import datetime

import pytest

PLUGIN_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "Majordomo.indigoPlugin", "Contents",
                          "Server Plugin")


BUNDLE_DIR = os.path.abspath(os.path.join(PLUGIN_DIR, "..", ".."))


class StopThread(Exception):
    pass


class PluginBase:
    StopThread = StopThread

    def __init__(self, plugin_id, plugin_display_name, plugin_version, plugin_prefs, **kwargs):
        self.pluginId = plugin_id
        self.pluginDisplayName = plugin_display_name
        self.pluginVersion = plugin_version
        self.pluginPrefs = plugin_prefs
        # Documented property (plugin-dev/reference/plugin-py/properties): the full path to the plugin bundle.
        self.pluginFolderPath = BUNDLE_DIR
        self.logger = logging.getLogger("Plugin")
        self.base_calls = []
        self.sleeps = []

    def deviceUpdated(self, origDev, newDev):
        self.base_calls.append("deviceUpdated")

    def deviceDeleted(self, dev):
        self.base_calls.append("deviceDeleted")

    def didDeviceCommPropertyChange(self, origDev, newDev):
        """Documented default: True when any property changed (so the device is stopped and started again)."""
        return dict(origDev.pluginProps) != dict(newDev.pluginProps)

    def variableUpdated(self, origVar, newVar):
        self.base_calls.append("variableUpdated")

    def sleep(self, seconds):
        self.sleeps.append(seconds)


class FakeDict:
    """Stands in for indigo.Dict, and is no more forgiving than the documented one.

    Documented (scripting/iom-concepts): values are bool, float, int, str, list or dict (never None); keys are
    ASCII with no spaces, start with a letter, and do not start with "xml"; `to_dict()` converts. It has no
    `pop`, `popitem`, `setdefault` or `copy`, so a call to one raises AttributeError, as it would live.
    """

    def __init__(self, initial=None):
        self._data = {}
        for key, value in (initial or {}).items():
            self[key] = value

    def __setitem__(self, key, value):
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z][\x21-\x7e]*", key) or key[:3].lower() == "xml":
            raise ValueError(f"indigo.Dict refuses the key {key!r}")
        self._check(value)
        self._data[key] = copy.deepcopy(value)  # containers are stored as copies

    def _check(self, value):
        if isinstance(value, (list, tuple)):
            for item in value:
                self._check(item)
        elif isinstance(value, dict):
            for key, item in value.items():
                FakeDict({key: item})
        elif not isinstance(value, (bool, int, float, str)):
            raise TypeError(f"indigo.Dict cannot hold {value!r}")

    def __getitem__(self, key):
        return copy.deepcopy(self._data[key])

    def __contains__(self, key):
        return key in self._data

    def __iter__(self):
        return iter(self._data)

    def __len__(self):
        return len(self._data)

    def keys(self):
        return self._data.keys()

    def items(self):
        return [(k, self[k]) for k in self._data]

    def get(self, key, default=None):
        return self[key] if key in self._data else default

    def to_dict(self):
        return copy.deepcopy(self._data)


class Collection(dict):
    """A dict of objects by id. `broken` ids raise `error` (not a KeyError) when looked up."""

    def __init__(self):
        super().__init__()
        self.folders = FolderCollection()
        self.broken = set()
        self.error = RuntimeError("database unavailable")
        self.subscribed = False
        self.hook = None  # called with the key before every lookup

    def __getitem__(self, key):
        if self.hook:
            self.hook(key)
        if key in self.broken:
            raise self.error
        return super().__getitem__(key)

    def subscribeToChanges(self):
        self.subscribed = True

    def iter(self, filter=""):
        """Documented: `indigo.devices.iter("self")` is the plugin's own devices."""
        return [d for d in list(self.values()) if filter != "self" or getattr(d, "pluginId", None)]


COMMANDS = {
    "device": {"turnOn", "turnOff", "toggle", "create", "delete"},
    "dimmer": {"setBrightness"},
    "thermostat": {"setHeatSetpoint", "setCoolSetpoint"},
    "variable": {"updateValue"},
    "actionGroup": {"execute"},
}


class Device:
    """Documented base properties used here: id, name, states, enabled, errorState, supportsOnState, and for the
    device policy pluginId, subType, pluginProps, sharedProps and globalProps (scripting/reference/devices/
    base-class.md; subType is in dictionary.md). A test sets them as plain attributes, or `props` (the plugin's own
    properties), `shared` and `global_props` (a dict of plugin id -> properties). `.broken` names an attribute whose
    read raises, as a server whose lookup is failing might."""

    pluginId = ""
    subType = ""

    def __init__(self, dev_id, name, states, supports_on_state=False):
        self.id, self.name, self.states = dev_id, name, states
        self.enabled, self.errorState, self.supportsOnState = True, "", supports_on_state
        self.props, self.shared, self.global_props, self.broken = {}, {}, {}, {}

    def _guarded(self, name, value):
        if name in self.broken:
            raise self.broken[name]
        return FakeDict(value)

    @property
    def pluginProps(self):
        return self._guarded("pluginProps", self.props)

    @property
    def sharedProps(self):
        return self._guarded("sharedProps", self.shared)

    @property
    def globalProps(self):
        return self._guarded("globalProps", {k: dict(v) for k, v in self.global_props.items()})


# The subclass pages (scripting/reference/device-subclasses/*.md) do not say that a dimmer is a relay, so these are
# separate classes. Relay, dimmer and speed control devices have an on state; a sensor only sometimes ("None if
# the sensor doesn't support ON/OFF"), so it is off by default; a thermostat has none.
class RelayDevice(Device):
    def __init__(self, dev_id, name, states, supports_on_state=True):
        super().__init__(dev_id, name, states, supports_on_state)


class DimmerDevice(Device):
    def __init__(self, dev_id, name, states, supports_on_state=True):
        super().__init__(dev_id, name, states, supports_on_state)


class SpeedControlDevice(Device):
    def __init__(self, dev_id, name, states, supports_on_state=True):
        super().__init__(dev_id, name, states, supports_on_state)


class SensorDevice(Device):
    pass


class ThermostatDevice(Device):
    pass


STATE_IDS = None


def declared_state_ids():
    """The state ids Devices.xml declares for the automation device, plus those a relay device inherits."""
    global STATE_IDS
    if STATE_IDS is None:
        import xml.etree.ElementTree as ET
        tree = ET.parse(os.path.join(PLUGIN_DIR, "Devices.xml"))
        STATE_IDS = {"onOffState"} | {s.get("id") for s in tree.getroot().iter("State")}
    return STATE_IDS


class ManagedDevice(RelayDevice):
    """A device the plugin created (`indigo.device.create`). Only documented methods exist, and state ids must be
    declared in Devices.xml (an undeclared id is an error in Indigo too). Every state write is recorded in
    `indigo.state_writes` as (device id, keys), so a test can say that an unchanged value was not written again."""

    def __init__(self, owner, dev_id, name, description, device_type, props, folder):
        super().__init__(dev_id, name, FakeDict({"onOffState": False}))
        self._owner = owner
        self.pluginId, self.deviceTypeId, self.description, self.folderId = (
            "com.simons-plugins.indigo-majordomo", device_type, description, folder)
        self._props = FakeDict(props)

    def replaceOnServer(self):
        self._commit_name(self.name)

    def _commit_name(self, name):
        """What the server does with a fetched copy's name. Documented (scripting/reference/devices/base-class.md,
        `replaceOnServer`): you get a local instance, change its writable properties (the page's example sets
        `dev.name`), and calling `replaceOnServer()` updates the server. NOT documented, inferred: that a name another
        device already has is refused (modelled as ValueError("NameNotUniqueError"), as for `device.create`), and that a
        failed call changes nothing on the server."""
        self._owner.replace_calls.append((self.id, name))
        failed = self._owner.fail.get("device.replaceOnServer")
        if failed is None and any(d is not self and d.name.lower() == name.lower()
                                  for d in self._owner.devices.values()):
            failed = ValueError("NameNotUniqueError")
        if failed is not None:
            raise failed
        self.name = name

    @property
    def pluginProps(self):
        return self._props

    @property
    def onState(self):
        return self.states["onOffState"]

    def updateStatesOnServer(self, changes):
        """Documented: a state update clears the device's error state unless told not to (clearErrorState)."""
        keys = []
        for change in changes:
            if set(change) - {"key", "value", "uiValue", "decimalPlaces", "triggerEvents", "clearErrorState"}:
                raise ValueError(f"updateStatesOnServer: unknown keys in {sorted(change)}")
            if change["key"] not in declared_state_ids():
                raise ValueError(f"the device has no state {change['key']!r}")
            self.states._data[change["key"]] = change["value"]
            keys.append(change["key"])
        if changes and all(c.get("clearErrorState", True) for c in changes):
            self.errorState = ""
        self._owner.state_writes.append((self.id, keys, changes))

    def updateStateOnServer(self, key, value, *args, **kwargs):
        self.updateStatesOnServer([dict(key=key, value=value, **kwargs)])

    def setErrorStateOnServer(self, message):
        self.errorState = message or ""
        self._owner.error_writes.append((self.id, message))

    def replacePluginPropsOnServer(self, props):
        self._props = FakeDict(dict(props))
        self._owner.prop_writes.append((self.id, dict(props)))

    def stateListOrDisplayStateIdChanged(self):
        self._owner.state_list_refreshes.append(self.id)


class FolderCollection(dict):
    """`indigo.devices.folders`, and nothing more than the folders page documents (scripting/reference/folders.md):
    `name in folders` and `id in folders`, and iterating gives folder objects with `id` and `name`. Indexing is by id
    only (the page does not document a lookup by name). It has no `getId`: the page's `indigo.device.folders.getId`
    example does not exist on a real server (`indigo.device` has no `folders`: checked live on Indigo 2026.1)."""

    def __contains__(self, key):
        return dict.__contains__(self, key) or any(f.name == key for f in self.values())

    def __iter__(self):
        return iter(list(self.values()))

    def __getitem__(self, key):
        return dict.__getitem__(self, key)

    def __getattr__(self, name):
        raise AttributeError(f"indigo.devices.folders has no {name!r} in the documented API")


class FakePlugin:
    def __init__(self, installed=True, enabled=True):
        self.installed, self.enabled = installed, enabled
        self.actions = []

    def isInstalled(self):
        return self.installed

    def isEnabled(self):
        return self.enabled

    def executeAction(self, action_id, **kwargs):
        self.actions.append((action_id, kwargs))


class Namespace:
    """`indigo.device`, `indigo.dimmer` ...: only the documented commands exist, and each one records its call."""

    def __init__(self, owner, prefix, names):
        self._owner, self._prefix, self._names = owner, prefix, names

    def __getattr__(self, name):
        if name.startswith("_") or name not in self._names:
            raise AttributeError(f"indigo.{self._prefix} has no command {name!r} in the documented API")
        full = f"{self._prefix}.{name}"

        def command(*args, **kwargs):
            self._owner.calls.append((full, args, kwargs))
            if full in self._owner.fail:
                raise self._owner.fail[full]

        return command


class DeviceView:
    """A fetched copy of a plugin-made device (`indigo.devices[id]`). Documented (base-class.md): you modify a local
    instance and `replaceOnServer()` sends it, so a `name` assigned here is invisible to every other reader until that
    call works. Everything else is passed straight through to the device, so state writes behave as before."""

    def __init__(self, dev):
        object.__setattr__(self, "_dev", dev)
        object.__setattr__(self, "name", dev.name)

    @property
    def __class__(self):
        return type(self._dev)

    def __getattr__(self, attr):
        return getattr(self._dev, attr)

    def __setattr__(self, attr, value):
        if attr == "name":
            object.__setattr__(self, "name", value)
        else:
            setattr(self._dev, attr, value)

    def replaceOnServer(self):
        self._dev._commit_name(self.name)


class DeviceCollection(Collection):
    """`indigo.devices`: iterating it gives the device objects, as the real one does. A lookup by id gives a fetched
    copy of a plugin-made device (see DeviceView)."""

    def __getitem__(self, key):
        dev = super().__getitem__(key)
        return DeviceView(dev) if isinstance(dev, ManagedDevice) else dev

    def __iter__(self):
        return iter(list(self.values()))


class DeviceNamespace(Namespace):
    """`indigo.device`: the on/off commands record their calls (`indigo.calls`); `create` and `delete`, which only the
    plugin's own device management uses, are recorded in `indigo.managed` instead, and `indigo.fail["device.create"]`
    makes `create` raise."""

    def create(self, **kwargs):
        owner = self._owner
        allowed = {"protocol", "address", "description", "deviceTypeId", "folder", "name", "pluginId", "props"}
        if set(kwargs) - allowed or not {"protocol", "deviceTypeId", "name"} <= set(kwargs):
            raise TypeError(f"indigo.device.create: bad arguments {sorted(kwargs)}")
        if kwargs["protocol"] != "plugin":
            raise ValueError("only plugin devices can be created here")
        owner.managed.append(("device.create", dict(kwargs)))
        if "device.create" in owner.fail:
            raise owner.fail["device.create"]
        if any(d.name == kwargs["name"] for d in owner.devices.values()):
            raise ValueError("NameNotUniqueError")
        if kwargs.get("folder") is not None and kwargs["folder"] not in owner.devices.folders:
            raise ValueError("folder does not exist")
        owner.next_id += 1
        dev = ManagedDevice(owner, owner.next_id, kwargs["name"], kwargs.get("description", ""),
                            kwargs["deviceTypeId"], kwargs.get("props", {}), kwargs.get("folder", 0))
        owner.devices[dev.id] = dev
        return dev

    def delete(self, dev_id):
        owner = self._owner
        owner.managed.append(("device.delete", dev_id))
        if "device.delete" in owner.fail:
            raise owner.fail["device.delete"]
        if dev_id not in owner.devices:
            raise KeyError(dev_id)
        del owner.devices[dev_id]


class FolderCommands:
    """`indigo.devices.folder`: create (a duplicate name raises ValueError("NameNotUniqueError"), as documented)."""

    def __init__(self, owner):
        self._owner = owner

    def create(self, name):
        owner = self._owner
        owner.managed.append(("folder.create", name))
        if "folder.create" in owner.fail:
            raise owner.fail["folder.create"]
        if name in owner.devices.folders:
            raise ValueError("NameNotUniqueError")
        owner.next_id += 1
        folder = types.SimpleNamespace(id=owner.next_id, name=name, remoteDisplay=True)
        owner.devices.folders[folder.id] = folder
        return folder


class FakeServer:
    def __init__(self, owner):
        self._owner = owner
        self.install_folder = "/nonexistent"
        self.logged = []
        self.plugins = {}
        self.sun_error = None

    def getInstallFolderPath(self):
        return self.install_folder

    def log(self, text, **kwargs):
        self.logged.append(text)

    def getPlugin(self, plugin_id):
        return self.plugins.setdefault(plugin_id, FakePlugin(installed=False, enabled=False))

    def calculateSunrise(self, day):
        if self.sun_error:
            raise self.sun_error
        return datetime(day.year, day.month, day.day, 7, 0)

    def calculateSunset(self, day):
        if self.sun_error:
            raise self.sun_error
        return datetime(day.year, day.month, day.day, 16, 0)


class FakeIndigo(types.ModuleType):
    PluginBase = PluginBase
    Dict = FakeDict
    kProtocol = types.SimpleNamespace(Plugin="plugin")
    # documented: indigo.kDeviceAction.TurnOn / TurnOff / Toggle / RequestStatus (device-methods, relay example)
    kDeviceAction = types.SimpleNamespace(TurnOn="TurnOn", TurnOff="TurnOff", Toggle="Toggle",
                                          RequestStatus="RequestStatus")
    Device, RelayDevice, DimmerDevice, ThermostatDevice = Device, RelayDevice, DimmerDevice, ThermostatDevice
    SensorDevice, SpeedControlDevice = SensorDevice, SpeedControlDevice

    def __init__(self):
        super().__init__("indigo")
        self.reset()

    def reset(self):
        self.calls = []
        self.fail = {}
        self.devices, self.variables, self.actionGroups = DeviceCollection(), Collection(), Collection()
        self.devices.folder = FolderCommands(self)
        self.managed, self.state_writes, self.error_writes, self.prop_writes = [], [], [], []
        self.state_list_refreshes = []
        self.replace_calls = []
        self.next_id = 900000
        self.server = FakeServer(self)
        for name, commands in COMMANDS.items():
            setattr(self, name, (DeviceNamespace if name == "device" else Namespace)(self, name, commands))

    def add_device(self, dev_id, name="Dev", kind="dimmer", **states):
        """`kind` is the device class: dimmer, relay, speedcontrol, sensor or thermostat."""
        cls = {"dimmer": DimmerDevice, "relay": RelayDevice, "speedcontrol": SpeedControlDevice,
               "sensor": SensorDevice, "thermostat": ThermostatDevice}[kind]
        self.devices[dev_id] = cls(dev_id, name, FakeDict(states))
        return self.devices[dev_id]

    def add_variable(self, var_id, name="var", value=""):
        self.variables[var_id] = types.SimpleNamespace(id=var_id, name=name, value=value)
        return self.variables[var_id]


indigo_stub = FakeIndigo()
sys.modules["indigo"] = indigo_stub
sys.path.insert(0, PLUGIN_DIR)


@pytest.fixture
def indigo():
    indigo_stub.reset()
    return indigo_stub
