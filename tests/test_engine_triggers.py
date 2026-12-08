"""Loading, seeding, change detection, unknown values, `for` timers and replacing, against a fake world."""

import json

import pytest

from engine import Engine, InvalidSpec
from engine_world import Unreadable, device_unreadable
from engine_fakes import (DEV, VAR, FakeWorld, ExplodingWorld, at, engine_with, feed, outcomes, ran_values, spec,
                          temp)

NAN_REPR = {"repr": "nan", "type": "float"}


# ---- loading ----------------------------------------------------------------


def test_invalid_spec_is_refused_and_nothing_is_loaded():
    engine = Engine(FakeWorld())
    with pytest.raises(InvalidSpec) as err:
        engine.load_automation({"id": "t", "name": "T", "when": [{"becoms": 1}], "then": []}, at())
    assert err.value.problems
    assert engine.watched() == (frozenset(), frozenset())
    with pytest.raises(KeyError):
        engine.traces("t")


def test_watched_lists_switched_on_automations_only():
    engine = Engine(FakeWorld(), switch_of=lambda auto_id: auto_id != "off")
    engine.load_automation(spec([temp(above=1), {"variable": VAR, "becomes": "x"}, {"every": "1m"}]), at())
    engine.load_automation(spec([{"device": {"id": 9, "name": "Off"}, "state": "s", "changes": True}],
                                id="off"), at())
    watched = engine.watched()
    assert watched.device_states == {(1, "temp")}
    assert watched.variables == {2}


def test_remove_stops_events_and_unknown_id_raises():
    engine, _ = engine_with(spec([temp(above=5)]), world=FakeWorld(temp=1))
    engine.remove_automation("t")
    feed(engine, [1, 9])
    with pytest.raises(KeyError):
        engine.traces("t")
    with pytest.raises(KeyError):
        engine.remove_automation("t")
    with pytest.raises(KeyError):
        engine.summary("t")


def test_a_switched_off_automation_does_nothing_and_reads_nothing_at_load():
    world = FakeWorld(temp=1)
    engine, world = engine_with(spec([temp(above=5), {"every": "1m"}]), world=world, switch_of=lambda auto_id: False)
    feed(engine, [1, 9])
    engine.tick(at(12, 5))
    assert engine.traces("t") == [] and world.executed == []


def test_the_loaded_spec_is_a_deep_copy_of_the_callers():
    data = spec([temp(above=5)], [{"log": "keep"}], if_=[{"after": "09:00"}])
    engine, world = engine_with(data, world=FakeWorld(temp=1))
    data["when"][0]["above"] = 1000
    data["then"][0]["log"] = "changed"
    data["then"].append({"log": "extra"})
    data["if"][0]["after"] = "23:00"
    feed(engine, [9])
    assert [s["log"] for s in world.executed] == ["keep"]
    assert outcomes(engine) == ["ran"]


# ---- seeding at load ----------------------------------------------------------


def test_a_value_that_cannot_be_read_at_load_leaves_no_baseline_and_records_one_trace():
    engine, world = engine_with(spec([temp(above=5)]))  # nothing readable
    assert outcomes(engine) == ["trigger_unknown"]
    trace = engine.traces("t")[0]
    assert "could not be read at load" in trace.detail
    assert "device 1 has no readable state temp" in trace.detail
    assert trace.fired_by["state"] == "temp" and trace.fired_by["when_index"] == 0
    feed(engine, [99])  # the first event is the baseline: no firing
    assert outcomes(engine) == ["trigger_unknown"] and world.executed == []
    feed(engine, [1, 9], start=at(12, 1))
    assert outcomes(engine) == ["trigger_unknown", "ran"]


def test_a_misspelled_state_is_visible_at_load_for_variables_too():
    engine, _ = engine_with(spec([{"variable": {"id": 77, "name": "x"}, "becomes": "a"}]))
    assert outcomes(engine) == ["trigger_unknown"]
    assert "variable 77 does not exist" in engine.traces("t")[0].detail


def test_a_plain_trigger_never_fires_from_its_seed_but_fires_on_the_first_change_after_load():
    engine, world = engine_with(spec([temp(above=5)]), world=FakeWorld(temp=99))
    engine.tick(at(12, 5))
    assert engine.traces("t") == []
    feed(engine, [1, 6], start=at(12, 6))
    assert ran_values(engine, "previous") == [1] and ran_values(engine) == [6]

    engine, world = engine_with(spec([temp(becomes="on")]), world=FakeWorld(temp="off"))
    feed(engine, ["on"])  # the very first event after load is a change from the seed
    assert outcomes(engine) == ["ran"] and ran_values(engine, "previous") == ["off"]


