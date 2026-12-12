"""The data behind the dashboard page: ordering, collapsing, counting and wording (pure Python, no `indigo`).

`build_dashboard` turns what the plugin already knows (the agent snapshot, the automation devices' view, the recent
run records) into one plain dict, `majordomo-dashboard.json`, that the page only renders. All the logic is here so it
is tested; the page formats times in the browser's own zone and nothing else. The format is in docs/dashboard.md.

A *record* is what is kept of a finished run (see `run_history.py`): a few facts in plain data, oldest first.
Records of the same rule that are consecutive for that rule (another rule's records between them do not count), with the same outcome and result, close together in time, are one record with a `count` (merged once, when the run is recorded: never again when the data is built). A *row* is a record as the
page shows it, with its wording added.

Every text that came from a rule or a log (names, summaries, reasons) is passed through unchanged as a JSON string;
the page puts it on screen as text, never as markup.
"""

import hashlib
import json
from datetime import datetime, timedelta
from typing import Optional

from automation_devices import RUN_OUTCOMES
from check_verdict import reading_text, unrecorded_verdict, verdict_for
from check_words import explain_checks, started_by, strip_judged
from dashboard_detail import NO_STORE, DashboardVersions, other_rules, pending_unavailable, redact_spec
from describe import describe_step, describe_when, lead, only_if_lines, summarise

DASHBOARD_VERSION = 3  # 3: a verdict sentence and a checks flag on each run, a reading on each check, 20 runs per rule
# (2: lead, author_note, device_id, others, history, pending_change, a version on each run)

# Caps, so the file stays small however busy the house is.
MAX_RECENT = 100  # rows in "recent", after collapsing
MAX_RULE_RUNS = 20  # rows listed under one rule for each kind of record (see `kind_of`), newest first
MAX_CONDITION_NODES = 20  # conditions listed in one run's detail
MAX_STEPS = 20  # steps listed in one run's detail
MAX_VERDICT = 400  # characters of the sentence that says what the checks did
MERGE_WITHIN = timedelta(minutes=15)  # runs this close together, and identical, are one record with a count
MAX_TEXT = 200  # characters of any one text that came from outside (a reason, an error, a step's wording)
MAX_SPEC_CHARS = 20000  # characters of a rule's spec file shown
MAX_DESCRIPTION_ITEMS = 30  # lines in each part of a rule's description
MAX_PROBLEMS = 20  # plugin problems listed

STATUSES = ("on", "off", "waiting", "problem")
NOT_RUNNING_ORDER = {"problem": 0, "waiting": 1, "off": 2}
VERDICTS = ("true", "false", "unknown")

FAILED_OUTCOMES = ("failed", "engine_error", "tripped")
ACTED_OUTCOMES = RUN_OUTCOMES + ("interrupted",)  # a run that started: "interrupted" is treated like "abandoned"
KIND_OF = {"ran": "ran", "conditions_false": "nothing", "failed": "failed", "engine_error": "failed",
           "tripped": "failed"}  # every other outcome is "attention"
OUTCOME_WORDS = {
    "conditions_unknown": "checked, could not decide", "skipped_busy": "skipped, still busy with the last run",
    "abandoned": "stopped part-way", "trigger_unknown": "could not tell whether to start",
    "engine_error": "stopped by an internal error",
    "tripped": "stopped: too many runs in a minute", "failed": "failed",
}


def _clip(text, limit: int = MAX_TEXT) -> str:
    text = text if isinstance(text, str) else str(text)
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _shown(value) -> str:
    return repr(value) if isinstance(value, str) else str(value)


def _timestamp(text) -> float:
    try:
        return datetime.fromisoformat(text).timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        return 0.0


def aware(moment: datetime) -> str:
    """A time (naive means local) as text with its UTC offset."""
    return moment.astimezone().isoformat(timespec="seconds")


# -- turning one finished trace into a record ----------------------------------------------------------------------


