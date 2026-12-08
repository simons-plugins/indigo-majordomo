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
from engine_triggers import TIME_GRACE

HISTORY_FILE = "run-history.json"
HISTORY_VERSION = 1
MAX_STORED = 300  # records kept (each is a run, or a count of identical consecutive ones)
LOST_NOTICE = timedelta(days=7)  # how long the dashboard says the history was lost
MAX_FIRED = 50  # firing times a file of the previous build kept per rule (read only, for `legacy_before`)
OCCURRENCES_KEPT = timedelta(hours=48)  # how long the due time of a handled time firing is remembered
MAX_OCCURRENCES = 200  # a safety bound when reading a file; the age limit is what normally trims the list
SAME_INSTANT = timedelta(seconds=1)  # two texts of one due time can differ by the second the aware clock truncates
NOT_HANDLED = ("missed", "trigger_unknown")  # outcomes that say the due time was not acted on
KINDS = ("stopped", "unrecorded", "loaded")  # the judgements a missed row can carry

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
    if not isinstance(missed, dict) or missed.get("kind") not in KINDS \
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
    return all(isinstance(fact[k]["outcome"], str) for k in ("acted", "failed") if fact.get(k))


def _good_times(value, limit: int) -> list:
    """The times in a stored list that parse, at most the last `limit` of them; anything else is left out."""
    if not isinstance(value, list):
        return []
    good = []
    for when in value:
        try:
            if isinstance(when, str) and _aware_time(when):
                good.append(when)
        except ValueError:
            continue
    return good[-limit:]