def test_a_for_comparison_that_already_holds_at_load_starts_its_timer_at_load():
    engine, _ = engine_with(spec([temp(above=-12, **{"for": "30m"})]), world=FakeWorld(temp=-5), now=at(12, 0, 0))
    engine.tick(at(12, 29, 59))
    assert engine.traces("t") == []
    engine.tick(at(12, 30, 0))
    assert outcomes(engine) == ["ran"]
    fired_by = engine.traces("t")[0].fired_by
    assert fired_by["held_for"] == "30m" and fired_by["since"] == at(12, 0, 0).isoformat()
    assert fired_by["value"] == -5


def test_a_for_comparison_that_does_not_hold_at_load_starts_no_timer():
    engine, _ = engine_with(spec([temp(above=5, **{"for": "10m"})]), world=FakeWorld(temp=1))
    engine.tick(at(18, 0, 0))
    assert engine.traces("t") == []


def test_changes_with_for_seed_starts_nothing():
    engine, _ = engine_with(spec([{"variable": VAR, "changes": True, "for": "5m"}]), world=FakeWorld(var="a"))
    engine.tick(at(12, 30, 0))
    assert engine.traces("t") == []


def test_a_junk_value_at_load_is_unknown_and_leaves_no_baseline():
    world = FakeWorld(temp=True)  # a bool is not a number
    engine, _ = engine_with(spec([temp(above=0)]), world=world)
    assert outcomes(engine) == ["trigger_unknown"]
    assert "True" in engine.traces("t")[0].detail and "not a number" in engine.traces("t")[0].detail
    feed(engine, [5])  # baseline
    assert "ran" not in outcomes(engine)


# ---- change detection ---------------------------------------------------------


def test_crossing_fires_once_staying_above_does_not_refire_and_crossing_again_does():
    engine, _ = engine_with(spec([temp(above=5)]), world=FakeWorld(temp=1))
    feed(engine, [6])
    assert outcomes(engine) == ["ran"]
    fired_by = engine.traces("t")[0].fired_by
    assert (fired_by["previous"], fired_by["new"], fired_by["when_index"]) == (1, 6, 0)
    feed(engine, [7, 100, 6], start=at(12, 1))
    assert outcomes(engine) == ["ran"]
    feed(engine, [5, 6], start=at(12, 2))  # 5 is not above 5: it stopped holding
    assert ran_values(engine) == [6, 6]


@pytest.mark.parametrize("cmp, values, fired", [
    ({"below": 5}, [9, 4, 3, 9, 4], [4, 4]),
    ({"at_least": 5}, [4, 5, 6, 4, 5], [5, 5]),
    ({"at_most": 5}, [6, 5, 4, 6, 5], [5, 5]),
    ({"above": 5}, [5, 5.0, 5.0001], [5.0001]),
    ({"changes": True}, [1, 1, 2, 2, 3], [2, 3]),
    ({"becomes": "on"}, ["off", "on", "on", "off", "on"], ["on", "on"]),
])
def test_each_comparison_fires_on_the_change_only(cmp, values, fired):
    engine, _ = engine_with(spec([temp(**cmp)]))
    feed(engine, values)
    assert ran_values(engine) == fired


def test_becomes_does_not_confuse_bool_and_int():
    engine, _ = engine_with(spec([temp(becomes=True)]))
    feed(engine, [False, 1, 1.0, "True"])
    assert ran_values(engine) == []
    feed(engine, [True], start=at(12, 1))
    assert ran_values(engine) == [True]

    engine, _ = engine_with(spec([temp(becomes=1)]))
    feed(engine, [False, True, 0])
    assert ran_values(engine) == []
    feed(engine, [1], start=at(12, 1))
    assert ran_values(engine) == [1]


def test_variable_becomes_is_exact_text():
    engine, _ = engine_with(spec([{"variable": VAR, "becomes": "true"}]))
    for value in ("x", "True", "true ", "TRUE", "true"):
        engine.on_variable(2, value, at())
    assert ran_values(engine) == ["true"]


def test_variable_changes_fires_on_any_text_difference():
    engine, _ = engine_with(spec([{"variable": VAR, "changes": True}]))
    for value in ("a", "a", "A", "A", "b"):
        engine.on_variable(2, value, at())
    assert ran_values(engine) == ["A", "b"]


