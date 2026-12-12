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
OP_WORDS = {"equals": "", "above": "above", "below": "below", "at_least": "at least", "at_most": "at most"}
LIST_OPS = ("one_of", "not_one_of")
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


def _list_of(values) -> str:
    shown = [_shown(v) for v in values] if isinstance(values, list) else [_shown(values)]
    return shown[0] if len(shown) == 1 else ", ".join(shown[:-1]) + f" or {shown[-1]}"


def _expected(op, target, false: bool) -> Optional[str]:
    """What follows `S was V,` for a check on a list or an inverse comparison: what it held to, or what it did not.
    None for the other comparisons, which `_leaf` words as before."""
    if op == "one_of":
        return f"{'not ' if false else ''}one of {_list_of(target)}"
    if op == "not_one_of":
        return f"which is one of {_list_of(target)}" if false else f"not one of {_list_of(target)}"
    if op == "not_equals":
        return "which it must not be" if false else f"not {_shown(target)}"
    return None


EQUALITY_OPS = ("equals", "not_equals", "one_of", "not_one_of")


def _equality_leaf(node: dict, reading: str, subject: str, need: bool) -> str:
    """A check on one value by equality, worded by what the rule REQUIRES of the value, whatever the comparison and
    however many `not`s sit above it. `need` is whether the rule needs the check, as written, to hold (an even number
    of nots above it). The value must be among the listed ones when that is `need` and the comparison is not an
    inverse one, or the other way round; whether the check held says whether it was."""
    op, target = node.get("op"), node.get("target")
    targets = target if isinstance(target, list) else [target]
    shown = _list_of(targets)
    one = len(targets) == 1
    want_in = need != (op in ("not_equals", "not_one_of"))
    text = f"{subject} was {reading}"
    if (node.get("verdict") == "true") == need:  # it was as the rule needs it
        return text + ("" if one else f", one of {shown}") if want_in else f"{text}, not {shown}"
    if want_in:
        return f"{text}, and it must be {'' if one else 'one of '}{shown}"
    return f"{text}, which it must not be"


def _leaf(node: dict, false: bool, forbidden: bool = False, need: bool = True) -> str:
    """A check that is not a group. `false` says the clause explains a check that did not hold; `forbidden` says it
    held but a `not` above it makes that the reason the rule stopped."""
    reading, subject = reading_text(node), node.get("subject")
    if reading is not None and isinstance(subject, str) and subject and node.get("op") in EQUALITY_OPS:
        return _equality_leaf(node, reading, subject, need)
    tail = ", which it must not be" if forbidden and not false else ""
    if reading is not None and isinstance(subject, str) and subject:
        text = f"{subject} was {reading}"
        op = node.get("op")
        said = _expected(op, node.get("target"), false)
        if said is not None:
            text += f", {said}"
        elif false or op != "equals":
            words = " ".join(w for w in (OP_WORDS.get(op, str(op)), _shown(node.get("target"))) if w)
            text += f", {'not ' if false else ''}{words}"
        return text + tail
    return f"{_text_of(node)} (false)" if false else _text_of(node) + tail


def _merged(nodes: list) -> Optional[str]:
    """`S was 'Ready', not 'A', 'B' or 'C'` for several equals checks on one subject that all read the same value."""
    if len(nodes) < 2 or any(not isinstance(n, dict) or n.get("kind") not in VALUE_KINDS or n.get("op") != "equals"
                             or reading_text(n) is None or not n.get("subject") or "children" in n for n in nodes):
        return None
    if len({(n["subject"], reading_text(n)) for n in nodes}) != 1:
        return None
    targets = [_shown(n.get("target")) for n in nodes]
    return f"{nodes[0]['subject']} was {reading_text(nodes[0])}, not {', '.join(targets[:-1])} or {targets[-1]}"


def _clauses(node, false: bool, out: list, forbidden: bool = False, nots: int = 0) -> None:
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
        _clauses(kids[0], not false, out, forbidden=false, nots=nots + 1)  # a not that did not hold: its check held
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
                _clauses(kid, false, out, forbidden, nots)
        else:
            want = "false" if false else "true"
            first = next((k for k in kids if isinstance(k, dict) and k.get("verdict") == want), None)
            if first is None:
                raise _Unsure()
            _clauses(first, false, out, forbidden, nots)
    else:
        out.append(_leaf(node, false, forbidden, need=nots % 2 == 0))


def _first_unknown(node, trail: int = 0) -> str:
    if not isinstance(node, dict) or trail > 30:
        raise _Unsure()
    kids = [k for k in _children(node) if isinstance(k, dict) and k.get("verdict") == "unknown"]
    if kids:
        return _first_unknown(kids[0], trail + 1)
    name = node.get("subject") or _text_of(node)
    reason = node.get("reason")
    return f"{name}: {reason}" if isinstance(reason, str) and reason else f"{name}: could not be decided"


def _false_leaf(node, trail: int = 0) -> Optional[str]:
    """The first check that is not a group and is false, looked for through `all` and `any` only (a false check under
    a `not` is one that passed). None when there is none: a group is never named."""
    if not isinstance(node, dict) or trail > 30:
        return None
    if node.get("kind") in ("all", "any"):
        for kid in _children(node):
            if isinstance(kid, dict) and kid.get("verdict") == "false":
                found = _false_leaf(kid, trail + 1)
                if found:
                    return found
        return None
    if node.get("kind") == "not":
        return None
    return _leaf(node, False) if node.get("verdict") == "false" else None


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
            found = _false_leaf(tree)
            return _clip("Stopped at: " + found, MAX_VERDICT) if found else f"Stopped at: {NOT_RECORDED}"
        return "Could not decide: a check could not be decided" if tree.get("verdict") == "unknown" else ""
    except Exception:
        return f"Stopped at: {NOT_RECORDED}" if outcome == "conditions_false" else ""


# -- a record saved before sentences were kept ----------------------------------------------------------------------------


def unrecorded_verdict(outcome: str) -> str:
    """The sentence for a stored record that has none. Nothing is worked out from what was kept: it is a fixed
    statement by outcome, saying that the check was not recorded where that matters."""
    if outcome == "conditions_false":
        return f"Stopped at: {NOT_RECORDED}"
    if outcome == "conditions_unknown":
        return "Could not decide: the check was not recorded"
    return "Passed: all checks" if outcome in ("ran", "failed", "abandoned") else ""
