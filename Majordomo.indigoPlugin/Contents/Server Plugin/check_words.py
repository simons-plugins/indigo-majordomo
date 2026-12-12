"""The checks of a run in plain words, for a person (pure Python, no `indigo`).

From the engine's condition tree (`engine_conditions.py`, kept in a trace) this makes two things:

- `requirements`: one line per thing the rule needs, each `{text, found, met, depth}`. `text` is what is needed
  ("Must be a weekday.", "Dishwasher Connect operationState must not be Run, DelayedStart, Pause or Finished."), `found` is
  what was found ("It was Saturday."), `met` is "yes", "no" or "unknown", and `depth` says how far in a group it sits.
  A mark always means good for the rule running: "yes" is a need that was met, "no" one that was not. The top-level `if`
  items are each one requirement ("all of these" is never printed); an `any` is headed by "At least one of these must be
  true:" with its checks one level in, and a `not` over a list is one "must not be" line per check, no header.
- `why`: one plain sentence saying why the rule did not run (the first need that was not met, in words a person would
  say) or why it did (the reading or two that let it, else "all N checks were met").

Names are the device and variable names the person gave (the node's `name`, never an id). A value, a target and a name
are shown exactly as the trace holds them, never rewritten. A value is named only when the trace holds it. A node of a
kind this module does not know falls back to the node's own text, less the engine's "[judged on ...]" note. A fault in
the wording is not turned into a claim: `explain_checks` says its checks could not be put into words and reports the
fault to its caller. `started_by` words what set a run off.
"""

import re
from typing import Optional

from engine_trace import kind_phrase, safe_repr, value_kind
from spec_validation import DAY_NAMES, DAY_SHORTHANDS, MONTH_NAMES

MAX_REQUIREMENTS = 30  # lines of requirements kept for one run; more are counted
MAX_TEXT = 200
MAX_READING = 60
MET = {"true": "yes", "false": "no", "unknown": "unknown"}
HEAD_ANY = "At least one of these must be true:"
HEAD_ALL = "All of these must be true:"
HEAD_HOLD = "All of these must hold:"
FAULT_WHY = "its checks could not be put into words"
NOT_RECORDED = "it did not run, and the check that stopped it was not recorded."
JUDGED = re.compile(r"\s*\[judged on [^\]]*\]")  # the engine's own note on a calendar check, by its exact form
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
LIST_OPS = ("one_of", "not_one_of")
INVERSE_OPS = ("not_equals", "not_one_of")  # their sentences say "must not be" where the others say "must be"
KIND_NAMES = {"switch": "a switch", "number": "a number", "text": "text", "nothing": "nothing"}
VALUE_OPS = ("equals", "not_equals", *LIST_OPS, *OPS)


class _Odd(Exception):
    """A node of a shape this module does not understand."""


def clip(text, limit: int = MAX_TEXT) -> str:
    text = text if isinstance(text, str) else str(text)
    return text if len(text) <= limit else text[:limit - 1] + "…"


def strip_judged(text: str) -> str:
    """The engine's "[judged on ...; handled ...]" note removed from engine-made text, nothing else."""
    return JUDGED.sub("", text)


def plain_value(value) -> str:
    """A value as a person says it: on and off for a switch, "empty" for no text, no quotes round text."""
    if isinstance(value, dict) and set(value) == {"repr", "type"}:
        return clip(str(value["repr"]), MAX_READING)
    if isinstance(value, bool):
        return "on" if value else "off"
    if value is None:
        return "nothing"
    if isinstance(value, str):
        return clip(value, MAX_READING) if value != "" else "empty"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (int, float)):
        return str(value)
    return clip(safe_repr(value), MAX_READING)


def kinded(value) -> str:
    """A value with its kind said, for when two different values would read the same."""
    text = plain_value(value)
    if isinstance(value, bool):
        return f"a switch that is {text}"
    if isinstance(value, str):
        return f'the text "{value}"'
    if isinstance(value, (int, float)):
        return f"the number {text}"
    return text


