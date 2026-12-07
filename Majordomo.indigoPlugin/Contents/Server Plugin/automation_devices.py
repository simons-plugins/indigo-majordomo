"""Each automation as an Indigo device: the on/off switch a person can reach from any client (ADR-0004).

Adapter code: `indigo` is passed in, never imported. Everything here runs on the plugin's loop thread only (like the
engine and the store); Indigo callbacks put events on the loop's queue and the loop calls these methods.

The device is a relay (on/off) that the plugin creates, one per automation, in a device folder. It is linked to the
spec by the automation id in the device's plugin props (the name is not the link). On means the rule may run. The
spec's own `enabled: false` is separate: such a rule never runs, whatever the device says, and the device shows it.

The durable record that tells "first run of this version", "a new spec" and "a spec whose device the user deleted"
apart is the ledger (`automation-devices.json`, atomic writes): `upgradeComplete`, and per rule the device id it was
given, how it started (`upgrade` or `new`) and whether on or off. A rule's entry is written BEFORE its device is
created, so a crash half-way leaves the rule known and the creation is simply retried.
"""

import hashlib
import json
import os
from typing import Callable, Optional

from describe import summarise

DEVICE_TYPE = "automation"
FOLDER_NAME = "Majordomo"
LEDGER_FILE = "automation-devices.json"
RETRY_EVERY = 5.0  # seconds between attempts to create a device that could not be created
RUN_STATE_EVERY = 10.0  # seconds: run-related states are written at most this often per rule
RUN_OUTCOMES = ("ran", "failed", "abandoned", "tripped", "engine_error")  # a firing that started a run

ON, OFF, WAITING, PROBLEM, NONE = "on", "off", "waiting", "problem", "none"
STATUS_TEXT = {ON: "on", OFF: "off", WAITING: "waiting to be switched on", PROBLEM: "problem"}
NO_STEP_CONTROL = ("log", "notify", "delay")


class Settings:
    """The three choices of the plugin's config dialog, with their defaults for a missing or odd value."""

    def __init__(self, prefs):
        def pick(key, allowed, default):
            value = str(prefs.get(key, default)) if prefs is not None else default
            return value if value in allowed else default

        self.start = pick("startMode", ("on", "off", "auto"), "auto")
        self.change = pick("changeMode", ("keep", "off", "auto"), "auto")
        self.variables_control = pick("variablesControl", ("yes", "no"), "yes") == "yes"


def controls_devices(spec: dict, variables_count: bool) -> bool:
    """True when the rule has any step other than log, notify or delay. A variable write counts per the setting."""
    for step in spec["then"]:
        if "variable" in step and "set" in step:
            if variables_count:
                return True
        elif not any(key in step for key in NO_STEP_CONTROL):
            return True
    return False


def spec_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


