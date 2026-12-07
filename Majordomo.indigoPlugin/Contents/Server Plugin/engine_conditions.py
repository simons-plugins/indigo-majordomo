"""Three-valued evaluation of `if` items (pure Python, no `indigo`).

Every item gets a verdict, "true", "false" or "unknown", and the result is a
tree of nodes mirroring the spec so a trace can show each one. A value that
cannot be read, a number compared with text, or sun times that cannot be read
make an item "unknown", never "false".
"""

import math
import operator
from datetime import date, datetime, timedelta
from typing import Any, Optional

from engine_trace import plain, safe_repr
from engine_world import reason_of
from spec_validation import TimeOfDay, parse_time

TRUE, FALSE, UNKNOWN = "true", "false", "unknown"

NUMERIC_OPS = {"above": operator.gt, "below": operator.lt, "at_least": operator.ge, "at_most": operator.le}


def same_value(a: Any, b: Any) -> bool:
    """Equality that does not let True equal 1 or "5" equal 5. NaN equals NaN."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b or (a != a and b != b)
    return type(a) is type(b) and a == b


def as_number(value: Any, is_text: bool) -> Optional[float]:
    """The value as a number, or None. Variable text is parsed; a device state is taken as it comes."""
    if is_text:
        if not isinstance(value, str):
            return None
        try:
            number = float(value)
        except ValueError:
            return None
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        number = value
    else:
        return None
    try:
        return number if math.isfinite(number) else None
    except OverflowError:
        return None


def resolve_time(tod: TimeOfDay, world, now: datetime, day: Optional[date] = None) -> datetime:
    """The occurrence of a time on `day` (default: the day of `now`).

    A sun time raises (`CannotRead`) when the world cannot give it. Whatever the world returns is
    not checked here: a value of the wrong shape fails when the caller uses it, inside its guard.
    """
    day = day or now.date()
    if tod.anchor == "clock":
        return now.replace(year=day.year, month=day.month, day=day.day, hour=tod.hour, minute=tod.minute,
                           second=0, microsecond=0)
    sunrise, sunset = world.sun_times(day)
    return (sunrise if tod.anchor == "sunrise" else sunset) + timedelta(seconds=tod.offset_seconds)


def nominal_seconds(tod: TimeOfDay) -> int:
    """Where an end sits in the day, for ordering only: sunrise counts as 06:00 and sunset as 18:00."""
    if tod.anchor == "clock":
        return tod.hour * 3600 + tod.minute * 60
    return (6 if tod.anchor == "sunrise" else 18) * 3600 + tod.offset_seconds


def combine_all(verdicts: list) -> str:
    if FALSE in verdicts:
        return FALSE
    return UNKNOWN if UNKNOWN in verdicts else TRUE


def combine_any(verdicts: list) -> str:
    if TRUE in verdicts:
        return TRUE
    return UNKNOWN if UNKNOWN in verdicts else FALSE


def negate(verdict: str) -> str:
    return {TRUE: FALSE, FALSE: TRUE}.get(verdict, UNKNOWN)


def _ref(ref: dict) -> str:
    return f"{ref['name']} ({ref['id']})"


def _group(kind: str, children: list, combined: str) -> dict:
    node = {"kind": kind, "verdict": combined, "children": children}
    if combined == UNKNOWN:
        node["reason"] = "a condition inside is unknown"
    return node


def evaluate(items: list, world, now: datetime) -> tuple:
    """Evaluate a list of `if` items as an `all`. Returns (verdict, tree); no items is true."""
    if not items:
        return TRUE, {"kind": "all", "verdict": TRUE, "detail": "no conditions", "children": []}
    node = _all(items, world, now)
    return node["verdict"], node


def _all(items: list, world, now: datetime) -> dict:
    children = [_item(item, world, now) for item in items]
    verdicts = [c["verdict"] for c in children]
    return _group("all", children, combine_all(verdicts))


def _item(item: dict, world, now: datetime) -> dict:
    if "all" in item:
        return _all(item["all"], world, now)
    if "any" in item:
        children = [_item(child, world, now) for child in item["any"]]
        verdicts = [c["verdict"] for c in children]
        return _group("any", children, combine_any(verdicts))
    if "not" in item:
        child = _item(item["not"], world, now)
        return _group("not", [child], negate(child["verdict"]))
    if "sun" in item:
        return _sun(item["sun"], world, now)
    if "after" in item or "before" in item:
        return _window(item, world, now)
    return _value(item, world)


def _value(item: dict, world) -> dict:
    op = next(k for k in ("equals", "above", "below", "at_least", "at_most") if k in item)
    target = item[op]
    if "device" in item:
        label = f"device {_ref(item['device'])} state {item['state']} {op} {target!r}"
        read, is_text = (lambda: world.read_device_state(item["device"]["id"], item["state"])), False
        kind = "device"
    else:
        label = f"variable {_ref(item['variable'])} {op} {target!r}"
        read, is_text = (lambda: world.read_variable(item["variable"]["id"])), True
        kind = "variable"
    node = {"kind": kind, "detail": label}
    try:
        value = read()
    except Exception as exc:  # recorded in the trace as the reason; the item is unknown, not false
        node.update(verdict=UNKNOWN, reason=f"cannot read: {reason_of(exc)}")
        return node
    node["observed"] = plain(value)
    try:
        if op == "equals":
            node["verdict"] = TRUE if same_value(value, target) else FALSE
            return node
        number = as_number(value, is_text)
        if number is None:
            node.update(verdict=UNKNOWN, reason=f"value {safe_repr(value)} is not a number")
        else:
            node["verdict"] = TRUE if NUMERIC_OPS[op](number, target) else FALSE
    except Exception as exc:  # a value of a strange type that cannot be compared
        node.update(verdict=UNKNOWN, reason=f"cannot compare: {reason_of(exc)}")
    return node


def _sun(want: str, world, now: datetime) -> dict:
    node = {"kind": "sun", "detail": f"sun is {want}"}
    try:
        sunrise, sunset = world.sun_times(now.date())
        up = sunrise <= now < sunset
    except Exception as exc:  # unreadable, or a value that cannot be compared with `now`
        node.update(verdict=UNKNOWN, reason=f"cannot read sun times: {reason_of(exc)}")
        return node
    node["verdict"] = TRUE if up == (want == "up") else FALSE
    return node


def _occurrences(tod: TimeOfDay, world, now: datetime) -> list:
    """The occurrences anchored on yesterday, today and tomorrow (an offset can move one a day either way)."""
    return [resolve_time(tod, world, now, now.date() + timedelta(days=offset)) for offset in (-1, 0, 1)]


def _inside_overnight(after_tod: TimeOfDay, before_tod: TimeOfDay, world, now: datetime) -> bool:
    """Inside when the most recent `after` at or before `now` has no `before` between it and `now`."""
    starts = [occurrence for occurrence in _occurrences(after_tod, world, now) if occurrence <= now]
    if not starts:
        return False
    start = max(starts)
    return not any(start < end <= now for end in _occurrences(before_tod, world, now))


def _window(item: dict, world, now: datetime) -> dict:
    """`after` is inclusive, `before` exclusive.

    With both ends, whether it wraps past midnight is decided by the NOMINAL order of the ends (a clock time
    is itself, sunrise is 06:00 and sunset 18:00, each plus its offset), never by today's sun times. An
    overnight window is resolved on yesterday's, today's and tomorrow's occurrences of each end. A same-day
    window whose actual `after` is not before its actual `before` is empty that day.
    """
    node = {"kind": "window", "detail": " ".join(f"{k} {item[k]}" for k in ("after", "before") if k in item)}
    try:
        after_tod = parse_time(item["after"]) if "after" in item else None
        before_tod = parse_time(item["before"]) if "before" in item else None
        after = resolve_time(after_tod, world, now) if after_tod else None
        before = resolve_time(before_tod, world, now) if before_tod else None
        if after is None:
            inside = now < before
        elif before is None:
            inside = now >= after
        elif nominal_seconds(after_tod) > nominal_seconds(before_tod):  # wraps past midnight
            inside = _inside_overnight(after_tod, before_tod, world, now)
        elif after >= before:
            node.update(verdict=FALSE, detail=f"{node['detail']} (empty today: after {after.isoformat()} "
                                              f"is not before {before.isoformat()})")
            return node
        else:
            inside = after <= now < before
    except Exception as exc:  # unreadable sun times, or values that cannot be compared with `now`
        node.update(verdict=UNKNOWN, reason=f"cannot read sun times: {reason_of(exc)}")
        return node
    node["verdict"] = TRUE if inside else FALSE
    return node
