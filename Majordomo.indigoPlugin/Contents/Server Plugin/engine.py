"""The automation engine core (pure Python, no `indigo`, never sleeps, never reads the clock).

Everything the engine knows about the outside comes through `engine_world.World`,
and every entry point is handed `now`. The semantics are described in docs/engine.md.
"""

import copy
from collections import deque
from datetime import timedelta
from typing import Any, NamedTuple, Optional

from engine_conditions import NUMERIC_OPS, TRUE, FALSE, as_number, evaluate, resolve_time, same_value
from engine_trace import STEP_FAILED, STEP_OK, Trace, jsonable
from spec_validation import WHEN_COMPARISONS, parse_duration, parse_time, validate_spec

TRACE_LIMIT = 50
_UNSET = object()


class InvalidSpec(ValueError):
    """A spec that has not passed `validate_spec`. `problems` holds the list."""

    def __init__(self, problems: list):
        super().__init__("; ".join(str(p) for p in problems))
        self.problems = problems


class Watched(NamedTuple):
    device_states: frozenset  # of (device_id, state)
    variables: frozenset  # of variable ids


def _reason(exc: Exception) -> str:
    reason = getattr(exc, "reason", None)
    return reason if isinstance(reason, str) else f"{type(exc).__name__}: {exc}"


class _Trigger:
    """One `when` item and the state that belongs to it (so replacing an automation resets only its own)."""

    def __init__(self, index: int, item: dict, now):
        self.index = index
        self.item = item
        self.hold = parse_duration(item["for"]) if "for" in item else None
        self.prev: Any = _UNSET
        self.phase = "idle"  # for-triggers: idle, timing, fired
        self.since = None
        if "device" in item:
            self.kind = "device"
            self.key = (item["device"]["id"], item["state"])
        elif "variable" in item:
            self.kind = "variable"
            self.key = item["variable"]["id"]
        elif "time" in item:
            self.kind = "time"
            self.time = parse_time(item["time"])
            self.floor = now  # an occurrence at or before the load never fires
            self.done_date = None
            self.unknown_date = None
        else:
            self.kind = "interval"
            self.seconds = parse_duration(item["every"])
            self.next_due = now + timedelta(seconds=self.seconds)
        if self.kind in ("device", "variable"):
            self.op = next(k for k in WHEN_COMPARISONS if k in item)
            self.target = item[self.op]

    def holds(self, value: Any) -> bool:
        if self.op == "becomes":
            return same_value(value, self.target)
        number = as_number(value, self.kind == "variable")
        return number is not None and NUMERIC_OPS[self.op](number, self.target)

    def base_fired_by(self) -> dict:
        info = {"when_index": self.index, "kind": self.kind}
        if self.kind in ("device", "variable"):
            info.update({"device" if self.kind == "device" else "variable": self.item[self.kind]["id"],
                         "comparison": self.op, "target": jsonable(self.target)})
            if self.kind == "device":
                info["state"] = self.item["state"]
        return info


class _Run:
    def __init__(self, trace: Trace):
        self.trace = trace
        self.idx = 0
        self.wake = None


class _Automation:
    def __init__(self, spec: dict, now):
        self.spec = spec
        self.id = spec["id"]
        self.enabled = spec.get("enabled", True)
        self.mode = spec.get("mode", "skip")
        self.triggers = [_Trigger(i, item, now) for i, item in enumerate(spec["when"])]
        self.current: Optional[_Run] = None
        self.queue: list = []


