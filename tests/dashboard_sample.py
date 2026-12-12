"""A realistic, invented dashboard data file, built by the real builder so it cannot drift from the format.

`tests/fixtures/dashboard-sample.json` is `build_sample(SAMPLE_NOW)` (a test checks they match). To look at the page with
it, run `python3 tests/dashboard_sample.py` from the repository root and open the address it prints: the sample is then
rebuilt around the current time on every request, so the page does not show the "not running" state.
"""

import json
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "Majordomo.indigoPlugin", "Contents",
                                "Server Plugin"))

from agent_snapshot import Entry, Snapshot
from dashboard import build_dashboard, compact_trace
from dashboard_detail import DashboardVersions
from describe import summarise
from engine_conditions import evaluate
from engine_trace import Trace
from spec_versions import Listing, Version

SAMPLE_NOW = datetime(2026, 12, 7, 17, 42, 0, tzinfo=timezone.utc)
TREE_LEFT, TREE_RIGHT = {"id": 201, "name": "Tree plug left"}, {"id": 202, "name": "Tree plug right"}
DISHWASHER = {"id": 1717661374, "name": "Dishwasher Connect"}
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
    "hall-night-light": {"id": "hall-night-light", "name": "Hall night light",
                         "when": [{"time": "22:00"}], "then": [{"device": {"id": 240, "name": "Hall light"}, "brightness": 20}]},
    "porch-when-dark": {"id": "porch-when-dark", "name": "Porch light when dark", "when": [{"every": "5m"}],
                        "if": [{"sun": "down"}, {"variable": MODE, "equals": "home"}],
                        "then": [{"device": PORCH, "turn": "on"}]},
    "coffee-tank-low": {"id": "coffee-tank-low", "name": "Coffee tank low",
                        "when": [{"device": COFFEE, "state": "waterLevel", "below": 20}],
                        "then": [{"notify": {"message": "The coffee tank is low", "via": "log"}}]},
    "weekday-heating": {"id": "weekday-heating", "name": "Weekday heating", "when": [{"time": "09:00"}],
                        "if": [{"calendar": {"weekday": ["weekdays"]}}],
                        "then": [{"device": {"id": 231, "name": "Study heater"}, "turn": "on"},
                                 {"device": {"id": 232, "name": "Study lamp"}, "turn": "on"},
                                 {"notify": {"message": "The study is warming up", "via": "log"}}]},
    "dishwasher-done": {"id": "dishwasher-done", "name": "Dishwasher done", "when": [{"time": "20:30"}, {"time": "22:00"}],
                        "if": [{"not": {"any": [{"device": DISHWASHER, "state": "operationState", "equals": state}
                                                for state in ("Run", "DelayedStart", "Pause", "Finished")]}}],
                        "then": [{"plugin_action": {"plugin_id": "com.simons-plugins.domio",
                                                    "action_id": "sendPushNotification"}}]},
    "xmas-trees-on": {"id": "xmas-trees-on", "name": "Xmas trees on", "when": [{"time": "07:00"}, {"time": "16:00"}],
                      "then": [{"device": TREE_LEFT, "turn": "on"}, {"device": TREE_RIGHT, "turn": "on"}]},
}
VIEW_SWITCH = {"waiting-demo": "waiting", "weekday-heating": "on", "dishwasher-done": "on", "garage-heater": "off", "hall-night-light": "on", "porch-when-dark": "on",
               "coffee-tank-low": "on", "xmas-trees-on": "on"}


DEVICE_IDS = {rule_id: 901 + index for index, rule_id in enumerate(SPECS)}  # each rule's invented Indigo device


def _earlier(rule_id, **changes):
    return dict(SPECS[rule_id], **changes)


