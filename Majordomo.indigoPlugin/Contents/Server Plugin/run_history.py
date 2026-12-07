"""The run history behind the dashboard's "Recently" list, kept across restarts (pure Python, no `indigo`).

The engine keeps each rule's traces in memory only, so after a restart "Recently" would be blank. This keeps a bounded
list of *records* (see `dashboard.py`) in the plugin's preferences folder, next to `status.json`. It is separate from
the engine: it only reads the traces the engine already holds (and the ones of a rule that was just removed), and the
engine's own ring is not changed.

Consecutive records of the same rule and outcome are stored as one with a count, so a rule that fires every second and
finds its conditions false costs one record, not the whole list.

Everything here is called from the plugin's loop only. A file that does not exist is a normal first run. A file that
cannot be read, or is not what this plugin wrote, is kept aside (`.bad`, never over an earlier copy), the list starts
empty, and `lost` says so with the time: an empty list after that must not look like "nothing happened". If the bad file
could not be kept aside either, it is not overwritten: saving then fails (and is reported) rather than destroy it.
"""

import json
import os
import shutil
from datetime import datetime, timedelta
from typing import Optional

from dashboard import MAX_CONDITION_NODES, MAX_STEPS, aware, compact_trace, merge_pair, same_group
from engine_trace import LIVE_OUTCOMES

HISTORY_FILE = "run-history.json"
HISTORY_VERSION = 1
MAX_STORED = 300  # records kept (each is a run, or a count of identical consecutive ones)
LOST_NOTICE = timedelta(days=7)  # how long the dashboard says the history was lost

_TEXT_KEYS = ("rule_id", "rule_name", "outcome", "first_when", "last_when", "detail", "trigger")


def _valid_record(record) -> bool:
    return (isinstance(record, dict) and all(isinstance(record.get(k), str) for k in _TEXT_KEYS)
            and isinstance(record.get("count"), int) and not isinstance(record["count"], bool) and record["count"] >= 1
            and isinstance(record.get("step_count"), int) and not isinstance(record["step_count"], bool)
            and isinstance(record.get("conditions"), list) and len(record["conditions"]) <= MAX_CONDITION_NODES + 1
            and all(isinstance(c, dict) for c in record["conditions"])
            and isinstance(record.get("steps"), list) and len(record["steps"]) <= MAX_STEPS
            and all(isinstance(s, dict) and isinstance(s.get("index"), int) and isinstance(s.get("status"), str)
                    for s in record["steps"]))


