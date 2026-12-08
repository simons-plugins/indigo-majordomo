"""The calendar condition: validation, evaluation, the engine's use of it, explain, and the example."""

import json
import time
from datetime import date, datetime, timedelta

import pytest

from engine_conditions import evaluate
from engine_fakes import FakeWorld, at, engine_with, load_example, outcomes, spec
from spec_validation import validate_spec
from test_explain import (  # noqa: F401
    fails, full_spec, load_full, ok, tree, whens, world, loaded, clock, plugin, settle, write_spec, advance)

from bridge_check import assert_envelope  # noqa: E402
from test_agent_actions import call  # noqa: E402
from test_automation_devices import add, device_rule, start, switch  # noqa: E402

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


class RaisingWorld:
    """Every read raises: a calendar condition needs the clock and nothing else."""

    def read_device_state(self, *a):
        raise AssertionError("a calendar condition read a device")

    read_variable = sun_times = execute = read_device_state


def verdict(cal, day, hour=12):
    items = [{"calendar": cal}]
    result, node = evaluate(items, RaisingWorld(), datetime(day.year, day.month, day.day, hour, 0))
    assert node["children"][0]["kind"] == "calendar" and result == node["children"][0]["verdict"]
    return result == "true"


def days_of(year):
    d = date(year, 1, 1)
    while d.year == year:
        yield d
        d += timedelta(days=1)


# -- the form: valid and refused ---------------------------------------------------------------------------------


def problems(item):
    return [(p.path, p.message) for p in validate_spec(spec([{"every": "1h"}], if_=[item]))]


@pytest.mark.parametrize("cal", [
    {"weekday": ["weekdays"]}, {"weekday": ["mon", "sat"]}, {"weekday": ["weekends"]}, {"month": ["dec", "jan"]},
    {"monthday": [1, 15, "last"]}, {"between": {"from": "12-01", "to": "01-06"}},
    {"between": {"from": "02-29", "to": "02-29"}},
    {"weekday": ["weekdays"], "month": ["jun"], "monthday": [1, 2], "between": {"from": "01-01", "to": "12-31"}},
    {"monthday": [31], "month": ["jan", "feb"]}, {"monthday": [29], "month": ["feb"]},
    {"between": {"from": "02-29", "to": "02-29"}}, {"monthday": [30, 31, "last"], "month": ["feb"]},
    {"weekday": ["fri"], "monthday": [13]}, {"weekday": ["mon"], "monthday": [29], "month": ["feb"]},
    {"month": ["jun"], "between": {"from": "06-30", "to": "07-02"}}])
def test_valid_calendar_items(cal):
    assert problems({"calendar": cal}) == []


