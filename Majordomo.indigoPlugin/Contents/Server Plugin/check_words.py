"""The checks of a run in plain words, for a person (pure Python, no `indigo`).

From the engine's condition tree (`engine_conditions.py`, kept in a trace) this makes two things:

- `requirements`: one line per thing the rule needs, each `{text, found, met, depth}`. `text` is what is needed
  ("Must be a weekday.", "Dishwasher Connect operationState must not be Run, DelayedStart, Pause or Finished."), `found` is
  what was found ("It was Saturday."), `met` is "yes", "no" or "unknown", and `depth` says how far in a group it sits.
  A mark always means good for the rule running: "yes" is a need that was met, "no" one that was not. The top-level `if`
  items are each one requirement ("all of these" is never printed); `any` and a `not` over a mixed list are headed by
  "At least one of these must be true:" and "None of these may be true:" with their checks one level in.
- `why`: one plain sentence saying why the rule did not run (the first need that was not met, in words a person would
  say) or why it did (the reading or two that let it, else "all N checks were met").

Names are the device and variable names the person gave, never their numeric ids; nothing in square brackets and none of
the engine's own notes get through. A value is named only when the trace holds it. A node this module cannot word falls
back to the node's own text with brackets and ids removed. Nothing here raises. `started_by` words what set a run off.
"""

import re
from typing import Optional

from engine_trace import safe_repr
from spec_validation import DAY_NAMES, DAY_SHORTHANDS, MONTH_NAMES

MAX_REQUIREMENTS = 30  # lines of requirements kept for one run; more are counted
MAX_TEXT = 200
MAX_READING = 60
MET = {"true": "yes", "false": "no", "unknown": "unknown"}
FLIP = {"yes": "no", "no": "yes", "unknown": "unknown"}
HEAD_ANY = "At least one of these must be true:"
HEAD_NONE = "None of these may be true:"
HEAD_ALL = "All of these must be true:"
NOT_RECORDED = "it did not run, and the check that stopped it was not recorded."
NO_CHECKS = "it has no checks."
OUTCOME_WHY = {
    "skipped_busy": "it was still busy with an earlier run.",
    "tripped": "it started too many times in a minute, so it was stopped.",
    "engine_error": "an internal error stopped it.",
    "trigger_unknown": "it could not tell whether it should start.",
}
DAY_FULL = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MONTH_FULL = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
              "November", "December")
OPS = {"above": "above", "below": "below", "at_least": "at least", "at_most": "at most"}


class _Odd(Exception):
    """A node of a shape this module does not understand."""


def clean(text, limit: int = MAX_TEXT) -> str:
    """Text for a person: no square brackets (and what is inside them), no numeric ids in parentheses."""
    text = text if isinstance(text, str) else str(text)
    text = re.sub(r"\[[^\]]*\]", "", text)
    text = re.sub(r"[\[\]]", "", text)
    text = re.sub(r"\s*\(\d+\)", "", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    return text if len(text) <= limit else text[:limit - 1] + "…"


def plain_value(value) -> str:
    """A value as a person says it: on and off for a switch, no quotes round text."""
    if isinstance(value, dict) and set(value) == {"repr", "type"}:
        return clean(str(value["repr"]), MAX_READING)
    if isinstance(value, bool):
        return "on" if value else "off"
    if value is None:
        return "nothing"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (str, int, float)):
        return clean(str(value), MAX_READING)
    return clean(safe_repr(value), MAX_READING)


def _join_or(items: list) -> str:
    items = [str(i) for i in items]
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " or " + items[-1]


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


_DURATION = {"s": "second", "m": "minute", "h": "hour"}


def _time_words(text) -> str:
    """"22:00" stays; "sunset-20m" is "20 minutes before sunset"; "sunrise+1h" is "1 hour after sunrise"."""
    match = re.fullmatch(r"(sunrise|sunset)(?:([+-])(\d+)([smh]))?", str(text))
    if not match:
        return clean(text, 30)
    anchor, sign, number, unit = match.groups()
    if not sign:
        return anchor
    count = int(number)
    return f"{count} {_DURATION[unit]}{'' if count == 1 else 's'} {'after' if sign == '+' else 'before'} {anchor}"


# -- one check that is not a group ------------------------------------------------------------------------------------


