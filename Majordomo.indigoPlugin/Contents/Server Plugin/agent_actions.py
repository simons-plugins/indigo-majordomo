"""The read-only actions an AI agent calls through another plugin's `executeAction` (docs/agent-actions.md).

No `indigo` import. Threading: these run on an Indigo callback thread, never on the loop. They read ONE immutable
`Snapshot` (`get_snapshot()`), and never touch the engine or the spec store. `validate` is the one action that
does more: it calls the pure validators and the resolver, which hold no state of their own, and loads or saves
nothing.

Return values. Indigo turns an action's return value into XML, so a dict key that is not a valid XML name (an
automation id such as "123", say) makes the CALLER hang for about five minutes. So:
- every dict has fixed, letters-only keys, at every depth; ids, file names and other user text are values in
  lists of objects, never keys;
- anything shaped by the user (a spec, a trace) is JSON text inside one fixed key;
- every reply passes `check_bridge` before it leaves, and a reply that fails it is replaced by a plain failure;
- text has the characters XML cannot hold replaced.
Every reply has the same envelope: `ok` (bool) and `error` (text, empty when ok), then the keys of its action,
all always present.
"""

import json
import os
import re
from typing import Callable, Optional

from engine import TRACE_LIMIT
from reference_validation import LOOKUP_FAILED, check_references
from spec_validation import ROOT, Problem, validate_spec_text

SPEC_REFERENCE_FILE = "spec-reference.md"
DEFAULT_TRACES = 10
STALE_AFTER_SECONDS = 30.0  # the loop publishes at least once a second; much older means the loop is stuck
MAX_IDS_LISTED = 20

_KEY = re.compile(r"[A-Za-z]+")
_XML_BAD = re.compile("[^\t\n\r\x20-퟿-�\U00010000-\U0010ffff]")

_OUTCOME = {"outcome": "", "detail": "", "when": ""}
_SUMMARY = {"tripped": False, "kept": 0, "dropped": [], "lastProblem": _OUTCOME, "lastTrace": _OUTCOME}
_EMPTY = {
    "spec_reference": {"format": "", "text": "", "pluginVersion": ""},
    "list": {"snapshotAt": "", "stale": False, "pluginVersion": "", "folder": "", "folderError": "",
             "droppedEvents": 0, "count": 0, "automations": [], "failedFileCount": 0, "failedFiles": [],
             "ignoredFiles": [], "problemCount": 0, "problems": []},
    "get": {"snapshotAt": "", "stale": False, "id": "", "name": "", "enabled": False, "file": "",
            "summary": _SUMMARY, "specJson": ""},
    "traces": {"snapshotAt": "", "stale": False, "id": "", "total": 0, "returned": 0, "tracesJson": "[]"},
    "validate": {"valid": False, "referencesChecked": False, "problemCount": 0, "problems": []},
}


class CallError(Exception):
    """The call itself is wrong or cannot be answered; the message tells the agent what to do about it."""


def fail_reply(action: str, message: str) -> dict:
    """The reply for a call that could not be answered: ok false, the message, and the action's keys empty."""
    return dict({"ok": False, "error": _clean(message)}, **_EMPTY[action])


def _clean(value):
    """Replace the characters XML 1.0 cannot hold, in every string, so Indigo can serialise the reply."""
    if isinstance(value, str):
        return _XML_BAD.sub("�", value)
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    return value


def check_bridge(value, where: str = "reply") -> None:
    """Raise ValueError unless Indigo can carry `value` (see the module docstring)."""
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or not _KEY.fullmatch(key):
                raise ValueError(f"{where}: key {key!r} is not letters only")
            check_bridge(item, f"{where}.{key}")
    elif isinstance(value, list):
        for i, item in enumerate(value):
            check_bridge(item, f"{where}[{i}]")
    elif value is None:
        raise ValueError(f"{where}: None (an action that returns None looks like no answer at all)")
    elif isinstance(value, (bool, int, str)):
        pass
    elif isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise ValueError(f"{where}: {value!r} is not a finite number")
    else:
        raise ValueError(f"{where}: a {type(value).__name__} does not cross the Indigo action bridge")


def read_spec_reference(plugin_folder: Optional[str]) -> tuple:
    """(text, error) of the spec reference shipped inside the bundle. `plugin_folder` is `pluginFolderPath`."""
    if not plugin_folder:
        return "", "the plugin does not know where its bundle is, so the spec reference could not be read"
    path = os.path.join(plugin_folder, "Contents", "Server Plugin", SPEC_REFERENCE_FILE)
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
    except (OSError, UnicodeDecodeError) as exc:
        return "", f"could not read the spec reference {path}: {type(exc).__name__}: {exc}"
    if not text.strip():
        return "", f"the spec reference {path} is empty"
    return text, ""


def _whole_number(raw) -> Optional[int]:
    """An int, or text of one (props may arrive as text); None for anything else, including a bool or a float."""
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    if isinstance(raw, str) and re.fullmatch(r"\s*[0-9]+\s*", raw):
        return int(raw)
    return None


def _problem(p: Problem) -> dict:
    return {"path": p.path, "kind": p.kind, "message": p.message}


def _outcome(o) -> dict:
    return {"outcome": o.outcome, "detail": o.detail, "when": o.when}


def _summary(entry) -> dict:
    return {"tripped": entry.tripped, "kept": entry.kept,
            "dropped": [{"outcome": k, "count": n} for k, n in entry.dropped],
            "lastProblem": _outcome(entry.last_problem), "lastTrace": _outcome(entry.last_trace)}


