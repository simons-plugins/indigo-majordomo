"""Majordomo: runs automation specs from a folder (see docs/running.md).

This file only connects Indigo to the engine. Threading model: `runConcurrentThread` is the ONLY caller of the
engine, the spec store and Indigo commands. The Indigo callbacks (`deviceUpdated`, `variableUpdated`) only filter
against the watched set and put what changed on a queue; the loop drains the queue, ticks once a second,
rescans the spec folder every 5 seconds, writes trace lines and keeps `status.json`. There is no lock.

The agent actions (`agent_actions.py`) run on another thread. They never call the engine or the store: the loop
publishes an immutable `Snapshot` by replacing `_snapshot` whole (like `_watch`), and the actions read that. Two
exceptions touch the disk: `versions` reads the kept-version files (`spec_versions.py`, written only by the loop,
atomically), and `apply` and `delete` write or remove a spec file in the automations folder. Neither saves a version
or touches the engine: `apply` records what it wrote in `_applied`, the loop loads the file like any other and reads
`_applied` to mark the version as coming from `apply`.
"""

import itertools
import json
import os
import queue
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

try:
    import indigo
except ImportError:  # pragma: no cover - only true outside the Indigo host
    pass

from agent_actions import AgentActions, AppliedTexts, LoopRequest, fail_reply, read_spec_reference
from agent_snapshot import TraceTexts, build_snapshot
from automation_devices import DEVICE_TYPE, LEDGER_FILE, DeviceManager, Settings
from dashboard import build_dashboard, skeleton
from dashboard_detail import DashboardVersions, Reporter
from dashboard_files import DashboardFiles
from engine import Engine
from engine_world import Unreadable, device_unreadable
from device_policy import parse_settings as parse_policy
from indigo_world import IndigoPolicyReader, IndigoReader, IndigoResolver, IndigoWorld, PluginActionNames
from problems import Problems
from run_history import HISTORY_FILE, RunHistory
from spec_store import SpecStore
from spec_versions import MAX_TEXT_CHARS, SpecVersions, TextTooLarge
from trace_report import TraceReporter

PASS_SLEEP = 0.2
# Cadence is kept on a monotonic clock, so a wall clock set back (daylight saving, a time sync) stalls nothing.
TICK_EVERY = 1.0
SCAN_EVERY = 5.0
STATUS_CHECK_EVERY = 5.0
STATUS_HEARTBEAT = 60.0
CLOCK_SET_BACK = timedelta(minutes=5)  # a wall clock this far behind the last time handed out was set back
STATUS_TRACES = 10
DEVICES_EVERY = 1.0  # the devices are also brought up to date at once when something about them changed
SNAPSHOT_EVERY = 1.0  # a snapshot is also published at once when a file loads or goes or a problem comes or goes
MAX_QUEUE = 5000
DASHBOARD_EVERY = 2.0  # the dashboard data is built this often (it is written only when it changed, or as a heartbeat)
PAGE_CHECK_EVERY = 60.0  # the installed dashboard page is compared with the bundled one this often
PAGE_RETRY_EVERY = 30.0  # ... and this often while installing it fails
VERSIONS_RETRY_EVERY = 5.0  # a kept version that could not be saved is tried again this often
HISTORY_SAVE_EVERY = 5.0  # a new record is saved within about this long
HISTORY_COUNT_SAVE_EVERY = 30.0  # a change that only moves counts and times of records that exist is saved this seldom


def _aware(moment: datetime) -> str:
    """A naive local time with its UTC offset, for the status file."""
    return moment.astimezone().isoformat(timespec="seconds")


def _checked(value) -> bool:
    """A checkbox pref as a bool: Indigo may hand a saved checkbox back as the text "false" (and a pref that was never
    set, on an install from before it existed, is the default, on)."""
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes", "on")
    return True if value is None else bool(value)


def _same(old, new) -> bool:
    """Same type and same value (1 and True are different; NaN equals NaN)."""
    return type(old) is type(new) and (old == new or (old != old and new != new))


def _id_of(obj):
    """An object's id for a message; building a message about a broken object must not raise itself."""
    try:
        return obj.id
    except Exception:  # noqa: BLE001 - the object is already known to be broken; the id is only a hint
        return "?"


