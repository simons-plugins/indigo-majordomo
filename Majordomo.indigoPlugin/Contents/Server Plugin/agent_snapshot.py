"""An immutable picture of what the engine and the store know, for the agent actions to read (no `indigo`).

Threading: only the plugin's loop builds one (it is the only caller of the engine and the store) and publishes it
by replacing a single attribute. Action callbacks run on another thread and only ever read the object that
attribute holds. Everything here is a frozen dataclass of strings, numbers and tuples, so a reader that holds a
snapshot sees one consistent moment however long it holds it, and nothing a reader does can reach the engine.
"""

import json
import weakref
from dataclasses import dataclass
from datetime import datetime

from engine_trace import LIVE_OUTCOMES

_dumps = json.dumps  # one name for every trace serialisation, so a test can count them


class TraceTexts:
    """The JSON text of finished traces, so a build serialises only the new and the live ones.

    Keyed weakly on the trace object: a trace that falls off its ring takes its text with it. A trace whose outcome
    is not final (none yet, `running`, `queued`) is never stored, because it still changes; the engine does not
    change a trace once it has a final outcome.
    """

    def __init__(self):
        self._texts = weakref.WeakKeyDictionary()

    def __len__(self) -> int:
        return len(self._texts)

    def text(self, trace) -> str:
        cached = self._texts.get(trace)
        if cached is not None:
            return cached
        final = trace.outcome is not None and trace.outcome not in LIVE_OUTCOMES
        text = _dumps(trace.to_dict(), allow_nan=False)
        if final:
            self._texts[trace] = text
        return text


@dataclass(frozen=True)
class Outcome:
    """How one firing ended. All empty when there is none."""

    outcome: str = ""
    detail: str = ""
    when: str = ""


@dataclass(frozen=True)
class Entry:
    """One loaded automation. `error` is set (and the rest empty) when its entry could not be built."""

    id: str
    name: str
    enabled: bool
    file: str
    error: str = ""
    loaded_at: str = ""  # when this automation's trace history began
    tripped: bool = False
    kept: int = 0
    dropped: tuple = ()  # ((outcome, count), ...)
    last_problem: Outcome = Outcome()
    last_trace: Outcome = Outcome()
    spec_text: str = ""  # the text of the file as it was loaded
    switch: str = "none"  # on, off, waiting, problem, or none (the rule has no device)
    device_id: int = 0  # 0 when there is no device
    summary_line: str = ""  # one plain-English line, from describe.summarise
    traces: tuple = ()  # each trace as JSON text, oldest first


@dataclass(frozen=True)
class FailedFile:
    file: str
    since: str
    problems: tuple  # ((path, kind, message), ...)


@dataclass(frozen=True)
class Snapshot:
    built_at: str  # wall time with a UTC offset, for people
    started_at: str  # when the plugin started, with a UTC offset
    built_mono: float  # the loop's monotonic clock when it was built, for the age
    plugin_version: str
    folder: str
    folder_error: str
    dropped_events: int
    entries: tuple
    failed_files: tuple
    ignored_files: tuple  # ((file, reason), ...)
    problems: tuple  # ((key, message, since, count), ...)
    pending_files: tuple  # file names whose current version has not been processed yet
    first_scan_done: bool  # a scan has processed every file seen since start; until then the entries are partial


def _outcome(trace) -> Outcome:
    """From a trace object or its dict (the engine's summary gives the last problem as a dict)."""
    if not trace:
        return Outcome()
    if isinstance(trace, dict):
        return Outcome(str(trace["outcome"] or ""), str(trace["detail"] or ""), str(trace["when"] or ""))
    return Outcome(str(trace.outcome or ""), str(trace.detail or ""), trace.when.isoformat())


def _entry(auto_id: str, info: dict, text: str, loaded_at: str, engine, cache: TraceTexts, device: dict) -> Entry:
    try:
        summary = engine.summary(auto_id)
        traces = engine.traces(auto_id)  # the engine's own objects: copied to text here, never kept
        texts = tuple(cache.text(t) for t in traces)
        return Entry(
            id=auto_id, name=info["name"], enabled=info["enabled"], file=info["file"], loaded_at=loaded_at,
            tripped=bool(summary["tripped"]), kept=int(summary["kept"]),
            dropped=tuple(sorted((str(k), int(v)) for k, v in summary["dropped"].items())),
            last_problem=_outcome(summary["last_problem"]), last_trace=_outcome(traces[-1] if traces else None),
            spec_text=text, traces=texts, switch=device.get("switch", "none"),
            device_id=int(device.get("deviceId", 0)), summary_line=device.get("summary", ""))
    except Exception as exc:  # one automation that cannot be read must not hide the others
        return Entry(id=auto_id, name=info["name"], enabled=info["enabled"], file=info["file"], loaded_at=loaded_at,
                     switch=device.get("switch", "none"), device_id=int(device.get("deviceId", 0)),
                     summary_line=device.get("summary", ""), error=f"this automation could not be read just now: {type(exc).__name__}: {exc}")


def build_snapshot(store, engine, problems, now: datetime, mono: float, dropped_events: int,
                   plugin_version: str, started_at: str, cache: TraceTexts, devices: dict = None) -> Snapshot:
    """Read the store, the engine, the problems and the automation devices (`devices`: automation id -> switch,
    device id and summary line) once. Call only from the loop."""
    devices = devices or {}
    texts, times = store.loaded_texts(), store.loaded_times()
    entries = tuple(_entry(auto_id, info, texts.get(auto_id, ""), times.get(auto_id, ""), engine, cache,
                           devices.get(auto_id, {}))
                    for auto_id, info in sorted(store.loaded().items()))
    failed = tuple(FailedFile(f["file"], f["since"] or "",
                              tuple((p["path"], p["kind"], p["message"]) for p in f["problems"]))
                   for f in store.failed_files())
    return Snapshot(
        built_at=now.astimezone().isoformat(timespec="seconds"), started_at=started_at, built_mono=mono,
        plugin_version=plugin_version,
        folder=store.folder, folder_error=store.folder_error or "", dropped_events=dropped_events, entries=entries,
        failed_files=failed, ignored_files=tuple((i["file"], i["reason"]) for i in store.ignored_files()),
        problems=tuple((p["key"], p["message"], p["since"], p["count"]) for p in problems.current()),
        pending_files=tuple(store.pending_files()), first_scan_done=bool(store.first_scan_complete))