def test_changes_treats_nan_as_equal_to_nan():
    engine, _ = engine_with(spec([temp(changes=True)]), world=FakeWorld(temp=1.0))
    nan = float("nan")
    feed(engine, [nan, nan, float("nan"), nan])
    assert ran_values(engine) == [NAN_REPR]  # one change (1.0 to NaN), never a repeated NaN
    feed(engine, [2.0], start=at(12, 1))
    assert ran_values(engine) == [NAN_REPR, 2.0]
    assert json.dumps([t.to_dict() for t in engine.traces("t")], allow_nan=False)


# ---- unknown trigger values ---------------------------------------------------


def test_an_unusable_number_is_unknown_and_never_re_arms_a_trigger():
    engine, _ = engine_with(spec([temp(above=5)]), world=FakeWorld(temp=3))
    feed(engine, [7, None, 7, "", 7])
    assert ran_values(engine) == [7]
    assert outcomes(engine) == ["ran", "trigger_unknown"]  # the "" the same day is not recorded again
    note = engine.traces("t")[1]
    assert "None" in note.detail and "not a number" in note.detail
    assert note.fired_by["kind"] == "device" and note.fired_by["state"] == "temp"
    assert all(step["status"] == "not run" for step in note.steps)


def test_each_kind_of_unusable_device_value_is_unknown():
    for junk in (None, float("nan"), float("inf"), "9", True, False, [9], {"a": 9}):
        engine, world = engine_with(spec([temp(above=5)]), world=FakeWorld(temp=3))
        feed(engine, [7, junk, 7])
        assert ran_values(engine) == [7], junk
        assert outcomes(engine) == ["ran", "trigger_unknown"], junk


def test_unknown_trigger_values_are_recorded_once_a_day_not_once_an_event():
    engine, _ = engine_with(spec([temp(above=5)]), world=FakeWorld(temp=3))
    feed(engine, [None, None, None])
    feed(engine, [None], start=at(12, 1, day=8))
    assert outcomes(engine) == ["trigger_unknown", "trigger_unknown"]


def test_variable_text_that_is_not_a_number_is_unknown_not_a_re_arm():
    engine, _ = engine_with(spec([{"variable": VAR, "above": 5}]), world=FakeWorld(var="1"))
    for value in ("7", "", "7", "abc", "n/a", "nan", "inf", "8", "x", "6.5"):
        engine.on_variable(2, value, at())
    assert ran_values(engine) == ["7"]  # "8" and "6.5" arrive while it still holds


def test_a_bool_device_state_never_fires_a_numeric_trigger():
    engine, world = engine_with(spec([temp(above=0)]), world=FakeWorld())
    feed(engine, [False, True, False, True])
    assert "ran" not in outcomes(engine) and world.executed == []


def test_an_unknown_value_in_the_middle_of_a_hold_does_not_restart_it():
    engine, _ = engine_with(spec([temp(above=-12, **{"for": "30m"})]), world=FakeWorld(temp=-5), now=at(12, 0))
    engine.on_device_state(1, "temp", None, at(12, 10))
    engine.on_device_state(1, "temp", -5, at(12, 11))
    engine.tick(at(12, 29, 59))
    assert ran_values(engine, "value") == []
    engine.tick(at(12, 30))
    assert ran_values(engine, "since") == [at(12, 0).isoformat()]


def test_an_unknown_value_while_idle_does_not_start_a_timer_and_one_while_firing_does_not_re_arm():
    engine, world = engine_with(spec([temp(above=5, **{"for": "10m"})]), world=FakeWorld(temp=1))
    engine.on_device_state(1, "temp", None, at(12, 0))
    engine.tick(at(13, 0))
    assert ran_values(engine) == []
    world.devices[(1, "temp")] = 9
    engine.on_device_state(1, "temp", 9, at(13, 1))
    engine.tick(at(13, 11))
    assert outcomes(engine).count("ran") == 1
    engine.on_device_state(1, "temp", None, at(13, 12))
    engine.on_device_state(1, "temp", 9, at(13, 13))
    engine.tick(at(14, 0))
    assert outcomes(engine).count("ran") == 1  # it never stopped holding, so it does not fire again


# ---- for ------------------------------------------------------------------------


def hold_engine(temp_value=9, world=None):
    world = world or FakeWorld(temp=temp_value)
    engine, _ = engine_with(spec([temp(above=5, **{"for": "10m"})]), world=world, now=at(12, 0, 0))
    return engine, world


