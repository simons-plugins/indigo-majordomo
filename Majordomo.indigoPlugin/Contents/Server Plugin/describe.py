"""Plain-English descriptions of a spec's steps, triggers and conditions, by fixed code (pure, no `indigo`).

`describe_step` is the one wording of a step, used in full by `explain` (with ids, so an agent can check them) and in
brief here (names only). `summarise` makes the one-line summary of a whole rule that shows on the rule's Indigo
device, in the `list` and `get` actions and later on the dashboard. No model is involved: the same spec always gives
the same line.
"""

import json
from typing import Any

MAX_SUMMARY = 200
MAX_LEAD = 1000  # characters of the generated lead sentence, on the dashboard and in the write replies
MIN_HEAD = 40  # the part that says when keeps at least this much, so the line still says when
_ECHO = 200
_DAYS = {"mon": "Mon", "tue": "Tue", "wed": "Wed", "thu": "Thu", "fri": "Fri", "sat": "Sat", "sun": "Sun"}
_MONTHS = {"jan": "Jan", "feb": "Feb", "mar": "Mar", "apr": "Apr", "may": "May", "jun": "Jun", "jul": "Jul",
           "aug": "Aug", "sep": "Sep", "oct": "Oct", "nov": "Nov", "dec": "Dec"}


def _clip(text: str, limit: int = _ECHO) -> str:
    return text if len(text) <= limit else text[:limit] + "..."


def _shown_name(ref: dict) -> str:
    """The name a reference carries; a reference without one is shown as its id, never left out."""
    return ref.get("name") or f"id {ref.get('id', '?')}"


def _name(ref: dict, brief: bool) -> str:
    if not ref.get("name"):
        return _shown_name(ref)
    return ref["name"] if brief else f"{ref['name']!r} ({ref['id']})"


def _names_of(names, plugin_id: str, action_id: str) -> tuple:
    """What the lookup says, or no names when there is none or it fails: the names are only a nicety, and a lookup
    that raises must never stop a rule from loading or a step from being described."""
    if names is None:
        return "", ""
    try:
        plugin_name, action_name = names(plugin_id, action_id)
        return plugin_name or "", action_name or ""
    except Exception:  # a broken lookup is the same as an unknown name
        return "", ""


SETTING_VALUE_MAX = 120  # characters of one setting's value in a sentence
SETTINGS_BUDGET = 300  # characters of one step's settings list; the rest are counted, so later steps still fit


def _cut(text: str, limit: int, close: str = "") -> str:
    """`text` cut to `limit` characters ending `…` (then `close`, the quote that keeps it reading as a clipped value)."""
    return text if len(text) <= limit else text[:limit - 1 - len(close)] + "\u2026" + close


def _setting_value(value: Any) -> str:
    """One plugin action setting's value as the sentence states it: text quoted, true/false, numbers as they are, a
    list or object as compact JSON. A long one ends `…` (a text keeps its closing quote)."""
    if isinstance(value, (dict, list)):
        try:
            return _cut(json.dumps(value, separators=(",", ":"), ensure_ascii=False), SETTING_VALUE_MAX)
        except (TypeError, ValueError):
            return _cut(repr(value), SETTING_VALUE_MAX)
    if value is None:
        return "null"
    if isinstance(value, str):
        shown = repr(value)
        return _cut(shown, SETTING_VALUE_MAX, shown[0])
    return _cut(_value(value), SETTING_VALUE_MAX)


def _settings(props: Any) -> str:
    """` with settings (title 'x', body 'y')`: a plugin action's settings by name, in the spec's order, in brackets so
    they cannot be read as the next step. They stop at SETTINGS_BUDGET characters and the rest are counted
    (`, and 3 more settings`), so one step cannot push the steps after it out of the sentence."""
    if not props:
        return ""
    if not isinstance(props, dict):  # validation refuses this; say what is there rather than a count of it
        return f" with settings ({_setting_value(props)})"
    items = [f"{k} {_setting_value(v)}" for k, v in props.items()]
    kept, used = [], 0
    for item in items:
        cost = len(item) + (2 if kept else 0)
        if kept and used + cost > SETTINGS_BUDGET:
            break
        kept.append(item)
        used += cost
    left = len(items) - len(kept)
    more = f", and {left} more setting{'s' if left != 1 else ''}" if left else ""
    return f" with settings ({', '.join(kept)}{more})"


