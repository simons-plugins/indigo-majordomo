"""Loads automation specs from a folder of `*.json` files into the engine, and keeps them in step with it.

Pure Python, no `indigo`. A file is loaded only if it passes `validate_spec_text` and `check_references`
(without names: a rename in Indigo must never stop an automation). A file with problems is not loaded, and its
problems are logged once per file version. A file whose only problems are `lookup_failed` says nothing about
the spec, so it is retried on every scan and logged again only when the outcome changes.

Engine calls go through `run_engine(fn)`, which the plugin implements: it takes the plugin lock, reads the
clock and calls `fn(now)`.
"""

import json
import os
import stat
from typing import Callable, Optional

from reference_validation import LOOKUP_FAILED, check_references
from spec_validation import ROOT, Problem, validate_spec_text

DUPLICATE_ID = "duplicate_id"
UNREADABLE = "unreadable"
ENGINE_REFUSED = "engine_refused"


class _Record:
    """What the store knows about one file."""

    def __init__(self):
        self.sig: Optional[tuple] = None  # (mtime_ns, size) of the version last processed
        self.auto_id: Optional[str] = None  # the automation this file currently has loaded
        self.name = None
        self.enabled = True
        self.problems: list = []
        self.retry = False
        self.logged: Optional[tuple] = None  # the problems last logged, so a retry does not repeat them


class SpecStore:
    def __init__(self, folder: str, engine, resolver, run_engine: Callable, logger):
        self.folder = self._folder = folder
        self._engine = engine
        self._resolver = resolver
        self._run = run_engine
        self._log = logger
        self._files: dict = {}
        self._list_error: Optional[str] = None
        os.makedirs(folder, exist_ok=True)

    # -- what the plugin reports -------------------------------------------

    def loaded(self) -> dict:
        """Automation id -> {"file", "name", "enabled"} for every automation this store has loaded.

        Safe to call from another thread while a rescan runs: it copies the file table first.
        """
        return {rec.auto_id: {"file": name, "name": rec.name, "enabled": rec.enabled}
                for name, rec in list(self._files.items()) if rec.auto_id}

    def failed_files(self) -> list:
        """Files with problems, as plain data. A file that is loaded but now unreadable is listed too."""
        return [{"file": name, "problems": [{"path": p.path, "message": p.message, "kind": p.kind}
                                            for p in rec.problems]}
                for name, rec in sorted(list(self._files.items())) if rec.problems]

    # -- scanning ----------------------------------------------------------

    def rescan(self) -> None:
        """Load new files, reload changed ones, remove automations whose file has gone. Never raises on a file."""
        try:
            names = sorted(n for n in os.listdir(self._folder) if n.endswith(".json") and not n.startswith("."))
        except OSError as exc:
            message = f"could not list {self._folder}: {exc}"
            if message != self._list_error:  # a folder that cannot be listed is not a folder that is empty
                self._log.error(f"{message}; loaded automations keep running")
            self._list_error = message
            return
        self._list_error = None
        for name in names:
            self._visit(name)
        for name in sorted(set(self._files) - set(names)):
            self._forget(name)

    def _visit(self, name: str) -> None:
        path = os.path.join(self._folder, name)
        rec = self._files.setdefault(name, _Record())
        try:
            info = os.stat(path)
            if not stat.S_ISREG(info.st_mode):
                return
            sig = (info.st_mtime_ns, info.st_size)
            if rec.sig == sig and not rec.retry:
                return  # unchanged: never reload (a reload clears a tripped breaker)
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
        except (OSError, UnicodeDecodeError) as exc:
            self._unreadable(name, rec, exc)
            return
        self._process(name, rec, text, sig)

    def _unreadable(self, name: str, rec: _Record, exc: Exception) -> None:
        problem = Problem(ROOT, f"could not read the file: {type(exc).__name__}: {exc}; it will be tried again"
                                + ("; the version already loaded keeps running" if rec.auto_id else ""), UNREADABLE)
        key = (problem.message,)
        if rec.logged != key:
            self._log.error(f"{name}: {problem}")
            rec.logged = key
        rec.problems, rec.retry = [problem], True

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
            try:
                self._run(lambda now: self._engine.load_automation(spec, now))
            except Exception as exc:
                problems = [Problem(ROOT, f"the engine refused the spec ({type(exc).__name__}: {exc})",
                                    ENGINE_REFUSED)]
        rec.sig = sig
        if problems:
            self._rejected(name, rec, problems)
            return
        rec.problems, rec.retry, rec.logged = [], False, None
        rec.auto_id, rec.name, rec.enabled = spec["id"], spec["name"], spec.get("enabled", True)
        self._log.info(f"{name}: loaded automation {spec['id']!r}" + ("" if rec.enabled else " (disabled)"))

    def _rejected(self, name: str, rec: _Record, problems: list) -> None:
        if rec.auto_id:  # running an old version the user believes replaced would be worse
            self._remove(rec.auto_id)
            self._log.warning(f"{name}: automation {rec.auto_id!r} removed because the file no longer loads")
            rec.auto_id = rec.name = None
        rec.problems = problems
        rec.retry = all(p.kind == LOOKUP_FAILED for p in problems)
        key = tuple((p.path, p.message, p.kind) for p in problems)
        if rec.logged != key:
            rec.logged = key
            log = self._log.warning if rec.retry else self._log.error
            for problem in problems:
                log(f"{name}: not loaded: {problem}")

    def _forget(self, name: str) -> None:
        rec = self._files.pop(name)
        if rec.auto_id:
            self._remove(rec.auto_id)
            self._log.info(f"{name}: file gone, automation {rec.auto_id!r} removed")

    def _remove(self, auto_id: str) -> None:
        try:
            self._run(lambda now: self._engine.remove_automation(auto_id))
        except KeyError:
            pass