# Kept versions, oldest first: (the spec text, source, reason). The last one of each is what is loaded, except where a
# rollback put an earlier text back.
VERSIONS = {
    "waiting-demo": [(_earlier("waiting-demo", when=[{"time": "17:00"}], then=[{"device": PORCH, "turn": "on"}]),
                      "apply", "Turn the porch light on in the evening"),
                     (SPECS["waiting-demo"], "apply", "Move to 18:00 and send a message when it is done")],
    "garage-heater": [(_earlier("garage-heater", **{"if": []}), "file", "Edited by hand"),
                      (SPECS["garage-heater"], "apply", "Only on weekdays")],
    "hall-night-light": [(SPECS["hall-night-light"], "file", "First version"),
                         (_earlier("hall-night-light", then=[{"device": {"id": 240, "name": "Hall light"},
                                                              "brightness": 40}]), "apply", "A little brighter"),
                         (SPECS["hall-night-light"], "rollback", "Restored version 1")],
    "porch-when-dark": [(SPECS["porch-when-dark"], "file", "First version")],
    "coffee-tank-low": [(SPECS["coffee-tank-low"], "apply", "Warn when the tank is low")],
    "xmas-trees-on": [(SPECS["xmas-trees-on"], "file", "First version")],
}


def _listing(rule_id):
    if rule_id not in VERSIONS:
        return Listing([], [])
    made = []
    for number, (spec, source, reason) in enumerate(VERSIONS[rule_id], 1):
        text = json.dumps(spec)
        made.append(Version(number, f"2026-12-0{number + 3}T09:00:00+00:00", source, reason, len(text), text))
    return Listing(list(reversed(made)), [])


def _sun(text, verdict):
    return {"kind": "sun", "detail": text, "verdict": verdict}


def _value(subject, op, target, observed, verdict, reason=""):
    """A device-state or variable check as the engine keeps it, with the value it read (none when `observed` is None
    and a reason is given: the value could not be read)."""
    node = {"kind": "variable" if subject.startswith("variable ") else "device",
            "detail": f"{subject} {op} {target!r}", "subject": subject, "op": op, "target": target, "verdict": verdict}
    if reason:
        node["reason"] = reason
    else:
        node["observed"] = observed
    return node


def _tree(*leaves):
    verdicts = [leaf["verdict"] for leaf in leaves]
    top = "false" if "false" in verdicts else "unknown" if "unknown" in verdicts else "true"
    return {"kind": "all", "verdict": top, "children": list(leaves)}


class _World:
    """What the invented rules read, so their condition trees are the engine's own."""

    def read_device_state(self, device_id, state):
        return {(DISHWASHER["id"], "operationState"): "Ready"}[(device_id, state)]


def _engine_tree(rule, when, day=None):
    """The condition tree the engine itself makes for the rule's `if` at `when` (a naive local time)."""
    return evaluate(SPECS[rule].get("if", []), _World(), when, day)[1]


