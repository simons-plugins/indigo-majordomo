"""The `when` items and the state that belongs to each (pure Python, no `indigo`).

A trigger never touches traces or runs. It answers with `Signal`s that the engine acts on:
`fire` (start a run), `hold` (a `for` hold ran its time: a firing of its own, never absorbed by the
one-firing-per-event rule), `unknown` (a value or time could not be used; the engine records it at most once a day)
and `missed` (a time was seen too late to fire).
"""

from datetime import datetime, timedelta
from typing import Any, NamedTuple

from engine_conditions import NUMERIC_OPS, as_number, resolve_time, same_value
from engine_trace import plain, safe_repr
from engine_world import Unreadable, reason_of
from spec_validation import WHEN_COMPARISONS, parse_duration, parse_time

FIRE, HOLD, UNKNOWN, MISSED = "fire", "hold", "unknown", "missed"
TIME_GRACE = timedelta(minutes=15)
_HANDLED_KEPT_DAYS = 30
UNSET = object()


class Signal(NamedTuple):
    kind: str
    info: dict  # becomes the trace's `fired_by`
    detail: str = ""
    slot: str = "unknown_date"  # for UNKNOWN: which once-a-day limit it counts against


class _Base:
    def __init__(self, index: int, item: dict):
        self.index = index
        self.item = item
        self.unknown_date = None  # the day of the last trigger_unknown trace: one a day per trigger
        self.blind_date = None  # the same, for the trace saying a device was unreadable: its own limit

    def base_fired_by(self) -> dict:
        return {"when_index": self.index, "kind": self.kind}

    def carry_from(self, old: "_Base") -> None:
        """Keep an identical item's state when its automation is replaced (both versions switched on)."""
        self.unknown_date, self.blind_date = old.unknown_date, old.blind_date

    def seed(self, world, now: datetime) -> list:
        return []

    def tick(self, world, now: datetime) -> list:
        return []


class ValueTrigger(_Base):
    """A device state or variable compared with a target, optionally held for a duration."""

    def __init__(self, index: int, item: dict):
        super().__init__(index, item)
        self.kind = "device" if "device" in item else "variable"
        self.key = (item["device"]["id"], item["state"]) if self.kind == "device" else item["variable"]["id"]
        self.op = next(k for k in WHEN_COMPARISONS if k in item)
        self.target = item[self.op]
        self.hold = parse_duration(item["for"]) if "for" in item else None
        self.prev: Any = UNSET
        self.phase = "idle"  # for-triggers: idle, timing, fired
        self.since = None
        self.blind = False  # an unreadable update came since the last real value: `prev` may be stale

    def carry_from(self, old: "ValueTrigger") -> None:
        """Keep an identical item's value, phase and running timer when its automation is replaced."""
        super().carry_from(old)
        self.prev, self.phase, self.since, self.blind = old.prev, old.phase, old.since, old.blind

    def label(self) -> str:
        ref = self.item[self.kind]
        if self.kind == "device":
            return f"device {ref['name']} ({ref['id']}) state {self.item['state']}"
        return f"variable {ref['name']} ({ref['id']})"

    def base_fired_by(self) -> dict:
        info = super().base_fired_by()
        info.update({self.kind: self.item[self.kind]["id"], "comparison": self.op, "target": plain(self.target)})
        if self.kind == "device":
            info["state"] = self.item["state"]
        return info

    def read(self, world) -> Any:
        if self.kind == "device":
            return world.read_device_state(*self.key)
        return world.read_variable(self.key)

    def usable(self, value: Any) -> bool:
        """A numeric comparison cannot say anything about a value that is not a usable number."""
        return self.op in ("becomes", "changes") or as_number(value, self.kind == "variable") is not None

    def holds(self, value: Any) -> bool:
        if self.op == "becomes":
            return same_value(value, self.target)
        return NUMERIC_OPS[self.op](as_number(value, self.kind == "variable"), self.target)

    def _hold_info(self, value: Any) -> dict:
        return dict(self.base_fired_by(), value=plain(value), held_for=self.item["for"], since=self.since.isoformat())

    def on_value(self, value: Any, now: datetime) -> list:
        """The value arrived (or was read at load, when it is the baseline)."""
        if isinstance(value, Unreadable):  # the device was disabled or in an error state: unknown, whatever the op
            self.blind = True
            return [Signal(UNKNOWN, self.base_fired_by(), f"{self.label()} update ignored: {value.reason}",
                           "blind_date")]
        if not self.usable(value):
            return [Signal(UNKNOWN, self.base_fired_by(),
                           f"{self.label()} reported {safe_repr(value)}, which is not a number; ignored")]
        out = []
        blind, self.blind = self.blind, False
        # Only sound if every event since `since` was a real value: after an unreadable one the tick decides.
        if (self.hold is not None and self.phase == "timing" and not blind
                and now >= self.since + timedelta(seconds=self.hold)):
            out.append(Signal(HOLD, self._hold_info(self.prev)))  # it held for long enough before this event
            self.phase = "idle" if self.op == "changes" else "fired"
        first, prev = self.prev is UNSET, self.prev
        self.prev = value
        change = dict(self.base_fired_by(), previous=plain(prev), new=plain(value))
        if self.op == "changes":
            changed = not first and not same_value(prev, value)
            if self.hold is None:
                if changed:
                    out.append(Signal(FIRE, change))
            elif changed:
                self.phase, self.since = "timing", now
        elif self.hold is None:
            if not first and self.holds(value) and not self.holds(prev):
                out.append(Signal(FIRE, change))
        elif not self.holds(value):
            self.phase = "idle"
        elif self.phase == "idle":  # also true for a first value that already holds
            self.phase, self.since = "timing", now
        return out

    def tick(self, world, now: datetime) -> list:
        """A hold that is about to fire re-reads the value first: events can be lost, the world is the truth."""
        if self.hold is None or self.phase != "timing" or now < self.since + timedelta(seconds=self.hold):
            return []
        try:
            current = self.read(world)
            if not self.usable(current):
                return [Signal(UNKNOWN, self.base_fired_by(), f"{self.label()} re-read as {safe_repr(current)} at "
                                                              "the end of its hold, which is not a number")]
            self.blind = False  # a real value was read: what the trigger remembers can be trusted again
            holding = same_value(current, self.prev) if self.op == "changes" else self.holds(current)
        except Exception as exc:  # unreadable: it neither fires nor stops timing
            return [Signal(UNKNOWN, self.base_fired_by(),
                           f"{self.label()} could not be re-read at the end of its hold: {reason_of(exc)}")]
        if self.op == "changes" and not holding:  # a change the events missed: seen now, so the wait starts again
            self.prev, self.since = current, now
            return []
        if not holding:
            self.phase = "idle"
            return []
        self.phase = "idle" if self.op == "changes" else "fired"
        return [Signal(HOLD, self._hold_info(current))]


