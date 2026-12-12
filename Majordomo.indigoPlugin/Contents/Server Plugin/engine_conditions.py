"""Three-valued evaluation of `if` items (pure Python, no `indigo`).

Every item gets a verdict, "true", "false" or "unknown", and the result is a
tree of nodes mirroring the spec so a trace can show each one. A value that
cannot be read, a number compared with text, or sun times that cannot be read
make an item "unknown", never "false".
"""

import json
import math
import operator
from datetime import date, datetime, timedelta
from typing import Any, Optional

from engine_trace import kind_phrase, plain, safe_repr, value_kind
from engine_world import reason_of
from spec_validation import DAY_NAMES, IF_COMPARISONS, TimeOfDay, calendar_parts, parse_time

TRUE, FALSE, UNKNOWN = "true", "false", "unknown"
UNLESS_MARK = "unless"  # on the built `not` item, and on its trace node

EQUALITY_OPS = ("equals", "not_equals", "one_of", "not_one_of")  # all judged by `same_value`, item by item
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


def conditions_of(spec: dict) -> list:
    """The `if` items to evaluate for a spec: its `if` list, then, when it has an `unless`, the one item that means it,
    `{"not": {"any": [<unless items>]}}`, marked so the trace can say where it came from. The spec is not changed.
    Every caller that evaluates or walks a spec's conditions goes through here, so `unless` has no evaluation path of
    its own: it is this tree, judged by `evaluate` like any other."""
    items = list(spec.get("if") or [])
    unless = spec.get("unless")
    if isinstance(unless, list) and unless:
        items.append({"not": {"any": list(unless)}, UNLESS_MARK: True})
    return items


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


def evaluate(items: list, world, now: datetime, day: Optional[date] = None) -> tuple:
    """Evaluate a list of `if` items as an `all`. Returns (verdict, tree); no items is true.

    `day` is the date calendar conditions are judged on when it is not `now`'s: a firing of a time item passes the
    date its time was due. Time windows and sun conditions always use `now`.
    """
    if not items:
        return TRUE, {"kind": "all", "verdict": TRUE, "detail": "no conditions", "children": []}
    node = _all(items, world, now, day)
    return node["verdict"], node


def _all(items: list, world, now: datetime, day: Optional[date]) -> dict:
    children = [_item(item, world, now, day) for item in items]
    verdicts = [c["verdict"] for c in children]
    return _group("all", children, combine_all(verdicts))


def _item(item: dict, world, now: datetime, day: Optional[date]) -> dict:
    if "all" in item:
        return _all(item["all"], world, now, day)
    if "any" in item:
        children = [_item(child, world, now, day) for child in item["any"]]
        verdicts = [c["verdict"] for c in children]
        return _group("any", children, combine_any(verdicts))
    if "not" in item:
        child = _item(item["not"], world, now, day)
        node = _group("not", [child], negate(child["verdict"]))
        if item.get(UNLESS_MARK):
            node[UNLESS_MARK] = True
        return node
    if "sun" in item:
        return _sun(item["sun"], world, now)
    if "calendar" in item:
        return _calendar(item["calendar"], now, day)
    if "after" in item or "before" in item:
        return _window(item, world, now)
    return _value(item, world)