class RunHistory:
    def __init__(self, path: str):
        self.path = path
        self.records: list = []  # oldest first
        self.lost: Optional[dict] = None  # {"since": time, "message": text} while the notice is shown
        self.dirty = False
        self.blocked = False  # a bad file that could not be kept aside: never overwritten
        self._seen: dict = {}  # id(trace) -> trace, for the finished traces already recorded (held so ids stay unique)
        self._specs: dict = {}  # automation id -> (text, parsed spec), to word what set a run off

    # -- loading ---------------------------------------------------------------------------------------------------

    def load(self, now: datetime) -> str:
        """Read the file. Returns "" or a problem message (the list is then empty and `lost` is set). Never raises."""
        try:
            with open(self.path, encoding="utf-8") as handle:
                data = json.load(handle)
            if not isinstance(data, dict) or not isinstance(data.get("version"), int) or \
                    not isinstance(data.get("records"), list):
                raise ValueError("not a run history this plugin wrote")
            if data["version"] > HISTORY_VERSION:
                raise ValueError(f"written by a newer version of the plugin (history version {data['version']})")
            if not all(_valid_record(r) for r in data["records"]):
                raise ValueError("a record in it is not valid")
            lost = data.get("lost")
            if lost is not None and not (isinstance(lost, dict) and isinstance(lost.get("since"), str)
                                         and isinstance(lost.get("message"), str)):
                raise ValueError("its notice of lost history is not valid")
        except FileNotFoundError:
            return ""
        except (OSError, ValueError, TypeError, AttributeError) as exc:  # a malformed file raises ValueError (JSON too)
            return self._lost(now, f"the run history {self.path} could not be used ({type(exc).__name__}: {exc})")
        self.records = data["records"][-MAX_STORED:]
        if lost is not None and 0 <= (now.astimezone() - datetime.fromisoformat(lost["since"])).total_seconds() \
                < LOST_NOTICE.total_seconds():
            self.lost = lost
        return ""

    def _lost(self, now: datetime, why: str) -> str:
        aside = self._keep_aside()
        if aside:
            why += f"; the file was kept as {aside}"
        elif os.path.exists(self.path):
            self.blocked = True
            why += "; it could not be kept aside either, so it will not be overwritten and history is not saved"
        self.records = []
        self.lost = {"since": aware(now), "message": "The run history was lost: the file could not be read, so "
                                                      "Recently starts empty. It does not mean nothing happened."}
        self.dirty = not self.blocked
        return why

    def _keep_aside(self) -> Optional[str]:
        """Copy the bad file next to itself (never over an earlier copy). Returns the new name, or None."""
        try:
            name, n = self.path + ".bad", 0
            while os.path.exists(name):
                n += 1
                name = f"{self.path}.bad.{n}"
            shutil.copyfile(self.path, name)
            return name
        except OSError:
            return None

    # -- recording -------------------------------------------------------------------------------------------------

    def _spec(self, auto_id: str, text: Optional[str]) -> Optional[dict]:
        cached = self._specs.get(auto_id)
        if cached is not None and cached[0] == text:
            return cached[1]
        try:
            spec = json.loads(text) if text else None
        except ValueError:
            spec = None
        spec = spec if isinstance(spec, dict) else None
        self._specs[auto_id] = (text, spec)
        return spec

    def ingest(self, auto_id: str, name: str, traces: list, spec_text: Optional[str]) -> None:
        """Record the traces of one rule that have a final outcome and were not recorded before."""
        fresh = [t for t in traces if t.outcome is not None and t.outcome not in LIVE_OUTCOMES
                 and id(t) not in self._seen]
        if not fresh:
            return
        spec = self._spec(auto_id, spec_text)
        for trace in sorted(fresh, key=lambda t: t.when):
            self._seen[id(trace)] = trace
            record = compact_trace(trace.to_dict(), name, spec)
            if self.records and same_group(self.records[-1], record):
                self.records[-1] = merge_pair(self.records[-1], record)
            else:
                self.records.append(record)
        del self.records[:-MAX_STORED]
        self.dirty = True

    def forget_except(self, live: set, loaded_ids: set) -> None:
        """Drop the memory of traces that left the engine's rings (and of rules that are gone)."""
        for key in set(self._seen) - live:
            del self._seen[key]
        for auto_id in set(self._specs) - loaded_ids:
            del self._specs[auto_id]

    # -- saving ----------------------------------------------------------------------------------------------------

    def save(self, now: datetime) -> None:
        """Atomic write (a temp file, then `os.replace`). Raises OSError when it cannot; `dirty` stays set."""
        if self.blocked:
            raise OSError(f"not overwriting {self.path}: it could not be read or kept aside")
        text = json.dumps({"version": HISTORY_VERSION, "saved_at": aware(now), "lost": self.lost,
                           "records": self.records}, indent=1, sort_keys=True, allow_nan=False)
        temp = self.path + ".tmp"
        with open(temp, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temp, self.path)
        self.dirty = False

    def lost_notice(self, now: datetime) -> Optional[dict]:
        """The notice while it is still shown (it ends after LOST_NOTICE)."""
        if self.lost is None:
            return None
        try:
            age = (now.astimezone() - datetime.fromisoformat(self.lost["since"])).total_seconds()
        except (ValueError, OverflowError):
            return self.lost
        return self.lost if age < LOST_NOTICE.total_seconds() else None
