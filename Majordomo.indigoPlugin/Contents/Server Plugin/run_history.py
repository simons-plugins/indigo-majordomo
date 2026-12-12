"""The run history behind the dashboard's "Recently" list, kept across restarts (pure Python, no `indigo`).

The engine keeps each rule's traces in memory only, so after a restart "Recently" would be blank. This keeps a bounded
list of *records* (see `dashboard.py`) in the plugin's preferences folder, next to `status.json`, and, outside that
bound, a few *facts* per rule: its last run that acted, its last check that did nothing, its last failure, how many
runs it dropped to stay within the limits (and when the newest ran), and since when it has been tracked. So a rule's last line never depends on the capped list. It is
separate from the engine: it only reads the traces the engine already holds (and the ones of a rule that was just
removed), and the engine's own ring is not changed.

Each rule keeps its last 20 records of each of three kinds (see `dashboard.kind_of`): runs that started or failed,
checks that did nothing, and the rest. Two records of one rule are stored as one with a count when they are consecutive
for that rule (other rules' records between them do not keep them apart) and share an identity (see
`dashboard._identity`: the outcome, the spec version, the engine's note, the steps and their statuses, which `when`
item fired without its value, and the checks with their verdicts without the values read) and the later starts less
than 15 minutes after the earlier ends. The merged record keeps the newest run's values. So a rule that fires every
second and keeps being stopped by the same check costs one record, not the whole list.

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

from dashboard import (ACTED_OUTCOMES, FAILED_OUTCOMES, MAX_CONDITION_NODES, MAX_STEPS, add_record, aware,
                       compact_trace, kind_of)
from engine_trace import LIVE_OUTCOMES
from engine_triggers import TIME_GRACE

HISTORY_FILE = "run-history.json"
HISTORY_VERSION = 2  # 1: one shared list of 300 records; 2: per-rule limits, a verdict on each record
MAX_ACTED_PER_RULE = 20  # records kept per rule whose run started or failed (ran, failed, abandoned ...)
MAX_NOTHING_PER_RULE = 20  # records kept per rule that checked and did nothing, counted apart from the above
MAX_OTHER_PER_RULE = 20  # records kept per rule of the rest (missed, unknown, skipped ...), counted apart from both
MAX_FILE_RECORDS = 20000  # a safety bound on what is read from or kept in a file (so also on the rules it holds)
LOST_NOTICE = timedelta(days=7)  # how long the dashboard says the history was lost
MAX_FIRED = 50  # firing times a file of the previous build kept per rule (read only, for `legacy_before`)
OCCURRENCES_KEPT = timedelta(hours=48)  # how long the due time of a handled time firing is remembered
MAX_OCCURRENCES = 200  # a safety bound when reading a file; the age limit is what normally trims the list
AHEAD_LIMIT = timedelta(days=1)  # an occurrence this far ahead of the one being noted is a clock mistake: dropped
MAX_OPEN = 50  # open runs read from a file (a plugin has a few at a time)
NOT_HANDLED = ("missed", "trigger_unknown")  # outcomes that say the due time was not acted on
KINDS = ("stopped", "unrecorded", "loaded")  # the judgements a missed row can carry


def split_by_limit(records: list) -> tuple:
    """(the records kept, the records dropped), both oldest first: each rule's oldest ones of each kind dropped past
    its limit, and the whole list cut to the safety bound. Neither kind of one rule, nor any other rule, can push a
    record out. Pure: nothing is changed."""
    limits = {"nothing": MAX_NOTHING_PER_RULE, "acted": MAX_ACTED_PER_RULE, "other": MAX_OTHER_PER_RULE}
    seen: dict = {}
    keep, over = [], []
    cut = list(records[:-MAX_FILE_RECORDS]) if len(records) > MAX_FILE_RECORDS else []  # older than the bound allows
    for record in reversed(records[-MAX_FILE_RECORDS:]):
        key = (record["rule_id"], kind_of(record))
        seen[key] = seen.get(key, 0) + 1
        if seen[key] <= limits[key[1]]:
            keep.append(record)
        else:
            over.append(record)
    keep.reverse()
    over.reverse()
    return keep, cut + over  # the cut ones are older than every other record, so this is oldest first


def limit_per_rule(records: list) -> list:
    """The records kept by `split_by_limit`."""
    return split_by_limit(records)[0]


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
                and isinstance(record.get("verdict", ""), str)
                and isinstance(record.get("trigger_key", ""), str) and isinstance(record.get("shape", ""), str)
                and isinstance(record.get("why", ""), str) and isinstance(record.get("words_fault", ""), str) and isinstance(record.get("started_by", ""), str)
                and _valid_requirements(record.get("requirements", [])) and _whole(record.get("count")) and record["count"] >= 1 and _whole(record.get("step_count"))
                and isinstance(record.get("conditions"), list) and len(record["conditions"]) <= MAX_CONDITION_NODES + 1
                and all(isinstance(c, dict) for c in record["conditions"])
                and isinstance(record.get("steps"), list) and len(record["steps"]) <= MAX_STEPS
                and all(isinstance(s, dict) and _whole(s.get("index")) and isinstance(s.get("status"), str)
                        for s in record["steps"])
                and _valid_version(record.get("spec_version"))
                and _valid_missed(record.get("missed")) and record.get("was") in (None, "running", "queued")
                and _aware_time(record["first_when"]) and _aware_time(record["last_when"]))
    except (ValueError, TypeError):
        return False


def _valid_requirements(value) -> bool:
    """The plain-words list of a record: absent (a record from before it was made) or a bounded list of lines."""
    return isinstance(value, list) and len(value) <= 40 and all(
        isinstance(r, dict) and isinstance(r.get("text"), str) and isinstance(r.get("found"), str)
        and r.get("met") in ("yes", "no", "unknown", "none") and _whole(r.get("depth")) for r in value)


def _valid_version(value) -> bool:
    """The number of the kept spec version a run used: absent (a run from before versions were noted, or one whose
    version could not be found) or a whole number from 1."""
    return value is None or (_whole(value) and value >= 1)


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
        if not isinstance(mark, dict) or not isinstance(mark.get("when"), str) \
                or not _valid_version(mark.get("spec_version")):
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


def _good_occurrences(value, limit: int) -> list:
    """The stored occurrences that are usable ({"due": the engine's own naive text, "at": the same as an aware time,
    for ageing}), at most the last `limit`. Anything else, including a bare aware time, is left out."""
    if not isinstance(value, list):
        return []
    good = []
    for item in value:
        try:
            if isinstance(item, dict) and isinstance(item.get("due"), str) and isinstance(item.get("at"), str):
                datetime.fromisoformat(item["due"])
                _aware_time(item["at"])
                good.append({"due": item["due"], "at": item["at"]})
        except ValueError:
            continue
    return good[-limit:]


def _tidy_facts(facts: dict, now: datetime) -> None:
    """Make what an older or odd file holds safe to use: a list of times that is too long or has bad entries is
    trimmed, never a reason to lose the history. A rule of the previous build (no occurrences) gets `legacy_before`:
    the time-window match on its `fired` list and records is used for due times before this moment only."""
    for fact in facts.values():
        fact.pop("total", None)  # the firing counter of an earlier build: it could drift from the records, so it is gone
        if "fired" in fact:
            fact["fired"] = _good_times(fact["fired"], MAX_FIRED)
        raw = fact.get("occurrences")
        fact["occurrences"] = _good_occurrences(raw, MAX_OCCURRENCES)
        if not isinstance(raw, list) or len(_good_occurrences(raw, len(raw))) != len(raw):
            # none, or not all in the current shape (an earlier build): the time-window fallback covers the gap
            fact.setdefault("legacy_before", aware(now))
        if "legacy_before" in fact and not _good_times([fact["legacy_before"]], 1):
            del fact["legacy_before"]


def _open_runs(value) -> list:
    """The open runs of a file: the valid ones (at most MAX_OPEN); anything else is left out, never a lost history."""
    if not isinstance(value, list):
        return []
    return [r for r in value if _valid_record(r) and r.get("was") in ("running", "queued")][-MAX_OPEN:]


def _valid_facts(facts) -> bool:
    return isinstance(facts, dict) and all(
        isinstance(k, str) and isinstance(f, dict) and isinstance(f.get("since"), str) and _valid_marks(f)
        and _valid_dropped(f) for k, f in facts.items())


def _valid_dropped(fact: dict) -> bool:
    """`dropped` (runs removed to stay within the limits) and `dropped_until` (when the newest of them last ran) are
    optional, since a file of the previous build has neither: absent reads as nothing dropped."""
    if "dropped" in fact and not (_whole(fact["dropped"]) and fact["dropped"] >= 0):
        return False
    if "dropped_until" in fact:
        if not isinstance(fact["dropped_until"], str):
            return False
        _aware_time(fact["dropped_until"])
    return True


class RunHistory:
    def __init__(self, path: str, action_names=None):
        self.path = path
        self._action_names = action_names  # the lookup of describe.describe_step; new records only
        self.records: list = []  # oldest first
        self.facts: dict = {}  # automation id -> acted, checked, failed (each None or a mark), since, dropped, dropped_until
        self.began: str = ""  # when this history file was first made
        self.lost: Optional[dict] = None  # {"since": time, "message": text} while the notice is shown
        self.dirty = False  # something changed since the last save
        self.urgent = False  # a new record (not only a count) was added since the last save
        self.blocked = False  # a bad file that could not be kept aside: never overwritten
        self.open_runs: list = []  # runs seen live and not yet seen finished: records with outcome "interrupted"
        self._open_by_trace: dict = {}  # id(trace) -> (trace, its entry in open_runs)
        self._observed: dict = {}  # automation id -> when this run of the plugin first saw the rule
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
            if not isinstance(data, dict) or not _whole(data.get("version")) or data["version"] < 1 or \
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
            stored = len(data["records"])
            self.records, self.facts = data["records"], facts
            self._trim()  # a version 1 file is converted here: records stay as they are
            records = self.records
            if data["version"] < 2:  # runs counted by version 1 were merged whatever the gap: say that is not known
                for record in records:
                    if record["count"] > 1:
                        record["loose"] = True
            self._interrupted(_open_runs(data.get("open_runs")))
            self.began = began or aware(now)
            if data["version"] < HISTORY_VERSION or len(records) < stored:
                self.dirty = self.urgent = True  # written again in the current format, within the current limits
            self.lost = lost if lost is not None and 0 <= (now - _aware_time(lost["since"])).total_seconds() \
                < LOST_NOTICE.total_seconds() else None
            return ""
        except FileNotFoundError:
            self.began = aware(now)
            return ""
        except Exception as exc:  # whatever is wrong with the file, the plugin goes on with an empty, flagged list
            self.records, self.facts, self.lost, self.open_runs = [], {}, None, []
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
        """Note that these rules exist: each gets its facts entry, with the time it was first seen (and this run of
        the plugin remembers when it first saw each)."""
        for auto_id in auto_ids:
            self._observed.setdefault(auto_id, aware(now))
            if auto_id not in self.facts:
                self.facts[auto_id] = {"acted": None, "checked": None, "failed": None,
                                       "since": aware(now), "occurrences": []}
                self.dirty = True

    def _fact(self, auto_id: str, since: str) -> dict:
        return self.facts.setdefault(auto_id, {"acted": None, "checked": None, "failed": None,
                                               "since": since, "occurrences": []})

    def _note(self, auto_id: str, record: dict) -> None:
        if record["outcome"] == "missed":  # not a firing: it is neither a run nor a check
            return
        fact = self._fact(auto_id, record["first_when"])
        mark = {"when": record["last_when"], "outcome": record["outcome"]}
        if record.get("spec_version") is not None:
            mark["spec_version"] = record["spec_version"]
        if record["outcome"] in ACTED_OUTCOMES:
            fact["acted"] = mark
        if record["outcome"] == "conditions_false":
            fact["checked"] = {"when": record["last_when"]}
        if record["outcome"] in FAILED_OUTCOMES:
            fact["failed"] = mark

    def _trim(self) -> None:
        """Keep the records within the limits and write down what that dropped: each rule's `dropped` (runs, so a
        merged record counts its whole count) and `dropped_until` (the newest dropped run's last time). A missed
        report is not a run, so dropping one is not counted. Only this removes records for the limit: a deleted rule's
        records (`prune_facts`) and an unreadable file (`lost`) are reported in their own ways."""
        self.records[:], dropped = split_by_limit(self.records)
        for record in dropped:
            if record["outcome"] == "missed":
                continue
            fact = self._fact(record["rule_id"], record["first_when"])
            fact["dropped"] = fact.get("dropped", 0) + record["count"]
            if "dropped_until" not in fact or _aware_time(record["last_when"]) > _aware_time(fact["dropped_until"]):
                fact["dropped_until"] = record["last_when"]
        if dropped:
            self.dirty = True

    # -- which due times were handled ------------------------------------------------------------------------------

    @staticmethod
    def _due_texts(trace, aware_of: Optional[Callable]) -> tuple:
        """(the engine's own text of the due time of a time trigger's firing or missed report, the same as an aware
        time). The engine writes the first identically for a firing and for a missed report, so that is what they are
        matched on; the aware time is only for ageing and for wording. Raises KeyError, TypeError or ValueError when
        the trace has no readable due time (the aware time alone is read leniently: see `_aware_due`)."""
        text = trace.fired_by["occurrence"]
        naive = datetime.fromisoformat(text)
        try:
            at = aware_of(naive) if aware_of else aware(naive)
            _aware_time(at)
        except (TypeError, ValueError, OverflowError, OSError, AttributeError):
            at = ""
        return text, at

    def _notice(self, batch: list, aware_of: Optional[Callable], version_of: Optional[Callable] = None) -> None:
        """When a trace is first seen, live or finished, note the due time it was a firing of (a time trigger's
        `occurrence`), unless it says the time was not acted on; and list a trace first seen live as open until it is
        seen finished. Looking at a run only once it has finished loses one that was still going when the plugin
        stopped, and a counted record cannot say which firings it holds."""
        for auto_id, name, traces, spec_text in batch:
            for trace in traces:
                if trace.outcome is None:
                    continue
                if trace.outcome in LIVE_OUTCOMES and id(trace) in self._open_by_trace:
                    self._refresh_open(self._open_by_trace[id(trace)][1], auto_id, name, trace, spec_text, aware_of)
                if id(trace) in self._noticed:
                    continue
                self._noticed[id(trace)] = trace
                if trace.outcome in LIVE_OUTCOMES:
                    self._open(auto_id, name, trace, spec_text, aware_of, version_of)
                if trace.outcome in NOT_HANDLED or trace.fired_by.get("kind") != "time":
                    continue
                try:
                    text, at = self._due_texts(trace, aware_of)
                    self._note_occurrence(auto_id, text, at or aware(datetime.fromisoformat(text)))
                except (KeyError, TypeError, ValueError, OverflowError, OSError):
                    continue  # not noted: a later "missed" report for it then gets a row, never silence

    @staticmethod
    def _version(version_of: Optional[Callable], auto_id: str, spec_text) -> Optional[int]:
        """The number of the kept version with this text, from the caller (which returns None when it cannot say), or
        None. A run is never stamped with a guess."""
        if version_of is None or not spec_text:
            return None
        number = version_of(auto_id, spec_text)
        return number if _whole(number) and number >= 1 else None

    def _open(self, auto_id: str, name: str, trace, spec_text, aware_of: Optional[Callable],
              version_of: Optional[Callable] = None) -> None:
        """List a run seen live. Saved promptly, so that a crash does not lose it. Never raises."""
        if id(trace) in self._open_by_trace:
            return
        try:
            when = aware_of(trace.when) if aware_of else None
            record = compact_trace(trace.to_dict(), name, self._spec(auto_id, spec_text), when,
                                   self._version(version_of, auto_id, spec_text), self._action_names)
        except Exception:  # whatever is odd about the trace, the run is still listed, with less to show
            record = {"rule_id": str(auto_id), "rule_name": str(name or auto_id), "outcome": "", "count": 1,
                      "first_when": self.started, "last_when": self.started, "detail": "", "trigger": "",
                      "conditions": [], "steps": [], "step_count": 0}
        entry = dict(record, outcome="interrupted", was=trace.outcome, detail="")
        self.open_runs.append(entry)
        self._open_by_trace[id(trace)] = (trace, entry)
        self.dirty = self.urgent = True

    def _refresh_open(self, entry: dict, auto_id: str, name: str, trace, spec_text, aware_of) -> None:
        """Bring a listed open run up to date with the live trace (its state, what its conditions said and which
        steps have run), so a run cut short shows how far it got. A change rides the normal save; the shutdown save
        carries the latest. Never raises."""
        try:
            now = compact_trace(trace.to_dict(), name, self._spec(auto_id, spec_text), None,
                                action_names=self._action_names)
        except Exception:  # an odd trace keeps what was listed
            return
        latest = {"was": trace.outcome, "conditions": now["conditions"], "steps": now["steps"],
                  "step_count": now["step_count"]}
        if any(entry.get(k) != v for k, v in latest.items()):
            entry.update(latest)
            self.dirty = True

    def _close(self, trace) -> Optional[dict]:
        """Stop listing a run as open. Returns the entry it had (None when it was not seen running): the entry's
        version is the one the run started under, which is the only one that is known for it."""
        item = self._open_by_trace.pop(id(trace), None)
        if item is None:
            return None
        self.open_runs[:] = [e for e in self.open_runs if e is not item[1]]
        self.dirty = self.urgent = True
        return item[1]

    def _interrupted(self, runs: list) -> None:
        """At load: every run left open in the file belongs to a previous run of the plugin that stopped (cleanly or
        not) before it finished. Each becomes a record of its own."""
        if not runs:
            return
        for run in runs:
            record = dict(run, outcome="interrupted", count=1)
            self._note(run["rule_id"], record)
            self.records.append(record)
        self.records.sort(key=lambda r: _aware_time(r["last_when"]))  # stable: equal times keep their order
        self._trim()
        self.dirty = self.urgent = True

    def _note_occurrence(self, auto_id: str, due_text: str, at_text: str) -> None:
        """Remember the due time of a handled time firing: `due_text` as the engine wrote it, `at_text` as an aware
        time (for ageing only). Entries older than OCCURRENCES_KEPT before this one, or more than AHEAD_LIMIT after
        it (a clock that was wrong), are dropped."""
        fact = self._fact(auto_id, at_text)
        times = fact["occurrences"] = _good_occurrences(fact.get("occurrences"), MAX_OCCURRENCES)
        due = datetime.fromisoformat(due_text)
        if not any(datetime.fromisoformat(t["due"]) == due for t in times):
            times.append({"due": due_text, "at": at_text})
            self.dirty = self.urgent = True  # rare (about once a day a trigger), and a crash must not lose it
        at = _aware_time(at_text)
        fact["occurrences"] = [t for t in times if -AHEAD_LIMIT <= at - _aware_time(t["at"]) <= OCCURRENCES_KEPT]

    def _handled(self, auto_id: str, naive_due: datetime, due: datetime) -> bool:
        """True when a firing of that time trigger was noted for this due time (the engine's own text of it). A rule
        from a file the previous build wrote also matches, for due times before this build first loaded it, a firing
        in its `fired` list or either end of a record from the due time to the engine's grace after it."""
        fact = self.facts.get(auto_id) or {}
        if any(datetime.fromisoformat(t["due"]) == naive_due
               for t in _good_occurrences(fact.get("occurrences"), MAX_OCCURRENCES)):
            return True
        legacy = _good_times([fact.get("legacy_before")], 1)
        if not legacy or due >= _aware_time(legacy[0]):
            return False
        times = _good_times(fact.get("fired"), MAX_FIRED)
        for r in self.records:
            if r["rule_id"] == auto_id and r["outcome"] not in NOT_HANDLED:
                times += [r["first_when"], r["last_when"]]
        for when in times:
            try:
                if timedelta(0) <= _aware_time(when) - due <= TIME_GRACE:
                    return True
            except (ValueError, TypeError):
                continue
        return False

    def _judge_missed(self, auto_id: str, trace, aware_of: Optional[Callable]) -> Optional[dict]:
        """What to record for a firing the engine reported missed: None only when the history shows that due time
        was handled, else {"kind", "due"}. Anything that cannot be decided is a row that says it may have run. The
        engine reports one when a time passed before the rule was loaded: at startup, and when the rule is added,
        edited while the plugin runs.
        - "stopped": the history covers the due time, the rule was known then, and this run of the plugin had not yet
          seen the rule: the plugin was down or still starting. A warning. A due time noticed more than the engine's
          grace late is also "stopped" (stopped or stalled).
        - "loaded": this run of the plugin was already watching the rule at the due time and did not note a firing, so
          it did not run; the report exists because the rule was changed after it. Or the rule is newer than the due
          time.
        - "unrecorded": the history began after the due time, or was lost, or the due time cannot be read."""
        try:
            text, due_text = self._due_texts(trace, aware_of)
            naive = datetime.fromisoformat(text)
            due = _aware_time(due_text)
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            return {"kind": "unrecorded", "due": ""}
        try:
            if self._handled(auto_id, naive, due):
                return None
            return {"kind": self._kind(auto_id, trace, naive, due), "due": due_text}
        except Exception:  # the facts are not what this code wrote: unknown is never "handled"
            return {"kind": "unrecorded", "due": due_text}

    def _kind(self, auto_id: str, trace, naive: datetime, due: datetime) -> str:
        try:
            if due < _aware_time(self.began):
                return "unrecorded"
        except (ValueError, TypeError):
            return "unrecorded"
        try:
            since = _aware_time((self.facts.get(auto_id) or {})["since"])
        except (KeyError, ValueError, TypeError):
            return "unrecorded"
        if since > due:
            return "loaded"
        try:
            seed = timedelta(0) <= trace.when - naive <= TIME_GRACE  # a report made at a load, not a late notice
            seen = _aware_time(self._observed[auto_id])
            if seed and due > seen:
                return "loaded"
        except (KeyError, ValueError, TypeError):
            pass  # not seen by this run of the plugin, or a trace of an odd shape: what the facts say
        return "stopped"

    def ingest_all(self, batch: list, aware_of: Optional[Callable] = None,
                   version_of: Optional[Callable] = None) -> None:
        """Record the finished traces of several rules that were not recorded before, in the order they happened.
        `batch` is a list of (automation id, name, traces, spec text); `aware_of(when)` gives a naive local time as
        text with a UTC offset. Sorting across all the rules first keeps the list in time order. A record merges into the latest record of its own rule, wherever that sits (other rules' records in between do not keep two runs apart; a run of the same rule with another outcome or result does). A
        "missed" trace is judged from the history so far (`_judge_missed`) and dropped when the history shows it was
        handled."""
        self._notice(batch, aware_of, version_of)
        fresh = []
        for auto_id, name, traces, spec_text in batch:
            fresh += [(t.when, auto_id, name, t, spec_text) for t in traces
                      if t.outcome is not None and t.outcome not in LIVE_OUTCOMES and id(t) not in self._seen]
        if not fresh:
            return
        fresh.sort(key=lambda item: item[0])  # stable: equal times keep the order they were given in
        for _when, auto_id, name, trace, spec_text in fresh:
            self._seen[id(trace)] = trace
            was_open = self._close(trace)
            # A run seen while it was going keeps the version it was listed with (the text may have been replaced
            # since: that is how a run is abandoned). Only a run first seen already finished is looked up, now.
            version = was_open.get("spec_version") if was_open is not None else \
                self._version(version_of, auto_id, spec_text)
            record = compact_trace(trace.to_dict(), name, self._spec(auto_id, spec_text),
                                   aware_of(trace.when) if aware_of else None, version, self._action_names)
            if trace.outcome == "missed":
                decision = self._judge_missed(auto_id, trace, aware_of)
                if decision is None:
                    continue
                record["missed"] = decision
            self._note(auto_id, record)
            if add_record(self.records, record):
                self.urgent = True
        self._trim()
        self.dirty = True

    def ingest(self, auto_id: str, name: str, traces: list, spec_text: Optional[str],
               aware_of: Optional[Callable] = None, version_of: Optional[Callable] = None) -> None:
        """Record the traces of one rule (see `ingest_all`)."""
        self.ingest_all([(auto_id, name, traces, spec_text)], aware_of, version_of)

    def forget_except(self, live: set, loaded_ids: set) -> None:
        """Drop the memory of traces that left the engine's rings (and of rules that are gone)."""
        for key in set(self._seen) - live:
            del self._seen[key]
        for key in set(self._noticed) - live:
            del self._noticed[key]
        for key, (_trace, entry) in list(self._open_by_trace.items()):
            if key not in live and entry["rule_id"] in loaded_ids:  # its rule is loaded and its ring lost the trace
                self._open_by_trace.pop(key)
                self.open_runs[:] = [e for e in self.open_runs if e is not entry]
                self.dirty = self.urgent = True
        for auto_id in set(self._specs) - loaded_ids:
            del self._specs[auto_id]

    def prune_facts(self, keep: set) -> None:
        """Drop the facts of rules that no longer exist (the caller says which do, once it knows them all)."""
        for auto_id in set(self.facts) - set(keep):
            del self.facts[auto_id]
            self.dirty = True
        gone = [r for r in self.records if r["rule_id"] not in keep]  # a deleted rule's records go with its facts
        if gone:
            self.records[:] = [r for r in self.records if r["rule_id"] in keep]
            self.dirty = True

    # -- saving ----------------------------------------------------------------------------------------------------

    def save(self, now: datetime) -> None:
        """Atomic write (a temp file, then `os.replace`). Raises OSError when it cannot; `dirty` stays set."""
        if self.blocked:
            raise OSError(f"not overwriting {self.path}: it could not be read or kept aside")
        text = json.dumps({"version": HISTORY_VERSION, "saved_at": aware(now), "began": self.began, "lost": self.lost,
                           "records": self.records, "rules": self.facts, "open_runs": self.open_runs}, indent=1,
                          sort_keys=True, allow_nan=False)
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