@pytest.mark.parametrize("item, path, fragment", [
    ({"calendar": {}}, "if[0].calendar", "at least one of: weekday, month, monthday, between"),
    ({"calendar": []}, "if[0].calendar", "must be an object"),
    ({"calendar": "mon"}, "if[0].calendar", "must be an object"),
    ({"calendar": {"weekdays": ["mon"]}}, "if[0].calendar.weekdays", "allowed keys here: between, month, monthday, weekday"),
    ({"calendar": {"day": [1]}}, "if[0].calendar.day", "unknown key"),
    ({"calendar": {"weekday": "mon"}}, "if[0].calendar.weekday", "must be a list"),
    ({"calendar": {"weekday": []}}, "if[0].calendar.weekday", "must not be empty"),
    ({"calendar": {"weekday": ["Mon"]}}, "if[0].calendar.weekday[0]", "mon, tue, wed, thu, fri, sat, sun, weekdays, weekends"),
    ({"calendar": {"weekday": ["monday"]}}, "if[0].calendar.weekday[0]", "lowercase"),
    ({"calendar": {"weekday": [1]}}, "if[0].calendar.weekday[0]", "mon, tue"),
    ({"calendar": {"weekday": ["mon", "tue", "mon"]}}, "if[0].calendar.weekday[2]", "twice"),
    ({"calendar": {"weekday": ["weekdays", "tue"]}}, "if[0].calendar.weekday[1]", "twice"),
    ({"calendar": {"weekday": ["weekends", "weekdays", "sun"]}}, "if[0].calendar.weekday[2]", "twice"),
    ({"calendar": {"month": "dec"}}, "if[0].calendar.month", "must be a list"),
    ({"calendar": {"month": []}}, "if[0].calendar.month", "must not be empty"),
    ({"calendar": {"month": ["december"]}}, "if[0].calendar.month[0]", "jan, feb, mar, apr, may, jun, jul, aug, sep, oct, nov, dec"),
    ({"calendar": {"month": ["Dec"]}}, "if[0].calendar.month[0]", "lowercase"),
    ({"calendar": {"month": [12]}}, "if[0].calendar.month[0]", "jan, feb"),
    ({"calendar": {"month": ["dec", "dec"]}}, "if[0].calendar.month[1]", "twice"),
    ({"calendar": {"monthday": 1}}, "if[0].calendar.monthday", "must be a list"),
    ({"calendar": {"monthday": []}}, "if[0].calendar.monthday", "must not be empty"),
    ({"calendar": {"monthday": [0]}}, "if[0].calendar.monthday[0]", "whole numbers 1 to 31, or \"last\""),
    ({"calendar": {"monthday": [32]}}, "if[0].calendar.monthday[0]", "1 to 31"),
    ({"calendar": {"monthday": [-1]}}, "if[0].calendar.monthday[0]", "1 to 31"),
    ({"calendar": {"monthday": [1.5]}}, "if[0].calendar.monthday[0]", "1 to 31"),
    ({"calendar": {"monthday": [True]}}, "if[0].calendar.monthday[0]", "1 to 31"),
    ({"calendar": {"monthday": ["first"]}}, "if[0].calendar.monthday[0]", "\"last\""),
    ({"calendar": {"monthday": ["LAST"]}}, "if[0].calendar.monthday[0]", "lowercase"),
    ({"calendar": {"monthday": [3, 3]}}, "if[0].calendar.monthday[1]", "twice"),
    ({"calendar": {"monthday": ["last", "last"]}}, "if[0].calendar.monthday[1]", "twice"),
    ({"calendar": {"between": "12-01"}}, "if[0].calendar.between", "must be an object"),
    ({"calendar": {"between": {"from": "12-01"}}}, "if[0].calendar.between.to", "missing"),
    ({"calendar": {"between": {"to": "12-01"}}}, "if[0].calendar.between.from", "missing"),
    ({"calendar": {"between": {"from": "12-01", "to": "01-06", "x": 1}}}, "if[0].calendar.between.x", "unknown key"),
    ({"calendar": {"between": {"from": "1 Dec", "to": "01-06"}}}, "if[0].calendar.between.from", "\"MM-DD\""),
    ({"calendar": {"between": {"from": "12-1", "to": "01-06"}}}, "if[0].calendar.between.from", "\"MM-DD\""),
    ({"calendar": {"between": {"from": "12-01", "to": 106}}}, "if[0].calendar.between.to", "\"MM-DD\""),
    ({"calendar": {"between": {"from": "13-01", "to": "01-06"}}}, "if[0].calendar.between.from", "month 13"),
    ({"calendar": {"between": {"from": "00-10", "to": "01-06"}}}, "if[0].calendar.between.from", "month 00"),
    ({"calendar": {"between": {"from": "12-01", "to": "04-31"}}}, "if[0].calendar.between.to", "04-31 does not exist"),
    ({"calendar": {"between": {"from": "02-30", "to": "03-01"}}}, "if[0].calendar.between.from", "02-30 does not exist"),
    ({"calendar": {"between": {"from": "12-00", "to": "03-01"}}}, "if[0].calendar.between.from", "\"MM-DD\""),
    ({"calendar": {"between": {"from": "٠١-٠١", "to": "03-01"}}}, "if[0].calendar.between.from", "\"MM-DD\""),
    ({"calendar": {"monthday": [30, 31], "month": ["feb"]}}, "if[0].calendar", "never holds"),
    ({"calendar": {"monthday": [31], "month": ["apr", "jun", "sep", "nov"]}}, "if[0].calendar", "never holds"),
    ({"calendar": {"month": ["jan"], "between": {"from": "06-01", "to": "06-30"}}}, "if[0].calendar", "never holds"),
    ({"calendar": {"monthday": [10], "between": {"from": "02-01", "to": "02-05"}}}, "if[0].calendar", "never holds"),
    ({"calendar": {"monthday": [31], "between": {"from": "04-01", "to": "04-30"}}}, "if[0].calendar", "never holds"),
    ({"calendar": {"weekday": ["mon"], "monthday": [29], "month": ["feb"], "between": {"from": "03-01", "to": "03-31"}}},
     "if[0].calendar", "never holds"),
    ({"calendar": {"weekday": ["mon"]}, "foo": 1}, "if[0].foo", "unknown key"),
    # not confusable with the window, and no mixing of kinds
    ({"calendar": {"weekday": ["mon"]}, "after": "09:00"}, "if[0]", "exactly one of"),
    ({"calendar": {"weekday": ["mon"]}, "after": "09:00", "before": "10:00"}, "if[0].calendar", "unknown key"),
    ({"calendar": {"weekday": ["mon"]}, "sun": "up"}, "if[0]", "exactly one of"),
    ({"calendar": {"weekday": ["mon"]}, "device": {"id": 1, "name": "x"}, "state": "s", "equals": 1}, "if[0]", "exactly one of"),
    ({"weekday": ["mon"]}, "if[0]", "exactly one of"),
    ({"after": "09:00", "weekday": ["mon"]}, "if[0].weekday", "unknown key"),
])
def test_every_refusal_has_a_path_and_names_what_is_accepted(item, path, fragment):
    found = problems(item)
    assert any(p == path and fragment in m for p, m in found), found