def _trigger_base(fired_by: dict, spec: Optional[dict]) -> str:
    """What set a run off, without the value it carried."""
    item = None
    index = fired_by.get("when_index")
    if spec and isinstance(index, int) and not isinstance(index, bool) and 0 <= index < len(spec.get("when", [])):
        item = spec["when"][index]
    base = ""
    if item is not None:
        try:
            base = describe_when(item)
        except Exception:  # an odd spec must not lose the run; the plain fallback below says what it can
            base = ""
    if not base:
        kind = fired_by.get("kind")
        base = {"time": f"at {fired_by.get('time', '?')}", "every": f"every {fired_by.get('every', '?')}"}.get(
            kind, f"a {kind} changed" if kind in ("device", "variable") else "something happened")
    return base[:1].upper() + base[1:]


def _trigger_text(fired_by: dict, spec: Optional[dict]) -> str:
    text = _trigger_base(fired_by, spec)
    if "new" in fired_by:
        text += f" (now {_shown(fired_by['new'])})"
    return _clip(text)


def _trigger_key(fired_by: dict, spec: Optional[dict]) -> str:
    """Which `when` item fired, not the value it carried: two firings of one item have the same key."""
    index = fired_by.get("when_index")
    return _clip(f"{index if isinstance(index, int) and not isinstance(index, bool) else '?'}:"
                 f"{_trigger_base(fired_by, spec)}")


MAX_SHAPE_NODES = 500  # nodes of one condition tree that go into its shape


def check_shape(tree) -> str:
    """The checks of a run and what each said, without the values read: every node's depth, kind, wording and verdict,
    as a short digest. Two runs with the same shape stopped (or passed) at the same checks, whatever the readings."""
    parts: list = []

    def walk(node, depth):
        if not isinstance(node, dict) or len(parts) >= MAX_SHAPE_NODES:
            return
        parts.append(f"{depth}|{node.get('kind')}|{node.get('detail')}|{node.get('verdict')}")
        for child in node.get("children") or []:
            walk(child, depth + 1)

    walk(tree, 0)
    return hashlib.sha1("\n".join(parts).encode("utf-8", "replace")).hexdigest()[:16]


def flatten_conditions(tree) -> list:
    """The engine's condition tree as a flat list of {depth, text, verdict, reason, reading}. A verdict is true, false
    or unknown, as the trace says (never turned into false); a node with none is unknown. `reading` is the value a
    device-state or variable check read, as text, or None when none was (it could not be read, or this is another kind
    of check): None is never a guess. Cut at MAX_CONDITION_NODES."""
    out: list = []
    cut = [0]

    def walk(node, depth):
        if not isinstance(node, dict):
            return
        if len(out) >= MAX_CONDITION_NODES:
            cut[0] += 1
            return
        kind = node.get("kind", "?")
        words = {"all": "all of these", "any": "any of these", "not": "unless any of these" if node.get("unless") else "not this"}
        text = node.get("detail") or words.get(kind, kind)
        verdict = node.get("verdict")
        out.append({"depth": depth, "text": _clip(text), "verdict": verdict if verdict in VERDICTS else "unknown",
                    "reason": _clip(node.get("reason") or ""), "reading": reading_text(node)})
        for child in node.get("children") or []:
            walk(child, depth + 1)

    walk(tree, 0)
    if cut[0]:
        out.append({"depth": 0, "text": f"{cut[0]} more not shown", "verdict": "", "reason": "", "reading": None})
    return out


def compact_steps(steps, action_names=None) -> list:
    out = []
    for position, rec in enumerate(list(steps or [])[:MAX_STEPS]):
        try:
            text = describe_step(rec["step"], brief=True, names=action_names)[1]
        except Exception:  # a step this version cannot describe is still listed
            text = "a step"
        status = {"ok": "ok", "failed": "failed"}.get(rec.get("status"), "not_run")
        out.append({"index": rec.get("index", position), "text": _clip(text), "status": status,
                    "error": _clip(rec.get("error") or "")})
    return out