class Engine:
    def __init__(self, world):
        self.world = world
        self._autos: dict = {}
        self._rings: dict = {}

    # -- loading ---------------------------------------------------------

    def load_automation(self, spec: dict, now) -> None:
        """Load a spec, or replace the automation with the same id. Other automations are untouched.

        Raises `InvalidSpec` unless `validate_spec` accepts it. A replaced automation's
        trace history is kept; its triggers' state and any run in progress are not.
        """
        problems = validate_spec(spec)
        if problems:
            raise InvalidSpec(problems)
        auto = _Automation(copy.deepcopy(spec), now)
        if auto.id in self._autos:
            self._drop_runs(self._autos[auto.id], "replaced by a new version")
        self._autos[auto.id] = auto
        self._rings.setdefault(auto.id, deque(maxlen=TRACE_LIMIT))

    def remove_automation(self, automation_id: str) -> None:
        """Remove an automation and its traces. Raises KeyError if it is not loaded."""
        auto = self._autos.pop(automation_id)
        self._drop_runs(auto, "automation removed")
        del self._rings[automation_id]

    def watched(self) -> Watched:
        """The device states and variables the enabled automations need to be told about."""
        states, variables = set(), set()
        for auto in self._autos.values():
            if auto.enabled:
                for trig in auto.triggers:
                    if trig.kind == "device":
                        states.add(trig.key)
                    elif trig.kind == "variable":
                        variables.add(trig.key)
        return Watched(frozenset(states), frozenset(variables))

    def traces(self, automation_id: str) -> list:
        """The kept traces of an automation, oldest first (at most TRACE_LIMIT). KeyError if not loaded."""
        return list(self._rings[automation_id])

    # -- events ----------------------------------------------------------

    def on_device_state(self, device_id: int, state: str, value: Any, now) -> None:
        self._on_value("device", (device_id, state), value, now)

    def on_variable(self, variable_id: int, value: str, now) -> None:
        self._on_value("variable", variable_id, value, now)

    def _on_value(self, kind: str, key: Any, value: Any, now) -> None:
        for auto in list(self._autos.values()):
            if not auto.enabled:
                continue
            for trig in auto.triggers:
                if trig.kind == kind and trig.key == key:
                    self._trigger_value(auto, trig, value, now)

    def _trigger_value(self, auto: _Automation, trig: _Trigger, value: Any, now) -> None:
        if trig.hold is not None:
            self._check_hold(auto, trig, now)  # it may have held for long enough before this event
        first, prev = trig.prev is _UNSET, trig.prev
        trig.prev = value
        if trig.op == "changes":
            changed = not first and not same_value(prev, value)
            if trig.hold is None:
                if changed:
                    self._fire(auto, dict(trig.base_fired_by(), previous=jsonable(prev), new=jsonable(value)), now)
            elif changed:
                trig.phase, trig.since = "timing", now
        elif trig.hold is None:
            if not first and trig.holds(value) and not trig.holds(prev):
                self._fire(auto, dict(trig.base_fired_by(), previous=jsonable(prev), new=jsonable(value)), now)
        elif not trig.holds(value):
            trig.phase = "idle"
        elif trig.phase == "idle":  # also true for a first value that already holds
            trig.phase, trig.since = "timing", now

    def _check_hold(self, auto: _Automation, trig: _Trigger, now) -> None:
        if trig.phase == "timing" and now >= trig.since + timedelta(seconds=trig.hold):
            trig.phase = "idle" if trig.op == "changes" else "fired"
            self._fire(auto, dict(trig.base_fired_by(), value=jsonable(trig.prev), held_for=trig.item["for"],
                                  since=trig.since.isoformat()), now)

    # -- time ------------------------------------------------------------

    def tick(self, now) -> None:
        """Advance delays, queued runs, `for` timers and time-based triggers to `now`."""
        for auto in list(self._autos.values()):
            self._pump(auto, now)
            if not auto.enabled:
                continue
            for trig in auto.triggers:
                if trig.kind in ("device", "variable"):
                    if trig.hold is not None:
                        self._check_hold(auto, trig, now)
                elif trig.kind == "time":
                    self._tick_time(auto, trig, now)
                elif now >= trig.next_due:
                    due = trig.next_due
                    period = timedelta(seconds=trig.seconds)
                    trig.next_due = due + period * ((now - due) // period + 1)  # a late tick fires once
                    self._fire(auto, dict(trig.base_fired_by(), every=trig.item["every"], due=due.isoformat()), now)

    def _tick_time(self, auto: _Automation, trig: _Trigger, now) -> None:
        today = now.date()
        if trig.done_date == today:
            return
        info = dict(trig.base_fired_by(), time=trig.item["time"])
        try:
            occurrence = resolve_time(trig.time, self.world, now)
        except Exception as exc:  # recorded as a trigger_unknown trace, once a day
            if trig.unknown_date != today:
                trig.unknown_date = today
                trace = Trace(auto.id, now, info, auto.spec["then"])
                trace.outcome, trace.detail = "trigger_unknown", f"could not work out the time: {_reason(exc)}"
                self._record(trace)
            return
        if now < occurrence:
            return
        trig.done_date = today
        if occurrence > trig.floor:
            self._fire(auto, dict(info, occurrence=occurrence.isoformat()), now)

    # -- firing and running ----------------------------------------------

    def _fire(self, auto: _Automation, fired_by: dict, now) -> None:
        trace = Trace(auto.id, now, fired_by, auto.spec["then"])
        verdict, trace.conditions = evaluate(auto.spec.get("if", []), self.world, now)
        if verdict != TRUE:
            trace.outcome = "conditions_false" if verdict == FALSE else "conditions_unknown"
            self._record(trace)
            return
        run = _Run(trace)
        if auto.current is None:
            auto.current = run
        elif auto.mode == "skip":
            trace.outcome, trace.detail = "skipped_busy", "a run of this automation is still in progress"
            self._record(trace)
            return
        elif auto.mode == "restart":
            self._abandon(auto.current, "restarted by a newer firing")
            auto.current = run
        else:
            auto.queue.append(run)
        self._pump(auto, now)

    def _pump(self, auto: _Automation, now) -> None:
        """Advance the current run, then each queued run, until one has to wait."""
        while auto.current is not None:
            if not self._advance(auto.current, now):
                return
            self._record(auto.current.trace)
            auto.current = auto.queue.pop(0) if auto.queue else None

    def _advance(self, run: _Run, now) -> bool:
        """Run steps until one fails, a delay has to wait (False) or all are done."""
        steps = run.trace.steps
        while run.idx < len(steps):
            rec = steps[run.idx]
            step = rec["step"]
            if "delay" in step:
                if run.wake is None:
                    run.wake = now + timedelta(seconds=parse_duration(step["delay"]))
                if now < run.wake:
                    return False
                rec.update(status=STEP_OK, result=f"waited {step['delay']}")
            else:
                try:
                    rec.update(status=STEP_OK, result=self.world.execute(step))
                except Exception as exc:  # recorded on the step; the run stops and is reported as failed
                    rec.update(status=STEP_FAILED, error=f"{type(exc).__name__}: {exc}")
                    run.trace.outcome = "failed"
                    return True
            run.idx += 1
        run.trace.outcome = "ran"
        return True

    def _abandon(self, run: _Run, why: str) -> None:
        run.trace.outcome, run.trace.detail = "abandoned", why
        self._record(run.trace)

    def _drop_runs(self, auto: _Automation, why: str) -> None:
        for run in ([auto.current] if auto.current else []) + auto.queue:
            self._abandon(run, why)
        auto.current, auto.queue = None, []

    def _record(self, trace: Trace) -> None:
        self._rings[trace.automation_id].append(trace)

