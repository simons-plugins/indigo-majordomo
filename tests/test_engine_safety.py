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


# ---- enabling and replacing ---------------------------------------------------------------


def test_a_disabled_version_keeps_no_state_so_a_repeat_event_after_enabling_does_not_fire():
    item = {"device": DEV, "state": "onOffState", "becomes": "on"}
    world = FakeWorld()
    world.devices[(1, "onOffState")] = "off"
    engine, _ = engine_with(spec([item]), world=world, now=at(12))
    engine.on_device_state(1, "onOffState", "off", at(12, 1))
    engine.load_automation(spec([item], enabled=False), at(12, 2))
    world.devices[(1, "onOffState")] = "on"  # turned on while disabled
    engine.load_automation(spec([item], enabled=True), at(13))
    engine.on_device_state(1, "onOffState", "on", at(13, 5))
    assert outcomes(engine) == []


def test_enabling_a_disabled_automation_seeds_baselines_so_the_next_change_fires():
    world = FakeWorld(temp=1)
    engine, _ = engine_with(spec([temp(above=5)], enabled=False), world=world)
    engine.load_automation(spec([temp(above=5)]), at(12, 1))
    engine.on_device_state(1, "temp", 9, at(12, 2))  # a change from the seed, not a first value
    assert outcomes(engine) == ["ran"]


def test_a_for_timer_does_not_survive_disabling_and_starts_again_when_enabled():
    item = temp(above=25, **{"for": "30m"})
    world = FakeWorld(temp=30)
    engine, _ = engine_with(spec([item]), world=world, now=at(10))
    engine.load_automation(spec([item], enabled=False), at(10, 5))
    engine.load_automation(spec([item]), at(11, 55))
    engine.tick(at(11, 56))
    engine.tick(at(12, 24, 59))
    assert engine.traces("t") == []
    engine.tick(at(12, 25))
    assert engine.traces("t")[0].fired_by["since"] == at(11, 55).isoformat()


def test_a_disabled_automation_makes_no_world_reads_at_load():
    world = RecordingWorld(temp=1, var="x")
    items = [temp(above=5), {"variable": VAR, "changes": True}, {"time": "sunset"}, {"every": "1m"}]
    engine, _ = engine_with(spec(items, enabled=False), world=world)
    engine.load_automation(spec(items, enabled=False, name="again"), at(12, 1))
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


def test_enabling_starts_time_and_interval_items_afresh_from_the_enabling_time():
    engine, world = engine_with(spec([{"every": "10m"}], enabled=False), now=at(12, 0, 0))
    engine.load_automation(spec([{"every": "10m"}]), at(12, 7, 0))
    engine.tick(at(12, 10, 0))
    assert engine.traces("t") == []
    engine.tick(at(12, 17, 0))
    assert outcomes(engine) == ["ran"]

    engine, world = engine_with(spec([{"time": "15:00"}], enabled=False), now=at(12))
    engine.load_automation(spec([{"time": "15:00"}]), at(15, 5))
    engine.tick(at(15, 6))
    assert outcomes(engine) == ["missed"] and world.executed == []
