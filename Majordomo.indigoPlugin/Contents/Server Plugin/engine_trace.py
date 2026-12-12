"""The record of one firing, and the ring that keeps them (pure Python, no `indigo`)."""

import math
from datetime import datetime
from typing import Any, Optional

OUTCOMES = ("running", "queued", "ran", "conditions_false", "conditions_unknown", "failed", "skipped_busy",
            "abandoned", "trigger_unknown", "missed", "engine_error", "tripped")
LIVE_OUTCOMES = ("running", "queued")
PROBLEM_OUTCOMES = ("failed", "engine_error", "tripped")

STEP_OK = "ok"
STEP_FAILED = "failed"
STEP_NOT_RUN = "not run"

_MAX_DEPTH = 30


def safe_repr(value: Any) -> str:
    try:
        return repr(value)
    except Exception:  # a hostile __repr__ must not break a trace
        return f"<unrepresentable {type(value).__name__}>"


def plain(value: Any, _depth: int = 0) -> Any:
    """A deep copy of `value` that `json.dumps(..., allow_nan=False)` accepts.

    Anything JSON cannot hold (NaN, infinity, sets, bytes, objects, a structure nested too deep) becomes
    `{"repr": ..., "type": ...}`, so it cannot be mistaken for text.
    """
    kind = type(value)
    if value is None or kind is str or kind is bool:
        return value
    if _depth < _MAX_DEPTH:
        if isinstance(value, bool):
            return bool(value)
        if isinstance(value, int):
            return int(value)
        if isinstance(value, float) and math.isfinite(value):
            return float(value)
        if isinstance(value, str):
            return str.__str__(value)
        if isinstance(value, dict):
            return {k if isinstance(k, str) else safe_repr(k): plain(v, _depth + 1) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [plain(v, _depth + 1) for v in value]
    return {"repr": safe_repr(value), "type": kind.__name__}


def value_kind(value: Any) -> str:
    """What a value is, for comparing like with like: `switch` (true/false), `number`, `text`, `nothing`, or the type's
    name. A switch is not a number and a number is not text, whatever they look like."""
    if value is None:
        return "nothing"
    if isinstance(value, bool):
        return "switch"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "text"
    return type(value).__name__


def kind_phrase(value: Any) -> str:
    """A value with its kind said: `a switch (on)`, `the number 5`, `the text "on"`, `nothing`."""
    kind = value_kind(value)
    if kind == "switch":
        return f"a switch ({'on' if value else 'off'})"
    if kind == "number":
        return f"the number {int(value) if isinstance(value, float) and value.is_integer() else value}"
    if kind == "text":
        return f'the text "{value}"'
    return "nothing" if kind == "nothing" else f"a value of type {kind}"


class Trace:
    """What fired an automation, what its conditions said, what each step did, and how it ended.

    A run's trace exists from the moment it does (outcome `running` or `queued`) and is updated in place.
    """

    def __init__(self, automation_id: str, when: datetime, fired_by: dict, steps: list):
        self.automation_id = automation_id
        self.when = when
        self.fired_by = plain(fired_by)
        self.conditions: Optional[dict] = None
        self.steps = [{"index": i, "step": plain(step), "status": STEP_NOT_RUN, "at": None}
                      for i, step in enumerate(steps)]
        self.outcome: Optional[str] = None
        self.detail: Optional[str] = None

    def to_dict(self) -> dict:
        """A deep copy as plain data; changing it changes nothing in the engine."""
        return {
            "automation_id": self.automation_id,
            "when": self.when.isoformat(),
            "fired_by": plain(self.fired_by),
            "conditions": plain(self.conditions),
            "steps": plain(self.steps),
            "outcome": self.outcome,
            "detail": self.detail,
        }


class Ring:
    """The last `limit` traces of one automation, a count of what fell off by outcome, and the last problem.

    A trace that is still `running` or `queued` is never evicted: the oldest finished one goes instead,
    so what is dropped is always counted under a final outcome.
    """

    def __init__(self, limit: int):
        self.limit = limit
        self.items: list = []
        self.dropped: dict = {}
        self.last_problem: Optional[Trace] = None
        self.ran = 0  # runs that finished with outcome `ran`, counted beyond what the ring keeps

    def add(self, trace: Trace) -> None:
        self.items.append(trace)
        if len(self.items) > self.limit:
            finished = [i for i, old in enumerate(self.items) if old.outcome not in LIVE_OUTCOMES]
            gone = self.items.pop(finished[0] if finished else 0)
            self.dropped[gone.outcome] = self.dropped.get(gone.outcome, 0) + 1
        self.note(trace)

    def note(self, trace: Trace) -> None:
        """Call whenever a trace reaches its final outcome."""
        if trace.outcome == "ran":
            self.ran += 1
        if trace.outcome in PROBLEM_OUTCOMES:
            self.last_problem = trace

    def summary(self) -> dict:
        return {"kept": len(self.items), "dropped": dict(self.dropped), "runs": self.ran,
                "last_problem": self.last_problem.to_dict() if self.last_problem else None}
