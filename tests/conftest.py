"""Fake `indigo`, installed before the plugin is imported.

One module-level fake is shared; the `indigo` fixture resets it for each test. Every command records
`(name, args, kwargs)` in `indigo.calls`; `indigo.fail["name"] = exc` makes that command raise.
"""

import logging
import os
import sys
import types
from datetime import datetime

import pytest

PLUGIN_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "Majordomo.indigoPlugin", "Contents",
                          "Server Plugin")


class StopThread(Exception):
    pass


class PluginBase:
    StopThread = StopThread

    def __init__(self, plugin_id, plugin_display_name, plugin_version, plugin_prefs, **kwargs):
        self.pluginId = plugin_id
        self.pluginDisplayName = plugin_display_name
        self.pluginVersion = plugin_version
        self.pluginPrefs = plugin_prefs
        self.logger = logging.getLogger("Plugin")
        self.base_calls = []
        self.sleeps = []

    def deviceUpdated(self, origDev, newDev):
        self.base_calls.append("deviceUpdated")

    def variableUpdated(self, origVar, newVar):
        self.base_calls.append("variableUpdated")

    def sleep(self, seconds):
        self.sleeps.append(seconds)


class FakeDict(dict):
    """Stands in for indigo.Dict: it has `to_dict`."""

    def to_dict(self):
        return dict(self)


class Collection(dict):
    """A dict of objects by id. `broken` ids raise `error` (not a KeyError) when looked up."""

    def __init__(self):
        super().__init__()
        self.broken = set()
        self.error = RuntimeError("database unavailable")
        self.subscribed = False

    def __getitem__(self, key):
        if key in self.broken:
            raise self.error
        return super().__getitem__(key)

    def subscribeToChanges(self):
        self.subscribed = True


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
    """`indigo.device`, `indigo.dimmer` ...: every attribute is a recording command."""

    def __init__(self, owner, prefix):
        self._owner, self._prefix = owner, prefix

    def __getattr__(self, name):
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
        self.plugin_error = None

    def getInstallFolderPath(self):
        return self.install_folder

    def log(self, text, **kwargs):
        self.logged.append(text)

    def getPlugin(self, plugin_id):
        if self.plugin_error:
            raise self.plugin_error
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

    def __init__(self):
        super().__init__("indigo")
        self.reset()

    def reset(self):
        self.calls = []
        self.fail = {}
        self.devices, self.variables, self.actionGroups = Collection(), Collection(), Collection()
        self.server = FakeServer(self)
        for name in ("device", "dimmer", "thermostat", "variable", "actionGroup"):
            setattr(self, name, Namespace(self, name))

    def add_device(self, dev_id, name="Dev", **states):
        self.devices[dev_id] = types.SimpleNamespace(id=dev_id, name=name, states=FakeDict(states))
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
