"""Dry-run of one automation: what it watches, what its conditions say and what it would do (pure, no `indigo`).

Nothing here acts. The conditions are evaluated by the engine's own `engine_conditions.evaluate`, against an
`ExplainWorld` that can only read: it has no `execute`, and the `then` steps are only described. The `when`
items are looked at through fresh trigger objects (never the engine's, so no baseline, timer or trace is touched),
and nothing they hold is changed after they are made.

Triggers are edge based: a `when` item fires when a value changes or crosses its comparison, never because the
value is at some level. So a `when` is never reported as firing now; it is reported with what it reads, and what
change would fire it.
"""

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, NamedTuple, Optional

from describe import describe_step  # noqa: F401  (the one wording of a step; explain shows it with ids)
from engine_conditions import FALSE, TRUE, UNKNOWN, UNLESS_MARK, conditions_of, evaluate, resolve_time
from engine_trace import plain, safe_repr
from engine_triggers import ValueTrigger, make_trigger
from engine_world import reason_of
from spec_validation import calendar_holds, parse_time

LIVE, ASSUMED, UNREADABLE = "live", "assumed", "unreadable"
MAX_ASSUME_CHARS = 64 * 1024
MAX_ASSUME_ENTRIES = 200
MAX_AT_CHARS = 64
MAX_VALUE_CHARS = 500  # the longest value echoed in a reply; longer ones are cut and say so
CALENDAR_SEARCH_DAYS = 366  # how far ahead the next calendar-matching time is looked for
NEXT_FIRE_ANCHORS = (-1, 0, 1, 2)  # an offset of up to 12 hours can move an occurrence a day either way
_ECHO = 200

_AT = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})[T ]([0-9]{2}):([0-9]{2})(?::([0-9]{2}))?(Z|[+-][0-9]{2}:[0-9]{2})?")
_CLOCK = re.compile(r"([0-9]{2}):([0-9]{2})")


# -- inputs given by the caller -----------------------------------------------------------------------------


def parse_at(text: str, today: datetime) -> datetime:
    """The hypothetical clock as naive local time. Raises ValueError saying what is wrong.

    Accepts `YYYY-MM-DDTHH:MM[:SS]` (a space may replace the T; a UTC offset or Z is converted to local time) and
    `HH:MM`, which is that time today. A date alone is refused: it would silently mean midnight. A local time that
    does not exist (the hour skipped when clocks go forward) is refused. One that happens twice (when clocks go
    back) is taken as its first occurrence.
    """
    if len(text) > MAX_AT_CHARS:
        raise ValueError(f"prop 'at' is {len(text)} characters long; use a date and time such as "
                         "'2026-12-07T23:00', or 'HH:MM' for a time today")
    text = text.strip()
    clock = _CLOCK.fullmatch(text)
    full = _AT.fullmatch(text)
    try:
        if clock:
            return _existing(today.replace(hour=int(clock.group(1)), minute=int(clock.group(2)), second=0,
                                           microsecond=0), text)
        if full:
            year, month, day, hour, minute = (int(g) for g in full.groups()[:5])
            moment = datetime(year, month, day, hour, minute, int(full.group(6) or 0))
            zone = full.group(7)
            if not zone:
                return _existing(moment, text)
            hours, minutes = (0, 0) if zone == "Z" else (int(zone[1:3]), int(zone[4:6]))
            if minutes > 59:
                raise ValueError(f"the offset {zone} has {minutes} minutes")
            offset = timedelta(hours=hours, minutes=minutes) * (-1 if zone[0] == "-" else 1)
            return moment.replace(tzinfo=timezone(offset)).astimezone().replace(tzinfo=None)
    except (ValueError, OverflowError, OSError) as exc:
        raise ValueError(f"prop 'at' {_clip(text)!r} is not a real date and time ({exc}); use a date and time such "
                         "as '2026-12-07T23:00', or 'HH:MM' for a time today") from None
    raise ValueError(f"prop 'at' {_clip(text)!r} is not a date and time; use 'YYYY-MM-DDTHH:MM' (local time, "
                     "for example '2026-12-07T23:00'), or 'HH:MM' for a time today")


