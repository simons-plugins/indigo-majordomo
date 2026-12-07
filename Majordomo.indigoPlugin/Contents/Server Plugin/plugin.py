"""Majordomo: runs automation specs from a folder (see docs/running.md).

This file only connects Indigo to the engine. Threading model: `runConcurrentThread` is the ONLY caller of the
engine, the spec store and Indigo commands. The Indigo callbacks (`deviceUpdated`, `variableUpdated`) only filter
against the watched set and put what changed on a queue; the loop drains the queue, ticks once a second,
rescans the spec folder every 5 seconds, writes trace lines and keeps `status.json`. There is no lock.
"""

import json
import os
import queue
from datetime import datetime, timedelta

try:
    import indigo
except ImportError:  # pragma: no cover - only true outside the Indigo host
    pass

from engine import Engine
from indigo_world import IndigoResolver, IndigoWorld
from problems import Problems
from spec_store import SpecStore
from trace_report import TraceReporter

PASS_SLEEP = 0.2
TICK_EVERY = timedelta(seconds=1)
SCAN_EVERY = timedelta(seconds=5)
STATUS_CHECK_EVERY = timedelta(seconds=5)
STATUS_HEARTBEAT = timedelta(seconds=60)
STATUS_TRACES = 10
MAX_QUEUE = 5000


def _same(old, new) -> bool:
    """Same type and same value (1 and True are different; NaN equals NaN)."""
    return type(old) is type(new) and (old == new or (old != old and new != new))


