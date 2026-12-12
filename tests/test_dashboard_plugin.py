"""The dashboard in the running plugin: the page, the data file, the run history, and that none of it can hurt a rule."""

import json
import logging
import os
import shutil
import time
import types
from datetime import datetime, timedelta, timezone

import pytest

import dashboard_files
import plugin as plugin_module
from test_automation_devices import add, device_rule, fire, log_rule, new_plugin, ran, start, world  # noqa: F401
from test_plugin import PLUGIN_ID, advance, clock, read_status, settle, variable_spec, write_spec  # noqa: F401


def pages(tmp_path):
    return tmp_path / "Web Assets" / "static" / "pages"


def data(tmp_path):
    return json.loads((pages(tmp_path) / "majordomo-dashboard.json").read_text())


def keys(p):
    return [r["key"] for r in p.problems.current()]


def started(indigo, tmp_path, clock, prefs=None, files=None):
    return start(indigo, tmp_path, clock, dict({"startMode": "on"}, **(prefs or {})), files)


def test_the_page_and_the_data_are_written_into_web_assets_at_startup(indigo, tmp_path, clock, caplog):
    caplog.set_level(logging.INFO)
    p = started(indigo, tmp_path, clock, files={"r": log_rule("r")})
    assert (pages(tmp_path) / "majordomo.html").read_bytes() == open(dashboard_files.__file__.replace(
        "Server Plugin/dashboard_files.py", "Resources/pages/majordomo.html"), "rb").read()
    doc = data(tmp_path)
    assert doc["running"] is True and doc["version"] == 3 and doc["plugin_version"] == "2026.5.0"
    assert [r["id"] for r in doc["rules"]] == ["r"] and doc["rules"][0]["status"] == "on"
    assert sum("installed the dashboard page at http(s)://<your Indigo server>/static/pages/majordomo.html"
               in r.getMessage() for r in caplog.records) == 1
    assert p.problems.current() == []


def test_a_run_shows_in_recent_with_its_detail_and_in_the_rule(indigo, tmp_path, clock):
    p = started(indigo, tmp_path, clock, files={"r": device_rule("r")})
    fire(p, clock)
    advance(p, clock, 3)
    doc = data(tmp_path)
    row = doc["recent"][0]
    assert row["rule_id"] == "r" and row["kind"] == "ran" and row["text"] == "ran · 1 step"
    assert row["steps"][0]["status"] == "ok" and row["trigger"].startswith("When variable v changes")
    assert doc["rules"][0]["last_run"]["result"] == "ok" and doc["rules"][0]["runs"][0]["id"] == row["id"]
    assert ran(p, "r")


def test_the_data_file_is_not_rewritten_when_nothing_changed_except_as_a_heartbeat(indigo, tmp_path, clock, monkeypatch):
    p = started(indigo, tmp_path, clock, files={"r": log_rule("r")})
    advance(p, clock, 3)
    writes = []
    real = os.replace
    monkeypatch.setattr(os, "replace", lambda s, d: (writes.append(str(d)), real(s, d))[1])
    advance(p, clock, 1, 15)  # 15 seconds, nothing happens
    assert not [w for w in writes if w.endswith("majordomo-dashboard.json")]
    advance(p, clock, 1, 20)  # past the 30 second heartbeat since the last write
    beat = [w for w in writes if w.endswith("majordomo-dashboard.json")]
    assert len(beat) == 1
    assert data(tmp_path)["written_at"]


def test_shutdown_writes_a_final_running_false(indigo, tmp_path, clock):
    p = started(indigo, tmp_path, clock, files={"r": log_rule("r")})
    advance(p, clock, 3)
    assert data(tmp_path)["running"] is True
    p.shutdown()
    doc = data(tmp_path)
    assert doc["running"] is False and [r["id"] for r in doc["rules"]] == ["r"]
    assert read_status(p)["running"] is False


# -- nothing here can hurt a rule ---------------------------------------------------------------------------------