def _existing(moment: datetime, text: str) -> datetime:
    """`moment` if that local time exists. A time in the hour skipped when clocks go forward does not."""
    if moment.astimezone().replace(tzinfo=None) != moment:
        raise ValueError(f"prop 'at' {_clip(text)!r} does not exist in local time (the clocks go forward over it); "
                         "give a time just before or after")
    return moment


class Assumed(NamedTuple):
    devices: dict  # (device id, state) -> value
    variables: dict  # variable id -> text
    count: int
    paths: dict  # ("device", id, state) or ("variable", id) -> "assume.devices[0]", for messages


NOTHING_ASSUMED = Assumed({}, {}, 0, {})


def _ref_id(ref: Any, path: str) -> int:
    if not isinstance(ref, dict) or set(ref) - {"id", "name"} or "id" not in ref:
        raise ValueError(f"{path} must be {{\"id\": <whole number>, \"name\": \"<name>\"}} (name is optional)")
    ident = ref["id"]
    if isinstance(ident, bool) or not isinstance(ident, int) or ident < 1:
        raise ValueError(f"{path}.id must be a positive whole number, got {_clip(json.dumps(ident, default=str))}")
    if "name" in ref and not isinstance(ref["name"], str):
        raise ValueError(f"{path}.name must be text when given")
    return ident


def _only_keys(entry: Any, path: str, allowed: set) -> None:
    if not isinstance(entry, dict):
        raise ValueError(f"{path} must be an object")
    extra = sorted(set(entry) - allowed)
    if extra:
        raise ValueError(f"{path} has unknown key {extra[0]!r}; allowed here: {', '.join(sorted(allowed))}")


def parse_assume(text: str) -> Assumed:
    """The hypothetical values from the `assume` prop. Raises ValueError with the path of the first problem.

    Shape: {"devices": [{"device": {"id": 5, "name": "Lamp"}, "state": "onState", "value": true}],
            "variables": [{"variable": {"id": 9, "name": "flag"}, "value": "yes"}]}
    The id is authoritative; a name is accepted (it mirrors the spec) but never checked or used.
    """
    if len(text) > MAX_ASSUME_CHARS:
        raise ValueError(f"prop 'assume' is {len(text)} characters long and the limit is {MAX_ASSUME_CHARS}")
    try:
        data = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"prop 'assume' is not valid JSON: {_clip(str(exc))}") from None
    _only_keys(data, "assume", {"devices", "variables"})
    devices: dict = {}
    variables: dict = {}
    paths: dict = {}
    for i, entry in enumerate(_listed(data, "devices")):
        path = f"assume.devices[{i}]"
        _only_keys(entry, path, {"device", "state", "value"})
        for key in ("device", "state", "value"):
            if key not in entry:
                raise ValueError(f"{path} needs the key {key!r}")
        ident = _ref_id(entry["device"], f"{path}.device")
        state = entry["state"]
        if not isinstance(state, str) or not state.strip():
            raise ValueError(f"{path}.state must be non-empty text")
        value = entry["value"]
        if not _scalar(value):
            raise ValueError(f"{path}.value must be text, a finite number or true/false, got "
                             f"{_clip(json.dumps(value, default=str))}")
        if (ident, state) in devices:
            raise ValueError(f"{path} assumes device {ident} state {state!r} a second time")
        devices[(ident, state)] = value
        paths[("device", ident, state)] = path
    for i, entry in enumerate(_listed(data, "variables")):
        path = f"assume.variables[{i}]"
        _only_keys(entry, path, {"variable", "value"})
        for key in ("variable", "value"):
            if key not in entry:
                raise ValueError(f"{path} needs the key {key!r}")
        ident = _ref_id(entry["variable"], f"{path}.variable")
        if not isinstance(entry["value"], str):
            raise ValueError(f"{path}.value must be text: Indigo variables hold text, so write \"5\", not 5")
        if ident in variables:
            raise ValueError(f"{path} assumes variable {ident} a second time")
        variables[ident] = entry["value"]
        paths[("variable", ident)] = path
    if not devices and not variables:
        raise ValueError("prop 'assume' lists no values; leave the prop out to use live values only")
    if len(devices) + len(variables) > MAX_ASSUME_ENTRIES:
        raise ValueError(f"prop 'assume' lists more than {MAX_ASSUME_ENTRIES} values")
    return Assumed(devices, variables, len(devices) + len(variables), paths)


