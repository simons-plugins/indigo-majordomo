"""Plain-English descriptions of a spec's steps, triggers and conditions, by fixed code (pure, no `indigo`).

`describe_step` is the one wording of a step, used in full by `explain` (with ids, so an agent can check them) and in
brief here (names only). `summarise` makes the one-line summary of a whole rule that shows on the rule's Indigo
device, in the `list` and `get` actions and later on the dashboard. No model is involved: the same spec always gives
the same line.
"""

from typing import Any

MAX_SUMMARY = 200
MIN_HEAD = 40  # the part that says when keeps at least this much, so the line still says when
_ECHO = 200
_DAYS = {"mon": "Mon", "tue": "Tue", "wed": "Wed", "thu": "Thu", "fri": "Fri", "sat": "Sat", "sun": "Sun"}
_MONTHS = {"jan": "Jan", "feb": "Feb", "mar": "Mar", "apr": "Apr", "may": "May", "jun": "Jun", "jul": "Jul",
           "aug": "Aug", "sep": "Sep", "oct": "Oct", "nov": "Nov", "dec": "Dec"}


def _clip(text: str, limit: int = _ECHO) -> str:
    return text if len(text) <= limit else text[:limit] + "..."


def _name(ref: dict, brief: bool) -> str:
    return ref["name"] if brief else f"{ref['name']!r} ({ref['id']})"


def describe_step(step: dict, brief: bool = False) -> tuple:
    """(kind, a sentence saying what the step does). Nothing is run. `brief` leaves out ids and quotes."""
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
        if brief:
            return "plugin_action", f"run action {a['action_id']} of plugin {a['plugin_id']}"
        on = f" on device {_name(a['device'], False)}" if "device" in a else ""
        props = f", with {len(a['props'])} prop{'s' if len(a['props']) != 1 else ''}" if a.get("props") else ""
        return "plugin_action", (f"ask plugin {a['plugin_id']!r} to run its action {a['action_id']!r}{on}{props} "
                                 "(Indigo does not say whether it acted)")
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
    subject = (f"{item['device']['name']} {item['state']}" if "device" in item
               else f"variable {item['variable']['name']}")
    if "changes" in item:
        text = f"{subject} changes"
    else:
        op = next(k for k in _WHEN_PHRASE if k in item)
        text = f"{subject} {_WHEN_PHRASE[op].format(_value(item[op]))}"
    return f"when {text}" + (f" for {item['for']}" if "for" in item else "")


_IF_PHRASE = {"equals": "is {}", "above": "is above {}", "below": "is below {}", "at_least": "is at least {}",
              "at_most": "is at most {}"}


def _calendar(cal: dict) -> str:
    parts = []
    if "weekday" in cal:
        days = cal["weekday"]
        parts.append("on " + (days[0] if len(days) == 1 and days[0] in ("weekdays", "weekends")
                              else ", ".join(_DAYS.get(d, d) for d in days)))
    if "monthday" in cal:
        days = [("the last day" if d == "last" else str(d)) for d in cal["monthday"]]
        parts.append("on day " + ", ".join(days) + " of the month")
    if "month" in cal:
        parts.append("in " + ", ".join(_MONTHS[m] for m in cal["month"]))
    if "between" in cal:
        parts.append(f"between {_md(cal['between']['from'])} and {_md(cal['between']['to'])}")
    return " ".join(parts)


def _md(text: str) -> str:
    return f"{int(text[3:])} {list(_MONTHS.values())[int(text[:2]) - 1]}"


def _condition(item: dict) -> str:
    if "calendar" in item:
        return _calendar(item["calendar"])
    if "any" in item:
        return "(" + " or ".join(_condition(i) for i in item["any"]) + ")"
    if "all" in item:
        return "(" + " and ".join(_condition(i) for i in item["all"]) + ")"
    if "not" in item:
        return "not " + _condition(item["not"])
    if "sun" in item:
        return f"the sun is {item['sun']}"
    if "after" in item or "before" in item:
        if "after" in item and "before" in item:
            return f"it is between {item['after']} and {item['before']}"
        return f"it is after {item['after']}" if "after" in item else f"it is before {item['before']}"
    subject = (f"{item['device']['name']} {item['state']}" if "device" in item
               else f"variable {item['variable']['name']}")
    op = next(k for k in _IF_PHRASE if k in item)
    return f"{subject} {_IF_PHRASE[op].format(_value(item[op]))}"


def _join(parts: list, last: str) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + f" {last} " + parts[-1]


def _step_phrases(steps: list) -> list:
    """The brief step texts, with a run of the same turn on, off or toggle written once: `turn off A and B`."""
    out: list = []
    previous = None  # (how, [names]) of the turn run being built
    for step in steps:
        if "turn" in step:
            if previous and previous[0] == step["turn"]:
                previous[1].append(step["device"]["name"])
                out[-1] = f"{'toggle' if step['turn'] == 'toggle' else 'turn ' + step['turn']} " \
                          + _join(previous[1], "and")
                continue
            previous = (step["turn"], [step["device"]["name"]])
        else:
            previous = None
        out.append(describe_step(step, brief=True)[1])
    return out


def summarise(spec: dict) -> str:
    """One line for a valid spec: when it acts, under which conditions, and what it does. At most MAX_SUMMARY
    characters. What it does is what a person approves, so when the line is too long it is the part that says when that
    is cut (and ends in `...`), and only a list of steps too long for the whole line is itself cut (also ending `...`).
    Example: `At 09:00 on weekdays: turn off Kitchen lights and Hall lights.` With several triggers a calendar is written
    `, only on weekends` so it reads as applying to all of them."""
    whens = " or ".join(_when(w) for w in spec["when"])
    plain, calendars = [], []
    for item in spec.get("if", []):
        (calendars if "calendar" in item else plain).append(_condition(item))
    head = whens[:1].upper() + whens[1:]
    if calendars:
        head += (", only " if len(spec["when"]) > 1 else " ") + " and ".join(calendars)
    if plain:
        head += ", if " + " and ".join(plain)
    steps = _join(_step_phrases(spec["then"]), "and")
    line = f"{head}: {steps}."
    if len(line) <= MAX_SUMMARY:
        return line
    room = max(MIN_HEAD, MAX_SUMMARY - len(steps) - 3)  # ": " and "."
    if len(head) > room:
        head = head[:room - 3].rstrip() + "..."
    line = f"{head}: {steps}."
    if len(line) > MAX_SUMMARY:
        line = f"{head}: {steps[:MAX_SUMMARY - len(head) - 6].rstrip()}...."
    return line
