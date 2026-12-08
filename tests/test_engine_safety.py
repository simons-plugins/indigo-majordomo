"""Second review round: enabling and replacing, the ring, the runaway breaker, load-time time triggers."""

from datetime import timedelta

from engine import Engine, RUNAWAY_LIMIT, RUNAWAY_WINDOW_SECONDS
from engine_fakes import (DEV, VAR, FakeWorld, at, engine_with, logs, outcomes, ran_values, self_toggling, spec,
                          temp)


class RecordingWorld(FakeWorld):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.reads = []

    def read_device_state(self, device_id, state):
        self.reads.append(("device", device_id, state))
        return super().read_device_state(device_id, state)

    def read_variable(self, variable_id):
        self.reads.append(("variable", variable_id))
        return super().read_variable(variable_id)

    def sun_times(self, day):
        self.reads.append(("sun", day))
        return super().sun_times(day)


# ---- switching on and replacing ------------------------------------------------------------


def switches(**on):
    """A `switch_of` for the engine: the Indigo device's on/off per rule id (on unless said); change the dict to flip it."""
    return on, lambda auto_id: on.get(auto_id, True)



def test_a_version_loaded_switched_off_keeps_no_state_so_a_repeat_event_after_switching_on_does_not_fire():
    item = {"device": DEV, "state": "onOffState", "becomes": "on"}
    world = FakeWorld()
    world.devices[(1, "onOffState")] = "off"
    state, switch_of = switches()
    engine, _ = engine_with(spec([item]), world=world, now=at(12), switch_of=switch_of)
    engine.on_device_state(1, "onOffState", "off", at(12, 1))
    state["t"] = False
    engine.load_automation(spec([item]), at(12, 2))
    world.devices[(1, "onOffState")] = "on"  # turned on while switched off
    state["t"] = True
    engine.load_automation(spec([item]), at(13))
    engine.on_device_state(1, "onOffState", "on", at(13, 5))
    assert outcomes(engine) == []


def test_a_version_switched_off_with_set_switch_carries_its_stale_baseline_into_no_reload():
    item = {"device": DEV, "state": "onOffState", "becomes": "on"}
    world = FakeWorld()
    world.devices[(1, "onOffState")] = "off"
    state, switch_of = switches()
    engine, _ = engine_with(spec([item]), world=world, now=at(12), switch_of=switch_of)
    engine.set_switch("t", False, at(12, 1))  # it was running with baseline "off"; now switched off, baseline stale
    world.devices[(1, "onOffState")] = "on"  # turned on while it was off
    state["t"] = True  # its device is on again when the file reloads
    engine.load_automation(spec([item]), at(12, 2))
    engine.on_device_state(1, "onOffState", "on", at(12, 3))
    assert outcomes(engine) == []  # the stale "off" was not carried: "on" is the baseline now, not a change


def test_loading_a_switched_off_automation_on_seeds_baselines_so_the_next_change_fires():
    world = FakeWorld(temp=1)
    state, switch_of = switches(t=False)
    engine, _ = engine_with(spec([temp(above=5)]), world=world, switch_of=switch_of)
    assert engine.summary("t")["switched"] is False  # the first load really was switched off
    state["t"] = True
    engine.load_automation(spec([temp(above=5)]), at(12, 1))
    engine.on_device_state(1, "temp", 9, at(12, 2))  # a change from the seed, not a first value
    assert outcomes(engine) == ["ran"]


def test_a_for_timer_does_not_survive_switching_off_and_starts_again_when_switched_on():
    item = temp(above=25, **{"for": "30m"})
    world = FakeWorld(temp=30)
    state, switch_of = switches()
    engine, _ = engine_with(spec([item]), world=world, now=at(10), switch_of=switch_of)
    state["t"] = False
    engine.load_automation(spec([item]), at(10, 5))
    state["t"] = True
    engine.load_automation(spec([item]), at(11, 55))
    engine.tick(at(11, 56))
    engine.tick(at(12, 24, 59))
    assert engine.traces("t") == []
    engine.tick(at(12, 25))
    assert engine.traces("t")[0].fired_by["since"] == at(11, 55).isoformat()


def test_a_switched_off_automation_makes_no_world_reads_at_load():
    world = RecordingWorld(temp=1, var="x")
    items = [temp(above=5), {"variable": VAR, "changes": True}, {"time": "sunset"}, {"every": "1m"}]
    engine, _ = engine_with(spec(items), world=world, switch_of=lambda auto_id: False)
    engine.load_automation(spec(items, name="again"), at(12, 1))
    assert world.reads == []


