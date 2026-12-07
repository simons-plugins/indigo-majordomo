"""The engine's records of what is loaded and what is running (pure Python, no `indigo`)."""

from collections import deque
from typing import NamedTuple, Optional

from engine_trace import Trace
from engine_triggers import make_trigger


class InvalidSpec(ValueError):
    """A spec that has not passed `validate_spec`. `problems` holds the list."""

    def __init__(self, problems: list):
        super().__init__("; ".join(str(p) for p in problems))
        self.problems = problems


class Watched(NamedTuple):
    device_states: frozenset  # of (device_id, state)
    variables: frozenset  # of variable ids


class Run:
    def __init__(self, trace: Trace):
        self.trace = trace
        self.idx = 0
        self.wake = None
        self.abandoned = False


class Automation:
    def __init__(self, spec: dict, now):
        self.spec = spec
        self.id = spec["id"]
        self.enabled = spec.get("enabled", True)
        self.switched = True  # the rule's Indigo device is on (set by the engine from `switch_of` or `set_switch`)
        self.mode = spec.get("mode", "skip")
        self.triggers = [make_trigger(i, item, now) for i, item in enumerate(spec["when"])]
        self.current: Optional[Run] = None
        self.queue: list = []
        self.starts: deque = deque()  # when recent runs started, for the runaway breaker
        self.tripped = False
        self.overflow_at = None  # the last time a dropped event was recorded against this automation