class TimeTrigger(_Base):
    """A time of day, once a day, with a grace period; unreadable sun times are `unknown`, late ones `missed`."""

    kind = "time"

    def __init__(self, index: int, item: dict, now: datetime):
        super().__init__(index, item)
        self.time = parse_time(item["time"])
        self.floor = now  # an occurrence at or before the load never fires and is never reported missed
        self.handled: set = set()  # anchor days whose occurrence has been fired, missed or passed over

    def carry_from(self, old: "TimeTrigger") -> None:
        super().carry_from(old)
        self.floor, self.handled = old.floor, set(old.handled)

    def seed(self, world, now: datetime) -> list:
        """At load: an occurrence due within the grace before the load may already have run; say so, once."""
        out = []
        for anchor in (now.date() + timedelta(days=d) for d in (-1, 0, 1)):
            try:
                occurrence = resolve_time(self.time, world, now, anchor)
                if occurrence > self.floor:
                    continue
                self.handled.add(anchor)
                early = self.floor - occurrence
            except Exception:  # unreadable at load: the first tick that can read it passes it over silently
                continue
            if early <= TIME_GRACE:
                out.append(Signal(MISSED, dict(self.base_fired_by(), time=self.item["time"],
                                               occurrence=occurrence.isoformat()),
                                  f"due {occurrence.isoformat()}, before the engine loaded at {now.isoformat()}; "
                                  "it may already have run, so it was not fired"))
        return out

    def tick(self, world, now: datetime) -> list:
        out = []
        unknown = None
        today = now.date()
        if self.handled and max(self.handled) > today + timedelta(days=1):  # the clock was corrected backwards
            self.handled = {d for d in self.handled if d <= today}
        self.handled = {d for d in self.handled if d >= today - timedelta(days=_HANDLED_KEPT_DAYS)}
        # An offset of up to 12 hours can move an occurrence a day either way from its anchor day.
        for anchor in (today - timedelta(days=1), today, today + timedelta(days=1)):
            if anchor in self.handled:
                continue
            try:
                occurrence = resolve_time(self.time, world, now, anchor)
                if occurrence <= self.floor:
                    self.handled.add(anchor)
                    continue
                if now < occurrence:
                    continue
                late = now - occurrence
            except Exception as exc:  # unreadable, or a value of the wrong shape: unknown, not an exception
                unknown = unknown or f"could not work out the time: {reason_of(exc)}"
                continue
            self.handled.add(anchor)
            info = dict(self.base_fired_by(), time=self.item["time"], occurrence=occurrence.isoformat())
            if late <= TIME_GRACE:
                out.append(Signal(FIRE, info))
            else:
                out.append(Signal(MISSED, info, f"due {occurrence.isoformat()}, first seen {now.isoformat()}, "
                                                f"more than 15 minutes late, so it did not fire"))
        if unknown:
            out.append(Signal(UNKNOWN, self.base_fired_by(), unknown))
        return out


class IntervalTrigger(_Base):
    kind = "interval"

    def __init__(self, index: int, item: dict, now: datetime):
        super().__init__(index, item)
        self.period = timedelta(seconds=parse_duration(item["every"]))
        self.next_due = now + self.period
        self.last_point = now  # the last point on the schedule; a clock found well before it was set back

    def carry_from(self, old: "IntervalTrigger") -> None:
        super().carry_from(old)
        self.next_due, self.last_point = old.next_due, old.last_point

    def tick(self, world, now: datetime) -> list:
        if now < self.last_point - self.period:  # the clock was set back: start again from here
            self.next_due, self.last_point = now + self.period, now
            return []
        if now < self.next_due:
            return []
        due = self.next_due
        self.next_due = due + self.period * ((now - due) // self.period + 1)  # a late tick fires once
        self.last_point = self.next_due - self.period
        return [Signal(FIRE, dict(self.base_fired_by(), every=self.item["every"], due=due.isoformat()))]


def make_trigger(index: int, item: dict, now: datetime):
    if "device" in item or "variable" in item:
        return ValueTrigger(index, item)
    if "time" in item:
        return TimeTrigger(index, item, now)
    return IntervalTrigger(index, item, now)