def compact_trace(trace: dict, name: str, spec: Optional[dict] = None, when: Optional[str] = None,
                  version: Optional[int] = None, action_names=None) -> dict:
    """A record of one finished run, from `Trace.to_dict()`. `spec` (the parsed rule) is only used to word what set
    it off. `version` is the number of the kept version of the spec the run used, when the caller could find it (a
    record without it says "version not recorded", never a guess). `when` is the run's time as text with a UTC offset, taken from an aware clock by the caller (a naive local
    time is ambiguous in the hour a clock change repeats); without it the trace's own naive time is read as local."""
    when = when or aware(datetime.fromisoformat(trace["when"]))
    fault: list = []
    why, requirements = explain_checks(str(trace["outcome"]), trace.get("conditions"), fault)
    record = {
        "rule_id": str(trace["automation_id"]), "rule_name": _clip(name or trace["automation_id"]),
        "outcome": str(trace["outcome"]), "count": 1, "first_when": when, "last_when": when,
        "detail": _clip(trace.get("detail") or ""), "trigger": _trigger_text(trace.get("fired_by") or {}, spec),
        "conditions": flatten_conditions(trace.get("conditions")), "steps": compact_steps(trace.get("steps"), action_names),
        "verdict": _clip(verdict_for(str(trace["outcome"]), trace.get("conditions")), MAX_VERDICT),
        "trigger_key": _trigger_key(trace.get("fired_by") or {}, spec), "shape": check_shape(trace.get("conditions")),
        "why": why, "requirements": requirements, "started_by": started_by(trace.get("fired_by") or {}, spec),
        "step_count": len(trace.get("steps") or []),
    }
    if fault:  # the words could not be made: the record says so, and the dashboard reports it once per rule
        record["words_fault"] = _clip(fault[0], 300)
    if version is not None:
        record["spec_version"] = version
    return record


def _identity(record: dict) -> tuple:
    """What two runs must share to be one row, apart from the time: the outcome, the version of the spec, the engine's
    note, the steps and their statuses, which `when` item fired (without its value) and the checks with what each said
    (without the values read). A record saved before the last two were kept is compared on its trigger text and its
    list of checks instead, and so never equals a record that has them."""
    steps = tuple((s.get("index"), s.get("text"), s.get("status")) for s in record.get("steps") or []
                  if isinstance(s, dict))
    base = (record.get("outcome"), record.get("spec_version"), record.get("detail"), record.get("step_count"), steps)
    if "trigger_key" in record and "shape" in record:
        return base + ("keyed", record["trigger_key"], record["shape"])
    return base + ("text", record.get("trigger"), json.dumps(record.get("conditions"), sort_keys=True, default=str))


def _close_together(older: dict, newer: dict) -> bool:
    """The newer record starts less than MERGE_WITHIN after the older one's last time (exactly that is too far)."""
    try:
        gap = datetime.fromisoformat(newer["first_when"]) - datetime.fromisoformat(older["last_when"])
    except (KeyError, TypeError, ValueError):
        return False  # a time that cannot be read or compared is never "close"
    return timedelta(0) <= gap < MERGE_WITHIN


def same_group(older: dict, newer: dict) -> bool:
    """Two records of one rule are one row (a count) only when `_identity` is the same and the newer one started less
    than MERGE_WITHIN after the older one's last time. Never "missed" (each has a due time of its own) or
    "interrupted" (each is a run that was cut short). The merged record keeps the newest run's values."""
    return older["outcome"] not in ("missed", "interrupted") and older["rule_id"] == newer["rule_id"] \
        and _identity(older) == _identity(newer) and _close_together(older, newer)


def merge_pair(older: dict, newer: dict) -> dict:
    """One record for two of the same rule and outcome: the count adds up, the detail is the newer one's. A record that
    stands for runs counted by the previous format (`loose`) stays loose: how far apart those runs were is not known."""
    merged = dict(newer, count=older["count"] + newer["count"], first_when=older["first_when"])
    if older.get("loose") or newer.get("loose"):
        merged["loose"] = True
    return merged


ACTED_KIND = ("ran", "failed", "engine_error", "tripped", "interrupted", "abandoned")


