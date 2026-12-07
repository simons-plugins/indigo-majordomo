"""The run history behind the dashboard's "Recently" list, kept across restarts (pure Python, no `indigo`).

The engine keeps each rule's traces in memory only, so after a restart "Recently" would be blank. This keeps a bounded
list of *records* (see `dashboard.py`) in the plugin's preferences folder, next to `status.json`, and, outside that
bound, a few *facts* per rule: its last run that acted, its last check that did nothing, its last failure, how many
firings it has had and since when it has been tracked. So a rule's last line never depends on the capped list. It is
separate from the engine: it only reads the traces the engine already holds (and the ones of a rule that was just
removed), and the engine's own ring is not changed.

Consecutive records of the same rule and outcome are stored as one with a count, so a rule that fires every second and
finds its conditions false costs one record, not the whole list.

Everything here is called from the plugin's loop only. Times are text with a UTC offset, taken from an aware clock by
the caller. A file that does not exist is a normal first run. A file that cannot be read, or is not what this plugin
wrote (including any time that cannot be parsed), is kept aside (`.bad`, never over an earlier copy), the list starts
empty, and `lost` says so with the time: an empty list after that must not look like "nothing happened". If the bad
file could not be kept aside either, it is not overwritten: saving then fails (and is reported) rather than destroy it.
"""

import json
import os
import shutil
from datetime import datetime, timedelta
from typing import Callable, Optional

from automation_devices import RUN_OUTCOMES
from dashboard import (FAILED_OUTCOMES, MAX_CONDITION_NODES, MAX_STEPS, aware, compact_trace, merge_pair,
                       same_group)
from engine_trace import LIVE_OUTCOMES

HISTORY_FILE = "run-history.json"
HISTORY_VERSION = 1
MAX_STORED = 300  # records kept (each is a run, or a count of identical consecutive ones)
LOST_NOTICE = timedelta(days=7)  # how long the dashboard says the history was lost
MAX_FIRED = 50  # firing times kept per rule, to recognise a due time that was handled
HANDLED_WITHIN = timedelta(seconds=60)  # a firing from the due time to this much after it handled that due time
NOT_HANDLED = ("missed", "trigger_unknown")  # outcomes that say the due time was not acted on

_TEXT_KEYS = ("rule_id", "rule_name", "outcome", "first_when", "last_when", "detail", "trigger")


def _aware_time(text) -> datetime:
    """The time, or ValueError: it must be text that parses and has a UTC offset (a naive time cannot be compared)."""
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise ValueError(f"time {text!r} has no UTC offset")
    return moment