def test_two_when_items_due_in_the_same_tick_make_two_firings():
    engine, world = engine_with(spec([{"every": "1m"}, {"every": "1m"}]))
    engine.tick(at(12, 1))
    assert outcomes(engine) == ["ran", "ran"]
    assert [t.fired_by["when_index"] for t in engine.traces("t")] == [0, 1]


def test_a_step_that_replaces_its_own_automation_and_then_raises_leaves_the_run_abandoned():
    for error in (RuntimeError("late"), KeyboardInterrupt()):
        world = FakeWorld()
        engine, _ = engine_with(spec([{"every": "1m"}], [{"log": "one"}, {"log": "two"}]), world=world)

        def hook(step, engine=engine, error=error):
            engine.load_automation(spec([{"every": "1h"}], [{"log": "new"}], name="N"), at(12, 1))
            raise error

        world.on_execute = hook
        try:
            engine.tick(at(12, 1))
        except KeyboardInterrupt:
            pass
        assert outcomes(engine) == ["abandoned"], error
        assert [s["status"] for s in engine.traces("t")[0].steps] == ["failed", "not run"]


def test_an_event_exactly_at_since_plus_d_ends_the_hold_and_one_second_earlier_cancels_it():
    item = temp(above=5, **{"for": "10m"})
    engine, _ = engine_with(spec([item]), world=FakeWorld(temp=9), now=at(12, 0, 0))
    engine.on_device_state(1, "temp", 1, at(12, 10, 0))
    assert outcomes(engine) == ["ran"]
    engine, _ = engine_with(spec([item]), world=FakeWorld(temp=9), now=at(12, 0, 0))
    engine.on_device_state(1, "temp", 1, at(12, 9, 59))
    assert outcomes(engine) == []


def test_a_late_interval_tick_followed_by_a_clock_set_back_reschedules_from_the_new_time():
    engine, _ = engine_with(spec([{"every": "10m"}]), now=at(12, 0, 0))
    engine.tick(at(12, 55, 0))  # fires once, back on the grid at 13:00
    engine.tick(at(12, 30, 0))  # set back by 25 minutes: more than D before the last scheduled point (12:50)
    engine.tick(at(12, 39, 59))
    assert len(engine.traces("t")) == 1
    engine.tick(at(12, 40, 0))
    assert len(engine.traces("t")) == 2


def test_a_replace_does_not_record_the_days_trigger_unknown_twice():
    world = FakeWorld()
    world.sun_error = "no location"
    engine, _ = engine_with(spec([{"time": "sunset"}]), now=at(12), world=world)
    engine.tick(at(16, 0, 0))
    engine.load_automation(spec([{"time": "sunset"}], name="Renamed"), at(16, 1))
    engine.tick(at(16, 2))
    assert outcomes(engine) == ["trigger_unknown"]

    world = FakeWorld(temp=9)
    engine, _ = engine_with(spec([temp(above=5, **{"for": "10m"})]), world=world, now=at(12))
    del world.devices[(1, "temp")]
    engine.tick(at(12, 10))
    engine.load_automation(spec([temp(above=5, **{"for": "10m"})], name="Renamed"), at(12, 11))
    engine.tick(at(12, 12))
    assert outcomes(engine) == ["trigger_unknown"]  # the replace itself reads nothing for the carried item


# ---- time triggers at load and on replace -----------------------------------------------------------


def test_an_occurrence_due_just_before_the_load_is_recorded_missed_not_fired():
    engine, world = engine_with(spec([{"time": "15:00"}]), now=at(15, 5))
    assert outcomes(engine) == ["missed"]
    trace = engine.traces("t")[0]
    assert "before the engine loaded" in trace.detail and "may already have run" in trace.detail
    assert trace.fired_by["occurrence"] == at(15, 0).isoformat()
    engine.tick(at(15, 6))
    engine.tick(at(16, 0))
    assert outcomes(engine) == ["missed"] and world.executed == []

    engine, _ = engine_with(spec([{"time": "15:00"}]), now=at(15, 15, 0))  # exactly at the grace
    assert outcomes(engine) == ["missed"]
    engine, _ = engine_with(spec([{"time": "15:00"}]), now=at(15, 15, 1))  # beyond it: nothing to say
    assert outcomes(engine) == []


def test_replacing_with_an_identical_time_item_keeps_its_handled_occurrences():
    engine, world = engine_with(spec([{"time": "15:00"}]), now=at(12))
    engine.tick(at(15, 0))
    engine.load_automation(spec([{"time": "15:00"}], name="Renamed"), at(15, 5))
    engine.tick(at(15, 6))
    assert outcomes(engine) == ["ran"] and len(world.executed) == 1  # not fired again, no load-time missed

    engine.load_automation(spec([{"time": "15:30"}]), at(15, 40))  # a changed item is a fresh one
    assert outcomes(engine) == ["ran", "missed"]