def test_a_failing_data_write_is_a_problem_retried_cleared_and_the_rule_still_fires(indigo, tmp_path, clock, monkeypatch):
    p = started(indigo, tmp_path, clock, files={"r": device_rule("r")})
    advance(p, clock, 3)
    real = os.replace

    def deny(src, dst):
        if str(dst).endswith("majordomo-dashboard.json"):
            raise PermissionError("Web Assets is read-only")
        return real(src, dst)

    monkeypatch.setattr(os, "replace", deny)
    fire(p, clock, "y", "x")
    advance(p, clock, 3)
    assert ran(p, "r") and any(c[0] == "device.turnOn" for c in indigo.calls)  # the rule fired regardless
    assert "writing the dashboard data" in keys(p)
    count = next(r["count"] for r in p.problems.current() if r["key"] == "writing the dashboard data")
    advance(p, clock, 2, 5)
    assert next(r["count"] for r in p.problems.current() if r["key"] == "writing the dashboard data") > count  # retried
    monkeypatch.setattr(os, "replace", real)
    advance(p, clock, 2, 3)
    assert data(tmp_path)["recent"]  # written again
    advance(p, clock, 11 * 60, 2)
    assert "writing the dashboard data" not in keys(p)


def test_a_failing_data_write_does_not_touch_the_devices_or_the_ledger(indigo, tmp_path, clock, monkeypatch):
    p = started(indigo, tmp_path, clock, files={"r": log_rule("r")})
    advance(p, clock, 3)
    before = (json.dumps(read_status(p)["automations"]["r"]["switch"]), len(indigo.calls))
    monkeypatch.setattr(dashboard_files.DashboardFiles, "write_data", lambda *a, **k: (_ for _ in ()).throw(OSError("x")))
    advance(p, clock, 3, 3)
    assert read_status(p)["automations"]["r"]["switch"] == json.loads(before[0])
    assert not [k for k in keys(p) if k not in ("writing the dashboard data",)]


def test_a_dashboard_builder_that_raises_cannot_stop_the_cycle(indigo, tmp_path, clock, monkeypatch):
    p = started(indigo, tmp_path, clock, files={"r": device_rule("r")})
    monkeypatch.setattr(plugin_module, "build_dashboard", lambda **k: 1 / 0)
    fire(p, clock, "y", "x")
    advance(p, clock, 3)
    assert ran(p, "r") and "writing the dashboard data" in keys(p)


def test_the_web_assets_folder_that_cannot_be_made_is_a_problem_and_the_rules_run(indigo, tmp_path, clock):
    (tmp_path / "Web Assets").write_text("a file, not a folder")
    p = started(indigo, tmp_path, clock, files={"r": device_rule("r")})
    fire(p, clock)
    advance(p, clock, 3)
    assert ran(p, "r") and {"installing the dashboard page", "writing the dashboard data"} <= set(keys(p))


def test_a_missing_bundled_page_is_a_problem_retried_and_cleared_when_it_is_back(indigo, tmp_path, clock):
    p = started(indigo, tmp_path, clock, files={"r": log_rule("r")})
    good = p.pluginFolderPath
    p.pluginFolderPath = str(tmp_path / "nowhere.indigoPlugin")
    (pages(tmp_path) / "majordomo.html").unlink()
    p._dash._bundle = p.pluginFolderPath
    advance(p, clock, 61, 1)
    assert "installing the dashboard page" in keys(p) and not (pages(tmp_path) / "majordomo.html").exists()
    count = next(r["count"] for r in p.problems.current() if r["key"] == "installing the dashboard page")
    advance(p, clock, 31, 1)  # retried after 30 seconds, not every pass
    assert next(r["count"] for r in p.problems.current() if r["key"] == "installing the dashboard page") == count + 1
    p._dash._bundle = good
    advance(p, clock, 31, 1)
    assert (pages(tmp_path) / "majordomo.html").exists()
    advance(p, clock, 11 * 60, 2)
    assert "installing the dashboard page" not in keys(p)