class Plugin(indigo.PluginBase):
    def __init__(self, plugin_id, plugin_display_name, plugin_version, plugin_prefs, **kwargs):
        super().__init__(plugin_id, plugin_display_name, plugin_version, plugin_prefs, **kwargs)
        self._clock = datetime.now  # wall time: for the engine, the store and the status file
        self._mono = time.monotonic  # for the loop's own cadence
        self.problems = Problems(self.logger, lambda: self._mono())
        self.engine = None
        self.store = None
        self.reporter = None
        self._prefs_folder = None
        self._queue = queue.SimpleQueue()  # device and variable updates: bounded, the oldest are dropped when full
        self._seq = itertools.count()  # the order events arrived in, across both queues (a clock can go back)
        self._control = queue.SimpleQueue()  # switch, delete, start, stop and menu events: never dropped
        self._dropped = 0
        self._dropped_seen = 0
        self._last_drop_at = None
        self._last_now = None  # the latest time handed to the engine
        self._watch = None  # (device id -> frozenset of states, frozenset of variable ids), replaced whole
        self._started_at = None
        self._next_tick = self._next_scan = self._next_status = None  # monotonic deadlines
        self._status_text = None
        self._status_mono = None
        self._snapshot = None  # an immutable agent_snapshot.Snapshot, replaced whole by the loop; None until built
        self._snapshot_dirty = True
        self._seen_problem_changes = -1
        self._trace_texts = TraceTexts()
        self._next_snapshot = None
        self._devices = None  # automation_devices.DeviceManager, set in startup
        self._next_devices = None
        self._agent = None  # AgentActions, set in startup
        self._applied = AppliedTexts()  # what `apply` wrote and the loop has not loaded yet (shared with the actions)
        self._history = None  # run_history.RunHistory (the dashboard's "Recently"), set in startup
        self._dash = None  # dashboard_files.DashboardFiles, set in startup
        self._next_dashboard = self._next_page = self._next_history_save = None  # monotonic deadlines
        self._last_history_save = None  # monotonic time of the last save of the run history
        self._versions = None  # spec_versions.SpecVersions, set in startup: kept copies of each spec (ADR-0007)
        self._dash_notes = None  # dashboard_detail.Reporter
        self._action_names = None  # indigo_world.PluginActionNames, made in startup
        self._dash_versions = None  # dashboard_detail.DashboardVersions: the kept versions as the dashboard reads them
        self._versions_pending: dict = {}  # automation id -> (text, source, reason) not yet saved: the latest only
        self._next_versions = None  # monotonic deadline for the next retry of a pending save
        self._utc = None  # the aware clock the dashboard stamps with (a test sets it); None means the real one

    # -- lifecycle -----------------------------------------------------------

    def startup(self):
        # No super().startup() -- the base class does not define one.
        self._started_at = now = self._clock()
        self.logger.info(f"{self.pluginDisplayName} {self.pluginVersion} starting")
        try:
            self._prefs_folder = os.path.join(indigo.server.getInstallFolderPath(), "Preferences", "Plugins",
                                              self.pluginId)
            resolver = IndigoResolver(indigo)
            self._action_names = PluginActionNames(indigo, logger=self.logger)
            self._devices = DeviceManager(indigo, self.logger, self.problems,
                                          os.path.join(self._prefs_folder, LEDGER_FILE),
                                          os.path.join(self._prefs_folder, "automations"),
                                          lambda: Settings(self.pluginPrefs), lambda: self._mono())
            self.engine = Engine(IndigoWorld(indigo), switch_of=self._devices.switch_wanted)
            self.reporter = TraceReporter(self.logger, self.engine)
            self._versions = SpecVersions(os.path.join(self._prefs_folder, "versions"))
            self._dash_notes = Reporter(self.logger.warning)  # what the dashboard works around is logged once
            self._dash_versions = DashboardVersions(self._versions.list, self._dash_notes)
            self.store = SpecStore(os.path.join(self._prefs_folder, "automations"), self.engine,
                                   resolver, self.logger, self.problems,
                                   on_change=self._refresh_watched, on_removed=self._spec_removed,
                                   before_load=self._include_spec, decide=self._devices.decide,
                                   on_loaded=self._spec_loaded)
            self._devices.bind(self.engine, self._refresh_watched, self.store)
        except OSError as exc:
            return f"could not create the automations folder: {exc}"
        reference = read_spec_reference(getattr(self, "pluginFolderPath", None))
        if reference[1]:
            self.problems.failed("spec reference", reference[1], now)
        self._agent = AgentActions(lambda: self._snapshot, resolver, reference, lambda: self._mono(), self.logger,
                                   self.pluginVersion, clock=lambda: self._clock(),
                                   reader_factory=lambda: IndigoReader(indigo), versions=self._versions,
                                   applied=self._applied, policy_settings=lambda: parse_policy(self.pluginPrefs),
                                   policy_reader=IndigoPolicyReader(indigo), action_names=self._action_names,
                                   remove_devices=self._remove_devices_on_loop)
        self._start_dashboard(now)
        indigo.devices.subscribeToChanges()
        indigo.variables.subscribeToChanges()
        self._devices.discover(now)
        self._refresh_watched()
        self.store.rescan(now)  # sees the files; they load once a second scan finds them unchanged
        self._next_scan = self._mono() + SCAN_EVERY
        self.logger.info(f"watching {self.store.folder} for automation files")

    def shutdown(self):
        # No super().shutdown() -- the base class does not define one. Engine state is not persisted.
        self.logger.info(f"{self.pluginDisplayName} shutting down")
        if self.store is None:  # startup returned its error message: there is nothing to write
            return
        try:
            self._write_status(self._clock(), running=False, force=True)
        except Exception:
            self.logger.exception("could not write the final status.json")
        self._finish_dashboard(self._clock())
        if self._versions_pending:
            try:
                self.logger.error("no version was kept of the latest text of these automations, because saving "
                                  f"failed and the plugin is stopping: {', '.join(sorted(self._versions_pending))}")
            except Exception:
                self.logger.exception("could not report the unsaved versions")

    def closedPrefsConfigUi(self, values_dict, user_cancelled):
        """The settings dialog closed: look at the dashboard page setting on the next pass (the loop does the work)."""
        if not user_cancelled:
            self._next_page = None

    def _refresh_watched(self):
        """Called by the store after every single load or removal, and once at startup."""
        self._snapshot_dirty = True
        watched = self.engine.watched()
        devices: dict = {}
        for device_id, state in watched.device_states:
            devices.setdefault(device_id, set()).add(state)
        self._watch = ({k: frozenset(v) for k, v in devices.items()}, frozenset(watched.variables))

    def _spec_removed(self, auto_id, name, traces, now):
        """The store unloaded a rule: report its traces, and mark its device (which stays)."""
        self._record_removed(auto_id, name, traces, now)
        try:
            self.reporter.report_removed(auto_id, name, traces, now)
        finally:
            self._devices.spec_removed(auto_id, now)
            self._snapshot_dirty = True

    def _spec_loaded(self, spec, text, now):
        """The store loaded a rule: keep a version of its text, and record the rule and make its device. Each is
        independent: a failure in one never stops the other (the version side never raises; a failure of the device
        side is raised afterwards, for the store to report as before)."""
        source, reason = self._applied.take(spec["id"], text) or ("file", "")
        self._keep_version(spec["id"], text, now, source, reason)
        self._devices.accept(spec, text, now)

    def _keep_version(self, auto_id, text, now, source, reason=""):
        """Hold `text` as the latest unsaved text of `auto_id` and try to save it. Loop only; never raises."""
        self._versions_pending[auto_id] = (text, source, reason)
        self._save_pending(auto_id, now)

    def _save_pending(self, auto_id, now):
        text, source, reason = self._versions_pending[auto_id]
        key = f"spec versions:{auto_id}"
        try:
            result = self._versions.save(auto_id, text, now, source, reason)
        except TextTooLarge:  # this can never succeed, so it is reported and dropped, not retried
            del self._versions_pending[auto_id]
            self.problems.failed(key, f"automation {auto_id!r} loaded and runs, but no version of it is kept: its text "
                                      f"is {len(text)} characters, over the limit of {MAX_TEXT_CHARS} for a kept "
                                      "version. This clears when a smaller text of it is saved", now)
            return
        except Exception as exc:  # the rule is loaded either way; what could not be kept is reported and retried
            self._next_versions = self._mono() + VERSIONS_RETRY_EVERY
            self.problems.failed(key, f"could not keep a version of automation {auto_id!r} "
                                      f"({type(exc).__name__}: {exc}); the rule loaded and runs as normal, and the save "
                                      f"is tried again every {VERSIONS_RETRY_EVERY:.0f} seconds. Only the latest unsaved "
                                      "text of a rule is held: if it changes again before this succeeds, the text in "
                                      "between is not kept, and if the plugin stops first, this one is lost", now, exc)
            return
        del self._versions_pending[auto_id]
        self.problems.resolved(key, now)
        if result.number is None:
            return  # the text was already the newest kept version: nothing was saved, so nothing was pruned
        if self._dash_versions is not None:
            self._dash_versions.invalidate(auto_id)  # the dashboard reads the kept versions again
        if result.prune_errors:
            self.problems.failed(f"spec versions prune:{auto_id}", f"kept a version of automation {auto_id!r}, but "
                                 + "; ".join(result.prune_errors) + " (old versions stay until this works)", now)
        else:
            self.problems.resolved(f"spec versions prune:{auto_id}", now)

    def _retry_versions(self, now):
        for auto_id in sorted(self._versions_pending):
            self._save_pending(auto_id, now)

    def _include_spec(self, spec):
        """Start watching a spec's items before the engine reads its baseline, so nothing in between is filtered. The
        runs the engine holds are first recorded under the text they ran with: the load that follows replaces the
        rule, and a run still going is then abandoned, which must not make it look like a run of the new text."""
        if self._history is not None and self.store is not None:
            self._guard("recording run history", self._record_history, self._clock())
        devices = dict(self._watch[0]) if self._watch else {}
        variables = set(self._watch[1]) if self._watch else set()
        for item in spec["when"]:
            if "device" in item:
                device_id = item["device"]["id"]
                devices[device_id] = frozenset(devices.get(device_id, ())) | {item["state"]}
            elif "variable" in item:
                variables.add(item["variable"]["id"])
        self._watch = (devices, frozenset(variables))

    # -- Indigo callbacks: filter and queue, nothing else -----------------------

    def deviceUpdated(self, origDev, newDev):
        try:
            super().deviceUpdated(origDev, newDev)
        except Exception as exc:
            self._callback_problem("deviceUpdated base", exc)
        else:
            self._callback_ok("deviceUpdated base")
        try:
            self._queue_device(origDev, newDev)
        except Exception as exc:
            self._callback_problem("deviceUpdated", exc, f" for device {_id_of(newDev)}")
        else:
            self._callback_ok("deviceUpdated")

    def _queue_device(self, origDev, newDev):
        watch = self._watch
        wanted = watch[0].get(newDev.id) if watch else None
        if not wanted:
            return
        # A disabled or errored device's states are stale. Reading the flags can raise: that is not "readable", it
        # is a callback problem, so nothing is queued as a value (see `_callback_problem`).
        now_bad = device_unreadable(newDev.id, newDev.name, newDev.enabled, newDev.errorState)
        was_bad = device_unreadable(origDev.id, origDev.name, origDev.enabled, origDev.errorState)
        # Going unreadable or recovering is told about every watched state; otherwise only the changed ones.
        everything = bool(now_bad) != bool(was_bad)
        changed = {}
        for state in wanted:
            if state not in newDev.states:
                continue
            value = newDev.states[state]
            if not everything and state in origDev.states and _same(origDev.states[state], value):
                continue
            changed[state] = Unreadable(now_bad) if now_bad else value
        if changed:
            self._enqueue(("device", newDev.id, changed))

    def variableUpdated(self, origVar, newVar):
        try:
            super().variableUpdated(origVar, newVar)
        except Exception as exc:
            self._callback_problem("variableUpdated base", exc)
        else:
            self._callback_ok("variableUpdated base")
        try:
            watch = self._watch
            if watch and newVar.id in watch[1] and not _same(origVar.value, newVar.value):
                self._enqueue(("variable", newVar.id, newVar.value))
        except Exception as exc:
            self._callback_problem("variableUpdated", exc)
        else:
            self._callback_ok("variableUpdated")

    # The device callbacks below only describe what happened and enqueue it: the loop does the rest.

    def actionControlDevice(self, action, dev):
        """A client or another plugin switched a rule's device (relay on, off or toggle)."""
        try:
            if dev.deviceTypeId != DEVICE_TYPE:
                return
            act = action.deviceAction
            if act == indigo.kDeviceAction.TurnOn:
                self._control_event(("switch", dev.id, True))
            elif act == indigo.kDeviceAction.TurnOff:
                self._control_event(("switch", dev.id, False))
            elif act == indigo.kDeviceAction.Toggle:  # worked out by the loop, from what it knows, not from here
                self._control_event(("switch", dev.id, "toggle"))
        except Exception as exc:
            self._callback_problem("actionControlDevice", exc)

    def deviceDeleted(self, dev):
        try:
            super().deviceDeleted(dev)
        except Exception as exc:
            self._callback_problem("deviceDeleted base", exc)
        try:
            if dev.pluginId == self.pluginId and dev.deviceTypeId == DEVICE_TYPE:
                self._control_event(("deleted", dev.id, None))
        except Exception as exc:
            self._callback_problem("deviceDeleted", exc)

    def deviceStartComm(self, dev):
        try:
            if dev.deviceTypeId == DEVICE_TYPE:
                self._control_event(("start", dev.id, None))
        except Exception as exc:
            self._callback_problem("deviceStartComm", exc)

    def deviceStopComm(self, dev):
        try:
            if dev.deviceTypeId == DEVICE_TYPE:
                self._control_event(("stop", dev.id, None))
        except Exception as exc:
            self._callback_problem("deviceStopComm", exc)

    def didDeviceCommPropertyChange(self, origDev, newDev):
        """The plugin rewrites an automation device's `specHash` on every spec edit; that must not restart the device."""
        if newDev.deviceTypeId == DEVICE_TYPE and origDev.deviceTypeId == DEVICE_TYPE:
            return False
        return super().didDeviceCommPropertyChange(origDev, newDev)

    def menuRecreateDevices(self):
        self._control_event(("menu", "recreate", None))

    def menuRemoveGoneDevices(self):
        self._control_event(("menu", "remove", None))

    def _remove_devices_on_loop(self, only: Optional[str]):
        """The `remove_devices` action's way in (an Indigo callback thread). The devices belong to the loop, so the
        request is put on the control queue and the loop does it, through the same `remove_gone` as the menu item;
        this waits for the answer. Returns remove_gone's dict, or raises TimeoutError (see LoopRequest.wait)."""
        request = LoopRequest(only)
        self._control_event(("menu", "remove_request", request))
        return request.wait()

    def _control_event(self, item):
        """Control events (a switch, a deleted device, a menu item) have a queue of their own that is never trimmed."""
        self._control.put(item + (self._clock(), next(self._seq)))

    def _enqueue(self, item):
        """Queue a change with the time it arrived. If the queue is over its limit, the oldest are dropped."""
        arrival = self._clock()
        self._queue.put(item + (arrival, next(self._seq)))
        while self._queue.qsize() > MAX_QUEUE:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
            self._dropped += 1
            self._last_drop_at = arrival

    def _callback_problem(self, what, exc, subject=""):
        self.problems.failed(f"callback {what}", f"{what} could not queue the change{subject}: "
                             f"{type(exc).__name__}: {exc}",
                             self._clock(), exc)

    def _callback_ok(self, what):
        """Only the path that just succeeded is cleared, and only when it was a problem."""
        key = f"callback {what}"
        if self.problems.is_current(key):
            self.problems.ok(key, self._clock())

    # -- the loop (the only thread that touches the engine) ----------------------

    def runConcurrentThread(self):
        try:
            while True:
                self._cycle()
                self.sleep(PASS_SLEEP)
        except self.StopThread:
            pass

    def _guard(self, label, fn, now):
        """One part of a pass. A failure is a persistent problem, not a traceback every pass, and stops nothing."""
        try:
            fn(now)
        except Exception as exc:
            self.problems.failed(label, f"{label} failed: {type(exc).__name__}: {exc}", now, exc)
        else:
            self.problems.ok(label, now)

    def _cycle(self):
        """One pass of the loop; `now` is read once and used for everything in it."""
        now, mono = self._clock(), self._mono()
        if self._last_now is not None and now < self._last_now - CLOCK_SET_BACK:
            self._last_now = now  # the wall clock was set back: do not keep stamping events from the old future
        self._guard("draining events", self._drain, now)
        if self._next_tick is None or mono >= self._next_tick:
            self._next_tick = mono + TICK_EVERY
            self._guard("engine tick", self._tick, now)
        if self._next_scan is None or mono >= self._next_scan:
            self._next_scan = mono + SCAN_EVERY
            self._guard("scanning the automations folder", self._scan, now)
        if self._versions_pending and (self._next_versions is None or mono >= self._next_versions):
            self._next_versions = mono + VERSIONS_RETRY_EVERY
            self._guard("retrying kept versions", self._retry_versions, now)
        if self._devices is not None and (self._devices.dirty or self._next_devices is None
                                          or mono >= self._next_devices):
            self._next_devices = mono + DEVICES_EVERY
            self._guard("updating the automation devices", self._update_devices, now)
        self._guard("reporting traces", self._report, now)
        if self.problems.changes != self._seen_problem_changes:
            self._seen_problem_changes = self.problems.changes
            self._snapshot_dirty = True
        if self._snapshot_dirty or self._next_snapshot is None or mono >= self._next_snapshot:
            self._next_snapshot = mono + SNAPSHOT_EVERY
            self._guard("publishing the agent snapshot", self._publish, now)
        self.problems.expire(now)
        if self._next_status is None or mono >= self._next_status:
            self._next_status = mono + STATUS_CHECK_EVERY
            self._guard("writing status.json", self._write_status, now)
        self._dashboard_steps(now, mono)  # last: each step is guarded, and none can stop or delay a rule

    def _handed(self, now):
        self._last_now = now if self._last_now is None else max(self._last_now, now)

    def _tick(self, now):
        self.engine.tick(now)
        self._handed(now)

    def _scan(self, now):
        self.store.rescan(now)
        self._handed(now)

    def _drain(self, now):
        if self._dropped > self._dropped_seen:
            self._dropped_seen = self._dropped
            self.problems.failed("event queue overflow", f"{self._dropped} device or variable updates were dropped "
                                 "because the plugin could not keep up", now)
        else:
            self.problems.ok("event queue overflow", now)
        failed = False
        events = []
        # Updates are taken first and control events (a person's switch) second: an event that is in the second
        # snapshot may be older than one in the first, never newer, so a switch-off is never handled after an update
        # that arrived after it. They are then handled in the order they arrived (ties: the control event first).
        for order, q in ((1, self._queue), (0, self._control)):
            for _ in range(q.qsize()):
                try:
                    events.append((order,) + q.get_nowait())
                except queue.Empty:
                    break
        events.sort(key=lambda e: e[5])
        for _order, kind, key, value, arrival, _seq in events:
            # Events keep their order and never go back in time; none is later than this pass.
            stamp = min(max(arrival, self._last_now or arrival), now)
            try:
                if kind == "device":
                    self.engine.on_device_states(key, value, stamp)
                elif kind == "variable":
                    self.engine.on_variable(key, value, stamp)
                elif kind == "switch":
                    self._devices.on_switch(key, value, stamp)
                elif kind == "deleted":
                    self._devices.on_deleted(key, stamp)
                elif kind == "start":
                    self._devices.on_started(key, stamp)
                elif kind == "stop":
                    self._devices.on_stopped(key, stamp)
                elif key == "recreate":
                    self._devices.recreate_missing(stamp)
                elif key == "remove_request":
                    value.run(lambda: self._devices.remove_gone(stamp, value.only, agent=True))
                else:
                    self._devices.remove_gone(stamp)
            except Exception as exc:  # this event is lost; the others are not
                failed = True
                self.problems.failed("engine event", f"handling a {kind} event failed: "
                                     f"{type(exc).__name__}: {exc}", now, exc)
            self._handed(stamp)
        if not failed:
            self.problems.ok("engine event", now)

    def _update_devices(self, now):
        self._devices.reconcile(now, self.engine, self.store)
        self._snapshot_dirty = True

    def _report(self, now):
        self.reporter.report(self.store.loaded(), now)

    def _publish(self, now):
        """Build a snapshot for the agent actions and replace the old one whole. Loop only."""
        self._snapshot_dirty = False
        self._snapshot = build_snapshot(self.store, self.engine, self.problems, now, self._mono(), self._dropped,
                                        self.pluginVersion, _aware(self._started_at), self._trace_texts,
                                        self._devices.view(self.engine))

    # -- agent actions (another thread: they read `_snapshot` and call no engine or store) --------------------

    def _agent_run(self, name, action):
        agent = self._agent
        if agent is None:
            return fail_reply(name, "the plugin is still starting, or failed to start (see the Indigo event log); "
                                    "call again in a few seconds")
        return agent.run(name, action.props)

    def action_spec_reference(self, action, dev=None, callerWaitingForResult=None):
        return self._agent_run("spec_reference", action)

    def action_list(self, action, dev=None, callerWaitingForResult=None):
        return self._agent_run("list", action)

    def action_get(self, action, dev=None, callerWaitingForResult=None):
        return self._agent_run("get", action)

    def action_traces(self, action, dev=None, callerWaitingForResult=None):
        return self._agent_run("traces", action)

    def action_validate(self, action, dev=None, callerWaitingForResult=None):
        return self._agent_run("validate", action)

    def action_explain(self, action, dev=None, callerWaitingForResult=None):
        return self._agent_run("explain", action)

    def action_versions(self, action, dev=None, callerWaitingForResult=None):
        return self._agent_run("versions", action)

    def action_apply(self, action, dev=None, callerWaitingForResult=None):
        return self._agent_run("apply", action)

    def action_delete(self, action, dev=None, callerWaitingForResult=None):
        return self._agent_run("delete", action)

    def action_rollback(self, action, dev=None, callerWaitingForResult=None):
        return self._agent_run("rollback", action)

    def action_remove_devices(self, action, dev=None, callerWaitingForResult=None):
        return self._agent_run("remove_devices", action)

    # -- status file -------------------------------------------------------------

    def _status(self, running) -> dict:
        automations = {}
        view = self._devices.view(self.engine)
        for auto_id, info in sorted(self.store.loaded().items()):
            try:
                automations[auto_id] = {
                    "file": info["file"], "summary": self.engine.summary(auto_id),
                    "switch": view.get(auto_id, {}).get("switch", "none"),
                    "device_id": view.get(auto_id, {}).get("deviceId", 0),
                    "plain_english": view.get(auto_id, {}).get("summary", ""),
                    "traces": [t.to_dict() for t in self.engine.traces(auto_id)[-STATUS_TRACES:]],
                }
            except Exception as exc:
                automations[auto_id] = {"error": f"{type(exc).__name__}: {exc}"}
        return {
            "started_at": _aware(self._started_at), "plugin_version": self.pluginVersion,
            "dropped_events": self._dropped,
            "last_drop_at": _aware(self._last_drop_at) if self._last_drop_at else None,
            "running": running, "folder": self.store.folder, "folder_error": self.store.folder_error,
            "problems": self.problems.current(), "ignored_files": self.store.ignored_files(),
            "automations": automations, "failed_files": self.store.failed_files(),
            "device_mismatches": self._devices.mismatches(self.engine),
        }

    def _write_status(self, now, running=True, force=False):
        """Atomic write, when something other than `written_at` changed, or as a heartbeat every 60 seconds."""
        content = self._status(running)
        text = json.dumps(content, sort_keys=True, allow_nan=False)
        mono = self._mono()
        due = self._status_mono is None or not 0 <= mono - self._status_mono < STATUS_HEARTBEAT
        if text == self._status_text and not due and not force:
            return
        document = json.dumps(dict(content, written_at=_aware(now)), indent=1, sort_keys=True,
                              allow_nan=False)
        path = os.path.join(self._prefs_folder, "status.json")
        temp = path + ".tmp"
        with open(temp, "w", encoding="utf-8") as handle:
            handle.write(document)
        os.replace(temp, path)
        self._status_text, self._status_mono = text, mono

    # -- dashboard (docs/dashboard.md): a page in Web Assets and a data file it polls ---------------------------

    def _utc_now(self) -> datetime:
        """Now with a UTC offset, read at call time. The engine's naive local times are ambiguous in the hour a clock
        change repeats, so everything the dashboard writes is stamped from this."""
        return self._utc() if self._utc is not None else datetime.now(timezone.utc)

    def _aware_when(self, when: datetime, now: datetime, utc: datetime) -> str:
        """A trace's naive local time as text with a UTC offset: how long before this pass it was, taken from `utc`.
        A time from the future or more than a day back (the wall clock was moved) is read as local instead."""
        ago = now - when
        if timedelta(0) <= ago < timedelta(days=1):
            return (utc - ago).astimezone().isoformat(timespec="seconds")
        return when.astimezone().isoformat(timespec="seconds")

    def _start_dashboard(self, now):
        """Load the run history and make the file helper. Nothing here may stop startup."""
        try:
            self._history = RunHistory(os.path.join(self._prefs_folder, HISTORY_FILE), self._action_names)
            failure = self._history.load(self._utc_now())
            if failure:
                self.problems.failed("run history", failure, now)
        except Exception as exc:
            self._history = None
            self.problems.failed("run history", f"the run history could not be set up: {type(exc).__name__}: {exc}",
                                 now, exc)
        try:
            self._dash = DashboardFiles(indigo.server.getInstallFolderPath(), getattr(self, "pluginFolderPath", None),
                                        self.logger)
        except Exception as exc:
            self._dash = None
            self.problems.failed("dashboard", f"the dashboard could not be set up: {type(exc).__name__}: {exc}", now,
                                 exc)

    def _dashboard_steps(self, now, mono):
        if self._history is not None and self.store is not None:
            self._guard("recording run history", self._record_history, now)
            if self._history_save_due(mono):
                self._next_history_save = mono + HISTORY_SAVE_EVERY
                self._guard("saving run history", self._save_history, now)
        if self._dash is None:
            return
        if self._next_page is None or mono >= self._next_page:
            self._next_page = mono + PAGE_RETRY_EVERY  # replaced by the longer wait below when it works
            self._guard("installing the dashboard page", self._install_page, now)
        if self._next_dashboard is None or mono >= self._next_dashboard:
            self._next_dashboard = mono + DASHBOARD_EVERY
            self._guard("writing the dashboard data", self._write_dashboard, now)

    def _history_save_due(self, mono) -> bool:
        """A new record is saved within HISTORY_SAVE_EVERY; a change that only moves counts and times waits for
        HISTORY_COUNT_SAVE_EVERY since the last save, so a chatty rule does not rewrite the file every few seconds."""
        history = self._history
        if not history.dirty or (self._next_history_save is not None and mono < self._next_history_save):
            return False
        if history.urgent or self._last_history_save is None:
            return True
        return mono - self._last_history_save >= HISTORY_COUNT_SAVE_EVERY or mono < self._last_history_save

    def _record_history(self, now):
        texts, loaded = self.store.loaded_texts(), self.store.loaded()
        utc, live, batch = self._utc_now(), set(), []
        for auto_id, info in loaded.items():
            try:
                traces = self.engine.traces(auto_id)
            except KeyError:
                continue
            live.update(id(t) for t in traces)
            batch.append((auto_id, info.get("name") or auto_id, traces, texts.get(auto_id)))
        self._history.observe(loaded, utc)
        self._history.ingest_all(batch, lambda when: self._aware_when(when, now, utc), self._version_of)
        self._history.forget_except(live, set(loaded))
        if self.store.first_scan_complete:  # before then the rules are not all known, and none may be forgotten
            self._history.prune_facts(set(loaded) | set(self._devices.rules))

    def _version_of(self, auto_id, text):
        """The number of the kept version of `auto_id` with exactly this text, or None (a run is then recorded without
        one, and shown as "version not recorded"). Never raises."""
        return self._dash_versions.number_for(auto_id, text) if self._dash_versions is not None else None

    def _record_removed(self, auto_id, name, traces, now):
        """The traces of a rule the store just unloaded, before they are lost. Never raises."""
        if self._history is None:
            return
        try:
            utc = self._utc_now()
            self._history.ingest(auto_id, name or auto_id, traces, None,
                                 lambda when: self._aware_when(when, now, utc))
        except Exception as exc:
            self.problems.failed("recording run history", f"recording run history failed: "
                                 f"{type(exc).__name__}: {exc}", now, exc)

    def _save_history(self, now):
        self._history.save(self._utc_now())
        self._last_history_save = self._mono()
        self.problems.ok("run history", now)  # a load problem clears once the new file is written

    def _install_page(self, now):
        self._dash.sync_page(_checked(self.pluginPrefs.get("manageDashboard")))
        self._next_page = self._mono() + PAGE_CHECK_EVERY

    def _dashboard_document(self, now, running):
        """The dashboard data from what the loop already knows; None before the first snapshot exists."""
        snapshot = self._snapshot
        if snapshot is None:
            return None
        view = self._devices.view(self.engine)
        names = {auto_id: rule.name for auto_id, rule in self._devices.rules.items()}
        history, utc = self._history, self._utc_now()
        lost = history.lost_notice(utc) if history else {
            "since": utc.astimezone().isoformat(timespec="seconds"),
            "message": "The run history could not be set up, so Recently is empty. It does not mean nothing happened."}
        return build_dashboard(
            snapshot=snapshot, view=view, names=names, records=history.records if history else [], now=utc,
            running=running, plugin_version=self.pluginVersion, history_lost=lost,
            plugin_problems=self.problems.current(), facts=history.facts if history else {},
            history_began=history.began if history else "", versions=self._dash_versions, report=self._dash_notes,
            action_names=self._action_names)

    def _write_dashboard(self, now):
        document = self._dashboard_document(now, True)
        if document is not None:
            self._dash.write_data(document, self._mono(), stable=skeleton(document))

    def _finish_dashboard(self, now):
        """At shutdown: the last runs, the history on disk, and the data file saying the plugin is not running."""
        for label, step in (("record the last runs", lambda: self._history and self._record_history(now)),
                            ("save the run history", lambda: self._history and self._history.save(self._utc_now())),
                            ("write the final dashboard data", self._write_final_dashboard)):
            try:
                step()
            except Exception:
                self.logger.exception(f"could not {label}")

    def _write_final_dashboard(self):
        document = self._dashboard_document(self._clock(), False) if self._dash is not None else None
        if document is not None:
            self._dash.write_data(document, self._mono(), force=True, stable=skeleton(document))