def kind_of(record: dict) -> str:
    """Which of a rule's three limits a record counts against: "acted" (the run started or failed), "nothing" (its
    conditions were not met) or "other" (a missed report, a trigger that could not be told, a run skipped because the
    rule was busy, conditions that could not be decided, anything not recognised)."""
    outcome = record.get("outcome")
    if outcome == "conditions_false":
        return "nothing"
    return "acted" if outcome in ACTED_KIND else "other"


def add_record(records: list, record: dict) -> bool:
    """Add a record (newer than every one in `records`, oldest first) to the list. It merges into the most recent
    record of its own rule, wherever that sits, when `same_group` holds: other rules' records in between do not keep
    two runs of one rule apart, but a record of the same rule with another outcome or result does. The merged record
    has the newer time, so it moves to the end and the list stays in time order. Returns True when a record was added,
    False when only a count moved."""
    for index in range(len(records) - 1, -1, -1):
        if records[index]["rule_id"] == record["rule_id"]:
            if same_group(records[index], record):
                merged = merge_pair(records[index], record)
                del records[index]
                records.append(merged)
                return False
            break
    records.append(record)
    return True


# -- wording a record as a row -------------------------------------------------------------------------------------


def _clock_text(text) -> str:
    """HH:MM of a stored time, as it was written (the server's own clock), or empty."""
    try:
        return datetime.fromisoformat(text).strftime("%H:%M")
    except (TypeError, ValueError):
        return ""


def missed_text(record: dict) -> str:
    """The wording of a missed firing, from the decision made when it was recorded (see run_history.py). Only a
    history that covers the due time may say the plugin was stopped; a rule loaded after the due time says so; anything
    else says it may have run. An old stored row without a "loaded" kind renders as before."""
    info = record.get("missed") or {}
    due = _clock_text(info.get("due"))
    if info.get("kind") == "stopped" and due:
        return f"due {due} while Majordomo was stopped or stalled; no run is recorded"
    if info.get("kind") == "loaded" and due:
        return f"due {due}, before this rule was loaded or changed; not run"
    return f"due {due or 'earlier'}, before run history began; it may have run"


def outcome_text(record: dict) -> str:
    outcome, count = record["outcome"], record["count"]
    if outcome == "missed":
        return missed_text(record)
    if outcome == "interrupted":
        if record.get("was") == "queued":
            return "never started: Majordomo stopped while it was queued"
        return "cut short: Majordomo stopped during this run"
    if outcome == "ran":
        steps = record["step_count"]
        return f"ran · {steps} step{'' if steps == 1 else 's'}" if count == 1 else f"ran {count} times"
    if outcome == "conditions_false":
        return "checked, did nothing" if count == 1 else f"checked {count} times, did nothing"
    base = OUTCOME_WORDS.get(outcome, outcome.replace("_", " "))
    if outcome == "failed":
        bad = next((s["index"] for s in record["steps"] if s["status"] == "failed"), None)
        if bad is not None:
            base = f"failed at step {bad + 1}"
    return base if count == 1 else f"{base} ({count} times)"


CHECKS_OF_VERDICT = {"true": "passed", "false": "stopped", "unknown": "unknown"}
CHECKS_OF_SENTENCE = (("Passed:", "passed"), ("Stopped at:", "stopped"), ("Could not decide:", "unknown"))


def checks_of(record: dict, verdict: str) -> str:
    """What the rule's checks did, from what the trace recorded, whatever the outcome: the verdict of the top of the
    recorded checks. A record with no checks recorded says what its sentence says (a record from before sentences were
    kept has one chosen by outcome); empty when it says nothing."""
    conditions = record.get("conditions")
    if isinstance(conditions, list) and conditions and isinstance(conditions[0], dict):
        found = CHECKS_OF_VERDICT.get(conditions[0].get("verdict"))
        if found:
            return found
    return next((word for prefix, word in CHECKS_OF_SENTENCE if verdict.startswith(prefix)), "")


def _base_id(record: dict) -> str:
    row_id = f"{record['rule_id']}|{record['first_when']}|{record['outcome']}"
    if record["outcome"] == "missed":
        row_id += "|" + str((record.get("missed") or {}).get("due", ""))
    return row_id


