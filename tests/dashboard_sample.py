"""A realistic, invented dashboard data file, built by the real builder so it cannot drift from the format.

`tests/fixtures/dashboard-sample.json` is `build_sample(SAMPLE_NOW)` (a test checks they match). To look at the page with
it, run `python3 tests/dashboard_sample.py` from the repository root and open the address it prints: the sample is then
rebuilt around the current time on every request, so the page does not show the "not running" state.
"""

import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "Majordomo.indigoPlugin", "Contents",
                                "Server Plugin"))

from agent_snapshot import Entry, Snapshot
from dashboard import build_dashboard, compact_trace
from describe import summarise
from engine_trace import Trace

SAMPLE_NOW = datetime(2026, 12, 7, 17, 42, 0, tzinfo=timezone.utc)
TREE_LEFT, TREE_RIGHT = {"id": 201, "name": "Tree plug left"}, {"id": 202, "name": "Tree plug right"}
COFFEE, PORCH, MODE = {"id": 210, "name": "Coffee machine"}, {"id": 220, "name": "Porch light"}, {"id": 300, "name": "house_mode"}

SPECS = {
    "waiting-demo": {"id": "waiting-demo", "name": "Waiting demo", "when": [{"time": "18:00"}],
                     "then": [{"device": PORCH, "turn": "on"},
                              {"plugin_action": {"plugin_id": "com.example.messenger", "action_id": "send",
                                                 "props": {"webhook_url": "https://hooks.example.invalid/abc123",
                                                           "phone": "+440000000000"}}}]},
    "garage-heater": {"id": "garage-heater", "name": "Garage heater", "when": [{"time": "06:30"}, {"time": "17:30"}],
                      "if": [{"calendar": {"weekday": ["weekdays"]}}],
                      "then": [{"device": {"id": 230, "name": "Garage heater plug"}, "turn": "on"}]},
    "hall-night-light": {"id": "hall-night-light", "name": "Hall night light", "enabled": False,
                         "when": [{"time": "22:00"}], "then": [{"device": {"id": 240, "name": "Hall light"}, "brightness": 20}]},
    "porch-when-dark": {"id": "porch-when-dark", "name": "Porch light when dark", "when": [{"every": "5m"}],
                        "if": [{"sun": "down"}, {"variable": MODE, "equals": "home"}],
                        "then": [{"device": PORCH, "turn": "on"}]},
    "coffee-tank-low": {"id": "coffee-tank-low", "name": "Coffee tank low",
                        "when": [{"device": COFFEE, "state": "waterLevel", "below": 20}],
                        "then": [{"notify": {"message": "The coffee tank is low", "via": "log"}}]},
    "xmas-trees-on": {"id": "xmas-trees-on", "name": "Xmas trees on", "when": [{"time": "07:00"}, {"time": "16:00"}],
                      "then": [{"device": TREE_LEFT, "turn": "on"}, {"device": TREE_RIGHT, "turn": "on"}]},
}
VIEW_SWITCH = {"waiting-demo": "waiting", "garage-heater": "off", "hall-night-light": "on", "porch-when-dark": "on",
               "coffee-tank-low": "on", "xmas-trees-on": "on"}


def _tree(*leaves):
    verdicts = [v for _text, v, _r in leaves]
    top = "false" if "false" in verdicts else "unknown" if "unknown" in verdicts else "true"
    return {"kind": "all", "verdict": top, "children": [
        dict({"kind": "item", "detail": text, "verdict": v}, **({"reason": r} if r else {})) for text, v, r in leaves]}


def _record(rule, minutes_ago, outcome, now, count=1, span=0, fired_by=None, conditions=None, errors=None, detail=None):
    spec = SPECS[rule]
    when = (now - timedelta(minutes=minutes_ago)).replace(tzinfo=None)
    trace = Trace(rule, when, fired_by or {"when_index": 0, "kind": "time", "time": "07:00"}, spec["then"])
    trace.outcome, trace.detail, trace.conditions = outcome, detail, conditions
    for rec in trace.steps:
        rec["status"] = "ok" if outcome == "ran" else "not run"
    for index, error in (errors or {}).items():
        trace.steps[index]["status"], trace.steps[index]["error"] = "failed", error
    for rec in trace.steps[:min(errors)] if errors else []:
        rec["status"] = "ok"
    record = compact_trace(trace.to_dict(), spec["name"], spec)
    if count > 1:  # a run of identical firings, as the history stores them
        first = (now - timedelta(minutes=minutes_ago + span)).replace(tzinfo=None)
        record.update(count=count, first_when=first.replace(tzinfo=timezone.utc).isoformat(timespec="seconds"))
    return record


