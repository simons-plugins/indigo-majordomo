"""Structural validation of an automation spec (pure Python, no `indigo`).

`validate_spec` collects every problem it can find instead of stopping at the
first, so an authoring agent can fix a spec in one round. Each problem carries
a path into the document and a plain-English reason naming the allowed values.
A spec with no problems is structurally valid; references are checked
separately by `reference_validation.check_references`.
"""

import json
import math
import re
from dataclasses import dataclass
from typing import Any, Optional

ROOT = "(document)"

MODES = ("skip", "restart", "queue")
WHEN_COMPARISONS = ("becomes", "above", "below", "at_least", "at_most", "changes")
IF_COMPARISONS = ("equals", "above", "below", "at_least", "at_most")
NUMERIC_COMPARISONS = ("above", "below", "at_least", "at_most")
TURN_VALUES = ("on", "off", "toggle")
SUN_VALUES = ("up", "down")

_ID_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_DURATION_RE = re.compile(r"^([1-9][0-9]*)([smh])$")
_CLOCK_RE = re.compile(r"^([01][0-9]|2[0-3]):([0-5][0-9])$")
_SUN_TIME_RE = re.compile(r"^(sunrise|sunset)(?:([+-])([1-9][0-9]*[smh]))?$")
_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600}


@dataclass(frozen=True)
class Problem:
    """One thing wrong with a spec. `kind` lets callers tell causes apart."""

    path: str
    message: str
    kind: str = "invalid"

    def __str__(self) -> str:
        return f"{self.path}: {self.message}"


def parse_duration(text: Any) -> int:
    """Return a duration such as "90s", "10m" or "2h" as seconds.

    Raises ValueError for anything else (zero, negative, other units, spaces).
    """
    match = _DURATION_RE.match(text) if isinstance(text, str) else None
    if not match:
        raise ValueError(f"{text!r} is not a duration; use a positive whole number then s, m or h, e.g. \"90s\", \"10m\", \"2h\"")
    return int(match.group(1)) * _UNIT_SECONDS[match.group(2)]


def _time_error(value: Any) -> Optional[str]:
    """Return why `value` is not a valid time, or None if it is."""
    if isinstance(value, str):
        if _CLOCK_RE.match(value):
            return None
        if _SUN_TIME_RE.match(value):
            return None
    return (f"{value!r} is not a time; use \"HH:MM\" (24-hour, e.g. \"23:00\"), or \"sunrise\" / \"sunset\" "
            "with an optional offset such as \"sunset-20m\" or \"sunrise+1h\" (offset units s, m or h)")


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_scalar(value: Any) -> bool:
    return isinstance(value, str) or isinstance(value, bool) or _is_number(value)


def _type_name(value: Any) -> str:
    if value is None:
        return "null"
    return {bool: "a boolean", int: "a number", float: "a number", str: "a string",
            list: "a list", dict: "an object"}.get(type(value), type(value).__name__)


