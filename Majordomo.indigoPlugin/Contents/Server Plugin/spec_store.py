"""Loads automation specs from a folder of `*.json` files into the engine, and keeps them in step with it.

Pure Python, no `indigo`. Everything here is called from one thread (the plugin's loop), with the `now` of the
pass. A file is loaded only if it passes `validate_spec_text` and `check_references` (without names: a rename
in Indigo must never stop an automation). A file with problems is not loaded, and its problems are logged once
per file version. A file whose only problems are `lookup_failed` says nothing about the spec, so it is retried on
every scan and reported through the repeating-problem helper (`problems.Problems`).

A changed file is processed only once its (mtime, size) is the same on two scans in a row, so a save caught
half-written never unloads the running automation. A file whose text equals what is loaded is not reloaded: a
reload would abandon runs and clear a tripped breaker.
"""

import json
import os
import stat
from typing import Callable, Optional

from reference_validation import LOOKUP_FAILED, check_references
from spec_validation import ROOT, Problem, validate_spec_text

UNSETTLED_SCANS = 6
DUPLICATE_ID = "duplicate_id"
UNREADABLE = "unreadable"
ENGINE_REFUSED = "engine_refused"
REMOVE_FAILED = "remove_failed"


class _Record:
    """What the store knows about one file."""

    def __init__(self):
        self.sig: Optional[tuple] = None  # (mtime_ns, size) of the version last processed
        self.seen_sig: Optional[tuple] = None  # the version seen on the previous scan
        self.text: Optional[str] = None  # the text of the version that is loaded
        self.auto_id: Optional[str] = None  # the automation this file currently has loaded
        self.name = None
        self.verdict: list = []  # problems with the spec itself
        self.retry = False  # the only problems are lookup_failed: try again every scan
        self.unreadable: Optional[Problem] = None
        self.remove_failed: Optional[Problem] = None
        self.logged: Optional[tuple] = None  # the verdict last logged, so a retry does not repeat it
        self.since: Optional[str] = None  # when the file first had a problem
        self.loaded_at: Optional[str] = None  # when the history of the loaded automation began (aware time)
        self.missing = 0  # consecutive scans on which the file was not there
        self.unsettled = 0  # consecutive scans on which a new version had not yet been seen twice

    def problems(self) -> list:
        return self.verdict + [p for p in (self.unreadable, self.remove_failed) if p]


