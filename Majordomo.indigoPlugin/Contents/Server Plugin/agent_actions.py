"""The actions an AI agent calls through another plugin's `executeAction` (docs/agent-actions.md).

No `indigo` import. Threading: these run on an Indigo callback thread, never on the loop. They read ONE immutable
`Snapshot` (`get_snapshot()`), and never touch the engine or the spec store. `validate` does more: it calls the pure
validators and the resolver, which hold no state of their own, and loads or saves nothing. `apply` and `delete` are
the two that write: they write or remove a spec FILE in the automations folder (an atomic write, under a lock) and
nothing else. The loop notices the file, loads it, saves its version and makes its device, as it does for a file a
person edits; `AppliedTexts` is how the loop learns that a version came from `apply` and why (ADR-0009).
`remove_devices` is the exception that does reach the loop's data: it hands a `LoopRequest` to the loop and waits, and
the loop does the work with the menu item's own code (ADR-0016); this thread never touches a device.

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
import threading
from datetime import datetime
from typing import Callable, Optional

import device_policy
from describe import clipped_lead, summarise
from engine import TRACE_LIMIT
from explain import ExplainWorld, NOTHING_ASSUMED, explain, live_values_used, parse_assume, parse_at
from plugin_action_check import ActionReview, review_plugin_actions
from reference_validation import LOOKUP_FAILED, NOT_FOUND, check_references
from spec_validation import ID_RE, ROOT, Problem, validate_spec_text
from spec_versions import VersionError

SPEC_REFERENCE_FILE = "spec-reference.md"
DEFAULT_TRACES = 10
MAX_SPEC_CHARS = 256 * 1024
MAX_LIMIT_CHARS = 3
STALE_AFTER_SECONDS = 30.0  # the loop publishes at least once a second; much older means the loop is stuck
MAX_IDS_LISTED = 20
MAX_VERSION_NUMBER_CHARS = 9
MAX_REASON_CHARS = 200
SHOW_SENTENCE = ("Show the person `sentence` exactly as given: do not paraphrase it, and do not switch the rule on "
                 "unless they ask.")
MAX_WARNINGS = 20
NO_SENTENCE = ("The plugin could not put this rule into words (details in the Indigo event log). Do not describe it "
               "yourself: tell the person, and have them read the rule on the page or with `explain` before it is "
               "switched on.")

REMOVE_CLAIM_WAIT = 20.0  # seconds the loop has to pick up a remove_devices request before it is withdrawn
REMOVE_RUN_WAIT = 60.0  # seconds a request the loop has picked up is waited for
REMOVE_NOTE = ("Triggers, control pages, schedules, action groups or other plugins that referred to a removed device "
               "now refer to nothing; the plugin did not check for any before removing it.")

_KEY = re.compile(r"[A-Za-z]+")
_XML_BAD = re.compile("[^\t\n\r\x20-퟿-�\U00010000-\U0010ffff]")

_OUTCOME = {"outcome": "", "detail": "", "when": ""}
_SUMMARY = {"tripped": False, "kept": 0, "dropped": [], "lastProblem": _OUTCOME, "lastTrace": _OUTCOME}
_EMPTY = {
    "spec_reference": {"format": "", "text": "", "pluginVersion": ""},
    "list": {"snapshotAt": "", "startedAt": "", "stale": False, "pluginVersion": "", "folder": "",
             "folderError": "", "droppedEvents": 0, "count": 0, "automations": [], "pendingFileCount": 0,
             "pendingFiles": [], "failedFileCount": 0, "failedFiles": [], "ignoredFiles": [], "problemCount": 0,
             "problems": []},
    "get": {"snapshotAt": "", "startedAt": "", "stale": False, "id": "", "name": "", "file": "",
            "loadedAt": "", "switch": "", "deviceId": 0, "summaryLine": "", "summary": _SUMMARY, "specJson": ""},
    "traces": {"snapshotAt": "", "startedAt": "", "stale": False, "id": "", "loadedAt": "", "total": 0,
               "returned": 0, "tracesJson": "[]"},
    "validate": {"valid": False, "referencesChecked": False, "replaces": False, "fileName": "",
                 "problemCount": 0, "problems": [], "warnings": [], "notChecked": [], "sentence": "", "note": ""},
    "explain": {"snapshotAt": "", "startedAt": "", "stale": False, "source": "", "id": "", "name": "",
                "tripped": False, "at": "", "atAssumed": False, "verdict": "", "wouldAct": False,
                "outcome": "", "switch": "", "summaryLine": "", "summary": "", "whenJson": "[]", "conditionsJson": "{}", "stepsJson": "[]",
                "inputs": [], "unusedAssumptions": [], "problemCount": 0, "problems": [], "warnings": [],
                "notChecked": []},
    "versions": {"snapshotAt": "", "startedAt": "", "stale": False, "id": "", "loaded": False, "currentNumber": 0,
                 "count": 0, "versions": [], "unreadableCount": 0, "unreadable": [], "note": "", "number": 0,
                 "specJson": ""},
    "apply": {"id": "", "file": "", "written": False, "replaced": False, "valid": False, "referencesChecked": False,
              "problemCount": 0, "problems": [], "warnings": [],
              "notChecked": [], "switch": "", "overwroteUnloaded": False, "note": "", "sentence": ""},
    "delete": {"id": "", "file": "", "deleted": False, "loaded": False, "note": ""},
    "remove_devices": {"id": "", "removedCount": 0, "removed": [], "failedCount": 0, "failed": [],
                       "forgottenCount": 0, "forgotten": [], "note": ""},
}
_EMPTY["rollback"] = dict(_EMPTY["apply"], fromNumber=0)


class CallError(Exception):
    """The call itself is wrong or cannot be answered; the message tells the agent what to do about it.

    `extra` holds keys of the action's reply to fill in on the failure (explain's `problems`).
    """

    def __init__(self, message: str, extra: Optional[dict] = None):
        super().__init__(message)
        self.extra = extra or {}


def fail_reply(action: str, message: str, extra: Optional[dict] = None) -> dict:
    """The reply for a call that could not be answered: ok false, the message, and the action's keys empty."""
    return _clean(dict({"ok": False, "error": message}, **dict(_EMPTY[action], **(extra or {}))))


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
    elif isinstance(value, str):
        if _XML_BAD.search(value):
            raise ValueError(f"{where}: text holds a character XML cannot carry")
    elif isinstance(value, (bool, int)):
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
    if isinstance(raw, str) and len(raw.strip()) <= MAX_LIMIT_CHARS and re.fullmatch(r"\s*[0-9]+\s*", raw):
        return int(raw)
    return None


