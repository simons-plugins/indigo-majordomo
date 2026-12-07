"""The data behind the dashboard page: ordering, collapsing, counting and wording (pure Python, no `indigo`).

`build_dashboard` turns what the plugin already knows (the agent snapshot, the automation devices' view, the recent
run records) into one plain dict, `majordomo-dashboard.json`, that the page only renders. All the logic is here so it
is tested; the page formats times in the browser's own zone and nothing else. The format is in docs/dashboard.md.

A *record* is what is kept of a finished run (see `run_history.py`): a few facts in plain data, oldest first.
Consecutive records of the same rule with the same outcome are one record with a `count`. A *row* is a record as the
page shows it, with its wording added.

Every text that came from a rule or a log (names, summaries, reasons) is passed through unchanged as a JSON string;
the page puts it on screen as text, never as markup.
"""

import json
from datetime import datetime
from typing import Optional

from automation_devices import RUN_OUTCOMES
from describe import describe_condition, describe_step, describe_when, summarise

DASHBOARD_VERSION = 1

# Caps, so the file stays small however busy the house is.
MAX_RECENT = 100  # rows in "recent", after collapsing
MAX_RULE_RUNS = 5  # runs listed under one rule
MAX_CONDITION_NODES = 20  # conditions listed in one run's detail
MAX_STEPS = 20  # steps listed in one run's detail
MAX_TEXT = 200  # characters of any one text that came from outside (a reason, an error, a step's wording)
MAX_SPEC_CHARS = 20000  # characters of a rule's spec file shown
MAX_DESCRIPTION_ITEMS = 30  # lines in each part of a rule's description
MAX_PROBLEMS = 20  # plugin problems listed

STATUSES = ("on", "off", "waiting", "problem", "disabled")
NOT_RUNNING_ORDER = {"problem": 0, "waiting": 1, "off": 2, "disabled": 3}
VERDICTS = ("true", "false", "unknown")

KIND_OF = {"ran": "ran", "conditions_false": "nothing", "failed": "failed", "engine_error": "failed",
           "tripped": "failed"}  # every other outcome is "attention"
