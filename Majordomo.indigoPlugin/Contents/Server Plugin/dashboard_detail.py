"""What the dashboard says about one rule beyond its wording: the other rules that use its devices, its kept versions
with a diff for each, and what changed in a rule that is waiting to be switched on (pure Python, no `indigo`).

Everything here is built from text the plugin already has. Failing honestly: a listing of kept versions that cannot
be read is an `error` in the data, never an empty history; a version that is not JSON is listed without a diff and says
why; a cap on versions or diff lines is said in the data. A diff is made from the spec as the page shows it, with the
values of plugin action settings hidden (`redact_spec`), because a webhook address or token would otherwise appear in a
changed line.
"""

import difflib
import json
from typing import Callable, Optional

from describe import device_refs
from spec_versions import VersionError

MAX_VERSIONS = 8  # kept versions published per rule (the plugin keeps 20)
MAX_DIFF_LINES = 120  # lines of one diff published
MAX_DIFF_TEXT = 200  # characters of one diff line, one reason
HIDDEN = "…"
OTHERS_NOTE = ("Matches devices named directly in rules. It does not see variables, action groups or devices inside "
               "another plugin's action settings.")
# What reading a listing can raise: a version problem, a bad id, an unreadable folder. Named, never swallowed.
LIST_ERRORS = (VersionError, OSError, ValueError)


def _clip(text, limit: Optional[int] = None) -> str:
    limit = MAX_DIFF_TEXT if limit is None else limit
    text = text if isinstance(text, str) else str(text)
    return text if len(text) <= limit else text[:limit - 1] + "…"


class Reporter:
    """Says each thing once: `report(key, message)` calls `say(message)` the first time it sees `key`. For failures the
    dashboard works around (a spec it cannot describe, a listing it cannot read) so they are not silent, and not a log
    line on every pass."""

    def __init__(self, say: Callable):
        self._say = say
        self._seen: set = set()

    def __call__(self, key, message: str) -> None:
        if key not in self._seen:
            self._seen.add(key)
            self._say(message)


# -- hiding plugin action settings ---------------------------------------------------------------------------------