def _join_or(items: list, values: bool = False) -> str:
    items = [str(i) for i in items]
    if values and any("," in i or " or " in i for i in items):
        items = [f'"{i}"' for i in items]
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " or " + items[-1]


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


_DURATION = {"s": "second", "m": "minute", "h": "hour"}


def _time_words(text) -> str:
    """"22:00" stays; "sunset-20m" is "20 minutes before sunset"; "sunrise+1h" is "1 hour after sunrise"."""
    match = re.fullmatch(r"(sunrise|sunset)(?:([+-])(\d+)([smh]))?", str(text))
    if not match:
        return clip(str(text), 30)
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
        self.inverse = False  # the check is itself a "must not be" (not_equals, not_one_of)
        self.bare = False  # when the sentence says "must not be", the values are left out (they are in the line above)
        kind = node.get("kind")
        if kind in ("device", "variable") and isinstance(node.get("name"), str) and node.get("op") in VALUE_OPS:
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
        self.reason = re.sub(r"^cannot read:? ", "", clip(reason, 160)) if isinstance(reason, str) else ""

    # -- the kinds
    def _value(self, node, kind):
        name = clip(node["name"], 80)
        self.name = name
        self.subject = self.is_subject = f"{name} {clip(node.get('state', ''), 60)}".strip() if kind == "device" else name
        op, raw_target = node["op"], node.get("target")
        if op in LIST_OPS and not (isinstance(raw_target, list) and raw_target):
            raise _Odd()
        found = plain_value(node["observed"]) if "observed" in node else None
        equality = op in ("equals", "not_equals", *LIST_OPS)
        targets = raw_target if op in LIST_OPS else [raw_target]
        shown = [plain_value(t) for t in targets]
        self.mismatch = None  # (what was read, what the rule gives, their kinds) when the two are of different kinds
        if equality and "observed" in node and node.get("verdict") == "unknown":
            seen = node["observed"]
            bad = [t for t in targets if value_kind(t) != value_kind(seen)]
            if bad:
                self.mismatch = (kind_phrase(seen), kind_phrase(bad[0]), KIND_NAMES.get(value_kind(seen), value_kind(seen)),
                                 KIND_NAMES.get(value_kind(bad[0]), value_kind(bad[0])))
                shown = [kinded(t) for t in targets]  # the requirement names the kind it gives
        target = _join_or(shown, values=True) if op in LIST_OPS else shown[0]
        self.rest = f"{OPS[op]} {target}" if op in OPS else target
        self.equals_text = target if op == "equals" else None
        self.inverse = op in INVERSE_OPS
        self.bare = op in ("equals", *INVERSE_OPS)
        if found is not None:
            self.value = found
            self.found_text = f"It was {found}."
            self.ran = f"{name} was {found}"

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
            later = " (the day this time was due)" if node.get("due") and node.get("handled") != node.get("date") else ""
            self.found_text, self.ran = f"It was {shown}{later}.", f"it was {shown}"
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
        be = ("must not be " if neg != self.inverse else "must be ") + self.rest + "."
        return f"{self.subject} {be}" if self.subject else be[:1].upper() + be[1:]

    def statement(self, neg: bool) -> str:
        return f"{self.is_subject} is {'not ' if neg != self.inverse else ''}{self.rest}."

    def found(self) -> str:
        if self.verdict == "unknown":
            if self.mismatch:
                return f"It was {self.value}, which is {self.mismatch[2]}, and the rule gives {self.mismatch[3]}."
            if self._was_read():
                return f"It was {self.value}, {self._unusable()}."
            return f"could not be read: {self.reason or 'no reason was given'}."
        return self.found_text

    def _was_read(self) -> bool:
        return self.value is not None and self.node.get("kind") in ("device", "variable")

    def _unusable(self) -> str:
        """Why a value that was read still could not be judged."""
        return "which is not a number" if self.node.get("op") in OPS else "which could not be compared"

    def why_unmet(self, neg: bool) -> str:
        if self.verdict == "unknown" and self.mismatch:
            return (f"{self.subject} could not be compared: it is {self.mismatch[0]} and the rule gives "
                    f"{self.mismatch[1]}")
        if self.verdict == "unknown" and self._was_read():  # the value was read: say what it was, not that it was not
            return f"{self.subject} was {self.value}, {self._unusable()}"
        if self.verdict == "unknown":
            return f"{self.subject or self.is_subject} could not be read: {self.reason or 'no reason was given'}"
        kind = self.node.get("kind")
        if kind in ("device", "variable"):
            if self.value is None:
                return f"{self.name} did not meet what it needs"
            if neg != self.inverse:
                return f"{self.name} was {self.value}, and it must not be" + ("" if self.bare else f" {self.rest}")
            return f"{self.name} was {self.value}, and it must be {self.rest}"
        tail = f", and {self.found_text[0].lower()}{self.found_text[1:-1]}" if self.found_text else ""
        return ("it does not run " if neg else "it only runs ") + self.when_text + tail


