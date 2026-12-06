"""Reference validation: do the devices, variables and action groups a spec names exist?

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

from spec_validation import Problem

NOT_FOUND = "not_found"
NAME_MISMATCH = "name_mismatch"
UNKNOWN_STATE = "unknown_state"
LOOKUP_FAILED = "lookup_failed"


class ReferenceNotFound(Exception):
    """The resolver looked and there is no such object."""


class LookupFailed(Exception):
    """The lookup itself failed; whether the object exists is unknown."""


@dataclass(frozen=True)
class DeviceInfo:
    name: str
    state_ids: frozenset


class Resolver(Protocol):
    """What reference validation needs from Indigo. Each method raises
    `ReferenceNotFound` for "no such object" and `LookupFailed` when it cannot
    tell (any other exception is a bug and is not swallowed)."""

    def get_device(self, device_id: int) -> DeviceInfo: ...

    def get_variable_name(self, variable_id: int) -> str: ...

    def get_action_group_name(self, action_group_id: int) -> str: ...


def check_references(spec: dict, resolver: Resolver, check_names: bool = True) -> list:
    """Return problems for every reference in an already structurally valid spec.

    `check_names` should be True at apply time, when a differing name means the
    author picked the wrong object; at run time the id alone is authoritative.
    """
    problems: list = []
    for path, kind, ref, state in _references(spec):
        label = {"device": "device", "variable": "variable", "action_group": "action group"}[kind]
        try:
            if kind == "device":
                info = resolver.get_device(ref["id"])
                actual, state_ids = info.name, info.state_ids
            elif kind == "variable":
                actual, state_ids = resolver.get_variable_name(ref["id"]), None
            else:
                actual, state_ids = resolver.get_action_group_name(ref["id"]), None
        except ReferenceNotFound:
            problems.append(Problem(path, f"no {label} with id {ref['id']} exists in Indigo; "
                                          f"look up the right id for {ref['name']!r} (it may be unpublished or deleted)", NOT_FOUND))
            continue
        except LookupFailed as exc:
            problems.append(Problem(path, f"could not check this {label} reference (id {ref['id']}): the lookup failed "
                                          f"({exc}). This does not mean it is missing; fix the cause and validate again", LOOKUP_FAILED))
            continue
        if check_names and actual != ref["name"]:
            problems.append(Problem(path, f"{label} id {ref['id']} is named {actual!r} in Indigo but the spec says "
                                          f"{ref['name']!r}; check you picked the right {label}", NAME_MISMATCH))
        if state is not None and state not in state_ids:
            problems.append(Problem(_parent(path) + ".state",
                                    f"{label} {actual!r} (id {ref['id']}) has no state {state!r}; "
                                    f"its states are: {', '.join(sorted(state_ids)) or '(none)'}", UNKNOWN_STATE))
    return problems


def _parent(path: str) -> str:
    return path.rsplit(".", 1)[0]


def _references(spec: dict) -> Iterable:
    """Yield (path, kind, ref, state_or_None) for every reference, in document order."""
    for i, item in enumerate(spec.get("when", [])):
        yield from _item_refs(item, f"when[{i}]")
    for i, item in enumerate(spec.get("if", [])):
        yield from _condition_refs(item, f"if[{i}]")
    for i, step in enumerate(spec.get("then", [])):
        path = f"then[{i}]"
        if "device" in step:
            yield f"{path}.device", "device", step["device"], None
        elif "variable" in step:
            yield f"{path}.variable", "variable", step["variable"], None
        elif "action_group" in step:
            yield f"{path}.action_group", "action_group", step["action_group"], None
        elif "plugin_action" in step and "device" in step["plugin_action"]:
            yield f"{path}.plugin_action.device", "device", step["plugin_action"]["device"], None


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