def test_a_page_deleted_while_running_comes_back_and_a_changed_one_is_replaced(indigo, tmp_path, clock):
    p = started(indigo, tmp_path, clock)
    page = pages(tmp_path) / "majordomo.html"
    good = page.read_bytes()
    page.write_text("old")
    advance(p, clock, 61, 1)
    assert page.read_bytes() == good
    page.unlink()
    advance(p, clock, 61, 1)
    assert page.read_bytes() == good


# -- the setting --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("value", [False, "false", "False", "0"])
def test_with_the_setting_off_the_page_is_not_copied_but_the_data_is_still_written(indigo, tmp_path, clock, caplog, value):
    caplog.set_level(logging.INFO)
    p = started(indigo, tmp_path, clock, {"manageDashboard": value}, files={"r": log_rule("r")})
    advance(p, clock, 120, 2)
    assert not (pages(tmp_path) / "majordomo.html").exists() and (pages(tmp_path) / "majordomo-dashboard.json").exists()
    said = [r for r in caplog.records if "not managed by the plugin" in r.getMessage()]
    assert len(said) == 1 and p.problems.current() == []


def test_with_the_setting_off_an_installed_page_is_left_alone(indigo, tmp_path, clock):
    pages(tmp_path).mkdir(parents=True)
    (pages(tmp_path) / "majordomo.html").write_text("my own edit")
    p = started(indigo, tmp_path, clock, {"manageDashboard": False})
    advance(p, clock, 120, 2)
    assert (pages(tmp_path) / "majordomo.html").read_text() == "my own edit"


def test_ticking_the_setting_installs_the_page_on_the_next_pass(indigo, tmp_path, clock):
    p = started(indigo, tmp_path, clock, {"manageDashboard": False})
    assert not (pages(tmp_path) / "majordomo.html").exists()
    p.pluginPrefs["manageDashboard"] = True
    p.closedPrefsConfigUi({}, False)
    advance(p, clock, 0.2)
    assert (pages(tmp_path) / "majordomo.html").exists()


def test_a_cancelled_dialog_changes_nothing_and_an_install_from_before_the_setting_installs(indigo, tmp_path, clock):
    p = started(indigo, tmp_path, clock)  # no manageDashboard pref at all: the default is on
    assert (pages(tmp_path) / "majordomo.html").exists()
    p._next_page = 12345.0
    p.closedPrefsConfigUi({}, True)
    assert p._next_page == 12345.0


# -- the run history across restarts ------------------------------------------------------------------------------


def restart(indigo, tmp_path, clock):
    p = new_plugin(indigo, tmp_path, clock, {"startMode": "on"})
    advance(p, clock, 5, 2)
    return p


def test_recent_survives_a_restart(indigo, tmp_path, clock):
    p = started(indigo, tmp_path, clock, files={"r": device_rule("r")})
    fire(p, clock)
    advance(p, clock, 3)
    p.shutdown()
    p2 = restart(indigo, tmp_path, clock)
    assert ran(p2, "r") == []  # the engine's own traces are memory only
    advance(p2, clock, 3)
    doc = data(tmp_path)
    assert doc["running"] is True and [r["kind"] for r in doc["recent"]] == ["ran"]
    assert doc["rules"][0]["last_run"]["result"] == "ok" and doc["history_lost"] is None
    assert "run history" not in keys(p2)


def test_the_history_is_saved_soon_after_a_run_not_only_at_shutdown(indigo, tmp_path, clock):
    p = started(indigo, tmp_path, clock, files={"r": device_rule("r")})
    fire(p, clock)
    advance(p, clock, 6)
    history = tmp_path / "Preferences" / "Plugins" / PLUGIN_ID / "run-history.json"
    assert len(json.loads(history.read_text())["records"]) == 1


def test_a_malformed_history_is_a_problem_kept_aside_and_the_data_says_history_was_lost(indigo, tmp_path, clock):
    folder = tmp_path / "Preferences" / "Plugins" / PLUGIN_ID
    folder.mkdir(parents=True)
    (folder / "run-history.json").write_text("{this is not json")
    p = started(indigo, tmp_path, clock, files={"r": log_rule("r")})
    advance(p, clock, 6)
    assert "run history" in keys(p) and (folder / "run-history.json.bad").read_text() == "{this is not json"
    doc = data(tmp_path)
    assert doc["recent"] == [] and doc["history_lost"]["since"] and "does not mean nothing happened" in \
        doc["history_lost"]["message"]
    assert json.loads((folder / "run-history.json").read_text())["lost"]  # the notice outlives the next restart
    p.shutdown()
    p2 = restart(indigo, tmp_path, clock)
    advance(p2, clock, 3)
    assert data(tmp_path)["history_lost"]