class SpecStore:
    def __init__(self, folder: str, engine, resolver, logger, problems, on_change: Optional[Callable] = None,
                 on_removed: Optional[Callable] = None, before_load: Optional[Callable] = None,
                 decide: Optional[Callable] = None, on_loaded: Optional[Callable] = None):
        """`on_change()` is called after every single load or removal; `on_removed(automation_id, name, traces,
        now)` gets the traces `remove_automation` returned. Both are guarded: a failure in one is a problem of
        its own and never changes what was loaded or removed. `decide(spec, text, now)` is called with a spec that is
        about to be loaded, before `before_load` and before the engine sees it (the plugin sets the rule's switch
        there)."""
        self.folder = folder
        self.folder_error: Optional[str] = None
        self.folder_recreated = False  # the folder went missing during this run and was made again, empty
        self.first_scan_complete = False  # set once a scan has left no seen file waiting to be processed
        self._engine = engine
        self._resolver = resolver
        self._log = logger
        self._problems = problems
        self._on_change = on_change
        self._on_removed = on_removed
        self._before_load = before_load
        self._decide = decide
        self._on_loaded = on_loaded
        self._files: dict = {}
        self._ignored: dict = {}
        self._now = None
        os.makedirs(folder, exist_ok=True)

    # -- what the plugin reports -------------------------------------------

    def loaded(self) -> dict:
        """Automation id -> {"file", "name"} for every automation this store has loaded."""
        return {rec.auto_id: {"file": name, "name": rec.name}
                for name, rec in list(self._files.items()) if rec.auto_id}

    def loaded_texts(self) -> dict:
        """Automation id -> the text of the file as it was loaded."""
        return {rec.auto_id: rec.text for rec in list(self._files.values()) if rec.auto_id and rec.text is not None}

    def loaded_times(self) -> dict:
        """Automation id -> when its current history began (the engine keeps traces across a replacement, so this
        is the first load since the automation was last absent), with a UTC offset."""
        return {rec.auto_id: rec.loaded_at for rec in list(self._files.values()) if rec.auto_id and rec.loaded_at}

    def pending_files(self) -> list:
        """Files seen whose current version has not been processed yet (new, edited, or still changing)."""
        return sorted(name for name, rec in list(self._files.items()) if self._pending(rec))

    @staticmethod
    def _pending(rec: "_Record") -> bool:
        return rec.seen_sig is not None and rec.seen_sig != rec.sig and not rec.unreadable

    def file_state(self, name: str) -> str:
        """What the store knows about a spec file: `loaded`; `checking` (a lookup failed, or the file could not be read,
        so it is retried: it may be fine); `failing` (there is a file and it is not valid); `pending` (not processed
        yet); `absent` (no file). A file that has still not settled after UNSETTLED_SCANS scans counts as `checking`."""
        rec = self._files.get(name)
        if rec is None or (rec.missing and not rec.auto_id):
            return "absent"
        if rec.auto_id and rec.missing:
            return "absent"
        if rec.auto_id and not rec.problems():
            return "loaded"
        if rec.retry or rec.unreadable:
            return "checking"
        if rec.verdict:
            return "failing"
        if rec.unsettled >= UNSETTLED_SCANS:
            return "checking"  # it never settles: not known to be bad, not loaded either, and reported as a problem
        return "pending"

    def failed_files(self) -> list:
        """Files with problems, as plain data. A file that is loaded but now unreadable is listed too."""
        return [{"file": name, "since": rec.since,
                 "problems": [{"path": p.path, "message": p.message, "kind": p.kind} for p in rec.problems()]}
                for name, rec in sorted(self._files.items()) if rec.problems()]

    def ignored_files(self) -> list:
        """Files in the folder that are not loaded for a reason other than problems with the spec."""
        return [{"file": name, "reason": reason} for name, reason in sorted(self._ignored.items())]

    # -- scanning ----------------------------------------------------------

    def rescan(self, now) -> None:
        """Load new files, reload changed ones, remove automations whose file has gone. Never raises on a file."""
        self._now = now
        self._ensure_folder()
        try:
            names = sorted(os.listdir(self.folder))
        except OSError as exc:  # a folder that cannot be listed is not a folder that is empty
            self.folder_error = f"could not list {self.folder}: {exc}"
            self._problems.failed("folder", f"{self.folder_error}; loaded automations keep running", now, exc)
            return
        self.folder_error = None
        self._problems.resolved("folder", now)
        present, ignored = set(), {}
        for name in names:
            if name.startswith(".") or name.endswith("~") or name.endswith(".tmp"):
                continue  # editor and save-in-progress litter
            path = os.path.join(self.folder, name)
            if not name.endswith(".json"):
                ignored[name] = ("is a directory" if os.path.isdir(path)
                                 else "not a .json file: the extension must be exactly .json, in lower case")
                continue
            try:
                info = os.stat(path)
            except OSError as exc:  # the file is there but cannot be examined: not a deletion
                present.add(name)
                self._unreadable(name, self._files.setdefault(name, _Record()), exc)
                continue
            if not stat.S_ISREG(info.st_mode):
                ignored[name] = "not a regular file (a directory, or a special file)"
                continue
            present.add(name)
            self._visit(name, path, info)
        self._note_ignored(ignored)
        for name in present:
            self._files[name].missing = 0
        for name in sorted(set(self._files) - present):
            rec = self._files[name]
            rec.missing += 1
            if rec.missing >= 2 or not rec.auto_id:  # a delete-then-recreate save must not unload a running one
                self._forget(name)
        for name, rec in self._files.items():
            self._touch_since(rec)
        if not self.first_scan_complete and not any(self._pending(r) and r.unsettled < UNSETTLED_SCANS
                                                    for r in self._files.values()):
            self.first_scan_complete = True  # a file that never settles is reported as a problem, not waited for

    def _ensure_folder(self) -> None:
        if os.path.isdir(self.folder):
            return
        try:
            os.makedirs(self.folder, exist_ok=True)
            self.folder_recreated = True
        except OSError as exc:
            self._problems.failed("folder", f"the automations folder {self.folder} is missing and could not be "
                                            f"created again: {exc}", self._now, exc)
            return
        self._log.warning(f"the automations folder {self.folder} was missing; created it again. Loaded automations "
                          "will be removed if their files do not come back by the next scan")

    def _note_ignored(self, ignored: dict) -> None:
        for name, reason in sorted(ignored.items()):
            if self._ignored.get(name) != reason:
                self._log.warning(f"{name}: ignored, {reason}")
        self._ignored = ignored

    def _visit(self, name: str, path: str, info) -> None:
        rec = self._files.setdefault(name, _Record())
        if rec.remove_failed and self._remove(name, rec, "removal retried"):
            rec.sig = None  # the file is here: process it again rather than leave it unloaded
        sig = (info.st_mtime_ns, info.st_size)
        changed = sig != rec.sig
        first_sight = changed and rec.seen_sig != sig
        rec.seen_sig = sig
        if first_sight:  # wait until the same version is seen twice in a row: it may still be being written
            rec.unsettled += 1
            if rec.unsettled >= UNSETTLED_SCANS:
                self._problems.failed(f"unsettled:{name}", f"{name}: still changing after {rec.unsettled} scans, "
                                      + ("not processed; the loaded version is unchanged" if rec.auto_id
                                         else "not loaded yet"), self._now)
            return
        if rec.unsettled:
            rec.unsettled = 0
            self._problems.resolved(f"unsettled:{name}", self._now)
        if not changed and not rec.retry and not rec.unreadable:
            return  # unchanged: never reload
        try:
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
        except (OSError, UnicodeDecodeError) as exc:
            self._unreadable(name, rec, exc)
            return
        try:
            after = os.stat(path)
        except OSError:
            after = None
        if after is None or (after.st_mtime_ns, after.st_size) != sig:  # changed while being read: wait again
            rec.seen_sig = None if after is None else (after.st_mtime_ns, after.st_size)
            return
        if rec.unreadable:
            rec.unreadable = None
            self._problems.resolved(f"unreadable:{name}", self._now)
        if rec.auto_id and not rec.retry and not rec.remove_failed and text == rec.text:
            rec.sig = sig  # touched or re-saved with the same content: nothing to do
            return
        self._process(name, rec, text, sig)

    def _unreadable(self, name: str, rec: _Record, exc: Exception) -> None:
        rec.unreadable = Problem(ROOT, f"could not read the file: {type(exc).__name__}: {exc}; it will be tried "
                                       "again" + ("; the version already loaded keeps running" if rec.auto_id
                                                  else ""), UNREADABLE)
        self._problems.failed(f"unreadable:{name}", f"{name}: {rec.unreadable.message}", self._now, exc)

    def _process(self, name: str, rec: _Record, text: str, sig: tuple) -> None:
        if rec.sig != sig:
            rec.logged = None  # a new version of the file: its problems are news again
        stem = name[:-len(".json")]
        problems = validate_spec_text(text, stem)
        spec = None
        if not problems:
            spec = json.loads(text)
            other = next((n for n, r in self._files.items() if n != name and r.auto_id == spec["id"]), None)
            if other:
                problems = [Problem("id", f"automation id {spec['id']!r} is already loaded from {other}; "
                                          "ids must be unique", DUPLICATE_ID)]
        if not problems:
            try:
                problems = check_references(spec, self._resolver, check_names=False)
            except Exception as exc:  # a resolver bug or a failure we cannot classify: unknown, so retry
                problems = [Problem(ROOT, f"checking references failed unexpectedly ({type(exc).__name__}: {exc})",
                                    LOOKUP_FAILED)]
        if not problems:
            if self._decide:
                self._callback("decide", self._decide, spec, text, self._now)
            if self._before_load:
                self._callback("before load", self._before_load, spec)
            try:
                self._engine.load_automation(spec, self._now)
            except Exception as exc:
                problems = [Problem(ROOT, f"the engine refused the spec ({type(exc).__name__}: {exc})",
                                    ENGINE_REFUSED)]
                self._changed()  # the watched set was widened for a spec that did not load
        rec.sig = sig
        if problems:
            self._rejected(name, rec, problems)
            return
        rec.verdict, rec.retry, rec.logged = [], False, None
        if rec.remove_failed:  # the load replaced the automation that could not be removed
            rec.remove_failed = None
            self._problems.resolved(f"remove:{name}", self._now)
        self._problems.resolved(f"lookup:{name}", self._now)
        if rec.auto_id is None or rec.loaded_at is None:  # a replacement keeps the engine's trace history
            rec.loaded_at = self._now.astimezone().isoformat(timespec="seconds")
        rec.auto_id, rec.name, rec.text = spec["id"], spec["name"], text
        self._log.info(f"{name}: loaded automation {spec['id']!r}")
        if self._on_loaded:  # the engine has accepted it: the plugin may now record the rule and make its device
            self._callback("loaded", self._on_loaded, spec, text, self._now)
        self._changed()

    def _rejected(self, name: str, rec: _Record, problems: list) -> None:
        if rec.auto_id:  # running an old version the user believes replaced would be worse
            self._remove(name, rec, "the file no longer loads")
        rec.verdict = problems
        rec.retry = all(p.kind == LOOKUP_FAILED for p in problems)
        if rec.retry:
            self._problems.failed(f"lookup:{name}", f"{name}: not loaded yet, it could not be checked: "
                                  + "; ".join(str(p) for p in problems), self._now)
            return
        self._problems.resolved(f"lookup:{name}", self._now)
        key = tuple((p.path, p.message, p.kind) for p in problems)
        if rec.logged != key:
            rec.logged = key
            for problem in problems:
                self._log.error(f"{name}: not loaded: {problem}")

    # -- removal -------------------------------------------------------------

    def _forget(self, name: str) -> None:
        rec = self._files[name]
        if rec.auto_id and not self._remove(name, rec, "file gone"):
            return  # still loaded in the engine: keep the record and try again next scan
        del self._files[name]
        for key in ("unreadable", "lookup", "remove", "unsettled"):
            self._problems.resolved(f"{key}:{name}", self._now)

    def _remove(self, name: str, rec: _Record, why: str) -> bool:
        """Remove rec's automation from the engine. True when it is gone; False (and a problem) when not."""
        auto_id = rec.auto_id
        traces = []
        try:
            traces = self._engine.remove_automation(auto_id)
        except KeyError:
            self._log.warning(f"{name}: the engine did not have automation {auto_id!r} loaded although this store "
                              "did; treating it as removed")
        except Exception as exc:
            message = (f"could not remove automation {auto_id!r} from the engine ({type(exc).__name__}: {exc}); "
                       "it may still be running, and removal will be tried again")
            rec.remove_failed = Problem(ROOT, message, REMOVE_FAILED)
            self._problems.failed(f"remove:{name}", f"{name}: {message}", self._now, exc)
            return False
        rec.remove_failed = None
        self._problems.resolved(f"remove:{name}", self._now)
        run = next((t for t in traces if t.outcome == "abandoned" and t.detail == "automation removed"), None)
        extra = ""
        if run is not None:
            done = sum(1 for step in run.steps if step["status"] == "ok")
            extra = f"; a run in progress was abandoned after step {done} of {len(run.steps)}"
        log = self._log.warning if run is not None or why != "file gone" else self._log.info
        log(f"{name}: {why}, automation {auto_id!r} removed{extra}")
        name_shown = rec.name
        rec.auto_id = rec.name = rec.text = rec.loaded_at = None
        self._changed()
        if self._on_removed:
            self._callback("removed", self._on_removed, auto_id, name_shown, traces, self._now)
        return True

    # -- guarded callbacks ----------------------------------------------------

    def _changed(self) -> None:
        if self._on_change:
            self._callback("change", self._on_change)

    def _callback(self, what: str, fn: Callable, *args) -> None:
        try:
            fn(*args)
        except Exception as exc:
            self._problems.failed(f"store callback {what}", f"the {what} callback of the automation store failed "
                                  f"({type(exc).__name__}: {exc})", self._now, exc)
        else:
            self._problems.resolved(f"store callback {what}", self._now)

    def _touch_since(self, rec: _Record) -> None:
        if rec.problems():
            rec.since = rec.since or self._now.astimezone().isoformat(timespec="seconds")
        else:
            rec.since = None