class Leaf:
    """What is needed of one check and what was found, in words. `subject` and `is_subject` start the sentences, `rest`
    is what follows "be", `found` is what the trace holds ("" when nothing was read), `name` starts the why."""

    def __init__(self, node: dict):
        self.node = node
        self.verdict = node.get("verdict")
        self.reason = ""
        self.subject = self.is_subject = self.name = ""
        self.rest = self.found_text = self.when_text = self.ran = ""
        self.value = None
        self.equals_text = None
        kind = node.get("kind")
        if kind in ("device", "variable") and isinstance(node.get("name"), str) and node.get("op") in ("equals", *OPS):
            self._value(node, kind)
        elif kind == "calendar" and isinstance(node.get("parts"), list) and isinstance(node.get("calendar"), dict):
            self._calendar(node)
        elif kind == "sun" and node.get("want") in ("up", "down"):
            self._sun(node)
        elif kind == "window" and ("after" in node or "before" in node):
            self._window(node)
        else:
            raise _Odd()
        reason = node.get("reason")
        self.reason = re.sub(r"^cannot read:? ", "", clean(reason, 120)) if isinstance(reason, str) else ""

    # -- the kinds
    def _value(self, node, kind):
        name = clean(node["name"], 80)
        self.name = name
        self.subject = self.is_subject = f"{name} {clean(node.get('state', ''), 60)}".strip() if kind == "device" else name
        op, target = node["op"], plain_value(node.get("target"))
        self.rest = target if op == "equals" else f"{OPS[op]} {target}"
        self.equals_text = target if op == "equals" else None
        if "observed" in node:
            self.value = plain_value(node["observed"])
            self.found_text = f"It was {self.value}."
            self.ran = f"{name} was {self.value}"

    def _calendar(self, node):
        cal, parts = node["calendar"], [p.get("name") for p in node["parts"] if isinstance(p, dict)]
        bad = next((p.get("name") for p in node["parts"] if isinstance(p, dict) and p.get("ok") is False), None)
        day = str(node.get("date", ""))
        weekday = DAY_FULL[DAY_NAMES.index(node["weekday"])] if node.get("weekday") in DAY_NAMES else None
        month = MONTH_FULL[int(day[5:7]) - 1] if re.fullmatch(r"\d{4}-\d\d-\d\d", day) else None
        dom = int(day[8:10]) if month else None

        def found_of(part):
            if part == "weekday" and weekday:
                return weekday
            if part == "month" and month:
                return month
            if part == "monthday" and dom:
                return f"the {_ordinal(dom)}"
            if part == "between" and month:
                return f"{dom} {month}"
            return weekday or ""

        rests, whens = [], []
        for part in parts:
            rest, when = self._calendar_part(part, cal)
            rests.append(rest)
            whens.append(when)
        if not rests:
            raise _Odd()
        self.is_subject, self.subject = "Today", ""
        self.rest, self.when_text = " and ".join(rests), " and ".join(whens)
        shown = found_of(bad or parts[0])
        if shown:
            self.found_text, self.ran = f"It was {shown}.", f"it was {shown}"
            self.value = shown

    @staticmethod
    def _calendar_part(part, cal):
        if part == "weekday":
            days = set()
            for name in cal.get("weekday", []):
                days.update(DAY_SHORTHANDS[name] if name in DAY_SHORTHANDS else (DAY_NAMES.index(name),))
            if days == {0, 1, 2, 3, 4}:
                return "a weekday", "on weekdays"
            names = _join_or([DAY_FULL[i] for i in sorted(days)])
            return names, f"on {names}"
        if part == "month":
            names = _join_or([MONTH_FULL[MONTH_NAMES.index(m)] for m in cal.get("month", [])])
            return f"in {names}", f"in {names}"
        if part == "monthday":
            items = [("the last day of the month" if d == "last" else f"the {_ordinal(d)}") for d in cal.get("monthday", [])]
            return f"on {_join_or(items)}", f"on {_join_or(items)}"
        if part == "between":
            span = cal.get("between", {})
            text = f"between {_md(span.get('from'))} and {_md(span.get('to'))}"
            return text, text
        raise _Odd()

    def _sun(self, node):
        self.subject = self.is_subject = "The sun"
        self.rest = node["want"]
        self.when_text = f"while the sun is {node['want']}"
        if isinstance(node.get("observed"), str):
            self.found_text, self.ran, self.value = f"It was {node['observed']}.", f"it was {node['observed']}", node["observed"]

    def _window(self, node):
        self.subject = self.is_subject = "The time"
        after, before = node.get("after"), node.get("before")
        if after is not None and before is not None:
            self.rest = f"between {_time_words(after)} and {_time_words(before)}"
        else:
            self.rest = f"after {_time_words(after)}" if after is not None else f"before {_time_words(before)}"
        self.when_text = self.rest
        if isinstance(node.get("observed"), str):
            self.found_text, self.ran, self.value = f"It was {node['observed']}.", f"it was {node['observed']}", node["observed"]

    # -- sentences
    def must(self, neg: bool) -> str:
        be = ("must not be " if neg else "must be ") + self.rest + "."
        return f"{self.subject} {be}" if self.subject else be[:1].upper() + be[1:]

    def statement(self, neg: bool) -> str:
        return f"{self.is_subject} is {'not ' if neg else ''}{self.rest}."

    def found(self) -> str:
        if self.verdict == "unknown":
            if self.value is not None and self.node.get("kind") in ("device", "variable"):
                return f"It was {self.value}, which could not be compared."
            return f"could not be read: {self.reason or 'no reason was given'}."
        return self.found_text

    def why_unmet(self, neg: bool) -> str:
        if self.verdict == "unknown":
            return f"a check could not be read: {self.reason or 'no reason was given'}"
        kind = self.node.get("kind")
        if kind in ("device", "variable"):
            if self.value is None:
                return f"{self.name} did not meet what it needs"
            if neg:
                return f"{self.name} was {self.value}, and it must not be" + ("" if self.equals_text is not None else f" {self.rest}")
            return f"{self.name} was {self.value}, and it must be {self.rest}"
        tail = f", and {self.found_text[0].lower()}{self.found_text[1:-1]}" if self.found_text else ""
        return ("it does not run " if neg else "it only runs ") + self.when_text + tail


