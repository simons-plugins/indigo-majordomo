"""The automation engine core (pure Python, no `indigo`, never sleeps, never reads the clock).

Everything the engine knows about the outside comes through `engine_world.World`,
and every entry point is handed `now`. The semantics are described in docs/engine.md.

Threading: every public method takes one re-entrant lock, so the engine is safe to call from several
threads. Value events and ticks go through one first-in first-out pending list (capped), handled after the
outermost call's own work; an event that arrives from inside a step is simply appended. The read accessors
(`watched`, `traces`, `summary`) never handle events and never execute anything.
"""

import copy
import functools
import threading
from collections import deque
from datetime import datetime, timedelta
from typing import Any

from engine_conditions import FALSE, TRUE, evaluate
from engine_model import Automation, InvalidSpec, Run, Watched
from engine_trace import STEP_FAILED, STEP_OK, Ring, Trace, plain
from engine_triggers import FIRE, HOLD, MISSED, UNKNOWN, UNSET, ValueTrigger, make_trigger
from engine_world import reason_of
from spec_validation import parse_duration, validate_spec

TRACE_LIMIT = 50
QUEUE_LIMIT = 10
PENDING_PER_CALL = 50
PENDING_LIMIT = 200
RUNAWAY_LIMIT = 30
RUNAWAY_WINDOW_SECONDS = 60


def _reading(method):
    """Take the engine lock and nothing else: a read accessor never handles events or runs a step."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)

    return wrapper


def _locked(method):
    """Take the engine lock; after the outermost call, handle the pending events in order."""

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


def _due_day(fired_by: dict):
    """The date a time item's firing was due (calendar conditions are judged on it); None for any other firing."""
    if fired_by.get("kind") == "time" and isinstance(fired_by.get("occurrence"), str):
        return datetime.fromisoformat(fired_by["occurrence"]).date()
    return None