class Plugin(indigo.PluginBase):
    def __init__(self, plugin_id, plugin_display_name, plugin_version, plugin_prefs, **kwargs):
        super().__init__(plugin_id, plugin_display_name, plugin_version, plugin_prefs, **kwargs)
        self._clock = datetime.now
        self.problems = Problems(self.logger)
        self.engine = None
        self.store = None
        self.reporter = None
        self._prefs_folder = None
        self._queue = queue.SimpleQueue()
        self._dropped = 0
        self._dropped_seen = 0
        self._watch = None  # (device id -> frozenset of states, frozenset of variable ids), replaced whole
        self._callback_failed = False
        self._started_at = None
        self._next_tick = self._next_scan = self._next_status = None
        self._status_text = None
        self._status_at = None

    # -- lifecycle -----------------------------------------------------------

    def startup(self):
        # No super().startup() -- the base class does not define one.
        self._started_at = now = self._clock()
        self.logger.info(f"{self.pluginDisplayName} {self.pluginVersion} starting")
        try:
            self._prefs_folder = os.path.join(indigo.server.getInstallFolderPath(), "Preferences", "Plugins",
                                              self.pluginId)
            self.engine = Engine(IndigoWorld(indigo))
            self.reporter = TraceReporter(self.logger, self.engine)
            self.store = SpecStore(os.path.join(self._prefs_folder, "automations"), self.engine,
                                   IndigoResolver(indigo), self.logger, self.problems,
                                   on_change=self._refresh_watched, on_removed=self.reporter.report_removed)
        except OSError as exc:
            return f"could not create the automations folder: {exc}"
        indigo.devices.subscribeToChanges()
        indigo.variables.subscribeToChanges()
        self._refresh_watched()
        self.store.rescan(now)  # sees the files; they load once a second scan finds them unchanged
        self._next_scan = now + SCAN_EVERY
        self.logger.info(f"watching {self.store.folder} for automation files")

    def shutdown(self):
        # No super().shutdown() -- the base class does not define one. Engine state is not persisted.
        self.logger.info(f"{self.pluginDisplayName} shutting down")
        try:
            self._write_status(self._clock(), running=False, force=True)
        except Exception:
            self.logger.exception("could not write the final status.json")

    def _refresh_watched(self):
        """Called by the store after every single load or removal, and once at startup."""
        watched = self.engine.watched()
        devices: dict = {}
        for device_id, state in watched.device_states:
            devices.setdefault(device_id, set()).add(state)
        self._watch = ({k: frozenset(v) for k, v in devices.items()}, frozenset(watched.variables))

    # -- Indigo callbacks: filter and queue, nothing else -----------------------

    def deviceUpdated(self, origDev, newDev):
        try:
            super().deviceUpdated(origDev, newDev)
        except Exception as exc:
            self._callback_problem("deviceUpdated base", exc)
        try:
            watch = self._watch
            wanted = watch[0].get(newDev.id) if watch else None
            if not wanted:
                return
            changed = {}
            for state in wanted:
                if state not in newDev.states:
                    continue
                value = newDev.states[state]
                if state in origDev.states and _same(origDev.states[state], value):
                    continue
                changed[state] = value
            if changed:
                self._enqueue(("device", newDev.id, changed))
            self._callback_ok()
        except Exception as exc:
            self._callback_problem("deviceUpdated", exc)

    def variableUpdated(self, origVar, newVar):
        try:
            super().variableUpdated(origVar, newVar)
        except Exception as exc:
            self._callback_problem("variableUpdated base", exc)
        try:
            watch = self._watch
            if watch and newVar.id in watch[1] and not _same(origVar.value, newVar.value):
                self._enqueue(("variable", newVar.id, newVar.value))
            self._callback_ok()
        except Exception as exc:
            self._callback_problem("variableUpdated", exc)

    def _enqueue(self, item):
        self._queue.put(item)
        while self._queue.qsize() > MAX_QUEUE:  # drop the oldest; the loop reports it
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
            self._dropped += 1

    def _callback_problem(self, what, exc):
        self._callback_failed = True
        self.problems.failed(f"callback {what}", f"{what} could not queue the change: {type(exc).__name__}: {exc}",
                             self._clock(), exc)

    def _callback_ok(self):
        if self._callback_failed:
            self._callback_failed = False
            now = self._clock()
            for key in ("deviceUpdated", "variableUpdated", "deviceUpdated base", "variableUpdated base"):
                self.problems.ok(f"callback {key}", now)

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
        now = self._clock()
        self._guard("draining events", self._drain, now)
        if self._next_tick is None or now >= self._next_tick:
            self._next_tick = now + TICK_EVERY
            self._guard("engine tick", self.engine.tick, now)
        if self._next_scan is None or now >= self._next_scan:
            self._next_scan = now + SCAN_EVERY
            self._guard("scanning the automations folder", self.store.rescan, now)
        self._guard("reporting traces", self._report, now)
        if self._next_status is None or now >= self._next_status:
            self._next_status = now + STATUS_CHECK_EVERY
            self._guard("writing status.json", self._write_status, now)

    def _drain(self, now):
        if self._dropped > self._dropped_seen:
            self._dropped_seen = self._dropped
            self.problems.failed("event queue overflow", f"{self._dropped} device or variable updates were dropped "
                                 "because the plugin could not keep up", now)
        else:
            self.problems.ok("event queue overflow", now)
        failed = delivered = False
        for _ in range(self._queue.qsize()):
            try:
                kind, key, value = self._queue.get_nowait()
            except queue.Empty:
                break
            try:
                if kind == "device":
                    self.engine.on_device_states(key, value, now)
                else:
                    self.engine.on_variable(key, value, now)
            except Exception as exc:  # this event is lost; the others are not
                failed = True
                self.problems.failed("engine event", f"passing a {kind} change to the engine failed: "
                                     f"{type(exc).__name__}: {exc}", now, exc)
            else:
                delivered = True
        if delivered and not failed:
            self.problems.ok("engine event", now)

    def _report(self, now):
        self.reporter.report(self.store.loaded(), now)

    # -- status file -------------------------------------------------------------

    def _status(self, running) -> dict:
        automations = {}
        for auto_id, info in sorted(self.store.loaded().items()):
            try:
                automations[auto_id] = {
                    "file": info["file"], "enabled": info["enabled"], "summary": self.engine.summary(auto_id),
                    "traces": [t.to_dict() for t in self.engine.traces(auto_id)[-STATUS_TRACES:]],
                }
            except Exception as exc:
                automations[auto_id] = {"error": f"{type(exc).__name__}: {exc}"}
        return {
            "started_at": self._started_at.isoformat(timespec="seconds"), "plugin_version": self.pluginVersion,
            "running": running, "folder": self.store.folder, "folder_error": self.store.folder_error,
            "problems": self.problems.current(), "ignored_files": self.store.ignored_files(),
            "automations": automations, "failed_files": self.store.failed_files(),
        }

    def _write_status(self, now, running=True, force=False):
        """Atomic write, when something other than `written_at` changed, or as a heartbeat every 60 seconds."""
        content = self._status(running)
        text = json.dumps(content, sort_keys=True, allow_nan=False)
        due = self._status_at is None or now - self._status_at >= STATUS_HEARTBEAT
        if text == self._status_text and not due and not force:
            return
        document = json.dumps(dict(content, written_at=now.isoformat(timespec="seconds")), indent=1, sort_keys=True,
                              allow_nan=False)
        path = os.path.join(self._prefs_folder, "status.json")
        temp = path + ".tmp"
        with open(temp, "w", encoding="utf-8") as handle:
            handle.write(document)
        os.replace(temp, path)
        self._status_text, self._status_at = text, now