def unique_ids(records: list) -> dict:
    """A row id for each record (by `id(record)`): the time to the second, so two rows of one rule can share it; the
    later one (in the order of the list, which is time order) gets `|2`, the next `|3`. Stable while the records are."""
    seen: dict = {}
    out: dict = {}
    for record in records:
        base = _base_id(record)
        seen[base] = seen.get(base, 0) + 1
        out[id(record)] = base if seen[base] == 1 else f"{base}|{seen[base]}"
    return out


def make_row(record: dict, row_id: Optional[str] = None) -> dict:
    kind = KIND_OF.get(record["outcome"], "attention")
    if record["outcome"] == "missed":  # a missed firing that may well have run is not a warning
        kind = "attention" if (record.get("missed") or {}).get("kind") == "stopped" else "nothing"
    verdict = record.get("verdict") if isinstance(record.get("verdict"), str) else unrecorded_verdict(record["outcome"])
    # A record whose words could not be made, and one written before they were, show their stored sentence as the reason
    # (less only the engine's own "[judged on ...]" note) and no list of requirements; one with no sentence shows none.
    stored = strip_judged(record["verdict"]) if isinstance(record.get("verdict"), str) else ""
    if isinstance(record.get("words_fault"), str):
        why = stored
    else:
        why = record["why"] if isinstance(record.get("why"), str) else stored
    return {
        "id": row_id or _base_id(record),
        "rule_id": record["rule_id"], "rule_name": record["rule_name"], "outcome": record["outcome"],
        "kind": kind, "text": outcome_text(record),
        "when": record["last_when"], "first_when": record["first_when"], "count": record["count"],
        "trigger": record["trigger"], "conditions": record["conditions"], "steps": record["steps"],
        "detail": record["detail"], "version": record.get("spec_version") or 0,  # 0: the version is not recorded
        "verdict": verdict, "why": why,
        "requirements": record["requirements"] if isinstance(record.get("requirements"), list)
        and not isinstance(record.get("words_fault"), str) else [],
        "started_by": record["started_by"] if isinstance(record.get("started_by"), str) else "",
        "checks": checks_of(record, verdict),
        "close_together": not record.get("loose"),  # True: every run in a counted row came within MERGE_WITHIN of the last
    }


# -- rules ---------------------------------------------------------------------------------------------------------


def _status(switch: str, problem: str) -> str:
    if problem or switch == "problem":
        return "problem"
    if switch in ("on", "on_no_device"):
        return "on"
    if switch == "waiting":
        return "waiting"
    return "off"


DESCRIPTION_NOTE = "This rule could not be described in plain English; its spec file is shown below."


def _description(spec: Optional[dict], action_names=None) -> tuple:
    """(the description in parts, a note that is empty unless a spec was there and could not be described)."""
    empty = {"when": [], "only_if": [], "steps": []}
    if not spec:
        return empty, ""
    try:
        return {
            "when": [_clip(describe_when(i)) for i in spec["when"]][:MAX_DESCRIPTION_ITEMS],
            "only_if": [_clip(line) for line in only_if_lines(spec)][:MAX_DESCRIPTION_ITEMS],
            "steps": [_clip(describe_step(s, brief=True, names=action_names)[1]) for s in spec["then"]][:MAX_DESCRIPTION_ITEMS],
        }, ""
    except Exception:  # a spec the describer cannot read: say so, the rest of the rule is still shown
        return empty, DESCRIPTION_NOTE


SPEC_HIDDEN_NOTE = ("The values of plugin action settings are hidden here. The full file is available through the "
                    "`get` action.")


def _spec_text(text: str) -> tuple:
    """(the spec file as pretty-printed text, a note). A file that is not JSON is not shown at all, since it might hold
    settings this page hides."""
    if not text:
        return "", ""
    try:
        spec = json.loads(text)
    except ValueError:
        return "", "The spec file could not be read as JSON, so it is not shown here."
    if isinstance(spec, dict):
        spec, hidden = redact_spec(spec)
    else:
        hidden = False
    text = json.dumps(spec, indent=2, ensure_ascii=False)
    if len(text) > MAX_SPEC_CHARS:
        text = text[:MAX_SPEC_CHARS] + "\n… (cut: the file is longer)"
    return text, SPEC_HIDDEN_NOTE if hidden else ""