def test_for_cancelled_when_comparison_stops_one_second_before():
    engine, _ = hold_engine()
    engine.on_device_state(1, "temp", 2, at(12, 9, 59))
    engine.tick(at(12, 10, 0))
    engine.tick(at(12, 30, 0))
    assert engine.traces("t") == []


def test_for_fires_at_d_exactly_once_and_again_only_after_stopping_and_holding_for_d_again():
    engine, world = hold_engine()
    engine.tick(at(12, 9, 59))
    assert engine.traces("t") == []
    engine.tick(at(12, 10, 0))
    assert outcomes(engine) == ["ran"]
    engine.on_device_state(1, "temp", 12, at(12, 12, 0))
    engine.tick(at(13, 0, 0))
    assert outcomes(engine) == ["ran"]
    engine.on_device_state(1, "temp", 1, at(13, 1, 0))
    engine.on_device_state(1, "temp", 9, at(13, 2, 0))
    world.devices[(1, "temp")] = 9
    engine.tick(at(13, 11, 59))
    assert outcomes(engine) == ["ran"]
    engine.tick(at(13, 12, 0))
    assert outcomes(engine) == ["ran", "ran"]


def test_for_timer_is_not_restarted_by_values_that_keep_holding():
    engine, _ = hold_engine()
    engine.on_device_state(1, "temp", 10, at(12, 8, 0))
    engine.tick(at(12, 10, 0))
    assert outcomes(engine) == ["ran"]


def test_for_is_detected_on_an_event_that_arrives_after_d_and_uses_the_value_that_held():
    engine, _ = hold_engine()
    engine.on_device_state(1, "temp", 1, at(12, 20, 0))  # held for 20 minutes before dropping
    assert outcomes(engine) == ["ran"]
    assert engine.traces("t")[0].fired_by["value"] == 9


def test_for_re_reads_the_value_and_fires_when_it_still_holds():
    engine, world = hold_engine()
    world.devices[(1, "temp")] = 12  # no event arrived, but it still holds
    engine.tick(at(12, 10, 0))
    assert outcomes(engine) == ["ran"]
    fired_by = engine.traces("t")[0].fired_by
    assert (fired_by["value"], fired_by["held_for"], fired_by["since"]) == (12, "10m", at(12, 0).isoformat())


def test_for_re_reads_the_value_and_cancels_when_it_no_longer_holds():
    engine, world = hold_engine()
    world.devices[(1, "temp")] = 2  # the event that said so was lost
    engine.tick(at(12, 10, 0))
    assert engine.traces("t") == []
    world.devices[(1, "temp")] = 9
    engine.tick(at(13, 0, 0))
    assert engine.traces("t") == []  # the timer was cancelled, not paused


def test_for_that_cannot_be_re_read_does_not_fire_stays_timing_and_fires_once_readable():
    engine, world = hold_engine()
    del world.devices[(1, "temp")]
    engine.tick(at(12, 10, 0))
    engine.tick(at(12, 11, 0))
    assert outcomes(engine) == ["trigger_unknown"] and world.executed == []
    assert "device 1 has no readable state temp" in engine.traces("t")[0].detail
    world.devices[(1, "temp")] = 9
    engine.tick(at(12, 12, 0))
    assert outcomes(engine) == ["trigger_unknown", "ran"]


def test_for_whose_re_read_is_junk_is_unknown_too():
    engine, world = hold_engine()
    world.devices[(1, "temp")] = None
    engine.tick(at(12, 10, 0))
    assert outcomes(engine) == ["trigger_unknown"] and world.executed == []
    assert "not a number" in engine.traces("t")[0].detail


def test_for_unknown_re_read_is_recorded_once_a_day_per_trigger():
    engine, world = hold_engine()
    del world.devices[(1, "temp")]
    for minute in range(10, 20):
        engine.tick(at(12, minute))
    engine.tick(at(12, 20, day=8))
    assert outcomes(engine) == ["trigger_unknown", "trigger_unknown"]


def test_changes_with_for_fires_after_no_further_change_and_re_reads_the_value():
    world = FakeWorld(var="a")
    engine, _ = engine_with(spec([{"variable": VAR, "changes": True, "for": "5m"}]), world=world)
    engine.tick(at(12, 30, 0))
    assert engine.traces("t") == []
    engine.on_variable(2, "b", at(12, 31, 0))
    world.variables[2] = "c"
    engine.on_variable(2, "c", at(12, 35, 0))  # restarts the wait
    engine.tick(at(12, 39, 59))
    assert engine.traces("t") == []
    engine.tick(at(12, 40, 0))
    assert outcomes(engine) == ["ran"]
    assert engine.traces("t")[0].fired_by["value"] == "c"
    engine.tick(at(13, 0, 0))
    assert outcomes(engine) == ["ran"]


