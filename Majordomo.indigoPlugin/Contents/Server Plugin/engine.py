"""The automation engine core (pure Python, no `indigo`, never sleeps, never reads the clock).

Everything the engine knows about the outside comes through `engine_world.World`,
and every entry point is handed `now`. The semantics are described in docs/engine.md.

Threading: every public method takes one re-entrant lock, so the engine is safe to call from several
threads. A value event that arrives while the same thread is already inside the engine (a step that changes
a state the automation watches) is queued and handled, in order, after the outermost call finishes.
"""

import copy
import functools
import threading
from datetime import timedelta
from typing import Any, NamedTuple, Optional

from engine_conditions import FALSE, TRUE, evaluate
from engine_trace import STEP_FAILED, STEP_OK, Ring, Trace, plain
from engine_triggers import FIRE, MISSED, UNKNOWN, UNSET, ValueTrigger, make_trigger
from engine_world import reason_of
from spec_validation import parse_duration, validate_spec

TRACE_LIMIT = 50
QUEUE_LIMIT = 10
PENDING_PER_CALL = 50


class InvalidSpec(ValueError):
    """A spec that has not passed `validate_spec`. `problems` holds the list."""

    def __init__(self, problems: list):
        super().__init__("; ".join(str(p) for p in problems))
        self.problems = problems


class Watched(NamedTuple):
    device_states: frozenset  # of (device_id, state)
    variables: frozenset  # of variable ids


class _Run:
    def __init__(self, trace: Trace):
        self.trace = trace
        self.idx = 0
        self.wake = None
        self.abandoned = False


class _Automation:
    def __init__(self, spec: dict, now):
        self.spec = spec
        self.id = spec["id"]
        self.enabled = spec.get("enabled", True)
        self.mode = spec.get("mode", "skip")
        self.triggers = [make_trigger(i, item, now) for i, item in enumerate(spec["when"])]
        self.current: Optional[_Run] = None
        self.queue: list = []