def test_many_calendar_items_validate_quickly():
    started = time.monotonic()
    many = [{"calendar": {"weekday": ["fri"], "monthday": [13]}} for _ in range(300)]
    many += [{"calendar": {"weekday": ["mon"], "monthday": [29], "month": ["feb"], "between": {"from": "02-01", "to": "03-01"}}}
             for _ in range(300)]
    assert validate_spec(spec([{"every": "1h"}], if_=many)) == []
    assert time.monotonic() - started < 2.0


def test_a_calendar_item_nests_in_groups_with_paths():
    found = problems({"any": [{"calendar": {"weekday": ["mon"]}}, {"not": {"calendar": {"month": ["x"]}}}]})
    assert [p for p, _ in found] == ["if[0].any[1].not.calendar.month[0]"]


def test_in_when_a_calendar_item_is_refused():
    found = validate_spec(spec([{"calendar": {"weekday": ["mon"]}}]))
    assert found and found[0].path == "when[0]"


# -- evaluation ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("n, name", list(enumerate(DAYS)))
def test_each_weekday_matches_only_its_own_day(n, name):
    for d in (date(2026, 12, 7) + timedelta(days=k) for k in range(7)):  # Monday 7 December 2026
        assert verdict({"weekday": [name]}, d) is (d.weekday() == n)


def test_the_shorthands_and_lists():
    week = [date(2026, 12, 7) + timedelta(days=k) for k in range(7)]
    assert [verdict({"weekday": ["weekdays"]}, d) for d in week] == [True] * 5 + [False] * 2
    assert [verdict({"weekday": ["weekends"]}, d) for d in week] == [False] * 5 + [True] * 2
    assert [verdict({"weekday": ["mon", "sun"]}, d) for d in week] == [True] + [False] * 5 + [True]
    assert [verdict({"weekday": ["weekdays", "sat"]}, d) for d in week] == [True] * 6 + [False]


def test_the_known_dates_are_the_weekdays_they_claim():
    assert date(2026, 12, 7).weekday() == 0 and date(2026, 12, 13).weekday() == 6


def test_months_and_their_boundaries():
    assert not verdict({"month": ["dec"]}, date(2026, 11, 30)) and verdict({"month": ["dec"]}, date(2026, 12, 1))
    assert verdict({"month": ["dec"]}, date(2026, 12, 31)) and not verdict({"month": ["dec"]}, date(2027, 1, 1))
    for d in days_of(2026):
        assert verdict({"month": ["jan", "dec"]}, d) is (d.month in (1, 12))
        assert verdict({"month": [MONTHS[d.month - 1]]}, d)


@pytest.mark.parametrize("year, month, last", [(2026, 2, 28), (2028, 2, 29), (2100, 2, 28), (2000, 2, 29),
                                                (2026, 4, 30), (2026, 1, 31), (2026, 12, 31), (2026, 6, 30)])
def test_last_is_the_last_day_of_each_kind_of_month(year, month, last):
    for day in range(1, last + 1):
        assert verdict({"monthday": ["last"]}, date(year, month, day)) is (day == last)


def test_day_31_never_matches_in_a_month_without_one_and_matches_in_the_others():
    matched = {d.month for d in days_of(2026) if verdict({"monthday": [31]}, d)}
    assert matched == {1, 3, 5, 7, 8, 10, 12}
    assert not any(verdict({"monthday": [30]}, d) for d in days_of(2026) if d.month == 2)
    assert verdict({"monthday": [29]}, date(2028, 2, 29)) and not any(
        verdict({"monthday": [29]}, d) for d in days_of(2026) if d.month == 2)


def test_monthday_lists_mix_numbers_and_last():
    got = [d.day for d in days_of(2026) if d.month == 2 and verdict({"monthday": [1, 15, "last"]}, d)]
    assert got == [1, 15, 28]


@pytest.mark.parametrize("day, want", [
    (date(2026, 11, 30), False), (date(2026, 12, 1), True), (date(2026, 12, 31), True), (date(2027, 1, 1), True),
    (date(2027, 1, 6), True), (date(2027, 1, 7), False), (date(2027, 6, 15), False), (date(2026, 1, 3), True),
    (date(2026, 1, 7), False)])
def test_a_range_over_new_year_is_inclusive_at_both_ends(day, want):
    assert verdict({"between": {"from": "12-01", "to": "01-06"}}, day) is want


def test_a_range_inside_one_year_and_a_single_day():
    cal = {"between": {"from": "03-10", "to": "03-20"}}
    assert [verdict(cal, date(2026, 3, d)) for d in (9, 10, 15, 20, 21)] == [False, True, True, True, False]
    assert not verdict(cal, date(2026, 12, 15))
    single = {"between": {"from": "07-04", "to": "07-04"}}
    assert [verdict(single, date(2026, 7, d)) for d in (3, 4, 5)] == [False, True, False]
    assert sum(verdict(single, d) for d in days_of(2026)) == 1


