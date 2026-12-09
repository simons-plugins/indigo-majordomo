"""The device policy: which devices an applied spec may not control (ADR-0009). Pure Python, no `indigo`.

A minimal deny list, enforced by the `apply` agent action only. A spec that is applied is refused when a step
controls a denied device; a file edited by hand in the automations folder is the owner's and is not checked here.

A plugin action step is refused when its `plugin_id` is in the denied-plugins setting, whether or not it names a device,
and whatever the exempt list says: an exemption is for one device, and the action may not be about that device.
A device is denied when any of these holds, unless its id is exempted in the settings:
- its id is in the denied-devices setting;
- its owning plugin is in the denied-plugins setting (Indigo has no device type for an alarm panel);
- `MCPMustConfirm` is set on it: Indigo's own per-device override (api/mcp.md, "A device control is gated when");
- it is a lock: `subType` is Lock, or `IsLockSubType` is set (api/mcp.md; scripting/reference/devices/base-class.md);
- it is a garage or door controller, by its `subType` text. Indigo's own gate says only "a garage or door
  controller" and does not document how it detects one; the documented subType values are "Garage Controller" and
  "Door Controller" (plugins/alexa/operations.md, scripting/guides/python-packages.md, plugin-dev/reference/xml/
  devices.md, `kRelayDeviceSubType`). `IsOpenCloseSubType` is not used: it is a label that blinds and shades share.

Failing honestly: a device that cannot be read is refused, never allowed. Unknown is not allowed. The facts reader
(`read_facts(device_id) -> DeviceFacts`) raises `ReferenceNotFound` for "no such device" and anything else when the
lookup itself failed; both are refusals here, with different messages. A setting that cannot be read is an error
(`PolicySettingsError`), never an empty list: that would quietly allow more.
"""

import re
from dataclasses import dataclass
from typing import Callable, Iterable

from reference_validation import ReferenceNotFound
from spec_validation import Problem

POLICY_DENIED = "policy_denied"
POLICY_UNREADABLE = "policy_unreadable"

DEFAULT_DENIED_PLUGINS = ("com.racarter.indigoplugin.texecom",)  # the Texecom Elite alarm panel plugin
PREF_DENIED_DEVICES = "policyDeniedDevices"
PREF_DENIED_PLUGINS = "policyDeniedPlugins"
PREF_EXEMPT_DEVICES = "policyExemptDevices"

_PLUGIN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_FALSE_TEXT = frozenset({"", "false", "0", "no", "off", "none"})
_DEVICE_STEP_KEYS = ("turn", "brightness", "heat_setpoint", "cool_setpoint")


class PolicySettingsError(ValueError):
    """A policy setting holds something that is not a list of ids; the message names the setting."""


@dataclass(frozen=True)
class PolicySettings:
    denied_devices: frozenset = frozenset()
    denied_plugins: frozenset = frozenset(DEFAULT_DENIED_PLUGINS)
    exempt_devices: frozenset = frozenset()


@dataclass(frozen=True)
class DeviceFacts:
    """What the policy needs to know about one device. `must_confirm` and `lock_prop` are already read as flags."""

    id: int
    name: str
    plugin_id: str
    sub_type: str
    must_confirm: bool
    lock_prop: bool


def _tokens(raw) -> list:
    return [t for t in re.split(r"[\s,;]+", raw) if t]


def _ids(prefs, key: str, label: str) -> frozenset:
    raw = prefs.get(key) if prefs is not None else None
    if raw is None:
        return frozenset()
    if not isinstance(raw, str):
        raise PolicySettingsError(f"the plugin setting {label!r} is not text, so it cannot be read as a list of "
                                  "device ids; open the plugin's settings and enter it again")
    bad = [t for t in _tokens(raw) if not re.fullmatch(r"[0-9]+", t)]
    if bad:
        raise PolicySettingsError(f"the plugin setting {label!r} holds {bad[0]!r}, which is not a device id (a "
                                  "whole number); separate ids with commas. Nothing was applied, because ignoring "
                                  "it could allow a device the list was meant to deny")
    return frozenset(int(t) for t in _tokens(raw))


def parse_settings(prefs) -> PolicySettings:
    """The policy from the plugin's preferences. A setting that was never saved is its default; one saved empty is
    empty. Raises `PolicySettingsError` for one that cannot be read."""
    devices = _ids(prefs, PREF_DENIED_DEVICES, "Denied device ids")
    exempt = _ids(prefs, PREF_EXEMPT_DEVICES, "Exempt device ids")
    raw = prefs.get(PREF_DENIED_PLUGINS) if prefs is not None else None
    if raw is None:
        plugins = frozenset(DEFAULT_DENIED_PLUGINS)
    elif not isinstance(raw, str):
        raise PolicySettingsError("the plugin setting 'Denied plugin ids' is not text, so it cannot be read as a "
                                  "list of plugin ids; open the plugin's settings and enter it again")
    else:
        bad = [t for t in _tokens(raw) if not _PLUGIN_ID.fullmatch(t)]
        if bad:
            raise PolicySettingsError(f"the plugin setting 'Denied plugin ids' holds {bad[0]!r}, which is not a "
                                      "plugin id (like com.example.plugin); separate ids with commas. Nothing was "
                                      "applied, because ignoring it could allow a plugin the list was meant to deny")
        plugins = frozenset(_tokens(raw))
    return PolicySettings(devices, plugins, exempt)


def is_set(value) -> bool:
    """Whether a property counts as set. Anything that is not clearly false counts, because the safe mistake is to deny."""
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() not in _FALSE_TEXT
    try:
        return len(value) > 0
    except TypeError:
        return True


