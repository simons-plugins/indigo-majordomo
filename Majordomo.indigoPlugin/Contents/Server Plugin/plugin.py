"""Majordomo: runs automation specs from a folder (see docs/running.md).

This file only connects Indigo to the engine: callbacks in, `engine.tick` once a second, spec files rescanned
every 5 seconds, trace lines out, a status file out. The behaviour lives in the engine and the modules around it.
"""

import json
import os
import threading
from datetime import datetime, timedelta

try:
    import indigo
except ImportError:  # pragma: no cover - only true outside the Indigo host
    pass

from engine import Engine
from indigo_world import IndigoResolver, IndigoWorld
from spec_store import SpecStore
from trace_report import TraceReporter

SCAN_EVERY = timedelta(seconds=5)
STATUS_EVERY = timedelta(seconds=5)


class Plugin(indigo.PluginBase):
    def __init__(self, plugin_id, plugin_display_name, plugin_version, plugin_prefs, **kwargs):
        super().__init__(plugin_id, plugin_display_name, plugin_version, plugin_prefs, **kwargs)
        self._clock = datetime.now
        self._lock = threading.Lock()  # every engine call, and the `now` it is given, happen under this
        self.engine = None
        self.store = None
        self.reporter = None
        self._prefs_folder = None
        self._watched = None
        self._next_scan = None
        self._next_status = None
        self._status_text = None

    # -- lifecycle -----------------------------------------------------------

    def startup(self):
        # No super().startup() -- the base class does not define one.
        self.logger.info(f"{self.pluginDisplayName} {self.pluginVersion} starting")
        try:
            self._prefs_folder = os.path.join(indigo.server.getInstallFolderPath(), "Preferences", "Plugins",
                                              self.pluginId)
            self.engine = Engine(IndigoWorld(indigo))
            self.reporter = TraceReporter(self.logger, self.engine)
            self.store = SpecStore(os.path.join(self._prefs_folder, "automations"), self.engine,
                                   IndigoResolver(indigo), self._with_now, self.logger)
        except OSError as exc:
            return f"could not create the automations folder: {exc}"
        indigo.devices.subscribeToChanges()
        indigo.variables.subscribeToChanges()
        self._rescan()
        self.logger.info(f"watching {self.store.folder} for automation files")

    def shutdown(self):
        # No super().shutdown() -- the base class does not define one. Nothing to persist.
        self.logger.info(f"{self.pluginDisplayName} shutting down")

    # -- the engine, always under one lock -----------------------------------

    def _with_now(self, fn):
        """Take the plugin lock, read the clock, call `fn(now)`, then report new traces."""
        with self._lock:
            now = self._clock()
            result = fn(now)
            self.reporter.report(self.store.loaded(), now)
            return result

    def _rescan(self):
        self.store.rescan()
        self._watched = self.engine.watched()

    # -- Indigo callbacks: cheap, and they never raise into Indigo -------------

    def deviceUpdated(self, origDev, newDev):
        try:
            super().deviceUpdated(origDev, newDev)
        except Exception:
            self.logger.exception("deviceUpdated: base implementation failed")
        try:
            watched = self._watched
            if watched is None:
                return
            for dev_id, state in watched.device_states:
                if dev_id != newDev.id or state not in newDev.states:
                    continue
                value = newDev.states[state]
                if state in origDev.states and origDev.states[state] == value:
                    continue
                self._with_now(lambda now: self.engine.on_device_state(dev_id, state, value, now))
        except Exception:
            self.logger.exception("deviceUpdated: could not pass the change to the engine")

    def variableUpdated(self, origVar, newVar):
        try:
            super().variableUpdated(origVar, newVar)
        except Exception:
            self.logger.exception("variableUpdated: base implementation failed")
        try:
            watched = self._watched
            if watched is None or newVar.id not in watched.variables or origVar.value == newVar.value:
                return
            self._with_now(lambda now: self.engine.on_variable(newVar.id, newVar.value, now))
        except Exception:
            self.logger.exception("variableUpdated: could not pass the change to the engine")

    # -- the loop --------------------------------------------------------------

    def runConcurrentThread(self):
        try:
            while True:
                self._cycle()
                self.sleep(1)
        except self.StopThread:
            pass

    def _cycle(self):
        """One pass of the loop. Each part is guarded: one failure must not stop the others or the loop."""
        try:
            self._with_now(self.engine.tick)
        except Exception:
            self.logger.exception("tick failed")
        now = self._clock()
        if self._next_scan is None or now >= self._next_scan:
            self._next_scan = now + SCAN_EVERY
            try:
                self._rescan()
            except Exception:
                self.logger.exception("rescanning the automations folder failed")
        if self._next_status is None or now >= self._next_status:
            self._next_status = now + STATUS_EVERY
            try:
                self._write_status()
            except Exception:
                self.logger.exception("writing status.json failed")

    # -- status file -------------------------------------------------------------

    def _status(self) -> dict:
        with self._lock:
            automations = {}
            for auto_id, info in sorted(self.store.loaded().items()):
                automations[auto_id] = {
                    "file": info["file"], "enabled": info["enabled"], "summary": self.engine.summary(auto_id),
                    "traces": [t.to_dict() for t in self.engine.traces(auto_id)],
                }
            return {"automations": automations, "failed_files": self.store.failed_files()}

    def _write_status(self):
        text = json.dumps(self._status(), indent=1, sort_keys=True, allow_nan=False)
        if text == self._status_text:
            return
        path = os.path.join(self._prefs_folder, "status.json")
        temp = path + ".tmp"
        with open(temp, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temp, path)
        self._status_text = text
