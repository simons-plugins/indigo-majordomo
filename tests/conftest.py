"""Minimal fake `indigo`, installed before the plugin is imported."""

import logging
import sys
import types

import pytest

PLUGIN_DIR = __import__("os").path.join(
    __import__("os").path.dirname(__import__("os").path.abspath(__file__)),
    "..", "Majordomo.indigoPlugin", "Contents", "Server Plugin",
)


class PluginBase:
    def __init__(self, plugin_id, plugin_display_name, plugin_version, plugin_prefs, **kwargs):
        self.pluginId = plugin_id
        self.pluginDisplayName = plugin_display_name
        self.pluginVersion = plugin_version
        self.pluginPrefs = plugin_prefs
        self.logger = logging.getLogger("Plugin")


class _ExplodingTriggers:
    """Raises if touched: asserts a lookup did NOT happen."""

    def __getitem__(self, key):
        raise AssertionError(f"indigo.triggers was touched with {key!r}")


indigo_stub = types.SimpleNamespace(PluginBase=PluginBase, triggers=_ExplodingTriggers())
sys.modules["indigo"] = indigo_stub
sys.path.insert(0, PLUGIN_DIR)


@pytest.fixture
def indigo():
    indigo_stub.triggers = _ExplodingTriggers()
    return indigo_stub


@pytest.fixture
def plugin():
    import plugin as plugin_module

    return plugin_module.Plugin("com.simons-plugins.indigo-majordomo", "Majordomo", "2026.0.1", {})