@pytest.mark.parametrize("year, leap", [(2026, False), (2028, True), (2100, False), (2000, True)])
def test_29_february_as_an_end_and_a_start(year, leap):
    to_end = {"between": {"from": "02-20", "to": "02-29"}}
    from_start = {"between": {"from": "02-29", "to": "03-05"}}
    # as an end it includes the last day February has; as a start it begins on the first day after February's 28th
    assert verdict(to_end, date(year, 2, 28)) and verdict(to_end, date(year, 2, 29) if leap else date(year, 2, 28))
    assert not verdict(to_end, date(year, 3, 1))
    assert verdict(from_start, date(year, 3, 1)) and verdict(from_start, date(year, 3, 5))
    assert not verdict(from_start, date(year, 3, 6)) and not verdict(from_start, date(year, 2, 27))
    assert verdict(from_start, date(year, 2, 28)) is False
    assert verdict(from_start, date(year, 2, 29)) if leap else True
    alone = {"between": {"from": "02-29", "to": "02-29"}}
    assert [d for d in days_of(year) if verdict(alone, d)] == ([date(year, 2, 29)] if leap else [])


def test_a_wrapping_range_ending_on_29_february():
    cal = {"between": {"from": "12-01", "to": "02-29"}}
    assert verdict(cal, date(2026, 2, 28)) and not verdict(cal, date(2026, 3, 1))
    assert verdict(cal, date(2028, 2, 29)) and not verdict(cal, date(2028, 3, 1))


def test_all_the_parts_given_must_hold():
    cal = {"weekday": ["mon"], "month": ["jun"], "monthday": [1, 8], "between": {"from": "06-01", "to": "06-07"}}
    assert verdict(cal, date(2026, 6, 1))                    # Monday, June, the 1st, in range
    assert not verdict(cal, date(2026, 6, 8))                # fails the range only
    assert not verdict(cal, date(2026, 6, 2))                # fails weekday and monthday
    assert not verdict(dict(cal, month=["jul"]), date(2026, 6, 1))
    assert not verdict(dict(cal, weekday=["tue"]), date(2026, 6, 1))
    assert not verdict(dict(cal, monthday=[2]), date(2026, 6, 1))
    assert not verdict(dict(cal, between={"from": "06-02", "to": "06-07"}), date(2026, 6, 1))


def test_inside_any_all_not_and_never_unknown():
    mon = {"calendar": {"weekday": ["mon"]}}
    jun = {"calendar": {"month": ["jun"]}}
    monday, saturday = datetime(2026, 12, 7, 9), datetime(2026, 12, 12, 9)
    for now, a, o, n in ((monday, "true", "true", "false"), (saturday, "false", "false", "true")):
        assert evaluate([{"all": [mon, mon]}], RaisingWorld(), now)[0] == a
        assert evaluate([{"any": [mon, jun]}], RaisingWorld(), now)[0] == o
        assert evaluate([{"not": mon}], RaisingWorld(), now)[0] == n
    assert evaluate([{"any": [jun, mon]}], FakeWorld(), monday)[0] == "true"


def test_the_node_says_what_it_checked_and_which_date():
    node = evaluate([{"calendar": {"weekday": ["weekdays"], "month": ["jan"]}}], RaisingWorld(),
                    datetime(2026, 12, 7, 9, 30))[1]["children"][0]
    assert node["kind"] == "calendar" and node["verdict"] == "false" and "reason" not in node
    assert "mon 2026-12-07" in node["observed"]
    assert "weekday" in node["detail"] and "month" in node["detail"] and "no" in node["detail"] and "yes" in node["detail"]


@pytest.mark.parametrize("tzname", ["Europe/London", "UTC", "America/Los_Angeles"])
def test_the_date_is_the_local_one_on_both_change_days(tzname, monkeypatch):
    """The engine is handed naive local time; the calendar reads that and does not shift it."""
    monkeypatch.setenv("TZ", tzname)
    time.tzset()
    try:
        for day in (date(2026, 3, 29), date(2026, 10, 25), date(2026, 3, 8), date(2026, 11, 1)):
            for hour in (0, 1, 2, 3, 12, 23):
                now = datetime(day.year, day.month, day.day, hour, 30)
                assert verdict({"weekday": [DAYS[day.weekday()]], "monthday": [day.day]}, day, hour)
                assert not verdict({"weekday": [DAYS[(day.weekday() + 1) % 7]]}, day, hour), now
    finally:
        monkeypatch.undo()
        time.tzset()


# -- the engine ------------------------------------------------------------------------------------------------------


def weekday_morning(**extra):
    return spec([{"time": "09:00"}], [{"log": "lights off"}], if_=[{"calendar": {"weekday": ["weekdays"]}}], **extra)


def test_a_time_trigger_runs_on_a_matching_day_and_is_skipped_on_a_non_matching_one():
    engine, world = engine_with(weekday_morning(), now=at(8, day=10))  # Thursday 10 December
    for day in (10, 11, 12, 13, 14):  # Thursday to Monday
        engine.tick(at(9, 0, 0, day=day))
    assert outcomes(engine) == ["ran", "ran", "conditions_false", "conditions_false", "ran"]
    assert [s["log"] for s in world.executed] == ["lights off"] * 3
    skipped = engine.traces("t")[2]
    node = skipped.conditions["children"][0]
    assert node["kind"] == "calendar" and node["verdict"] == "false" and "sat 2026-12-12" in node["observed"]
    assert skipped.steps[0]["status"] == "not run"
    assert engine.traces("t")[1].conditions["children"][0]["verdict"] == "true"