class Fallback:
    """A check this module cannot word: the node's own text, cleaned."""

    def __init__(self, node: dict):
        self.node = node
        self.verdict = node.get("verdict")
        self.text = clean(node.get("detail") or node.get("kind") or "a check", 120)
        self.ran = ""

    def must(self, neg):
        return f"{'This must not hold: ' if neg else ''}{self.text}."

    def statement(self, neg):
        return f"{'Not: ' if neg else ''}{self.text}."

    def found(self):
        return ""

    def why_unmet(self, neg):
        reason = clean(self.node.get("reason") or "", 120)
        if self.verdict == "unknown":
            return f"a check could not be read: {reason or 'no reason was given'}"
        return f"{self.text} did not hold" if not neg else f"{self.text} held, and it must not"


def _md(text) -> str:
    match = re.fullmatch(r"(\d\d)-(\d\d)", str(text))
    return f"{int(match.group(2))} {MONTH_FULL[int(match.group(1)) - 1]}" if match else clean(text, 20)


def _leaf(node: dict):
    try:
        return Leaf(node)
    except (_Odd, KeyError, ValueError, TypeError, IndexError):
        return Fallback(node)


# -- the tree ----------------------------------------------------------------------------------------------------------


def _kids(node) -> list:
    kids = node.get("children") if isinstance(node, dict) else None
    return [k for k in kids if isinstance(k, dict)] if isinstance(kids, list) else []