def test_changes_with_for_treats_a_different_re_read_as_a_change_seen_now_and_waits_again():
    world = FakeWorld(var="a")
    engine, _ = engine_with(spec([{"variable": VAR, "changes": True, "for": "5m"}]), world=world)
    engine.on_variable(2, "b", at(12, 31, 0))
    world.variables[2] = "z"  # changed again, event lost
    engine.tick(at(12, 36, 0))
    assert engine.traces("t") == []
    engine.tick(at(12, 40, 59))
    assert engine.traces("t") == []
    engine.tick(at(12, 41, 0))
    assert outcomes(engine) == ["ran"]
    fired_by = engine.traces("t")[0].fired_by
    assert (fired_by["value"], fired_by["since"]) == ("z", at(12, 36, 0).isoformat())


# ---- replacing ---------------------------------------------------------------------


def test_replacing_with_only_a_new_name_keeps_the_running_hold():
    item = temp(above=5, **{"for": "30m"})
    engine, _ = engine_with(spec([item]), world=FakeWorld(temp=9), now=at(12, 0))
    engine.load_automation(spec([dict(item)], name="Renamed"), at(12, 26))
    engine.tick(at(12, 29, 59))
    assert engine.traces("t") == []
    engine.tick(at(12, 30))
    assert outcomes(engine) == ["ran"]
    assert engine.traces("t")[0].fired_by["since"] == at(12, 0).isoformat()


def test_replacing_with_a_changed_item_reseeds_it_and_starts_its_hold_again():
    engine, _ = engine_with(spec([temp(above=5, **{"for": "30m"})]), world=FakeWorld(temp=9), now=at(12, 0))
    engine.load_automation(spec([temp(above=6, **{"for": "30m"})]), at(12, 26))
    engine.tick(at(12, 30))
    assert engine.traces("t") == []
    engine.tick(at(12, 56))
    assert outcomes(engine) == ["ran"]
    assert engine.traces("t")[0].fired_by["since"] == at(12, 26).isoformat()


def test_replacing_keeps_an_identical_items_value_and_reseeds_a_changed_one():
    world = FakeWorld(temp=1)
    engine, _ = engine_with(spec([temp(above=5)]), world=world)
    feed(engine, [9])
    assert outcomes(engine) == ["ran"]
    engine.load_automation(spec([temp(above=5)], name="Changed"), at(12, 1))
    feed(engine, [9], start=at(12, 2))  # same item: previous value 9 kept, so no change
    assert outcomes(engine) == ["ran"]
    feed(engine, [1, 9], start=at(12, 3))
    assert outcomes(engine) == ["ran", "ran"]

    world.devices[(1, "temp")] = 9
    engine.load_automation(spec([temp(above=6)]), at(12, 5))  # a changed item is seeded afresh
    feed(engine, [9], start=at(12, 6))
    assert outcomes(engine) == ["ran", "ran"]


def test_replacing_one_automation_keeps_another_pending_for_timer_and_baseline():
    world = FakeWorld(temp=1)
    world.devices[(1, "hum")] = 40
    engine = Engine(world)
    engine.load_automation(spec([temp(above=5, **{"for": "10m"})], id="slow"), at(12, 0, 0))
    engine.load_automation(spec([{"device": DEV, "state": "hum", "above": 50}], id="edge"), at(12, 0, 0))
    engine.load_automation(spec([{"every": "1h"}], id="other"), at(12, 0, 0))
    engine.on_device_state(1, "temp", 9, at(12, 0, 0))  # starts slow's timer
    world.devices[(1, "temp")] = 9
    engine.load_automation(spec([{"every": "2h"}], id="other", name="New"), at(12, 5, 0))
    engine.on_device_state(1, "hum", 60, at(12, 6, 0))  # crosses: must fire, not be a new baseline
    assert outcomes(engine, "edge") == ["ran"]
    engine.tick(at(12, 10, 0))
    assert outcomes(engine, "slow") == ["ran"]
    assert engine.traces("other") == []


# ---- one firing per event ------------------------------------------------------------