def test_a_first_run_has_no_history_file_and_that_is_fine(indigo, tmp_path, clock):
    p = started(indigo, tmp_path, clock, files={"r": log_rule("r")})
    advance(p, clock, 6)
    assert "run history" not in keys(p) and data(tmp_path)["history_lost"] is None


def test_a_history_that_cannot_be_saved_is_a_problem_retried_and_the_rule_runs(indigo, tmp_path, clock, monkeypatch):
    p = started(indigo, tmp_path, clock, files={"r": device_rule("r")})
    real = os.replace

    def deny(src, dst):
        if str(dst).endswith("run-history.json"):
            raise OSError("disk full")
        return real(src, dst)

    monkeypatch.setattr(os, "replace", deny)
    fire(p, clock)
    advance(p, clock, 6, 3)
    assert ran(p, "r") and "saving run history" in keys(p)
    monkeypatch.setattr(os, "replace", real)
    advance(p, clock, 6, 2)
    history = tmp_path / "Preferences" / "Plugins" / PLUGIN_ID / "run-history.json"
    assert len(json.loads(history.read_text())["records"]) == 1


def test_the_last_runs_and_history_are_saved_at_shutdown(indigo, tmp_path, clock):
    p = started(indigo, tmp_path, clock, files={"r": device_rule("r")})
    fire(p, clock)  # no time for the periodic save
    p.shutdown()
    history = tmp_path / "Preferences" / "Plugins" / PLUGIN_ID / "run-history.json"
    assert len(json.loads(history.read_text())["records"]) == 1


def test_a_removed_rules_runs_stay_in_recent(indigo, tmp_path, clock):
    p = started(indigo, tmp_path, clock, files={"r": device_rule("r")})
    fire(p, clock)
    advance(p, clock, 1)
    os.remove(tmp_path / "Preferences" / "Plugins" / PLUGIN_ID / "automations" / "r.json")
    advance(p, clock, 5, 4)
    doc = data(tmp_path)
    assert [r["rule_id"] for r in doc["recent"]] == ["r"]


def test_the_engines_trace_ring_is_not_changed_by_recording(indigo, tmp_path, clock):
    p = started(indigo, tmp_path, clock, files={"r": device_rule("r")})
    fire(p, clock)
    advance(p, clock, 6)
    assert len(p.engine.traces("r")) == 1 and p.engine.traces("r")[0].outcome == "ran"


def test_the_dashboard_does_not_alter_what_status_json_says(indigo, tmp_path, clock):
    p = started(indigo, tmp_path, clock, files={"r": log_rule("r")})
    advance(p, clock, 6)
    assert set(read_status(p)) >= {"automations", "problems", "running"} and "dashboard" not in read_status(p)


# -- review round ---------------------------------------------------------------------------------------------------


@pytest.fixture
def london():
    old = os.environ.get("TZ")
    os.environ["TZ"] = "Europe/London"
    time.tzset()
    yield
    if old is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = old
    time.tzset()


def instant(text):
    return datetime.fromisoformat(text)


def test_times_come_from_an_aware_clock_so_the_repeated_hour_of_a_clock_change_is_not_an_hour_off(
        indigo, tmp_path, clock, london, monkeypatch):
    start_naive = datetime(2026, 10, 25, 1, 30)  # in London this happens twice; a naive time cannot say which
    true_start = datetime(2026, 10, 25, 1, 30, tzinfo=timezone.utc)  # the second one (GMT)
    clock.now = start_naive
    monkeypatch.setattr(plugin_module.Plugin, "_utc_now", lambda self: true_start + (clock.now - start_naive))
    p = started(indigo, tmp_path, clock, files={"r": device_rule("r")})
    fire(p, clock)
    advance(p, clock, 3)
    doc = data(tmp_path)
    true_now = true_start + (clock.now - start_naive)
    assert abs((instant(doc["written_at"]) - true_now).total_seconds()) < 5
    assert doc["recent"] and abs((instant(doc["recent"][0]["when"]) - true_now).total_seconds()) < 30
    assert abs((instant(doc["rules"][0]["last_run"]["when"]) - true_now).total_seconds()) < 30


