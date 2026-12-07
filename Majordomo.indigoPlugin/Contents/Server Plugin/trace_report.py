"""Turns engine traces into event-log lines (pure Python, no `indigo`).

Each trace is reported once, when its outcome is final. Levels: `ran` info; `conditions_unknown`,
`trigger_unknown`, `missed`, `skipped_busy`, `abandoned` warning; `failed`, `tripped`, `engine_error` error;
`conditions_false`, `running` and `queued` debug. An identical line for one automation is written at most once a
minute.
"""

import logging
from datetime import timedelta

LEVELS = {
    "ran": logging.INFO,
    "conditions_unknown": logging.WARNING, "trigger_unknown": logging.WARNING, "missed": logging.WARNING,
    "skipped_busy": logging.WARNING, "abandoned": logging.WARNING,
    "failed": logging.ERROR, "tripped": logging.ERROR, "engine_error": logging.ERROR,
    "conditions_false": logging.DEBUG, "running": logging.DEBUG, "queued": logging.DEBUG,
}
LIVE = ("running", "queued")
RATE_LIMIT = timedelta(seconds=60)


def _reasons(node: dict, out: list) -> list:
    if "reason" in node and "children" not in node:
        out.append(f"{node.get('detail', node.get('kind', '?'))}: {node['reason']}")
    for child in node.get("children", []):
        _reasons(child, out)
    return out


def describe(name: str, automation_id: str, trace) -> str:
    """One line: the automation, the outcome, and the reason or failing step."""
    line = f"automation {name!r} ({automation_id}): {trace.outcome}"
    if trace.outcome == "failed":
        for rec in trace.steps:
            if rec["status"] == "failed":
                kind = next(iter(rec["step"]), "?")
                return f"{line} at step {rec['index'] + 1} ({kind}): {rec.get('error')}"
        return f"{line}: {trace.detail}"
    if trace.outcome == "conditions_unknown":
        reasons = _reasons(trace.conditions or {}, [])
        return f"{line}: {'; '.join(reasons[:3]) or 'a condition could not be decided'}"
    if trace.outcome == "ran" and "new" in trace.fired_by:
        return f"{line} (value {trace.fired_by['new']!r})"
    if trace.detail:
        return f"{line}: {trace.detail}"
    return line


class TraceReporter:
    def __init__(self, logger, engine):
        self._log = logger
        self._engine = engine
        self._seen: dict = {}  # id(trace) -> (trace, last outcome reported); the trace is held so its id stays unique
        self._said: dict = {}  # (automation id, line) -> when it was last written
        self._held_back: dict = {}  # automation id -> {"count", "line", "outcome", "at"}: lines suppressed since

    def report(self, automations: dict, now) -> None:
        """`automations` is id -> {"name": ...}. Writes a line for every trace not yet reported.

        A trace counts as reported only after its line was written, so a failing logger loses nothing.
        """
        live_keys = set()
        for auto_id, info in automations.items():
            try:
                traces = self._engine.traces(auto_id)
            except KeyError:
                continue
            live_keys.update(id(t) for t in traces)
            self._report_traces(auto_id, info.get("name") or auto_id, traces, now)
        for key in set(self._seen) - live_keys:
            del self._seen[key]
        self._flush_held(now)
        for key in [k for k, at in self._said.items() if not 0 <= (now - at).total_seconds() < 60]:
            del self._said[key]

    def report_removed(self, auto_id: str, name: str, traces: list, now) -> None:
        """The traces of an automation that has just been removed (they are no longer in the engine)."""
        self._report_traces(auto_id, name or auto_id, traces, now)
        for trace in traces:
            self._seen.pop(id(trace), None)

    def _report_traces(self, auto_id: str, name: str, traces: list, now) -> None:
        for trace in traces:
            key, outcome = id(trace), trace.outcome
            if outcome is None or (key in self._seen and self._seen[key][1] == outcome):
                continue
            if outcome in LIVE and key in self._seen:
                continue
            self._write(auto_id, describe(name, auto_id, trace), outcome, now)
            self._seen[key] = (trace, outcome)  # only now: a line that could not be written is tried again

    def _flush_held(self, now) -> None:
        """A minute that ended with suppressed repeats and no further line: say how many there were."""
        for auto_id, held in list(self._held_back.items()):
            if not 0 <= (now - held["at"]).total_seconds() < RATE_LIMIT.total_seconds():
                del self._held_back[auto_id]
                self._log.log(LEVELS.get(held["outcome"], logging.WARNING),
                              f"{held['line']} ({held['count']} more like the last in the past minute)")

    def _write(self, auto_id: str, line: str, outcome: str, now) -> None:
        key = (auto_id, line)
        said = self._said.get(key)
        if said is not None and 0 <= (now - said).total_seconds() < RATE_LIMIT.total_seconds():
            held = self._held_back.setdefault(auto_id, {"count": 0, "line": line, "outcome": outcome, "at": said})
            held["count"] += 1
            return
        held = self._held_back.get(auto_id)
        if held:
            line = f"{line} ({held['count']} more like the last in the past minute)"
        self._log.log(LEVELS.get(outcome, logging.WARNING), line)
        self._held_back.pop(auto_id, None)
        self._said[key] = now