class Engine:
    def __init__(self, world, switch_of=None):
        """`switch_of(automation_id) -> bool` says whether a rule being loaded is switched on (the adapter keeps that
        in the rule's Indigo device); without it every rule is on. It is asked on every load, never later."""
        self.world = world
        self._switch_of = switch_of or (lambda automation_id: True)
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
        history; its current and queued runs are abandoned. When both the old and the new version are enabled,
        a `when` item identical to one of the old spec keeps its state (value, phase and timer; a time item's
        handled occurrences; an interval's next due point). A disabled or tripped version keeps nothing:
        enabling or reloading seeds afresh.
        """
        problems = validate_spec(spec)
        if problems:
            raise InvalidSpec(problems)
        auto = Automation(copy.deepcopy(spec), now)
        auto.switched = bool(self._switch_of(auto.id))
        old = self._autos.get(auto.id)
        self._rings.setdefault(auto.id, Ring(TRACE_LIMIT))
        carried = set()
        if old is not None:
            self._drop_runs(old, "replaced by a new version")
        if old is not None and old.enabled and old.switched and not old.tripped and auto.enabled and auto.switched:
            unused = list(old.triggers)
            for trig in auto.triggers:
                match = next((o for o in unused if type(o) is type(trig) and o.item == trig.item), None)
                if match:
                    trig.carry_from(match)
                    unused.remove(match)
                    if not isinstance(trig, ValueTrigger) or match.prev is not UNSET:
                        carried.add(trig.index)
        self._autos[auto.id] = auto
        if auto.enabled and auto.switched:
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
    def set_switch(self, automation_id: str, on: bool, now) -> None:
        """Switch a loaded rule off or on (its Indigo device was). KeyError if not loaded; the same switch is a no-op.

        Off: its runs and queue are abandoned and its triggers stop being looked at (so it is no longer watched).
        On: it starts afresh, as a load does: each watched value is read again and becomes the baseline (a change made
        while it was off never fires it), each time item ignores occurrences up to `now` (a time that passed while it
        was off never fires late) and an interval counts from `now`. A runaway stop is cleared, as a reload clears it.
        The spec's own `enabled: false` is separate: such a rule never runs, whatever the switch.
        """
        auto = self._autos[automation_id]
        if auto.switched == bool(on):
            return
        auto.switched = bool(on)
        if not auto.switched:
            self._drop_runs(auto, "the automation was switched off")
            return
        auto.tripped = False
        auto.starts = deque()
        auto.triggers = [make_trigger(i, item, now) for i, item in enumerate(auto.spec["when"])]
        if auto.enabled:  # only values are read again; a time that passed while it was off is not a "missed" firing
            self._seed(auto, {t.index for t in auto.triggers if not isinstance(t, ValueTrigger)}, now)

    @_reading
    def watched(self) -> Watched:
        """The device states and variables the running automations (enabled and switched on) need to hear about."""
        states, variables = set(), set()
        for auto in self._autos.values():
            if auto.enabled and auto.switched:
                for trig in auto.triggers:
                    if isinstance(trig, ValueTrigger):
                        (states if trig.kind == "device" else variables).add(trig.key)
        return Watched(frozenset(states), frozenset(variables))

    @_reading
    def traces(self, automation_id: str) -> list:
        """The kept traces of an automation, oldest first (at most TRACE_LIMIT). KeyError if not loaded.

        These are the engine's own objects: a running trace changes as the run goes on. `Trace.to_dict()`
        gives a copy.
        """
        return list(self._rings[automation_id].items)

    @_reading
    def summary(self, automation_id: str) -> dict:
        """`kept`, `dropped` (traces that fell off the ring, counted by outcome), `last_problem`
        (the most recent `failed`, `engine_error` or `tripped` trace as a dict, or None) and `tripped` (the runaway
        breaker stopped it). KeyError if not loaded."""
        auto = self._autos[automation_id]
        return dict(self._rings[automation_id].summary(), tripped=auto.tripped, switched=auto.switched)

    def _seed(self, auto: Automation, carried: set, now) -> None:
        for trig in auto.triggers:
            if trig.index in carried:
                continue
            if not isinstance(trig, ValueTrigger):
                self._dispatch(auto, [(trig, signal) for signal in trig.seed(self.world, now)], now, False)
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
        """One watched state changed: a thin wrapper over `on_device_states`."""
        self.on_device_states(device_id, {state: value}, now)

    @_locked
    def on_device_states(self, device_id: int, states: dict, now) -> None:
        """One device update changed these watched states (state -> new value), all at once.

        An automation fires at most once for the update, whichever of its `when` items match; the first
        matching item, in spec order, is the one recorded in `fired_by`.
        """
        self._enqueue(("device", device_id, dict(states), now))

    @_locked
    def on_variable(self, variable_id: int, value: str, now) -> None:
        self._enqueue(("variable", variable_id, value, now))

    def _enqueue(self, event: tuple) -> None:
        if len(self._pending) >= PENDING_LIMIT:
            self._overflow(event)
        else:
            self._pending.append(event)

    def _overflow(self, event: tuple) -> None:
        """Drop the new event and say so on each automation that watches it, at most once a minute each."""
        now = event[-1]
        for auto in list(self._autos.values()):
            watching = auto.enabled and auto.switched and (event[0] == "tick" or any(
                isinstance(t, ValueTrigger) and t.kind == event[0] and self._matches(t, event) for t in auto.triggers))
            last = auto.overflow_at
            if watching and (last is None or not 0 <= (now - last).total_seconds() < 60):
                auto.overflow_at = now
                trace = Trace(auto.id, now, {"kind": "engine", "where": "pending list"}, auto.spec["then"])
                trace.outcome = "engine_error"
                trace.detail = f"pending list full ({PENDING_LIMIT} events), possible loop; an event was dropped"
                self._add(auto, trace)

    @staticmethod
    def _matches(trig, event: tuple) -> bool:
        if event[0] == "device":
            return trig.key[0] == event[1] and trig.key[1] in event[2]
        return trig.key == event[1]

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
        """`key` is a variable id, or for kind "device" the device id and `value` the {state: value} dict."""
        for auto in list(self._autos.values()):
            if self._live(auto) and auto.enabled and auto.switched and not auto.tripped:
                self._guard(auto, now, f"{kind} event", lambda auto=auto: self._value_for(auto, kind, key, value, now))

    def _value_for(self, auto: Automation, kind: str, key: Any, value: Any, now) -> None:
        signals = []
        for trig in auto.triggers:  # in spec order, so the first matching `when` item is the one recorded
            if not (isinstance(trig, ValueTrigger) and trig.kind == kind):
                continue
            if kind == "device":
                if trig.key[0] == key and trig.key[1] in value:
                    signals.extend((trig, signal) for signal in trig.on_value(value[trig.key[1]], now))
            elif trig.key == key:
                signals.extend((trig, signal) for signal in trig.on_value(value, now))
        self._dispatch(auto, signals, now, one_firing=True)

    # -- time ------------------------------------------------------------

    @_locked
    def tick(self, now) -> None:
        """Advance delays, queued runs, `for` timers and time-based triggers to `now`."""
        self._enqueue(("tick", now))

    def _tick(self, now) -> None:
        for auto in list(self._autos.values()):
            if self._live(auto) and not auto.tripped:
                self._guard(auto, now, "tick", lambda auto=auto: self._tick_auto(auto, now))

    def _tick_auto(self, auto: Automation, now) -> None:
        self._pump(auto, now)
        if auto.enabled and auto.switched:
            for trig in auto.triggers:
                self._dispatch(auto, [(trig, signal) for signal in trig.tick(self.world, now)], now, False)

    # -- signals, traces -------------------------------------------------

    def _live(self, auto: Automation) -> bool:
        return self._autos.get(auto.id) is auto

    def _guard(self, auto: Automation, now, where: str, work) -> None:
        """One automation's unexpected failure is its own `engine_error` trace; the others carry on."""
        try:
            work()
        except Exception as exc:
            trace = Trace(auto.id, now, {"kind": "engine", "where": where}, auto.spec["then"])
            trace.outcome, trace.detail = "engine_error", reason_of(exc)
            self._add(auto, trace)

    def _add(self, auto: Automation, trace: Trace) -> None:
        ring = self._rings.get(auto.id)
        if ring is not None:
            ring.add(trace)

    def _finished(self, trace: Trace) -> None:
        ring = self._rings.get(trace.automation_id)
        if ring is not None:
            ring.note(trace)

    def _unknown(self, auto: Automation, trig, detail: str, now, once_a_day: bool = True,
                 slot: str = "unknown_date") -> None:
        if once_a_day:
            if getattr(trig, slot) == now.date():
                return
            setattr(trig, slot, now.date())
        trace = Trace(auto.id, now, trig.base_fired_by(), auto.spec["then"])
        trace.outcome, trace.detail = "trigger_unknown", detail
        self._add(auto, trace)

    def _dispatch(self, auto: Automation, signals: list, now, one_firing: bool) -> None:
        """Act on what triggers reported. One event makes one firing: the first matching item is recorded."""
        fired = False
        for trig, signal in signals:
            if signal.kind == HOLD:  # a hold that ran its time is a firing of its own
                self._fire(auto, signal.info, now)
            elif signal.kind == FIRE:
                if not (one_firing and fired):
                    self._fire(auto, signal.info, now)
                fired = True
            elif signal.kind == UNKNOWN:
                self._unknown(auto, trig, signal.detail, now, slot=signal.slot)
            elif signal.kind == MISSED:
                trace = Trace(auto.id, now, signal.info, auto.spec["then"])
                trace.outcome, trace.detail = "missed", signal.detail
                self._add(auto, trace)

    # -- firing and running ----------------------------------------------

    def _fire(self, auto: Automation, fired_by: dict, now) -> None:
        if not self._live(auto) or auto.tripped:
            return
        trace = Trace(auto.id, now, fired_by, auto.spec["then"])
        verdict, tree = evaluate(auto.spec.get("if", []), self.world, now, _due_day(fired_by))
        trace.conditions = plain(tree)
        if verdict != TRUE:
            trace.outcome = "conditions_false" if verdict == FALSE else "conditions_unknown"
            self._add(auto, trace)
            return
        busy = auto.current is not None
        if busy and auto.mode == "skip":
            trace.outcome, trace.detail = "skipped_busy", "a run of this automation is still in progress"
            self._add(auto, trace)
            return
        if busy and auto.mode == "queue" and len(auto.queue) >= QUEUE_LIMIT:
            trace.outcome = "skipped_busy"
            trace.detail = f"a run is in progress and the queue is full ({QUEUE_LIMIT} runs waiting)"
            self._add(auto, trace)
            return
        if self._runaway(auto, trace, now):
            return
        run = Run(trace)
        if not busy:
            auto.current, trace.outcome = run, "running"
        elif auto.mode == "restart":
            self._abandon(auto.current, "restarted by a newer firing")
            auto.current, trace.outcome = run, "running"
        else:
            auto.queue.append(run)
            trace.outcome = "queued"
        self._add(auto, trace)
        self._pump(auto, now)

    def _runaway(self, auto: Automation, trace: Trace, now) -> bool:
        """Count a run start. More than RUNAWAY_LIMIT in RUNAWAY_WINDOW_SECONDS trips the automation."""
        # Half-open: exactly 60 s old is out. A start from the future (the clock was set back) is out too.
        auto.starts = deque(t for t in auto.starts if 0 <= (now - t).total_seconds() < RUNAWAY_WINDOW_SECONDS)
        auto.starts.append(now)
        if len(auto.starts) <= RUNAWAY_LIMIT:
            return False
        auto.tripped = True
        trace.outcome = "tripped"
        trace.detail = (f"{len(auto.starts)} runs started within {RUNAWAY_WINDOW_SECONDS} seconds "
                        f"(limit {RUNAWAY_LIMIT}); stopped until the automation is loaded again")
        self._add(auto, trace)
        self._drop_runs(auto, "the automation was tripped by the runaway breaker")
        return True

    def _pump(self, auto: Automation, now) -> None:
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

    def _advance(self, auto: Automation, run: Run, now) -> bool:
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

    def _abandon(self, run: Run, why: str) -> None:
        run.abandoned = True
        run.trace.outcome, run.trace.detail = "abandoned", why
        self._finished(run.trace)

    def _drop_runs(self, auto: Automation, why: str) -> None:
        for run in ([auto.current] if auto.current else []) + auto.queue:
            self._abandon(run, why)
        auto.current, auto.queue = None, []