class AgentActions:
    def __init__(self, get_snapshot: Callable, resolver, spec_reference: tuple, mono: Callable, logger,
                 plugin_version: str):
        self._version = plugin_version
        self._get_snapshot = get_snapshot
        self._resolver = resolver
        self._reference = spec_reference  # (text, error)
        self._mono = mono
        self._log = logger

    def run(self, action: str, props) -> dict:
        """Answer one action. Never raises, and never returns something Indigo could not carry."""
        try:
            payload = getattr(self, "_" + action)(props)
            reply = _clean(dict({"ok": True, "error": ""}, **dict(_EMPTY[action], **payload)))
            check_bridge(reply)
            return reply
        except CallError as exc:
            return fail_reply(action, str(exc))
        except Exception as exc:  # a bug here must reach the agent as a failure, not hang it or look like success
            self._log.exception(f"agent action {action!r} failed")
            return fail_reply(action, f"internal error in the {action} action ({type(exc).__name__}: {exc}); "
                                      "this is a bug in the plugin, see the Indigo event log")

    # -- helpers -------------------------------------------------------------------

    def _snapshot(self):
        snap = self._get_snapshot()
        if snap is None:
            raise CallError("the plugin has not published its first snapshot yet: it is still starting, or it "
                            "failed to start (see the Indigo event log). This is not an empty list of automations; "
                            "wait a few seconds and call again")
        return snap, {"snapshotAt": snap.built_at, "stale": self._mono() - snap.built_mono > STALE_AFTER_SECONDS}

    @staticmethod
    def _text(props, name: str, what: str) -> str:
        value = props.get(name) if props is not None else None
        if value is None or value == "":
            got = sorted(str(k) for k in props) if props is not None else []
            raise CallError(f"missing prop {name!r} ({what}). Pass it in the props of the executeAction call; "
                            f"props received: {got}")
        if not isinstance(value, str):
            raise CallError(f"prop {name!r} must be text ({what}), not {type(value).__name__}")
        return value

    def _entry(self, props):
        snap, meta = self._snapshot()
        auto_id = self._text(props, "id", "the automation id, as listed by the list action")
        entry = next((e for e in snap.entries if e.id == auto_id), None)
        if entry is None:
            ids = [e.id for e in snap.entries]
            more = f" and {len(ids) - MAX_IDS_LISTED} more" if len(ids) > MAX_IDS_LISTED else ""
            shown = ", ".join(ids[:MAX_IDS_LISTED]) + more
            failed = " If its file failed to load, see failedFiles in the list action." if snap.failed_files else ""
            raise CallError(f"no automation with id {auto_id!r} is loaded. Loaded ids: {shown or '(none)'}. "
                            f"Call the list action for the current ids.{failed}")
        if entry.error:
            raise CallError(f"automation {auto_id!r} {entry.error}; try again in a few seconds")
        return entry, meta

    # -- the actions -------------------------------------------------------------------

    def _spec_reference(self, props) -> dict:
        text, error = self._reference
        if error:
            raise CallError(error)
        return {"format": "markdown", "text": text, "pluginVersion": self._version}

    def _list(self, props) -> dict:
        snap, meta = self._snapshot()
        automations = []
        for e in snap.entries:
            item = {"id": e.id, "name": e.name, "enabled": e.enabled, "file": e.file, "error": e.error}
            item.update(_summary(e))
            automations.append(item)
        failed = [{"file": f.file, "since": f.since, "problems": [{"path": p, "kind": k, "message": m}
                                                                  for p, k, m in f.problems]}
                  for f in snap.failed_files]
        problems = [{"key": k, "message": m, "since": s, "count": n} for k, m, s, n in snap.problems]
        return dict(meta, pluginVersion=snap.plugin_version, folder=snap.folder, folderError=snap.folder_error,
                    droppedEvents=snap.dropped_events, count=len(automations), automations=automations,
                    failedFileCount=len(failed), failedFiles=failed,
                    ignoredFiles=[{"file": f, "reason": r} for f, r in snap.ignored_files],
                    problemCount=len(problems), problems=problems)

    def _get(self, props) -> dict:
        entry, meta = self._entry(props)
        return dict(meta, id=entry.id, name=entry.name, enabled=entry.enabled, file=entry.file,
                    summary=_summary(entry), specJson=entry.spec_text)

    def _traces(self, props) -> dict:
        entry, meta = self._entry(props)
        raw = props.get("limit")
        limit = DEFAULT_TRACES
        if raw is not None and raw != "":
            limit = _whole_number(raw)
            if limit is None or not 1 <= limit <= TRACE_LIMIT:
                raise CallError(f"prop 'limit' must be a whole number from 1 to {TRACE_LIMIT}, got {raw!r}; "
                                f"leave it out for the newest {DEFAULT_TRACES}")
        newest_first = list(reversed(entry.traces))[:limit]
        return dict(meta, id=entry.id, total=len(entry.traces), returned=len(newest_first),
                    tracesJson="[" + ",".join(newest_first) + "]")

    def _validate(self, props) -> dict:
        text = self._text(props, "spec", "the automation spec as JSON text")
        problems = validate_spec_text(text)
        invalid_json = next((p for p in problems if p.kind == "invalid_json"), None)
        if invalid_json is not None:
            raise CallError(f"the spec is not valid JSON: {invalid_json.message}. Fix the JSON text and call "
                            "validate again (pass the document as one string)")
        checked = False
        if not problems:
            try:
                problems = check_references(json.loads(text), self._resolver, check_names=True)
                checked = True
            except Exception as exc:  # a lookup that failed in a way nobody classified is not a pass
                problems = [Problem(ROOT, f"checking references failed unexpectedly ({type(exc).__name__}: {exc}); "
                                          "this says nothing about the spec", LOOKUP_FAILED)]
        return {"valid": not problems, "referencesChecked": checked, "problemCount": len(problems),
                "problems": [_problem(p) for p in problems]}