def test_one_event_matching_two_when_items_causes_one_firing_and_both_keep_their_state():
    items = [{"device": DEV, "state": "s", "becomes": "on"}, {"device": DEV, "state": "s", "changes": True}]
    world = FakeWorld()
    world.devices[(1, "s")] = "off"
    engine, _ = engine_with(spec(items), world=world)
    engine.on_device_state(1, "s", "on", at())
    assert outcomes(engine) == ["ran"] and engine.traces("t")[0].fired_by["when_index"] == 0
    engine.on_device_state(1, "s", "off", at(12, 1))  # only the second item matches; it saw "on" before
    assert [t.fired_by["when_index"] for t in engine.traces("t")] == [0, 1]
    assert len(world.executed) == 2


def test_a_hold_that_ended_before_an_event_is_not_absorbed_by_the_one_firing_rule():
    items = [temp(above=25, **{"for": "5m"}), temp(becomes=40)]
    engine, _ = engine_with(spec(items), world=FakeWorld(temp=30))
    engine.on_device_state(1, "temp", 40, at(12, 6))  # no tick came: the hold ended before this event
    assert outcomes(engine) == ["ran", "ran"]
    assert [t.fired_by["when_index"] for t in engine.traces("t")] == [0, 1]

    world = FakeWorld(temp=30)
    engine, _ = engine_with(spec(items), world=world)
    engine.tick(at(12, 5, 30))  # a tick came first: the same two firings
    engine.on_device_state(1, "temp", 40, at(12, 6))
    assert [t.fired_by["when_index"] for t in engine.traces("t")] == [0, 1]


def test_exploding_world_is_never_touched_by_a_trigger_that_does_not_fire():
    world = ExplodingWorld(temp=1)
    engine, _ = engine_with(spec([temp(above=5)]), world=world)
    feed(engine, [2, 3, None, 4])
    assert world.touched == [] and outcomes(engine) == ["trigger_unknown"]


# ---- events from a device that cannot be read (disabled or in an error state) ----------------------------------


def unreadable(why="device 1 (Sensor) is in an error state (timeout), so its state may be stale"):
    return Unreadable(why)


def test_unreadable_reason_matches_the_wording_of_a_condition_read():
    assert device_unreadable(1, "Sensor", False, "") == \
        "device 1 (Sensor) is disabled in Indigo, so its state may be stale"
    assert device_unreadable(1, "Sensor", True, "timeout") == \
        "device 1 (Sensor) is in an error state (timeout), so its state may be stale"
    assert device_unreadable(1, "Sensor", True, "") is None and device_unreadable(1, "Sensor", True, None) is None


@pytest.mark.parametrize("why", ["device 1 (Sensor) is disabled in Indigo, so its state may be stale",
                                 "device 1 (Sensor) is in an error state (timeout), so its state may be stale"])
@pytest.mark.parametrize("comparison", [{"becomes": 9}, {"changes": True}, {"above": 5}, {"at_most": 5}])
def test_an_update_from_an_unreadable_device_never_fires_and_the_trace_names_device_and_reason(why, comparison):
    engine, _ = engine_with(spec([temp(**comparison)]), world=FakeWorld(temp=1))
    engine.on_device_states(1, {"temp": Unreadable(why)}, at(12, 0, 1))
    assert outcomes(engine) == ["trigger_unknown"]
    trace = engine.traces("t")[0]
    assert why in trace.detail and trace.fired_by["state"] == "temp"


def test_an_unknown_event_leaves_prev_untouched_so_the_next_real_change_is_judged_against_it():
    engine, _ = engine_with(spec([temp(becomes=9)]), world=FakeWorld(temp=1))
    engine.on_device_states(1, {"temp": unreadable()}, at(12, 0, 1))
    engine.on_device_state(1, "temp", 9, at(12, 0, 2))  # 1 -> 9: still a change to the target
    assert outcomes(engine) == ["trigger_unknown", "ran"]


def test_an_unknown_event_does_not_cancel_a_for_timer():
    engine, world = engine_with(spec([temp(above=5, **{"for": "10m"})]), world=FakeWorld(temp=1), now=at(12, 0))
    engine.on_device_state(1, "temp", 7, at(12, 1))  # the timer starts
    world.devices[(1, "temp")] = 7
    engine.on_device_states(1, {"temp": unreadable()}, at(12, 2))
    engine.tick(at(12, 10, 59))
    assert "ran" not in outcomes(engine)
    engine.tick(at(12, 11))
    assert ran_values(engine, "since") == [at(12, 1).isoformat()]  # the original start, not a restarted one