def _parse(text: str) -> Optional[dict]:
    try:
        data = json.loads(text) if text else None
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def facts_from_records(records: list) -> dict:
    """Per-rule facts worked out from a list of records (used when the caller keeps none of its own)."""
    facts: dict = {}
    for record in records:
        if record["outcome"] == "missed":  # not a firing: neither a run nor a check
            continue
        f = facts.setdefault(record["rule_id"], {"acted": None, "checked": None, "failed": None, "since": ""})
        mark = {"when": record["last_when"], "outcome": record["outcome"]}
        if record.get("spec_version") is not None:
            mark["spec_version"] = record["spec_version"]
        if record["outcome"] in ACTED_OUTCOMES:
            f["acted"] = mark
        if record["outcome"] == "conditions_false":
            f["checked"] = {"when": record["last_when"]}
        if record["outcome"] in FAILED_OUTCOMES:
            f["failed"] = mark
    return facts


MAX_LEAD = 1000  # characters of the generated lead sentence
MAX_AUTHOR_NOTE = 2000  # characters of the author's note (the spec's own `description`)


def _lead(spec: Optional[dict], rule_id: str = "", report=None, action_names=None) -> tuple:
    """(the lead sentence, the trigger summary): both from the spec's starts, conditions and steps only, never its
    `description`. Empty when there is no spec or it cannot be described (the description's note says so then)."""
    if not spec:
        return "", ""
    try:
        text = lead(spec, action_names)
    except Exception as exc:  # a spec the describer cannot read: no lead, `_description` says so, and it is logged
        text = ""
        if report:
            report(("lead", rule_id), f"rule {rule_id!r} has no lead sentence on the dashboard: its spec could not be "
                                      f"described ({type(exc).__name__}: {exc})")
    try:
        trigger = " or ".join(describe_when(i) for i in spec["when"])
    except Exception as exc:
        trigger = ""
        if report:
            report(("trigger", rule_id), f"rule {rule_id!r} has no line on the dashboard saying what starts it: its "
                                         f"spec could not be described ({type(exc).__name__}: {exc})")
    return _clip(text, MAX_LEAD), _clip(trigger)


def _author_note(spec: Optional[dict]) -> str:
    note = spec.get("description") if spec else ""
    return _clip(note, MAX_AUTHOR_NOTE) if isinstance(note, str) else ""


def _versions_for(rule_id: str, entry, status: str, facts: dict, versions) -> dict:
    """The version fields of a rule: its history, the number of the version that is loaded, and, for a rule that is
    waiting, what changed."""
    text = entry.spec_text if entry is not None and entry.spec_text else ""
    if versions is None:
        history, number, note = NO_STORE, 0, "The kept versions are not available."
        pending = pending_unavailable("the kept versions are not available") if status == "waiting" else None
        return {"history": history, "current_version": number, "current_version_note": note,
                "pending_change": pending}
    number, note = versions.current_number(rule_id, text) if text else (0, "No spec is loaded.")
    pending = None
    if status == "waiting":
        if text:
            acted = (facts.get(rule_id) or {}).get("acted") or {}
            pending = versions.pending(rule_id, text, acted.get("spec_version"))
        else:
            pending = pending_unavailable("its spec is not loaded")
    return {"history": versions.history(rule_id), "current_version": number, "current_version_note": note,
            "pending_change": pending}