def chatty(stem="c"):
    return dict(variable_spec(stem), **{"if": [{"variable": {"id": 9, "name": "v"}, "equals": "never"}]})


class Poke:
    """Fires a rule on variable 9, with a new value each time."""

    def __init__(self):
        self.n = 0

    def __call__(self, p, clock):
        self.n += 1
        fire(p, clock, f"v{self.n}", f"v{self.n - 1}")


@pytest.fixture
def merge_ignoring_trigger(monkeypatch):
    """A variable rule has to see a new value to fire, and the trigger text carries it, so two of its firings are never
    the same result. These tests are about what saving does when only a count moves, so they let the trigger text differ."""
    import dashboard
    monkeypatch.setattr(dashboard, "RESULT_KEYS", tuple(k for k in dashboard.RESULT_KEYS if k != "trigger"))


def spy(monkeypatch):
    writes = []
    real = os.replace
    monkeypatch.setattr(os, "replace", lambda s, d: (writes.append(os.path.basename(str(d))), real(s, d))[1])
    return writes


def test_a_chatty_rule_does_not_rewrite_the_history_or_the_data_every_few_seconds(
        indigo, tmp_path, clock, monkeypatch, merge_ignoring_trigger):
    p = started(indigo, tmp_path, clock, files={"c": chatty()})
    poke = Poke()
    poke(p, clock)  # a new record: saved and written promptly
    advance(p, clock, 6)
    writes = spy(monkeypatch)
    for _ in range(14):  # only the count of an existing record moves
        poke(p, clock)
    assert "run-history.json" not in writes and "majordomo-dashboard.json" not in writes
    assert data(tmp_path)["recent"][0]["count"] < 14  # the page is behind by up to the heartbeat, as documented
    advance(p, clock, 1, 20)  # 30 seconds on
    assert writes.count("run-history.json") == 1 and writes.count("majordomo-dashboard.json") >= 1
    assert data(tmp_path)["recent"][0]["count"] >= 14
    assert json.loads((tmp_path / "Preferences" / "Plugins" / PLUGIN_ID / "run-history.json").read_text()
                      )["records"][0]["count"] >= 14


def test_a_new_record_is_still_saved_and_written_within_seconds_even_after_a_chatty_stretch(
        indigo, tmp_path, clock, monkeypatch):
    indigo.add_variable(10, "w", "x")
    p = started(indigo, tmp_path, clock, files={"c": chatty(), "d": dict(variable_spec("d", var_id=10, then=[
        {"device": {"id": 5, "name": "Lamp"}, "turn": "on"}]))})
    poke = Poke()
    poke(p, clock)
    advance(p, clock, 6)
    for _ in range(5):
        poke(p, clock)
    writes = spy(monkeypatch)
    p.variableUpdated(types.SimpleNamespace(id=10, value="x"), types.SimpleNamespace(id=10, value="y"))  # d acts
    advance(p, clock, 1, 6)
    assert "run-history.json" in writes and "majordomo-dashboard.json" in writes
    assert [r["rule_id"] for r in data(tmp_path)["recent"]][0] == "d"


def test_shutdown_saves_a_history_that_only_moved_counts(indigo, tmp_path, clock, merge_ignoring_trigger):
    p = started(indigo, tmp_path, clock, files={"c": chatty()})
    poke = Poke()
    poke(p, clock)
    advance(p, clock, 6)
    for _ in range(4):
        poke(p, clock)
    p.shutdown()
    history = json.loads((tmp_path / "Preferences" / "Plugins" / PLUGIN_ID / "run-history.json").read_text())
    assert history["records"][0]["count"] == 5 and data(tmp_path)["recent"][0]["count"] == 5