def test_an_unknown_event_does_not_start_a_for_timer():
    engine, world = engine_with(spec([temp(above=5, **{"for": "10m"})]), world=FakeWorld(temp=1), now=at(12, 0))
    world.devices[(1, "temp")] = 7  # it holds in the world, but no real value ever arrived
    engine.on_device_states(1, {"temp": unreadable()}, at(12, 2))
    engine.tick(at(12, 30))
    assert "ran" not in outcomes(engine)


def test_an_unknown_event_is_reported_once_a_day_per_trigger():
    engine, _ = engine_with(spec([temp(becomes=9)]), world=FakeWorld(temp=1))
    for minute in (1, 2, 3):
        engine.on_device_states(1, {"temp": unreadable()}, at(12, minute))
    assert outcomes(engine) == ["trigger_unknown"]
    engine.on_device_states(1, {"temp": unreadable()}, at(12, 0, day=8))
    assert outcomes(engine) == ["trigger_unknown", "trigger_unknown"]


def test_a_change_to_the_target_while_unreadable_fires_once_when_the_device_is_readable_again():
    engine, _ = engine_with(spec([temp(becomes=9)]), world=FakeWorld(temp=1))
    engine.on_device_states(1, {"temp": unreadable()}, at(12, 0, 1))  # the real value is 9 meanwhile
    engine.on_device_states(1, {"temp": 9}, at(12, 0, 2))  # recovery: the callback queued the current value
    engine.on_device_states(1, {"temp": 9}, at(12, 0, 3))  # a second recovery report: already holds, no refire
    assert outcomes(engine) == ["trigger_unknown", "ran"]


def test_recovery_with_the_remembered_value_unchanged_fires_nothing():
    engine, _ = engine_with(spec([temp(becomes=9), {"device": DEV, "state": "temp", "changes": True}]),
                            world=FakeWorld(temp=9))
    engine.on_device_states(1, {"temp": unreadable()}, at(12, 0, 1))
    engine.on_device_states(1, {"temp": 9}, at(12, 0, 2))
    assert "ran" not in outcomes(engine)


def test_a_readable_device_with_the_unreadable_marker_absent_behaves_as_before():
    engine, _ = engine_with(spec([temp(becomes=9)]), world=FakeWorld(temp=1))
    feed(engine, [1, 9, 9, 1, 9])
    assert outcomes(engine) == ["ran", "ran"]


def test_unreadable_wording_says_disabled_when_both_are_wrong():
    assert device_unreadable(1, "Sensor", False, "timeout") == \
        "device 1 (Sensor) is disabled in Indigo, so its state may be stale"


def _blind_for_hold(comparison, start_value, now=at(12, 0)):
    """A `for 10m` trigger whose hold started at 12:01, then the device goes bad and every re-read fails."""
    engine, world = engine_with(spec([temp(**comparison, **{"for": "10m"})]), world=FakeWorld(temp=1), now=now)
    engine.on_device_state(1, "temp", start_value, at(12, 1))
    engine.on_device_states(1, {"temp": unreadable()}, at(12, 2))
    del world.devices[(1, "temp")]  # while the device is bad, reading it raises CannotRead
    for when in (at(12, 11), at(12, 12), at(12, 20)):
        engine.tick(when)
    assert "ran" not in outcomes(engine)
    return engine, world


def test_a_recovery_value_that_no_longer_holds_cancels_a_hold_that_ran_its_time_while_blind():
    engine, world = _blind_for_hold({"above": 5}, 7)
    world.devices[(1, "temp")] = 2
    engine.on_device_states(1, {"temp": 2}, at(12, 30))  # recovery
    engine.tick(at(12, 31))
    engine.tick(at(12, 45))
    assert "ran" not in outcomes(engine)


def test_a_recovery_value_that_still_holds_is_confirmed_by_the_next_reread_with_the_original_start():
    engine, world = _blind_for_hold({"above": 5}, 7)
    world.devices[(1, "temp")] = 7
    engine.on_device_states(1, {"temp": 7}, at(12, 30))
    assert "ran" not in outcomes(engine)  # the event alone does not fire the stale hold
    engine.tick(at(12, 31))
    assert ran_values(engine, "since") == [at(12, 1).isoformat()] and ran_values(engine, "value") == [7]


def test_an_unknown_event_after_the_hold_deadline_does_not_fire_the_hold():
    engine, world = engine_with(spec([temp(above=5, **{"for": "10m"})]), world=FakeWorld(temp=1), now=at(12, 0))
    engine.on_device_state(1, "temp", 7, at(12, 1))
    engine.on_device_states(1, {"temp": unreadable()}, at(12, 12))  # past 12:11, before any tick
    assert "ran" not in outcomes(engine)