def describe_step(step: dict, brief: bool = False, names=None, settings: bool = False) -> tuple:
    """(kind, a sentence saying what the step does). Nothing is run. `brief` leaves out ids and quotes. `names` is
    an optional `(plugin id, action id) -> (the plugin's display name, the action's name)`, either empty, for a
    plugin action's step; without it the step is worded with the ids alone. A plugin action's settings are stated by
    name and value when not `brief` or when `settings` is set; a brief step without `settings` (the one-line
    summary, whose length is limited) says only how many there are."""
    if "delay" in step:
        return "delay", (f"wait {step['delay']}" if brief
                         else f"wait {step['delay']}, then carry on with the steps after it")
    if "log" in step:
        return "log", ("write to the log" if brief else f"write {_clip(repr(step['log']))} to the Indigo event log")
    if "notify" in step:
        n = step["notify"]
        if brief:
            return "notify", "send a notification"
        via = n.get("via", "log")
        routes = ", ".join(via) if isinstance(via, list) else via
        title = f" with title {_clip(repr(n['title']))}" if n.get("title") else ""
        return "notify", f"notify via {routes}{title}: {_clip(repr(n['message']))}"
    if "plugin_action" in step:
        a = step["plugin_action"]
        plugin_name, action_name = _names_of(names, a["plugin_id"], a["action_id"])
        if brief:
            on = f" on {_shown_name(a['device'])}" if "device" in a else ""
            if a.get("props") and settings:
                on += _settings(a["props"])
            elif a.get("props"):  # the one-line summary has a length limit: how many, the full sentence lists them
                on += f" with {len(a['props'])} setting{'s' if len(a['props']) != 1 else ''}"
            if action_name:
                of = f"({plugin_name})" if plugin_name else f"(plugin {a['plugin_id']})"
                return "plugin_action", f'run "{action_name}" {of}{on}'
            of = plugin_name if plugin_name else f"plugin {a['plugin_id']}"
            return "plugin_action", f"run action {a['action_id']} of {of}{on}"
        on = f" on device {_name(a['device'], False)}" if "device" in a else ""
        props = "," + _settings(a["props"]) if a.get("props") else ""
        plugin_part = f" [{plugin_name}]" if plugin_name else ""
        action_part = f' ["{action_name}"]' if action_name else ""
        return "plugin_action", (f"ask plugin {a['plugin_id']!r}{plugin_part} to run its action "
                                 f"{a['action_id']!r}{action_part}{on}{props} (Indigo does not say whether it acted)")
    if "action_group" in step:
        return "action_group", f"run action group {_name(step['action_group'], brief)}"
    if "turn" in step:
        how = step["turn"]
        if brief:
            return "turn", f"{'toggle' if how == 'toggle' else 'turn ' + how} {_name(step['device'], True)}"
        return "turn", f"{how if how == 'toggle' else 'turn ' + how} device {_name(step['device'], False)}"
    if "brightness" in step:
        if brief:
            return "brightness", f"set {_name(step['device'], True)} to {step['brightness']}%"
        return "brightness", f"set the brightness of device {_name(step['device'], False)} to {step['brightness']}"
    for key, word in (("heat_setpoint", "heat"), ("cool_setpoint", "cool")):
        if key in step:
            if brief:
                return key, f"set the {word} setpoint of {_name(step['device'], True)} to {step[key]}"
            return key, f"set the {word} setpoint of device {_name(step['device'], False)} to {step[key]}"
    if "set" in step:
        shown = _clip(repr(step["set"]))
        return "variable", f"set variable {_name(step['variable'], brief)} to {shown}"
    return "unknown", f"a step of a kind this version cannot describe: {sorted(step)}"


