"""Reference validation: do the devices, variables, action groups, plugin actions and notify routes a spec names exist?

Pure Python, no `indigo`. The caller supplies a resolver (see `Resolver`); a
later slice implements it against Indigo. The two ways a lookup can end are
kept apart on purpose (CONTRIBUTING.md, "Failing honestly"):

* `ReferenceNotFound`: the object definitely does not exist.
* `LookupFailed`: the lookup itself broke, so nothing is known.

A failed lookup is reported as "could not be checked"; it is never treated as
valid and never reported as "does not exist".
"""

from dataclasses import dataclass
from typing import Iterable, Protocol

from spec_validation import Problem, validate_spec

NOT_FOUND = "not_found"
NAME_MISMATCH = "name_mismatch"
UNKNOWN_STATE = "unknown_state"
LOOKUP_FAILED = "lookup_failed"
UNSUPPORTED = "unsupported"
FORBIDDEN = "forbidden"


class ReferenceNotFound(Exception):
    """The resolver looked and there is no such object."""


class LookupFailed(Exception):
    """The lookup itself failed; whether the object exists is unknown."""


class Unsupported(Exception):
    """The device exists but cannot do what the step asks (its message says why)."""


@dataclass(frozen=True)
class DeviceInfo:
    """A device as the resolver sees it: its name and the ids of its states."""

    name: str
    state_ids: frozenset
    automation: str = ""  # the automation id when this is a Majordomo automation device, else empty

    def __post_init__(self) -> None:
        if not isinstance(self.name, str):
            raise TypeError(f"DeviceInfo.name must be a str, got {self.name!r}")
        if not self.name:
            raise ValueError("DeviceInfo.name must not be empty")
        if isinstance(self.state_ids, (str, bytes)):
            raise TypeError(f"DeviceInfo.state_ids must be a collection of state ids, not the single string "
                            f"{self.state_ids!r}")
        try:
            states = frozenset(self.state_ids)
        except TypeError:
            raise TypeError(f"DeviceInfo.state_ids must be an iterable of state ids, got {self.state_ids!r}") from None
        object.__setattr__(self, "state_ids", states)


class Resolver(Protocol):
    """What reference validation needs from Indigo.

    Each method raises `ReferenceNotFound` for "no such object" and
    `LookupFailed` when it cannot tell (any other exception is a bug and is not
    swallowed). A wrong return type is also a bug: it raises `TypeError` rather
    than reading as "exists".

    `get_device` raises `LookupFailed` when the device's details, including its
    states, could not be read. An empty `state_ids` means the device truly has
    no states, so any state a spec names on it is reported as unknown.

    `check_plugin_action` and `check_notify_route` return None when the plugin
    action or notify route exists.

    `check_device_step(device_id, step_kind)` returns None when the device can
    do what the step asks. `step_kind` is `turn`, `brightness`, `heat_setpoint`
    or `cool_setpoint`. It raises `Unsupported` when it cannot, `ReferenceNotFound`
    when the device is gone and `LookupFailed` when it cannot tell.
    """

    def get_device(self, device_id: int) -> DeviceInfo: ...

    def get_variable_name(self, variable_id: int) -> str: ...

    def get_action_group_name(self, action_group_id: int) -> str: ...

    def check_plugin_action(self, plugin_id: str, action_id: str) -> None: ...

    def check_notify_route(self, route: str) -> None: ...

    def check_device_step(self, device_id: int, step_kind: str) -> None: ...


def _reason(exc: Exception) -> str:
    return str(exc).strip() or "no reason given"


def _wrong_type(method: str, arg, value, wanted: str) -> TypeError:
    return TypeError(f"resolver.{method}({arg!r}) returned {value!r}, not {wanted}; "
                     "a resolver must raise ReferenceNotFound or LookupFailed instead of returning a non-answer")