class _Words:
    def __init__(self):
        self.out: list = []

    def add(self, text, found, met, depth, why="", phrase="") -> dict:
        item = {"text": text, "found": found, "met": met, "depth": depth, "_why": why, "_phrase": phrase}
        self.out.append(item)
        return item

    def need(self, node: dict, depth: int) -> None:
        """A check that has to hold, as "must" sentences."""
        kind = node.get("kind")
        if kind == "all":
            for kid in _kids(node):
                self.need(kid, depth)
        elif kind == "any":
            head = self.add(HEAD_ANY, "", MET.get(node.get("verdict"), "unknown"), depth)
            self.group_any(node, head, depth)
        elif kind == "not" and len(_kids(node)) == 1:
            self.forbid(_kids(node)[0], node, depth)
        else:
            leaf = _leaf(node)
            met = MET.get(node.get("verdict"), "unknown")
            self.add(leaf.must(False), leaf.found(), met, depth, leaf.why_unmet(False), leaf.ran)

    def group_any(self, node, head, depth) -> None:
        mark = len(self.out)
        for kid in _kids(node):
            self.statement(kid, depth + 1)
        children = [c for c in self.out[mark:] if c["depth"] == depth + 1]
        held = next((c for c in children if c["met"] == "yes"), None)
        head["_phrase"] = held["_phrase"] if held else ""
        if head["met"] == "no":
            head["_why"] = "none of these were met: " + "; ".join(c["_why"] for c in children[:2] if c["_why"])
        elif head["met"] == "unknown":
            head["_why"] = next((c["_why"] for c in children if c["met"] == "unknown"), "")

    def forbid(self, child: dict, notnode: dict, depth: int) -> None:
        """`not` over `child`: the not holds when the child does not."""
        met = MET.get(notnode.get("verdict"), "unknown")
        kind = child.get("kind")
        if kind == "not" and len(_kids(child)) == 1:
            self.need(_kids(child)[0], depth)
        elif kind == "any" and _kids(child):
            leaves = [_leaf(k) for k in _kids(child)]
            same = all(isinstance(x, Leaf) and x.equals_text is not None and x.subject == leaves[0].subject
                       and x.node.get("kind") == leaves[0].node.get("kind") and not _kids(x.node) for x in leaves)
            if same:
                targets = _join_or([x.equals_text for x in leaves])
                shown = next((x for x in leaves if x.verdict == "true" or x.found_text), leaves[0])
                shown = next((x for x in leaves if x.verdict == "unknown"), shown) if met == "unknown" else shown
                why = (f"{shown.name} was {shown.value}, and it must not be" if shown.value is not None
                       else shown.why_unmet(True))
                if met == "unknown":
                    why = shown.why_unmet(False)
                self.add(f"{leaves[0].subject} must not be {targets}.", shown.found(), met, depth, why, shown.ran)
            else:
                head = self.add(HEAD_NONE, "", met, depth)
                mark = len(self.out)
                for kid in _kids(child):
                    self.not_held(kid, depth + 1)
                kids = [c for c in self.out[mark:] if c["depth"] == depth + 1]
                if met == "no":
                    head["_why"] = next((c["_why"] for c in kids if c["met"] == "no" and c["_why"]), "")
                elif met == "unknown":
                    head["_why"] = next((c["_why"] for c in kids if c["met"] == "unknown"), "")
        elif kind == "all" and _kids(child):
            head = self.add(HEAD_ANY, "", met, depth)
            mark = len(self.out)
            for kid in _kids(child):
                self.statement({"kind": "not", "verdict": _negate(kid.get("verdict")), "children": [kid]}, depth + 1)
            kids = [c for c in self.out[mark:] if c["depth"] == depth + 1]
            held = next((c for c in kids if c["met"] == "yes"), None)
            head["_phrase"] = held["_phrase"] if held else ""
            if met == "no":
                head["_why"] = "all of these held, and at least one must not: " + "; ".join(
                    c["_why"] for c in kids[:2] if c["_why"])
        else:
            leaf = _leaf(child)
            self.add(leaf.must(True), leaf.found(), met, depth, leaf.why_unmet(True), leaf.ran)

    def not_held(self, node: dict, depth: int) -> None:
        """A child of "None of these may be true:": stated as it would be if it held, marked good when it did not."""
        kind = node.get("kind")
        if kind in ("any", "all", "not"):
            self.statement({"kind": "not", "verdict": _negate(node.get("verdict")), "children": [node]}, depth)
            return
        leaf = _leaf(node)
        verdict = node.get("verdict")
        met = FLIP[MET.get(verdict, "unknown")]
        self.add(leaf.statement(False), leaf.found(), met, depth, leaf.why_unmet(True), leaf.ran)

    def statement(self, node: dict, depth: int) -> None:
        """A check stated as a fact (under "At least one of these must be true:"), marked by whether it held."""
        kind = node.get("kind")
        met = MET.get(node.get("verdict"), "unknown")
        if kind == "any":
            head = self.add(HEAD_ANY, "", met, depth)
            self.group_any(node, head, depth)
        elif kind == "all":
            head = self.add(HEAD_ALL, "", met, depth)
            mark = len(self.out)
            for kid in _kids(node):
                self.statement(kid, depth + 1)
            kids = [c for c in self.out[mark:] if c["depth"] == depth + 1]
            if met == "no":
                head["_why"] = next((c["_why"] for c in kids if c["met"] == "no" and c["_why"]), "")
        elif kind == "not" and len(_kids(node)) == 1:
            child = _kids(node)[0]
            if child.get("kind") in ("any", "all", "not"):
                self.forbid(child, node, depth)
            else:
                leaf = _leaf(child)
                self.add(leaf.statement(True), leaf.found(), met, depth, leaf.why_unmet(True), leaf.ran)
        else:
            leaf = _leaf(node)
            self.add(leaf.statement(False), leaf.found(), met, depth, leaf.why_unmet(False), leaf.ran)