def _listed(data: dict, key: str) -> list:
    value = data.get(key, [])
    if not isinstance(value, list):
        raise ValueError(f"assume.{key} must be a list")
    return value


def _scalar(value: Any) -> bool:
    if isinstance(value, (str, bool)):
        return True
    if isinstance(value, (int, float)):
        try:
            return value == value and abs(value) != float("inf")
        except OverflowError:
            return False
    return False


# -- the world the dry-run reads ------------------------------------------------------------------------------


class ExplainWorld:
    """Reads for the engine's condition evaluation: assumed values first, then the live reader.

    There is no `execute` here, so nothing can be commanded through it. It remembers every read (`reads`: where
    the value came from, the value or the reason it could not be read) and every sun time asked for.
    """

    def __init__(self, live, assumed: Assumed = NOTHING_ASSUMED):
        self._live = live
        self._assumed = assumed
        self.reads: dict = {}  # ("device", id, state) or ("variable", id) -> (source, value, reason)
        self.sun: dict = {}  # date -> (source, (sunrise, sunset) or None, reason)
        self._memo: dict = {}  # key -> (True, value) or (False, exception): one read per value per call
        self.kind_problems: list = []  # assumed values of another kind than the live value, as sentences
        self.untyped: list = []  # (path, why) assumed values whose kind could not be checked

    def _check_kind(self, key: tuple, value, live_read) -> None:
        """An assumed value must be of the kind (boolean, number, text) the live value is, or a comparison on it
        would be a confident answer about a value the device never has."""
        path = self._assumed.paths[key]
        try:
            live = live_read()
        except Exception as exc:  # cannot be compared: accepted, and the reply says its kind went unchecked
            self.untyped.append((path, reason_of(exc)))
            return
        if _kind(live) != _kind(value):
            self.kind_problems.append(f"{path}: assumed {_kind(value)} {json.dumps(value)} but {_what(key)} reads as "
                                      f"{_kind(live)} now; give a value of the same kind")

    def _read(self, key: tuple, assumed: dict, assumed_key, live_read):
        """The first read of a value is kept for the whole call, so a `when` and an `if` on the same value agree."""
        if key not in self._memo:
            try:
                self._memo[key] = (True, self._first_read(key, assumed, assumed_key, live_read))
            except Exception as exc:  # any failure to read is kept and raised again: "cannot read", as in the engine,
                self._memo[key] = (False, exc)  # which errs toward not acting rather than guessing a value
        ok, value = self._memo[key]
        if ok:
            return value
        raise value

    def _first_read(self, key: tuple, assumed: dict, assumed_key, live_read):
        if assumed_key in assumed:
            value = assumed[assumed_key]
            self.reads[key] = (ASSUMED, value, "")
            self._check_kind(key, value, live_read)
            return value
        try:
            value = live_read()
        except Exception as exc:  # recorded and re-raised: the engine's evaluation turns it into "unknown"
            self.reads[key] = (UNREADABLE, None, reason_of(exc))
            raise
        self.reads[key] = (LIVE, value, "")
        return value

    def read_device_state(self, device_id: int, state: str):
        return self._read(("device", device_id, state), self._assumed.devices, (device_id, state),
                          lambda: self._live.read_device_state(device_id, state))

    def read_variable(self, variable_id: int):
        return self._read(("variable", variable_id), self._assumed.variables, variable_id,
                          lambda: self._live.read_variable(variable_id))

    def sun_times(self, day):
        try:
            times = self._live.sun_times(day)
        except Exception as exc:
            self.sun[day] = (UNREADABLE, None, reason_of(exc))
            raise
        self.sun[day] = (LIVE, times, "")
        return times

    def unused_assumptions(self) -> list:
        """What the caller assumed that nothing read, as text lines: usually a wrong id or state name."""
        out = []
        for (device_id, state) in self._assumed.devices:
            key = ("device", device_id, state)
            if self.reads.get(key, (None,))[0] != ASSUMED:
                out.append(f"{self._assumed.paths[key]}: device {device_id} state {state!r} was assumed, but this "
                           "automation never reads it")
        for variable_id in self._assumed.variables:
            key = ("variable", variable_id)
            if self.reads.get(key, (None,))[0] != ASSUMED:
                out.append(f"{self._assumed.paths[key]}: variable {variable_id} was assumed, but this automation "
                           "never reads it")
        return out