def test_replacing_with_an_identical_every_item_keeps_its_next_due_point():
    engine, _ = engine_with(spec([{"every": "10m"}]), now=at(12, 0, 0))
    engine.load_automation(spec([{"every": "10m"}], name="Renamed"), at(12, 7, 0))
    engine.tick(at(12, 10, 0))
    assert len(engine.traces("t")) == 1
    engine.load_automation(spec([{"every": "20m"}]), at(12, 15, 0))
    engine.tick(at(12, 20, 0))
    assert len(engine.traces("t")) == 1  # a changed item starts again from its load


def test_a_clock_corrected_backwards_lets_the_real_days_fire_again():
    engine, world = engine_with(spec([{"time": "15:00"}]), now=at(12, day=7))
    engine.tick(at(15, 0, day=10))  # the clock was three days ahead
    assert outcomes(engine) == ["missed", "ran"]
    engine.tick(at(15, 0, day=8))  # corrected
    engine.tick(at(15, 0, day=9))
    # day 8 also reports the day-7 occurrence it never saw; the real days 8 and 9 fire
    assert outcomes(engine) == ["missed", "ran", "missed", "ran", "ran"]


# ---- the ring never evicts a live trace -----------------------------------------------------------------


def long_run_engine(mode, delay="1h"):
    world = FakeWorld(temp=0)
    return engine_with(spec([temp(changes=True)], [{"log": "a"}, {"delay": delay}, {"log": "b"}], mode=mode),
                       world=world)


def test_a_running_trace_is_never_evicted_the_oldest_finished_one_goes_instead():
    engine, world = long_run_engine("skip")
    for i in range(1, 52):
        engine.on_device_state(1, "temp", i, at(12, 0, i))
    kept = engine.traces("t")
    assert len(kept) == 50 and kept[0].outcome == "running"
    summary = engine.summary("t")
    assert summary["dropped"] == {"skipped_busy": 1}
    assert summary["kept"] + sum(summary["dropped"].values()) == 51
    engine.tick(at(13, 1))
    assert engine.traces("t")[0].outcome == "ran" and logs(world) == ["a", "b"]


def test_queued_traces_are_never_evicted_either_and_the_counts_add_up():
    engine, _ = long_run_engine("queue")
    for i in range(1, 80):
        engine.on_device_state(1, "temp", i, at(12, 0, i % 59))
    kept = engine.traces("t")
    assert sum(t.outcome == "running" for t in kept) == 1 and sum(t.outcome == "queued" for t in kept) == 10
    summary = engine.summary("t")
    assert set(summary["dropped"]) == {"skipped_busy"}
    assert summary["kept"] + sum(summary["dropped"].values()) == 79


# ---- the runaway breaker ------------------------------------------------------------------------------------


def test_a_self_triggering_automation_stops_after_thirty_runs_and_the_pending_list_stops_growing():
    assert (RUNAWAY_LIMIT, RUNAWAY_WINDOW_SECONDS) == (30, 60)
    engine, world = self_toggling("skip", [{"log": "one"}], limit=None)
    engine.load_automation(spec([{"every": "1m"}], id="other"), at(11, 59))
    engine.on_device_state(1, "s", 100, at())
    assert logs(world) == ["one"] * 30 and engine._pending == []
    assert outcomes(engine) == ["ran"] * 30 + ["tripped"]
    trace = engine.traces("t")[-1]
    assert "31 runs" in trace.detail and "60 seconds" in trace.detail
    assert engine.summary("t")["tripped"] is True
    engine.on_device_state(1, "s", 500, at(12, 0, 30))  # nothing more: no firing and no trace
    engine.tick(at(12, 0, 40))
    assert logs(world).count("one") == 30 and len(engine.traces("t")) == 31 and engine._pending == []
    engine.tick(at(12, 1, 0))  # the other automation is unaffected
    assert outcomes(engine, "other") == ["ran", "ran"] and engine.summary("other")["tripped"] is False


def test_the_breaker_abandons_current_and_queued_runs_and_loading_again_clears_it():
    world = FakeWorld(var="x")
    data = spec([{"variable": VAR, "changes": True}], [{"log": "a"}, {"delay": "10m"}, {"log": "b"}], mode="restart")
    engine, _ = engine_with(data, world=world)
    for n in range(31):
        engine.on_variable(2, f"g{n}", at(12, 0, n))
    assert outcomes(engine) == ["abandoned"] * 30 + ["tripped"]
    assert engine.summary("t")["tripped"] is True
    engine.on_variable(2, "more", at(12, 0, 40))
    engine.tick(at(13, 0, 0))
    assert len(engine.traces("t")) == 31 and logs(world) == ["a"] * 30
    engine.load_automation(data, at(13, 1))
    assert engine.summary("t")["tripped"] is False
    engine.on_variable(2, "again", at(13, 2))
    assert outcomes(engine)[-1] == "running"


