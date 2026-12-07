"""An immutable picture of what the engine and the store know, for the agent actions to read (no `indigo`).

Threading: only the plugin's loop builds one (it is the only caller of the engine and the store) and publishes it
by replacing a single attribute. Action callbacks run on another thread and only ever read the object that
attribute holds. Everything here is a frozen dataclass of strings, numbers and tuples, so a reader that holds a
snapshot sees one consistent moment however long it holds it, and nothing a reader does can reach the engine.
"""

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Optional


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
    tripped: bool = False
    kept: int = 0
    dropped: tuple = ()  # ((outcome, count), ...)
    last_problem: Outcome = Outcome()
    last_trace: Outcome = Outcome()
    spec_text: str = ""  # the text of the file as it was loaded
    traces: tuple = ()  # each trace as JSON text, oldest first


@dataclass(frozen=True)
class FailedFile:
    file: str
    since: str
    problems: tuple  # ((path, kind, message), ...)


@dataclass(frozen=True)
class Snapshot:
    built_at: str  # wall time with a UTC offset, for people
    built_mono: float  # the loop's monotonic clock when it was built, for the age
    plugin_version: str
    folder: str
    folder_error: str
    dropped_events: int
    entries: tuple
    failed_files: tuple
    ignored_files: tuple  # ((file, reason), ...)
    problems: tuple  # ((key, message, since, count), ...)


def _outcome(trace: Optional[dict]) -> Outcome:
    if not trace:
        return Outcome()
    return Outcome(str(trace["outcome"] or ""), str(trace["detail"] or ""), str(trace["when"] or ""))


def _entry(auto_id: str, info: dict, text: str, engine) -> Entry:
    try:
        summary = engine.summary(auto_id)
        traces = engine.traces(auto_id)  # the engine's own objects: copied to text here, never kept
        texts = tuple(json.dumps(t.to_dict(), allow_nan=False) for t in traces)
        last = traces[-1].to_dict() if traces else None
        return Entry(
            id=auto_id, name=info["name"], enabled=info["enabled"], file=info["file"],
            tripped=bool(summary["tripped"]), kept=int(summary["kept"]),
            dropped=tuple(sorted((str(k), int(v)) for k, v in summary["dropped"].items())),
            last_problem=_outcome(summary["last_problem"]), last_trace=_outcome(last),
            spec_text=text, traces=texts)
    except Exception as exc:  # one automation that cannot be read must not hide the others
        return Entry(id=auto_id, name=info["name"], enabled=info["enabled"], file=info["file"],
                     error=f"this automation could not be read just now: {type(exc).__name__}: {exc}")


def build_snapshot(store, engine, problems, now: datetime, mono: float, dropped_events: int,
                   plugin_version: str) -> Snapshot:
    """Read the store, the engine and the problems once. Call only from the loop."""
    texts = store.loaded_texts()
    entries = tuple(_entry(auto_id, info, texts.get(auto_id, ""), engine)
                    for auto_id, info in sorted(store.loaded().items()))
    failed = tuple(FailedFile(f["file"], f["since"] or "",
                              tuple((p["path"], p["kind"], p["message"]) for p in f["problems"]))
                   for f in store.failed_files())
    return Snapshot(
        built_at=now.astimezone().isoformat(timespec="seconds"), built_mono=mono, plugin_version=plugin_version,
        folder=store.folder, folder_error=store.folder_error or "", dropped_events=dropped_events, entries=entries,
        failed_files=failed, ignored_files=tuple((i["file"], i["reason"]) for i in store.ignored_files()),
        problems=tuple((p["key"], p["message"], p["since"], p["count"]) for p in problems.current()))