def shown(value: Any) -> Any:
    """A value as the reply carries it: plain JSON data, and cut (visibly) when its JSON is long.

    Only what is echoed is cut. The comparison has already been made on the whole value.
    """
    data = plain(value)
    text = json.dumps(data, allow_nan=False)
    if len(text) <= MAX_VALUE_CHARS:
        return data
    return f"{text[:MAX_VALUE_CHARS]}...[truncated: the first {MAX_VALUE_CHARS} of {len(text)} characters of the JSON]"


def _kind(value) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    return "text" if isinstance(value, str) else type(value).__name__


def _what(key: tuple) -> str:
    return f"device {key[1]} state {key[2]!r}" if key[0] == "device" else f"variable {key[1]}"


def live_values_used(world: ExplainWorld) -> bool:
    """True when a device or variable value in this explanation was read now, not assumed."""
    return any(source == LIVE for source, _, _ in world.reads.values())


# -- describing -------------------------------------------------------------------------------------------------


def _clip(text: str) -> str:
    return text if len(text) <= _ECHO else text[:_ECHO] + "..."


def _fires_on(trig: ValueTrigger) -> str:
    t, op = json.dumps(plain(trig.target)), trig.op  # as JSON: true, 50, "on"
    if op == "becomes":
        edge = f"the value changing from something other than {t} to {t}"
    elif op == "changes":
        edge = "the value changing to a different value"
    else:
        words = {"above": ("at or below", "above"), "below": ("at or above", "below"),
                 "at_least": ("below", "at or above"), "at_most": ("above", "at or below")}[op]
        edge = f"the value crossing from {words[0]} {t} to {words[1]} {t}"
    if trig.hold is not None:
        after = ("no further change for" if op == "changes" else "staying that way for")
        edge += f", then {after} {trig.item['for']} (the engine reads the value again before firing)"
    return f"fires on {edge}; the value being at some level does not fire it"


def _value_when(trig: ValueTrigger, world: ExplainWorld, out: dict) -> None:
    out.update(watches=_clip(trig.label()), comparison=trig.op, target=shown(trig.target),
               forDuration=trig.item.get("for", ""), fires=_fires_on(trig), holdsNow="unknown")
    try:
        value = trig.read(world)
    except Exception as exc:  # any failure to read is "cannot read", as in the engine: it errs toward not acting
        out.update(source=UNREADABLE, value=None, reason=f"cannot read: {reason_of(exc)}")
        out["note"] = "its value cannot be read, so nothing can be said about whether it holds"
        return
    out.update(source=world.reads[_key(trig)][0], value=shown(value), reason="")
    if trig.op == "changes":
        out["holdsNow"] = "not applicable"
        return
    if not trig.usable(value):
        out["reason"] = (f"value {_clip(safe_repr(value))} is not a number, so the engine ignores it for this "
                         "comparison")
        return
    holds = trig.holds(value)
    out["holdsNow"] = TRUE if holds else FALSE
    if holds and trig.hold is None:
        out["note"] = "it already holds, so it fires only after the value stops holding and then holds again"
    elif holds:
        out["note"] = ("it already holds. The engine starts timing a hold when the value starts to hold and fires "
                       "when the hold ends with no further change, so it may already be timing it (engine state, "
                       "which explain does not read) and may fire without any further change")