def _rule(rule_id: str, entry, device: dict, name: str, failed: dict, records: list, facts: dict, began: str,
          versions=None, report=None, row_ids: Optional[dict] = None, action_names=None) -> dict:
    spec = _parse(entry.spec_text) if entry is not None else None
    problem = device.get("problem") or (entry.error if entry is not None else "")
    switch = device.get("switch") or (entry.switch if entry is not None else "none")
    status = _status(switch, problem)
    summary = device.get("summary") or (entry.summary_line if entry is not None else "")
    if spec and (action_names is not None or not summary):
        # With a lookup the page makes its own line from the spec, so it agrees with the lead and the steps;
        # without one (or if the spec cannot be described) the stored line stays.
        try:
            summary = summarise(spec, action_names)
        except Exception:
            summary = summary if action_names is not None else ""
    mine = [r for r in records if r["rule_id"] == rule_id]
    f = facts.get(rule_id) or {}
    acted, checked, failure = f.get("acted"), f.get("checked"), f.get("failed")
    row_ids = row_ids if row_ids is not None else unique_ids(records)
    broken = next((r for r in mine if isinstance(r.get("words_fault"), str)), None)
    if broken is not None and report:
        report(("words", rule_id), f"the plain words for runs of rule {rule_id!r} could not be made "
                                   f"({broken['words_fault']}); its cards show the older sentence instead")
    position = {id(r): i for i, r in enumerate(mine)}
    listed = [r for kind in ("acted", "nothing", "other") for r in [x for x in mine if kind_of(x) == kind][-MAX_RULE_RUNS:]]
    listed.sort(key=lambda r: position[id(r)])  # both kinds mixed by time, as they were recorded
    runs = [make_row(r, row_ids.get(id(r))) for r in reversed(listed)]
    kept = sum(r["count"] for r in mine if r["outcome"] != "missed")  # a missed report is not a firing
    dropped = f.get("dropped", 0)  # runs the history recorded as removed to stay within its limits
    total = kept + dropped
    note = ""
    if entry is None or entry.error:
        note = failed.get(rule_id, "") or "Its spec file is not loaded, so there is nothing to show here."
    spec_text, spec_note = _spec_text(entry.spec_text if entry is not None else "")
    description, description_note = _description(spec, action_names)
    lead_text, trigger = _lead(spec, rule_id, report, action_names)
    if spec and not lead_text and not description_note:
        description_note = DESCRIPTION_NOTE
    return {
        "id": rule_id, "name": _clip(name or rule_id), "status": status, "summary": _clip(summary, 400),
        "device_id": _device_id(device), "lead": lead_text, "trigger_summary": trigger,
        "author_note": _author_note(spec), "others": [], "others_note": "",
        **_versions_for(rule_id, entry, status, facts, versions),
        "description": description, "description_note": description_note, "problem": _clip(problem, 400),
        "last_run": ({"when": acted["when"], "result": "ok" if acted["outcome"] == "ran" else "failed"}
                     if acted else None),
        "last_check": {"when": checked["when"]} if checked else None,
        "last_failure": {"when": failure["when"], "outcome": failure["outcome"]} if failure else None,
        "tracked_since": f.get("since") or (entry.loaded_at if entry is not None else "") or began,
        "runs": runs, "runs_total": total, "runs_kept": kept,
        "runs_note": f"{dropped} earlier {'run is' if dropped == 1 else 'runs are'} no longer kept." if dropped else "",
        "runs_dropped_until": (f.get("dropped_until") or "") if dropped else "",
        "spec": spec_text, "spec_note": " ".join(n for n in (spec_note, _clip(note, 400)) if n),
    }


def _device_id(device: dict) -> int:
    value = device.get("deviceId")
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _rule_order(rule: dict) -> tuple:
    if rule["status"] in NOT_RUNNING_ORDER:
        return (NOT_RUNNING_ORDER[rule["status"]], 0.0, rule["name"].lower())
    when = _timestamp(rule["last_run"]["when"]) if rule["last_run"] else 0.0
    return (4, -when, rule["name"].lower())


def _plural(count: int, singular: str, plural: str) -> str:
    return f"{count} {singular if count == 1 else plural}"


def _counts(rules: list) -> dict:
    counts = {s: sum(1 for r in rules if r["status"] == s) for s in STATUSES}
    counts["total"] = len(rules)
    return counts


def _headline(counts: dict) -> str:
    if not counts["total"]:
        return "No rules yet"
    parts = [_plural(counts["total"], "rule", "rules"), f"{counts['on']} on"]
    for number, word in ((counts["off"], "off"), (counts["waiting"], "waiting"), (counts["problem"], "problem")):
        if number:
            parts.append(f"{number} {word}")
    return " · ".join(parts)