class _Checker:
    def __init__(self) -> None:
        self.problems: list = []

    def add(self, path: str, message: str) -> None:
        self.problems.append(Problem(path, message))

    # ---- generic helpers -------------------------------------------------

    def obj(self, value: Any, path: str, what: str) -> bool:
        if not isinstance(value, dict):
            self.add(path, f"{what} must be an object, got {_type_name(value)}")
            return False
        return True

    def unknown_keys(self, value: dict, path: str, allowed) -> None:
        for key in value:
            if key not in allowed:
                self.add(_join(path, key), f"unknown key {key!r}; allowed keys here: {', '.join(sorted(allowed))}")

    def string(self, value: Any, path: str, what: str, non_empty: bool = True) -> None:
        if not isinstance(value, str) or (non_empty and not value.strip()):
            self.add(path, f"{what} must be a {'non-empty ' if non_empty else ''}string, got {_describe(value)}")

    def number(self, value: Any, path: str, what: str) -> None:
        if not _is_number(value):
            self.add(path, f"{what} must be a number, got {_describe(value)}")

    def duration(self, value: Any, path: str) -> None:
        try:
            parse_duration(value)
        except ValueError as exc:
            self.add(path, str(exc))

    def time(self, value: Any, path: str) -> None:
        message = _time_error(value)
        if message:
            self.add(path, message)

    def ref(self, value: Any, path: str, what: str) -> None:
        if not self.obj(value, path, f"{what} reference"):
            return
        self.unknown_keys(value, path, ("id", "name"))
        if "id" not in value:
            self.add(_join(path, "id"), "missing \"id\"; a reference is {\"id\": <positive whole number>, \"name\": \"<name>\"}")
        elif not isinstance(value["id"], int) or isinstance(value["id"], bool) or value["id"] <= 0:
            self.add(_join(path, "id"), f"id must be a positive whole number, got {_describe(value['id'])}")
        if "name" not in value:
            self.add(_join(path, "name"), "missing \"name\"; a reference is {\"id\": <positive whole number>, \"name\": \"<name>\"}")
        else:
            self.string(value["name"], _join(path, "name"), "name")

    def list_of(self, value: Any, path: str, what: str, non_empty: bool) -> bool:
        if not isinstance(value, list):
            self.add(path, f"{what} must be a list, got {_type_name(value)}")
            return False
        if non_empty and not value:
            self.add(path, f"{what} must not be empty")
            return False
        return True

    def kind_of(self, item: dict, path: str, kinds: tuple, what: str) -> Optional[str]:
        """Pick the item's kind from its discriminator key; exactly one must be present."""
        present = [k for k in kinds if k in item]
        if len(present) == 1:
            return present[0]
        options = ", ".join(kinds)
        if not present:
            self.add(path, f"{what} must have exactly one of: {options}")
        else:
            self.add(path, f"{what} must have exactly one of: {options}; found {len(present)} ({', '.join(present)})")
        return None

    def comparison(self, item: dict, path: str, allowed: tuple) -> None:
        present = [k for k in allowed if k in item]
        if len(present) != 1:
            found = f"; found {len(present)} ({', '.join(present)})" if present else ""
            self.add(path, f"needs exactly one comparison, one of: {', '.join(allowed)}{found}")
            return
        key = present[0]
        value = item[key]
        here = _join(path, key)
        if key == "changes":
            if value is not True:
                self.add(here, "changes must be true (\"changes\": true); to compare a value use becomes, above, below, at_least or at_most")
        elif key in NUMERIC_COMPARISONS:
            self.number(value, here, f"{key} value")
        elif not _is_scalar(value):
            self.add(here, f"{key} value must be a string, number or true/false, got {_describe(value)}")

    # ---- top level -------------------------------------------------------

    def spec(self, data: Any, file_stem: Optional[str]) -> None:
        if not isinstance(data, dict):
            self.add(ROOT, f"a spec must be a JSON object, got {_type_name(data)}")
            return
        self.unknown_keys(data, "", ("id", "name", "description", "enabled", "when", "if", "then", "mode"))
        self.spec_id(data, file_stem)
        if "name" not in data:
            self.add("name", "missing \"name\"; give the automation a short human-readable name")
        else:
            self.string(data["name"], "name", "name")
        if "description" in data:
            self.string(data["description"], "description", "description", non_empty=False)
        if "enabled" in data and not isinstance(data["enabled"], bool):
            self.add("enabled", f"enabled must be true or false, got {_describe(data['enabled'])}")
        if "mode" in data and data["mode"] not in MODES:
            self.add("mode", f"mode must be one of: {', '.join(MODES)}; got {_describe(data['mode'])}")
        self.section(data, "when", True, self.when_item)
        self.section(data, "if", False, self.condition)
        self.section(data, "then", True, self.step)

    def section(self, data: dict, key: str, required: bool, check) -> None:
        if key not in data:
            if required:
                self.add(key, f"missing \"{key}\"; it must be a non-empty list")
            return
        if self.list_of(data[key], key, f"\"{key}\"", non_empty=required):
            for i, item in enumerate(data[key]):
                check(item, f"{key}[{i}]")

    def spec_id(self, data: dict, file_stem: Optional[str]) -> None:
        if "id" not in data:
            self.add("id", "missing \"id\"; use lowercase letters, digits and single dashes, e.g. \"porch-light-evening\"")
            return
        value = data["id"]
        if not isinstance(value, str) or not _ID_RE.match(value):
            self.add("id", f"id must be lowercase letters, digits and single dashes (no leading, trailing or doubled dash), got {_describe(value)}")
        elif file_stem is not None and value != file_stem:
            self.add("id", f"id {value!r} must equal the file name without .json ({file_stem!r}); rename the file or change the id")

    # ---- when ------------------------------------------------------------

    def when_item(self, item: Any, path: str) -> None:
        if not self.obj(item, path, "a \"when\" item"):
            return
        kind = self.kind_of(item, path, ("device", "variable", "time", "every"), "a \"when\" item")
        if kind == "device":
            self.unknown_keys(item, path, ("device", "state", "for") + WHEN_COMPARISONS)
            self.device_state(item, path, WHEN_COMPARISONS, with_for=True)
        elif kind == "variable":
            self.unknown_keys(item, path, ("variable", "for") + WHEN_COMPARISONS)
            self.ref(item["variable"], _join(path, "variable"), "variable")
            self.comparison(item, path, WHEN_COMPARISONS)
            self.optional_for(item, path)
        elif kind == "time":
            self.unknown_keys(item, path, ("time",))
            self.time(item["time"], _join(path, "time"))
        elif kind == "every":
            self.unknown_keys(item, path, ("every",))
            self.duration(item["every"], _join(path, "every"))

    def optional_for(self, item: dict, path: str) -> None:
        if "for" in item:
            self.duration(item["for"], _join(path, "for"))

    def device_state(self, item: dict, path: str, comparisons: tuple, with_for: bool) -> None:
        self.ref(item["device"], _join(path, "device"), "device")
        if "state" not in item:
            self.add(_join(path, "state"), "missing \"state\"; name the device state to compare, e.g. \"onOffState\"")
        else:
            self.string(item["state"], _join(path, "state"), "state")
        self.comparison(item, path, comparisons)
        if with_for:
            self.optional_for(item, path)

    # ---- if --------------------------------------------------------------

    def condition(self, item: Any, path: str) -> None:
        if not self.obj(item, path, "an \"if\" item"):
            return
        kind = self.kind_of(item, path, ("device", "variable", "after", "before", "sun", "any", "all", "not"),
                            "an \"if\" item") if not ("after" in item and "before" in item) else "window"
        if kind == "device":
            self.unknown_keys(item, path, ("device", "state") + IF_COMPARISONS)
            self.device_state(item, path, IF_COMPARISONS, with_for=False)
        elif kind == "variable":
            self.unknown_keys(item, path, ("variable",) + IF_COMPARISONS)
            self.ref(item["variable"], _join(path, "variable"), "variable")
            self.comparison(item, path, IF_COMPARISONS)
        elif kind in ("after", "before", "window"):
            self.unknown_keys(item, path, ("after", "before"))
            for key in ("after", "before"):
                if key in item:
                    self.time(item[key], _join(path, key))
        elif kind == "sun":
            self.unknown_keys(item, path, ("sun",))
            if item["sun"] not in SUN_VALUES:
                self.add(_join(path, "sun"), f"sun must be one of: {', '.join(SUN_VALUES)}; got {_describe(item['sun'])}")
        elif kind in ("any", "all"):
            self.unknown_keys(item, path, (kind,))
            here = _join(path, kind)
            if self.list_of(item[kind], here, f"\"{kind}\"", non_empty=True):
                for i, sub in enumerate(item[kind]):
                    self.condition(sub, f"{here}[{i}]")
        elif kind == "not":
            self.unknown_keys(item, path, ("not",))
            self.condition(item["not"], _join(path, "not"))

    # ---- then ------------------------------------------------------------

    def step(self, item: Any, path: str) -> None:
        if not self.obj(item, path, "a \"then\" step"):
            return
        kinds = ("device", "variable", "action_group", "plugin_action", "delay", "log", "notify")
        kind = self.kind_of(item, path, kinds, "a \"then\" step")
        if kind == "device":
            self.device_step(item, path)
        elif kind == "variable":
            self.unknown_keys(item, path, ("variable", "set"))
            self.ref(item["variable"], _join(path, "variable"), "variable")
            if "set" not in item:
                self.add(_join(path, "set"), "a variable step needs \"set\": a string, e.g. {\"variable\": {...}, \"set\": \"true\"}")
            elif not isinstance(item["set"], str):
                self.add(_join(path, "set"), f"set must be a string (Indigo variables hold text), got {_describe(item['set'])}")
        elif kind == "action_group":
            self.unknown_keys(item, path, ("action_group",))
            self.ref(item["action_group"], _join(path, "action_group"), "action group")
        elif kind == "plugin_action":
            self.unknown_keys(item, path, ("plugin_action",))
            self.plugin_action(item["plugin_action"], _join(path, "plugin_action"))
        elif kind == "delay":
            self.unknown_keys(item, path, ("delay",))
            self.duration(item["delay"], _join(path, "delay"))
        elif kind == "log":
            self.unknown_keys(item, path, ("log",))
            self.string(item["log"], _join(path, "log"), "log text")
        elif kind == "notify":
            self.unknown_keys(item, path, ("notify",))
            self.notify(item["notify"], _join(path, "notify"))

    def device_step(self, item: dict, path: str) -> None:
        actions = ("turn", "brightness", "heat_setpoint", "cool_setpoint")
        self.unknown_keys(item, path, ("device",) + actions)
        self.ref(item["device"], _join(path, "device"), "device")
        present = [k for k in actions if k in item]
        if len(present) != 1:
            found = f"; found {len(present)} ({', '.join(present)})" if present else ""
            self.add(path, f"a device step needs exactly one of: {', '.join(actions)}{found}")
            return
        key = present[0]
        value = item[key]
        here = _join(path, key)
        if key == "turn":
            if value not in TURN_VALUES:
                self.add(here, f"turn must be one of: {', '.join(TURN_VALUES)}; got {_describe(value)}")
        elif key == "brightness":
            if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 100:
                self.add(here, f"brightness must be a whole number from 0 to 100, got {_describe(value)}")
        else:
            self.number(value, here, f"{key} value")

    def plugin_action(self, value: Any, path: str) -> None:
        if not self.obj(value, path, "plugin_action"):
            return
        self.unknown_keys(value, path, ("plugin_id", "action_id", "device", "props"))
        for key in ("plugin_id", "action_id"):
            if key not in value:
                self.add(_join(path, key), f"missing \"{key}\"; plugin_action needs plugin_id and action_id as strings")
            else:
                self.string(value[key], _join(path, key), key)
        if "device" in value:
            self.ref(value["device"], _join(path, "device"), "device")
        if "props" in value and not isinstance(value["props"], dict):
            self.add(_join(path, "props"), f"props must be an object, got {_type_name(value['props'])}")

    def notify(self, value: Any, path: str) -> None:
        if not self.obj(value, path, "notify"):
            return
        self.unknown_keys(value, path, ("message", "title", "via"))
        if "message" not in value:
            self.add(_join(path, "message"), "missing \"message\"; notify needs a non-empty message string")
        else:
            self.string(value["message"], _join(path, "message"), "message")
        if "title" in value:
            self.string(value["title"], _join(path, "title"), "title", non_empty=False)
        if "via" in value:
            via, here = value["via"], _join(path, "via")
            if isinstance(via, list):
                if not via:
                    self.add(here, "via must not be an empty list; name one or more routes, or leave via out for the default")
                for i, route in enumerate(via):
                    self.string(route, f"{here}[{i}]", "route name")
            else:
                self.string(via, here, "via (a route name, or a non-empty list of route names)")


