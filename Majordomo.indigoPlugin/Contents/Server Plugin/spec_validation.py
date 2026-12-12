"""Structural validation of an automation spec (pure Python, no `indigo`).

`validate_spec` collects every problem it can find instead of stopping at the
first, so an authoring agent can fix a spec in one round. Each problem carries
a path into the document and a plain-English reason naming the allowed values.
A spec with no problems is structurally valid; references are checked
separately by `reference_validation.check_references`.

An item whose kind is ambiguous (for example one with both `device` and
`variable`) is reported once, and its other fields are not checked until that
is fixed. `if` groups (`any` / `all` / `not`) nest at most `MAX_IF_DEPTH`
levels; the first group past the limit is reported and not descended into. `unless` holds `if` items (checked the same
way, from depth 0) and means `not` over `any` of them; the engine builds that tree (`engine_conditions.conditions_of`).
"""

import calendar as _calendar
import json
import math
import re
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache
from typing import Any, NamedTuple, Optional

ROOT = "(document)"

MODES = ("skip", "restart", "queue")
WHEN_COMPARISONS = ("becomes", "above", "below", "at_least", "at_most", "changes")
LIST_COMPARISONS = ("one_of", "not_one_of")
IF_COMPARISONS = ("equals", "not_equals") + LIST_COMPARISONS + ("above", "below", "at_least", "at_most")
MAX_LIST_VALUES = 20
NUMERIC_COMPARISONS = ("above", "below", "at_least", "at_most")
TURN_VALUES = ("on", "off", "toggle")
SUN_VALUES = ("up", "down")

DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")  # index = date.weekday()
DAY_SHORTHANDS = {"weekdays": (0, 1, 2, 3, 4), "weekends": (5, 6)}
MONTH_NAMES = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
MONTH_MAX_DAYS = (31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)  # February at its longest
CALENDAR_KEYS = ("weekday", "month", "monthday", "between")
LAST = "last"

MAX_IF_DEPTH = 16
MAX_DURATION_SECONDS = 7 * 24 * 3600
MAX_SUN_OFFSET_SECONDS = 12 * 3600
_ECHO_LIMIT = 80

# Always used with fullmatch: `$` would also accept a trailing newline.
_ID_RE = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
ID_RE = _ID_RE  # for modules that use an id as a path component (spec_versions)
_DURATION_RE = re.compile(r"([1-9][0-9]*)([smh])")
_CLOCK_RE = re.compile(r"([01][0-9]|2[0-3]):([0-5][0-9])")
_MMDD_RE = re.compile(r"([0-9]{2})-([0-9]{2})")
_SUN_TIME_RE = re.compile(r"(sunrise|sunset)(?:([+-])([1-9][0-9]*[smh]))?")
_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600}
# indigo.Dict keys: ASCII, no spaces, must start with a letter, must not start with "xml" (any case)
_DICT_KEY_RE = re.compile(r"[A-Za-z][\x21-\x7e]*")
MAX_PROPS_DEPTH = 8


@dataclass(frozen=True)
class Problem:
    """One thing wrong with a spec. `kind` lets callers tell causes apart."""

    path: str
    message: str
    kind: str = "invalid"

    def __str__(self) -> str:
        return f"{self.path}: {self.message}"


@dataclass(frozen=True)
class TimeOfDay:
    """A parsed time. `anchor` is "clock", "sunrise" or "sunset".

    For a clock time `hour` and `minute` are set and `offset_seconds` is 0.
    For a sun time `hour` and `minute` are None and `offset_seconds` is signed
    (negative before the sun event, 0 when there is no offset).
    """

    anchor: str
    hour: Optional[int] = None
    minute: Optional[int] = None
    offset_seconds: int = 0


