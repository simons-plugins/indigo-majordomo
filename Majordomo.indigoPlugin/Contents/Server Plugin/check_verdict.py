"""One plain sentence about what the checks of a run said (pure Python, no `indigo`).

A run's `if` items are kept by the engine as a tree of nodes (see `engine_conditions.py`). A device-state or variable
check also keeps the value it read (`observed`), what it was about (`subject`) and what it compared it with (`op`,
`target`). From that tree this makes one sentence:

- `Stopped at: <subject> was 'Run'` for a run whose checks were not met,
- `Passed: <subject> was 'Ready', not 'Run' or 'Pause'` for a run that went ahead,
- `Could not decide: <subject>: <why>` when a value could not be read or compared.

A value is only ever named when the trace holds it: a check whose value was not read (a missing device, a trace from
before the value was kept) is worded without one, never with a guess. A tree this module cannot put in words cleanly
gets a short honest form (`Passed: all checks`, `Stopped at: <the first false check>`), never a wrong sentence. Nothing
here raises.
"""

from typing import Optional

from engine_trace import safe_repr

MAX_VERDICT = 400  # characters of the whole sentence
MAX_READING = 80  # characters of one value read
MAX_CLAUSES = 6  # clauses in one sentence; more are counted ("and 2 more")
NOT_RECORDED = "the check that stopped it was not recorded"
VALUE_UNRECORDED = "(the value read was not recorded)"
OP_WORDS = {"equals": "", "above": "above", "below": "below", "at_least": "at least", "at_most": "at most"}
VALUE_KINDS = ("device", "variable")


class _Unsure(Exception):
    """The tree does not say what this walk expects: the caller falls back to the short form."""


def _clip(text, limit: int) -> str:
    text = text if isinstance(text, str) else str(text)
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _shown(value) -> str:
    """A value as the engine kept it (`plain`): an unrepresentable one is `{"repr", "type"}` and shows its repr."""
    if isinstance(value, dict) and set(value) == {"repr", "type"}:
        return str(value["repr"])
    return safe_repr(value)


def reading_text(node) -> Optional[str]:
    """The value a device-state or variable check read, as text, or None when none was read (or the node is another
    kind of check). None the value is a reading: it shows as `None`."""
    if not isinstance(node, dict) or node.get("kind") not in VALUE_KINDS or "observed" not in node:
        return None
    return _clip(_shown(node["observed"]), MAX_READING)


def _children(node) -> list:
    kids = node.get("children") if isinstance(node, dict) else None
    return kids if isinstance(kids, list) else []


def _text_of(node: dict) -> str:
    return str(node.get("detail") or node.get("kind") or "a check")


def _leaf(node: dict, false: bool) -> str:
    """A check that is not a group. `false` says the clause explains a check that did not hold."""
    reading, subject = reading_text(node), node.get("subject")
    if reading is not None and isinstance(subject, str) and subject:
        text = f"{subject} was {reading}"
        op = node.get("op")
        if false or op != "equals":
            words = " ".join(w for w in (OP_WORDS.get(op, str(op)), _shown(node.get("target"))) if w)
            text += f", {'not ' if false else ''}{words}"
        return text
    return f"{_text_of(node)} (false)" if false else _text_of(node)


def _merged(nodes: list) -> Optional[str]:
    """`S was 'Ready', not 'A', 'B' or 'C'` for several equals checks on one subject that all read the same value."""
    if len(nodes) < 2 or any(not isinstance(n, dict) or n.get("kind") not in VALUE_KINDS or n.get("op") != "equals"
                             or reading_text(n) is None or not n.get("subject") or "children" in n for n in nodes):
        return None
    if len({(n["subject"], reading_text(n)) for n in nodes}) != 1:
        return None
    targets = [_shown(n.get("target")) for n in nodes]
    return f"{nodes[0]['subject']} was {reading_text(nodes[0])}, not {', '.join(targets[:-1])} or {targets[-1]}"


def _clauses(node, false: bool, out: list) -> None:
    """Add the clauses that say why `node` held (`false` False) or did not hold (`false` True). Raises _Unsure when a
    node's own verdict is not the one expected, or has an odd shape."""
    if not isinstance(node, dict):
        raise _Unsure()
    verdict = node.get("verdict")
    if verdict != ("false" if false else "true"):
        raise _Unsure()
    kind, kids = node.get("kind"), _children(node)
    if kind == "not":
        if len(kids) != 1:
            raise _Unsure()
        _clauses(kids[0], not false, out)
    elif kind in ("all", "any"):
        if not kids and not (kind == "all" and not false):
            raise _Unsure()
        every = (kind == "all") != false  # all must hold, or (any that did not) every one failed
        if every:
            if false:
                merged = _merged(kids)
                if merged:
                    out.append(merged)
                    return
            for kid in kids:
                _clauses(kid, false, out)
        else:
            want = "false" if false else "true"
            first = next((k for k in kids if isinstance(k, dict) and k.get("verdict") == want), None)
            if first is None:
                raise _Unsure()
            _clauses(first, false, out)
    else:
        out.append(_leaf(node, false))


