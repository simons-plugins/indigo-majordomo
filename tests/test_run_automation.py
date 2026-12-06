import logging
import types

import pytest


def make_action(props=None):
    return types.SimpleNamespace(pluginTypeId="runAutomation", deviceId=0, props=props or {"a": 1})


def lines(caplog):
    return [r.getMessage() for r in caplog.records]


def run(plugin, caplog, **kwargs):
    caplog.set_level(logging.INFO)
    result = plugin.run_automation(make_action(), None, False, **kwargs)
    return result, lines(caplog)


def test_none_logs_not_supplied_and_never_touches_triggers(plugin, indigo, caplog):
    # indigo.triggers raises AssertionError if touched; the run must still succeed.
    result, out = run(plugin, caplog)
    assert any("NOT SUPPLIED" in m for m in out)
    assert not any("NO event-indigo-id" in m or "HAS event-indigo-id" in m for m in out)
    assert result == "ok"


def test_supplied_without_id_is_distinct(plugin, indigo, caplog):
    _, out = run(plugin, caplog, event_data={"source": "server"})
    assert any("SUPPLIED but has NO event-indigo-id" in m for m in out)
    assert not any("NOT SUPPLIED" in m for m in out)
    assert any("event_data type = dict" in m for m in out)


def test_present_id_logs_id_type_source_and_trigger_name(plugin, indigo, caplog):
    indigo.triggers = {42: types.SimpleNamespace(name="Donor")}
    data = {"event-indigo-id": 42, "event-type": "Trigger", "source": "server"}
    _, out = run(plugin, caplog, event_data=data)
    text = "\n".join(out)
    assert "HAS event-indigo-id = 42" in text
    assert "event-type = 'Trigger'" in text and "source = 'server'" in text
    assert "named 'Donor'" in text
    assert "NOT SUPPLIED" not in text and "NO event-indigo-id" not in text


def test_keyerror_and_other_failure_log_differently(plugin, indigo, caplog):
    data = {"event-indigo-id": 7}
    indigo.triggers = {}  # KeyError on miss
    _, keyerr = run(plugin, caplog, event_data=data)
    caplog.clear()

    class Broken:
        def __getitem__(self, k):
            raise RuntimeError("db unavailable")

    indigo.triggers = Broken()
    _, other = run(plugin, caplog, event_data=data)
    assert any("no trigger with id 7" in m for m in keyerr)
    assert not any("FAILED" in m for m in keyerr)
    assert any("lookup for id 7 FAILED" in m for m in other)
    assert not any("no trigger with id" in m for m in other)
    assert any(r.exc_info for r in caplog.records)  # logger.exception used


@pytest.mark.parametrize("event_data", [None, {}, {"event-indigo-id": 1}])
def test_returns_plain_str(plugin, indigo, caplog, event_data):
    indigo.triggers = {}
    result, _ = run(plugin, caplog, event_data=event_data)
    assert isinstance(result, str)