def parse_duration(text: Any) -> int:
    """Return a duration such as "90s", "10m" or "2h" as seconds.

    Raises ValueError for anything else (zero, negative, other units, spaces).
    It does not cap the size; `validate_spec` enforces the 7 day limit.
    """
    match = _DURATION_RE.fullmatch(text) if isinstance(text, str) else None
    if not match:
        raise ValueError(f"{_echo(text)} is not a duration; use a positive whole number then s, m or h, "
                         "e.g. \"90s\", \"10m\", \"2h\"")
    return int(match.group(1)) * _UNIT_SECONDS[match.group(2)]


def parse_time(text: Any) -> TimeOfDay:
    """Parse "HH:MM", "sunrise" or "sunset" with an optional "+20m" / "-1h" offset.

    Raises ValueError for anything else. It does not cap the offset; `validate_spec`
    enforces the 12h limit.
    """
    if isinstance(text, str):
        clock = _CLOCK_RE.fullmatch(text)
        if clock:
            return TimeOfDay("clock", int(clock.group(1)), int(clock.group(2)))
        sun = _SUN_TIME_RE.fullmatch(text)
        if sun:
            offset = parse_duration(sun.group(3)) if sun.group(3) else 0
            return TimeOfDay(sun.group(1), None, None, -offset if sun.group(2) == "-" else offset)
    raise ValueError(f"{_echo(text)} is not a time; use \"HH:MM\" (24-hour, e.g. \"23:00\"), or \"sunrise\" / "
                     "\"sunset\" with an optional offset such as \"sunset-20m\" or \"sunrise+1h\" "
                     "(offset units s, m or h)")


class Calendar(NamedTuple):
    """A parsed calendar condition. A part that is not given is None."""

    weekdays: Optional[frozenset]  # weekday numbers, 0 = Monday
    months: Optional[frozenset]  # 1 to 12
    monthdays: Optional[frozenset]  # whole numbers 1 to 31
    last: bool  # "last" was listed
    between: Optional[tuple]  # ((month, day), (month, day))


def parse_mmdd(text: Any) -> tuple:
    """(month, day) of "MM-DD". Raises ValueError saying what is wrong. 29 February is allowed."""
    form = "use \"MM-DD\" (month and day, no year), for example \"12-01\" for 1 December"
    match = _MMDD_RE.fullmatch(text) if isinstance(text, str) else None
    if not match:
        raise ValueError(f"{_echo(text)} is not a date; {form}")
    month, day = int(match.group(1)), int(match.group(2))
    if not 1 <= month <= 12:
        raise ValueError(f"{_echo(text)} is not a date: month {match.group(1)} is not 01 to 12; {form}")
    if not 1 <= day <= MONTH_MAX_DAYS[month - 1]:
        raise ValueError(f"{text} does not exist ({_calendar.month_name[month]} has at most "
                         f"{MONTH_MAX_DAYS[month - 1]} days); {form}")
    return month, day


def parse_calendar(value: dict) -> Calendar:
    """The parts of a calendar condition that passed validation."""
    days = months = monthdays = between = None
    last = False
    if "weekday" in value:
        days = frozenset(d for name in value["weekday"]
                         for d in (DAY_SHORTHANDS[name] if name in DAY_SHORTHANDS else (DAY_NAMES.index(name),)))
    if "month" in value:
        months = frozenset(MONTH_NAMES.index(name) + 1 for name in value["month"])
    if "monthday" in value:
        monthdays = frozenset(d for d in value["monthday"] if d != LAST)
        last = LAST in value["monthday"]
    if "between" in value:
        between = (parse_mmdd(value["between"]["from"]), parse_mmdd(value["between"]["to"]))
    return Calendar(days, months, monthdays, last, between)


def calendar_parts(value: dict, day: date) -> list:
    return _parts(parse_calendar(value), day)