def test_a_calendar_condition_works_with_a_value_trigger_too():
    from engine_fakes import DEV
    data = spec([{"device": DEV, "state": "temp", "above": 5}], if_=[{"calendar": {"weekday": ["weekdays"]}}])
    engine, world = engine_with(data, now=at(8, day=11))
    world.devices[(1, "temp")] = 1
    engine, world = engine_with(data, world=world, now=at(8, day=11))
    engine.on_device_state(1, "temp", 9, at(9, day=11))    # Friday: runs
    engine.on_device_state(1, "temp", 1, at(10, day=11))
    engine.on_device_state(1, "temp", 9, at(9, day=12))    # Saturday: skipped
    assert outcomes(engine) == ["ran", "conditions_false"]


def late(which, due_day, seen_day):
    """A 23:59 time rule, loaded the evening of `due_day`, first seen at 00:03 on `seen_day` (inside the grace)."""
    data = spec([{"time": "23:59"}], if_=[{"calendar": {"weekday": [which]}}])
    engine, world = engine_with(data, now=at(20, day=due_day))
    engine.tick(at(0, 3, 0, day=seen_day))
    return engine, world


def test_a_late_time_firing_is_judged_on_the_date_it_was_due_friday_seen_on_saturday_runs():
    engine, world = late("weekdays", 11, 12)  # due Friday 23:59, seen Saturday 00:03
    assert outcomes(engine) == ["ran"] and len(world.executed) == 1
    node = engine.traces("t")[0].conditions["children"][0]
    assert node["verdict"] == "true" and "fri 2026-12-11" in node["observed"]
    assert "due" in node["detail"] and "2026-12-11" in node["detail"]


def test_sunday_due_and_seen_monday_does_not_run_a_weekdays_rule():
    engine, world = late("weekdays", 13, 14)  # due Sunday 23:59, seen Monday 00:03
    assert outcomes(engine) == ["conditions_false"] and world.executed == []
    assert "sun 2026-12-13" in engine.traces("t")[0].conditions["children"][0]["observed"]


def test_sunday_due_and_seen_monday_runs_a_weekends_rule():
    engine, world = late("weekends", 13, 14)
    assert outcomes(engine) == ["ran"] and len(world.executed) == 1


def test_seen_on_time_uses_the_same_date_and_a_device_firing_uses_the_handling_date():
    data = spec([{"time": "23:59"}], if_=[{"calendar": {"weekday": ["weekdays"]}}])
    engine, _ = engine_with(data, now=at(20, day=11))
    engine.tick(at(23, 59, 0, day=11))
    assert outcomes(engine) == ["ran"]
    from engine_fakes import DEV
    dev = spec([{"device": DEV, "state": "temp", "above": 5}], if_=[{"calendar": {"weekday": ["weekdays"]}}])
    world = FakeWorld()
    world.devices[(1, "temp")] = 1
    engine, world = engine_with(dev, world=world, now=at(20, day=11))
    engine.on_device_state(1, "temp", 9, at(0, 3, 0, day=12))  # Saturday 00:03: the date it is handled
    assert outcomes(engine) == ["conditions_false"]
    node = engine.traces("t")[0].conditions["children"][0]
    assert "sat 2026-12-12" in node["observed"] and "due" not in node["detail"]


def test_a_hold_and_an_interval_firing_use_the_handling_date():
    from engine_fakes import DEV
    hold = spec([{"device": DEV, "state": "temp", "above": 5, "for": "5m"}],
                if_=[{"calendar": {"weekday": ["weekdays"]}}])
    world = FakeWorld()
    world.devices[(1, "temp")] = 1
    engine, world = engine_with(hold, world=world, now=at(23, 0, day=11))
    engine.on_device_state(1, "temp", 9, at(23, 58, 0, day=11))
    world.devices[(1, "temp")] = 9
    engine.tick(at(0, 3, 30, day=12))  # the hold ends after midnight: Saturday decides
    assert outcomes(engine) == ["conditions_false"]
    interval = spec([{"every": "30m"}], if_=[{"calendar": {"weekday": ["weekdays"]}}])
    engine, _ = engine_with(interval, now=at(23, 40, day=11))
    engine.tick(at(0, 10, 0, day=12))
    assert outcomes(engine) == ["conditions_false"]


def test_conditions_are_evaluated_once_so_a_delay_across_midnight_still_runs():
    data = spec([{"time": "23:00"}], [{"log": "one"}, {"delay": "2h"}, {"log": "two"}],
                if_=[{"calendar": {"weekday": ["weekdays"]}}])
    engine, world = engine_with(data, now=at(20, day=11))  # Friday
    engine.tick(at(23, 0, 0, day=11))
    engine.tick(at(1, 0, 1, day=12))  # Saturday, after the delay
    assert outcomes(engine) == ["ran"] and [s["log"] for s in world.executed] == ["one", "two"]