# -- the one-line summary ----------------------------------------------------------------------------------------


def _value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return repr(value) if isinstance(value, str) else str(value)


_WHEN_PHRASE = {"becomes": "becomes {}", "above": "goes above {}", "below": "goes below {}",
                "at_least": "reaches {} or more", "at_most": "falls to {} or less"}


def _when(item: dict) -> str:
    if "time" in item:
        return f"at {item['time']}"
    if "every" in item:
        return f"every {item['every']}"
    subject = (f"{_shown_name(item['device'])} {item['state']}" if "device" in item
               else f"variable {_shown_name(item['variable'])}")
    if "changes" in item:
        text = f"{subject} changes"
    else:
        op = next(k for k in _WHEN_PHRASE if k in item)
        text = f"{subject} {_WHEN_PHRASE[op].format(_value(item[op]))}"
    return f"when {text}" + (f" for {item['for']}" if "for" in item else "")


_IF_PHRASE = {"equals": "is {}", "not_equals": "is not {}", "one_of": "is {}", "not_one_of": "is not {}",
              "above": "is above {}", "below": "is below {}", "at_least": "is at least {}", "at_most": "is at most {}"}
# What a `not` over one comparison says: the comparison turned round. equals and not_equals swap, one_of and
# not_one_of swap, and a number comparison is "is not above 5".
_NEGATED_PHRASE = {"equals": "is not {}", "not_equals": "is {}", "one_of": "is not {}", "not_one_of": "is {}",
                   "above": "is not above {}", "below": "is not below {}", "at_least": "is not at least {}",
                   "at_most": "is not at most {}"}
_LISTS = ("one_of", "not_one_of")


def _calendar(cal: dict) -> str:
    parts = []
    if "weekday" in cal:
        days = cal["weekday"]
        parts.append("on " + (days[0] if len(days) == 1 and days[0] in ("weekdays", "weekends")
                              else ", ".join(_DAYS.get(d, d) for d in days)))
    if "monthday" in cal:
        numbers = [str(d) for d in cal["monthday"] if d != "last"]
        text = ("on day " + ", ".join(numbers)) if numbers else "on"
        if "last" in cal["monthday"]:
            text += (" or the last day" if numbers else " the last day")
        parts.append(text + " of the month")
    if "month" in cal:
        parts.append("in " + ", ".join(_MONTHS[m] for m in cal["month"]))
    if "between" in cal:
        parts.append(f"between {_md(cal['between']['from'])} and {_md(cal['between']['to'])}")
    return " ".join(parts)


def _md(text: str) -> str:
    return f"{int(text[3:])} {list(_MONTHS.values())[int(text[:2]) - 1]}"


def _op_of(item: dict) -> str:
    return next(k for k in _IF_PHRASE if k in item)


def _targets(values: list) -> str:
    """`'A', 'B' or 'C'`: a list of values the way a person says it."""
    shown = [_value(v) for v in values]
    return shown[0] if len(shown) == 1 else ", ".join(shown[:-1]) + f" or {shown[-1]}"


def _subject(item: dict) -> str:
    return (f"{_shown_name(item['device'])} {item['state']}" if "device" in item
            else f"variable {_shown_name(item['variable'])}")


def _comparison(item: dict, phrases: dict) -> str:
    op = _op_of(item)
    return f"{_subject(item)} {phrases[op].format(_targets(item[op]) if op in _LISTS else _value(item[op]))}"


def _alternatives(items: list) -> str:
    """The items of an `any`, as `A or B`. Equals checks on one thing read as one list (`X is 'a', 'b' or 'c'`): it
    is what they mean, and it keeps the subject from being repeated."""
    if len(items) > 1 and all(("device" in i or "variable" in i) and "equals" in i for i in items) \
            and len({_subject(i) for i in items}) == 1:
        return f"{_subject(items[0])} is {_targets([i['equals'] for i in items])}"
    return " or ".join(_condition(i) for i in items)


