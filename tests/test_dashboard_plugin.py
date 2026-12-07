"""The dashboard in the running plugin: the page, the data file, the run history, and that none of it can hurt a rule."""

import json
import logging
import os
import shutil

import pytest

import dashboard_files
import plugin as plugin_module
from test_automation_devices import add, device_rule, fire, log_rule, new_plugin, ran, start, world  # noqa: F401
from test_plugin import PLUGIN_ID, advance, clock, read_status  # noqa: F401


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
    assert doc["running"] is True and doc["version"] == 1 and doc["plugin_version"] == "2026.5.0"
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