def _hide(value):
    """The same shape with every value replaced (the keys stay, so the settings can still be seen by name)."""
    if isinstance(value, dict):
        return {k: _hide(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_hide(v) for v in value]
    return HIDDEN


def redact_spec(spec: dict) -> tuple:
    """(a copy of the spec with the values of every plugin action's settings hidden, whether any were)."""
    out = json.loads(json.dumps(spec))
    hidden = False
    for step in out.get("then", []) if isinstance(out.get("then"), list) else []:
        action = step.get("plugin_action") if isinstance(step, dict) else None
        if isinstance(action, dict) and action.get("props"):
            action["props"] = _hide(action["props"])
            hidden = True
    return out, hidden


# -- diffs -----------------------------------------------------------------------------------------------------------


def pretty_lines(text: str) -> Optional[list]:
    """The spec text as the lines the page shows it (pretty-printed, settings hidden), or None when it is not JSON."""
    try:
        spec = json.loads(text)
    except ValueError:
        return None
    if isinstance(spec, dict):
        spec, _hidden = redact_spec(spec)
    return json.dumps(spec, indent=2, ensure_ascii=False).splitlines()


def diff_lines(old: Optional[list], new: list) -> tuple:
    """(lines, how many were left out). Each line starts with `+`, `-` or a space, or is a `@@` hunk marker. With no
    `old` every line is an addition (a new rule). Capped at MAX_DIFF_LINES, each line at MAX_DIFF_TEXT."""
    if old is None:
        lines = ["+" + line for line in new]
    else:
        lines = list(difflib.unified_diff(old, new, n=3, lineterm=""))[2:]  # the two header lines are not content
    kept = [_clip(line) for line in lines[:MAX_DIFF_LINES]]
    return kept, max(0, len(lines) - len(kept))


def _hidden_steps(old_text: str, new_text: str) -> list:
    """The 1-based numbers of the steps whose plugin action settings differ between two texts, compared on the real
    values (the diff shows them hidden, so it cannot say). Empty when either text is not a spec, or none differ."""
    try:
        old, new = json.loads(old_text), json.loads(new_text)
        old_steps, new_steps = old.get("then"), new.get("then")
    except (ValueError, AttributeError):
        return []
    if not isinstance(old_steps, list) or not isinstance(new_steps, list):
        return []

    def props(step):
        action = step.get("plugin_action") if isinstance(step, dict) else None
        return action.get("props") if isinstance(action, dict) else None

    return [i + 1 for i in range(min(len(old_steps), len(new_steps))) if props(old_steps[i]) != props(new_steps[i])]


def _hidden_note(steps: list) -> str:
    where = "" if not steps else f" (step {steps[0]})" if len(steps) == 1 else \
        f" (steps {', '.join(str(n) for n in steps[:-1])} and {steps[-1]})"
    return (f"A plugin action's settings changed{where}. Their values are hidden here, as they are in the rule "
            "shown; read them with the `get` agent action.")


def _same_rule(old_text: str, new_text: str) -> bool:
    try:
        return json.loads(old_text) == json.loads(new_text)
    except ValueError:
        return False


def _diff_block(old_text: Optional[str], new_text: str, against: int) -> dict:
    """The diff fields of one version: `old_text` is None for the first version (a whole rule as new)."""
    new = pretty_lines(new_text)
    old = pretty_lines(old_text) if old_text is not None else None
    if new is None:
        return {"diff": [], "diff_capped": 0, "diff_note": "This version's text is not JSON, so no changes are shown."}
    if old_text is not None and old is None:
        return {"diff": [], "diff_capped": 0,
                "diff_note": f"Version {against} is not JSON, so no changes are shown against it."}
    lines, capped = diff_lines(old, new)
    notes = [f"{capped} more line{'s' if capped != 1 else ''} not shown."] if capped else []
    if old_text is not None:
        hidden = _hidden_steps(old_text, new_text)
        if hidden:  # the diff cannot show it, and it is a change to what the rule does
            notes.append(_hidden_note(hidden))
        elif not lines and _same_rule(old_text, new_text):
            notes.append("No change to the rule itself (only its layout in the file).")
        elif not lines:
            notes.append("The texts differ, but no changed line can be shown here.")
    return {"diff": lines, "diff_capped": capped, "diff_note": " ".join(notes)}


# -- kept versions ---------------------------------------------------------------------------------------------------


def history_block(listing) -> dict:
    """The version history of one rule from a `spec_versions.Listing`."""
    kept = list(listing.versions)  # newest first
    out = []
    for position, version in enumerate(kept[:MAX_VERSIONS]):
        older = kept[position + 1] if position + 1 < len(kept) else None
        block = {"number": version.number, "saved_at": version.saved_at, "source": _clip(version.source, 40),
                 "reason": _clip(version.reason), "against": older.number if older else 0}
        block.update(_diff_block(older.text if older else None, version.text, block["against"]))
        out.append(block)
    notes = []
    if len(kept) > MAX_VERSIONS:
        notes.append(f"Showing the newest {MAX_VERSIONS} of {len(kept)} kept versions.")
    bad = len(listing.unreadable)
    if bad:
        notes.append(f"{bad} version file{'s' if bad != 1 else ''} could not be read, so "
                     f"{'it is' if bad == 1 else 'they are'} not listed.")
    if not kept and not bad:
        notes.append("No version of this rule is kept yet.")
    return {"versions": out, "kept": len(kept), "note": " ".join(notes), "error": ""}


def history_error(why: str) -> dict:
    return {"versions": [], "kept": 0, "note": "", "error": why}


def _current(listing, text: str):
    return next((v for v in listing.versions if v.text == text), None)


def pending_block(listing, current_text: str, acted_version: Optional[int]) -> dict:
    """What changed in a waiting rule: the diff from the version it last ran as (when the history knows it), else from
    the previous version, else the whole rule as new. `listing` is a `spec_versions.Listing`."""
    current = _current(listing, current_text)
    if current is None:
        return pending_unavailable("the loaded text is not among the kept versions (it may not be saved yet)")
    older = [v for v in listing.versions if v.number < current.number]  # newest first
    if acted_version == current.number:
        return {"kind": "unchanged", "from": current.number, "to": current.number, "diff": [], "diff_capped": 0,
                "note": f"Same text as version {current.number}, which last ran. It is waiting because its file was "
                        "unloaded or failing, not because it changed."}
    base = next((v for v in listing.versions if v.number == acted_version), None)
    if base is not None:
        kind, note = "last_ran", f"Compared with version {base.number}, the last version recorded as running."
    elif older:
        base = older[0]
        kind = "previous"
        if acted_version:
            note = (f"Version {acted_version}, the last that ran, is not kept or cannot be read, so this is compared "
                    f"with the previous version ({base.number}).")
        else:
            note = (f"Compared with the previous version ({base.number}). The plugin does not record which version "
                    "was last switched on.")
    else:
        kind, note = "new", "This is a new rule, so everything in it is new."
    block = _diff_block(base.text if base else None, current.text, base.number if base else 0)
    return {"kind": kind, "from": base.number if base else 0, "to": current.number, "diff": block["diff"],
            "diff_capped": block["diff_capped"], "note": " ".join(n for n in (note, block["diff_note"]) if n)}


def pending_unavailable(why: str) -> dict:
    return {"kind": "unavailable", "from": 0, "to": 0, "diff": [], "diff_capped": 0,
            "note": f"What changed cannot be shown: {why}."}


class DashboardVersions:
    """The kept versions as the dashboard reads them, cached so a build every couple of seconds does not read the disk
    each time. `lister(rule_id)` returns a `spec_versions.Listing` (or raises); the plugin's loop calls `invalidate`
    whenever it saves a version, which is the only time they change. A failed listing is never cached."""

    def __init__(self, lister: Callable, report: Optional[Callable] = None):
        self._lister = lister
        self._report = report
        self._cache: dict = {}  # rule id -> {"listing": Listing, "history": dict or None}

    def invalidate(self, rule_id: Optional[str] = None) -> None:
        if rule_id is None:
            self._cache.clear()
        else:
            self._cache.pop(rule_id, None)

    def _entry(self, rule_id: str) -> dict:
        entry = self._cache.get(rule_id)
        if entry is None:
            entry = self._cache[rule_id] = {"listing": self._lister(rule_id), "history": None}
        return entry

    def listing(self, rule_id: str):
        return self._entry(rule_id)["listing"]

    def number_for(self, rule_id: str, text: str) -> Optional[int]:
        """The kept version with exactly this text, or None (not kept yet, or the listing failed: not guessed)."""
        try:
            found = _current(self.listing(rule_id), text)
        except LIST_ERRORS as exc:
            self._say(rule_id, exc)
            return None
        return found.number if found else None

    def _say(self, rule_id: str, exc: Exception) -> None:
        if self._report is not None:
            self._report(("versions", rule_id, str(exc)), f"the kept versions of {rule_id!r} could not be read, so "
                         f"the dashboard cannot say which version it is ({exc})")

    def history(self, rule_id: str) -> dict:
        try:
            entry = self._entry(rule_id)
        except LIST_ERRORS as exc:
            return history_error(f"The kept versions could not be read: {exc}")
        if entry["history"] is None:
            entry["history"] = history_block(entry["listing"])
        return entry["history"]

    def current_number(self, rule_id: str, text: str) -> tuple:
        """(the number of the kept version with the loaded text, or 0, and a note that is empty unless 0)."""
        try:
            found = _current(self.listing(rule_id), text)
        except LIST_ERRORS as exc:
            return 0, f"The kept versions could not be read, so the version number is not known ({exc})."
        if found is None:
            return 0, "The loaded text is not among the kept versions (it may not be saved yet)."
        return found.number, ""

    def pending(self, rule_id: str, current_text: str, acted_version: Optional[int]) -> dict:
        try:
            listing = self.listing(rule_id)
        except LIST_ERRORS as exc:
            return pending_unavailable(f"the kept versions could not be read ({exc})")
        return pending_block(listing, current_text, acted_version)


NO_STORE = history_error("The kept versions are not available: the plugin did not set them up.")


# -- other rules that use the same devices -----------------------------------------------------------------------------


def other_rules(auto_id: str, specs: dict, info: dict) -> tuple:
    """([other rules naming any of this rule's devices], the note). `specs` is {rule id: parsed spec or None}; `info`
    is {rule id: {"name", "status", "summary"}}. A rule whose spec is not loaded is not compared, and the note says so."""
    mine = specs.get(auto_id)
    if mine is None:
        return [], OTHERS_NOTE + " This rule's spec is not loaded, so its devices are not known."
    my_devices = device_refs(mine)
    found, unknown = [], 0
    for other_id, spec in specs.items():
        if other_id == auto_id:
            continue
        if spec is None:
            unknown += 1
            continue
        shared = sorted((name for dev_id, name in device_refs(spec).items() if dev_id in my_devices), key=str.lower)
        if shared:
            found.append({"id": other_id, "name": info[other_id]["name"], "status": info[other_id]["status"],
                          "devices": shared, "summary": info[other_id]["summary"]})
    found.sort(key=lambda o: (o["name"].lower(), o["id"]))
    note = OTHERS_NOTE
    if unknown:
        note += (f" {unknown} other rule{'s are' if unknown != 1 else ' is'} not loaded or could not be read, so "
                 f"{'they are' if unknown != 1 else 'it is'} not compared.")
    return found, note