def _is_not_any(item: dict) -> bool:
    inner = item.get("not") if isinstance(item, dict) else None
    return isinstance(inner, dict) and isinstance(inner.get("any"), list) and bool(inner["any"])


def _is_inverse(item: dict) -> bool:
    """One device-state or variable check by `not_equals` or `not_one_of`: an exception that is such a check is the
    same as the positive condition (`unless X is not 'a'` is `if X is 'a'`; not of any is all of the nots, in the
    engine's logic too), and is worded that way."""
    return isinstance(item, dict) and ("device" in item or "variable" in item) \
        and ("not_equals" in item or "not_one_of" in item)


def _exceptions(spec: dict) -> tuple:
    """(positive conditions, exception items): what the rule does not run for, as the `if` conditions that cancel a
    single inverse check, and the rest to be said as `unless A or B`. They come from `unless` and from a top-level
    `not` over `any` in `if`."""
    items = []
    for item in spec.get("if", []):
        if _is_not_any(item):
            items.extend(item["not"]["any"])
    items.extend(spec.get("unless", []))
    positive = [_comparison(i, _NEGATED_PHRASE) for i in items if _is_inverse(i)]
    return positive, [i for i in items if not _is_inverse(i)]


def _negated(inner: dict, top: bool) -> str:
    """What `not <inner>` says. One check is turned round (`X is not 'a'`); a not over an `any` is `unless A or B` when
    it stands alone at the top of `if`, else `not (A or B)`; a not over a not cancels."""
    if "any" in inner and inner["any"]:
        text = _alternatives(inner["any"])
        return f"unless {text}" if top else f"not ({text})"
    if "all" in inner:
        return "not (" + " and ".join(_condition(i) for i in inner["all"]) + ")"
    if "not" in inner:
        return _condition(inner["not"])
    if "calendar" in inner:
        return "not " + _calendar(inner["calendar"])
    if "sun" in inner:
        return f"the sun is not {inner['sun']}"
    if "after" in inner or "before" in inner:
        if "after" in inner and "before" in inner:
            return f"it is not between {inner['after']} and {inner['before']}"
        return f"it is not after {inner['after']}" if "after" in inner else f"it is not before {inner['before']}"
    return _comparison(inner, _NEGATED_PHRASE)


def _condition(item: dict, top: bool = False) -> str:
    """`top` says the item stands by itself in `if` (or is a member of `unless`), where a `not` over an `any` reads as
    `unless ...`."""
    if "calendar" in item:
        return _calendar(item["calendar"])
    if "any" in item:
        return "(" + " or ".join(_condition(i) for i in item["any"]) + ")"
    if "all" in item:
        return "(" + " and ".join(_condition(i) for i in item["all"]) + ")"
    if "not" in item:
        return _negated(item["not"], top)
    if "sun" in item:
        return f"the sun is {item['sun']}"
    if "after" in item or "before" in item:
        if "after" in item and "before" in item:
            return f"it is between {item['after']} and {item['before']}"
        return f"it is after {item['after']}" if "after" in item else f"it is before {item['before']}"
    return _comparison(item, _IF_PHRASE)


def _join(parts: list, last: str) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + f" {last} " + parts[-1]


def _join_steps(parts: list) -> str:
    """Steps in order. When a phrase already holds an `and` (a run such as `turn off A and B`) they are joined with
    `, then ` so the grouping cannot be misread."""
    if any(" and " in p for p in parts):
        return ", then ".join(parts)
    return _join(parts, "and")