def build_sample(now: datetime = SAMPLE_NOW) -> dict:
    """The sample data as a dict, for the moment `now` (an aware UTC time)."""
    previous_tz = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    time.tzset()  # the builder words times in the local zone: make it UTC so the file is the same everywhere
    try:
        return _build(now)
    finally:
        if previous_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = previous_tz
        time.tzset()


def _build(now: datetime) -> dict:
    day = 24 * 60
    changed = {"when_index": 0, "kind": "device", "device": 210, "state": "waterLevel", "new": 35, "previous": 36}
    dark = _tree(("sun is down", "true", ""), ("variable house_mode is 'home'", "true", ""))
    light = _tree(("sun is down", "false", ""), ("variable house_mode is 'home'", "true", ""))
    unsure = _tree(("Coffee machine waterLevel is below 20", "unknown", "cannot read: Coffee machine is not responding"))
    every = {"when_index": 0, "kind": "every", "every": "5m"}
    xmas = {"when_index": 1, "kind": "time", "time": "16:00"}
    records = [  # oldest first
        _record("xmas-trees-on", 2082, "ran", now, fired_by={"when_index": 0, "kind": "time", "time": "07:00"}),
        _record("coffee-tank-low", 2012, "conditions_false", now, fired_by=changed),
        _record("xmas-trees-on", 1542, "ran", now, fired_by=xmas),
        _record("garage-heater", 1452, "ran", now),
        _record("coffee-tank-low", 1332, "conditions_false", now, fired_by=changed),
        _record("garage-heater", 672, "ran", now),
        _record("xmas-trees-on", 642, "failed", now, errors={1: "Tree plug right did not answer"}),
        _record("coffee-tank-low", 568, "conditions_unknown", now, fired_by=changed, conditions=unsure),
        _record("porch-when-dark", 522, "conditions_false", now, count=6, span=25, fired_by=every, conditions=light),
        _record("coffee-tank-low", 312, "conditions_false", now, fired_by=changed),
        _record("porch-when-dark", 107, "conditions_false", now, count=36, span=175, fired_by=every, conditions=light),
        _record("xmas-trees-on", 102, "ran", now, fired_by=xmas),
        _record("porch-when-dark", 47, "ran", now, count=12, span=55, fired_by=every, conditions=dark),
        _record("coffee-tank-low", 27, "conditions_false", now, fired_by=changed),
        _record("garage-heater", 12, "ran", now),
        _record("coffee-tank-low", 4, "conditions_false", now, fired_by=changed),
    ]
    entries, view = [], {}
    for rule_id, spec in SPECS.items():
        entries.append(Entry(id=rule_id, name=spec["name"], enabled=spec.get("enabled", True), file=f"{rule_id}.json",
                             spec_text=json.dumps(spec), switch=VIEW_SWITCH[rule_id], summary_line=summarise(spec),
                             loaded_at="2026-12-05T09:00:00+00:00"))
        view[rule_id] = {"switch": VIEW_SWITCH[rule_id], "deviceId": 1, "summary": summarise(spec), "problem": ""}
    view["folder-demo"] = {"switch": "problem", "deviceId": 2, "summary": "", "problem": "Its file is missing"}
    snapshot = Snapshot(built_at="", started_at="", built_mono=0.0, plugin_version="2026.7.0", folder="", folder_error="",
                        dropped_events=0, entries=tuple(entries), failed_files=(), ignored_files=(), problems=(),
                        pending_files=(), first_scan_done=True)
    return build_dashboard(snapshot=snapshot, view=view, names={"folder-demo": "Folder demo"}, records=records, now=now,
                           running=True, plugin_version="2026.7.0", history_began="2026-12-05T09:00:00+00:00")


def main() -> None:
    import http.server
    here = os.path.dirname(os.path.abspath(__file__))
    page = os.path.join(here, "..", "Majordomo.indigoPlugin", "Contents", "Resources", "pages", "majordomo.html")

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/static/pages/majordomo.html":
                body, kind = open(page, "rb").read(), "text/html"
            elif path == "/static/pages/majordomo-dashboard.json":
                body, kind = json.dumps(build_sample(datetime.now(timezone.utc).replace(microsecond=0))).encode(), \
                    "application/json"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    print(f"open http://localhost:{port}/static/pages/majordomo.html")
    http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