def test_thirty_runs_in_a_minute_are_fine_and_the_window_slides():
    world = FakeWorld(var="x")
    engine, _ = engine_with(spec([{"variable": VAR, "changes": True}]), world=world)
    for n in range(30):
        engine.on_variable(2, f"g{n}", at(12, 0, n))
    assert outcomes(engine) == ["ran"] * 30
    for n in range(30):  # one run every 2 seconds for two minutes never has more than 30 in a minute
        engine.on_variable(2, f"h{n}", at(12, 2, 0) + timedelta(seconds=2 * n))
    assert "tripped" not in outcomes(engine)


def test_loading_switched_on_starts_time_and_interval_items_afresh_from_the_loading_time():
    state, switch_of = switches(t=False)
    engine, world = engine_with(spec([{"every": "10m"}]), now=at(12, 0, 0), switch_of=switch_of)
    state["t"] = True
    engine.load_automation(spec([{"every": "10m"}]), at(12, 7, 0))
    engine.tick(at(12, 10, 0))
    assert engine.traces("t") == []
    engine.tick(at(12, 17, 0))
    assert outcomes(engine) == ["ran"]

    state, switch_of = switches(t=False)
    engine, world = engine_with(spec([{"time": "15:00"}]), now=at(12), switch_of=switch_of)
    state["t"] = True
    engine.load_automation(spec([{"time": "15:00"}]), at(15, 5))
    engine.tick(at(15, 6))
    assert outcomes(engine) == ["missed"] and world.executed == []


# ---- a tripped automation, third round -----------------------------------------------------------------------


def trip_world():
    world = FakeWorld(temp=30)
    world.devices[(1, "c")] = 0
    world.devices[(1, "s")] = False
    return world


def trip(engine, world, start=at(12, 0, 0)):
    """Change state `c` 32 times in 32 seconds, which trips an automation that starts a run for each."""
    for n in range(1, 33):
        world.devices[(1, "c")] = n
        engine.on_device_state(1, "c", n, start + timedelta(seconds=n))
    assert engine.summary("t")["tripped"] is True


LOOPER = {"device": DEV, "state": "c", "changes": True}


def test_a_tripped_automation_keeps_no_state_across_a_reload_value_item():
    data = spec([LOOPER, {"device": DEV, "state": "s", "becomes": True}])
    world = trip_world()
    engine, _ = engine_with(data, world=world)
    trip(engine, world)
    world.devices[(1, "s")] = True  # turns on while tripped; the event is ignored
    engine.on_device_state(1, "s", True, at(12, 5))
    engine.load_automation(data, at(13, 0))
    before = len(world.executed)
    engine.on_device_state(1, "s", True, at(13, 1))  # the same value again: nothing changed
    assert len(world.executed) == before and engine.summary("t")["tripped"] is False


def test_a_tripped_automation_keeps_no_state_across_a_reload_for_item():
    item = temp(above=25, **{"for": "30m"})
    data = spec([LOOPER, item])
    world = trip_world()
    engine, _ = engine_with(data, world=world, now=at(10, 0, 0))
    trip(engine, world, start=at(10, 0, 0))
    engine.load_automation(data, at(11, 55))
    count = len(world.executed)
    engine.tick(at(11, 56))
    engine.tick(at(12, 24, 59))
    assert len(world.executed) == count
    engine.tick(at(12, 25))
    assert len(world.executed) == count + 1 and engine.traces("t")[-1].fired_by["since"] == at(11, 55).isoformat()


def test_a_tripped_automation_keeps_no_state_across_a_reload_time_item():
    data = spec([LOOPER, {"time": "15:00"}])
    world = trip_world()
    engine, _ = engine_with(data, world=world, now=at(12, 0, 0))
    trip(engine, world)
    engine.load_automation(data, at(15, 5))
    count = len(world.executed)
    engine.tick(at(15, 6))
    assert outcomes(engine)[-1] == "missed" and len(world.executed) == count