def _lookup(resolver: Resolver, kind: str, ref_id: int):
    """Return (actual name, state ids or None); raises ReferenceNotFound / LookupFailed / TypeError."""
    if kind == "device":
        info = resolver.get_device(ref_id)
        if not isinstance(info, DeviceInfo):
            raise _wrong_type("get_device", ref_id, info, "a DeviceInfo")
        return info.name, info.state_ids, info.automation
    method = "get_variable_name" if kind == "variable" else "get_action_group_name"
    name = getattr(resolver, method)(ref_id)
    if not isinstance(name, str):
        raise _wrong_type(method, ref_id, name, "a str")
    return name, None, ""


def _check_existence(problems: list, path: str, what: str, call) -> None:
    """Run an existence check that returns None; report not found / lookup failed."""
    try:
        call()
    except ReferenceNotFound:
        problems.append(Problem(path, f"no {what} exists in Indigo; check the spelling, or that it is installed "
                                      "and enabled", NOT_FOUND))
    except LookupFailed as exc:
        problems.append(Problem(path, f"could not check this {what}: the lookup failed ({_reason(exc)}). "
                                      "This does not mean it is missing; fix the cause and validate again",
                                LOOKUP_FAILED))


def check_references(spec: dict, resolver: Resolver, check_names: bool = True) -> list:
    """Return problems for every reference in a structurally valid spec.

    Raises ValueError if the spec is not structurally valid (a caller bug: run
    `validate_spec` first). A wrong resolver return type raises TypeError.

    `check_names` should be True at apply time, when a differing name means the
    author picked the wrong object; at run time the id alone is authoritative.
    Plugin actions and notify routes are checked either way.
    """
    structural = validate_spec(spec)
    if structural:
        raise ValueError(f"check_references needs a structurally valid spec, but validate_spec reported "
                         f"{len(structural)} problem(s); the first is: {structural[0]}")
    problems: list = []
    unusable = set()  # paths of references that were not found or could not be looked up
    for path, kind, ref, state in _references(spec):
        if kind == "plugin_action":
            _check_existence(problems, path, f"action {ref['action_id']!r} of plugin {ref['plugin_id']!r}",
                             lambda ref=ref: resolver.check_plugin_action(ref["plugin_id"], ref["action_id"]))
            continue
        if kind == "notify_route":
            _check_existence(problems, path, f"notify route {ref!r}", lambda ref=ref: resolver.check_notify_route(ref))
            continue
        label = {"device": "device", "variable": "variable", "action_group": "action group"}[kind]
        try:
            actual, state_ids, automation = _lookup(resolver, kind, ref["id"])
        except ReferenceNotFound:
            problems.append(Problem(path, f"no {label} with id {ref['id']} exists in Indigo; look up the right id "
                                          f"for {ref['name']!r} (it may be unpublished or deleted)", NOT_FOUND))
            unusable.add(path)
            continue
        except LookupFailed as exc:
            problems.append(Problem(path, f"could not check this {label} reference (id {ref['id']}): the lookup "
                                          f"failed ({_reason(exc)}). This does not mean it is missing; fix the "
                                          "cause and validate again", LOOKUP_FAILED))
            unusable.add(path)
            continue
        if automation and kind == "device":
            problems.extend(_automation_device(path, ref, actual, automation, spec["id"]))
        if check_names and actual != ref["name"]:
            problems.append(Problem(path, f"{label} id {ref['id']} is named {actual!r} in Indigo but the spec says "
                                          f"{ref['name']!r}; check you picked the right {label}", NAME_MISMATCH))
        if state is not None and state not in state_ids:
            problems.append(Problem(_parent(path) + ".state",
                                    f"{label} {actual!r} (id {ref['id']}) has no state {state!r}; "
                                    f"its states are: {', '.join(sorted(state_ids)) or '(none)'}", UNKNOWN_STATE))
    problems.extend(_check_device_steps(spec, resolver, unusable))
    return problems