def _parts(cal: Calendar, day: date) -> list:
    """[(part name, matches)] for each part given, on `day`. All must match for the condition to hold.

    A day number a month does not have never matches in that month. A range is compared by (month, day), so
    29 February as its end includes the last day February has, and as its start begins on the day after the 28th
    in a year with no 29 February. A range whose start is after its end wraps over new year.
    """
    out = []
    if cal.weekdays is not None:
        out.append(("weekday", day.weekday() in cal.weekdays))
    if cal.months is not None:
        out.append(("month", day.month in cal.months))
    if cal.monthdays is not None:
        out.append(("monthday", day.day in cal.monthdays
                    or (cal.last and day.day == _calendar.monthrange(day.year, day.month)[1])))
    if cal.between is not None:
        start, end, here = cal.between[0], cal.between[1], (day.month, day.day)
        out.append(("between", start <= here <= end if start <= end else here >= start or here <= end))
    return out


def calendar_holds(value: dict, day: date) -> bool:
    return all(ok for _, ok in calendar_parts(value, day))


# Between 1901 and 2099 the calendar repeats every 28 years: the same dates fall on the same weekdays, and leap years
# come in the same places (1900 and 2100 are not leap years, and are outside). So a combination of weekday, month,
# day of month and date range that holds on some date ever holds on some date in any 28 consecutive years of that
# period; if it holds on none of these 10227 days it never holds. Validation uses this with the same evaluation
# function the engine uses, so there is one rule.
_CYCLE_START = date(1901, 1, 1)
_CYCLE_DAYS = 28 * 365 + 7  # the leap days of 1904, 1908 .. 1928


@lru_cache(maxsize=512)
def _can_hold(key: str) -> bool:
    cal = parse_calendar(json.loads(key))
    return any(all(ok for _, ok in _parts(cal, _CYCLE_START + timedelta(days=n))) for n in range(_CYCLE_DAYS))


def calendar_can_hold(value: dict) -> bool:
    """False when no date satisfies every part of this (valid) calendar condition."""
    return _can_hold(json.dumps(value, sort_keys=True))