def test_a_calendar_item_in_the_example_is_valid_and_runs_on_weekdays_only():
    example = load_example("weekday-morning-lights-off.json")
    assert validate_spec(example) == [] and example["if"] == [{"calendar": {"weekday": ["weekdays"]}}]
    engine, world = engine_with(example, now=at(8, day=11))
    engine.tick(at(9, 0, 0, day=11))
    engine.tick(at(9, 0, 0, day=12))
    assert outcomes(engine, example["id"]) == ["ran", "conditions_false"]
    assert len(world.executed) == len(example["then"])


# -- explain ---------------------------------------------------------------------------------------------------------------


def calendar_spec(**changes):
    data = {"id": "cal", "name": "Cal", "when": [{"time": "09:00"}],
            "if": [{"calendar": {"weekday": ["weekdays"]}}], "then": [{"log": "x"}]}
    data.update(changes)
    return data


@pytest.mark.parametrize("how", ["switched off", "waiting"])
def test_a_rule_whose_device_is_not_on_has_no_next_calendar_fire_and_says_why(indigo, tmp_path, clock, how):
    indigo.add_variable(9, "v", "x")
    indigo.add_device(5, "Lamp")
    p = start(indigo, tmp_path, clock, {"startMode": "on" if how == "switched off" else "off"})
    data = device_rule("cal", when=[{"time": "09:00"}], **{"if": [{"calendar": {"weekday": ["weekdays"]}}]})
    add(p, clock, "cal", data)
    if how == "switched off":
        first = json.loads(assert_envelope(call(p, indigo, "explain", id="cal"), True)["whenJson"])[0]
        assert first["nextCalendarFire"] != ""  # on, it has one: the empty answer below is the switch's doing
        switch(p, clock, indigo, "cal", "TurnOff")
    advance(p, clock, 1, 2)
    item = json.loads(assert_envelope(call(p, indigo, "explain", id="cal"), True)["whenJson"])[0]
    assert item["nextCalendarFire"] == "" and how in item["nextCalendarFireReason"]
    assert "so nothing fires it" in item["nextCalendarFireReason"]


def test_explain_follows_the_hypothetical_day(world, indigo):
    monday = ok(world, indigo, spec=calendar_spec(), at="2026-12-07T09:00")
    saturday = ok(world, indigo, spec=calendar_spec(), at="2026-12-12T09:00")
    assert monday["verdict"] == "true" and monday["wouldAct"] is True
    assert saturday["verdict"] == "false" and saturday["outcome"] == "conditions_false"
    node = tree(saturday)["children"][0]
    assert node["kind"] == "calendar" and node["source"] == "clock" and node["path"] == "if[0]"
    assert "sat 2026-12-12" in node["observed"] and "weekday" in node["detail"]
    assert "unknown" not in json.dumps(tree(monday))
    assert not [i for i in monday["inputs"]]  # a calendar reads nothing from Indigo


@pytest.mark.parametrize("tzname", ["Europe/London", "UTC", "America/Los_Angeles"])
@pytest.mark.parametrize("at_text", ["2026-03-29T23:30:00+00:00", "2026-10-24T23:30:00+00:00",
                                     "2026-10-25T00:30:00+00:00", "2026-10-25T23:30:00+00:00"])
def test_explain_takes_the_weekday_of_local_time_across_a_clock_change(world, indigo, monkeypatch, tzname, at_text):
    monkeypatch.setenv("TZ", tzname)
    time.tzset()
    try:
        reply = ok(world, indigo, spec=calendar_spec(**{"if": [{"calendar": {"weekday": ["mon"]}}]}), at=at_text)
        local = datetime.fromisoformat(reply["at"])
        want = local.weekday() == 0
        assert (reply["verdict"] == "true") is want
        utc = datetime.fromisoformat(at_text)
        expected_local = utc.astimezone().replace(tzinfo=None)
        assert local == expected_local
    finally:
        monkeypatch.undo()
        time.tzset()


def test_explain_next_fire_stays_the_next_occurrence_and_a_new_field_gives_the_next_matching_one(world, indigo):
    reply = ok(world, indigo, spec=calendar_spec(), at="2026-12-11T10:00")  # Friday, after 09:00
    item = whens(reply)[0]
    assert item["nextFire"] == "2026-12-12T09:00:00"            # unchanged meaning: Saturday's 09:00
    assert item["nextCalendarFire"] == "2026-12-14T09:00:00"    # Monday: the next day the calendar can hold
    assert item["nextCalendarFireReason"] == ""
    before = whens(ok(world, indigo, spec=calendar_spec(), at="2026-12-11T08:00"))[0]
    assert before["nextFire"] == before["nextCalendarFire"] == "2026-12-11T09:00:00"