def _value(item: dict, world) -> dict:
    op = next(k for k in IF_COMPARISONS if k in item)
    target = item[op]
    if "device" in item:
        label = f"device {_ref(item['device'])} state {item['state']} {op} {target!r}"
        read, is_text = (lambda: world.read_device_state(item["device"]["id"], item["state"])), False
        kind, subject = "device", f"{_ref(item['device'])} state {item['state']}"
        names = {"name": item["device"]["name"], "state": item["state"]}
    else:
        label = f"variable {_ref(item['variable'])} {op} {target!r}"
        read, is_text = (lambda: world.read_variable(item["variable"]["id"])), True
        kind, subject = "variable", f"variable {_ref(item['variable'])}"
        names = {"name": item["variable"]["name"]}
    node = {"kind": kind, "detail": label, "subject": subject, "op": op, "target": plain(target), **names}
    try:
        value = read()
    except Exception as exc:  # recorded in the trace as the reason; the item is unknown, not false
        node.update(verdict=UNKNOWN, reason=f"cannot read: {reason_of(exc)}")
        return node
    node["observed"] = plain(value)
    try:
        if op in EQUALITY_OPS:
            targets = target if op in ("one_of", "not_one_of") else [target]
            mismatched = [t for t in targets if value_kind(t) != value_kind(value)]
            if mismatched:  # a switch is not text and a number is not text: `not_equals "on"` of a switch would be true
                # for ever, so a different kind is unknown (with both said), never a verdict
                node.update(verdict=UNKNOWN, reason=f"the value read is {kind_phrase(value)} but the rule compares "
                                                    f"it with {kind_phrase(mismatched[0])}")
                return node
            held = any(same_value(value, t) for t in targets)
            node["verdict"] = TRUE if held == (op in ("equals", "one_of")) else FALSE
            return node
        number = as_number(value, is_text)
        if number is None:
            node.update(verdict=UNKNOWN, reason=f"value {safe_repr(value)} is not a number")
        else:
            node["verdict"] = TRUE if NUMERIC_OPS[op](number, target) else FALSE
    except Exception as exc:  # a value of a strange type that cannot be compared
        node.update(verdict=UNKNOWN, reason=f"cannot compare: {reason_of(exc)}")
    return node


def _calendar(value: dict, now: datetime, due: Optional[date]) -> dict:
    """Weekday, month, day of month and date range of one local calendar date: `due` (the date a time firing was
    due) when given, else `now`'s. It reads nothing else, so it is never unknown. Every part given must hold."""
    day = due or now.date()
    parts = calendar_parts(value, day)
    shown = "; ".join(f"{name} {json.dumps(value[name])}: {'yes' if ok else 'no'}" for name, ok in parts)
    if due:
        shown += f" [judged on {due.isoformat()}, the date this time was due; handled {now.isoformat()}]"
    return {"kind": "calendar", "detail": f"calendar {shown}", "verdict": TRUE if all(ok for _, ok in parts) else FALSE,
            "observed": f"{DAY_NAMES[day.weekday()]} {day.isoformat()}", "calendar": plain(value),
            "parts": [{"name": name, "ok": ok} for name, ok in parts], "date": day.isoformat(),
            "weekday": DAY_NAMES[day.weekday()], "due": bool(due), "handled": now.date().isoformat()}


def _sun(want: str, world, now: datetime) -> dict:
    node = {"kind": "sun", "detail": f"sun is {want}", "want": want}
    try:
        sunrise, sunset = world.sun_times(now.date())
        up = sunrise <= now < sunset
        node["observed"] = "before sunrise" if now < sunrise else "after sunset" if now >= sunset else "daytime"
    except Exception as exc:  # unreadable, or a value that cannot be compared with `now`
        node.pop("observed", None)
        node.update(verdict=UNKNOWN, reason=f"cannot read sun times: {reason_of(exc)}")
        return node
    node["verdict"] = TRUE if up == (want == "up") else FALSE
    return node


_ANCHORS = (-1, 0, 1)
_IN, _OUT, _MAYBE = "in", "out", "maybe"


def _read_anchors(tod: TimeOfDay, world, now: datetime) -> dict:
    """Each occurrence anchored on yesterday, today and tomorrow, or the exception that stopped it.

    An offset of up to 12 hours can move an occurrence a day either way from its anchor day.
    """
    out = {}
    for offset in _ANCHORS:
        try:
            out[offset] = resolve_time(tod, world, now, now.date() + timedelta(days=offset))
        except Exception as exc:
            out[offset] = exc
    return out