def _plain(text) -> str:
    return re.sub(r"[^a-z]", "", str(text).lower())


def reasons(facts: DeviceFacts, settings: PolicySettings, device_id: int) -> list:
    """Why the device is denied, one phrase each; empty when nothing denies it. Exemptions are not applied here."""
    why = []
    if device_id in settings.denied_devices:
        why.append("its id is in the plugin setting 'Denied device ids'")
    if facts.plugin_id and facts.plugin_id in settings.denied_plugins:
        why.append(f"it belongs to plugin {facts.plugin_id}, which is in the plugin setting 'Denied plugin ids' "
                   "(alarm panels, which Indigo has no device type for)")
    if facts.must_confirm:
        why.append("its MCPMustConfirm property is set (Indigo asks for a person's confirmation before an AI "
                   "assistant controls it)")
    if _plain(facts.sub_type) == "lock" or facts.lock_prop:
        why.append("it is a lock (its subType is Lock, or its plugin set IsLockSubType)")
    if _plain(facts.sub_type) in ("garagecontroller", "doorcontroller"):
        why.append(f"it is a garage or door controller (its subType is {facts.sub_type!r})")
    return why


def _controlled(spec: dict) -> Iterable:
    """(path, device reference) of every device a `then` step controls: a device step, or a plugin action's device."""
    for i, step in enumerate(spec.get("then", [])):
        if "device" in step and any(key in step for key in _DEVICE_STEP_KEYS):
            yield f"then[{i}].device", step["device"]
        elif "plugin_action" in step and "device" in step["plugin_action"]:
            yield f"then[{i}].plugin_action.device", step["plugin_action"]["device"]


def _denied_plugin_actions(spec: dict, settings: PolicySettings) -> list:
    problems = []
    for i, step in enumerate(spec.get("then", [])):
        action = step.get("plugin_action")
        if action is not None and action["plugin_id"] in settings.denied_plugins:
            problems.append(Problem(
                f"then[{i}].plugin_action.plugin_id",
                f"an action of plugin {action['plugin_id']} may not be run by an applied automation: the plugin is in "
                "the plugin setting 'Denied plugin ids' (alarm panels, which Indigo has no device type for). This "
                "holds whether or not the step names a device, and an exempt device id does not lift it, because an "
                "exemption is for one device and the action may not be about that device", POLICY_DENIED))
    return problems


def check_spec(spec: dict, read_facts: Callable, settings: PolicySettings, skip_paths=frozenset()) -> list:
    """Problems (kind `policy_denied` or `policy_unreadable`) for every action of a denied plugin and every denied or
    unreadable device a structurally valid spec's steps control; empty when none. `skip_paths` are paths already reported for another reason (a
    device that does not exist, say), so they are not reported twice. Each device is looked up at most once. An
    exempted device is not looked up at all: the owner named it."""
    seen: dict = {}
    problems = _denied_plugin_actions(spec, settings)
    for path, ref in _controlled(spec):
        if path in skip_paths:
            continue
        device_id, label = ref["id"], f"device {ref['name']!r} (id {ref['id']})"
        if device_id in settings.exempt_devices:
            continue
        if device_id not in seen:
            try:
                facts = read_facts(device_id)
                if not isinstance(facts, DeviceFacts):
                    raise TypeError(f"the policy reader returned {facts!r}, not DeviceFacts")
                seen[device_id] = ("ok", reasons(facts, settings, device_id))
            except ReferenceNotFound:
                seen[device_id] = ("missing", "no such device exists in Indigo")
            except Exception as exc:  # noqa: BLE001 - whatever the failure, an unreadable device is refused
                seen[device_id] = ("failed", f"{type(exc).__name__}: {exc}")
        state, what = seen[device_id]
        if state == "ok" and what:
            problems.append(Problem(path, f"{label} may not be controlled by an applied automation: "
                                          + "; ".join(what) + ". To allow it, add its id to 'Exempt device ids' in "
                                          "the plugin's settings (a person decides that, not the automation)",
                                    POLICY_DENIED))
        elif state == "missing":
            problems.append(Problem(path, f"{label} could not be checked against the device policy: {what}",
                                    POLICY_UNREADABLE))
        elif state == "failed":
            problems.append(Problem(path, f"{label} was refused because it could not be checked against the device "
                                          f"policy: the lookup failed ({what}). Unknown is not allowed; this does "
                                          "not mean the device is denied, so apply again when Indigo can be read",
                                    POLICY_UNREADABLE))
    return problems


def not_inspected(spec: dict) -> list:
    """What the policy could not look at in a spec, as `notChecked` entries (path, reason): an action group's
    contents, what a plugin action that names no device controls, and the props of one that does."""
    found = []
    for i, step in enumerate(spec.get("then", [])):
        if "action_group" in step:
            found.append({"path": f"then[{i}].action_group",
                          "reason": "the device policy was not applied to what this action group does: this plugin "
                                    "cannot inspect the contents of an action group, so it may control a denied "
                                    "device"})
        elif "plugin_action" in step and "device" not in step["plugin_action"]:
            found.append({"path": f"then[{i}].plugin_action",
                          "reason": "the device policy does not know what this action controls: it names no device, "
                                    "and another plugin's action may act on any device, including one named in its "
                                    "props. Only an action of a denied plugin is refused"})
        elif "plugin_action" in step and step["plugin_action"].get("props"):
            found.append({"path": f"then[{i}].plugin_action.props",
                          "reason": "the device policy covers the action's device field only; a device id inside "
                                    "its props is not inspected"})
    return found