def _step_phrases(steps: list, names=None, settings: bool = False) -> list:
    """[(text, controls, how many steps it stands for)]: the brief step texts, with a run of the same turn on, off or
    toggle written once (`turn off A and B`) and repeated log and notify steps written once (`... (14 times)`), but
    only within the steps between two delays. A delay is always written where it is, never merged.
    A step controls something unless it is a log, a notify or a delay."""
    out: list = []
    previous = None  # (how, [names]) of the turn run being built
    for step in steps:
        controls = not any(k in step for k in ("log", "notify", "delay"))
        if "turn" in step:
            if previous and previous[0] == step["turn"]:
                previous[1].append(_shown_name(step["device"]))
                text = f"{'toggle' if step['turn'] == 'toggle' else 'turn ' + step['turn']} " + _join(previous[1], "and")
                out[-1] = (text, True, out[-1][2] + 1, False)
                continue
            previous = (step["turn"], [_shown_name(step["device"])])
        else:
            previous = None
        out.append((describe_step(step, brief=True, names=names, settings=settings)[1], controls, 1, "delay" in step))
    merged: list = []
    barrier = 0  # a delay is never merged, and nothing merges across one: that would move a step past the wait
    for text, controls, n, delay in out:  # repeated harmless steps become one phrase
        same = None if delay else next((i for i in range(barrier, len(merged))
                                        if not controls and not merged[i][1] and merged[i][3] == text), None)
        if same is None:
            merged.append([text, controls, n, text])
            if delay:
                barrier = len(merged)
        else:
            merged[same][2] += n
    return [((f"{m[3]} ({m[2]} times)" if m[2] > 1 and not m[1] else m[0]), m[1], m[2]) for m in merged]


def _with_more(parts: list, left_out: int) -> str:
    """The kept steps, and when some were left out, `and N more steps` (the kept ones are then joined with commas)."""
    if not left_out:
        return _join_steps(parts)
    sep = ", then " if any(" and " in p for p in parts) else ", "
    return sep.join(parts) + f" and {left_out} more step{'s' if left_out != 1 else ''}"


def _fit_steps(phrases: list, budget: int) -> str:
    """The steps as text within `budget` characters. Steps that control something are kept before any other; what is
    left out is counted (`and 3 more steps`), and a single phrase too long for the budget is cut with `...`."""
    total = sum(p[2] for p in phrases)
    full = _join_steps([p[0] for p in phrases])
    if len(full) <= budget:
        return full
    order = sorted(range(len(phrases)), key=lambda i: (not phrases[i][1], i))  # controlling first, then by position
    kept: list = []
    for i in order:
        trial = sorted(kept + [i])
        shown = sum(phrases[j][2] for j in trial)
        text = _with_more([phrases[j][0] for j in trial], total - shown)
        if len(text) <= budget:
            kept.append(i)
    if not kept:  # not even one phrase fits: cut the first controlling one
        return phrases[order[0]][0][:max(0, budget - 3)].rstrip() + "..."
    kept.sort()
    shown = sum(phrases[j][2] for j in kept)
    return _with_more([phrases[j][0] for j in kept], total - shown)


def _head(spec: dict) -> str:
    """When a rule acts and under which conditions, as the start of a sentence (the part that says what it does is
    separate). With several triggers a calendar is written `, only on weekends` so it reads as applying to all."""
    whens = " or ".join(_when(w) for w in spec["when"])
    plain, calendars = [], []
    for item in spec.get("if", []):
        if "calendar" in item:
            calendars.append(_condition(item))
        elif not _is_not_any(item):  # a `not` over an `any` at the top of `if` is an `unless`, and joins the real one
            plain.append(_condition(item))
    positive, unless = _exceptions(spec)
    plain.extend(positive)
    head = whens[:1].upper() + whens[1:]
    if calendars:
        head += (", only " if len(spec["when"]) > 1 else " ") + " and ".join(calendars)
    if plain:
        head += ", if " + " and ".join(plain)
    if unless:
        head += ", unless " + _alternatives(unless)
    return head


_MODE_SENTENCE = {"restart": " If it fires again while still running, it starts over.",
                  "queue": " If it fires again while still running, the new run waits its turn."}