def _problem(p: Problem) -> dict:
    return {"path": p.path, "kind": p.kind, "message": p.message}


def _warning_items(warnings: list) -> list:
    """The reply's `warnings`: at most MAX_WARNINGS, then one `more_warnings` item saying how many were left out."""
    items = [_problem(w) for w in warnings[:MAX_WARNINGS]]
    if len(warnings) > MAX_WARNINGS:
        items.append({"path": "then", "kind": "more_warnings",
                      "message": f"{len(warnings) - MAX_WARNINGS} more warnings were left out; correct these and "
                                 "validate again to see them"})
    return items


def _warned(result: dict) -> dict:
    """A write action's reply without its private warning count, its `note` led by the sentence about the warnings."""
    total = result.pop("_total")
    return dict(result, note=_note(result["note"], total))


def _note(note: str, total: int) -> str:
    """`note`, led by the sentence telling the agent to read `warnings` when there are `total` of them. It must be
    true whether or not the rule is already running, so it does not say "before the rule is switched on"."""
    if not total:
        return note
    what = "1 warning" if total == 1 else f"{total} warnings"
    return (f"{what} in `warnings`: the plugin could not confirm something about a plugin action step. "
            f"Read {'it' if total == 1 else 'them'} and tell the person; the rule may already be running. {note}")


def _outcome(o) -> dict:
    return {"outcome": o.outcome, "detail": o.detail, "when": o.when}


def _summary(entry) -> dict:
    return {"tripped": entry.tripped, "kept": entry.kept,
            "dropped": [{"outcome": k, "count": n} for k, n in entry.dropped],
            "lastProblem": _outcome(entry.last_problem), "lastTrace": _outcome(entry.last_trace)}


def _lf(text: str) -> str:
    """`text` with every line ending as a bare newline, which is how the store reads a file (universal newlines)."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


class AppliedTexts:
    """The texts `apply` or `rollback` has written that the loop has not yet loaded, with the source (`apply` or
    `rollback`) and the reason each came with.

    `apply` runs on another thread and must not save a version (only the loop does). It records here, BEFORE it
    writes the file, which text it is about to write; the loop asks `take` when it loads a spec and, if the text is
    exactly the one `apply` wrote, saves the version as coming from `apply` (or `rollback`) with the reason. Matching
    is by id and exact text (line endings aside), so a file a person edited afterwards is a `file` version, never an
    `apply` one.
    One entry per id: the latest. It is used up only by a load of its own text, or by `forget` (a `delete`, or an apply
    that writes the loaded text back so that nothing will load it). A load of any other text leaves it, so an older
    load in flight cannot take a newer claim's label. What that can leave is a claim for a text that never loads (the
    file was overwritten first); the next `expect` replaces it, `forget` removes it, and it labels a load only if exactly
    that text is loaded later.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._items: dict = {}  # automation id -> (text, reason, source)

    @staticmethod
    def _same(text: str) -> str:
        return _lf(text)

    def expect(self, auto_id: str, text: str, reason: str, source: str = "apply"):
        """Record it; returns what it replaced, for `restore` if the write then fails."""
        with self._lock:
            previous = self._items.get(auto_id)
            self._items[auto_id] = (self._same(text), reason, source)
            return previous

    def restore(self, auto_id: str, previous) -> None:
        with self._lock:
            if previous is None:
                self._items.pop(auto_id, None)
            else:
                self._items[auto_id] = previous

    def forget(self, auto_id: str):
        """Drop the claim; returns it, for `restore` if what the caller was doing then fails."""
        with self._lock:
            return self._items.pop(auto_id, None)

    def take(self, auto_id: str, text: str):
        """(source, reason) when `text` is the one `apply` or `rollback` wrote for this id, and the claim is used up;
        else None, and the claim stays."""
        with self._lock:
            item = self._items.get(auto_id)
            if item is None or item[0] != self._same(text):
                return None
            del self._items[auto_id]
            return item[2], item[1]

    def pending(self) -> list:
        with self._lock:
            return sorted(self._items)


class LoopRequest:
    """One piece of work for the plugin's loop, asked for from another thread, with the answer handed back.

    The devices belong to the loop, so an action cannot touch them. It puts a request on the loop's queue and waits.
    If the loop does not pick it up within `claim_wait` seconds the request is withdrawn, so a loop that is stuck does
    not remove devices later, after the caller was told nothing was done; a request the loop has already started is
    waited for (`run_wait`) because it cannot be taken back. `wait` raises TimeoutError in both cases, saying which.
    """

    def __init__(self, only: Optional[str] = None, claim_wait: Optional[float] = None,
                 run_wait: Optional[float] = None):
        self.only = only
        self._claim_wait = REMOVE_CLAIM_WAIT if claim_wait is None else claim_wait
        self._run_wait = REMOVE_RUN_WAIT if run_wait is None else run_wait
        self._lock = threading.Lock()
        self._state = "waiting"  # waiting, running, withdrawn
        self._done = threading.Event()
        self._result = None
        self._error: Optional[BaseException] = None

    def run(self, work: Callable):
        """The loop: do `work` unless the request was withdrawn. The answer, or the error, goes to the waiter."""
        with self._lock:
            if self._state != "waiting":
                return
            self._state = "running"
        try:
            self._result = work()
        except BaseException as exc:  # handed to the waiter; the loop logs it too when it is raised again
            self._error = exc
            raise
        finally:
            self._done.set()

    def wait(self):
        """The caller: the work's answer; its error raised; or TimeoutError."""
        if not self._done.wait(self._claim_wait):
            with self._lock:
                if self._state == "waiting":
                    self._state = "withdrawn"
                    raise TimeoutError("the plugin's loop did not take the request in time, so it was withdrawn and "
                                       "nothing was removed")
            if not self._done.wait(self._run_wait):
                raise TimeoutError("the plugin's loop started the request but has not finished it, so what was "
                                   "removed is not known. Call remove_devices again: it removes only what is still "
                                   "left over and reports it. See also the Indigo event log")
        if self._error is not None:
            raise self._error
        return self._result


