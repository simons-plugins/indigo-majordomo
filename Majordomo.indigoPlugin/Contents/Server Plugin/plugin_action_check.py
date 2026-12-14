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


MAX_HINTED = 20  # warnings given a closest-field hint; agent_actions lists no more than this many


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


def _quoted(text) -> str:
    """An id or field name from the other plugin's file, quoted exactly (`' sendNote'` is not `'sendNote'`)."""
    return repr(str(text))


def _squash(text: str) -> str:
    return " ".join(text.split())


def _listing(asked: str, ids: list, close: list) -> str:
    if len(close) == 1:
        text = f"The closest id it lists is {_quoted(close[0])}."
    elif close:
        text = "The closest ids it lists are " + ", ".join(_quoted(i) for i in close) + "."
    else:
        shown = ids[:MAX_LISTED_IDS]
        more = f" and {len(ids) - len(shown)} more" if len(ids) > len(shown) else ""
        text = "It lists: " + ", ".join(_quoted(i) for i in shown) + more + "."
    for listed in ids:  # an id that looks the same to a person is the likeliest mistake: say how it differs
        if listed != asked and _squash(listed) == _squash(asked):
            return f"{text} The id {_quoted(listed)} it lists differs only in spaces."
    for listed in ids:
        if listed != asked and _squash(listed).casefold() == _squash(asked).casefold():
            return f"{text} The id {_quoted(listed)} it lists differs only in upper and lower case."
    return text


def _fields_text(fields: tuple) -> str:
    shown = fields[:MAX_LISTED_FIELDS]
    more = f" and {len(fields) - len(shown)} more" if len(fields) > len(shown) else ""
    return ", ".join(_quoted(f) for f in shown) + more


class _Context:
    """What one review needs besides the spec: the resolver, the logger, and which plugins were already logged."""

    def __init__(self, spec: dict, resolver, log):
        self.resolver = resolver
        self.log = log
        self.rule = spec.get("id")
        self.logged: set = set()

    def unreadable(self, plugin_id: str, why: str) -> None:
        """Say once per review, at warning level, that a plugin's file could not be read in an unexpected way."""
        if self.log is None or plugin_id in self.logged:
            return
        self.logged.add(plugin_id)
        try:
            self.log.warning(f"plugin {plugin_id!r}: its Actions.xml could not be read, so its actions were not "
                             f"checked ({why})")
        except Exception:  # a logger that fails must not break the check
            return


def review_plugin_actions(spec: dict, resolver, failed_paths, log=None) -> ActionReview:
    """Problems, warnings and `notChecked` entries for every `plugin_action` step of a structurally valid spec.

    `failed_paths` are the paths of the problems the reference check already found; a step whose plugin did not pass
    is not looked at further (its file is not read). Each step is reviewed on its own: one that fails unexpectedly
    is logged and gets one `notChecked` entry, and what the other steps found is kept."""
    review = ActionReview()
    ctx = _Context(spec, resolver, log)
    for i, step in enumerate(spec.get("then", [])):
        action = step.get("plugin_action")
        if action is None:
            continue
        here = f"then[{i}].plugin_action"
        found = ActionReview()
        try:
            _review_step(found, here, action, ctx, failed_paths)
        except Exception as exc:
            if log is not None:
                try:
                    log.exception(f"rule {ctx.rule!r}: {here}: checking plugin {action.get('plugin_id')!r} action "
                                  f"{action.get('action_id')!r} failed unexpectedly")
                except Exception:
                    pass
            review.not_checked.append({"path": here, "reason": "this step's action could not be checked: the check "
                                       f"failed unexpectedly ({type(exc).__name__}: {exc})"})
            continue
        review.problems += found.problems
        review.warnings += found.warnings
        review.not_checked += found.not_checked
    return review


def _review_step(review: ActionReview, here: str, action: dict, ctx: _Context, failed_paths) -> None:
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
        info = _find(review, here, plugin_id, action_id, has_props, ctx)
    if info is not None:
        _review_found(review, here, action, info, props if has_props else {})
    if has_props:
        skipped.append({"path": f"{here}.props", "reason": VALUES_NOT_CHECKED})
    if "device" in action:
        skipped.append({"path": f"{here}.device", "reason": "only that the device exists is checked, not that "
                                                            "this plugin's action accepts it"})


def _find(review: ActionReview, here: str, plugin_id: str, action_id: str, has_props: bool, ctx: _Context):
    """The `ActionInfo` of the action, or None with the reason recorded (a problem, or a `notChecked` entry)."""
    try:
        listed = ctx.resolver.read_plugin_actions(plugin_id)
    except ActionFileUnreadable as exc:
        why = f"the plugin's Actions.xml could not be read ({exc.reason})"
        if exc.unexpected is not None:
            ctx.unreadable(plugin_id, exc.reason)
    except Exception as exc:  # whatever else goes wrong is also "could not read", never "not found"
        why = f"the plugin's Actions.xml could not be read ({type(exc).__name__}: {exc})"
        ctx.unreadable(plugin_id, f"{type(exc).__name__}: {exc}")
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
                f"plugin {label} lists no action {action_id!r}. {_listing(action_id, ids, close)} Correct action_id "
                "and try again (if the MCP Lite plugin is installed, its tool list_plugin_actions lists a plugin's "
                "actions and field names)", NOT_FOUND))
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
            # Only the first MAX_HINTED warnings of a reply are listed, so the search is not run for the rest.
            close = (difflib.get_close_matches(name, list(info.fields), n=1)
                     if len(review.warnings) < MAX_HINTED else [])
            hint = f" The closest is {_quoted(close[0])}." if close else ""
            review.warnings.append(Problem(
                f"{here}.props.{name}",
                f"prop {name!r} is not one of the fields action {action_id!r} declares.{hint} It declares: "
                f"{_fields_text(info.fields)}. A plugin ignores a prop it does not read, so check the spelling; it is "
                "a warning because a plugin may read a prop it does not declare", UNKNOWN_PROP))
    if info.device_filter and "device" not in action:
        review.warnings.append(Problem(
            here, f"this action is set up on a device (filter {info.device_filter!r}) and the step names none; "
                  "name the device in `device`", NEEDS_DEVICE))