def _whole(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _valid_record(record) -> bool:
    try:
        return (isinstance(record, dict) and all(isinstance(record.get(k), str) for k in _TEXT_KEYS)
                and _whole(record.get("count")) and record["count"] >= 1 and _whole(record.get("step_count"))
                and isinstance(record.get("conditions"), list) and len(record["conditions"]) <= MAX_CONDITION_NODES + 1
                and all(isinstance(c, dict) for c in record["conditions"])
                and isinstance(record.get("steps"), list) and len(record["steps"]) <= MAX_STEPS
                and all(isinstance(s, dict) and _whole(s.get("index")) and isinstance(s.get("status"), str)
                        for s in record["steps"])
                and _valid_missed(record.get("missed"))
                and _aware_time(record["first_when"]) and _aware_time(record["last_when"]))
    except (ValueError, TypeError):
        return False


def _valid_missed(missed) -> bool:
    if missed is None:
        return True
    if not isinstance(missed, dict) or missed.get("kind") not in ("stopped", "unrecorded") \
            or not isinstance(missed.get("due"), str):
        return False
    if missed["due"]:
        _aware_time(missed["due"])
    return True


def _valid_marks(fact: dict) -> bool:
    for key in ("acted", "checked", "failed"):
        mark = fact.get(key)
        if mark is None:
            continue
        if not isinstance(mark, dict) or not isinstance(mark.get("when"), str):
            return False
        _aware_time(mark["when"])
    fired = fact.get("fired", [])
    if not isinstance(fired, list) or len(fired) > MAX_FIRED:
        return False
    for when in fired:
        _aware_time(when)
    return all(isinstance(fact[k]["outcome"], str) for k in ("acted", "failed") if fact.get(k))


def _valid_facts(facts) -> bool:
    return isinstance(facts, dict) and all(
        isinstance(k, str) and isinstance(f, dict) and _whole(f.get("total")) and f["total"] >= 0
        and isinstance(f.get("since"), str) and _valid_marks(f) for k, f in facts.items())


class RunHistory:
    def __init__(self, path: str):
        self.path = path
        self.records: list = []  # oldest first
        self.facts: dict = {}  # automation id -> acted, checked, failed (each None or a mark), total, since
        self.began: str = ""  # when this history file was first made
        self.lost: Optional[dict] = None  # {"since": time, "message": text} while the notice is shown
        self.dirty = False  # something changed since the last save
        self.urgent = False  # a new record (not only a count) was added since the last save
        self.blocked = False  # a bad file that could not be kept aside: never overwritten
        self._seen: dict = {}  # id(trace) -> trace, for the finished traces already recorded (held so ids stay unique)
        self._specs: dict = {}  # automation id -> (text, parsed spec), to word what set a run off

    # -- loading ---------------------------------------------------------------------------------------------------

    def load(self, now: datetime) -> str:
        """Read the file. Returns "" or a problem message (the list is then empty and `lost` is set). Never raises.
        `now` has a UTC offset."""
        try:
            with open(self.path, encoding="utf-8") as handle:
                data = json.load(handle)
            if not isinstance(data, dict) or not _whole(data.get("version")) or \
                    not isinstance(data.get("records"), list):
                raise ValueError("not a run history this plugin wrote")
            if data["version"] > HISTORY_VERSION:
                raise ValueError(f"written by a newer version of the plugin (history version {data['version']})")
            if not all(_valid_record(r) for r in data["records"]):
                raise ValueError("a record in it is not valid")
            facts = data.get("rules", {})
            if not _valid_facts(facts):
                raise ValueError("its per-rule facts are not valid")
            began = data.get("began", "")
            if not isinstance(began, str) or (began and _aware_time(began) is None):
                raise ValueError("its start time is not valid")
            lost = data.get("lost")
            if lost is not None:
                if not (isinstance(lost, dict) and isinstance(lost.get("since"), str)
                        and isinstance(lost.get("message"), str)):
                    raise ValueError("its notice of lost history is not valid")
                _aware_time(lost["since"])
            self.records = data["records"][-MAX_STORED:]
            self.facts = facts
            self.began = began or aware(now)
            self.lost = lost if lost is not None and 0 <= (now - _aware_time(lost["since"])).total_seconds() \
                < LOST_NOTICE.total_seconds() else None
            return ""
        except FileNotFoundError:
            self.began = aware(now)
            return ""
        except Exception as exc:  # whatever is wrong with the file, the plugin goes on with an empty, flagged list
            self.records, self.facts, self.lost = [], {}, None
            return self._lost(now, f"the run history {self.path} could not be used ({type(exc).__name__}: {exc})")

    def _lost(self, now: datetime, why: str) -> str:
        aside = self._keep_aside()
        if aside:
            why += f"; the file was kept as {aside}"
        elif os.path.exists(self.path):
            self.blocked = True
            why += "; it could not be kept aside either, so it will not be overwritten and history is not saved"
        self.records, self.facts, self.began = [], {}, aware(now)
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

    def observe(self, auto_ids, now: datetime) -> None:
        """Note that these rules exist: each gets its facts entry, with the time it was first seen."""
        for auto_id in auto_ids:
            if auto_id not in self.facts:
                self.facts[auto_id] = {"acted": None, "checked": None, "failed": None, "total": 0,
                                       "since": aware(now), "fired": []}
                self.dirty = True

    def _note(self, auto_id: str, record: dict) -> None:
        if record["outcome"] == "missed":  # not a firing: it is neither a run nor a check
            return
        fact = self.facts.setdefault(auto_id, {"acted": None, "checked": None, "failed": None, "total": 0,
                                               "since": record["first_when"], "fired": []})
        fact["total"] += 1
        if record["outcome"] not in NOT_HANDLED:
            fact["fired"] = (fact.get("fired", []) + [record["last_when"]])[-MAX_FIRED:]
        mark = {"when": record["last_when"], "outcome": record["outcome"]}
        if record["outcome"] in RUN_OUTCOMES:
            fact["acted"] = mark
        if record["outcome"] == "conditions_false":
            fact["checked"] = {"when": record["last_when"]}
        if record["outcome"] in FAILED_OUTCOMES:
            fact["failed"] = mark

    def _handled(self, auto_id: str, due: datetime) -> bool:
        """True when a firing of this rule is recorded from the due time to HANDLED_WITHIN after it. Looks at the
        firing times kept per rule and at single records (a counted group cannot say when each firing was)."""
        times = list((self.facts.get(auto_id) or {}).get("fired", []))
        times += [r["last_when"] for r in self.records
                  if r["rule_id"] == auto_id and r["count"] == 1 and r["outcome"] not in NOT_HANDLED]
        for when in times:
            try:
                if timedelta(0) <= _aware_time(when) - due <= HANDLED_WITHIN:
                    return True
            except (ValueError, TypeError):
                continue
        return False

    def _judge_missed(self, auto_id: str, trace, aware_of: Optional[Callable]) -> Optional[dict]:
        """What to record for a firing the engine reported missed: None when the history shows the due time was
        handled, else {"kind", "due"}. The engine cannot know whether it ran before it loaded; the history can.
        "stopped" is said only when the history covers the due time (it began, and the rule was first seen, at or
        before it); otherwise the row says the firing may have run."""
        text = trace.fired_by.get("occurrence")
        try:
            naive = datetime.fromisoformat(text)
            due_text = aware_of(naive) if aware_of else aware(naive)
            due = _aware_time(due_text)
        except (TypeError, ValueError):
            return {"kind": "unrecorded", "due": ""}
        if self._handled(auto_id, due):
            return None
        try:
            since = _aware_time((self.facts.get(auto_id) or {})["since"])
            covers = _aware_time(self.began) <= due and since <= due
        except (KeyError, ValueError, TypeError):
            covers = False
        return {"kind": "stopped" if covers else "unrecorded", "due": due_text}

    def ingest_all(self, batch: list, aware_of: Optional[Callable] = None) -> None:
        """Record the finished traces of several rules that were not recorded before, in the order they happened.
        `batch` is a list of (automation id, name, traces, spec text); `aware_of(when)` gives a naive local time as
        text with a UTC offset. Sorting across all the rules first is what keeps A, B, A as three records, not two. A
        "missed" trace is judged from the history so far (`_judge_missed`) and dropped when the history shows it was
        handled."""
        fresh = []
        for auto_id, name, traces, spec_text in batch:
            fresh += [(t.when, auto_id, name, t, spec_text) for t in traces
                      if t.outcome is not None and t.outcome not in LIVE_OUTCOMES and id(t) not in self._seen]
        if not fresh:
            return
        fresh.sort(key=lambda item: item[0])  # stable: equal times keep the order they were given in
        for _when, auto_id, name, trace, spec_text in fresh:
            self._seen[id(trace)] = trace
            record = compact_trace(trace.to_dict(), name, self._spec(auto_id, spec_text),
                                   aware_of(trace.when) if aware_of else None)
            if trace.outcome == "missed":
                decision = self._judge_missed(auto_id, trace, aware_of)
                if decision is None:
                    continue
                record["missed"] = decision
            self._note(auto_id, record)
            if self.records and same_group(self.records[-1], record):
                self.records[-1] = merge_pair(self.records[-1], record)
            else:
                self.records.append(record)
                self.urgent = True
        del self.records[:-MAX_STORED]
        self.dirty = True

    def ingest(self, auto_id: str, name: str, traces: list, spec_text: Optional[str],
               aware_of: Optional[Callable] = None) -> None:
        """Record the traces of one rule (see `ingest_all`)."""
        self.ingest_all([(auto_id, name, traces, spec_text)], aware_of)

    def forget_except(self, live: set, loaded_ids: set) -> None:
        """Drop the memory of traces that left the engine's rings (and of rules that are gone)."""
        for key in set(self._seen) - live:
            del self._seen[key]
        for auto_id in set(self._specs) - loaded_ids:
            del self._specs[auto_id]

    def prune_facts(self, keep: set) -> None:
        """Drop the facts of rules that no longer exist (the caller says which do, once it knows them all)."""
        for auto_id in set(self.facts) - set(keep):
            del self.facts[auto_id]
            self.dirty = True

    # -- saving ----------------------------------------------------------------------------------------------------

    def save(self, now: datetime) -> None:
        """Atomic write (a temp file, then `os.replace`). Raises OSError when it cannot; `dirty` stays set."""
        if self.blocked:
            raise OSError(f"not overwriting {self.path}: it could not be read or kept aside")
        text = json.dumps({"version": HISTORY_VERSION, "saved_at": aware(now), "began": self.began, "lost": self.lost,
                           "records": self.records, "rules": self.facts}, indent=1, sort_keys=True, allow_nan=False)
        temp = self.path + ".tmp"
        try:
            with open(temp, "w", encoding="utf-8") as handle:
                handle.write(text)
            os.replace(temp, self.path)
        except OSError:
            try:
                os.remove(temp)
            except OSError:
                pass
            raise
        self.dirty = self.urgent = False

    def lost_notice(self, now: datetime) -> Optional[dict]:
        """The notice while it is still shown (it ends after LOST_NOTICE)."""
        if self.lost is None:
            return None
        try:
            age = (now - _aware_time(self.lost["since"])).total_seconds()
        except (ValueError, TypeError, OverflowError):
            return self.lost
        return self.lost if age < LOST_NOTICE.total_seconds() else None
