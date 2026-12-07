"""The record of one firing (pure Python, no `indigo`)."""

import math
from datetime import datetime
from typing import Any, Optional

OUTCOMES = ("ran", "conditions_false", "conditions_unknown", "failed", "skipped_busy", "abandoned",
            "trigger_unknown")

STEP_OK = "ok"
STEP_FAILED = "failed"
STEP_NOT_RUN = "not run"


def jsonable(value: Any) -> Any:
    """Return `value` if json.dumps accepts it as is, else its repr (a trace must always serialise)."""
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, (int, float)) and not (isinstance(value, float) and not math.isfinite(value)):
        return value
    return repr(value)


class Trace:
    """What fired an automation, what its conditions said, what each step did, and how it ended."""

    def __init__(self, automation_id: str, when: datetime, fired_by: dict, steps: list):
        self.automation_id = automation_id
        self.when = when
        self.fired_by = fired_by
        self.conditions: Optional[dict] = None
        self.steps = [{"index": i, "step": step, "status": STEP_NOT_RUN} for i, step in enumerate(steps)]
        self.outcome: Optional[str] = None
        self.detail: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "automation_id": self.automation_id,
            "when": self.when.isoformat(),
            "fired_by": self.fired_by,
            "conditions": self.conditions,
            "steps": [dict(rec) for rec in self.steps],
            "outcome": self.outcome,
            "detail": self.detail,
        }