def test_next_matching_fire_combines_top_level_calendar_items_and_plain_all(world, indigo):
    data = calendar_spec(**{"if": [{"calendar": {"weekday": ["sat"]}},
                                   {"all": [{"calendar": {"monthday": [19, 26]}}]}]})
    item = whens(ok(world, indigo, spec=data, at="2026-12-01T10:00"))[0]
    assert item["nextCalendarFire"] == "2026-12-19T09:00:00"  # Saturday the 19th: both hold, neither alone suffices
    assert date(2026, 12, 19).weekday() == 5


def test_next_matching_fire_of_a_sun_time_checks_the_date_of_the_occurrence(world, indigo):
    data = calendar_spec(when=[{"time": "sunset-20m"}], **{"if": [{"calendar": {"weekday": ["weekends"]}}]})
    item = whens(ok(world, indigo, spec=data, at="2026-12-07T12:00"))[0]
    assert item["nextFire"] == "2026-12-07T15:40:00"
    assert item["nextCalendarFire"] == "2026-12-12T15:40:00"  # Saturday


def test_next_matching_fire_is_empty_with_a_reason_when_it_cannot_be_worked_out(world, indigo):
    nested = calendar_spec(**{"if": [{"any": [{"calendar": {"weekday": ["mon"]}}, {"variable": {"id": 9, "name": "v"},
                                                                                       "equals": "x"}]}]})
    item = whens(ok(world, indigo, spec=nested))[0]
    assert item["nextCalendarFire"] == "" and "any" in item["nextCalendarFireReason"] and item["nextFire"]
    negated = calendar_spec(**{"if": [{"not": {"calendar": {"weekday": ["mon"]}}}]})
    assert "not" in whens(ok(world, indigo, spec=negated))[0]["nextCalendarFireReason"]
    none = whens(ok(world, indigo, spec=calendar_spec(**{"if": [{"variable": {"id": 9, "name": "v"}, "equals": "x"}]})))[0]
    assert none["nextCalendarFire"] == "" and "no calendar condition" in none["nextCalendarFireReason"]
    # other kinds of when item have no such field
    mixed = calendar_spec(when=[{"time": "09:00"}, {"every": "1h"}])
    assert "nextCalendarFire" not in whens(ok(world, indigo, spec=mixed))[1]


def test_next_matching_fire_says_none_within_the_search_bound(world, indigo):
    rare = calendar_spec(**{"if": [{"calendar": {"between": {"from": "02-29", "to": "02-29"}}}]})
    item = whens(ok(world, indigo, spec=rare, at="2026-12-01T10:00"))[0]
    assert item["nextCalendarFire"] == "" and "none in the next 366 days after 2026-12-01; it may hold later" in item["nextCalendarFireReason"]
    assert whens(ok(world, indigo, spec=rare, at="2027-12-01T10:00"))[0]["nextCalendarFire"] == "2028-02-29T09:00:00"


def test_next_matching_fire_stops_at_an_unreadable_sun_day_that_could_matter(world, indigo):
    indigo.server.sun_error = RuntimeError("no sun")
    data = calendar_spec(when=[{"time": "sunset"}], **{"if": [{"calendar": {"weekday": ["weekends"]}}]})
    item = whens(ok(world, indigo, spec=data, at="2026-12-07T12:00"))[0]
    assert item["nextCalendarFire"] == "" and "no sun" in item["nextCalendarFireReason"]


def test_next_matching_fire_needs_every_part_of_one_calendar_item_to_hold(world, indigo):
    data = calendar_spec(**{"if": [{"calendar": {"weekday": ["sat"], "monthday": [19, 26]}}]})
    item = whens(ok(world, indigo, spec=data, at="2026-12-01T10:00"))[0]
    assert item["nextCalendarFire"] == "2026-12-19T09:00:00"  # Saturday 5 December has the wrong day number


def test_next_matching_fire_is_strictly_after_at(world, indigo):
    data = calendar_spec(**{"if": [{"calendar": {"weekday": ["weekdays"]}}]})
    exactly = whens(ok(world, indigo, spec=data, at="2026-12-14T09:00"))[0]
    assert exactly["nextFire"] == exactly["nextCalendarFire"] == "2026-12-15T09:00:00"


def test_next_matching_fire_uses_the_date_an_offset_sun_time_lands_on(world, indigo):
    # sunset is 16:00 in the fake, so sunset+9h is 01:00 the next day: the occurrence anchored on Friday is on Saturday
    data = calendar_spec(when=[{"time": "sunset+9h"}], **{"if": [{"calendar": {"weekday": ["sat"]}}]})
    assert whens(ok(world, indigo, spec=data, at="2026-12-07T12:00"))[0]["nextCalendarFire"] == "2026-12-12T01:00:00"
    # and an occurrence anchored on the day before `at` can still be the next one
    tuesday = calendar_spec(when=[{"time": "sunset+9h"}], **{"if": [{"calendar": {"weekday": ["tue"]}}]})
    assert whens(ok(world, indigo, spec=tuesday, at="2026-12-08T00:30"))[0]["nextCalendarFire"] == "2026-12-08T01:00:00"