def _negate(verdict) -> str:
    return {"true": "false", "false": "true"}.get(verdict, "unknown")


def _make_why(outcome: str, top: str, reqs: list) -> str:
    if outcome in OUTCOME_WHY:
        return OUTCOME_WHY[outcome]
    if top == "unknown":
        found = next((r["_why"] for r in reqs if r["met"] == "unknown" and r["_why"]), "a check could not be read")
        return found + "."
    if top == "false":
        found = next((r["_why"] for r in reqs if r["met"] == "no" and r["_why"]), "")
        return found + "." if found else NOT_RECORDED
    heads = [r for r in reqs if r["depth"] == 0]
    if not heads:
        return NO_CHECKS
    phrases = [r["_phrase"] for r in heads]
    if len(heads) <= 2 and all(phrases):
        return " and ".join(phrases) + "."
    return "its check was met." if len(heads) == 1 else "both checks were met." if len(heads) == 2 else \
        f"all {len(heads)} checks were met."


def explain_checks(outcome: str, tree) -> tuple:
    """(why, requirements) for a run with this outcome and condition tree. ("", []) when there is nothing to say, and
    never an exception."""
    if not isinstance(tree, dict):
        return (NOT_RECORDED, []) if outcome == "conditions_false" else ("", [])
    try:
        words = _Words()
        words.need(tree, 0)
        reqs = words.out
        why = _make_why(outcome, tree.get("verdict"), reqs)
        shown = reqs[:MAX_REQUIREMENTS]
        public = [{"text": clean(r["text"]), "found": clean(r["found"]), "met": r["met"], "depth": min(r["depth"], 8)}
                  for r in shown]
        if len(reqs) > len(shown):
            public.append({"text": f"{len(reqs) - len(shown)} more checks are not shown.", "found": "", "met": "unknown",
                           "depth": 0})
        return clean(why, 400), public
    except Exception:  # whatever is odd about the tree, a run is still listed, with less to say
        return OUTCOME_WHY.get(outcome, NOT_RECORDED if outcome == "conditions_false" else ""), []


# -- what set a run off ---------------------------------------------------------------------------------------------------


def started_by(fired_by: dict, spec: Optional[dict]) -> str:
    """What set the run off, in words without ids: "the 22:00 time", "Dishwasher Connect operationState changed to Run"."""
    try:
        fired_by = fired_by if isinstance(fired_by, dict) else {}
        item = None
        index = fired_by.get("when_index")
        if spec and isinstance(index, int) and not isinstance(index, bool) and 0 <= index < len(spec.get("when", [])):
            item = spec["when"][index]
        kind = fired_by.get("kind")
        now = f" to {plain_value(fired_by['new'])}" if "new" in fired_by else ""
        if kind == "time":
            return clean(f"the {fired_by.get('time') or (item or {}).get('time') or '?'} time")
        if kind == "every":
            return clean(f"the {fired_by.get('every') or (item or {}).get('every') or '?'} timer")
        if kind in ("device", "variable"):
            ref = (item or {}).get("device" if kind == "device" else "variable") or {}
            name = clean(ref.get("name", ""), 80) if isinstance(ref, dict) else ""
            state = clean((item or {}).get("state", ""), 60) if kind == "device" else ""
            subject = " ".join(p for p in (name, state) if p) or f"a {kind}"
            return clean(f"{subject} changed{now}")
        return "something happened"
    except Exception:
        return "something happened"
