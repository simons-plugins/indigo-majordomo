"""Shared fakes and helpers for the engine tests: no Indigo, no clock, no sleeping."""

import json
import os
from datetime import datetime, timedelta

from engine import Engine
from engine_world import CannotRead

EXAMPLES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "examples")
DEV = {"id": 1, "name": "Sensor"}
VAR = {"id": 2, "name": "flag"}


def at(hour=12, minute=0, second=0, day=7):
    return datetime(2026, 12, day, hour, minute, second)


class FakeWorld:
    """A world with plain dicts. `temp=` and `var=` pre-set device 1 state `temp` and variable 2."""

    def __init__(self, temp=None, var=None):
        self.devices = {}
        self.variables = {}
        if temp is not None:
            self.devices[(1, "temp")] = temp
        if var is not None:
            self.variables[2] = var
        self.sun_error = None
        self.sunrise_at, self.sunset_at = (7, 0), (16, 0)
        self.executed = []
        self.fail_on = {}
        self.on_execute = None
        self.sun_calls = 0

    def read_device_state(self, device_id, state):
        if (device_id, state) not in self.devices:
            raise CannotRead(f"device {device_id} has no readable state {state}")
        return self.devices[(device_id, state)]

    def read_variable(self, variable_id):
        if variable_id not in self.variables:
            raise CannotRead(f"variable {variable_id} does not exist")
        return self.variables[variable_id]

    def sun_times(self, day):
        self.sun_calls += 1
        if self.sun_error:
            raise CannotRead(self.sun_error)
        return (datetime(day.year, day.month, day.day, *self.sunrise_at),
                datetime(day.year, day.month, day.day, *self.sunset_at))

    def execute(self, step):
        label = step.get("log", "step")
        if label in self.fail_on:
            raise RuntimeError(self.fail_on[label])
        self.executed.append(step)
        if self.on_execute:
            self.on_execute(step)
        return f"done {label}"


class ExplodingWorld(FakeWorld):
    """Records every step it is asked to run, then raises. The engine catches Exception, so a test
    must assert `touched == []`: the raise alone proves nothing."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.touched = []

    def execute(self, step):
        self.touched.append(step)
        raise AssertionError(f"a step ran: {step!r}")


def spec(when, then=None, if_=None, **extra):
    data = {"id": "t", "name": "T", "when": when, "then": then or [{"log": "hi"}]}
    if if_ is not None:
        data["if"] = if_
    data.update(extra)
    return data


def temp(**cmp):
    return {"device": DEV, "state": "temp", **cmp}


def leaf(n):
    return {"variable": {"id": n, "name": f"v{n}"}, "equals": "a"}


def engine_with(data, now=None, world=None, switch_of=None):
    """`switch_of(automation_id)` is the rule's Indigo device being on (the default: on)."""
    world = world or FakeWorld()
    engine = Engine(world, switch_of=switch_of)
    engine.load_automation(data, now or at())
    return engine, world


def outcomes(engine, automation_id="t"):
    return [t.outcome for t in engine.traces(automation_id)]


def ran_values(engine, key="new", automation_id="t"):
    """The `fired_by[key]` of every firing that went on to run (not the trigger_unknown notes)."""
    return [t.fired_by.get(key) for t in engine.traces(automation_id) if t.outcome == "ran"]


def feed(engine, values, start=None, step=timedelta(seconds=1)):
    now = start or at()
    for value in values:
        engine.on_device_state(1, "temp", value, now)
        now += step


def logs(world):
    return [s["log"] for s in world.executed]


def load_example(name):
    with open(os.path.join(EXAMPLES, name), encoding="utf-8") as handle:
        return json.load(handle)


def self_toggling(mode, then, limit):
    """An automation on state `s` whose first step changes `s` again, `limit` times."""
    world = FakeWorld()
    world.devices[(1, "s")] = 0
    engine = Engine(world)
    engine.load_automation(spec([{"device": DEV, "state": "s", "changes": True}], then, mode=mode), at())
    seen = {"n": 0}

    def toggle(step):
        if step["log"] == "one" and (limit is None or seen["n"] < limit):
            seen["n"] += 1
            engine.on_device_state(1, "s", seen["n"], at(12, 0, 0) + timedelta(seconds=seen["n"]))

    world.on_execute = toggle
    return engine, world
