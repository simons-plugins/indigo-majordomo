"""Does a `plugin_action` step match the other plugin's own Actions.xml? (ADR-0014; pure Python, no `indigo`.)

The resolver's `read_plugin_actions(plugin_id)` returns an `ActionFile` (the file was read and parsed) or raises
`ActionFileUnreadable` (it could not be, and says why in plain words). The two are never mixed up: a file that could
not be read says nothing about the action, so it is a `notChecked` entry, never "not found" and never silence.

A step is only looked at when the plugin itself passed the installed-and-enabled check, so the file of a plugin that
is not installed or not enabled is never read.
"""

import difflib
from dataclasses import dataclass, field
from typing import Optional

from spec_validation import Problem

NOT_FOUND = "not_found"
UNKNOWN_PROP = "unknown_prop"
NEEDS_DEVICE = "needs_device"

MAX_CLOSE_IDS = 3
MAX_LISTED_IDS = 10
MAX_LISTED_FIELDS = 20
NOT_INPUT_FIELDS = ("label", "separator")

VALUES_NOT_CHECKED = ("the values of a plugin action's props, and which of its fields it needs, are not checked: "
                      "Indigo's files do not say")


@dataclass(frozen=True)
class ActionInfo:
    name: str
    fields: tuple  # ids of the real input fields, in file order (a label or a separator is not one)
    device_filter: str  # the action's `deviceFilter` attribute, "" when it has none


@dataclass(frozen=True)
class ActionFile:
    """What a cleanly read Actions.xml says: the plugin's display name ("" if unknown) and its actions by id."""

    plugin_name: str
    actions: dict = field(default_factory=dict)


class ActionFileUnreadable(Exception):
    """The file could not be read or parsed, was too big, was refused, or there was no plugin folder for it.

    `reason` is plain words for a `notChecked` entry ("it has no Actions.xml"). `unexpected` is the exception when
    nobody expected this failure (the names lookup logs those at debug level), else None."""

    def __init__(self, reason: str, unexpected: Optional[BaseException] = None):
        super().__init__(reason)
        self.reason = reason
        self.unexpected = unexpected


@dataclass
class ActionReview:
    problems: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    not_checked: list = field(default_factory=list)


def _shown(text) -> str:
    """An id from the other plugin's file, as one line of display text."""
    return " ".join(str(text).split())


def _listing(ids: list, close: list) -> str:
    if close:
        return "Closest ids it lists: " + ", ".join(_shown(i) for i in close) + "."
    shown = ids[:MAX_LISTED_IDS]
    more = f" and {len(ids) - len(shown)} more" if len(ids) > len(shown) else ""
    return "It lists: " + ", ".join(_shown(i) for i in shown) + more + "."


def _fields_text(fields: tuple) -> str:
    shown = fields[:MAX_LISTED_FIELDS]
    more = f" and {len(fields) - len(shown)} more" if len(fields) > len(shown) else ""
    return ", ".join(_shown(f) for f in shown) + more


def review_plugin_actions(spec: dict, resolver, failed_paths) -> ActionReview:
    """Problems, warnings and `notChecked` entries for every `plugin_action` step of a structurally valid spec.

    `failed_paths` are the paths of the problems the reference check already found; a step whose plugin did not pass
    is not looked at further (its file is not read)."""
    review = ActionReview()
    for i, step in enumerate(spec.get("then", [])):
        action = step.get("plugin_action")
        if action is not None:
            _review_step(review, f"then[{i}].plugin_action", action, resolver, failed_paths)
    return review


def _review_step(review: ActionReview, here: str, action: dict, resolver, failed_paths) -> None:
    props = action.get("props")
    has_props = isinstance(props, dict) and bool(props)
    skipped = review.not_checked
    plugin_id, action_id = action["plugin_id"], action["action_id"]
    info = None
    if here in failed_paths:
        skipped.append({"path": f"{here}.action_id", "reason": "the plugin did not pass the check above (see "
                                                               "problems), so its actions were not read"})
        if has_props:
            skipped.append({"path": f"{here}.props", "reason": "the plugin did not pass the check above, so prop "
                                                               "names are not checked"})
    else:
        info = _find(review, here, plugin_id, action_id, has_props, resolver)
    if info is not None:
        _review_found(review, here, action, info, props if has_props else {})
    if has_props:
        skipped.append({"path": f"{here}.props", "reason": VALUES_NOT_CHECKED})
    if "device" in action:
        skipped.append({"path": f"{here}.device", "reason": "only that the device exists is checked, not that "
                                                            "this plugin's action accepts it"})


def _find(review: ActionReview, here: str, plugin_id: str, action_id: str, has_props: bool, resolver):
    """The `ActionInfo` of the action, or None with the reason recorded (a problem, or a `notChecked` entry)."""
    try:
        listed = resolver.read_plugin_actions(plugin_id)
    except ActionFileUnreadable as exc:
        why = f"the plugin's Actions.xml could not be read ({exc.reason})"
    except Exception as exc:  # whatever else goes wrong is also "could not read", never "not found"
        why = f"the plugin's Actions.xml could not be read ({type(exc).__name__}: {exc})"
    else:
        if not listed.actions:
            why = "the plugin's Actions.xml lists no actions"
        elif action_id in listed.actions:
            return listed.actions[action_id]
        else:
            ids = list(listed.actions)
            close = difflib.get_close_matches(action_id, ids, n=MAX_CLOSE_IDS)
            label = f"'{plugin_id}' ({listed.plugin_name})" if listed.plugin_name else f"'{plugin_id}'"
            review.problems.append(Problem(
                f"{here}.action_id",
                f"plugin {label} lists no action {action_id!r}. {_listing(ids, close)} Look the action up (the MCP "
                "Lite tool list_plugin_actions lists a plugin's actions and field names), correct action_id and "
                "try again", NOT_FOUND))
            return None
    review.not_checked.append({"path": f"{here}.action_id",
                               "reason": f"{why}, so whether action {action_id!r} exists is not checked"})
    if has_props:
        review.not_checked.append({"path": f"{here}.props", "reason": f"{why}, so prop names are not checked"})
    return None


def _review_found(review: ActionReview, here: str, action: dict, info: ActionInfo, props: dict) -> None:
    action_id = action["action_id"]
    if props and not info.fields:
        review.not_checked.append({"path": f"{here}.props", "reason": "this action declares no fields, so its prop "
                                                                      "names cannot be checked"})
    elif props:
        for name in props:
            if name in info.fields:
                continue
            close = difflib.get_close_matches(name, list(info.fields), n=1)
            hint = f" The closest is {_shown(close[0])!r}." if close else ""
            review.warnings.append(Problem(
                f"{here}.props.{name}",
                f"prop {name!r} is not one of the fields action {action_id!r} declares.{hint} It declares: "
                f"{_fields_text(info.fields)}. A plugin drops a prop it does not read, so check the spelling; it is "
                "a warning because a plugin may read a prop it does not declare", UNKNOWN_PROP))
    if info.device_filter and "device" not in action:
        review.warnings.append(Problem(
            here, f"this action is set up on a device (filter {info.device_filter!r}) and the step names none; "
                  "name the device in `device`", NEEDS_DEVICE))