def test_changes_for_after_a_blind_period_restarts_the_wait_from_a_different_recovery_value():
    engine, world = _blind_for_hold({"changes": True}, 3)
    world.devices[(1, "temp")] = 5
    engine.on_device_states(1, {"temp": 5}, at(12, 30))
    assert "ran" not in outcomes(engine)
    engine.tick(at(12, 39))
    assert "ran" not in outcomes(engine)
    engine.tick(at(12, 40))
    assert ran_values(engine, "since") == [at(12, 30).isoformat()]


def test_changes_for_after_a_blind_period_with_an_equal_recovery_value_is_left_to_the_tick():
    engine, world = _blind_for_hold({"changes": True}, 3)
    world.devices[(1, "temp")] = 3
    engine.on_device_states(1, {"temp": 3}, at(12, 30))
    assert "ran" not in outcomes(engine)
    engine.tick(at(12, 31))
    assert ran_values(engine, "since") == [at(12, 1).isoformat()]


def test_the_blind_flag_does_not_stick_once_a_real_value_has_been_seen():
    engine, world = engine_with(spec([temp(above=5, **{"for": "10m"})]), world=FakeWorld(temp=1), now=at(12, 0))
    engine.on_device_states(1, {"temp": unreadable()}, at(12, 1))
    engine.on_device_state(1, "temp", 7, at(12, 2))  # a real value: the flag is spent, a hold starts
    engine.on_device_state(1, "temp", 8, at(12, 13))  # every event since 12:02 was real: the shortcut is sound
    assert ran_values(engine, "since") == [at(12, 2).isoformat()]


def test_the_blind_flag_is_carried_when_an_identical_automation_is_replaced():
    engine, world = engine_with(spec([temp(above=5, **{"for": "10m"})]), world=FakeWorld(temp=1), now=at(12, 0))
    engine.on_device_state(1, "temp", 7, at(12, 1))
    engine.on_device_states(1, {"temp": unreadable()}, at(12, 2))
    engine.load_automation(spec([temp(above=5, **{"for": "10m"})]), at(12, 5))  # same item, replaced
    engine.on_device_state(1, "temp", 2, at(12, 30))
    assert "ran" not in outcomes(engine)


def test_the_unreadable_reason_has_its_own_daily_trace_slot_apart_from_other_unknowns():
    engine, _ = engine_with(spec([temp(above=5)]), world=FakeWorld(temp=1))
    engine.on_device_state(1, "temp", None, at(12, 1))  # not a number
    engine.on_device_states(1, {"temp": unreadable()}, at(12, 2))
    assert outcomes(engine) == ["trigger_unknown", "trigger_unknown"]
    assert "not a number" in engine.traces("t")[0].detail
    assert "error state (timeout)" in engine.traces("t")[1].detail and "Sensor" in engine.traces("t")[1].detail
    engine.on_device_states(1, {"temp": unreadable()}, at(12, 3))
    engine.on_device_state(1, "temp", None, at(12, 4))
    assert len(outcomes(engine)) == 2  # each reason is limited to once a day
    engine.on_device_states(1, {"temp": unreadable()}, at(12, 0, day=8))
    assert len(outcomes(engine)) == 3


def test_a_device_in_error_at_load_has_no_baseline_so_a_recovery_value_fires_nothing():
    engine, world = engine_with(spec([temp(becomes=9)]), world=FakeWorld())  # the state cannot be read at load
    assert "could not be read at load" in engine.traces("t")[0].detail
    engine.on_device_states(1, {"temp": unreadable()}, at(12, 0, 1))
    engine.on_device_states(1, {"temp": 9}, at(12, 0, 2))  # the recovery value becomes the baseline
    assert "ran" not in outcomes(engine)
    engine.on_device_state(1, "temp", 1, at(12, 0, 3))
    engine.on_device_state(1, "temp", 9, at(12, 0, 4))
    assert outcomes(engine).count("ran") == 1  # from then on it is an ordinary trigger


def test_an_unreadable_device_event_does_not_stop_a_variable_trigger_of_the_same_automation():
    engine, _ = engine_with(spec([temp(becomes=9), {"variable": VAR, "becomes": "x"}]),
                            world=FakeWorld(temp=1, var="a"))
    engine.on_device_states(1, {"temp": unreadable()}, at(12, 0, 1))
    engine.on_variable(2, "x", at(12, 0, 2))
    assert outcomes(engine) == ["trigger_unknown", "ran"]
    assert engine.traces("t")[1].fired_by["kind"] == "variable"