def _key(trig: ValueTrigger) -> tuple:
    return ("device", *trig.key) if trig.kind == "device" else ("variable", trig.key)


def _only_past(tod, day, at: datetime) -> bool:
    """True when an occurrence anchored on `day` cannot be after `at`, whatever the unread sun time was."""
    return datetime.combine(day + timedelta(days=1), datetime.min.time()) + timedelta(seconds=tod.offset_seconds) <= at


def _has_calendar(item: Any) -> bool:
    if isinstance(item, dict):
        return "calendar" in item or any(_has_calendar(v) for v in item.values())
    return isinstance(item, list) and any(_has_calendar(v) for v in item)


def _plain_calendars(items: list, out: list, others: list) -> bool:
    """Collect the calendar items that must all hold (the top level and plain `all` groups); `others` gets one entry
    for each other condition met on the way. False when a calendar item sits inside an `any` or a `not`, where this
    cannot be worked out simply."""
    for item in items:
        if "calendar" in item:
            out.append(item["calendar"])
        elif "all" in item:
            if not _plain_calendars(item["all"], out, others):
                return False
        elif _has_calendar(item):
            return False
        else:
            others.append(item)
    return True


def _next_calendar_fire(tod, world: ExplainWorld, at: datetime, calendars: list) -> tuple:
    """(iso time, reason): the next occurrence after `at` on a date where every calendar item holds.

    The date of the occurrence itself is what counts: the engine judges a calendar condition of a time firing on the
    date the time was due, however late it handles it. It looks at most CALENDAR_SEARCH_DAYS days ahead. A sun time is
    read only for days that could match.
    """
    start = at.date()
    for k in range(-1, CALENDAR_SEARCH_DAYS + 1):
        anchor = start + timedelta(days=k)
        near = [anchor + timedelta(days=d) for d in ((0,) if tod.anchor == "clock" else (-1, 0, 1))]
        if not any(all(calendar_holds(c, d) for c in calendars) for d in near):
            continue
        try:
            occurrence = resolve_time(tod, world, at, anchor)
            if occurrence > at and all(calendar_holds(c, occurrence.date()) for c in calendars):
                return occurrence.isoformat(), ""
        except Exception as exc:
            if _only_past(tod, anchor, at):
                continue
            return "", f"cannot work out the time for {anchor.isoformat()}: {reason_of(exc)}"
    return "", f"none in the next {CALENDAR_SEARCH_DAYS} days after {at.date().isoformat()}; it may hold later"


def _calendar_fire(tod, world: ExplainWorld, at: datetime, if_items: list, silenced: str, out: dict) -> None:
    out.update(nextCalendarFire="", nextCalendarFireReason="")
    calendars: list = []
    others: list = []
    if silenced:
        out["nextCalendarFireReason"] = f"the automation is {silenced}, so nothing fires it"
    elif not _has_calendar(if_items):
        out["nextCalendarFireReason"] = "there is no calendar condition in if"
    elif not _plain_calendars(if_items, calendars, others):
        in_unless = any(i.get(UNLESS_MARK) and _has_calendar(i) for i in if_items)
        elsewhere = not _plain_calendars([i for i in if_items if not i.get(UNLESS_MARK)], [], [])
        where = ("inside any or not, and one in unless," if in_unless and elsewhere else "in unless," if in_unless
                 else "inside any or not,")
        out["nextCalendarFireReason"] = (f"a calendar condition sits {where} so the next matching time is "
                                         "not worked out; nextFire is the next occurrence only")
    else:
        out["nextCalendarFire"], out["nextCalendarFireReason"] = _next_calendar_fire(tod, world, at, calendars)
        if others:
            out["nextCalendarFireReason"] = " ".join(filter(None, [
                out["nextCalendarFireReason"] + ";" if out["nextCalendarFireReason"] else "",
                "this allows for the calendar conditions only; the other conditions in "
                + ("if and unless" if any(i.get(UNLESS_MARK) for i in if_items) else "if")
                + " are judged when it fires"]))