def lead(spec: dict, names=None, limit: int = 0) -> str:
    """The dashboard's opening sentence for a rule, from its starts, conditions and steps only (never its
    `description`), with no length cap unless `limit` is given (then steps that control something are kept first and
    the rest counted). Example: `At 09:00 on weekdays, it will turn off Kitchen lights and Hall
    lights.` Raises when the spec cannot be described (the caller says so instead of showing nothing)."""
    phrases = _step_phrases(spec["then"], names, settings=True)
    steps = _join_steps([p[0] for p in phrases])
    start, end = f"{_head(spec)}, it will ", "." + _MODE_SENTENCE.get(spec.get("mode"), "")
    if limit and len(start) + len(steps) + len(end) > limit:  # too long: keep the steps that control something first
        steps = _fit_steps(phrases, max(limit - len(start) - len(end), 0))
    return f"{start}{steps}{end}"


def clipped_lead(spec: dict, names=None) -> str:
    """`lead`, cut to MAX_LEAD characters (the last one `…`): the one text the dashboard and the write replies share."""
    text = lead(spec, names, MAX_LEAD)
    return text if len(text) <= MAX_LEAD else text[:MAX_LEAD - 1] + "\u2026"


def _ref_devices(node, out: dict) -> None:
    if isinstance(node, dict):
        ref = node.get("device")
        if isinstance(ref, dict) and isinstance(ref.get("id"), int) and not isinstance(ref.get("id"), bool):
            out[ref["id"]] = _shown_name(ref)
        for key in ("any", "all"):
            children = node.get(key)
            for child in children if isinstance(children, list) else []:
                _ref_devices(child, out)
        if "not" in node:
            _ref_devices(node["not"], out)
        action = node.get("plugin_action")
        if isinstance(action, dict):
            _ref_devices({"device": action.get("device")}, out)


def device_refs(spec: dict) -> dict:
    """{device id: name} of every Indigo device the spec names directly: in a start, a condition (`if` and `unless`,
    also inside any, all and not), a step, or a plugin action's `device`. Devices inside a plugin action's `props`,
    and variables and action
    groups, are not seen."""
    out: dict = {}
    for key in ("when", "if", "unless", "then"):  # a spec not shaped like a rule yields what it can, never an error
        items = spec.get(key) if isinstance(spec, dict) else None
        for item in items if isinstance(items, list) else []:
            _ref_devices(item, out)
    return out


def summarise(spec: dict, names=None) -> str:
    """One line for a valid spec: when it acts, under which conditions, and what it does. At most MAX_SUMMARY
    characters. What it does is what a person approves, so when the line is too long it is the part that says when that
    is cut (and ends in `...`), and only a list of steps too long for the whole line is itself cut (also ending `...`).
    Example: `At 09:00 on weekdays: turn off Kitchen lights and Hall lights.`"""
    head = _head(spec)
    phrases = _step_phrases(spec["then"], names)
    steps = _join_steps([p[0] for p in phrases])
    line = f"{head}: {steps}."
    if len(line) <= MAX_SUMMARY:
        return line
    steps = _fit_steps(phrases, MAX_SUMMARY - min(len(head), MIN_HEAD) - 3)
    room = MAX_SUMMARY - len(steps) - 3  # the part that says when gets what the steps leave, at least MIN_HEAD
    if len(head) > room:
        head = head[:max(room, 4) - 3].rstrip() + "..."
    return f"{head}: {steps}."


def only_if_lines(spec: dict) -> list:
    """One line for each `if` item, then one for the rule's `unless` (`unless A or B`), for the dashboard's full
    description of a rule."""
    lines = [_condition(item, top=True) for item in spec.get("if", []) if not _is_not_any(item)]
    positive, unless = _exceptions(spec)
    lines.extend(positive)
    if unless:
        lines.append("unless " + _alternatives(unless))
    return lines


# The wording of one `when` item, for the dashboard's full description of a rule.
describe_when = _when