def _is_numeric_type(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    if not _is_numeric_type(value):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:  # an int too large for a float
        return False


def _is_scalar(value: Any) -> bool:
    return isinstance(value, (str, bool)) or _is_number(value)


def _type_name(value: Any) -> str:
    if value is None:
        return "null"
    return {bool: "a boolean", int: "a number", float: "a number", str: "a string",
            list: "a list", dict: "an object"}.get(type(value), type(value).__name__)


def _clip(text: str) -> str:
    return text if len(text) <= _ECHO_LIMIT else text[:_ECHO_LIMIT] + "..."


def _echo(value: Any) -> str:
    """Show a value in a message: bounded in length, and never raises."""
    try:
        return _clip(json.dumps(value, default=str))
    except Exception:  # noqa: BLE001 - odd values (cycles, deep nesting, failing __str__) must not break reporting
        try:
            return _clip(repr(value))
        except Exception:  # noqa: BLE001
            return f"<{type(value).__name__}>"


def _describe(value: Any) -> str:
    return f"{_echo(value)} ({_type_name(value)})"


_REF_HINT = "a reference is {\"id\": <positive whole number>, \"name\": \"<name>\"}"
_GROUPS = ("any", "all", "not")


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
                self.add(_join(path, key),
                         f"unknown key {_clip(repr(key))}; allowed keys here: {', '.join(sorted(allowed))}")

    def string(self, value: Any, path: str, what: str, non_empty: bool = True) -> None:
        if not isinstance(value, str) or (non_empty and not value.strip()):
            self.add(path, f"{what} must be a {'non-empty ' if non_empty else ''}string, got {_describe(value)}")

    def number(self, value: Any, path: str, what: str) -> None:
        if _is_number(value):
            return
        if _is_numeric_type(value):
            self.add(path, f"{what} must be a finite number, got {_echo(value)}")
        else:
            self.add(path, f"{what} must be a number, got {_describe(value)}")

    def duration(self, value: Any, path: str) -> None:
        try:
            seconds = parse_duration(value)
        except ValueError as exc:
            self.add(path, str(exc))
            return
        if seconds > MAX_DURATION_SECONDS:
            self.add(path, f"{_echo(value)} is too long; a duration may be at most 7 days (168h)")

    def time(self, value: Any, path: str) -> bool:
        """Check a time; return True when it is valid."""
        try:
            parsed = parse_time(value)
        except ValueError as exc:
            self.add(path, str(exc))
            return False
        if abs(parsed.offset_seconds) > MAX_SUN_OFFSET_SECONDS:
            self.add(path, f"{_echo(value)} has too large an offset; a sunrise/sunset offset may be at most 12h")
            return False
        return True

    def ref(self, value: Any, path: str, what: str) -> None:
        if not self.obj(value, path, f"{what} reference"):
            return
        self.unknown_keys(value, path, ("id", "name"))
        if "id" not in value:
            self.add(_join(path, "id"), f"missing \"id\"; {_REF_HINT}")
        elif not isinstance(value["id"], int) or isinstance(value["id"], bool) or value["id"] <= 0:
            self.add(_join(path, "id"), f"id must be a positive whole number, got {_describe(value['id'])}")
        if "name" not in value:
            self.add(_join(path, "name"), f"missing \"name\"; {_REF_HINT}")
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

    def calendar(self, value: Any, path: str) -> None:
        """A calendar condition: weekday, month, monthday and between, at least one, all of them must hold."""
        if not self.obj(value, path, "a calendar condition"):
            return
        before = len(self.problems)
        self.unknown_keys(value, path, CALENDAR_KEYS)
        if not any(key in value for key in CALENDAR_KEYS):
            self.add(path, f"a calendar condition needs at least one of: {', '.join(CALENDAR_KEYS)}")
        if "weekday" in value:
            self.names(value["weekday"], _join(path, "weekday"), "a day name", DAY_NAMES + tuple(DAY_SHORTHANDS),
                       lambda n: DAY_SHORTHANDS[n] if n in DAY_SHORTHANDS else (DAY_NAMES.index(n),),
                       "weekdays and weekends are shorthands for mon to fri and sat, sun")
        if "month" in value:
            self.names(value["month"], _join(path, "month"), "a month name", MONTH_NAMES,
                                lambda n: (MONTH_NAMES.index(n) + 1,), "")
        if "monthday" in value:
            self.monthdays(value["monthday"], _join(path, "monthday"))
        if "between" in value:
            self.between(value["between"], _join(path, "between"))
        if len(self.problems) == before and not calendar_can_hold(value):
            self.add(path, "this never holds: no date satisfies all of its parts together (every day of a 28 year "
                           "span was tried, which covers every weekday, month, day and leap year combination). "
                           "Examples: 31 with a 30 day month, a month outside the date range, 30 February")

    def names(self, value: Any, path: str, what: str, accepted: tuple, expand, note: str) -> Optional[set]:
        """A non-empty list of lowercase names from `accepted`, none twice. Returns what they stand for."""
        if not self.list_of(value, path, "this", non_empty=True):
            return None
        seen: set = set()
        good = True
        for i, name in enumerate(value):
            here = f"{path}[{i}]"
            if not isinstance(name, str) or name not in accepted:
                self.add(here, f"{_echo(name)} is not {what}; use one of: {', '.join(accepted)} (lowercase)")
                good = False
                continue
            wanted = set(expand(name))
            if wanted & seen:
                self.add(here, f"{name} lists a day or month that is already listed, so it appears twice"
                         + (f" ({note})" if note else "") + "; remove it")
                good = False
            seen |= wanted
        return seen if good else None

    def monthdays(self, value: Any, path: str) -> Optional[list]:
        if not self.list_of(value, path, "this", non_empty=True):
            return None
        seen: list = []
        good = True
        for i, day in enumerate(value):
            here = f"{path}[{i}]"
            whole = isinstance(day, int) and not isinstance(day, bool) and 1 <= day <= 31
            if not (whole or day == LAST):
                self.add(here, f"{_echo(day)} is not a day of the month; use whole numbers 1 to 31, or \"last\" "
                               "for the last day of the month (lowercase)")
                good = False
            elif day in seen:
                self.add(here, f"{_echo(day)} is listed twice; remove one")
                good = False
            else:
                seen.append(day)
        return [d for d in seen if d != LAST] if good else None

    def between(self, value: Any, path: str) -> None:
        if not self.obj(value, path, "\"between\""):
            return
        self.unknown_keys(value, path, ("from", "to"))
        for key in ("from", "to"):
            if key not in value:
                self.add(_join(path, key), f"missing \"{key}\"; give both ends, e.g. "
                         "{\"from\": \"12-01\", \"to\": \"01-06\"} (inclusive, no year, may wrap over new year)")
                continue
            try:
                parse_mmdd(value[key])
            except ValueError as exc:
                self.add(_join(path, key), str(exc))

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

    def comparison(self, item: dict, path: str, allowed: tuple, variable: bool = False) -> None:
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
                self.add(here, "changes must be true (\"changes\": true); "
                               "to compare a value use becomes, above, below, at_least or at_most")
        elif key in NUMERIC_COMPARISONS:
            self.number(value, here, f"{key} value")
        elif key in LIST_COMPARISONS:
            self.value_list(value, here, key, variable)
        else:
            self.scalar(value, here, key, variable)

    def scalar(self, value: Any, here: str, key: str, variable: bool) -> None:
        """One value to compare with: a string on a variable, a string, number or true/false on a device state."""
        if variable:
            if not isinstance(value, str):
                self.add(here, f"{key} value on a variable must be a string, because Indigo variables hold text; "
                               f"quote it, e.g. \"true\" or \"5\", got {_describe(value)}")
        elif _is_numeric_type(value) and not _is_number(value):
            self.add(here, f"{key} value must be a finite number, got {_echo(value)}")
        elif not _is_scalar(value):
            self.add(here, f"{key} value must be a string, number or true/false, got {_describe(value)}")

    def value_list(self, value: Any, here: str, key: str, variable: bool) -> None:
        """`one_of` / `not_one_of`: 1 to MAX_LIST_VALUES values, each as for `equals`, none twice (by the equality of
        `equals`: 1 and 1.0 are the same value, 1 and true are not)."""
        if not isinstance(value, list):
            self.add(here, f"{key} must be a list of 1 to {MAX_LIST_VALUES} values, got {_describe(value)}; "
                           "for one value use equals or not_equals")
            return
        if not value:
            self.add(here, f"{key} must not be empty; give 1 to {MAX_LIST_VALUES} values")
            return
        if len(value) > MAX_LIST_VALUES:
            self.add(here, f"{key} has {len(value)} values; at most {MAX_LIST_VALUES} are allowed")
            return  # an oversized list is one problem; its entries are not walked
        first: dict = {}
        for i, one in enumerate(value):
            there = f"{here}[{i}]"
            before = len(self.problems)
            self.scalar(one, there, key, variable)
            if len(self.problems) != before:
                continue
            same = (type(one) is bool, one)  # True and 1 are equal in Python but are not the same value here
            if same in first:
                self.add(there, f"duplicate value {_echo(one)} (the same as {key}[{first[same]}]); "
                                "list each value once")
            else:
                first[same] = i

    # ---- top level -------------------------------------------------------

    def spec(self, data: Any, file_stem: Optional[str]) -> None:
        if not isinstance(data, dict):
            self.add(ROOT, f"a spec must be a JSON object, got {_type_name(data)}")
            return
        self.unknown_keys(data, "", ("id", "name", "description", "when", "if", "unless", "then", "mode"))
        self.spec_id(data, file_stem)
        if "name" not in data:
            self.add("name", "missing \"name\"; give the automation a short human-readable name")
        else:
            self.string(data["name"], "name", "name")
        if "description" in data:
            self.string(data["description"], "description", "description", non_empty=False)
        if "mode" in data and data["mode"] not in MODES:
            self.add("mode", f"mode must be one of: {', '.join(MODES)}; got {_describe(data['mode'])}")
        self.section(data, "when", True, self.when_item)
        self.section(data, "if", False, lambda item, path: self.condition(item, path, 0))
        if "unless" in data:  # present, so it must be a non-empty list: an empty one would say nothing
            self.section(data, "unless", True, lambda item, path: self.condition(item, path, 0))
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
            self.add("id", "missing \"id\"; use lowercase letters, digits and single dashes, "
                           "e.g. \"porch-light-evening\"")
            return
        value = data["id"]
        if not isinstance(value, str) or not _ID_RE.fullmatch(value):
            self.add("id", "id must be lowercase letters, digits and single dashes "
                           f"(no leading, trailing or doubled dash), got {_describe(value)}")
        elif file_stem is not None and value != file_stem:
            self.add("id", f"id {value!r} must equal the file name without .json ({file_stem!r}); "
                           "rename the file or change the id")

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
            self.comparison(item, path, WHEN_COMPARISONS, variable=True)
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

    def condition(self, item: Any, path: str, depth: int) -> None:
        what = "an \"unless\" item" if path.startswith("unless[") else "an \"if\" item"
        if not self.obj(item, path, what):
            return
        if "after" in item and "before" in item:
            kind = "window"
        else:
            kind = self.kind_of(item, path, ("device", "variable", "after", "before", "sun", "calendar") + _GROUPS, what)
        if kind in _GROUPS and depth >= MAX_IF_DEPTH:
            self.add(path, f"conditions are nested too deeply; any / all / not may nest at most {MAX_IF_DEPTH} "
                           "levels. Flatten the conditions or split this into two automations")
            return
        if kind == "device":
            self.unknown_keys(item, path, ("device", "state") + IF_COMPARISONS)
            self.device_state(item, path, IF_COMPARISONS, with_for=False)
        elif kind == "variable":
            self.unknown_keys(item, path, ("variable",) + IF_COMPARISONS)
            self.ref(item["variable"], _join(path, "variable"), "variable")
            self.comparison(item, path, IF_COMPARISONS, variable=True)
        elif kind in ("after", "before", "window"):
            self.unknown_keys(item, path, ("after", "before"))
            valid = [self.time(item[key], _join(path, key)) for key in ("after", "before") if key in item]
            if kind == "window" and all(valid) and item["after"] == item["before"]:
                self.add(path, f"after and before are both {_echo(item['after'])}, so the window would be empty; "
                               "use different times (a window whose after is later than its before wraps "
                               "past midnight)")
        elif kind == "sun":
            self.unknown_keys(item, path, ("sun",))
            if item["sun"] not in SUN_VALUES:
                self.add(_join(path, "sun"),
                         f"sun must be one of: {', '.join(SUN_VALUES)}; got {_describe(item['sun'])}")
        elif kind == "calendar":
            self.unknown_keys(item, path, ("calendar",))
            self.calendar(item["calendar"], _join(path, "calendar"))
        elif kind in ("any", "all"):
            self.unknown_keys(item, path, (kind,))
            here = _join(path, kind)
            if self.list_of(item[kind], here, f"\"{kind}\"", non_empty=True):
                for i, sub in enumerate(item[kind]):
                    self.condition(sub, f"{here}[{i}]", depth + 1)
        elif kind == "not":
            self.unknown_keys(item, path, ("not",))
            self.condition(item["not"], _join(path, "not"), depth + 1)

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
                self.add(_join(path, "set"),
                         "a variable step needs \"set\": a string, e.g. {\"variable\": {...}, \"set\": \"true\"}")
            elif not isinstance(item["set"], str):
                self.add(_join(path, "set"),
                         f"set must be a string (Indigo variables hold text), got {_describe(item['set'])}")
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
            self.setpoint(value, here, key)

    def setpoint(self, value: Any, path: str, key: str) -> None:
        """Whole numbers only, for now: Indigo documents the value as an integer and a fraction is untried."""
        if _is_number(value) and float(value) == int(value):
            return
        if _is_numeric_type(value) and not _is_number(value):
            self.add(path, f"{key} must be a finite number, got {_echo(value)}")
        elif _is_numeric_type(value):
            self.add(path, f"{key} must be a whole number: Indigo documents a setpoint as an integer, and a "
                           f"fractional one has not been tried on a server; got {_echo(value)}")
        else:
            self.add(path, f"{key} must be a whole number, got {_describe(value)}")

    def props_value(self, value: Any, path: str, depth: int = 0) -> None:
        """What `indigo.Dict` accepts: bool, int, float, str, and lists or objects of those; never null."""
        if depth > MAX_PROPS_DEPTH:
            self.add(path, f"props are nested too deeply (more than {MAX_PROPS_DEPTH} levels)")
        elif isinstance(value, dict):
            for key, inner in value.items():
                here = _join(path, str(key))
                if not _DICT_KEY_RE.fullmatch(key) or key[:3].lower() == "xml":
                    self.add(here, f"{_clip(repr(key))} is not a usable props key: Indigo needs ASCII with no "
                                   "spaces, starting with a letter and not with \"xml\"")
                self.props_value(inner, here, depth + 1)
        elif isinstance(value, list):
            for i, inner in enumerate(value):
                self.props_value(inner, f"{path}[{i}]", depth + 1)
        elif value is None:
            self.add(path, "props cannot hold null: Indigo containers accept only booleans, numbers, strings, "
                           "lists and objects")
        elif _is_numeric_type(value) and not _is_number(value):
            self.add(path, f"props numbers must be finite, got {_echo(value)}")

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
        if "props" in value:
            if not isinstance(value["props"], dict):
                self.add(_join(path, "props"), f"props must be an object, got {_type_name(value['props'])}")
            else:
                self.props_value(value["props"], _join(path, "props"))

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
                    self.add(here, "via must not be an empty list; name one or more routes, "
                                   "or leave via out for the default")
                for i, route in enumerate(via):
                    self.string(route, f"{here}[{i}]", "route name")
            else:
                self.string(via, here, "via (a route name, or a non-empty list of route names)")


def _join(path: str, key: str) -> str:
    return f"{path}.{key}" if path else key


def validate_spec(data: Any, file_stem: Optional[str] = None) -> list:
    """Return every structural problem in a parsed spec (empty list means valid).

    `file_stem` is the file name without `.json` when the spec was loaded from
    a file; the spec's `id` must then equal it.
    """
    checker = _Checker()
    checker.spec(data, file_stem)
    return checker.problems


def validate_spec_text(text: Any, file_stem: Optional[str] = None) -> list:
    """Parse JSON text and validate it; bad JSON (or non-text input) is reported as a problem.

    A duplicate key anywhere in the document is reported at document level, not
    at the path of the object that holds it.
    """
    if not isinstance(text, str):
        return [Problem(ROOT, f"a spec must be given as JSON text, got {_type_name(text)}", "invalid_json")]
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
    except RecursionError:
        return [Problem(ROOT, "not valid JSON: it is nested too deeply to read", "invalid_json")]
    except ValueError as exc:  # json.JSONDecodeError is a ValueError
        return [Problem(ROOT, f"not valid JSON: {_clip(str(exc))}", "invalid_json")]
    problems = [Problem(ROOT, f"duplicate key {_clip(repr(key))} in a JSON object; "
                              "the later value would silently win, so remove one")
                for key in duplicates]
    return problems + validate_spec(data, file_stem)