def _time_when(item: dict, world: ExplainWorld, at: datetime, out: dict, silenced: str, if_items: list) -> None:
    tod = parse_time(item["time"])
    out.update(watches=f"the time of day {item['time']}", nextFire="", reason="",
               fires="fires once a day at that time, if the plugin is running and sees it within 15 minutes of it; "
                     "a time that passed while the plugin was not running does not fire later")
    _calendar_fire(tod, world, at, if_items, silenced, out)
    if silenced:
        out["reason"] = f"the automation is {silenced}, so nothing fires it and there is no next time"
        return
    today = at.date()
    unread = None
    for offset in NEXT_FIRE_ANCHORS:
        day = today + timedelta(days=offset)
        try:
            occurrence = resolve_time(tod, world, at, day)
            if occurrence > at:
                out["nextFire"] = occurrence.isoformat()
                break
        except Exception as exc:
            if _only_past(tod, day, at):
                continue  # whatever it was, it was before `at`: it cannot be the next time
            unread = f"cannot work out the time for {day.isoformat()}: {reason_of(exc)}"
            break  # a later day could be after this one, which could still matter: do not guess
    if not out["nextFire"] and unread:
        out["reason"] = unread
    elif not out["nextFire"]:
        out["reason"] = "no occurrence was found in the next days"


def _when(index: int, item: dict, world: ExplainWorld, at: datetime, silenced: str, if_items: list) -> dict:
    trig = make_trigger(index, item, at)
    out = {"index": index, "kind": trig.kind, "edgeTriggered": True}
    if isinstance(trig, ValueTrigger):
        _value_when(trig, world, out)
    elif trig.kind == "time":
        _time_when(item, world, at, out, silenced, if_items)
    else:
        out.update(watches=f"every {item['every']}", nextFire="", reason="",
                   fires=f"fires every {item['every']}, counted from when the automation was loaded; the position "
                         "in that cycle is engine state, which explain does not read, so no next time is given")
    return out


# -- the condition tree -------------------------------------------------------------------------------------------


def _children(item: dict):
    for key in ("all", "any"):
        if key in item:
            return item[key]
    return [item["not"]] if "not" in item else None


def _tree(node: dict, item: dict, path: str, world: ExplainWorld, names: dict, top: bool = False,
          unless_level: int = 0) -> dict:
    """The engine's node for `item`, with its path and where its value came from. The tree mirrors the spec. The
    `not` built from `unless` (and the `any` under it) is at path `unless`, and its members at `unless[0]`, ..."""
    if item.get(UNLESS_MARK):  # level 1 is the marked `not`, level 2 the `any` directly under it
        path, unless_level = "unless", 1
    out = {"path": path, "kind": node["kind"], "verdict": node["verdict"]}
    if node.get(UNLESS_MARK):
        out[UNLESS_MARK] = True
    for key in ("detail", "reason"):
        if key in node:
            out[key] = _clip(node[key])
    if "observed" in node:
        out["observed"] = shown(node["observed"])
    kids = _children(item)
    if kids is not None:
        label = next(k for k in ("all", "any", "not") if k in item)
        base = path if top or unless_level else f"{path}.{label}"
        out["children"] = [_tree(n, i, base if label == "not" and not top else f"{base}[{j}]", world, names,
                                 unless_level=2 if unless_level == 1 else 0)
                           for j, (n, i) in enumerate(zip(node["children"], kids))]
        return out
    if "device" in item:
        key = ("device", item["device"]["id"], item["state"])
        names[key] = item["device"]["name"]
    elif "variable" in item:
        key = ("variable", item["variable"]["id"])
        names[key] = item["variable"]["name"]
    else:
        sun = "sun" in item or any(str(item.get(k, "")).startswith(("sunrise", "sunset")) for k in ("after", "before"))
        out["source"] = ("unreadable" if node["verdict"] == UNKNOWN else "sun_times") if sun else "clock"
        return out
    out["source"] = world.reads[key][0] if key in world.reads else UNREADABLE
    return out