class Ledger:
    """The durable record (see the module docstring). Loaded once; every change is written at once, atomically."""

    def __init__(self, path: str):
        self.path = path
        self.upgrade_complete = False
        self.rules: dict = {}  # automation id -> {"deviceId": int or None, "origin": "upgrade"|"new", "start": "on"|"off"}
        self.existed = False
        self.error: Optional[str] = None  # why the file could not be read or written, for the problem report

    def load(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as handle:
                data = json.load(handle)
            self.upgrade_complete = bool(data["upgradeComplete"])
            self.rules = {str(k): dict(v) for k, v in data["rules"].items()}
            self.existed = True
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            self.error = f"could not read {self.path}: {type(exc).__name__}: {exc}"
            self.existed = os.path.exists(self.path)

    def save(self) -> None:
        text = json.dumps({"upgradeComplete": self.upgrade_complete, "rules": self.rules}, indent=1, sort_keys=True)
        temp = self.path + ".tmp"
        try:
            with open(temp, "w", encoding="utf-8") as handle:
                handle.write(text)
            os.replace(temp, self.path)
            self.error = None
        except OSError as exc:
            self.error = f"could not write {self.path}: {type(exc).__name__}: {exc}"


class Rule:
    """What the manager knows about one automation's device."""

    def __init__(self, auto_id: str):
        self.auto_id = auto_id
        self.dev_id: Optional[int] = None
        self.switched = False  # the rule may run (the device is on)
        self.waiting = False  # off because the plugin switched it off (or created it off) and nobody switched it on
        self.problem = ""  # why the device or the spec is wrong, empty when fine
        self.hash = ""
        self.summary = ""
        self.name = ""
        self.spec_enabled = True
        self.loaded = False  # the spec is loaded in the engine
        self.written: dict = {}  # what was last written to the device, so unchanged values are not written again
        self.run_written_at: Optional[float] = None


class DeviceManager:
    def __init__(self, indigo, logger, problems, ledger_path: str, get_settings: Callable, mono: Callable):
        self._ind = indigo
        self._log = logger
        self._problems = problems
        self._settings = get_settings
        self._mono = mono
        self.ledger = Ledger(ledger_path)
        self.rules: dict = {}
        self._by_device: dict = {}
        self._engine = None
        self._refresh = lambda: None
        self._folder_id: Optional[int] = None
        self._removing: set = set()  # device ids this manager is deleting itself
        self._next_retry = 0.0
        self.dirty = True
        self.started = False

    def bind(self, engine, refresh_watched: Callable) -> None:
        self._engine, self._refresh = engine, refresh_watched

    # -- start ---------------------------------------------------------------------------------------------

    def discover(self, now) -> None:
        """Find the devices that already exist, read the ledger, and rebuild what a lost ledger forgot."""
        self.ledger.load()
        if self.ledger.error:
            self._problems.failed("devices ledger", self.ledger.error, now)
        found = 0
        for dev in self._own_devices():
            auto_id = dev.pluginProps.get("automationId", "")
            if not auto_id:
                continue
            found += 1
            if auto_id in self.rules and self.rules[auto_id].dev_id != dev.id:
                self._problems.failed(f"device:duplicate:{auto_id}", f"two devices ({self.rules[auto_id].dev_id} and "
                                      f"{dev.id}) belong to automation {auto_id!r}; only the first is used", now)
                continue
            rule = self.rules.setdefault(auto_id, Rule(auto_id))
            rule.dev_id, rule.name = dev.id, dev.name
            rule.switched = bool(dev.onState)
            rule.waiting = dev.states.get("status") == WAITING
            entry = self.ledger.rules.get(auto_id)
            if not dev.states.get("status") and entry is not None:
                # Made but never written (the plugin stopped before its first state write): it starts as decided.
                rule.switched, rule.waiting = entry.get("start") == "on", entry.get("start") == "off"
            rule.hash = dev.pluginProps.get("specHash", "")
            rule.written = {"onOffState": (rule.switched, None), "status": dev.states.get("status"),
                            "summary": dev.states.get("summary"), "specEnabled": dev.states.get("specEnabled"),
                            "runs": (dev.states.get("lastFired"), dev.states.get("lastResult"),
                                     dev.states.get("runCount"))}
            self._by_device[dev.id] = auto_id
            if auto_id not in self.ledger.rules:
                self.ledger.rules[auto_id] = {"deviceId": dev.id, "origin": "new", "start": "on"}
        if found and (self.ledger.error or not self.ledger.existed):
            # Devices exist, so this version has run here before: a lost or unreadable ledger must not make the next
            # new rule look like an upgrade (those start on).
            self.ledger.upgrade_complete = True
        self.ledger.save()
        self.started = True

    def _own_devices(self) -> list:
        try:
            return [d for d in self._ind.devices.iter("self") if d.deviceTypeId == DEVICE_TYPE]
        except Exception as exc:
            self._log.warning(f"could not list the plugin's devices: {type(exc).__name__}: {exc}")
            return []

    # -- deciding a rule's switch when its spec loads (before the engine sees it) ---------------------------

    def switch_wanted(self, auto_id: str) -> bool:
        rule = self.rules.get(auto_id)
        return True if rule is None else rule.switched

    def decide(self, spec: dict, text: str, now) -> None:
        """Called by the store just before the engine loads a spec: set the rule's switch, creating its device when
        it has none. Never raises on a failed device: that is a problem reported, and the rule then does not run
        (except during the upgrade, where it keeps running)."""
        auto_id = spec["id"]
        settings = self._settings()
        rule = self.rules.setdefault(auto_id, Rule(auto_id))
        rule.name, rule.spec_enabled, rule.loaded = spec["name"], spec.get("enabled", True), True
        rule.summary, new_hash = summarise(spec), spec_hash(text)
        controls = controls_devices(spec, settings.variables_control)
        entry = self.ledger.rules.get(auto_id)
        if rule.problem and rule.dev_id is not None:  # the spec is back: it is a rule the plugin has to start again
            self._clear_problem(rule, now)
        if rule.dev_id is not None and self._device_exists(rule.dev_id):
            if rule.hash != new_hash:
                self._changed(rule, spec, controls, settings)
            rule.hash = new_hash
        elif entry is not None and entry.get("deviceId") is not None and rule.dev_id is None:
            self._deleted_at_load(rule, now)
        else:
            if entry is None:
                entry = self._new_entry(auto_id, controls, settings)
            rule.switched = entry["start"] == "on"
            rule.waiting = entry["start"] == "off"
            rule.hash = new_hash
            self._create(rule, entry, now)
            if entry["start"] == "off":
                self._log.info(f"automation {spec['name']!r} ({auto_id}) starts switched off" + (
                    ": it controls devices (setting: new automations start)" if settings.start == "auto" else
                    " (setting: new automations start)") + "; switch its device on to let it run")
        self.dirty = True

    def _new_entry(self, auto_id: str, controls: bool, settings: Settings) -> dict:
        if not self.ledger.upgrade_complete:
            entry = {"deviceId": None, "origin": "upgrade", "start": "on"}  # nothing a user relies on stops
        else:
            off = settings.start == "off" or (settings.start == "auto" and controls)
            entry = {"deviceId": None, "origin": "new", "start": "off" if off else "on"}
        self.ledger.rules[auto_id] = entry
        self.ledger.save()
        return entry

    def _changed(self, rule: Rule, spec: dict, controls: bool, settings: Settings) -> None:
        """A different text of a rule that has a device: apply the setting for changed automations."""
        off = settings.change == "off" or (settings.change == "auto" and controls)
        if off and rule.switched:
            rule.switched, rule.waiting = False, True
            self._log.info(f"automation {rule.name!r} ({rule.auto_id}) was changed and is switched off: " + (
                "it now controls devices" if settings.change == "auto" else "setting: when an automation is changed")
                + "; switch its device on to let it run")

    def _deleted_at_load(self, rule: Rule, now) -> None:
        rule.switched, rule.waiting = False, False
        self._report_missing(rule, now)

    def _report_missing(self, rule: Rule, now) -> None:
        rule.problem = ("its Indigo device was deleted, so the rule does not run; the spec file is untouched. Use the "
                        "plugin's menu item to recreate missing devices")
        self._problems.failed(f"device:{rule.auto_id}", f"automation {rule.name!r} ({rule.auto_id}): {rule.problem}",
                              now)

    def _clear_problem(self, rule: Rule, now) -> None:
        rule.problem = ""
        for key in (f"device:{rule.auto_id}", f"device:create:{rule.auto_id}", f"device:gone:{rule.auto_id}"):
            self._problems.resolved(key, now)

    # -- creating a device ---------------------------------------------------------------------------------------

    def _create(self, rule: Rule, entry: dict, now, force_off: bool = False) -> bool:
        """Create the rule's device. A failure is a reported problem; the rule then does not run unless it started
        as an upgrade (a rule that was already running must not stop because a device could not be made)."""
        try:
            name = self._free_name(rule.name, rule.auto_id)
            kwargs = dict(protocol=self._ind.kProtocol.Plugin, name=name, description=rule.summary,
                          deviceTypeId=DEVICE_TYPE, props={"automationId": rule.auto_id, "specHash": rule.hash})
            folder = self._folder()
            if folder is not None:
                kwargs["folder"] = folder
            dev = self._ind.device.create(**kwargs)
        except Exception as exc:
            message = (f"automation {rule.name!r} ({rule.auto_id}): its device could not be created "
                       f"({type(exc).__name__}: {exc}); " + (
                           "it keeps running (it was already present), and creation is tried again"
                           if entry["origin"] == "upgrade" and not force_off else
                           "the rule does not run until it has a device; creation is tried again"))
            self._problems.failed(f"device:create:{rule.auto_id}", message, now, exc)
            rule.problem = "its device could not be created"
            if entry["origin"] != "upgrade" or force_off:
                rule.switched = False
            return False
        rule.dev_id = dev.id
        self._by_device[dev.id] = rule.auto_id
        entry["deviceId"] = dev.id
        self.ledger.save()
        if force_off:
            rule.switched, rule.waiting = False, True
        else:  # a retry after a failure starts the rule as it was decided it should
            rule.switched, rule.waiting = entry["start"] == "on", entry["start"] == "off"
        self._clear_problem(rule, now)
        return True

    def _free_name(self, wanted: str, auto_id: str) -> str:
        names = set()
        try:
            names = {d.name for d in self._ind.devices}
        except Exception as exc:  # the clash check is a courtesy: a real clash fails the create and is reported
            self._log.debug(f"could not list device names: {exc}")
        return wanted if wanted not in names else f"{wanted} ({auto_id})"

    def _folder(self) -> Optional[int]:
        """The id of the device folder, made when missing. None (and a warning) when it cannot be: the device is then
        made outside any folder."""
        ind = self._ind
        try:
            if self._folder_id is None or self._folder_id not in ind.devices.folders:
                if FOLDER_NAME in ind.devices.folders:
                    self._folder_id = ind.devices.folders[FOLDER_NAME].id
                else:
                    self._folder_id = ind.devices.folder.create(FOLDER_NAME).id
            return self._folder_id
        except Exception as exc:
            self._log.warning(f"could not make the device folder {FOLDER_NAME!r} ({type(exc).__name__}: {exc}); "
                              "devices are created outside it")
            return None

    def _device_exists(self, dev_id: int) -> bool:
        try:
            self._ind.devices[dev_id]
            return True
        except KeyError:
            return False

    # -- events from the loop's queue ------------------------------------------------------------------------------

    def on_switch(self, dev_id: int, desired: bool, now) -> None:
        """A person (or another plugin) switched a rule's device on or off."""
        auto_id = self._by_device.get(dev_id)
        rule = self.rules.get(auto_id) if auto_id else None
        if rule is None:
            self._log.warning(f"device {dev_id} was switched but the plugin does not know which automation it is for")
            return
        if not rule.loaded:
            self._log.warning(f"automation {rule.name!r} ({rule.auto_id}) cannot be switched {'on' if desired else 'off'}: "
                              "its spec is not loaded (the file is gone or no longer loads)")
            self.dirty = True
            return
        if desired == rule.switched:
            return
        rule.switched = desired
        rule.waiting = False
        if rule.problem:
            self._clear_problem(rule, now)
        self._engine_switch(rule, desired, now)
        what = "on" if desired else "off"
        self._log.info(f"automation {rule.name!r} ({rule.auto_id}) switched {what}")
        if desired and not rule.spec_enabled:
            self._log.warning(f"automation {rule.name!r} ({rule.auto_id}) is switched on but its spec says "
                              "enabled: false, so it will not run")
        self.dirty = True

    def _engine_switch(self, rule: Rule, on: bool, now) -> None:
        try:
            self._engine.set_switch(rule.auto_id, on, now)
        except KeyError:
            pass  # not loaded in the engine: nothing to switch
        self._refresh()

    def on_deleted(self, dev_id: int, now) -> None:
        """A rule's device was deleted (not by this plugin). The rule stops; the spec file is untouched."""
        if dev_id in self._removing:
            self._removing.discard(dev_id)
            return
        auto_id = self._by_device.pop(dev_id, None)
        rule = self.rules.get(auto_id) if auto_id else None
        if rule is None:
            return
        rule.dev_id, rule.switched, rule.waiting, rule.written = None, False, False, {}
        self._engine_switch(rule, False, now)
        self._report_missing(rule, now)
        self.dirty = True

    def on_started(self, dev_id: int) -> None:
        """Indigo started the device: refresh its state list (new states in Devices.xml reach existing devices)."""
        try:
            self._ind.devices[dev_id].stateListOrDisplayStateIdChanged()
        except Exception as exc:
            self._log.warning(f"could not refresh the state list of device {dev_id}: {type(exc).__name__}: {exc}")

    def recreate_missing(self, now) -> None:
        """Menu: make the devices that are missing (deleted, or never made), switched off and waiting."""
        made = 0
        for rule in list(self.rules.values()):
            if rule.dev_id is not None or not rule.loaded:
                continue
            entry = self.ledger.rules.setdefault(rule.auto_id, {"deviceId": None, "origin": "new", "start": "off"})
            if self._create(rule, entry, now, force_off=True):
                self._engine_switch(rule, False, now)
                made += 1
                self._log.info(f"recreated the device of automation {rule.name!r} ({rule.auto_id}), switched off")
        self._log.info(f"recreate missing devices: {made} made" if made else
                       "recreate missing devices: none were missing")
        self.dirty = True

    def remove_gone(self, now) -> None:
        """Menu: delete the devices of rules whose spec is gone (and forget them)."""
        removed = 0
        for rule in list(self.rules.values()):
            if rule.loaded:
                continue
            if rule.dev_id is not None:
                self._removing.add(rule.dev_id)
                try:
                    self._ind.device.delete(rule.dev_id)
                except Exception as exc:
                    self._removing.discard(rule.dev_id)
                    self._log.error(f"could not delete the device of {rule.name!r} ({rule.auto_id}): "
                                    f"{type(exc).__name__}: {exc}")
                    continue
                self._by_device.pop(rule.dev_id, None)
            self._clear_problem(rule, now)
            self.rules.pop(rule.auto_id, None)
            self.ledger.rules.pop(rule.auto_id, None)
            removed += 1
        self.ledger.save()
        self._log.info(f"removed {removed} device{'s' if removed != 1 else ''} of automations whose spec is gone"
                       if removed else "no device belongs to an automation whose spec is gone")
        self.dirty = True

    # -- keeping the devices in step -------------------------------------------------------------------------------

    def spec_removed(self, auto_id: str, now) -> None:
        """The store unloaded this rule (its file is gone, or no longer loads). Its device stays, marked problem."""
        rule = self.rules.get(auto_id)
        if rule is None:
            return
        rule.loaded = False
        rule.switched, rule.waiting = False, rule.dev_id is not None
        rule.problem = "its spec file is gone or no longer loads, so the rule does not run"
        self._problems.failed(f"device:gone:{auto_id}", f"automation {rule.name!r} ({auto_id}): {rule.problem}", now)
        self.dirty = True

    def reconcile(self, now, engine, first_scan_complete: bool) -> None:
        """Write what changed to the devices; finish the upgrade; retry what failed. Unchanged values are not written."""
        mono = self._mono()
        retry = mono >= self._next_retry
        if retry:
            self._next_retry = mono + RETRY_EVERY
        if first_scan_complete and not self.ledger.upgrade_complete:
            self.ledger.upgrade_complete = True  # every rule present now has its upgrade entry; later ones are new
            self.ledger.save()
        for rule in list(self.rules.values()):
            entry = self.ledger.rules.get(rule.auto_id)
            if retry and rule.loaded and rule.dev_id is None and entry and entry.get("deviceId") is None:
                if self._create(rule, entry, now):  # creation failed earlier: try again every few seconds
                    self._engine_switch(rule, rule.switched, now)
            if rule.dev_id is not None and not self._device_exists(rule.dev_id):
                self.on_deleted(rule.dev_id, now)  # deleted without a callback reaching us
            if rule.dev_id is None:
                continue
            self._write(rule, engine, mono, now)
        if self.ledger.error:
            self._problems.failed("devices ledger", self.ledger.error, now)
        else:
            self._problems.resolved("devices ledger", now)
        self.dirty = False

    def status_of(self, rule: Rule) -> str:
        if rule.dev_id is None:
            return NONE
        if rule.problem:
            return PROBLEM
        return ON if rule.switched else (WAITING if rule.waiting else OFF)

    def _write(self, rule: Rule, engine, mono: float, now) -> None:
        try:
            dev = self._ind.devices[rule.dev_id]
        except KeyError:
            return
        status = self.status_of(rule)
        shown = STATUS_TEXT[status] + (" (disabled in its spec)" if status == ON and not rule.spec_enabled else "")
        want = {"onOffState": (status == ON, shown), "status": status, "summary": rule.summary,
                "specEnabled": bool(rule.spec_enabled)}
        states = []
        for key, value in want.items():
            if rule.written.get(key) != value:
                item = {"key": key, "value": value[0] if key == "onOffState" else value}
                if key == "onOffState":
                    item["uiValue"] = value[1]
                states.append(item)
        runs = self._runs(rule, engine)
        if runs is not None and rule.written.get("runs") != runs and (
                rule.run_written_at is None or mono - rule.run_written_at >= RUN_STATE_EVERY):
            states += [{"key": "lastFired", "value": runs[0]}, {"key": "lastResult", "value": runs[1]},
                       {"key": "runCount", "value": runs[2]}]
            rule.written["runs"], rule.run_written_at = runs, mono
        try:
            if states:
                dev.updateStatesOnServer(states)
                for item in states:
                    if item["key"] not in ("lastFired", "lastResult", "runCount"):
                        rule.written[item["key"]] = want[item["key"]]
            error = rule.problem or None
            if rule.written.get("error", "") != (error or ""):
                dev.setErrorStateOnServer(error)
                rule.written["error"] = error or ""
            if rule.hash and dev.pluginProps.get("specHash") != rule.hash:
                props = dict(dev.pluginProps)
                props["specHash"] = rule.hash
                dev.replacePluginPropsOnServer(props)
        except Exception as exc:  # one device that cannot be written must not stop the others
            self._problems.failed(f"device:write:{rule.auto_id}", f"could not update the device of automation "
                                  f"{rule.name!r} ({rule.auto_id}): {type(exc).__name__}: {exc}", now, exc)
        else:
            self._problems.ok(f"device:write:{rule.auto_id}", now)

    @staticmethod
    def _runs(rule: Rule, engine) -> Optional[tuple]:
        """(last fired, last result, run count) of a loaded rule; a firing that only found its conditions false is not a
        run, so it does not touch the device."""
        if not rule.loaded:
            return None
        try:
            summary = engine.summary(rule.auto_id)
            traces = [t for t in engine.traces(rule.auto_id) if t.outcome in RUN_OUTCOMES]
        except KeyError:
            return None
        last = traces[-1] if traces else None
        return (last.when.astimezone().isoformat(timespec="seconds") if last else "",
                last.outcome if last else "", int(summary["runs"]))

    # -- what the rest of the plugin reads ------------------------------------------------------------------------------

    def view(self) -> dict:
        """automation id -> {"switch", "deviceId", "summary"} for the agent snapshot and status.json."""
        return {a: {"switch": self.status_of(r), "deviceId": r.dev_id or 0, "summary": r.summary,
                    "problem": r.problem} for a, r in self.rules.items()}

    def mismatches(self) -> list:
        """Rules whose device is missing or whose spec is gone, as plain data for status.json."""
        return [{"automation": a, "name": r.name, "problem": r.problem, "device_id": r.dev_id}
                for a, r in sorted(self.rules.items()) if r.problem]