def test_a_rules_last_run_survives_the_cap_in_the_running_plugin(indigo, tmp_path, clock, monkeypatch):
    import run_history
    monkeypatch.setattr(run_history, "MAX_ACTED_PER_RULE", 0)  # no run of any rule is kept: facts must still answer
    indigo.add_variable(10, "w", "x")
    p = started(indigo, tmp_path, clock, files={"a": variable_spec("a", var_id=10, then=[
        {"device": {"id": 5, "name": "Lamp"}, "turn": "on"}])})
    p.variableUpdated(types.SimpleNamespace(id=10, value="x"), types.SimpleNamespace(id=10, value="y"))
    advance(p, clock, 2)
    add(p, clock, "b", chatty("b"))
    add(p, clock, "c", chatty("c"))
    poke = Poke()
    for i in range(30):
        poke(p, clock)
    advance(p, clock, 6)
    rules = {r["id"]: r for r in data(tmp_path)["rules"]}
    assert rules["a"]["last_run"] is not None and rules["a"]["last_run"]["result"] == "ok"


def test_facts_are_kept_while_a_rule_still_has_a_device_and_dropped_when_it_does_not_exist_any_more(
        indigo, tmp_path, clock):
    p = started(indigo, tmp_path, clock, files={"r": device_rule("r")})
    fire(p, clock)
    advance(p, clock, 2)
    assert "r" in p._history.facts
    os.remove(tmp_path / "Preferences" / "Plugins" / PLUGIN_ID / "automations" / "r.json")
    advance(p, clock, 5, 4)
    assert "r" in p._history.facts and data(tmp_path)["rules"][0]["id"] == "r"  # its device still shows the rule
    p.menuRemoveGoneDevices()
    advance(p, clock, 5, 3)
    assert "r" not in p._history.facts


def test_facts_are_not_pruned_before_the_first_scan_has_finished(indigo, tmp_path, clock):
    folder = tmp_path / "Preferences" / "Plugins" / PLUGIN_ID
    folder.mkdir(parents=True)
    old = {"acted": None, "checked": None, "failed": None, "total": 3, "since": "2026-12-01T00:00:00+00:00"}
    (folder / "run-history.json").write_text(json.dumps({
        "version": 1, "saved_at": "t", "began": "2026-12-01T00:00:00+00:00", "lost": None, "records": [],
        "rules": {"later": old}}))
    automations = folder / "automations"
    automations.mkdir()
    (automations / "r.json").write_text(json.dumps(log_rule("r")))  # seen, not yet settled: the first scan is open
    p = new_plugin(indigo, tmp_path, clock, {"startMode": "on"})
    assert not p.store.first_scan_complete
    p._record_history(clock())
    assert "later" in p._history.facts


def test_a_history_that_could_not_be_set_up_is_shown_as_lost_not_as_nothing_happened(indigo, tmp_path, clock,
                                                                                    monkeypatch):
    def boom(self, path):
        raise RuntimeError("cannot")

    monkeypatch.setattr(plugin_module.RunHistory, "__init__", boom)
    p = started(indigo, tmp_path, clock, files={"r": log_rule("r")})
    advance(p, clock, 3)
    assert "run history" in keys(p) and "does not mean nothing happened" in data(tmp_path)["history_lost"]["message"]


def test_a_failed_data_write_leaves_no_temp_file_in_web_assets(indigo, tmp_path, clock, monkeypatch):
    p = started(indigo, tmp_path, clock, files={"r": device_rule("r")})
    real = os.replace

    def deny(src, dst):
        if str(dst).endswith("majordomo-dashboard.json"):
            raise PermissionError("no")
        return real(src, dst)

    monkeypatch.setattr(os, "replace", deny)
    fire(p, clock)
    advance(p, clock, 3, 3)
    assert not [f for f in os.listdir(pages(tmp_path)) if f.endswith(".tmp")]


# -- a "missed" outcome after a real restart --------------------------------------------------------------------------