def _check(value, test, errors: list):
    """`test(value)`, or None (and the reason noted) when the value is missing or cannot be compared."""
    if isinstance(value, Exception):
        errors.append(value)
        return None
    try:
        return test(value)
    except Exception as exc:  # e.g. a timezone-aware sun time next to a naive `now`
        errors.append(exc)
        return None


def _unknown_sun(node: dict, errors: list) -> dict:
    node.update(verdict=UNKNOWN, reason=f"cannot read sun times: {reason_of(errors[0])}")
    return node


def _single_end(node: dict, tod: TimeOfDay, is_after: bool, world, now: datetime) -> dict:
    """One end only: the occurrence that falls on `now`'s calendar date decides."""
    errors: list = []
    occurrences = _read_anchors(tod, world, now)
    for offset in (0, -1, 1):
        value = occurrences[offset]
        on_date = _check(value, lambda v: v.date() == now.date(), errors)
        if on_date:
            inside = _check(value, (lambda v: now >= v) if is_after else (lambda v: now < v), errors)
            if inside is None:
                break
            node["verdict"] = TRUE if inside else FALSE
            return node
    errors.extend(v for v in occurrences.values() if isinstance(v, Exception))
    if errors:  # the occurrence that would fall on today could be one we could not read
        return _unknown_sun(node, errors)
    node.update(verdict=FALSE, detail=f"{node['detail']} (no occurrence falls on {now.date().isoformat()})")
    return node


def _both_ends(node: dict, after_tod: TimeOfDay, before_tod: TimeOfDay, world, now: datetime) -> dict:
    """Pairs of (after, before) occurrences: inside means some pair has after <= now < before.

    The nominal order of the ends decides the pairing: an overnight window (nominal `after` later than nominal
    `before`) pairs each `after` with the `before` of the next anchor day, otherwise the same anchor day.
    """
    after = _read_anchors(after_tod, world, now)
    before = _read_anchors(before_tod, world, now)
    overnight = nominal_seconds(after_tod) > nominal_seconds(before_tod)
    pairs = [(after[d], before[d + 1]) for d in (-1, 0)] if overnight else [(after[d], before[d]) for d in _ANCHORS]
    errors: list = []
    states = []
    for start, end in pairs:
        after_ok = _check(start, lambda v: v <= now, errors)
        before_ok = _check(end, lambda v: now < v, errors)
        if after_ok is False or before_ok is False:
            states.append(_OUT)  # whatever the unreadable end is, this pair cannot contain `now`
        else:
            states.append(_IN if after_ok and before_ok else _MAYBE)
    if _IN in states:
        node["verdict"] = TRUE
    elif _MAYBE in states:
        return _unknown_sun(node, errors)
    else:
        node["verdict"] = FALSE
        if not overnight and _check(after[0], lambda v: v >= before[0], []):
            node["detail"] = (f"{node['detail']} (empty today: after {after[0].isoformat()} "
                              f"is not before {before[0].isoformat()})")
    return node


def _window(item: dict, world, now: datetime) -> dict:
    """`after` is inclusive, `before` exclusive; each end may be a sun time with an offset.

    Every end is resolved on the anchors yesterday, today and tomorrow, because an offset can carry it over
    midnight. With both ends, inside means some pair (after, before) has after <= now < before; an overnight
    window (by NOMINAL order: a clock time is itself, sunrise is 06:00 and sunset 18:00, plus offsets, never
    by today's sun times) pairs each `after` with the next day's `before`. A same-day pair whose `after` is not
    before its `before` is that day's empty window. With one end, the occurrence that falls on today decides.
    """
    node = {"kind": "window", "detail": " ".join(f"{k} {item[k]}" for k in ("after", "before") if k in item),
            "observed": now.strftime("%H:%M"), **{k: item[k] for k in ("after", "before") if k in item}}
    after_tod = parse_time(item["after"]) if "after" in item else None
    before_tod = parse_time(item["before"]) if "before" in item else None
    if after_tod and before_tod:
        return _both_ends(node, after_tod, before_tod, world, now)
    return _single_end(node, after_tod or before_tod, after_tod is not None, world, now)