def _tidy_facts(facts: dict, now: datetime) -> None:
    """Make what an older or odd file holds safe to use: a list of times that is too long or has bad entries is
    trimmed, never a reason to lose the history. A rule of the previous build (no occurrences) gets `legacy_before`:
    the time-window match on its `fired` list and records is used for due times before this moment only."""
    for fact in facts.values():
        if "fired" in fact:
            fact["fired"] = _good_times(fact["fired"], MAX_FIRED)
        if "occurrences" in fact:
            fact["occurrences"] = _good_times(fact["occurrences"], MAX_OCCURRENCES)
        else:
            fact["occurrences"] = []
            fact.setdefault("legacy_before", aware(now))
        if "legacy_before" in fact and not _good_times([fact["legacy_before"]], 1):
            del fact["legacy_before"]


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
        self.started: str = ""  # when this run of the plugin loaded its history (the plugin was running from then)
        self._seen: dict = {}  # id(trace) -> trace, for the finished traces already recorded (held so ids stay unique)
        self._noticed: dict = {}  # id(trace) -> trace, every trace (live or finished) whose due time was noted
        self._specs: dict = {}  # automation id -> (text, parsed spec), to word what set a run off

    # -- loading ---------------------------------------------------------------------------------------------------

    def load(self, now: datetime) -> str:
        """Read the file. Returns "" or a problem message (the list is then empty and `lost` is set). Never raises.
        `now` has a UTC offset."""
        self.started = aware(now)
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
            _tidy_facts(facts, now)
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
                                       "since": aware(now), "occurrences": []}
                self.dirty = True

    def _fact(self, auto_id: str, since: str) -> dict:
        return self.facts.setdefault(auto_id, {"acted": None, "checked": None, "failed": None, "total": 0,
                                               "since": since, "occurrences": []})

    def _note(self, auto_id: str, record: dict) -> None:
        if record["outcome"] == "missed":  # not a firing: it is neither a run nor a check
            return
        fact = self._fact(auto_id, record["first_when"])
        fact["total"] += 1
        mark = {"when": record["last_when"], "outcome": record["outcome"]}
        if record["outcome"] in RUN_OUTCOMES:
            fact["acted"] = mark
        if record["outcome"] == "conditions_false":
            fact["checked"] = {"when": record["last_when"]}
        if record["outcome"] in FAILED_OUTCOMES:
            fact["failed"] = mark

    # -- which due times were handled ------------------------------------------------------------------------------

    @staticmethod
    def _due_text(trace, aware_of: Optional[Callable]) -> str:
        """The due time of a time trigger's firing (or missed report) as text with a UTC offset. Raises when the
        trace has none or it cannot be read; the engine writes the same text for a firing and for a missed report."""
        naive = datetime.fromisoformat(trace.fired_by["occurrence"])
        text = aware_of(naive) if aware_of else aware(naive)
        _aware_time(text)
        return text

    def _notice(self, batch: list, aware_of: Optional[Callable]) -> None:
        """When a trace is first seen, live or finished, note the due time it was a firing of (a time trigger's
        `occurrence`), unless it says the time was not acted on. Looking at a run only once it has finished loses
        one that was still going when the plugin stopped, and a counted record cannot say which firings it holds."""
        for auto_id, _name, traces, _text in batch:
            for trace in traces:
                if trace.outcome is None or id(trace) in self._noticed:
                    continue
                self._noticed[id(trace)] = trace
                if trace.outcome in NOT_HANDLED or trace.fired_by.get("kind") != "time":
                    continue
                try:
                    self._note_occurrence(auto_id, self._due_text(trace, aware_of))
                except (KeyError, TypeError, ValueError, OverflowError, OSError):
                    continue  # not noted: a later "missed" report for it then gets a row, never silence

    def _note_occurrence(self, auto_id: str, due_text: str) -> None:
        fact = self._fact(auto_id, due_text)
        times = fact.get("occurrences")
        times = fact["occurrences"] = _good_times(times, MAX_OCCURRENCES)
        due = _aware_time(due_text)
        if any(abs(_aware_time(t) - due) <= SAME_INSTANT for t in times):
            return
        times.append(due_text)
        newest = max(_aware_time(t) for t in times)
        fact["occurrences"] = [t for t in times if newest - _aware_time(t) <= OCCURRENCES_KEPT]
        self.dirty = self.urgent = True  # rare (about once a day a trigger), and a crash must not lose it

    def _handled(self, auto_id: str, due: datetime) -> bool:
        """True when a firing of that time trigger was noted for this due time. A rule from a file the previous build
        wrote also matches, for due times before this build first loaded it, a firing in its `fired` list or in a
        single record from the due time to the engine's grace after it (that build kept nothing better)."""
        fact = self.facts.get(auto_id) or {}
        noted = _good_times(fact.get("occurrences"), MAX_OCCURRENCES)
        if any(abs(_aware_time(t) - due) <= SAME_INSTANT for t in noted):
            return True
        legacy = _good_times([fact.get("legacy_before")], 1)
        if not legacy or due >= _aware_time(legacy[0]):
            return False
        times = _good_times(fact.get("fired"), MAX_FIRED)
        times += [r["last_when"] for r in self.records
                  if r["rule_id"] == auto_id and r["count"] == 1 and r["outcome"] not in NOT_HANDLED]
        for when in times:
            try:
                if timedelta(0) <= _aware_time(when) - due <= TIME_GRACE:
                    return True
            except (ValueError, TypeError):
                continue
        return False

    def _judge_missed(self, auto_id: str, trace, aware_of: Optional[Callable]) -> Optional[dict]:
        """What to record for a firing the engine reported missed: None only when the history shows that due time
        was handled, else {"kind", "due"}. Anything that cannot be decided is a row that says it may have run.
        - "stopped": the history covers the due time and the rule was known then, so the plugin was not running (or
          stalled): a warning.
        - "loaded": the plugin was running at the due time (it started before it), or the rule was first seen after
          it, and yet the rule was only now loaded: the rule was added, edited, switched on or reloaded after the due
          time. A report whose due time is further back than the engine's grace is a late notice, not a load, so it
          is never "loaded" for that reason.
        - "unrecorded": the history began after the due time, or was lost, or the due time cannot be read."""
        try:
            due_text = self._due_text(trace, aware_of)
            due = _aware_time(due_text)
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            return {"kind": "unrecorded", "due": ""}
        try:
            if self._handled(auto_id, due):
                return None
            return {"kind": self._kind(auto_id, trace, due), "due": due_text}
        except Exception:  # the facts are not what this code wrote: unknown is never "handled"
            return {"kind": "unrecorded", "due": due_text}

    def _kind(self, auto_id: str, trace, due: datetime) -> str:
        try:
            if due < _aware_time(self.began):
                return "unrecorded"
        except (ValueError, TypeError):
            return "unrecorded"
        try:
            seed = timedelta(0) <= trace.when - datetime.fromisoformat(trace.fired_by["occurrence"]) <= TIME_GRACE
            if seed and due >= _aware_time(self.started):
                return "loaded"
        except (KeyError, ValueError, TypeError):
            pass  # no start time (or a trace of an odd shape): go on to what the facts say
        try:
            since = _aware_time((self.facts.get(auto_id) or {})["since"])
        except (KeyError, ValueError, TypeError):
            return "unrecorded"
        return "loaded" if since > due else "stopped"

    def ingest_all(self, batch: list, aware_of: Optional[Callable] = None) -> None:
        """Record the finished traces of several rules that were not recorded before, in the order they happened.
        `batch` is a list of (automation id, name, traces, spec text); `aware_of(when)` gives a naive local time as
        text with a UTC offset. Sorting across all the rules first is what keeps A, B, A as three records, not two. A
        "missed" trace is judged from the history so far (`_judge_missed`) and dropped when the history shows it was
        handled."""
        self._notice(batch, aware_of)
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
        for key in set(self._noticed) - live:
            del self._noticed[key]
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