def test_a_tripped_automation_ignores_events_ticks_and_direct_firings_and_adds_no_trace():
    data = spec([LOOPER, temp(above=5), {"every": "1m"}])
    world = trip_world()
    engine, _ = engine_with(data, world=world, now=at(12, 0, 0))
    trip(engine, world)
    traces, executed = len(engine.traces("t")), len(world.executed)
    engine.on_device_state(1, "c", 99, at(12, 2))  # a change: it would start a run
    engine.on_device_state(1, "temp", None, at(12, 2))  # junk: it would record a trigger_unknown
    engine.tick(at(12, 10))  # the interval is long due
    engine._fire(engine._autos["t"], {"kind": "direct"}, at(12, 11))
    assert len(engine.traces("t")) == traces and len(world.executed) == executed and engine._pending == []


def test_a_trip_is_the_last_problem_in_the_summary():
    world = trip_world()
    engine, _ = engine_with(spec([LOOPER]), world=world, now=at(12, 0, 0))
    trip(engine, world)
    problem = engine.summary("t")["last_problem"]
    assert problem["outcome"] == "tripped" and "31 runs" in problem["detail"]


def test_a_steady_run_every_two_seconds_for_two_minutes_never_trips():
    engine, world = engine_with(spec([{"variable": VAR, "changes": True}]), world=FakeWorld(var="x"))
    for n in range(61):  # 120 seconds: exactly 60 seconds apart counts as outside the window
        engine.on_variable(2, f"v{n}", at(12, 0, 0) + timedelta(seconds=2 * n))
    assert engine.summary("t")["tripped"] is False and len(world.executed) == 61
    assert "tripped" not in outcomes(engine)


# ---- other surviving mutants -------------------------------------------------------------------------------


def test_a_replace_seeds_an_item_that_could_not_be_read_at_load_and_says_so_again_if_still_unreadable():
    world = FakeWorld()
    engine, _ = engine_with(spec([temp(above=5)]), world=world)
    assert outcomes(engine) == ["trigger_unknown"]
    engine.load_automation(spec([temp(above=5)], name="Renamed"), at(12, 1))
    assert outcomes(engine) == ["trigger_unknown", "trigger_unknown"]  # still unreadable: said again
    world.devices[(1, "temp")] = 1
    engine.load_automation(spec([temp(above=5)], name="Again"), at(12, 2))
    engine.on_device_state(1, "temp", 9, at(12, 3))  # a change from the seed, not a first value
    assert outcomes(engine) == ["trigger_unknown", "trigger_unknown", "ran"]


def burst_world(count, then_tick=False):
    """`loop` sends `count` events for variable 2 (and perhaps a tick) from one step; `t` watches variable 2."""
    world = FakeWorld(var="0")
    world.variables[9] = "0"
    engine = Engine(world, switch_of=lambda auto_id: auto_id != "off")

    def burst(step):
        for _ in range(count):
            engine.on_variable(2, "10", at(12, 0, 0))
        if then_tick:
            engine.tick(at(12, 0, 0))

    world.on_execute = burst
    engine.load_automation(spec([{"variable": {"id": 9, "name": "go"}, "becomes": "1"}], [{"log": "burst"}],
                                id="loop"), at(12))
    engine.load_automation(spec([{"variable": VAR, "above": 50}], id="t"), at(12))
    engine.load_automation(spec([{"every": "1h"}], id="other"), at(12))
    engine.load_automation(spec([{"every": "1h"}], id="off"), at(12))  # its device is off
    return engine


def errors_of(engine, automation_id):
    return [t for t in engine.traces(automation_id) if t.outcome == "engine_error"]


def test_the_pending_cap_is_exactly_200_one_over_drops_one_event_and_says_so():
    engine = burst_world(200)
    engine.on_variable(9, "1", at(12, 0, 1))
    assert errors_of(engine, "t") == []
    engine = burst_world(201)
    engine.on_variable(9, "1", at(12, 0, 1))
    assert len(errors_of(engine, "t")) == 1 and errors_of(engine, "loop") == []


def test_a_tick_dropped_on_overflow_is_recorded_on_every_switched_on_automation():
    engine = burst_world(200, then_tick=True)
    engine.on_variable(9, "1", at(12, 0, 1))
    for automation_id in ("loop", "t", "other"):
        assert len(errors_of(engine, automation_id)) == 1, automation_id
        assert "pending list full" in errors_of(engine, automation_id)[0].detail
    assert engine.traces("off") == []


def test_a_time_occurrence_between_the_old_load_and_a_replace_still_fires_after_the_replace():
    engine, world = engine_with(spec([{"time": "15:00"}]), now=at(12))
    engine.load_automation(spec([{"time": "15:00"}], name="Renamed"), at(15, 5))  # no tick saw 15:00 yet
    assert outcomes(engine) == []
    engine.tick(at(15, 6))
    assert outcomes(engine) == ["ran"] and len(world.executed) == 1