def _attention(rules: list, plugin_problems: list) -> list:
    rows = []
    for status, text in (("waiting", ("waiting to be switched on", "waiting to be switched on")),
                         ("problem", ("problem", "problems"))):
        mine = [r for r in rules if r["status"] == status]
        if mine:
            rows.append({"kind": status, "count": len(mine), "rule_id": mine[0]["id"],
                         "text": _plural(len(mine), *text)})
    if plugin_problems:
        rows.append({"kind": "plugin", "count": len(plugin_problems), "rule_id": "",
                     "text": _plural(len(plugin_problems), "plugin problem", "plugin problems")})
    return rows


def build_dashboard(*, snapshot, view: dict, names: dict, records: list, now: datetime, running: bool,
                    plugin_version: str, history_lost: Optional[dict] = None, plugin_problems: list = (),
                    facts: Optional[dict] = None, history_began: str = "",
                    versions: Optional[DashboardVersions] = None, report=None, action_names=None) -> dict:
    """The whole data file as a dict. `snapshot` is an `agent_snapshot.Snapshot`; `view` is the device manager's
    view (automation id -> switch, summary, problem); `names` gives the name of a rule that has no loaded file;
    `records` are the run records, oldest first; `plugin_problems` are `Problems.current()` entries. `facts` are the
    per-rule facts the history keeps outside its cap (`facts_from_records` when not given); `now` has a UTC offset. `versions` reads the kept versions of the rules (None:
    they are not available, and the data says so). `report(key, message)` is told once about a spec that could
    not be described, so it is logged rather than swallowed. `action_names` is the optional lookup of
    `describe.describe_step` (a plugin action's display names)."""
    facts = facts_from_records(records) if facts is None else facts
    entries = {e.id: e for e in snapshot.entries}
    failed = {f.file[:-5] if f.file.endswith(".json") else f.file: (f.problems[0][2] if f.problems else "")
              for f in snapshot.failed_files}
    problems = [{"key": p["key"], "message": _clip(p["message"], 400), "since": p["since"]}
                for p in list(plugin_problems)[:MAX_PROBLEMS]]
    row_ids = unique_ids(records)
    rules = [_rule(rid, entries.get(rid), view.get(rid, {}),
                   entries[rid].name if rid in entries else names.get(rid, ""), failed, records, facts, history_began,
                   versions, report, row_ids, action_names)
             for rid in set(entries) | set(view)]
    specs = {r["id"]: (_parse(entries[r["id"]].spec_text) if r["id"] in entries else None) for r in rules}
    info = {r["id"]: {"name": r["name"], "status": r["status"], "summary": r["summary"]} for r in rules}
    for rule in rules:
        rule["others"], rule["others_note"] = other_rules(rule["id"], specs, info)
    rules.sort(key=_rule_order)
    counts = _counts(rules)
    rows = [make_row(r, row_ids[id(r)]) for r in reversed(records[-MAX_RECENT:])]
    return {
        "version": DASHBOARD_VERSION, "written_at": aware(now), "running": bool(running),
        "plugin_version": plugin_version, "starting": not snapshot.first_scan_done,
        "headline": _headline(counts), "counts": counts, "attention": _attention(rules, problems),
        "history_lost": history_lost, "plugin_problems": problems,
        "recent": rows, "rules": rules,
    }


def skeleton(document: dict) -> dict:
    """The document without what only moves when an existing row repeats: `written_at`, the counts, latest times and
    detail of rows (a row is its id), and each rule's last-run facts. A change in this is a change the page should see
    soon; a change only in what was left out can wait for the next heartbeat."""
    out = {k: v for k, v in document.items() if k != "written_at"}
    out["recent"] = [row["id"] for row in document["recent"]]
    drop = ("last_run", "last_check", "last_failure", "runs", "runs_total", "runs_kept")
    out["rules"] = [dict({k: v for k, v in rule.items() if k not in drop}, runs=[row["id"] for row in rule["runs"]])
                    for rule in document["rules"]]
    return out