def _join(path: str, key: str) -> str:
    return f"{path}.{key}" if path else key


def _describe(value: Any) -> str:
    return f"{json.dumps(value, default=str)} ({_type_name(value)})"


def validate_spec(data: Any, file_stem: Optional[str] = None) -> list:
    """Return every structural problem in a parsed spec (empty list means valid).

    `file_stem` is the file name without `.json` when the spec was loaded from
    a file; the spec's `id` must then equal it.
    """
    checker = _Checker()
    checker.spec(data, file_stem)
    return checker.problems


def validate_spec_text(text: str, file_stem: Optional[str] = None) -> list:
    """Parse JSON text and validate it; bad JSON is reported as a problem."""
    duplicates: list = []

    def pairs(items):
        seen = {}
        for key, value in items:
            if key in seen:
                duplicates.append(key)
            seen[key] = value
        return seen

    try:
        data = json.loads(text, object_pairs_hook=pairs)
    except ValueError as exc:  # json.JSONDecodeError is a ValueError
        return [Problem(ROOT, f"not valid JSON: {exc}", "invalid_json")]
    problems = [Problem(ROOT, f"duplicate key {key!r} in a JSON object; the later value would silently win, so remove one")
                for key in duplicates]
    return problems + validate_spec(data, file_stem)