class Fallback:
    """A check of a kind this module does not know: the node's own text, less the engine's judged-on note."""

    def __init__(self, node: dict):
        self.node = node
        self.verdict = node.get("verdict")
        self.text = clip(strip_judged(str(node.get("detail") or node.get("kind") or "a check")), 120)
        self.ran = ""

    def must(self, neg):
        return f"{'This must not hold: ' if neg else ''}{self.text}."

    def statement(self, neg):
        return f"{'Not: ' if neg else ''}{self.text}."

    def found(self):
        return ""

    def why_unmet(self, neg):
        reason = clip(str(self.node.get("reason") or ""), 120)
        if self.verdict == "unknown":
            return f"{self.text} could not be read: {reason or 'no reason was given'}"
        return f"{self.text} did not hold" if not neg else f"{self.text} held, and it must not"


def _md(text) -> str:
    match = re.fullmatch(r"(\d\d)-(\d\d)", str(text))
    return f"{int(match.group(2))} {MONTH_FULL[int(match.group(1)) - 1]}" if match else clip(str(text), 20)


def _leaf(node: dict):
    """The words for one check. A node of a kind or shape this module does not know (`_Odd`) is worded from its own
    text; any other fault is the caller's to report, never swallowed here."""
    try:
        return Leaf(node)
    except _Odd:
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

    def direct(self, mark: int, depth: int) -> list:
        """The rows added since `mark` that are the direct checks of a group at `depth`."""
        return [c for c in self.out[mark:] if c["depth"] == depth + 1]

    # -- a check that must hold, in a context where every check must (the top, an `all`): "must" sentences, flattened
    def need(self, node: dict, depth: int) -> None:
        kind = node.get("kind")
        if kind == "all":
            for kid in _kids(node):
                self.need(kid, depth)
        elif kind == "any":
            head = self.add(HEAD_ANY, "", MET.get(node.get("verdict"), "unknown"), depth)
            self.group_any(node, head, depth)
        elif kind == "not" and len(_kids(node)) == 1:
            self.forbid(_kids(node)[0], node, depth, flat=True)
        else:
            leaf = _leaf(node)
            met = MET.get(node.get("verdict"), "unknown")
            self.add(leaf.must(False), leaf.found(), met, depth, leaf.why_unmet(False), leaf.ran)

    @staticmethod
    def lead(rows: list, limit: int = 2) -> str:
        """The whys of a group's checks that did not do their part, the first few, and how many more there were."""
        wanted = [r["_why"] for r in rows if r["_why"]]
        text = "; ".join(wanted[:limit])
        return text + (f"; and {len(wanted) - limit} more" if len(wanted) > limit else "")

    def settle(self, head: dict, rows: list, none_met: str) -> None:
        """Give a group's header the phrase and the why that its own checks give."""
        held = next((c for c in rows if c["met"] == "yes"), None)
        head["_phrase"] = held["_phrase"] if held and head["text"] == HEAD_ANY else ""
        if head["met"] == "no":
            if head["text"] == HEAD_ANY:
                head["_why"] = none_met + self.lead(rows)
            else:
                head["_why"] = next((c["_why"] for c in rows if c["met"] == "no" and c["_why"]), "")
        elif head["met"] == "unknown":
            head["_why"] = next((c["_why"] for c in rows if c["met"] == "unknown" and c["_why"]), "")

    def group_any(self, node, head, depth) -> None:
        mark = len(self.out)
        for kid in _kids(node):
            self.statement(kid, depth + 1)
        self.settle(head, self.direct(mark, depth), "none of these were met: ")

    def forbid(self, child: dict, notnode: dict, depth: int, flat: bool) -> None:
        """`not` over `child`: the not holds when the child does not. `flat` says every check around it must hold, so a
        list of "must not" lines can stand at this depth; otherwise (an either/or group) they stay under one header."""
        met = MET.get(notnode.get("verdict"), "unknown")
        kind = child.get("kind")
        if kind == "not" and len(_kids(child)) == 1:
            (self.need if flat else self.statement)(_kids(child)[0], depth)
        elif kind == "any" and _kids(child):
            leaves = [_leaf(k) for k in _kids(child)]
            same = all(isinstance(x, Leaf) and x.equals_text is not None and x.subject == leaves[0].subject
                       and x.node.get("kind") == leaves[0].node.get("kind") and not _kids(x.node) for x in leaves)
            if same:
                self.merged_line(leaves, met, depth)
            elif flat:  # each of these must not be so: one line each, at this depth, no header
                for kid in _kids(child):
                    self.forbid_one(kid, depth)
            else:  # an alternative that is itself "none of these": one group line, its checks one level in
                head = self.add(HEAD_HOLD, "", met, depth)
                mark = len(self.out)
                for kid in _kids(child):
                    self.forbid_one(kid, depth + 1)
                self.settle(head, self.direct(mark, depth), "")
        elif kind == "all" and _kids(child):
            head = self.add(HEAD_ANY, "", met, depth)
            mark = len(self.out)
            for kid in _kids(child):
                self.statement({"kind": "not", "verdict": _negate(kid.get("verdict")), "children": [kid]}, depth + 1)
            self.settle(head, self.direct(mark, depth), "all of these held, and at least one must not: ")
        else:
            leaf = _leaf(child)
            self.add(leaf.must(True), leaf.found(), met, depth,
                     leaf.why_unmet(True) if met != "unknown" else leaf.why_unmet(False), leaf.ran)

    def merged_line(self, leaves: list, met: str, depth: int) -> None:
        """"X must not be A, B or C": several equals checks of one value, none of which may hold."""
        targets = _join_or([x.equals_text for x in leaves], values=True)
        shown = next((x for x in leaves if x.verdict == "true"), None) or next(
            (x for x in leaves if x.verdict == "unknown"), None) or next((x for x in leaves if x.found_text), leaves[0])
        if met == "unknown":
            why = shown.why_unmet(False)
        elif shown.value is not None:
            why = f"{shown.name} was {shown.value}, and it must not be"
        else:
            why = shown.why_unmet(True)
        self.add(f"{leaves[0].subject} must not be {targets}.", shown.found(), met, depth, why, shown.ran)

    def forbid_one(self, kid: dict, depth: int) -> None:
        """One child of a `not` over an `any`: it must not hold, so it is met when the child did not."""
        if kid.get("kind") in ("any", "all", "not"):
            self.forbid(kid, {"kind": "not", "verdict": _negate(kid.get("verdict"))}, depth, flat=True)
            return
        leaf = _leaf(kid)
        met = MET.get(_negate(kid.get("verdict")), "unknown")
        self.add(leaf.must(True), leaf.found(), met, depth,
                 leaf.why_unmet(True) if met != "unknown" else leaf.why_unmet(False), leaf.ran)

    # -- a check inside an either/or group: stated as a fact, marked by whether it held
    def statement(self, node: dict, depth: int) -> None:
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
            self.settle(head, self.direct(mark, depth), "")
        elif kind == "not" and len(_kids(node)) == 1:
            child = _kids(node)[0]
            if child.get("kind") in ("any", "all", "not"):
                self.forbid(child, node, depth, flat=False)
            else:
                leaf = _leaf(child)
                self.add(leaf.statement(True), leaf.found(), met, depth, leaf.why_unmet(True), leaf.ran)
        else:
            leaf = _leaf(node)
            self.add(leaf.statement(False), leaf.found(), met, depth, leaf.why_unmet(False), leaf.ran)