BASE_UTC = datetime(2026, 12, 7, 12, 0, 0, tzinfo=timezone.utc)


def timed_rule():
    return {"id": "t", "name": "Timed", "when": [{"time": "12:01"}], "then": [{"log": "tick"}]}


@pytest.fixture
def steady(monkeypatch, clock):
    """The aware clock follows the test's clock, so both sessions agree about when things happened."""
    monkeypatch.setattr(plugin_module.Plugin, "_utc_now", lambda self: BASE_UTC + (clock.now - clock.t0))
    clock.t0 = clock.now
    return clock


def recent_texts(tmp_path):
    return [(r["rule_id"], r["text"], r["kind"]) for r in data(tmp_path)["recent"]]


def test_a_rule_that_ran_at_its_time_gets_no_missed_row_when_the_plugin_restarts(indigo, tmp_path, steady):
    p = started(indigo, tmp_path, steady, files={"t": timed_rule()})
    advance(p, steady, 1, 70)  # past 12:01: it runs
    assert ran(p, "t")
    p.shutdown()
    steady.move(12 * 60)  # restarted at about 12:14
    p2 = restart(indigo, tmp_path, steady)
    assert any(t.outcome == "missed" for t in p2.engine.traces("t"))  # the engine says missed, as it always does
    advance(p2, steady, 3)
    assert recent_texts(tmp_path) == [("t", "ran · 1 step", "ran")]


def test_a_rule_whose_time_passed_while_the_plugin_was_stopped_says_so_once(indigo, tmp_path, steady):
    p = started(indigo, tmp_path, steady, files={"t": timed_rule()})
    advance(p, steady, 1, 5)
    p.shutdown()  # stopped at about 12:00:15, before it was due
    steady.move(14 * 60)
    p2 = restart(indigo, tmp_path, steady)
    advance(p2, steady, 3)
    assert recent_texts(tmp_path) == [("t", "due 12:01 while Majordomo was stopped or stalled; no run is recorded", "attention")]


def test_a_first_ever_start_after_the_due_time_does_not_claim_the_plugin_was_stopped(indigo, tmp_path, steady):
    steady.move(14 * 60)
    p = started(indigo, tmp_path, steady, files={"t": timed_rule()})  # the engine loads at about 12:14; it was due at 12:01
    advance(p, steady, 3)
    texts = recent_texts(tmp_path)
    assert texts and all("stopped" not in t[1] for t in texts)
    assert texts[0][1].endswith("before run history began; it may have run") and texts[0][2] == "nothing"


def test_a_run_waiting_in_a_delay_at_shutdown_is_shown_as_cut_short_after_the_restart(indigo, tmp_path, steady):
    rule = dict(timed_rule(), then=[{"delay": "10m"}, {"log": "tick"}])
    p = started(indigo, tmp_path, steady, files={"t": rule})
    advance(p, steady, 1, 70)  # past 12:01: it fires and waits in the delay
    assert any(t.outcome == "running" for t in p.engine.traces("t"))
    p.shutdown()  # the run is still waiting; the engine keeps nothing across a restart
    steady.move(60)
    p2 = restart(indigo, tmp_path, steady)
    assert any(t.outcome == "missed" for t in p2.engine.traces("t"))
    advance(p2, steady, 3)
    rows = data(tmp_path)["recent"]
    assert [(r["outcome"], r["kind"], r["text"]) for r in rows] == [
        ("interrupted", "attention", "cut short: Majordomo stopped during this run")]


def test_a_cut_short_row_shows_the_steps_that_had_run(indigo, tmp_path, steady):
    rule = dict(timed_rule(), then=[{"delay": "30s"}, {"log": "a"}, {"delay": "10m"}, {"log": "b"}])
    p = started(indigo, tmp_path, steady, files={"t": rule})
    advance(p, steady, 1, 70)  # fired at 12:01
    advance(p, steady, 5, 8)  # on past 12:01:30: the first delay and "a" are done, the long delay is waiting
    p.shutdown()
    steady.move(60)
    p2 = restart(indigo, tmp_path, steady)
    advance(p2, steady, 3)
    row = [r for r in data(tmp_path)["recent"] if r["outcome"] == "interrupted"][0]
    assert [s["status"] for s in row["steps"]] == ["ok", "ok", "not_run", "not_run"]


