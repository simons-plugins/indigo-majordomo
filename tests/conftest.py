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


COMMANDS = {
    "device": {"turnOn", "turnOff", "toggle"},
    "dimmer": {"setBrightness"},
    "thermostat": {"setHeatSetpoint", "setCoolSetpoint"},
    "variable": {"updateValue"},
    "actionGroup": {"execute"},
}


class Device:
    """Documented base properties used here: id, name, states, enabled, errorState, supportsOnState."""

    def __init__(self, dev_id, name, states, supports_on_state=False):
        self.id, self.name, self.states = dev_id, name, states
        self.enabled, self.errorState, self.supportsOnState = True, "", supports_on_state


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
    Device, RelayDevice, DimmerDevice, ThermostatDevice = Device, RelayDevice, DimmerDevice, ThermostatDevice
    SensorDevice, SpeedControlDevice = SensorDevice, SpeedControlDevice

    def __init__(self):
        super().__init__("indigo")
        self.reset()

    def reset(self):
        self.calls = []
        self.fail = {}
        self.devices, self.variables, self.actionGroups = Collection(), Collection(), Collection()
        self.server = FakeServer(self)
        for name, commands in COMMANDS.items():
            setattr(self, name, Namespace(self, name, commands))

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