def _negate(verdict) -> str:
    return {"true": "false", "false": "true"}.get(verdict, "unknown")


def _make_why(top: str, reqs: list) -> str:
    """Why, from the checks at the top: the first one that matches the verdict decided the outcome."""
    heads = [r for r in reqs if r["depth"] == 0]
    if top in ("false", "unknown"):
        want = "no" if top == "false" else "unknown"
        row = next((r for r in heads if r["met"] == want), None)
        if row is None:
            return NOT_RECORDED
        return (row["_why"] or row["text"].rstrip(".")) + "."
    if not heads:
        return NO_CHECKS
    phrases = [r["_phrase"] for r in heads]
    if len(heads) <= 2 and all(phrases):
        return " and ".join(phrases) + "."
    return "its check was met." if len(heads) == 1 else "both checks were met." if len(heads) == 2 else \
        f"all {len(heads)} checks were met."


def explain_checks(outcome: str, tree, fault: Optional[list] = None) -> tuple:
    """(why, requirements) for a run with this outcome and condition tree. A fixed sentence for an outcome that is not
    about the checks (skipped, tripped ...) is used whether or not there is a tree. A fault in the wording is not
    turned into a claim: the why says the checks could not be put into words, the requirements are empty, and the
    fault's description is added to `fault` (when given) for the caller to log."""
    fixed = OUTCOME_WHY.get(outcome)
    if not isinstance(tree, dict):
        return (fixed, []) if fixed else (NOT_RECORDED, []) if outcome == "conditions_false" else ("", [])
    try:
        words = _Words()
        words.need(tree, 0)
        reqs = words.out
        why = fixed or _make_why(tree.get("verdict"), reqs)
        public = [{"text": clip(r["text"]), "found": clip(r["found"]), "met": r["met"], "depth": min(r["depth"], 8)}
                  for r in reqs[:MAX_REQUIREMENTS]]
        if len(reqs) > MAX_REQUIREMENTS:
            public.append({"text": f"{len(reqs) - MAX_REQUIREMENTS} more checks are not shown.", "found": "",
                           "met": "none", "depth": 0})
        return clip(why, 400), public
    except Exception as exc:  # a fault in the wording: say so, never claim anything about the checks
        if fault is not None:
            fault.append(f"{type(exc).__name__}: {exc}")
        return fixed or FAULT_WHY, []