def _inputs(spec: dict, world: ExplainWorld, names: dict) -> list:
    for item in spec["when"]:
        if "device" in item:
            names[("device", item["device"]["id"], item["state"])] = item["device"]["name"]
        elif "variable" in item:
            names[("variable", item["variable"]["id"])] = item["variable"]["name"]
    out = []
    for key, (source, value, reason) in world.reads.items():
        device = key[0] == "device"
        out.append({"kind": key[0], "id": key[1], "name": names.get(key, ""), "state": key[2] if device else "",
                    "source": source, "valueJson": json.dumps(shown(value), allow_nan=False) if source != UNREADABLE
                    else "", "reason": reason})
    for day, (source, times, reason) in sorted(world.sun.items()):
        out.append({"kind": "sun", "id": 0, "name": day.isoformat(), "state": "", "source": source,
                    "valueJson": json.dumps([t.isoformat() for t in times]) if times else "", "reason": reason})
    return out


# -- the whole thing ------------------------------------------------------------------------------------------------


SWITCH_WORDS = {"off": ("switched_off", "switched off"), "waiting": ("waiting", "waiting to be switched on"),
                "problem": ("problem", "in a problem state (its device or spec is wrong)"),
                "none": ("no_device", "without a device")}


def explain(spec: dict, world: ExplainWorld, at: datetime, tripped: bool,
            switch: Optional[str] = None, action_names=None) -> dict:
    """The payload of the explain action for a structurally valid `spec`. Reads only; acts on nothing.

    `switch` is the state of the rule's Indigo device (on, off, waiting, problem, none) for a loaded rule, None for a
    spec that is not loaded. A rule that is not on does not run, whatever its conditions say.
    """
    held = SWITCH_WORDS.get(switch or "on")
    silenced = ("tripped" if tripped else held[1] if held else "")
    items = conditions_of(spec)  # `if`, then what `unless` means, so the dry run judges it the way a run does
    whens = [_when(i, item, world, at, silenced, items) for i, item in enumerate(spec["when"])]
    verdict, tree = evaluate(items, world, at)
    names: dict = {}
    conditions = _tree(tree, {"all": items}, "if", world, names, top=True)
    steps = spec["then"]
    would_act = verdict == TRUE and not tripped and not held
    if tripped:
        outcome, why = "tripped", ("The runaway breaker has stopped this automation until it is loaded again, so "
                                  "it would not act.")
    elif held:
        outcome, why = held[0], (f"The automation is {held[1]}, so it does not run, whatever its conditions say "
                                 f"(they would be {verdict} at {at.isoformat()}). Switch its device on to let it run.")
    else:
        outcome = {TRUE: "would_run", FALSE: "conditions_false", UNKNOWN: "conditions_unknown"}[verdict]
        ending = {TRUE: f"so its {len(steps)} step{'s' if len(steps) != 1 else ''} would run, in order",
                  FALSE: "so it would not act",
                  UNKNOWN: "so it would not act (an unknown condition never passes)"}[verdict]
        why = (f"If one of its when clauses fired at {at.isoformat()}, its conditions would be {verdict}, {ending}. "
               "That is about the conditions only: whenJson says what would fire each when clause.")
        if switch == "on_no_device":
            why += (" It has no device yet, so there is no switch for it (it was running when devices arrived, so it "
                    "keeps running); making its device is being retried.")
    described = []
    for i, step in enumerate(steps):
        kind, text = describe_step(step, names=action_names)
        described.append({"index": i, "kind": kind, "description": text, "wouldRun": would_act})
    return {
        "verdict": verdict, "wouldAct": would_act, "outcome": outcome, "summary": why,
        "whenJson": json.dumps(whens, allow_nan=False), "conditionsJson": json.dumps(conditions, allow_nan=False),
        "stepsJson": json.dumps(described, allow_nan=False),
        "inputs": _inputs(spec, world, names), "unusedAssumptions": world.unused_assumptions(),
    }