OUTCOME_WORDS = {
    "conditions_unknown": "checked, could not decide", "skipped_busy": "skipped, still busy with the last run",
    "abandoned": "stopped part-way", "trigger_unknown": "could not tell whether to start",
    "missed": "missed (the plugin was not running then)", "engine_error": "stopped by an internal error",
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


def _trigger_text(fired_by: dict, spec: Optional[dict]) -> str:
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
    text = base[:1].upper() + base[1:]
    if "new" in fired_by:
        text += f" (now {_shown(fired_by['new'])})"
    return _clip(text)


def flatten_conditions(tree) -> list:
    """The engine's condition tree as a flat list of {depth, text, verdict, reason}. A verdict is true, false or
    unknown, as the trace says (never turned into false); a node with none is unknown. Cut at MAX_CONDITION_NODES."""
    out: list = []
    cut = [0]

    def walk(node, depth):
        if not isinstance(node, dict):
            return
        if len(out) >= MAX_CONDITION_NODES:
            cut[0] += 1
            return
        kind = node.get("kind", "?")
        text = node.get("detail") or {"all": "all of these", "any": "any of these", "not": "not this"}.get(kind, kind)
        verdict = node.get("verdict")
        out.append({"depth": depth, "text": _clip(text), "verdict": verdict if verdict in VERDICTS else "unknown",
                    "reason": _clip(node.get("reason") or "")})
        for child in node.get("children") or []:
            walk(child, depth + 1)

    walk(tree, 0)
    if cut[0]:
        out.append({"depth": 0, "text": f"{cut[0]} more not shown", "verdict": "", "reason": ""})
    return out


def compact_steps(steps) -> list:
    out = []
    for position, rec in enumerate(list(steps or [])[:MAX_STEPS]):
        try:
            text = describe_step(rec["step"], brief=True)[1]
        except Exception:  # a step this version cannot describe is still listed
            text = "a step"
        status = {"ok": "ok", "failed": "failed"}.get(rec.get("status"), "not_run")
        out.append({"index": rec.get("index", position), "text": _clip(text), "status": status,
                    "error": _clip(rec.get("error") or "")})
    return out


def compact_trace(trace: dict, name: str, spec: Optional[dict] = None) -> dict:
    """A record of one finished run, from `Trace.to_dict()`. `spec` (the parsed rule) is only used to word what set
    it off."""
    when = aware(datetime.fromisoformat(trace["when"]))
    return {
        "rule_id": str(trace["automation_id"]), "rule_name": _clip(name or trace["automation_id"]),
        "outcome": str(trace["outcome"]), "count": 1, "first_when": when, "last_when": when,
        "detail": _clip(trace.get("detail") or ""), "trigger": _trigger_text(trace.get("fired_by") or {}, spec),
        "conditions": flatten_conditions(trace.get("conditions")), "steps": compact_steps(trace.get("steps")),
        "step_count": len(trace.get("steps") or []),
    }


def same_group(older: dict, newer: dict) -> bool:
    return older["rule_id"] == newer["rule_id"] and older["outcome"] == newer["outcome"]


def merge_pair(older: dict, newer: dict) -> dict:
    """One record for two of the same rule and outcome: the count adds up, the detail is the newer one's."""
    return dict(newer, count=older["count"] + newer["count"], first_when=older["first_when"])


def merge_adjacent(records: list) -> list:
    """Consecutive records of the same rule and outcome as one (oldest first, in and out). A record of another rule
    or another outcome between them keeps them apart."""
    out: list = []
    for record in records:
        if out and same_group(out[-1], record):
            out[-1] = merge_pair(out[-1], record)
        else:
            out.append(dict(record))
    return out


# -- wording a record as a row -------------------------------------------------------------------------------------


def outcome_text(record: dict) -> str:
    outcome, count = record["outcome"], record["count"]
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


def make_row(record: dict) -> dict:
    return {
        "id": f"{record['rule_id']}|{record['first_when']}|{record['outcome']}",
        "rule_id": record["rule_id"], "rule_name": record["rule_name"], "outcome": record["outcome"],
        "kind": KIND_OF.get(record["outcome"], "attention"), "text": outcome_text(record),
        "when": record["last_when"], "first_when": record["first_when"], "count": record["count"],
        "trigger": record["trigger"], "conditions": record["conditions"], "steps": record["steps"],
        "detail": record["detail"],
    }


# -- rules ---------------------------------------------------------------------------------------------------------


def _status(switch: str, problem: str, spec_enabled: bool) -> str:
    if problem or switch == "problem":
        return "problem"
    if switch in ("on", "on_no_device"):
        return "on" if spec_enabled else "disabled"
    if switch == "waiting":
        return "waiting"
    return "off"


def _description(spec: Optional[dict]) -> dict:
    empty = {"when": [], "only_if": [], "steps": []}
    if not spec:
        return empty
    try:
        return {
            "when": [_clip(describe_when(i)) for i in spec["when"]][:MAX_DESCRIPTION_ITEMS],
            "only_if": [_clip(describe_condition(i)) for i in spec.get("if", [])][:MAX_DESCRIPTION_ITEMS],
            "steps": [_clip(describe_step(s, brief=True)[1]) for s in spec["then"]][:MAX_DESCRIPTION_ITEMS],
        }
    except Exception:  # a spec the describer cannot read: the page says there is no description, nothing else changes
        return empty


def _spec_text(text: str) -> str:
    if not text:
        return ""
    try:
        text = json.dumps(json.loads(text), indent=2, ensure_ascii=False)
    except ValueError:
        pass
    return text if len(text) <= MAX_SPEC_CHARS else text[:MAX_SPEC_CHARS] + "\n… (cut: the file is longer)"


def _parse(text: str) -> Optional[dict]:
    try:
        data = json.loads(text) if text else None
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _rule(rule_id: str, entry, device: dict, name: str, failed: dict, records: list) -> dict:
    spec = _parse(entry.spec_text) if entry is not None else None
    problem = device.get("problem") or (entry.error if entry is not None else "")
    switch = device.get("switch") or (entry.switch if entry is not None else "none")
    status = _status(switch, problem, entry.enabled if entry is not None else True)
    summary = device.get("summary") or (entry.summary_line if entry is not None else "")
    if not summary and spec:
        try:
            summary = summarise(spec)
        except Exception:
            summary = ""
    mine = [r for r in records if r["rule_id"] == rule_id]
    ran = [r for r in mine if r["outcome"] in RUN_OUTCOMES]
    last = ran[-1] if ran else None
    runs = [make_row(r) for r in reversed(merge_adjacent(mine))][:MAX_RULE_RUNS]
    note = ""
    if entry is None or entry.error:
        note = failed.get(rule_id, "") or "Its spec file is not loaded, so there is nothing to show here."
    return {
        "id": rule_id, "name": _clip(name or rule_id), "status": status, "summary": _clip(summary, 400),
        "description": _description(spec), "problem": _clip(problem, 400),
        "last_run": ({"when": last["last_when"], "result": "ok" if last["outcome"] == "ran" else "failed"}
                     if last else None),
        "runs": runs, "spec": _spec_text(entry.spec_text if entry is not None else ""), "spec_note": _clip(note, 400),
    }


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
    not_running = counts["off"] + counts["disabled"]
    for number, word in ((not_running, "off"), (counts["waiting"], "waiting"), (counts["problem"], "problem")):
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
                    plugin_version: str, history_lost: Optional[dict] = None, plugin_problems: list = ()) -> dict:
    """The whole data file as a dict. `snapshot` is an `agent_snapshot.Snapshot`; `view` is the device manager's
    view (automation id -> switch, summary, problem); `names` gives the name of a rule that has no loaded file;
    `records` are the run records, oldest first; `plugin_problems` are `Problems.current()` entries."""
    entries = {e.id: e for e in snapshot.entries}
    failed = {f.file[:-5] if f.file.endswith(".json") else f.file: (f.problems[0][2] if f.problems else "")
              for f in snapshot.failed_files}
    problems = [{"key": p["key"], "message": _clip(p["message"], 400), "since": p["since"]}
                for p in list(plugin_problems)[:MAX_PROBLEMS]]
    rules = [_rule(rid, entries.get(rid), view.get(rid, {}),
                   entries[rid].name if rid in entries else names.get(rid, ""), failed, records)
             for rid in set(entries) | set(view)]
    rules.sort(key=_rule_order)
    counts = _counts(rules)
    rows = [make_row(r) for r in reversed(merge_adjacent(records))]
    return {
        "version": DASHBOARD_VERSION, "written_at": aware(now), "running": bool(running),
        "plugin_version": plugin_version, "starting": not snapshot.first_scan_done,
        "headline": _headline(counts), "counts": counts, "attention": _attention(rules, problems),
        "history_lost": history_lost, "plugin_problems": problems,
        "recent": rows[:MAX_RECENT], "rules": rules,
    }