def test_what_explain_predicts_for_a_time_firing_is_what_the_engine_does(world, indigo):
    data = calendar_spec(when=[{"time": "23:59"}], **{"if": [{"calendar": {"weekday": ["weekdays"]}}]})
    predicted = whens(ok(world, indigo, spec=data, at="2026-12-11T23:00"))[0]["nextCalendarFire"]
    assert predicted == "2026-12-11T23:59:00"
    engine, _ = engine_with(spec([{"time": "23:59"}], if_=[{"calendar": {"weekday": ["weekdays"]}}]), now=at(20, day=11))
    engine.tick(at(0, 3, 0, day=12))  # the occurrence is seen late, on Saturday
    assert outcomes(engine) == ["ran"] and engine.traces("t")[0].fired_by["occurrence"] == "2026-12-11T23:59:00"
    sunday = whens(ok(world, indigo, spec=data, at="2026-12-12T12:00"))[0]
    assert sunday["nextFire"] == "2026-12-12T23:59:00" and sunday["nextCalendarFire"] == "2026-12-14T23:59:00"


def test_next_matching_fire_needs_the_day_before_anchor_for_an_early_sun_offset(world, indigo):
    data = calendar_spec(when=[{"time": "sunrise-10h"}], **{"if": [{"calendar": {"weekday": ["fri"]}}]})
    item = whens(ok(world, indigo, spec=data, at="2026-12-07T12:00"))[0]
    assert item["nextCalendarFire"] == "2026-12-11T21:00:00"  # sunrise 07:00 on Saturday the 12th, minus 10h


def test_next_matching_fire_needs_every_top_level_calendar_item(world, indigo):
    data = calendar_spec(**{"if": [{"calendar": {"weekday": ["sat"]}}, {"calendar": {"monthday": [5]}}]})
    item = whens(ok(world, indigo, spec=data, at="2026-12-07T10:00"))[0]
    assert item["nextCalendarFire"] == "2027-06-05T09:00:00" and date(2027, 6, 5).weekday() == 5


def test_an_unreadable_sun_time_for_a_past_day_still_gives_the_next_matching_time(world, indigo):
    real = indigo.server.calculateSunset

    def sunset(day):
        if day == date(2026, 12, 6):
            raise RuntimeError("no sun yesterday")
        return real(day)

    indigo.server.calculateSunset = sunset
    data = calendar_spec(when=[{"time": "sunset-20m"}], **{"if": [{"calendar": {"weekday": ["weekdays"]}}]})
    item = whens(ok(world, indigo, spec=data, at="2026-12-07T12:00"))[0]
    assert item["nextCalendarFire"] == "2026-12-07T15:40:00" and "no sun" not in item["nextCalendarFireReason"]


def test_other_conditions_are_not_part_of_the_next_matching_time_and_the_reason_says_so(world, indigo):
    data = calendar_spec(**{"if": [{"calendar": {"weekday": ["weekdays"]}}, {"after": "10:00"}]})
    item = whens(ok(world, indigo, spec=data, at="2026-12-07T08:00"))[0]
    assert item["nextCalendarFire"] == "2026-12-07T09:00:00"
    assert "calendar conditions only" in item["nextCalendarFireReason"]
    assert "judged when it fires" in item["nextCalendarFireReason"]
    nested = calendar_spec(**{"if": [{"all": [{"calendar": {"weekday": ["mon"]}}, {"sun": "up"}]}]})
    assert "calendar conditions only" in whens(ok(world, indigo, spec=nested))[0]["nextCalendarFireReason"]
    other = calendar_spec(**{"if": [{"calendar": {"weekday": ["mon"]}}, {"any": [{"sun": "up"}, {"sun": "down"}]}]})
    assert "calendar conditions only" in whens(ok(world, indigo, spec=other))[0]["nextCalendarFireReason"]
    only = whens(ok(world, indigo, spec=calendar_spec()))[0]
    assert only["nextCalendarFireReason"] == ""


def test_none_found_says_it_may_hold_later_and_a_nearer_match_is_found(world, indigo):
    friday13 = calendar_spec(**{"if": [{"calendar": {"weekday": ["fri"], "monthday": [13]}}]})
    far = whens(ok(world, indigo, spec=friday13, at="2027-08-14T10:00"))[0]  # the next one is 2028-10-13, 426 days on
    assert far["nextCalendarFire"] == ""
    assert far["nextCalendarFireReason"] == "none in the next 366 days after 2027-08-14; it may hold later"
    nearer = whens(ok(world, indigo, spec=friday13, at="2028-08-14T10:00"))[0]
    assert nearer["nextCalendarFire"] == "2028-10-13T09:00:00" and nearer["nextCalendarFireReason"] == ""


@pytest.mark.parametrize("name", DAYS)
def test_29_february_on_every_weekday_is_accepted_so_the_span_covers_a_whole_cycle(name):
    assert problems({"calendar": {"weekday": [name], "monthday": [29], "month": ["feb"]}}) == []
    assert problems({"calendar": {"weekday": [name], "between": {"from": "02-29", "to": "02-29"}}}) == []