def _record(rule, minutes_ago, outcome, now, count=1, span=0, fired_by=None, conditions=None, errors=None, detail=None,
            version=None, loose=False):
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
    record = compact_trace(trace.to_dict(), spec["name"], spec, version=version)
    if count > 1:  # a run of identical firings, as the history stores them
        first = (now - timedelta(minutes=minutes_ago + span)).replace(tzinfo=None)
        record.update(count=count, first_when=first.replace(tzinfo=timezone.utc).isoformat(timespec="seconds"))
    if loose:  # counted by the previous format: how far apart the runs were is not recorded
        record["loose"] = True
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
    mode = "variable house_mode (300)"
    dark = _tree(_sun("sun is down", "true"), _value(mode, "equals", "home", "home", "true"))
    light = _tree(_sun("sun is down", "false"), _value(mode, "equals", "home", "home", "true"))
    unsure = _tree(_value("Coffee machine (210) state waterLevel", "below", 20, None, "unknown",
                          "cannot read: Coffee machine is not responding"))
    enough = _tree(_value("Coffee machine (210) state waterLevel", "below", 20, 35, "false"))
    every = {"when_index": 0, "kind": "every", "every": "5m"}
    xmas = {"when_index": 1, "kind": "time", "time": "16:00"}
    saturday = datetime(2026, 12, 5, 9, 0)  # the weekday rule is checked on a Saturday and does nothing
    evening = datetime(2026, 12, 6, 22, 0)
    records = [  # oldest first; a run before versions were noted carries none ("version not recorded")
        _record("weekday-heating", int((now.replace(tzinfo=None) - saturday).total_seconds() // 60), "conditions_false", now,
                conditions=_engine_tree("weekday-heating", saturday, date(2026, 12, 5)),
                fired_by={"when_index": 0, "kind": "time", "time": "09:00"}),
        _record("dishwasher-done", int((now.replace(tzinfo=None) - evening).total_seconds() // 60), "ran", now, count=2,
                span=90, conditions=_engine_tree("dishwasher-done", evening), loose=True,
                fired_by={"when_index": 1, "kind": "time", "time": "22:00"}),
        _record("waiting-demo", 3000, "ran", now, version=1),
        _record("xmas-trees-on", 2082, "ran", now, fired_by={"when_index": 0, "kind": "time", "time": "07:00"}),
        _record("coffee-tank-low", 2012, "conditions_false", now, fired_by=changed, conditions=enough),
        _record("xmas-trees-on", 1542, "ran", now, fired_by=xmas, version=1),
        _record("garage-heater", 1452, "ran", now, version=1),
        _record("coffee-tank-low", 1332, "conditions_false", now, fired_by=changed, conditions=enough),
        _record("garage-heater", 672, "ran", now, version=2),
        _record("xmas-trees-on", 642, "failed", now, errors={1: "Tree plug right did not answer"}),
        _record("coffee-tank-low", 568, "conditions_unknown", now, fired_by=changed, conditions=unsure),
        _record("porch-when-dark", 522, "conditions_false", now, count=6, span=25, fired_by=every, conditions=light),
        _record("coffee-tank-low", 312, "conditions_false", now, fired_by=changed, conditions=enough),
        _record("porch-when-dark", 107, "conditions_false", now, count=36, span=175, fired_by=every, conditions=light),
        _record("xmas-trees-on", 102, "ran", now, fired_by=xmas, version=1),
        _record("porch-when-dark", 47, "ran", now, count=12, span=55, fired_by=every, conditions=dark),
        _record("coffee-tank-low", 27, "conditions_false", now, fired_by=changed, conditions=enough),
        _record("garage-heater", 12, "ran", now, version=2),
        _record("coffee-tank-low", 4, "conditions_false", now, fired_by=changed, conditions=enough),
    ]
    records.sort(key=lambda record: record["last_when"])
    entries, view = [], {}
    for rule_id, spec in SPECS.items():
        entries.append(Entry(id=rule_id, name=spec["name"], file=f"{rule_id}.json",
                             spec_text=json.dumps(spec), switch=VIEW_SWITCH[rule_id], summary_line=summarise(spec),
                             loaded_at="2026-12-05T09:00:00+00:00"))
        view[rule_id] = {"switch": VIEW_SWITCH[rule_id], "deviceId": DEVICE_IDS[rule_id], "summary": summarise(spec), "problem": ""}
    view["folder-demo"] = {"switch": "problem", "deviceId": 2, "summary": "", "problem": "Its file is missing"}
    snapshot = Snapshot(built_at="", started_at="", built_mono=0.0, plugin_version="2026.7.0", folder="", folder_error="",
                        dropped_events=0, entries=tuple(entries), failed_files=(), ignored_files=(), problems=(),
                        pending_files=(), first_scan_done=True)
    return build_dashboard(snapshot=snapshot, view=view, names={"folder-demo": "Folder demo"}, records=records, now=now,
                           running=True, plugin_version="2026.7.0", history_began="2026-12-05T09:00:00+00:00",
                           versions=DashboardVersions(_listing))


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

        def do_POST(self):
            """A stand-in for Indigo's command API, for trying the page's switch: it switches the rule whose device
            id is sent, so the next data shows the new status."""
            path = self.path.split("?")[0]
            length = int(self.headers.get("Content-Length") or 0)
            try:
                command = json.loads(self.rfile.read(length))
                rule = next(r for r, d in DEVICE_IDS.items() if d == command["objectId"])
                VIEW_SWITCH[rule] = {"indigo.device.turnOn": "on", "indigo.device.turnOff": "off"}[command["message"]]
                status, body = 200, b"{}"
                print(f"command {command['message']} on device {command['objectId']} ({rule})", flush=True)
            except (ValueError, KeyError, StopIteration, TypeError):
                status, body = 400, b'{"error": "not a command this preview understands"}'
            if path != "/v2/api/command":
                status, body = 404, b""
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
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