def _file_state(path: str, expected: str) -> str:
    """What is on disk at `path` compared with `expected`: `missing`, `unreadable`, `same` or `different`. The text is
    read as the store reads it (UTF-8, universal newlines) but at most len(expected) + 1 characters, so a huge file is
    never read whole (this runs while the file lock is held): one that is longer than `expected` is `different`.
    `expected` is compared with its line endings normalised, as the file is read."""
    expected = _lf(expected)
    try:
        with open(path, encoding="utf-8") as handle:
            head = handle.read(len(expected) + 1)
    except FileNotFoundError:
        return "missing"
    except (OSError, UnicodeDecodeError):
        return "unreadable"
    return "same" if head == expected else "different"


def _write_atomic(folder: str, name: str, text: str) -> None:
    """Write `text` as `folder/name`: a temporary file beside it (its name starts with a dot, so the scan ignores it),
    then `os.replace`. A failure at any point leaves the old file as it was and no temporary file behind."""
    temp = os.path.join(folder, "." + name + ".tmp")
    try:
        with open(temp, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, os.path.join(folder, name))
    except BaseException:
        try:
            os.remove(temp)
        except OSError:
            pass
        raise


class AgentActions:
    def __init__(self, get_snapshot: Callable, resolver, spec_reference: tuple, mono: Callable, logger,
                 plugin_version: str, clock: Optional[Callable] = None, reader_factory: Optional[Callable] = None,
                 versions=None, applied: Optional[AppliedTexts] = None, policy_settings: Optional[Callable] = None,
                 policy_reader=None, action_names=None, remove_devices: Optional[Callable] = None):
        self._applied = applied if applied is not None else AppliedTexts()
        self._policy_settings = policy_settings  # () -> device_policy.PolicySettings; raises PolicySettingsError
        self._policy_reader = policy_reader  # .device_facts(device_id) -> device_policy.DeviceFacts
        self._remove_on_loop = remove_devices  # (rule id or None) -> automation_devices.remove_gone's dict, on the loop
        self._files = threading.Lock()  # one apply or delete at a time
        self._action_names = action_names  # describe.describe_step's lookup of a plugin action's names
        self._clock = clock or datetime.now  # naive local wall time
        self._reader_factory = reader_factory  # a new read-only world per explain call; None: explain is refused
        self._version = plugin_version
        self._get_snapshot = get_snapshot
        self._resolver = resolver
        self._reference = spec_reference  # (text, error)
        self._kept = versions  # spec_versions.SpecVersions, used for reading only; None: `versions` is refused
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
            return fail_reply(action, str(exc), exc.extra)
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
        if snap.pending_files and not snap.first_scan_done:
            n = len(snap.pending_files)
            raise CallError(f"still loading {n} file{'s' if n != 1 else ''}; try again in a few seconds. This is not "
                            "an empty list of automations")
        return snap, {"snapshotAt": snap.built_at, "startedAt": snap.started_at,
                      "stale": self._mono() - snap.built_mono > STALE_AFTER_SECONDS}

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
        if snap.folder_error and not snap.entries:
            raise CallError(f"the automations folder cannot be listed, so nothing is loaded: {snap.folder_error}. "
                            "Fix the folder (its permissions, or that it exists) and call again")
        automations = []
        for e in snap.entries:
            item = {"id": e.id, "name": e.name, "file": e.file, "loadedAt": e.loaded_at,
                    "error": e.error, "switch": e.switch, "deviceId": e.device_id, "summaryLine": e.summary_line}
            item.update(_summary(e))
            automations.append(item)
        failed = [{"file": f.file, "since": f.since, "problems": [{"path": p, "kind": k, "message": m}
                                                                  for p, k, m in f.problems]}
                  for f in snap.failed_files]
        problems = [{"key": k, "message": m, "since": s, "count": n} for k, m, s, n in snap.problems]
        return dict(meta, pluginVersion=snap.plugin_version, folder=snap.folder, folderError=snap.folder_error,
                    droppedEvents=snap.dropped_events, count=len(automations), automations=automations,
                    pendingFileCount=len(snap.pending_files), pendingFiles=[{"file": f} for f in snap.pending_files],
                    failedFileCount=len(failed), failedFiles=failed,
                    ignoredFiles=[{"file": f, "reason": r} for f, r in snap.ignored_files],
                    problemCount=len(problems), problems=problems)

    def _get(self, props) -> dict:
        entry, meta = self._entry(props)
        return dict(meta, id=entry.id, name=entry.name, file=entry.file,
                    loadedAt=entry.loaded_at, switch=entry.switch, deviceId=entry.device_id,
                    summaryLine=entry.summary_line, summary=_summary(entry), specJson=entry.spec_text)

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
        return dict(meta, id=entry.id, loadedAt=entry.loaded_at, total=len(entry.traces), returned=len(newest_first),
                    tracesJson="[" + ",".join(newest_first) + "]")

    @staticmethod
    def _structure(text: str, action: str, next_step: str = "") -> tuple:
        """(data, structural problems) of spec text; a spec too large or not JSON is a failed call. `next_step` is what
        the caller can do about it, when "fix the text and call `action` again" is not it (a rollback)."""
        if len(text) > MAX_SPEC_CHARS:
            raise CallError(f"the spec is too large: {len(text)} characters, and the limit is {MAX_SPEC_CHARS} "
                            "(256 KB). An automation this large is not plausible; split it into several")
        problems = validate_spec_text(text)
        invalid_json = next((p for p in problems if p.kind == "invalid_json"), None)
        if invalid_json is not None:
            raise CallError(f"{invalid_json.message}. " + (next_step[0].upper() + next_step[1:] if next_step else
                            f"Fix the JSON text and call {action} again (pass the document as one string)"))
        return json.loads(text), problems  # it parses: validate_spec_text just did

    def _sentence(self, data) -> str:
        """The plugin's own sentence for a spec the plugin accepts: the dashboard's lead, in display names, clipped as
        the page clips it. Empty if it cannot be described, which is logged and never fails the action (ADR-0013)."""
        try:
            return clipped_lead(data, self._action_names)
        except Exception as exc:
            rule_id = data.get("id") if isinstance(data, dict) else None
            self._log.warning(f"rule {rule_id!r}: could not put it into words for the reply's sentence "
                              f"({type(exc).__name__}: {exc})")
            return ""

    def _reference_problems(self, data: dict) -> tuple:
        """(problems, checked, review) of the references of a structurally valid spec; a failed check is never a pass.
        `review` holds the warnings and the plugin-action `notChecked` entries (plugin_action_check)."""
        resolver = _Once(self._resolver)
        try:
            problems = check_references(data, resolver, check_names=True)
        except Exception as exc:  # a lookup that failed in a way nobody classified is not a pass
            return [Problem(ROOT, f"checking references failed unexpectedly ({type(exc).__name__}: {exc}); "
                                  "this says nothing about the spec", LOOKUP_FAILED)], False, ActionReview()
        try:
            review = review_plugin_actions(data, resolver, {p.path for p in problems}, self._log)
        except Exception as exc:  # the references were checked; only the action check is missing, and it says so
            self._log.warning(f"checking plugin actions failed unexpectedly ({type(exc).__name__}: {exc})")
            review = ActionReview(not_checked=[{"path": ROOT, "reason": "the plugin actions were not checked: the "
                                                f"check failed unexpectedly ({type(exc).__name__}: {exc})"}])
        return problems + review.problems, True, review

    def _validate(self, props) -> dict:
        text = self._text(props, "spec", "the automation spec as JSON text")
        data, problems = self._structure(text, "validate")
        spec_id = data.get("id") if isinstance(data, dict) else None
        id_ok = isinstance(spec_id, str) and not any(p.path == "id" for p in problems)
        checked, review = False, ActionReview()
        if not problems:
            problems, checked, review = self._reference_problems(data)
        if checked:
            not_checked = review.not_checked
        else:
            not_checked = [{"path": ROOT, "reason": "no reference was checked, because the spec has problems that "
                                                    "stop the check; fix them and validate again"}]
        replaces = False
        if id_ok:
            snap = self._get_snapshot()
            if snap is None or (snap.pending_files and not snap.first_scan_done):
                not_checked.append({"path": "id", "reason": "whether an automation with this id is already loaded "
                                                            "is unknown: the plugin is still starting or loading"})
            else:
                replaces = any(e.id == spec_id for e in snap.entries)
        sentence = "" if problems else self._sentence(data)  # only for a spec with no problem at all
        return {"valid": not problems, "referencesChecked": checked, "replaces": replaces,
                "fileName": f"{spec_id}.json" if id_ok else "", "problemCount": len(problems),
                "problems": [_problem(p) for p in problems], "warnings": _warning_items(review.warnings),
                "notChecked": not_checked, "sentence": sentence,
                "note": "" if problems else _note(SHOW_SENTENCE if sentence else NO_SENTENCE, len(review.warnings))}

    @staticmethod
    def _optional(props, name: str, what: str) -> Optional[str]:
        value = props.get(name) if props is not None else None
        if value is None or value == "":
            return None
        if not isinstance(value, str):
            raise CallError(f"prop {name!r} must be text ({what}), not {type(value).__name__}")
        return value

    def _explain(self, props) -> dict:
        """A dry run. Live values are read here, on the action thread, through a read-only world of its own (the
        way validate asks Indigo through the resolver); the engine and the store are never called."""
        auto_id = self._optional(props, "id", "the automation id, as listed by the list action")
        spec_text = self._optional(props, "spec", "the automation spec as JSON text")
        if (auto_id is None) == (spec_text is None):
            raise CallError("pass exactly one of prop 'id' (a loaded automation, as listed by the list action) or "
                            "prop 'spec' (the JSON text of a spec that is not loaded); "
                            + ("both were given" if auto_id is not None else "neither was given"))
        if self._reader_factory is None:
            raise CallError("this plugin has no way to read Indigo, so it cannot explain")
        now = self._clock().replace(microsecond=0)
        at_text = self._optional(props, "at", "a local date and time such as '2026-12-07T23:00', or 'HH:MM'")
        assume_text = self._optional(props, "assume", "the hypothetical values as JSON text")
        try:
            at = parse_at(at_text, now) if at_text is not None else now
            assumed = parse_assume(assume_text) if assume_text is not None else NOTHING_ASSUMED
        except ValueError as exc:
            raise CallError(str(exc)) from None
        meta: dict = {}
        review = ActionReview()  # a loaded rule is not reviewed, so its warnings are empty
        if auto_id is not None:
            entry, meta = self._entry(props)
            data, problems = self._structure(entry.spec_text, "explain")
            tripped, source, switch = entry.tripped, "loaded", entry.switch
            skipped = [{"path": "(document)", "reason": "references were not checked against Indigo (use validate); "
                                                         "one that cannot be read shows as an unknown condition"}]
        else:
            data, problems = self._structure(spec_text, "explain")
            if not problems:
                problems, _, review = self._reference_problems(data)
            tripped, source, switch = False, "spec", None
            skipped = [] if problems else review.not_checked
            skipped.append({"path": "switch", "reason": "this spec is not loaded, so it has no device yet: when it is "
                                                        "applied the plugin makes one, on or off as its settings say "
                                                        "(new automations start)"})
            skipped.append({"path": "tripped", "reason": "this spec is not loaded, so whether the runaway breaker "
                                                         "has stopped it is not known"})
        if problems:
            raise CallError(f"the spec has {len(problems)} problem{'s' if len(problems) != 1 else ''}, so it cannot "
                            "be explained; fix them (validate gives the same list) and call explain again",
                            {"problemCount": len(problems), "problems": [_problem(p) for p in problems],
                             "warnings": _warning_items(review.warnings)})
        world = ExplainWorld(self._reader_factory(), assumed)
        payload = explain(data, world, at, tripped, switch, self._action_names)
        unused = payload["unusedAssumptions"]
        if unused or world.kind_problems:
            raise CallError("the assumptions cannot be used: " + "; ".join(unused + world.kind_problems)
                            + ". Fix or remove them and call explain again", {"unusedAssumptions": unused})
        skipped += [{"path": path, "reason": f"its type could not be checked against the live value: {why}"}
                    for path, why in world.untyped]
        if at_text is not None and live_values_used(world):
            payload["summary"] += (f" Device and variable values are as read now, not as they will be at "
                                   f"{at.isoformat()}; use assume to set them.")
            skipped.append({"path": "at", "reason": "device and variable values not given in assume are as read "
                                                    "now, not as they will be at the time asked about"})
        if meta.get("stale"):
            payload["summary"] += (" The switch and tripped state come from a snapshot more than 30 seconds old, "
                                   "so the plugin's loop may have stopped and it may be out of date.")
        skipped += [{"path": "when", "reason": "each when item's engine state: the baseline value it compares against "
                                               "(none if it could not be read at load), a hold already being timed, "
                                               "and the time occurrences already handled. Whether a change would "
                                               "fire a trigger depends on it, and explain does not read it"},
                    {"path": "runaway", "reason": "the runaway breaker could stop a run that wouldAct reports "
                                                  "(more than 30 starts in 60 seconds)"},
                    {"path": "mode", "reason": "whether a run of this automation is already in progress, which its "
                                               "mode (skip, restart, queue) would act on"},
                    {"path": "then", "reason": "whether each step would succeed in Indigo: nothing is sent to Indigo"}]
        line = entry.summary_line if auto_id is not None and entry.summary_line else summarise(data)
        return dict(meta, source=source, id=data["id"], name=data["name"], tripped=tripped,
                    switch=switch or "", summaryLine=line, at=at.isoformat(), atAssumed=at_text is not None,
                    notChecked=skipped,
                    warnings=_warning_items(review.warnings), **payload)


    def _version_number(self, props, required: bool = False) -> int:
        """The prop `number`: 0 when not given, else a whole number of 1 or more. `required` only changes what a bad
        value is told to do (a rollback needs one; `versions` gives the list without)."""
        raw = props.get("number") if props is not None else None
        if raw is None or raw == "":
            return 0
        number = None
        if isinstance(raw, int) and not isinstance(raw, bool):
            number = raw
        elif isinstance(raw, str) and len(raw) <= MAX_VERSION_NUMBER_CHARS and re.fullmatch(r"[0-9]+", raw):
            number = int(raw)
        if number is None or number < 1:
            raise CallError(f"prop 'number' must be a whole number of 1 or more (a version number from the list the "
                            f"versions action gives without it), got {raw!r}; "
                            + ("it is required: pass one from that list" if required else "leave it out for the list"))
        return number

    def _versions(self, props) -> dict:
        """The kept versions of an automation, loaded or not. The one action that reads the disk, and it does so
        directly (no engine, no store, no Indigo call): the version files are written whole and moved into place
        atomically by the loop, so a read sees a complete file or none, and it is a handful of small files."""
        snap, meta = self._snapshot()
        auto_id = self._text(props, "id", "the automation id, as listed by the list action, or of a deleted automation")
        number = self._version_number(props)
        if self._kept is None:
            raise CallError("the kept versions are not available: the plugin did not set them up (see the Indigo "
                            "event log)")
        try:
            listing = self._kept.list(auto_id)
        except ValueError as exc:  # not a valid id: refused before the disk is touched
            raise CallError(f"{exc}. Pass an automation id from the list action, or the id of a deleted automation") \
                from None
        except VersionError as exc:
            raise CallError(f"{exc}. This is not an empty list of versions") from None
        entry = next((e for e in snap.entries if e.id == auto_id), None)
        problem = next((m for k, m, _s, _n in snap.problems if k == f"spec versions:{auto_id}"), "")
        prune_problem = next((m for k, m, _s, _n in snap.problems if k == f"spec versions prune:{auto_id}"), "")
        if entry is None and not listing.versions and not listing.unreadable:
            if problem:
                raise CallError(f"automation {auto_id!r} is not loaded and has no kept versions, because they could "
                                f"not be saved: {problem}")
            raise CallError(f"automation {auto_id!r} is not loaded and has no kept versions, so there is nothing to "
                            "show. Check the id (the list action gives the loaded ids)")
        if entry is not None and entry.error:  # its text is not known, so which version is loaded is not either
            raise CallError(f"automation {auto_id!r} {entry.error}; try again in a few seconds")
        current = 0
        if entry is not None:
            current = next((v.number for v in listing.versions if v.text == entry.spec_text), 0)
        notes = []
        if entry is None:
            if listing.versions:
                notes.append("This automation is not loaded (its file was deleted, or does not load now); its kept "
                             "versions are listed so that one can be restored.")
            else:
                notes.append("This automation is not loaded, and none of its kept version files can be read (see "
                             "unreadable), so none can be restored from here.")
            if problem:
                notes.append(f"A newer text of it was not kept: {problem}")
        elif not listing.versions:
            if listing.unreadable:
                notes.append("No readable version of this automation exists (see unreadable); the loaded text may "
                             "be one of the unreadable versions." + (f" {problem}" if problem else ""))
            else:
                notes.append("No version of this automation has been saved yet" + (f": {problem}" if problem else
                             ", although it is loaded; this is not a sign that it never changed"))
        elif problem:
            notes.append(f"The loaded text is newer than the newest kept version: {problem}")
        elif not current:
            if listing.unreadable:
                notes.append("The loaded text is not among the readable versions; it may be one of the unreadable "
                             "ones (it is not known to be unsaved).")
            else:
                notes.append("The loaded text is not among the kept versions.")
        if prune_problem:
            notes.append(f"Old versions could not be removed: {prune_problem}")
        payload = dict(meta, id=auto_id, loaded=entry is not None, currentNumber=current, count=len(listing.versions),
                       versions=[{"number": v.number, "savedAt": v.saved_at, "source": v.source, "reason": v.reason,
                                  "size": v.size, "current": v.number == current} for v in listing.versions],
                       unreadableCount=len(listing.unreadable),
                       unreadable=[{"file": u.file, "reason": u.why} for u in listing.unreadable],
                       note=" ".join(notes))
        if number:
            try:
                payload.update(number=number, specJson=self._kept.read(auto_id, number).text)
            except VersionError as exc:
                raise CallError(str(exc)) from None
        return payload

    # -- the two actions that write a file -----------------------------------------------------------------------

    @staticmethod
    def _reason(props) -> str:
        reason = AgentActions._optional(props, "reason", "one line saying why, kept with the version")
        if reason is None:
            return ""
        reason = reason.strip()
        broken = "\n" in reason or "\r" in reason
        if broken or len(reason) > MAX_REASON_CHARS:
            raise CallError(f"prop 'reason' must be one line of at most {MAX_REASON_CHARS} characters, got "
                            f"{len(reason)} characters" + (" with a line break" if broken else ""))
        return reason

    def _policy_ready(self) -> None:
        if self._policy_settings is None or self._policy_reader is None:
            raise CallError("this plugin has no device policy set up, so it will not apply a spec (see the Indigo "
                            "event log); nothing was written")

    def _policy_problems(self, data: dict, problems: list, settings) -> list:
        skip = set()
        for p in problems:  # a device already reported as missing or unreadable is not reported twice
            if p.kind in (NOT_FOUND, LOOKUP_FAILED):
                skip.update((p.path, p.path + ".device"))
        return device_policy.check_spec(data, self._policy_reader.device_facts, settings, skip)

    def _fresh_snapshot(self, did: str):
        """The snapshot, or a failed call: not ready, or stale (the loop has stopped refreshing it, so what is loaded
        and where is not known). `did` is what was not done."""
        try:
            snap, meta = self._snapshot()
        except CallError as exc:
            raise CallError(f"{exc}; {did}") from None
        if meta["stale"]:
            raise CallError(f"the plugin's snapshot of what is loaded is stale (older than "
                            f"{STALE_AFTER_SECONDS:.0f} seconds), so its loop may have stopped and this call cannot "
                            f"know which file holds the rule; {did}. See the Indigo event log, and call again when "
                            "list is no longer stale")
        return snap

    def _apply(self, props) -> dict:
        text = self._text(props, "spec", "the whole automation spec as JSON text")
        return _warned(self._write_spec("apply", text, self._reason(props), "apply"))

    def _write_spec(self, action: str, text: str, reason: str, source: str, must_be_id: str = "",
                    next_step: str = "", switch_note: str = "") -> dict:
        """`_write_checked`, and on success the plugin's sentence for the spec (ADR-0013) and the instruction to show
        it. Only a spec that was accepted and written, or found identical to what is loaded, gets one."""
        result = self._write_checked(action, text, reason, source, must_be_id, next_step, switch_note)
        sentence = self._sentence(json.loads(text))  # it parsed and passed every check, or nothing would be here
        return dict(result, sentence=sentence,
                    note=result["note"] + " " + (SHOW_SENTENCE if sentence else NO_SENTENCE))

    def _write_checked(self, action: str, text: str, reason: str, source: str, must_be_id: str, next_step: str,
                       switch_note: str) -> dict:
        """The one write path, for `apply` and `rollback`: check the spec exactly as validate does, then the device
        policy; only if both pass, write the file. `source` and `reason` label the version the loop saves when it
        loads the text. `must_be_id`, when given, refuses a spec whose id is another (a rollback writes one file).
        `next_step`, when given, replaces "fix them and call `action` again" in what a refusal tells the caller to do
        (a rollback's caller cannot edit the text it was given). `switch_note` replaces the sentence of the success
        note that says what decides the rule's switch."""
        self._policy_ready()
        try:  # read once, here: a setting that cannot be read stops the call before anything else is looked at
            settings = self._policy_settings()
        except device_policy.PolicySettingsError as exc:
            raise CallError(f"{exc}; nothing was written") from None
        data, problems = self._structure(text, action, next_step)
        if must_be_id and isinstance(data, dict) and isinstance(data.get("id"), str) and data["id"] != must_be_id:
            raise CallError(f"the text holds a spec whose id is {data['id']!r}, not {must_be_id!r}, so {action} "
                            "refused it; nothing was written")
        checked, review = False, ActionReview()
        if not problems:
            problems, checked, review = self._reference_problems(data)
            problems = problems + self._policy_problems(data, problems, settings)
        warnings = _warning_items(review.warnings)
        if checked:
            not_checked = review.not_checked + device_policy.not_inspected(data)
        else:
            again = next_step or f"fix them and call {action} again"
            not_checked = [{"path": ROOT, "reason": "no reference was checked, because the spec has problems that "
                                                    "stop the check; " + again}]
        if problems:
            raise CallError(f"nothing was written: the spec has {len(problems)} problem"
                            f"{'s' if len(problems) != 1 else ''}; " + (next_step or
                            f"fix them (validate gives the structure and reference problems for a spec) and call "
                            f"{action} again"),
                            {"valid": False, "referencesChecked": checked, "problemCount": len(problems),
                             "problems": [_problem(p) for p in problems], "warnings": warnings,
                             "notChecked": not_checked,
                             "id": data.get("id", "") if isinstance(data, dict) and isinstance(data.get("id"), str)
                             else ""})
        snap = self._fresh_snapshot("nothing was written")
        auto_id, name = data["id"], f"{data['id']}.json"
        entry = next((e for e in snap.entries if e.id == auto_id), None)
        if entry is not None:
            if entry.error:
                raise CallError(f"automation {auto_id!r} {entry.error}; nothing was written. Try again in a few "
                                "seconds")
            if entry.file != name:
                raise CallError(f"automation {auto_id!r} is loaded from {entry.file}, not {name}, so {action} does not "
                                "know which file to replace; nothing was written. Fix the file name by hand")
        failed_names = {f.file for f in snap.failed_files}
        keep = {"id": auto_id, "file": name, "replaced": entry is not None, "valid": True, "referencesChecked": True,
                "problemCount": 0, "problems": [], "warnings": warnings, "notChecked": not_checked,
                "_total": len(review.warnings)}  # `_total` is for `_warned`, which removes it
        if not os.path.isdir(snap.folder):
            raise CallError(f"the automations folder {snap.folder} does not exist, so nothing was written. The "
                            f"plugin creates it again on its next scan; call {action} again after a few seconds")
        path = os.path.join(snap.folder, name)
        # The loop will not load it again. Line endings are normalised, as the store reads them, so a CRLF copy of
        # the loaded text is the same text. What is WRITTEN is the caller's text as given, line endings included.
        same_as_loaded = entry is not None and _lf(entry.spec_text) == _lf(text)
        with self._files:
            # The snapshot is up to a second old, so it cannot say what is on disk now (an apply a moment ago may have
            # changed it). What is on disk is read here, under the lock, at most len(text) + 1 characters of it.
            disk = _file_state(path, text)
            if same_as_loaded and name not in snap.pending_files and name not in failed_names and disk == "same":
                return dict(keep, written=False, overwroteUnloaded=False,
                            note="The text is identical to the loaded text of this automation, and the file on disk "
                                 "holds it, so nothing was written and nothing reloads.")
            # What the write displaces: a file that is there and is not the loaded text (failing, waiting to be
            # processed, a hand edit, or an earlier apply that has not loaded). No version of it was ever kept.
            if disk == "missing":
                overwrites = False
            elif entry is not None and disk in ("same", "different"):
                overwrites = _file_state(path, entry.spec_text) != "same"
            else:  # unreadable, or a file on disk with no rule loaded from it
                overwrites = True
            keep["overwroteUnloaded"] = overwrites
            # A claim only when the loop will load this text; if it is the loaded text nothing will, so an earlier
            # claim (for a text now being written over) is dropped. Either way the earlier claim comes back on failure.
            # (Staging a claim for the loaded text too would linger: the store skips a file whose text is the loaded
            # one, and the claim would label a later hand edit that returned to that text. Not done.)
            previous = self._applied.forget(auto_id) if same_as_loaded else \
                self._applied.expect(auto_id, text, reason, source)
            try:
                _write_atomic(snap.folder, name, text)
            except BaseException as exc:  # whatever went wrong, the claim goes back as it was
                self._applied.restore(auto_id, previous)
                if isinstance(exc, OSError):
                    raise CallError(f"could not write {name} ({type(exc).__name__}: {exc}); nothing was changed: the "
                                    "automation's file is as it was") from None
                raise
        extra = (f" A file {name} that had not loaded (it was failing, or waiting to be processed) was replaced, and "
                 "no version of its previous text was kept." if overwrites else "")
        return dict(keep, written=True, switch="",
                    note=f"{name} is written. The plugin loads it on its next scans, in about 5 to 10 seconds, so "
                         "this reply cannot say yet whether it loaded or what its switch will be: switch is empty "
                         f"because it is not known yet, not because there is none. {action} does not switch the rule "
                         "on: " + (switch_note or "the plugin's settings for new and changed automations decide "
                         "whether it starts on, off or waiting, and a person switches it on from its Indigo device. ")
                         + "Call list or get in "
                         f"about 10 seconds: the rule is in automations with its switch, or {name} is in "
                         "failedFiles with the problems that stopped it loading. If the new file is read but does not "
                         "load (it is invalid, names a device that is gone, repeats another rule's id, or a lookup "
                         "failed), the version of this rule that was running stops: the rule is not running while "
                         "its file is in failedFiles. If the file cannot be read at all, the version already loaded "
                         "keeps running and the file is still listed in failedFiles, so look for the rule in "
                         f"automations.{extra}")

    def _rollback(self, props) -> dict:
        """Put the text of a kept version through exactly what `apply` does (`_write_spec`): the same checks, the same
        device policy, the same stale-snapshot refusal, the same atomic write, the same identical-text no-op. Nothing
        here writes a file or decides anything about the rule's switch."""
        auto_id = self._text(props, "id", "the automation id, as listed by the list action, or of a deleted automation")
        if not ID_RE.fullmatch(auto_id):
            raise CallError(f"{auto_id!r} is not a valid automation id (lower-case letters and digits, single dashes "
                            "between words); pass an id from the list action, or the id of a deleted automation")
        number = self._version_number(props, required=True)
        if not number:
            raise CallError("missing prop 'number' (the version to restore, a version number from the list the "
                            "versions action gives). Pass it in the props of the executeAction call")
        reason = self._reason(props)
        if self._kept is None:
            raise CallError("the kept versions are not available: the plugin did not set them up (see the Indigo "
                            "event log); nothing was written")
        try:
            listing = self._kept.list(auto_id)
        except VersionError as exc:
            raise CallError(f"{exc}; nothing was written. This is not an empty list of versions") from None
        version = next((v for v in listing.versions if v.number == number), None)
        if version is None:
            have = ", ".join(str(v.number) for v in listing.versions)
            bad = ", ".join(u.file for u in listing.unreadable)
            raise CallError(f"automation {auto_id!r} has no readable version {number}, so nothing was written. "
                            + (f"The readable versions are {have}" if have else "It has no readable version")
                            + (f"; these version files cannot be read: {bad} (the versions action says why)" if bad
                               else "") + ". Call the versions action for the list")
        why = f"rollback to version {number}" + (f": {reason}" if reason else "")
        try:
            result = self._write_spec(
                "rollback", version.text, why, "rollback", must_be_id=auto_id,
                next_step=f"version {number} can no longer be restored as it is: roll back to another version, or take "
                          f"its text (the versions action with number {number} gives it as specJson), correct it, and "
                          "apply it",
                switch_note="a rule whose file was gone or failing comes back waiting whatever the settings say; "
                            "otherwise the plugin's setting for changed automations applies (not at all when the "
                            "restored text is the one it last loaded); a person switches it on from its Indigo "
                            "device. ")
        except CallError as exc:
            exc.extra.setdefault("fromNumber", number)
            if not exc.extra.get("id"):  # a text with no usable id of its own leaves it empty
                exc.extra["id"] = auto_id
            raise
        return _warned(dict(result, fromNumber=number,
                            note=f"The text of version {number} was put through the same checks as apply. "
                                 f"{result['note']}"))

    def _delete(self, props) -> dict:
        """Remove a spec file and nothing else: kept versions stay, and the rule's device stays and shows problem."""
        auto_id = self._text(props, "id", "the automation id, as listed by the list action")
        if not ID_RE.fullmatch(auto_id):
            raise CallError(f"{auto_id!r} is not a valid automation id (lower-case letters and digits, single dashes "
                            "between words); pass an id from the list action")
        snap = self._fresh_snapshot("nothing was deleted")
        if not os.path.isdir(snap.folder):
            raise CallError(f"the automations folder {snap.folder} does not exist, so nothing was deleted; the "
                            "plugin creates it again on its next scan")
        entry = next((e for e in snap.entries if e.id == auto_id), None)
        name = entry.file if entry is not None else f"{auto_id}.json"
        path = os.path.join(snap.folder, name)
        if os.path.realpath(os.path.dirname(path)) != os.path.realpath(snap.folder):
            raise CallError(f"{name!r} is not inside the automations folder {snap.folder}, so nothing was deleted")
        if entry is None and not os.path.isfile(path):
            ids = [e.id for e in snap.entries]
            more = f" and {len(ids) - MAX_IDS_LISTED} more" if len(ids) > MAX_IDS_LISTED else ""
            raise CallError(f"no automation with id {auto_id!r}: it is not loaded and there is no file {name} in the "
                            f"automations folder, so nothing was deleted. Loaded ids: "
                            f"{', '.join(ids[:MAX_IDS_LISTED]) + more or '(none)'}. Call the list action for the "
                            "current ids")
        with self._files:
            try:
                os.remove(path)
            except FileNotFoundError:
                raise CallError(f"the file {name} is already gone (someone else removed it just now), so this call "
                                "deleted nothing") from None
            except OSError as exc:
                raise CallError(f"could not delete {name} ({type(exc).__name__}: {exc}); the file is still there") \
                    from None
            self._applied.forget(auto_id)
        return {"id": auto_id, "file": name, "deleted": True, "loaded": entry is not None,
                "note": f"{name} is deleted and nothing else was changed. The rule stops within a few seconds. Its "
                        "kept versions stay (the versions action lists them), and its Indigo device stays and shows "
                        "problem until it is removed: with the remove_devices action (prop id, after the plugin has "
                        "noticed the deleted file, about ten seconds) or by a person with the plugin's menu item "
                        "Remove Devices of Deleted Automations."
                        + ("" if entry is not None else " It was not loaded (its file did not load), so no rule "
                                                        "stopped.")}


    def _remove_devices(self, props) -> dict:
        """Remove the Indigo device of a rule whose file is gone. The work is the menu item's, done by the loop."""
        only = self._optional(props, "id", "the automation id, as given by delete or list")
        if only is not None and not ID_RE.fullmatch(only):
            raise CallError(f"{only!r} is not a valid automation id (lower-case letters and digits, single dashes "
                            "between words); pass the id of a deleted automation, or no id for all of them")
        try:
            outcome = self._remove_on_loop(only)
        except TimeoutError as exc:
            raise CallError(str(exc)) from None
        except Exception as exc:  # the loop's own failure, part way: some devices may already be gone
            self._log.exception("agent action 'remove_devices' failed on the loop")
            raise CallError(f"the plugin failed part way ({type(exc).__name__}: {exc}), so some devices may already "
                            "have been removed. Call remove_devices again: it removes only what is still left over "
                            "and reports it. See the Indigo event log") from None
        removed, failed, forgotten = outcome["removed"], outcome["failed"], outcome["forgotten"]
        payload = {"id": only or "", "removedCount": len(removed), "removed": removed, "failedCount": len(failed),
                   "failed": failed, "forgottenCount": len(forgotten), "forgotten": forgotten, "note": ""}
        if outcome["refused"]:
            raise CallError(outcome["refused"], dict(payload, note=""))
        note = REMOVE_NOTE if removed else ""
        unsaved = (" The plugin's own record of these automations could not be saved just now and is retried on a "
                   "later pass; the devices are removed regardless.") if outcome["ledger_unsaved"] else ""
        if failed:
            raise CallError(f"{len(failed)} of {len(failed) + len(removed)} devices could not be removed (see "
                            "`failed`, with the reason for each) and are still there; the others were removed (see "
                            "`removed`)", dict(payload, note=note + unsaved))
        if not removed and not forgotten:
            note = "No device belongs to an automation whose file is gone, so nothing was removed."
        elif forgotten and not removed:
            note = ("The automations in `forgotten` had no device left (it was deleted by hand); the plugin dropped "
                    "its record of them.")
        return dict(payload, note=note + unsaved)


class _Once:
    """A resolver that asks Indigo once per distinct question within one validate call, failures included."""

    def __init__(self, resolver):
        self._resolver = resolver
        self._seen: dict = {}

    def __getattr__(self, name):
        method = getattr(self._resolver, name)

        def ask(*args):
            key = (name, args)
            if key not in self._seen:
                try:
                    self._seen[key] = (True, method(*args))
                except Exception as exc:  # kept and raised again to each asker: a failure is an answer too
                    self._seen[key] = (False, exc)
            ok, value = self._seen[key]
            if ok:
                return value
            raise value

        return ask
