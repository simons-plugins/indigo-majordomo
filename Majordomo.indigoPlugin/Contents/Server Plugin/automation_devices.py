"""Each automation as an Indigo device: the on/off switch a person can reach from any client (ADR-0004).

Adapter code: `indigo` is passed in, never imported. Everything here runs on the plugin's loop thread only (like the
engine and the store); Indigo callbacks put events on the loop's queues and the loop calls these methods.

THE MODEL (docs/running.md has the table). A rule has three independent facts and one derived answer:

* its SPEC is loaded, being checked (a lookup could not be made yet), failing (the file is there and does not load) or
  absent (no file). Only the store knows, and it is asked on every pass (`SpecStore.file_state`).
* its DEVICE is present, missing (looked up and not there), unknown (the lookup itself failed), or never made yet.
* its INTENT, `on`, is what the device's on/off says (and `waiting` says who set it). It is kept when a spec is only
  being checked, and cleared when a spec is failing or absent (the rule comes back waiting).
* the one answer, `engine_on`, is the switch told to the engine: intent AND spec loaded AND device present and enabled
  (or an upgrade rule whose device cannot be made yet, which keeps running). It is computed in one place
  (`_effective`) and every surface (device status, status.json, list, get, explain) is built from the same facts.

Deciding is pure (`decide` reads, never writes or creates). Creating a device, writing the ledger and marking a rule
loaded happen after the engine has accepted the spec (`accept`), so a refused spec leaves nothing behind. Anything that
cannot be worked out fails closed: the rule is switched off and a problem names the cause.

The ledger (`automation-devices.json`, atomic writes) is the durable record of identity: the files present the first
time this version started (the upgrade, whenever they load), and for each rule the id of the device it was given, how it
started, and whether that was on. An entry is written BEFORE its device is created, and a found device's id is written
into an entry that lacks it. A lost, unreadable or newer-version ledger is never silently overwritten: the file is kept
aside, devices that exist are taken as they are, and a rule that has no device and no entry is NOT given one (it might
have been deleted on purpose): it loads off, reported, and the menu item makes its device.
"""

import hashlib
import json
import os
import shutil
from typing import Callable, Optional

from describe import summarise

DEVICE_TYPE = "automation"
FOLDER_NAME = "Majordomo"
LEDGER_FILE = "automation-devices.json"
LEDGER_VERSION = 1
LOST_DEVICE = -1  # a ledger entry for a rule whose device the plugin cannot tell was ever made
RETRY_EVERY = 5.0  # seconds between checks of devices and attempts to create one that could not be made
PROBE_GRACE = 30.0  # seconds a running rule keeps its last known answer through failed lookups of its own device
RUN_STATE_EVERY = 10.0  # seconds: run-related states are written at most this often per rule
DEFAULT_PREFIX = "Rule: "  # put before the name of every automation device, so it is not mistaken for a real one
RUN_OUTCOMES = ("ran", "failed", "abandoned", "tripped", "engine_error")  # a firing that started a run

ON, OFF, WAITING, PROBLEM, NONE, ON_NO_DEVICE = "on", "off", "waiting", "problem", "none", "on_no_device"
# The display text of the relay (the uiValue of onOffState): one short word, because a phone tile cuts it at about 18
# characters. The `status` state keeps its longer labels (Devices.xml).
STATUS_TEXT = {ON: "on", OFF: "off", WAITING: "waiting", PROBLEM: "problem"}
NO_STEP_CONTROL = ("log", "notify", "delay")

# the spec of a rule, as the store sees it
S_UNKNOWN, S_LOADED, S_CHECKING, S_FAILING, S_ABSENT = "unknown", "loaded", "checking", "failing", "absent"
# its device
D_PRESENT, D_MISSING, D_UNKNOWN, D_NEVER = "present", "missing", "unknown", "never"