def _locked(method):
    """Take the engine lock; after the outermost call, handle events that arrived while it was running."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            outermost = self._depth == 0
            self._depth += 1
            try:
                result = method(self, *args, **kwargs)
                if outermost:
                    self._drain()
                return result
            finally:
                self._depth -= 1

    return wrapper


class Engine:
    def __init__(self, world):
        self.world = world
        self._autos: dict = {}
        self._rings: dict = {}
        self._lock = threading.RLock()
        self._depth = 0
        self._pending: list = []  # events that arrived while the engine was already running a call

    # -- loading ---------------------------------------------------------

    @_locked
    def load_automation(self, spec: dict, now) -> None:
        """Load a spec, or replace the automation with the same id. Other automations are untouched.

        Raises `InvalidSpec` unless `validate_spec` accepts it. Each watched device state and variable is read
        once and treated as the first value seen (see docs/engine.md). A replaced automation keeps its trace
        history; its current and queued runs are abandoned, and a `when` item identical to one of the old spec
        keeps its value, phase and timer.
        """
        problems = validate_spec(spec)
        if problems:
            raise InvalidSpec(problems)
        auto = _Automation(copy.deepcopy(spec), now)
        old = self._autos.get(auto.id)
        self._rings.setdefault(auto.id, Ring(TRACE_LIMIT))
        carried = set()
        if old is not None:
            self._drop_runs(old, "replaced by a new version")
            unused = [t for t in old.triggers if isinstance(t, ValueTrigger) and t.prev is not UNSET]
            for trig in auto.triggers:
                match = next((o for o in unused if isinstance(trig, ValueTrigger) and o.item == trig.item), None)
                if match:
                    trig.carry_from(match)
                    unused.remove(match)
                    carried.add(trig.index)
        self._autos[auto.id] = auto
        if auto.enabled:
            self._seed(auto, carried, now)

    @_locked
    def remove_automation(self, automation_id: str) -> list:
        """Remove an automation. Its current and queued runs are abandoned.

        Returns its final trace list (oldest first) so the caller can keep it. Raises KeyError if not loaded.
        """
        auto = self._autos.pop(automation_id)
        self._drop_runs(auto, "automation removed")
        return list(self._rings.pop(automation_id).items)

    @_locked
    def watched(self) -> Watched:
        """The device states and variables the enabled automations need to be told about."""
        states, variables = set(), set()
        for auto in self._autos.values():
            if auto.enabled:
                for trig in auto.triggers:
                    if isinstance(trig, ValueTrigger):
                        (states if trig.kind == "device" else variables).add(trig.key)
        return Watched(frozenset(states), frozenset(variables))

    @_locked
    def traces(self, automation_id: str) -> list:
        """The kept traces of an automation, oldest first (at most TRACE_LIMIT). KeyError if not loaded.

        These are the engine's own objects: a running trace changes as the run goes on. `Trace.to_dict()`
        gives a copy.
        """
        return list(self._rings[automation_id].items)

    @_locked
    def summary(self, automation_id: str) -> dict:
        """`kept`, `dropped` (traces that fell off the ring, counted by outcome) and `last_problem`
        (the most recent `failed` or `engine_error` trace as a dict, or None). KeyError if not loaded."""
        return self._rings[automation_id].summary()

    def _seed(self, auto: _Automation, carried: set, now) -> None:
        for trig in auto.triggers:
            if not isinstance(trig, ValueTrigger) or trig.index in carried:
                continue
            try:
                value = trig.read(self.world)
            except Exception as exc:  # no baseline: this is how a misspelled state becomes visible
                self._unknown(auto, trig, f"{trig.label()} could not be read at load: {reason_of(exc)}", now, False)
                continue
            for signal in trig.on_value(value, now):
                if signal.kind == UNKNOWN:
                    self._unknown(auto, trig, f"{signal.detail} (at load, so it has no baseline)", now, False)

    # -- events ----------------------------------------------------------

    @_locked
    def on_device_state(self, device_id: int, state: str, value: Any, now) -> None:
        self._event(("device", (device_id, state), value, now))

    @_locked
    def on_variable(self, variable_id: int, value: str, now) -> None:
        self._event(("variable", variable_id, value, now))

    def _event(self, event: tuple) -> None:
        if self._depth > 1:  # called from inside a step: handle it after the outermost call finishes
            self._pending.append(event)
        else:
            self._on_value(*event)

    def _drain(self) -> None:
        handled = 0
        while self._pending and handled < PENDING_PER_CALL:
            handled += 1
            event = self._pending.pop(0)
            if event[0] == "tick":
                self._tick(event[1])
            else:
                self._on_value(*event)

    def _on_value(self, kind: str, key: Any, value: Any, now) -> None:
        for auto in list(self._autos.values()):
            if self._live(auto) and auto.enabled:
                self._guard(auto, now, f"{kind} event", lambda auto=auto: self._value_for(auto, kind, key, value, now))

    def _value_for(self, auto: _Automation, kind: str, key: Any, value: Any, now) -> None:
        signals = []
        for trig in auto.triggers:
            if isinstance(trig, ValueTrigger) and trig.kind == kind and trig.key == key:
                signals.extend((trig, signal) for signal in trig.on_value(value, now))
        self._dispatch(auto, signals, now, one_firing=True)

    # -- time ------------------------------------------------------------

    @_locked
    def tick(self, now) -> None:
        """Advance delays, queued runs, `for` timers and time-based triggers to `now`."""
        if self._depth > 1:
            self._pending.append(("tick", now))
        else:
            self._tick(now)

    def _tick(self, now) -> None:
        for auto in list(self._autos.values()):
            if self._live(auto):
                self._guard(auto, now, "tick", lambda auto=auto: self._tick_auto(auto, now))

    def _tick_auto(self, auto: _Automation, now) -> None:
        self._pump(auto, now)
        if auto.enabled:
            for trig in auto.triggers:
                self._dispatch(auto, [(trig, signal) for signal in trig.tick(self.world, now)], now, False)

    # -- signals, traces -------------------------------------------------

    def _live(self, auto: _Automation) -> bool:
        return self._autos.get(auto.id) is auto

    def _guard(self, auto: _Automation, now, where: str, work) -> None:
        """One automation's unexpected failure is its own `engine_error` trace; the others carry on."""
        try:
            work()
        except Exception as exc:
            trace = Trace(auto.id, now, {"kind": "engine", "where": where}, auto.spec["then"])
            trace.outcome, trace.detail = "engine_error", reason_of(exc)
            self._add(auto, trace)

    def _add(self, auto: _Automation, trace: Trace) -> None:
        ring = self._rings.get(auto.id)
        if ring is not None:
            ring.add(trace)

    def _finished(self, trace: Trace) -> None:
        ring = self._rings.get(trace.automation_id)
        if ring is not None:
            ring.note(trace)

    def _unknown(self, auto: _Automation, trig, detail: str, now, once_a_day: bool = True) -> None:
        if once_a_day:
            if trig.unknown_date == now.date():
                return
            trig.unknown_date = now.date()
        trace = Trace(auto.id, now, trig.base_fired_by(), auto.spec["then"])
        trace.outcome, trace.detail = "trigger_unknown", detail
        self._add(auto, trace)

    def _dispatch(self, auto: _Automation, signals: list, now, one_firing: bool) -> None:
        """Act on what triggers reported. One event makes one firing: the first matching item is recorded."""
        fired = False
        for trig, signal in signals:
            if signal.kind == FIRE:
                if not (one_firing and fired):
                    self._fire(auto, signal.info, now)
                fired = True
            elif signal.kind == UNKNOWN:
                self._unknown(auto, trig, signal.detail, now)
            elif signal.kind == MISSED:
                trace = Trace(auto.id, now, signal.info, auto.spec["then"])
                trace.outcome, trace.detail = "missed", signal.detail
                self._add(auto, trace)

    # -- firing and running ----------------------------------------------

    def _fire(self, auto: _Automation, fired_by: dict, now) -> None:
        if not self._live(auto):
            return
        trace = Trace(auto.id, now, fired_by, auto.spec["then"])
        verdict, tree = evaluate(auto.spec.get("if", []), self.world, now)
        trace.conditions = plain(tree)
        if verdict != TRUE:
            trace.outcome = "conditions_false" if verdict == FALSE else "conditions_unknown"
            self._add(auto, trace)
            return
        run = _Run(trace)
        if auto.current is None:
            auto.current, trace.outcome = run, "running"
        elif auto.mode == "skip":
            trace.outcome, trace.detail = "skipped_busy", "a run of this automation is still in progress"
            self._add(auto, trace)
            return
        elif auto.mode == "restart":
            self._abandon(auto.current, "restarted by a newer firing")
            auto.current, trace.outcome = run, "running"
        elif len(auto.queue) >= QUEUE_LIMIT:
            trace.outcome = "skipped_busy"
            trace.detail = f"a run is in progress and the queue is full ({QUEUE_LIMIT} runs waiting)"
            self._add(auto, trace)
            return
        else:
            auto.queue.append(run)
            trace.outcome = "queued"
        self._add(auto, trace)
        self._pump(auto, now)

    def _pump(self, auto: _Automation, now) -> None:
        """Advance the current run, then each queued run in order, until one has to wait."""
        while True:
            if auto.current is None:
                if not auto.queue:
                    return
                auto.current = auto.queue.pop(0)
                auto.current.trace.outcome = "running"
            run = auto.current
            try:
                done = self._advance(auto, run, now)
            except Exception as exc:  # the engine's own failure, not a step's: end this run, keep the others
                run.trace.outcome, run.trace.detail = "engine_error", reason_of(exc)
                done = True
            if not done:
                return
            self._finished(run.trace)
            if auto.current is run:
                auto.current = None

    def _advance(self, auto: _Automation, run: _Run, now) -> bool:
        """Run steps until one fails, a delay has to wait (False) or all are done."""
        steps = run.trace.steps
        while run.idx < len(steps):
            if run.abandoned:  # replaced or removed while a step was running
                return True
            rec = steps[run.idx]
            step = rec["step"]
            if "delay" in step:
                if run.wake is None:
                    run.wake = now + timedelta(seconds=parse_duration(step["delay"]))
                if now < run.wake:
                    return False
                run.wake = None
                rec.update(status=STEP_OK, at=now.isoformat(),
                           result=f"waited {step['delay']}, resumed {now.isoformat()}")
            else:
                try:
                    result = self.world.execute(copy.deepcopy(step))
                except Exception as exc:  # recorded on the step; the run stops and is reported as failed
                    rec.update(status=STEP_FAILED, at=now.isoformat(), error=f"{type(exc).__name__}: {exc}")
                    if not run.abandoned:
                        run.trace.outcome = "failed"
                    return True
                except BaseException as exc:  # e.g. KeyboardInterrupt: never run this step again, then let it go
                    rec.update(status=STEP_FAILED, at=now.isoformat(), error=f"interrupted: {type(exc).__name__}")
                    if not run.abandoned:
                        run.trace.outcome, run.trace.detail = "failed", f"interrupted by {type(exc).__name__}"
                    self._finished(run.trace)
                    if auto.current is run:
                        auto.current = None
                    raise
                rec.update(status=STEP_OK, at=now.isoformat(), result=plain(result))
            run.idx += 1
        if not run.abandoned:
            run.trace.outcome = "ran"
        return True

    def _abandon(self, run: _Run, why: str) -> None:
        run.abandoned = True
        run.trace.outcome, run.trace.detail = "abandoned", why
        self._finished(run.trace)

    def _drop_runs(self, auto: _Automation, why: str) -> None:
        for run in ([auto.current] if auto.current else []) + auto.queue:
            self._abandon(run, why)
        auto.current, auto.queue = None, []