def _automation_device(path: str, ref: dict, actual: str, automation: str, own_id: str) -> list:
    """A rule must not switch a Majordomo automation device (its own or another's: that bypasses the switch and the
    runaway breaker) and must not watch its own (its run states change on every run, so it would fire itself). Watching
    another rule's device in `when` or `if` is allowed."""
    if path.startswith("then["):
        return [Problem(path, f"device {actual!r} (id {ref['id']}) is a Majordomo automation device: a rule may not "
                              "act on one (that would bypass the on/off switch and the runaway breaker). Watch it in "
                              "when or if instead", FORBIDDEN)]
    if automation == own_id:
        return [Problem(path, f"device {actual!r} (id {ref['id']}) is this rule's own device: a rule may not watch "
                              "its own device (its run states change every time it runs, so it would fire itself)",
                        FORBIDDEN)]
    return []


def _check_device_steps(spec: dict, resolver: Resolver, unusable: set) -> list:
    """Can each device a step acts on do what the step asks? Devices already reported are not asked again."""
    found: list = []
    for i, step in enumerate(spec.get("then", [])):
        kind = next((k for k in ("turn", "brightness", "heat_setpoint", "cool_setpoint") if k in step), None)
        if kind is None or "device" not in step or f"then[{i}].device" in unusable:
            continue
        path, device = f"then[{i}]", step["device"]
        try:
            resolver.check_device_step(device["id"], kind)
        except Unsupported as exc:
            found.append(Problem(path, f"device {device['name']!r} (id {device['id']}) cannot do this step: "
                                       f"{_reason(exc)}", UNSUPPORTED))
        except ReferenceNotFound:
            found.append(Problem(path, f"no device with id {device['id']} exists in Indigo", NOT_FOUND))
        except LookupFailed as exc:
            found.append(Problem(path, f"could not check whether device {device['id']} supports this step: the "
                                       f"lookup failed ({_reason(exc)}). This does not mean it is unsupported; fix "
                                       "the cause and validate again", LOOKUP_FAILED))
    return found


def _parent(path: str) -> str:
    return path.rsplit(".", 1)[0]


def _references(spec: dict) -> Iterable:
    """Yield (path, kind, ref, state_or_None) for every reference, in document order.

    `kind` is device, variable, action_group, plugin_action (ref is the
    plugin_action object) or notify_route (ref is the route name).
    """
    for i, item in enumerate(spec.get("when", [])):
        yield from _item_refs(item, f"when[{i}]")
    for i, item in enumerate(spec.get("if", [])):
        yield from _condition_refs(item, f"if[{i}]")
    for i, item in enumerate(spec.get("unless", [])):
        yield from _condition_refs(item, f"unless[{i}]")
    for i, step in enumerate(spec.get("then", [])):
        path = f"then[{i}]"
        if "device" in step:
            yield f"{path}.device", "device", step["device"], None
        elif "variable" in step:
            yield f"{path}.variable", "variable", step["variable"], None
        elif "action_group" in step:
            yield f"{path}.action_group", "action_group", step["action_group"], None
        elif "plugin_action" in step:
            action = step["plugin_action"]
            yield f"{path}.plugin_action", "plugin_action", action, None
            if "device" in action:
                yield f"{path}.plugin_action.device", "device", action["device"], None
        elif "notify" in step and "via" in step["notify"]:
            via = step["notify"]["via"]
            if isinstance(via, list):
                for j, route in enumerate(via):
                    yield f"{path}.notify.via[{j}]", "notify_route", route, None
            else:
                yield f"{path}.notify.via", "notify_route", via, None


def _item_refs(item: dict, path: str) -> Iterable:
    if "device" in item:
        yield f"{path}.device", "device", item["device"], item["state"]
    elif "variable" in item:
        yield f"{path}.variable", "variable", item["variable"], None


def _condition_refs(item: dict, path: str) -> Iterable:
    for key in ("any", "all"):
        if key in item:
            for i, sub in enumerate(item[key]):
                yield from _condition_refs(sub, f"{path}.{key}[{i}]")
            return
    if "not" in item:
        yield from _condition_refs(item["not"], f"{path}.not")
    else:
        yield from _item_refs(item, path)