# -- what set a run off ---------------------------------------------------------------------------------------------------


def started_by(fired_by, spec: Optional[dict]) -> str:
    """What set the run off, in words without ids: "the 22:00 time", "the 5m timer", "Dishwasher Connect operationState
    changed to Run", "... stayed at Run for 5m". Empty when it cannot be put in words cleanly (an engine trace, a
    trigger whose name is not known): the page then shows the older trigger text."""
    try:
        if not isinstance(fired_by, dict):
            return ""
        kind = fired_by.get("kind")
        if kind == "time":
            when = fired_by.get("time")
            return f"the {when} time" if isinstance(when, str) and when else ""
        if kind == "interval":
            every = fired_by.get("every")
            return f"the {every} timer" if isinstance(every, str) and every else ""
        if kind not in ("device", "variable"):
            return ""
        item, index = None, fired_by.get("when_index")
        if spec and isinstance(index, int) and not isinstance(index, bool) and 0 <= index < len(spec.get("when", [])):
            item = spec["when"][index]
        ref = (item or {}).get(kind)
        if not isinstance(ref, dict) or not isinstance(ref.get("name"), str):
            return ""
        subject = f"{clip(ref['name'], 80)} {clip(item.get('state', ''), 60)}".strip() if kind == "device" else clip(ref["name"], 80)
        if "held_for" in fired_by and "value" in fired_by:
            return f"{subject} stayed at {plain_value(fired_by['value'])} for {fired_by['held_for']}"
        if "new" in fired_by:
            return f"{subject} changed to {plain_value(fired_by['new'])}"
        return ""
    except Exception:
        return ""