def test_a_run_records_the_kept_version_it_used_and_the_rule_carries_its_history_and_device(indigo, tmp_path, clock):
    p = started(indigo, tmp_path, clock, files={"r": device_rule("r")})
    fire(p, clock)
    advance(p, clock, 3)
    rule = data(tmp_path)["rules"][0]
    assert rule["current_version"] == 1 and rule["runs"][0]["version"] == 1
    assert [v["number"] for v in rule["history"]["versions"]] == [1] and rule["history"]["error"] == ""
    assert rule["lead"] and rule["pending_change"] is None


SLOW = [{"delay": "10m"}, {"log": "tick"}]


def test_a_run_abandoned_by_an_apply_keeps_the_version_it_started_under(indigo, tmp_path, clock):
    p = started(indigo, tmp_path, clock, files={"r": log_rule("r", then=SLOW)})
    fire(p, clock)  # a run of version 1 is now waiting out its delay
    write_spec(p, "r", log_rule("r", then=[{"delay": "10m"}, {"log": "tock"}]))
    settle(p, clock)
    advance(p, clock, 3)
    rule = data(tmp_path)["rules"][0]
    assert rule["current_version"] == 2 and [v["number"] for v in rule["history"]["versions"]] == [2, 1]
    abandoned = [r for r in rule["runs"] if r["outcome"] == "abandoned"]
    assert abandoned and abandoned[0]["version"] == 1  # never the version loaded when it was recorded


def test_a_run_that_finished_just_before_the_new_text_loaded_keeps_the_old_version(indigo, tmp_path, clock):
    p = started(indigo, tmp_path, clock, files={"r": log_rule("r")})
    fire(p, clock)
    write_spec(p, "r", log_rule("r", then=[{"log": "changed"}]))  # loaded in the next scan, before the next recording
    settle(p, clock)
    advance(p, clock, 3)
    rule = data(tmp_path)["rules"][0]
    assert rule["current_version"] == 2 and rule["runs"][-1]["version"] == 1


def test_a_run_whose_version_cannot_be_known_is_recorded_as_not_recorded_not_guessed(indigo, tmp_path, clock):
    p = started(indigo, tmp_path, clock, files={"r": log_rule("r", then=SLOW)})
    p._dash_versions = None  # nothing can say which version is kept
    fire(p, clock)
    write_spec(p, "r", log_rule("r", then=[{"delay": "10m"}, {"log": "tock"}]))
    settle(p, clock)
    advance(p, clock, 3)
    assert all(r["version"] == 0 for r in data(tmp_path)["rules"][0]["runs"])


def test_an_apply_is_a_new_current_version_and_the_dashboard_reads_the_versions_again(indigo, tmp_path, clock):
    p = started(indigo, tmp_path, clock, files={"r": log_rule("r")})
    advance(p, clock, 3)
    assert data(tmp_path)["rules"][0]["current_version"] == 1
    write_spec(p, "r", log_rule("r", then=[{"log": "v2"}]))
    settle(p, clock)
    advance(p, clock, 3)
    rule = data(tmp_path)["rules"][0]
    assert rule["current_version"] == 2 and rule["history"]["versions"][0]["number"] == 2


def test_after_a_rollback_the_current_version_is_the_new_number_and_the_previous_is_the_one_before(indigo, tmp_path,
                                                                                                    clock):
    one, two = log_rule("r"), log_rule("r", then=[{"log": "v2"}])
    p = started(indigo, tmp_path, clock, files={"r": one})
    for spec in (two, one):  # version 3 has the text of version 1
        write_spec(p, "r", spec)
        settle(p, clock)
    advance(p, clock, 3)
    rule = data(tmp_path)["rules"][0]
    assert rule["current_version"] == 3
    top = rule["history"]["versions"][0]
    assert (top["number"], top["against"]) == (3, 2)