def _first_unknown(node, trail: int = 0) -> str:
    if not isinstance(node, dict) or trail > 30:
        raise _Unsure()
    kids = [k for k in _children(node) if isinstance(k, dict) and k.get("verdict") == "unknown"]
    if kids:
        return _first_unknown(kids[0], trail + 1)
    name = node.get("subject") or _text_of(node)
    reason = node.get("reason")
    return f"{name}: {reason}" if isinstance(reason, str) and reason else f"{name}: could not be decided"


def _first_false_leaf(node, trail: int = 0) -> str:
    """The first check that is false, for the short form (a `not` is not looked inside: its false child passed)."""
    if not isinstance(node, dict) or trail > 30:
        raise _Unsure()
    if node.get("kind") in ("all", "any"):
        for kid in _children(node):
            if isinstance(kid, dict) and kid.get("verdict") == "false":
                return _first_false_leaf(kid, trail + 1)
    return _leaf(node, False)


def verdict_sentence(tree) -> str:
    """The sentence for a condition tree (the engine's `Trace.conditions`). May raise only through `verdict_for`'s
    guard: use `verdict_for`."""
    if not isinstance(tree, dict):
        raise _Unsure()
    top = tree.get("verdict")
    if top == "true" and tree.get("kind") == "all" and not _children(tree):
        return "Passed: it had no conditions"
    if top == "unknown":
        return _clip("Could not decide: " + _first_unknown(tree), MAX_VERDICT)
    if top not in ("true", "false"):
        raise _Unsure()
    out: list = []
    _clauses(tree, top == "false", out)
    if not out:
        raise _Unsure()
    shown = out[:MAX_CLAUSES]
    text = "; ".join(shown) + (f"; and {len(out) - len(shown)} more" if len(out) > len(shown) else "")
    return _clip(("Passed: " if top == "true" else "Stopped at: ") + text, MAX_VERDICT)


def verdict_for(outcome: str, tree) -> str:
    """The sentence kept with a record. Empty when the run had no checks to speak of (the tree is absent and the
    outcome is not "conditions_false"). Never raises."""
    if not isinstance(tree, dict):
        return f"Stopped at: {NOT_RECORDED}" if outcome == "conditions_false" else ""
    try:
        return verdict_sentence(tree)
    except Exception:  # an odd tree: the short, honest form
        pass
    try:
        if tree.get("verdict") == "true":
            return "Passed: all checks"
        if tree.get("verdict") == "false":
            return _clip("Stopped at: " + _first_false_leaf(tree), MAX_VERDICT)
        return "Could not decide: a check could not be decided" if tree.get("verdict") == "unknown" else ""
    except Exception:
        return f"Stopped at: {NOT_RECORDED}" if outcome == "conditions_false" else ""


# -- a record from before this build: only the flat list of checks is kept ---------------------------------------------


def legacy_verdict(outcome: str, flat) -> str:
    """The sentence for a stored record that has none, from its flat list of checks (`depth`, `text`, `verdict`). It
    cannot name a value (none was kept): it names the check and says so. Never raises."""
    try:
        return _legacy(outcome, flat)
    except Exception:
        return f"Stopped at: {NOT_RECORDED}" if outcome == "conditions_false" else ""


def _legacy(outcome: str, flat) -> str:
    entries = [e for e in flat if isinstance(e, dict)] if isinstance(flat, list) else []
    cut = bool(entries) and entries[-1].get("verdict") == "" and "more not shown" in str(entries[-1].get("text"))
    if outcome != "conditions_false":
        if not entries or entries[0].get("verdict") not in ("true", "unknown"):
            return ""
        return "Passed: all checks" if entries[0]["verdict"] == "true" else ""
    if not entries:
        return f"Stopped at: {NOT_RECORDED}"
    in_not = [False] * len(entries)  # is this entry inside a "not this" node
    stack: list = []
    for i, e in enumerate(entries):
        depth = e.get("depth") if isinstance(e.get("depth"), int) else 0
        while stack and stack[-1][0] >= depth:
            stack.pop()
        in_not[i] = any(is_not for _d, is_not in stack)
        stack.append((depth, e.get("text") == "not this"))
    for i, e in enumerate(entries):  # a false check outside every "not" that has nothing false below it
        below = i + 1 < len(entries) and entries[i + 1].get("depth", 0) > e.get("depth", 0)
        if e.get("verdict") == "false" and not in_not[i] and not below and e.get("text") != "not this":
            return _clip(f"Stopped at: {e.get('text')} {VALUE_UNRECORDED}", MAX_VERDICT)
    for i, e in enumerate(entries):  # else a "not" whose check held
        if e.get("text") == "not this" and e.get("verdict") == "false" and not in_not[i]:
            j = i + 1
            while j + 1 < len(entries) and entries[j].get("verdict") == "true" and \
                    entries[j + 1].get("depth", 0) > entries[j].get("depth", 0):
                j += 1
            if j < len(entries):
                return _clip(f"Stopped at: this was true, but must not be: {entries[j].get('text')} {VALUE_UNRECORDED}",
                             MAX_VERDICT)
    if cut:
        return "Stopped at: a check that is not shown here (the list of checks was cut)"
    return f"Stopped at: {NOT_RECORDED}"