class Settings:
    """The choices of the plugin's config dialog, with their defaults for a missing or odd value."""

    def __init__(self, prefs):
        def pick(key, allowed, default):
            value = str(prefs.get(key, default)) if prefs is not None else default
            return value if value in allowed else default

        self.start = pick("startMode", ("on", "off", "auto"), "auto")
        self.change = pick("changeMode", ("keep", "off", "auto"), "auto")
        self.variables_control = pick("variablesControl", ("yes", "no"), "yes") == "yes"
        # The name prefix is free text: blank means none, and a missing pref (an install from before it existed) means
        # the default. It is not stripped: the space after "Rule:" is part of it.
        raw = prefs.get("namePrefix", DEFAULT_PREFIX) if prefs is not None else DEFAULT_PREFIX
        self.prefix = raw if isinstance(raw, str) else DEFAULT_PREFIX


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
        self.upgrade_names: list = []  # the spec files present the first time this version started (ids)
        self.rules: dict = {}  # id -> {"deviceId": int or None, "origin": "upgrade"|"new"|"lost", "start": "on"|"off"}
        self.status = "missing"  # missing (no file), ok, or bad (unreadable, corrupt, wrong shape, or newer)
        self.error: Optional[str] = None  # why the file could not be read
        self.write_error: Optional[str] = None  # why the last write failed (cleared by the next one that works)
        self.dirty = False  # the last write failed, so the file is behind memory: it is written again on a later pass
        self.degraded = False  # the ledger could not be trusted: a rule with no device and no entry is not given one
        self.aside: Optional[str] = None

    def load(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as handle:
                data = json.load(handle)
            if not isinstance(data, dict) or not isinstance(data.get("version"), int) or \
                    not isinstance(data.get("rules"), dict) or not isinstance(data.get("upgradeNames"), list):
                raise ValueError("not a ledger this plugin wrote")
            if data["version"] > LEDGER_VERSION:
                raise ValueError(f"written by a newer version of the plugin (ledger version {data['version']})")
            rules = {}
            for key, value in data["rules"].items():
                if not isinstance(value, dict) or not isinstance(value.get("deviceId"), (int, type(None))) or \
                        value.get("start") not in ("on", "off") or any(
                            k in value and not isinstance(value[k], bool) for k in ("on", "waiting")) or \
                        not isinstance(value.get("prefix", ""), str) or not self._valid_renaming(value):
                    raise ValueError(f"the entry for {key!r} is not valid")
                rules[str(key)] = dict(value)
            self.upgrade_names = [str(n) for n in data["upgradeNames"]]
            self.rules = rules
            self.status = "ok"
        except FileNotFoundError:
            self.status = "missing"
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            self.status = "bad"
            self.error = f"the ledger {self.path} could not be used ({type(exc).__name__}: {exc})"

    @staticmethod
    def _valid_renaming(entry: dict) -> bool:
        """The optional pending rename: a dict of two strings, `to` (the name) and `prefix` (the prefix it applies)."""
        pending = entry.get("renaming")
        return pending is None and "renaming" not in entry or (
            isinstance(pending, dict) and isinstance(pending.get("to"), str) and isinstance(pending.get("prefix"), str))

    def keep_aside(self) -> Optional[str]:
        """Copy the bad file next to itself (never over an earlier copy). Returns the new name, or None."""
        try:
            name, n = self.path + ".bad", 0
            while os.path.exists(name):
                n += 1
                name = f"{self.path}.bad.{n}"
            shutil.copyfile(self.path, name)
            self.aside = name
            return name
        except OSError as exc:
            self.error = f"{self.error}; it could not be kept aside either ({exc})"
            return None

    def save(self) -> bool:
        """Write the file; True when it reached the disk. A failure is kept in `write_error` and `dirty`."""
        text = json.dumps({"version": LEDGER_VERSION, "upgradeNames": sorted(self.upgrade_names), "rules": self.rules},
                          indent=1, sort_keys=True)
        temp = self.path + ".tmp"
        try:
            with open(temp, "w", encoding="utf-8") as handle:
                handle.write(text)
            os.replace(temp, self.path)
            self.write_error, self.dirty = None, False
            return True
        except OSError as exc:
            self.write_error, self.dirty = f"could not write {self.path}: {type(exc).__name__}: {exc}", True
            return False


class Rule:
    """What the manager knows about one automation and its device."""

    def __init__(self, auto_id: str):
        self.auto_id = auto_id
        self.name = ""
        self.summary = ""
        self.hash = ""
        self.dev_id: Optional[int] = None
        self.dev_enabled = True
        self.device = D_NEVER
        self.spec = S_UNKNOWN
        self.on = False  # intent: what the device's on/off says
        self.waiting = False  # off because the plugin switched it off (or created it off) and nobody switched it on
        self.engine_on = False  # the switch last told to the engine (the engine's own report is what is read)
        self.unknown_since: Optional[float] = None  # when the lookups of its device began to fail
        self.create_error = ""
        self.decision_error = ""
        self.undecided = False  # loaded while the device listing failed, so not decided yet
        self.lost = False  # the ledger could not say whether this rule ever had a device
        self.active: dict = {}  # problem key -> message currently reported
        self.written: dict = {}  # what was last written to the device, so unchanged values are not written again
        self.run_written_at: Optional[float] = None
        self.base_count = 0  # the device's run count from before this session
        self.base_last = ("", "")




class DeviceManager:
    def __init__(self, indigo, logger, problems, ledger_path: str, folder: str, get_settings: Callable,
                 mono: Callable):
        self._ind = indigo
        self._log = logger
        self._problems = problems
        self._settings = get_settings
        self._mono = mono
        self._folder_path = folder
        self.ledger = Ledger(ledger_path)
        self.rules: dict = {}
        self._by_device: dict = {}
        self._pending: dict = {}  # decisions made before a load, applied when the engine accepts it
        self._engine = None
        self._store = None
        self._refresh = lambda: None
        self._folder_id: Optional[int] = None
        self._removing: set = set()  # device ids this manager is deleting itself
        self._marked: dict = {}  # duplicate device id -> the message set as its error state
        self._next_retry = 0.0
        self.discovery_ok = False
        self.judged = False  # the ledger has been judged (first run, lost, bad) once the listings worked
        self._seen_devices: list = []
        self.dirty = True

    @property
    def ready(self) -> bool:
        """The devices are known and the ledger has been judged: only then is a rule's switch decided."""
        return self.discovery_ok and self.judged

    def bind(self, engine, refresh_watched: Callable, store) -> None:
        self._engine, self._refresh, self._store = engine, refresh_watched, store

    # -- start ---------------------------------------------------------------------------------------------

    def discover(self, now) -> None:
        """Read the ledger and list the devices that exist. A failed listing is retried, never read as no devices."""
        self.ledger.load()
        if self.ledger.status == "bad":
            kept = self.ledger.keep_aside()
            self._problems.failed("devices ledger bad", f"{self.ledger.error}; " + (
                f"it was kept as {kept}; " if kept else "") + "devices that exist are used as they are, and a "
                "rule without a device is not given one by itself: use the menu item to make it", now)
        self._list_and_ingest(now)

    def _own_devices(self, now) -> Optional[list]:
        try:
            return [d for d in self._ind.devices.iter("self") if d.deviceTypeId == DEVICE_TYPE]
        except Exception as exc:
            self._problems.failed("devices list", f"could not list the plugin's devices ({type(exc).__name__}: "
                                  f"{exc}); every rule stays switched off until it can, and it is tried again", now)
            return None

    def _list_and_ingest(self, now) -> None:
        devices = self._own_devices(now)
        if devices is None:
            self.discovery_ok = False
            return
        self._problems.resolved("devices list", now)
        self.discovery_ok = True
        self._seen_devices = devices
        self._ingest(devices, now)
        self._judge_and_start(now)

    def _judge_and_start(self, now) -> None:
        """Judge the ledger (once it can be) and then decide the rules that loaded before everything was known."""
        if not self.judged and self.discovery_ok:
            self._judge_ledger(self._seen_devices, now)
        if not self.ready:
            return
        for rule in [r for r in self.rules.values() if r.undecided]:
            self._redecide(rule, now)  # loaded while the listings failed: decided now that the devices are known
        for rule in self.rules.values():
            self._sync_engine(rule, now)
        self.dirty = True

    def _redecide(self, rule: Rule, now) -> None:
        text = self._store.loaded_texts().get(rule.auto_id) if self._store else None
        if text is None:
            return
        spec = json.loads(text)
        rule.undecided = False
        self.decide(spec, text, now)
        self.accept(spec, text, now)

    def _judge_ledger(self, devices: list, now) -> None:
        """Once the listings worked: is this the first run, a lost or bad ledger, or an ordinary start? A folder that
        cannot be listed is not an empty folder: nothing is recorded, and it is tried again."""
        if self.ledger.status == "ok":
            self.judged = True
            return
        files = self._present_files()
        if files is None:
            self._problems.failed("devices folder", f"could not list the automations folder {self._folder_path}; "
                                  "every rule stays switched off until it can, and it is tried again", now)
            return
        self._problems.resolved("devices folder", now)
        if self.ledger.status == "missing" and not devices:
            self.ledger.upgrade_names = files  # the upgrade: these are rules the user already relies on
        else:
            self.ledger.degraded = True
            if self.ledger.status == "missing":
                self._log.warning("the devices ledger is missing although devices exist: devices are used as they "
                                  "are, and a rule without a device is not given one by itself (use the menu item)")
            have = {d.pluginProps.get("automationId", "") for d in devices}
            for name in files:  # a rule that might have had a device deleted on purpose: never given one by itself
                if name not in have and name not in self.ledger.rules:
                    self.ledger.rules[name] = {"deviceId": LOST_DEVICE, "origin": "lost", "start": "off",
                                               "on": False, "waiting": True}
        self.ledger.save()
        self.judged = True

    def _present_files(self) -> Optional[list]:
        try:
            return sorted(n[:-5] for n in os.listdir(self._folder_path)
                          if n.endswith(".json") and not n.startswith(".") and os.path.isfile(
                              os.path.join(self._folder_path, n)))
        except OSError:
            return None

    def _ingest(self, devices: list, now) -> None:
        by_rule: dict = {}
        for dev in sorted(devices, key=lambda d: d.id):
            auto_id = dev.pluginProps.get("automationId", "")
            if auto_id:
                by_rule.setdefault(auto_id, []).append(dev)
        for auto_id, found in by_rule.items():
            entry = self.ledger.rules.get(auto_id)
            pinned = entry.get("deviceId") if entry else None
            # The ledger's id wins. A device with another id is never adopted when the ledger names one (even if
            # that one is gone): a stray copy must not bring a rule back that a person stopped.
            winner = found[0] if pinned is None else next((d for d in found if d.id == pinned), None)
            self._mark_duplicates(auto_id, winner, [d for d in found if d is not winner], pinned, now)
            if winner is None:
                continue
            rule = self.rules.setdefault(auto_id, Rule(auto_id))
            if rule.dev_id == winner.id:
                continue  # already known: what the plugin decided since is newer than what the device still says
            self._adopt(rule, winner, entry)
        for auto_id in [a for a in set(self.rules) | set(self._dup_ids()) if a not in by_rule]:
            self._clear_duplicates(auto_id, now)

    def _dup_ids(self) -> list:
        return [k.rsplit(":", 1)[-1] for k in self._problems_keys()]

    def _problems_keys(self) -> list:
        return [r["key"] for r in self._problems.current() if r["key"].startswith("device:duplicate:")]

    def _adopt(self, rule: Rule, dev, entry: Optional[dict]) -> None:
        rule.dev_id, rule.name, rule.device = dev.id, dev.name, D_PRESENT
        applied = entry.get("prefix") if entry else None
        if applied and rule.name.startswith(applied):
            rule.name = rule.name[len(applied):]  # logs name the rule, not its prefixed device (the spec's name replaces it)
        rule.dev_enabled = bool(getattr(dev, "enabled", True))
        rule.on = bool(dev.onState)
        rule.waiting = dev.states.get("status") == WAITING
        rule.hash = dev.pluginProps.get("specHash", "")
        shown = dev.states.get("status")
        if entry is not None and "on" in entry:
            rule.on, rule.waiting = entry["on"], bool(entry.get("waiting"))  # the ledger knows what was meant ...
            if shown in (ON, OFF, WAITING) and (shown == ON) != entry["on"]:
                # ... except that a device which plainly shows on or off is believed when the two disagree, and when
                # they disagree the answer is off (a ledger write may have failed, or an old ledger been restored)
                rule.on = False
                rule.waiting = shown == WAITING if shown in (OFF, WAITING) else bool(entry.get("waiting"))
                self._log.warning(f"automation {rule.auto_id!r}: the ledger and its device disagree (ledger: "
                                  f"{'on' if entry['on'] else 'off'}, device: {shown}); taking it as off")
                entry["on"], entry["waiting"] = False, rule.waiting
                self.ledger.save()
        elif not dev.states.get("status") and entry is not None:
            # Made but never written (the plugin stopped before its first state write): it starts as decided.
            rule.on, rule.waiting = entry.get("start") == "on", entry.get("start") == "off"
        rule.base_count = int(dev.states.get("runCount") or 0)
        rule.base_last = (dev.states.get("lastFired") or "", dev.states.get("lastResult") or "")
        rule.written = {"status": dev.states.get("status"), "summary": dev.states.get("summary"),
                        "error": getattr(dev, "errorState", "") or "",
                        "runs": (rule.base_last[0], rule.base_last[1], rule.base_count)}
        self._by_device[dev.id] = rule.auto_id
        if entry is None:
            # No entry: a lost or bad ledger. The device is taken as already carrying the prefix, so a name a person
            # gave it is not undone (an entry that exists without a `prefix` is a real upgrade and is renamed).
            self.ledger.rules[rule.auto_id] = {"deviceId": dev.id, "origin": "new", "start": "on" if rule.on else "off",
                                               "on": rule.on, "waiting": rule.waiting,
                                               "prefix": self._settings().prefix}
            self.ledger.save()
        elif entry.get("deviceId") != dev.id:  # a crash between creating the device and writing its id
            entry["deviceId"] = dev.id
            self.ledger.save()

    def _mark_duplicates(self, auto_id: str, winner, losers: list, pinned, now) -> None:
        key = f"device:duplicate:{auto_id}"
        if not losers:
            self._clear_duplicates(auto_id, now)
            return
        ids = ", ".join(str(d.id) for d in losers)
        used = (f"device {winner.id} is used, and device(s) {ids} are not" if winner is not None else
                f"the rule's own device ({pinned}) is gone, and device(s) {ids} are not used in its place")
        self._problems.failed(key, f"more than one device belongs to automation {auto_id!r}: {used} (delete them)", now)
        message = f"a duplicate of the device for automation {auto_id!r}; this one is not used"
        for dev in losers:
            if self._marked.get(dev.id) != message:
                try:
                    dev.setErrorStateOnServer(message)
                    self._marked[dev.id] = message
                except Exception as exc:
                    self._log.warning(f"could not mark duplicate device {dev.id}: {type(exc).__name__}: {exc}")

    def _clear_duplicates(self, auto_id: str, now) -> None:
        self._problems.resolved(f"device:duplicate:{auto_id}", now)

    # -- intent: kept in the ledger, so it survives a restart whatever state the device was left in -------------------

    def _set_intent(self, rule: Rule, on: bool, waiting: bool) -> None:
        rule.on, rule.waiting = on, waiting
        entry = self.ledger.rules.get(rule.auto_id)
        if entry is not None and (entry.get("on") != on or entry.get("waiting") != waiting):
            entry["on"], entry["waiting"] = on, waiting
            self.ledger.save()

    # -- deciding a rule's switch when its spec loads (before the engine sees it) ---------------------------

    def switch_wanted(self, auto_id: str) -> bool:
        """What the engine is told when it loads a rule: the decision just made, else what it already has, else off."""
        decision = self._pending.get(auto_id)
        if decision is not None:
            return decision["effective"]
        rule = self.rules.get(auto_id)
        return rule.engine_on if rule is not None else False

    def decide(self, spec: dict, text: str, now) -> None:
        """Work out a rule's switch from what is already known. Pure: creates nothing, writes nothing. Any failure
        is a decision of its own: switched off (the rule's intent and its stored hash are left as they were), with a
        problem naming the cause, and it is tried again."""
        auto_id = spec["id"]
        try:
            decision = self._decision(spec, text, now)
        except Exception as exc:
            rule = self.rules.get(auto_id)
            decision = {"id": auto_id, "on": rule.on if rule else False, "waiting": rule.waiting if rule else True,
                        "device": rule.device if rule else D_UNKNOWN, "enabled": True, "effective": False,
                        "hash": None, "undecided": False, "entry": None, "create": False, "logs": [],
                        "error": f"could not work out its switch ({type(exc).__name__}: {exc})"}
            self._problems.failed(f"device:decide:{auto_id}", f"automation {spec.get('name')!r} ({auto_id}): "
                                  f"{decision['error']}; the rule is switched off", now, exc)
        self._pending[auto_id] = decision

    def _change_off(self, settings: Settings, controls: bool) -> bool:
        return settings.change == "off" or (settings.change == "auto" and controls)

    def _decision(self, spec: dict, text: str, now) -> dict:
        auto_id, new_hash = spec["id"], spec_hash(text)
        settings = self._settings()
        controls = controls_devices(spec, settings.variables_control)
        rule, entry = self.rules.get(auto_id), self.ledger.rules.get(auto_id)
        decision = {"id": auto_id, "hash": new_hash, "entry": None, "create": False, "logs": [], "error": "",
                    "device": D_NEVER, "enabled": True, "on": False, "waiting": False, "undecided": False}
        name = spec["name"]
        changed = bool(rule is not None and rule.hash and rule.hash != new_hash)
        changed_log = (f"automation {name!r} ({auto_id}) was changed and is switched off: " + (
            "the changed rule controls devices or runs actions" if settings.change == "auto" else
            "setting: when an automation is changed") + "; switch its device on to let it run")
        if not self.ready:  # the devices or the ledger are not known: switched off, and decided when they are
            decision.update(device=D_UNKNOWN, undecided=True, effective=False)
            return decision
        view = entry
        if rule is not None and rule.dev_id is not None:
            decision["device"], decision["enabled"] = self._probe(rule.dev_id)
            decision["on"], decision["waiting"] = rule.on, rule.waiting
            if changed and self._change_off(settings, controls) and rule.on:
                decision["on"], decision["waiting"] = False, True
                decision["logs"].append(changed_log)
        elif entry is not None and entry.get("deviceId") is not None:
            decision["device"] = D_MISSING  # it had a device and that device is not there
            if entry["deviceId"] == LOST_DEVICE:
                decision["lost"] = True
        elif entry is not None:  # a device still to be made: a crash, or a failed creation
            decision["on"], decision["waiting"] = entry["start"] == "on", entry["start"] == "off"
            if rule is not None and "on" in entry:
                decision["on"], decision["waiting"] = entry["on"], bool(entry.get("waiting"))
            if changed and self._change_off(settings, controls) and decision["on"]:
                decision["on"], decision["waiting"] = False, True
                decision["entry_start"] = "off"  # an edited upgrade rule obeys the setting too: no running without a device
                view = dict(entry, start="off")
                decision["logs"].append(changed_log)
        else:
            if auto_id in self.ledger.upgrade_names:
                new = {"deviceId": None, "origin": "upgrade", "start": "on"}  # nothing a user relies on stops
            elif self.ledger.degraded:
                new = {"deviceId": LOST_DEVICE, "origin": "lost", "start": "off"}
                decision["lost"] = True
                decision["device"] = D_MISSING
            else:
                off = settings.start == "off" or (settings.start == "auto" and controls)
                new = {"deviceId": None, "origin": "new", "start": "off" if off else "on"}
            decision["entry"] = view = new
            decision["create"] = new["deviceId"] is None
            decision["on"], decision["waiting"] = new["start"] == "on", new["start"] == "off"
            if new["deviceId"] is None and new["start"] == "off":
                decision["logs"].append(f"automation {name!r} ({auto_id}) starts switched off" + (
                    ": it controls devices (setting: new automations start)" if settings.start == "auto" else
                    " (setting: new automations start)") + "; switch its device on to let it run")
        decision["effective"] = self._allowed(decision["on"], decision["device"], decision["enabled"], view)
        return decision

    def _allowed(self, on: bool, device: str, enabled: bool, entry: Optional[dict], loaded: bool = True) -> bool:
        """The one rule for whether a rule runs: intent, a spec that loaded, a device that is there and enabled, or
        (only for a rule that was running when this version arrived) no device yet."""
        if not (on and loaded and self.ready):
            return False
        if device == D_PRESENT:
            return enabled
        return (device == D_NEVER and entry is not None and entry.get("origin") == "upgrade"
                and entry.get("start") == "on" and entry.get("deviceId") is None)

    def _probe(self, dev_id: int) -> tuple:
        """(device state, enabled): present, missing (the lookup said so) or unknown (the lookup itself failed)."""
        try:
            dev = self._ind.devices[dev_id]
        except KeyError:
            return D_MISSING, True
        except Exception:
            return D_UNKNOWN, True
        try:
            return D_PRESENT, bool(dev.enabled)
        except Exception:
            return D_UNKNOWN, True

    # -- after the engine accepted a spec -----------------------------------------------------------------------

    def accept(self, spec: dict, text: str, now) -> None:
        """Apply the decision made for this load: record the rule, write its ledger entry, make its device. Whatever
        goes wrong here, the engine is made to agree with the rule's state before this returns."""
        auto_id = spec["id"]
        decision = self._pending.pop(auto_id, None)
        rule = self.rules.setdefault(auto_id, Rule(auto_id))
        try:
            rule.name = spec["name"]
            rule.summary, rule.spec = summarise(spec), S_LOADED
            if decision is None:
                raise RuntimeError("no decision was made for this load")
            rule.decision_error = decision["error"]
            rule.undecided = bool(decision["undecided"])
            if decision["hash"] is not None:
                rule.hash = decision["hash"]
            if not decision["error"]:
                rule.device, rule.dev_enabled = decision["device"], decision["enabled"]
                rule.lost = bool(decision.get("lost"))
            if decision["entry"] is not None:
                self.ledger.rules[auto_id] = decision["entry"]
                if auto_id in self.ledger.upgrade_names:
                    self.ledger.upgrade_names.remove(auto_id)  # an upgrade is used up once the rule has its entry
                self.ledger.save()  # before the device is made: a crash then leaves the rule known
            entry = self.ledger.rules.get(auto_id)
            if decision.get("entry_start") and entry is not None:
                entry["start"] = decision["entry_start"]
                self.ledger.save()
            if not decision["error"] and not decision["undecided"]:
                self._set_intent(rule, decision["on"], decision["waiting"])
            for line in decision["logs"]:
                self._log.info(line)
            if decision["create"] and entry is not None:
                self._create(rule, entry, now)
            if not decision["error"]:
                self._clear_cause(rule, "decide", now)
        except Exception as exc:
            rule.decision_error = f"could not apply the decision ({type(exc).__name__}: {exc})"
            self._problems.failed(f"device:decide:{auto_id}", f"automation {rule.name!r} ({auto_id}): "
                                  f"{rule.decision_error}; the rule is switched off", now, exc)
        self._sync_engine(rule, now)
        self.dirty = True

    def spec_removed(self, auto_id: str, now) -> None:
        """The store unloaded this rule; whether the file is gone, failing or only being checked is read from the
        store on the next pass. Its device stays."""
        rule = self.rules.get(auto_id)
        if rule is None:
            return
        rule.spec, rule.engine_on = S_UNKNOWN, False
        self._pending.pop(auto_id, None)
        self.dirty = True

    # -- creating a device ---------------------------------------------------------------------------------------

    def _create(self, rule: Rule, entry: dict, now, force_off: bool = False) -> bool:
        """Make the rule's device. A failure is a reported problem and changes nothing else: whether the rule keeps
        running is decided by `_allowed` (only a rule that was running when this version arrived does)."""
        try:
            prefix = self._settings().prefix
            name = self._free_name(prefix + rule.name, rule.auto_id)
            kwargs = dict(protocol=self._ind.kProtocol.Plugin, name=name, description=rule.summary,
                          deviceTypeId=DEVICE_TYPE, props={"automationId": rule.auto_id, "specHash": rule.hash})
            folder = self._folder()
            if folder is not None:
                kwargs["folder"] = folder
            dev = self._ind.device.create(**kwargs)
        except Exception as exc:
            rule.create_error = f"{type(exc).__name__}: {exc}"
            self._problems.failed(f"device:create:{rule.auto_id}", f"automation {rule.name!r} ({rule.auto_id}): its "
                                  f"device could not be created ({rule.create_error}); " + (
                                      "it keeps running (it was already present)" if self._allowed(
                                          True, D_NEVER, True, entry) else "the rule does not run until it has a "
                                      "device") + "; creation is tried again", now, exc)
            return False
        rule.dev_id, rule.device, rule.dev_enabled, rule.create_error = dev.id, D_PRESENT, True, ""
        self._by_device[dev.id] = rule.auto_id
        entry["deviceId"], entry["prefix"] = dev.id, prefix
        if force_off:
            self._set_intent(rule, False, True)
        else:  # a retry after a failure starts the rule as it was decided it should
            self._set_intent(rule, entry["start"] == "on", entry["start"] == "off")
        self.ledger.save()
        self._clear_cause(rule, "create", now)
        return True

    def _apply_prefix(self, rule: Rule, now) -> None:
        """Give the rule's device the name prefix setting, once per device per prefix value (docs/running.md).

        The ledger entry's `prefix` is what was last applied; a missing key means never. A rename a person made since is
        respected: it is only undone for the old prefix when the name still starts with it. A device that cannot be
        looked up is left alone (the device checks report it). A rename that fails is a reported problem, is not
        recorded, and is tried again; it never touches whether the rule runs.

        A rename is written down first (`renaming`: the name and the prefix it applies) and only then made, so that a
        ledger write that fails afterwards cannot make the next pass repeat it: if the device already has that name the
        rename completed. If the first write fails, nothing is renamed."""
        entry = self.ledger.rules.get(rule.auto_id)
        if entry is None or rule.dev_id is None or rule.device != D_PRESENT:
            return
        wanted, pending = self._settings().prefix, entry.get("renaming")
        key = f"device:rename:{rule.auto_id}"
        if pending is None and entry.get("prefix") == wanted:
            self._problems.resolved(key, now)
            return
        try:
            dev = self._ind.devices[rule.dev_id]
            current = dev.name
        except Exception:
            return
        if pending is not None:  # an earlier pass wrote its rename down: did it happen?
            if current == pending["to"]:
                entry["prefix"] = pending["prefix"]
            del entry["renaming"]
            self.ledger.save()
        applied = entry.get("prefix")
        if applied == wanted:
            self._problems.resolved(key, now)
            return
        try:
            stripped = bool(applied) and current.startswith(applied)
            base = current[len(applied):] if stripped else current
            # A prefix the plugin recorded and finds on the name is replaced outright; otherwise a name that already
            # starts with the new prefix is not given it twice.
            target = wanted + base if stripped or (wanted and not base.startswith(wanted)) else base
            if target and target != current:
                new_name = self._free_name(target, rule.auto_id, own_id=rule.dev_id)
                entry["renaming"] = {"to": new_name, "prefix": wanted}
                if not self.ledger.save():
                    raise OSError(f"the ledger could not be written first ({self.ledger.write_error})")
                dev.name = new_name
                dev.replaceOnServer()
                self._log.info(f"renamed the device of automation {rule.name!r} ({rule.auto_id}) to {new_name!r}")
        except Exception as exc:
            if entry.pop("renaming", None) is not None:
                self.ledger.save()
            self._problems.failed(key, f"automation {rule.name!r} ({rule.auto_id}): its device could not be renamed "
                                  f"to carry the name prefix ({type(exc).__name__}: {exc}); the rule is not affected; "
                                  "it is tried again", now, exc)
            return
        entry["prefix"] = wanted
        entry.pop("renaming", None)
        self.ledger.save()  # if this fails the file still holds `renaming`, and it is written again on a later pass
        self._problems.resolved(key, now)

    def _free_name(self, wanted: str, auto_id: str, own_id: Optional[int] = None) -> str:
        """`wanted`, else with the automation id added, else with a number after it. Names are compared without regard
        to case, and the rule's own device (`own_id`) does not count as a clash."""
        names = set()
        try:
            names = {d.name.lower() for d in self._ind.devices if d.id != own_id}
        except Exception as exc:  # the clash check is a courtesy: a real clash fails the create and is reported
            self._log.debug(f"could not list device names: {exc}")
        if wanted.lower() not in names:
            return wanted
        candidate, n = f"{wanted} ({auto_id})", 1
        while candidate.lower() in names:
            n += 1
            candidate = f"{wanted} ({auto_id} {n})"
        return candidate

    def _folder(self) -> Optional[int]:
        """The id of the device folder, made when missing. Only what the folders page documents is used: `name in
        indigo.devices.folders`, iterating it (folder objects have `id` and `name`) and `indigo.devices.folder.create`.
        (`indigo.device.folders.getId`, which that page shows, does not exist on a real server.) None (and a warning)
        when it cannot be found or made: the device is then made outside any folder."""
        ind = self._ind
        try:
            if self._folder_id is None or self._folder_id not in ind.devices.folders:
                self._folder_id = self._find_folder()
                if self._folder_id is None:
                    try:
                        self._folder_id = ind.devices.folder.create(FOLDER_NAME).id
                    except ValueError:  # NameNotUniqueError: it appeared meanwhile
                        self._folder_id = self._find_folder()
                        if self._folder_id is None:
                            raise
            return self._folder_id
        except Exception as exc:
            self._log.warning(f"could not make the device folder {FOLDER_NAME!r} ({type(exc).__name__}: {exc}); "
                              "devices are created outside it")
            return None

    def _find_folder(self) -> Optional[int]:
        return next((f.id for f in self._ind.devices.folders if f.name == FOLDER_NAME), None)

    # -- events from the loop's queue ------------------------------------------------------------------------------

    def on_switch(self, dev_id: int, desired, now) -> None:
        """A person (or another plugin) switched a rule's device on, off or toggled it (desired is True, False or
        "toggle", worked out here from what the plugin knows, so two toggles in one pass cancel)."""
        rule = self.rules.get(self._by_device.get(dev_id, ""))
        if rule is None:
            self._log.warning(f"device {dev_id} was switched but the plugin does not know which automation it is for")
            return
        if desired == "toggle":
            desired = not rule.on
        if not desired:  # an off is always accepted and recorded, whatever the device or the spec is doing
            if rule.on or rule.waiting:
                self._set_intent(rule, False, False)
                self._sync_engine(rule, now)
                self._log.info(f"automation {rule.name!r} ({rule.auto_id}) switched off")
            self.dirty = True
            return
        if rule.spec != S_LOADED or rule.device != D_PRESENT:
            self._log.warning(f"automation {rule.name!r} ({rule.auto_id}) cannot be switched "
                              f"{'on' if desired else 'off'}: its spec is not loaded (the file is gone, or does not "
                              "load) or its device cannot be used")
            self.dirty = True
            return
        if desired and rule.on and self._tripped(rule):  # on, again, restarts a rule the breaker stopped
            self._engine_cycle(rule, now)
            self._log.info(f"automation {rule.name!r} ({rule.auto_id}) switched on again; the runaway stop is cleared")
            self.dirty = True
            return
        if rule.on:
            return
        self._set_intent(rule, True, False)
        self._sync_engine(rule, now)
        self._log.info(f"automation {rule.name!r} ({rule.auto_id}) switched on")
        self.dirty = True

    def _tripped(self, rule: Rule) -> bool:
        try:
            return bool(self._engine.summary(rule.auto_id)["tripped"])
        except Exception:  # not loaded, or the engine could not say: a status must still be writable
            return False

    def _engine_cycle(self, rule: Rule, now) -> None:
        try:
            self._engine.set_switch(rule.auto_id, False, now)
            self._engine.set_switch(rule.auto_id, True, now)
        except KeyError:
            pass
        self._refresh()

    def on_deleted(self, dev_id: int, now) -> None:
        """A rule's device was deleted (not by this plugin). The rule stops; the spec file is untouched."""
        if dev_id in self._removing:
            self._removing.discard(dev_id)
            return
        rule = self.rules.get(self._by_device.get(dev_id, ""))
        if rule is not None:
            self._device_gone(rule, now)

    def _device_gone(self, rule: Rule, now) -> None:
        self._by_device.pop(rule.dev_id, None)
        self._problems.resolved(f"device:rename:{rule.auto_id}", now)  # no device left to rename
        rule.dev_id, rule.device, rule.written = None, D_MISSING, {}
        self._set_intent(rule, False, False)
        self._sync_engine(rule, now)
        self.dirty = True

    def on_stopped(self, dev_id: int, now) -> None:
        """Indigo stopped the device (it was disabled, or is being deleted): the rule does not run meanwhile."""
        rule = self.rules.get(self._by_device.get(dev_id, ""))
        if rule is not None:
            state, enabled = self._probe(dev_id)
            rule.dev_enabled = enabled if state == D_PRESENT else False
            self._sync_engine(rule, now)
            self.dirty = True

    def on_started(self, dev_id: int, now) -> None:
        """Indigo started the device: refresh its state list (new states in Devices.xml reach existing devices)."""
        try:
            self._ind.devices[dev_id].stateListOrDisplayStateIdChanged()
        except Exception as exc:
            self._log.warning(f"could not refresh the state list of device {dev_id}: {type(exc).__name__}: {exc}")
        rule = self.rules.get(self._by_device.get(dev_id, ""))
        if rule is not None:
            state, enabled = self._probe(dev_id)
            rule.dev_enabled = enabled if state == D_PRESENT else rule.dev_enabled
            self._sync_engine(rule, now)
            self.dirty = True

    def recreate_missing(self, now) -> None:
        """Menu: make the devices that are missing (deleted, or lost with the ledger), switched off and waiting. A rule
        whose device could not be made yet is left alone: it is being retried, and a rule meant to keep running keeps
        running."""
        made = 0
        for rule in list(self.rules.values()):
            entry = self.ledger.rules.get(rule.auto_id)
            if rule.dev_id is not None or rule.spec != S_LOADED or entry is None or entry.get("deviceId") is None:
                continue
            if self._create(rule, entry, now, force_off=True):
                entry["start"], entry["deviceId"] = "off", rule.dev_id
                self.ledger.save()
                self._sync_engine(rule, now)
                made += 1
                self._log.info(f"recreated the device of automation {rule.name!r} ({rule.auto_id}), switched off")
        self._log.info(f"recreate missing devices: {made} made" if made else
                       "recreate missing devices: none were missing")
        self.dirty = True

    def _gone(self, rule: Rule) -> bool:
        """True when the rule's spec file is ABSENT and the rule is not loaded: nothing is present, failing, being
        checked or not yet loaded."""
        return self._store.file_state(f"{rule.auto_id}.json") == "absent" and rule.spec != S_LOADED

    def _cannot_tell(self) -> str:
        """Why the rules whose spec is gone cannot be told from the others just now, or an empty text. While the
        first scan is unfinished every rule's file looks absent; while the folder cannot be listed or the devices and
        the ledger are not known, what is gone is not known either. Never an empty answer in place of these."""
        if not self._store.first_scan_complete:
            return "the plugin is still loading its files; try again in a few seconds"
        if self._store.folder_error:
            return f"the automations folder cannot be read ({self._store.folder_error})"
        if not self.ready:
            return ("the plugin has not yet read the Indigo devices and its own device record; try again in a few "
                    "seconds, and see the Indigo event log if this lasts")
        return ""

    def _on_disk(self, rule: Rule) -> str:
        """Whether the rule's file is on the disk AT THIS MOMENT: `present`, `absent`, or the reason it could not be
        looked at (a text that is neither). The store's `absent` is its memory of its last scan, which is up to five
        seconds old: a file written back since (`apply`, `rollback`, a person) is not in it yet."""
        try:
            os.lstat(os.path.join(self._store.folder, f"{rule.auto_id}.json"))
        except FileNotFoundError:
            return "absent"
        except OSError as exc:
            return f"{type(exc).__name__}: {exc}"
        return "present"

    def remove_gone(self, now, only: Optional[str] = None, agent: bool = False) -> dict:
        """Delete the devices of rules whose spec file is ABSENT, and forget those rules. The one implementation behind
        the menu item and the `remove_devices` action (loop thread only).

        `agent` is True when the `remove_devices` action asked (nobody is present to confirm): it is then also refused
        after the store recreated a missing automations folder, empty, because deleted rules cannot be told from lost
        ones. The menu item (a person is present) goes ahead and logs a warning first.

        `only` is one rule id: just that rule's device, and only if its spec is gone; a rule that still exists, or an id
        with no leftover, is a refusal. Returns plain data: `refused` (a reason, or "" when it could tell), `removed`
        (rule id, device id, device name), `failed` (the same and why), `forgotten` (rules that had no device left).
        A device that cannot be deleted does not stop the others and is not in `removed`. Nothing here checks what
        refers to a device in Indigo: triggers, control pages and other plugins that used it will refer to nothing."""
        result = {"refused": "", "removed": [], "failed": [], "forgotten": [], "ledger_unsaved": False}
        why = self._cannot_tell()
        if why:
            result["refused"] = f"{why}; nothing was removed"
            self._log.warning(f"remove devices of deleted automations: {why}; nothing was removed")
            return result
        if agent and self._store.folder_recreated:
            result["refused"] = ("the automations folder was recreated empty during this run of the plugin, so it cannot "
                                 "tell rules that were deleted from rules whose files were lost with the folder. "
                                 "Nothing was removed. If the removal is intended, a person can use the plugin's menu "
                                 "item Remove Devices of Deleted Automations")
            self._log.warning(f"remove devices of deleted automations: refused an agent's request: "
                              f"{result['refused']}")
            return result
        if only is not None:
            rule = self.rules.get(only)
            if rule is None:
                result["refused"] = (f"no leftover device belongs to an automation with id {only!r}: the plugin has "
                                     "no record of it (it may never have had a device, or its device was already "
                                     "removed). Nothing was removed")
                return result
            if not self._gone(rule):
                result["refused"] = (f"automation {only!r} still exists (its spec file is there or still loading), so "
                                     "its device was not removed. Use the delete action first; the plugin notices a "
                                     "deleted file within about ten seconds, so call again after that. Nothing was "
                                     "removed")
                return result
            candidates = [rule]
        else:
            candidates = [r for r in list(self.rules.values()) if self._gone(r)]
        if self._store.folder_recreated and candidates:
            self._log.warning(f"remove devices of deleted automations: the automations folder was recreated empty "
                              f"during this run, and {len(candidates)} device{'s' if len(candidates) != 1 else ''} "
                              f"of automations whose file is not there are being removed")
        for rule in candidates:
            disk = self._on_disk(rule)  # the file may have come back since the last scan
            if disk == "present":
                if only is not None:
                    result["refused"] = (f"automation {only!r} still exists: its spec file is on the disk again (it "
                                         "has not been scanned yet), so its device was not removed. Nothing was "
                                         "removed")
                    return result
                self._log.info(f"the device of {rule.name!r} ({rule.auto_id}) was kept: its file is on the disk again")
                continue
            if disk != "absent":
                self._log.error(f"the device of {rule.name!r} ({rule.auto_id}) was kept: could not look for its "
                                f"file: {disk}")
                result["failed"].append({"id": rule.auto_id, "deviceId": rule.dev_id or 0,
                                         "deviceName": self._device_name(rule.dev_id) if rule.dev_id else "",
                                         "error": f"could not tell whether its file is gone ({disk}); the device was "
                                                  "not removed"})
                continue
            if rule.dev_id is not None:
                name = self._device_name(rule.dev_id)
                item = {"id": rule.auto_id, "deviceId": rule.dev_id, "deviceName": name}
                self._removing.add(rule.dev_id)
                try:
                    self._ind.device.delete(rule.dev_id)
                except Exception as exc:
                    self._removing.discard(rule.dev_id)
                    self._log.error(f"could not delete the device of {rule.name!r} ({rule.auto_id}): "
                                    f"{type(exc).__name__}: {exc}")
                    result["failed"].append(dict(item, error=f"{type(exc).__name__}: {exc}"))
                    continue
                self._by_device.pop(rule.dev_id, None)
                result["removed"].append(item)
            else:
                result["forgotten"].append({"id": rule.auto_id})
            self._drop_problems(rule, now)
            self.rules.pop(rule.auto_id, None)
            self.ledger.rules.pop(rule.auto_id, None)
            if rule.auto_id in self.ledger.upgrade_names:
                self.ledger.upgrade_names.remove(rule.auto_id)  # its upgrade is over: a new spec of that name is new
        if not self.ledger.save():
            result["ledger_unsaved"] = True
            self._log.warning(f"remove devices of deleted automations: the plugin's own record could not be saved "
                              f"({self.ledger.write_error}); it is retried on a later pass")
        count = len(result["removed"]) + len(result["forgotten"])
        self._log.info(f"removed {count} device{'s' if count != 1 else ''} of automations whose spec is gone"
                       if count else "no device belongs to an automation whose spec is gone")
        self.dirty = True
        return result

    def _device_name(self, dev_id: int) -> str:
        """The device's name for a report; a lookup that fails must not stop the removal."""
        try:
            return str(self._ind.devices[dev_id].name)
        except Exception:  # noqa: BLE001 - best effort label only; the removal does not depend on it
            return "(name unavailable)"

    # -- keeping everything in step -----------------------------------------------------------------------------------

    def reconcile(self, now, engine, store) -> None:
        """Bring the rules, the engine and the devices into line. Unchanged values are not written."""
        mono = self._mono()
        retry = mono >= self._next_retry
        if retry:
            self._next_retry = mono + RETRY_EVERY
        if not self.discovery_ok:
            self._list_and_ingest(now)  # a failed listing is tried on every pass
        elif retry:
            devices = self._own_devices(now)
            if devices is not None:
                self._seen_devices = devices
                self._ingest(devices, now)
        if self.discovery_ok and not self.judged:
            self._judge_and_start(now)  # a folder listing that failed is tried again
        self._pending.clear()  # decisions for loads the engine refused
        self._drop_dead_upgrades(store)
        for rule in list(self.rules.values()):
            self._classify_spec(rule, store, now)
            if rule.dev_id is not None:  # every pass: a deleted or unreadable device is found at once
                self._check_device(rule, mono, now)
            entry = self.ledger.rules.get(rule.auto_id)
            if retry and self.ready and rule.dev_id is not None:
                self._apply_prefix(rule, now)
            if retry and rule.spec == S_LOADED and self.ready:
                if rule.dev_id is None and entry and entry.get("deviceId") is None:
                    self._create(rule, entry, now)
                elif rule.decision_error:
                    self._redecide(rule, now)  # a decision that failed is tried again, so a transient error heals
            self._sync_engine(rule, now)
            self._update_problems(rule, engine, now)
            if rule.dev_id is not None:
                self._write(rule, engine, mono, now)
        if retry and self.ledger.dirty:
            self.ledger.save()  # a write that failed is made again, whatever the in-memory state says
        if self.ledger.write_error:
            self._problems.failed("devices ledger", self.ledger.write_error, now)
        else:
            self._problems.resolved("devices ledger", now)
        self.dirty = False

    def _check_device(self, rule: Rule, mono: float, now) -> None:
        state, enabled = self._probe(rule.dev_id)
        if state == D_MISSING:
            self._device_gone(rule, now)
        elif state == D_UNKNOWN:
            if rule.unknown_since is None:
                rule.unknown_since = mono
            if not (self._running(rule) and mono - rule.unknown_since < PROBE_GRACE):
                rule.device = D_UNKNOWN  # a rule that is not running is not started on a guess; a running one is
                #                          given PROBE_GRACE seconds of failed lookups before it is stopped
        else:
            rule.unknown_since, rule.device, rule.dev_enabled = None, D_PRESENT, enabled

    def _drop_dead_upgrades(self, store) -> None:
        """A file that was present at the first start but does not load (structurally, not just a failed lookup) could
        never have been running under the old version: it is not an upgrade."""
        if not store.first_scan_complete or not self.ledger.upgrade_names:
            return
        loaded = store.loaded()
        dead = [n for n in self.ledger.upgrade_names if n not in loaded and store.file_state(f"{n}.json") == "failing"]
        if dead:
            self.ledger.upgrade_names = [n for n in self.ledger.upgrade_names if n not in dead]
            self.ledger.save()
            self._log.info("not an upgrade (the file did not load when this version started): " + ", ".join(dead))

    def _classify_spec(self, rule: Rule, store, now) -> None:
        if rule.auto_id in store.loaded():
            rule.spec = S_LOADED
            return
        if not store.first_scan_complete:
            return
        state = store.file_state(f"{rule.auto_id}.json")
        if state == "pending":
            return  # not processed yet: nothing is known
        state = {"checking": S_CHECKING, "failing": S_FAILING, "absent": S_ABSENT, "loaded": S_LOADED}[state]
        if state in (S_FAILING, S_ABSENT) and rule.spec not in (S_FAILING, S_ABSENT):
            self._set_intent(rule, False, rule.dev_id is not None)  # it comes back waiting, never on by itself
        rule.spec = state

    def _engine_switched(self, rule: Rule) -> Optional[bool]:
        """What the engine itself says (None when it has not loaded the rule). Never a cache of what it was told."""
        try:
            return bool(self._engine.summary(rule.auto_id)["switched"])
        except KeyError:
            return None
        except Exception:
            return rule.engine_on

    def _running(self, rule: Rule) -> bool:
        return bool(self._engine_switched(rule))

    def _sync_engine(self, rule: Rule, now) -> None:
        """Tell the engine the one answer, read from the engine each time. The only place that decides whether a rule
        runs."""
        want = (self._allowed(rule.on, rule.device, rule.dev_enabled, self.ledger.rules.get(rule.auto_id),
                              loaded=rule.spec == S_LOADED) and not rule.decision_error)
        have = self._engine_switched(rule)
        rule.engine_on = want if have is not None else False
        if have is not None and have != want:
            try:
                self._engine.set_switch(rule.auto_id, want, now)
            except KeyError:
                rule.engine_on = False
            self._refresh()

    # -- problems ------------------------------------------------------------------------------------------------------

    def _causes(self, rule: Rule, engine) -> dict:
        """The problems this rule has now, by key. One list, used by the log, status.json, the device and the replies."""
        out = {}
        label = f"automation {rule.name!r} ({rule.auto_id})"
        if rule.device == D_MISSING:
            out[f"device:{rule.auto_id}"] = ((
                "its device is missing and the ledger could not say whether it was ever made, so the plugin does "
                "not make one by itself" if rule.lost else
                "its Indigo device was deleted, so the rule does not run; the spec file is untouched") +
                ". Use the plugin's menu item to recreate missing devices")
        elif rule.device == D_UNKNOWN or not self.ready:
            out[f"device:{rule.auto_id}"] = ("could not check its Indigo device (the lookup failed), so the rule is "
                                             "switched off until it can be checked")
        elif not rule.dev_enabled and rule.dev_id is not None:
            out[f"device:{rule.auto_id}"] = "its Indigo device is disabled, so the rule does not run"
        if rule.spec in (S_FAILING, S_ABSENT):
            out[f"device:gone:{rule.auto_id}"] = ("its spec file is gone, so the rule does not run" if
                                                   rule.spec == S_ABSENT else "its spec file does not load, so the "
                                                   "rule does not run")
        elif rule.spec == S_CHECKING:
            out[f"device:checking:{rule.auto_id}"] = ("its spec could not be checked just now (a lookup failed), so "
                                                       "the rule is not running; it loads again when the check can be "
                                                       "made")
        if rule.create_error:
            out[f"device:create:{rule.auto_id}"] = (f"its device could not be created ({rule.create_error}); " + (
                "it keeps running" if self._running(rule) else "the rule does not run until it has a device"))
        if rule.decision_error:
            out[f"device:decide:{rule.auto_id}"] = f"{rule.decision_error}; the rule is switched off; it is tried again"
        return {k: f"{label}: {v}" for k, v in out.items()}

    def _update_problems(self, rule: Rule, engine, now) -> None:
        causes = self._causes(rule, engine)
        for key, message in causes.items():
            if rule.active.get(key) != message:
                self._problems.failed(key, message, now)
        for key in set(rule.active) - set(causes):
            self._problems.resolved(key, now)
        rule.active = causes

    def _clear_cause(self, rule: Rule, which: str, now) -> None:
        key = f"device:{which}:{rule.auto_id}"
        rule.active.pop(key, None)
        self._problems.resolved(key, now)

    def _drop_problems(self, rule: Rule, now) -> None:
        for key in list(rule.active):
            self._problems.resolved(key, now)
        rule.active = {}
        self._problems.resolved(f"device:rename:{rule.auto_id}", now)

    def problem_text(self, rule: Rule, engine) -> str:
        """The one reason shown on the device and in status.json, empty when there is none."""
        if (rule.decision_error or rule.spec in (S_FAILING, S_ABSENT, S_CHECKING)
                or rule.device in (D_MISSING, D_UNKNOWN)):
            return next(iter(self._causes(rule, engine).values()), "").split(": ", 1)[-1]
        if not rule.dev_enabled:
            return "its Indigo device is disabled, so the rule does not run"
        if rule.spec == S_LOADED and self._tripped(rule):
            return ("stopped by the runaway breaker (too many runs in a minute); switch the device off and on to "
                    "start it again")
        return ""

    # -- writing the device ----------------------------------------------------------------------------------------------

    def _status(self, rule: Rule, engine) -> tuple:
        """(status, on/off value, display text) of a rule that has a device."""
        problem = self.problem_text(rule, engine)
        if problem:
            return PROBLEM, bool(rule.on and self._running(rule)), STATUS_TEXT[PROBLEM]
        status = ON if rule.on else (WAITING if rule.waiting else OFF)
        return status, rule.on, STATUS_TEXT[status]

    def _write(self, rule: Rule, engine, mono: float, now) -> None:
        if not rule.dev_enabled or rule.spec == S_UNKNOWN:
            return  # not written to a device Indigo has disabled, nor before the rule's spec is known
        try:
            dev = self._ind.devices[rule.dev_id]
        except KeyError:
            self._device_gone(rule, now)
            return
        except Exception:
            return  # unknown: the next probe says so
        status, on_value, shown = self._status(rule, engine)
        want = {"onOffState": (on_value, shown), "status": status, "summary": rule.summary}
        states = []
        for key, value in want.items():
            if rule.written.get(key) != value:
                item = {"key": key, "value": value[0] if key == "onOffState" else value}
                if key == "onOffState":
                    item["uiValue"] = value[1]
                states.append(item)
        runs = self._runs(rule, engine)
        write_runs = runs is not None and rule.written.get("runs") != runs and (
            rule.run_written_at is None or mono - rule.run_written_at >= RUN_STATE_EVERY)
        if write_runs:
            states += [{"key": "lastFired", "value": runs[0]}, {"key": "lastResult", "value": runs[1]},
                       {"key": "runCount", "value": runs[2]}]
        error = self.problem_text(rule, engine)
        try:
            if states:
                dev.updateStatesOnServer(states)  # a state write clears the error state, so it is set again below
                for key, value in want.items():
                    rule.written[key] = value
                if write_runs:
                    rule.written["runs"], rule.run_written_at = runs, mono
            if error != rule.written.get("error", "") or (states and error):
                dev.setErrorStateOnServer(error or None)
                rule.written["error"] = error
            if rule.hash and dev.pluginProps.get("specHash") != rule.hash:
                props = dict(dev.pluginProps)
                props["specHash"] = rule.hash
                dev.replacePluginPropsOnServer(props)
        except Exception as exc:  # one device that cannot be written must not stop the others; it is tried again
            self._problems.failed(f"device:write:{rule.auto_id}", f"could not update the device of automation "
                                  f"{rule.name!r} ({rule.auto_id}): {type(exc).__name__}: {exc}", now, exc)
        else:
            self._problems.ok(f"device:write:{rule.auto_id}", now)

    def _runs(self, rule: Rule, engine) -> Optional[tuple]:
        """(last fired, last result, run count): this session's, added to what the device had from earlier ones. A
        firing that only found its conditions false is not a run, so it does not touch the device."""
        if rule.spec != S_LOADED:
            return None
        try:
            summary = engine.summary(rule.auto_id)
            traces = [t for t in engine.traces(rule.auto_id) if t.outcome in RUN_OUTCOMES]
        except KeyError:
            return None
        last = traces[-1] if traces else None
        fired = last.when.astimezone().isoformat(timespec="seconds") if last else rule.base_last[0]
        return fired, (last.outcome if last else rule.base_last[1]), rule.base_count + int(summary["runs"])

    # -- what the rest of the plugin reads ------------------------------------------------------------------------------

    def switch_value(self, rule: Rule, engine) -> str:
        """The one answer, as agents and status.json see it."""
        if rule.dev_id is None:
            return ON_NO_DEVICE if self._running(rule) else NONE
        if self.problem_text(rule, engine):
            return PROBLEM
        return ON if rule.on else (WAITING if rule.waiting else OFF)

    def view(self, engine) -> dict:
        """automation id -> {"switch", "deviceId", "summary", "problem"} for the agent snapshot and status.json."""
        return {a: {"switch": self.switch_value(r, engine), "deviceId": r.dev_id or 0, "summary": r.summary,
                    "problem": self.problem_text(r, engine)} for a, r in self.rules.items()}

    def mismatches(self, engine) -> list:
        """Rules whose device is missing, whose spec is not loaded or whose switch could not be decided, as plain data
        for status.json."""
        return [{"automation": a, "name": r.name, "problem": self.problem_text(r, engine), "device_id": r.dev_id}
                for a, r in sorted(self.rules.items())
                if r.decision_error or r.spec in (S_FAILING, S_ABSENT, S_CHECKING)
                or r.device in (D_MISSING, D_UNKNOWN)]
