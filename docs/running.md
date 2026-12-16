# Running Majordomo

The plugin loads automation specs from a folder and runs them. This page says
where the folder is, how a file is picked up, and how to see what the plugin is
doing. The file format is in [spec-reference.md](spec-reference.md); the rules
for when an automation fires are in [engine.md](engine.md).

## The folder

```
<Indigo install folder>/Preferences/Plugins/com.simons-plugins.indigo-majordomo/automations/
```

The plugin creates it on first start. Each automation is one `<id>.json` file;
the `id` inside must equal the file name. Files that do not end in `.json`, and
names starting with a dot, are ignored.

## Threads

One thread does everything. The Indigo callbacks (`deviceUpdated`, `variableUpdated`) only check whether a
watched state or variable changed and put the change on a queue. The plugin's loop is the only code that
calls the engine, the spec store and Indigo commands. (The agent actions run on another thread and read a snapshot
the loop publishes; see [agent-actions.md](agent-actions.md). Only `apply`, `delete` and `rollback` write, and each writes or
removes one spec file in the automations folder: the loop then picks the file up like any other and loads it.) Every pass (five a second) it takes the time once,
hands the queued changes to the engine, ticks the engine once a second, rescans the folder every 5 seconds,
writes log lines and updates `status.json`. One Indigo device update that changes several watched states is
one event, so an automation runs at most once for it. If more than 5000 changes are waiting, the oldest are
dropped and the log and `status.json` say so.

Time. The loop's own timing (the tick every second, the scan every 5 seconds, the status check, the heartbeat)
uses a monotonic clock, so setting the clock back (daylight saving, a time sync) stalls nothing. The wall clock
goes to the engine, the store and the status file. A change queued by an Indigo callback keeps the time it
arrived, and the loop hands the engine its events in order, each no later than the pass that delivers it, so a
`for` hold counts from when the value really changed even if the loop was busy for a minute. After the wall
clock is set back, the engine is handed the earlier time (a small step is not hidden from it). A `delay` or `for`
that spans a clock change is as long or short as the change; the engine does not convert between zones.

## How a file is picked up

The folder is rescanned every 5 seconds, by modification time and size.

- **New or changed file**: it is processed only once it has looked identical on two scans in a row, so a save
  caught half-written does not unload the running automation (the file is checked again after it is read, and a
  writer that pauses for longer than a whole scan could still be caught: save atomically to be safe). Then it is validated and loaded. The first values
  it watches are read and become its baseline, so nothing fires merely because the plugin started.
  Save atomically if you can (write a temporary name such as `a.json.tmp`, then rename it to `a.json`), though a
  plain save is tolerated.
- **Same content, new time stamp** (a `touch`, or a re-save with no change): nothing happens. A reload would
  abandon a run in progress and clear a runaway stop.
- **Real change**: only that automation reloads. A reload keeps the state of every `when` item that is identical in
  the old and new file (its last value, a running `for` timer, the handled occurrences of a `time` item, the next
  due point of an `every` item), as long as both versions are switched on; a changed item is seeded afresh. A reload
  of a switched-off or runaway-stopped version keeps nothing, and it clears a runaway stop.
- **Unchanged file**: never reloaded.
- **Deleted file**: its automation is removed once the file has been missing on two consecutive scans, so a save
  that deletes the file and writes it again does not unload it. A run in progress is abandoned, and the log says
  after which step.
- **A file that never settles**: if a file has still not looked the same on two scans in a row after 6 scans, a
  persistent problem names it ("still changing; the loaded version is unchanged" or "not loaded yet") and it is
  listed under `problems` in `status.json`. It clears when the file loads or goes.
- **Changed to an invalid file**: the old automation is removed and the log says so. An old version the author
  believes was replaced never keeps running.
- **File that cannot be read** (permissions): reported as a persistent problem (below), tried again on the next
  scan, and never treated as a deletion. The version already loaded keeps running.
- **Folder that cannot be listed**: reported as a persistent problem and nothing is unloaded. If the folder has
  disappeared it is created again and the log says so, and says that the loaded automations will be removed
  if their files do not come back: nothing is unloaded on that scan, and the two-scans-missing rule above applies.

A file with problems is not loaded. Every problem is logged once per version of the file, with its path in
the spec and a message. Names in references are not checked at load.

If a problem is only "could not be checked" (Indigo failed to answer a lookup, or a plugin a step uses is not
enabled yet), the file is retried on every scan and loads when the check can be made. It is reported as a
persistent problem, so it cannot go unnoticed.

Files in the folder that are not loaded for a reason other than a problem in the spec are listed under
`ignored_files` in `status.json` with the reason, and logged once each: a name that does not end in exactly
`.json` (so `A.JSON` and `a.json.bak` are ignored), a directory, a file that is not a regular file. Names that
start with a dot or end with `~` or `.tmp` are ignored silently.

## Automation devices

Each automation has an Indigo device, made by the plugin in a device folder named "Majordomo" and named after the
automation with a prefix (default `Rule: `, so a rule is not mistaken for a real device; a name already taken gets the
automation id added). Any Indigo client, trigger, schedule or control page can
switch it. The decision behind it is [ADR-0004](adr/0004-each-automation-is-an-indigo-device-with-a-soft-gate.md).

### The model

A rule has three facts that are kept apart, and one answer that is worked out from them in one place and shown
everywhere.

* **Its spec**: *loaded*; *being checked* (the only problem is a lookup that failed, so it is retried); *failing* (the
  file is there and does not load); *absent* (there is no file). Only the spec store knows, and it is asked on every pass.
* **Its device**: *present* (and enabled or disabled), *missing* (looked up and not there), *unknown* (the lookup itself
  failed, which is neither present nor missing), or *not made yet*.
* **Its intent**: whether it is meant to be on, and whether the plugin put it off (`waiting`) or a person did (`off`). The
  intent is kept **in the ledger**, written when it changes, and read from there at start. That is what lets a rule that
  was running come back running after one or two restarts while its spec could not be checked, even though its device was
  left showing `problem` meanwhile. **When the device and the ledger disagree, the answer is off.** The ledger decides alone
  only where the device could not show the truth: it was left showing `problem`, or was never written. If the device plainly
  shows `off` or `waiting` and the ledger says on (a ledger write failed, or an old ledger was restored), the rule is taken
  as off, keeping the device's off or waiting; if the device shows `on` and the ledger says off or waiting, the ledger's off
  wins. Either way the ledger is rewritten to match and the log says once that they disagreed. The device's own state is the
  fallback only when the ledger has nothing for the rule. **An off is always accepted**: a person's switch-off is recorded
  whatever the device or spec is doing (unknown, disabled, failing, absent, being checked, a decision error) and survives
  recovery and a restart; only a switch **on** can be refused.
* **The answer**: the rule runs only when its spec is loaded **and** the intent is on **and** the device is
  present and enabled. The one exception is a rule that was running when devices arrived and whose device cannot be made
  yet (below). That answer is what the engine is told, what the device's status shows, what `status.json` says and what
  `list`, `get` and `explain` report: they cannot disagree.

| Spec | Device | The rule | The device and the replies show |
|---|---|---|---|
| loaded | present, on | runs | `on` |
| loaded | present, off | does not run | `off` (a person switched it off) or `waiting` (the plugin did) |
| loaded, tripped by the runaway breaker | present, on | stopped | `problem`, with the reason; switching the device off and on, or on again, restarts it |
| loaded | present, disabled in Indigo | does not run | `problem`: its device is disabled (the device itself is not written while it is disabled; the replies and `status.json` say so) |
| loaded | missing (deleted) | does not run, and the plugin does not make a new one | no device; a persistent problem; the menu item recreates it off |
| loaded | unknown (lookup failed) | a rule being loaded or not running stays off until it can be checked; **a rule that is running keeps its last known answer for up to 30 seconds** of consecutive failed lookups (a blip must not abandon a run), then stops with a problem and starts again by itself, as it was, when the lookup works. **A switch off during the failure is accepted and kept** (the rule stays off after recovery and a restart); a switch on is refused until the lookup works | `problem` / a persistent problem (after the 30 seconds) |
| loaded, the step that decides its switch failed, or the decision could not be applied | does not run; tried again every few seconds, so a transient error heals without an edit | `problem` with the cause; its intent and stored hash are left as they were |
| loaded | not made yet, and the rule is from the upgrade | **runs**, creation is retried; if its spec is edited the changed-automation setting applies (it may stop) | `on_no_device` in the agent replies and `status.json`; a persistent problem |
| loaded | not made yet, any other rule | does not run, creation is retried | `none`; a persistent problem |
| being checked | present | does not run (it is not loaded); the intent is kept | `problem`; it comes back as it was when it loads |
| failing, or absent | present | does not run; the intent is cleared | `problem` and off; when the spec loads again it is `waiting`; a person cannot switch it on (an off is accepted) |
| a file that never settles (it changes before every scan, for more than 6 scans) | present | not loaded; counted as being checked | `problem` (it does not keep showing `on`); a persistent problem names the file |
| absent | present | - | the menu item "Remove Devices of Deleted Automations", or the `remove_devices` agent action, deletes the device |
| any | several devices for one rule | the one in the ledger is used; **a device with another id is never adopted when the ledger names one**, even if that one is gone (a stray copy cannot bring back a rule a person stopped) | the others get an error state saying they are duplicates and are reported until deleted |
| any, the plugin has just started and the files have not all been loaded yet | present | nothing is decided about the spec yet | the device is left exactly as it was; nothing is written to it until the rule's spec state is known |

To bring back a deleted device, or to give a rule that lost its ledger a device, there is one way: the menu item "Recreate
Missing Automation Devices" in the Mac client. There is no way to do it from an agent or a phone in this version.

The same table in words: **a failed lookup is never read as an answer.** If the plugin cannot work out a rule's switch (the
lookup of its own device fails, the device list cannot be read, the step that decides raises an error) the rule is switched
off and a persistent problem names the cause; it is tried again. The only rule that runs without a device is one that was
present the first time this version started.

**What on means.** The device is a rule's only on/off: the spec has no switch of its own, so what the device shows is what
the rule does. (A spec with an `enabled` key, of any value, does not load, as it has an unknown key: the file is reported as failing, and
a version already running is taken out of the engine, as for any edit that stops validating. Its device shows `problem`
until the line is removed; the rule then comes back `waiting`.) A rule cannot switch a Majordomo automation device, its own or
another's, with a step (see "What a rule cannot do to the gate" below).

**Status** (the display state): `on`, `off`, `waiting to be switched on`, `problem`. The relay's own display text, which a phone tile cuts at about 18 characters, is one short word: `on`, `off`, `waiting` or `problem`. Waiting is an off device that the
plugin switched off (or created off) and nobody has switched on since; one a person switched off is plain `off`. The
relay's on/off shows `on` only for a running or tripped-and-switched-on rule. Other states: `summary` (one plain-English
line, such as "At 09:00 on weekdays: turn off Kitchen lights and Hall lights."; when a rule is long it is the part that
says when that is cut, and the steps that control something are always kept: repeated log, notify and delay steps are
written once ("write to the log (14 times)"), what is still left out is counted ("and 3 more steps"), and a plugin action
names its device), `lastFired`, `lastResult`, `runCount` (written at most every 10
seconds per rule, only for firings that started a run, and never blanked by a restart: the count carries on from the
device's). Only values that changed are written, a failed write is retried, and a problem stays visible on the device
(a state write clears an Indigo error state, so it is set again).

**Settings** (Plugins, Majordomo, Configure):

| Setting | Choices | Default |
|---|---|---|
| New automations | start off only if they control devices / start on / start off | off only if they control devices |
| Changed automations | switch off only if they now control devices / keep their state / switch off | switch off only if they now control devices |
| Setting a variable | counts as controlling devices / does not count | counts |
| Device name prefix | free text, blank for none | `Rule: ` |
| Denied device ids | device ids, separated by commas | none |
| Denied plugin ids | plugin ids, separated by commas | `com.racarter.indigoplugin.texecom` (the Texecom Elite alarm panel plugin) |
| Exempt device ids | device ids, separated by commas (does not lift a denied plugin's actions) | none |

A rule **controls devices** when it has any step other than `log`, `notify` or `delay` (device steps, action groups and
other plugins' actions always count; a variable write counts per the third setting). **Changed** means the file was
reloaded with different text (a hash of the text is kept in the device); a touch with the same text and a plugin restart
are not changes, and an edit made while the plugin was off is one. A new version that the engine refuses is not a change
and moves nothing. When the plugin switches a rule off under these settings, the device becomes `waiting` and the log says
which rule and why. Switching a rule on or off is logged too.

**The name prefix** is put before the name of each automation's device. New devices get it when they are made. Existing
devices are renamed once, during the normal pass, and the ledger entry records the prefix applied (`prefix`), so a device
is renamed once per prefix value: a name you change by hand afterwards is kept, and a name that already starts with the
prefix is not doubled. When you change the setting, a device whose name still starts with the old prefix gets the new one
in its place; one you have renamed away from it just has the new prefix put in front (a blank setting removes the old
prefix where it is still there). A name another device has (case ignored) gets the automation id added, then a number if that is taken too. If Indigo refuses a rename, it is
a persistent problem (`device:rename:<automation id>`), is tried again every few seconds, and does not affect whether the
rule runs. Devices whose spec file is gone or failing are renamed too. After a lost ledger the devices found are taken as already
carrying the prefix, so none is renamed. A rename is written to the ledger entry first (`renaming`: the new name and the prefix it applies) and made after that; if the
ledger cannot be written, nothing is renamed and the problem is reported, and if the final write fails the next pass sees
the device already has that name and records it instead of renaming again. The log line is `renamed the device of automation 'Xmas trees on' (xmas-trees-on) to 'Rule: Xmas trees on'`.
The decision is [ADR-0005](adr/0005-automation-devices-carry-a-name-prefix.md).

### Upgrading to 2026.9.0

The spec format no longer has an `enabled` key (a rule's Indigo device is its only on/off, ADR-0008), and a file that still
has it, with any value, is refused as an unknown key, so its rule does not load. Do this in order, on the old version,
before installing 2026.9.0:

1. For every rule whose file says `"enabled": false`, switch its Indigo device **off** first. (If you delete the line
   first, the old version loads the rule as enabled while its device is still on, and a rule whose steps only log, notify
   or delay keeps its state under the default "Changed automations" setting, so it would run.)
2. Delete the `"enabled"` line from every spec file in the automations folder.
3. Install 2026.9.0.

What to expect: removing the line is a change of text, so the "Changed automations" setting decides what happens to a
rule that was on. Under the default (switch off only if they now control devices), a rule that controls devices is
switched off and waits to be switched on again, and a rule that only logs, notifies or delays stays on. Under "keep their
state" every rule stays as it was; under "switch off" every rule that was on waits. A rule you switched off in step 1
stays off. Switch a waiting rule on from its device when you are ready.

Kept versions ([ADR-0007](adr/0007-spec-versions-are-kept-by-the-plugin-as-plain-files.md)) saved before 2026.9.0 hold the
text as it was loaded, so they contain the `enabled` line. A version restored as it stands will not load until the line is
removed from it.

### The ledger, the first run and a lost ledger

The plugin keeps `automation-devices.json` next to `status.json`. It is the record of identity: it holds the **names of the
spec files present the first time this version started** (the upgrade), and for each rule the id of the device it was
given, how it started, whether on, and the rule's intent (on or off, waiting or not). Those rules are the upgrade whenever
they load, however long that takes (a lookup that fails at first start does not turn them into new rules): their devices
start **on**, whatever the settings say, so nothing you rely on stops. The settings apply to rules added or changed
afterwards. **An upgrade is used up** when the rule's entry is written, or when its device is removed with the menu item, so
a new spec that later reuses the id is new, not an upgrade. A file that did not **load** when this version first started
(not valid; a lookup that merely failed does not count) could never have been running, so it is not an upgrade either. The
folder is listed before any name is recorded: a listing that fails is tried again, never read as "no rules".

* A rule's entry is written **before** its device is made, and a found device's id is written into an entry that lacks it,
  so a crash at any point leaves the rule known and the creation is simply retried (a device made but never written to
  starts as decided).
* A failed device listing at start is retried every pass, and every rule is off until it works; it is never read as "no
  devices".
* **A lost, unreadable, corrupt or newer-version ledger** is never silently overwritten: the bad file is kept as
  `automation-devices.json.bad` (`.bad.1`, ...) and the plugin says so. The devices that exist are used as they are (their
  on/off and waiting state are in Indigo, so nothing is switched on), and a rule that has no device and no entry is **not
  given one by itself**, because it might have been deleted on purpose: it loads off, a persistent problem says why, and the
  menu item makes its device, off and waiting. Every spec file present when the ledger was found lost is recorded at once with
  such an entry, so this does not depend on how soon it loads, and it holds for every file that appears later in that run
  too (the plugin does not stop being careful after a while). This costs a convenience (such a rule needs one menu click)
  and is the price of never bringing a deleted device back or switching a waiting rule on.

### Creating, deleting and removing

* A device is made only after the engine has accepted the spec; a spec that fails or is refused leaves no device, no ledger
  entry and no changed hash. Deciding a rule's switch only reads.
* **A device that cannot be created** (an Indigo error; a name clash is handled by adding the id) is a persistent problem.
  The rule does not run until it has a device, except one from the upgrade, which keeps running and shows as
  `on_no_device`. Creation is tried again every few seconds.
* **Deleting a device** stops the rule, and the plugin reports the mismatch (log, `problems`, and `device_mismatches` in
  `status.json`). The spec file is untouched, and the device is **not** recreated by itself. The menu item Recreate Missing
  Automation Devices makes it again, switched off and waiting (a rule whose device is only waiting to be created is left
  alone).
* **A removed or failing spec file** does not delete its device (triggers or control pages may refer to it): the device is
  marked `problem` and off, including when that is already so at start. Remove Devices of Deleted Automations deletes only
  the devices whose spec file is **absent**, only after the first complete scan, and never one whose spec is present but
  failing or still loading. It refuses, and removes nothing, while it cannot tell what is gone (the plugin is still loading,
  the automations folder cannot be read, or the devices and the ledger are not yet known). The `remove_devices` agent action
  ([agent-actions.md](agent-actions.md#remove_devices)) does the same with the same code, for one rule or all, for an agent
  that cannot reach the Mac client. Neither checks what else in Indigo refers to the device.

### The device policy

When an AI agent applies a spec (the `apply` action), the plugin refuses it if a step controls a denied device. Steps
checked: a device step (`turn`, `brightness`, a setpoint) and the `device` of another plugin's action. A device is
denied when:

* Indigo's own per-device flag `MCPMustConfirm` is set on it;
* it is a lock (its `subType` is Lock, or its plugin sets `IsLockSubType`);
* it is a garage or door controller: its `subType` is "Garage Controller" or "Door Controller" (Indigo's documentation
  says its own gate covers these but not how it tells; this is the `subType` text it documents for them, so a controller
  whose plugin leaves `subType` empty is not caught: list it by id);
* its plugin id is in **Denied plugin ids** (Indigo has no device type for an alarm panel, so list the plugin). An
  action of such a plugin is refused too, whether or not the step names a device, and **Exempt device ids** does not lift
  that: an exemption is for one device, and the action may not be about it;
* its id is in **Denied device ids**.

A device in **Exempt device ids** is allowed whatever else applies; only you can set that. A device that cannot be read
(Indigo is failing, or a property cannot be read) is refused, and the reply names the failure: unknown is not allowed. A
setting that is not a list of ids refuses every apply until it is fixed, rather than being ignored. Entries are separated by
commas, spaces or semicolons. A setting left empty is empty; one never saved takes its default.

What it cannot do: it cannot look inside an action group, or at a device id carried in another plugin's action props, or
at what an action that names no device controls, so a spec with such a step is accepted and the reply's `notChecked`
says the policy did not look. These limits are warnings, not waivers: the spec is still validated, and a refusal still
applies (an action of a denied plugin is refused even with no device named, and an action with props is refused if its
explicit device is denied). A **virtual device that stands in for a lock** (a device group, a masquerade device) has no
lock subtype or flag and is not caught: list its id under Denied device ids. An alarm panel is protected only if its plugin
or its device ids are listed. It is
not applied to a file you put in the automations folder yourself, or when a rule runs, so changing a setting does not stop
a rule that was already applied.

So treat the list as a backstop. If your home has devices or action groups that Indigo does not mark as sensitive, nothing
here or in Indigo's own confirmation gate can know what they do: read a rule as written before you switch it on. The
decision is [ADR-0009](adr/0009-device-policy-at-the-apply-boundary.md).

### What a rule cannot do to the gate

A rule may not switch a Majordomo automation device, its own or another's, with a `turn`, `brightness` or setpoint step, or
with the device of a `plugin_action`: validation refuses it with a message naming the step, so neither a person's switch nor
the runaway breaker can be bypassed by a rule. A rule may watch another rule's device in `when` or `if`, but not its own (its
run states change every time it runs, so it would fire itself). **Not prevented:** an action group, or another plugin's
action, that switches the device is out of sight (Indigo does not let the plugin read its contents), so a rule that runs
such an action can still do it. The gate is soft by design: anyone who can switch an Indigo device can switch a rule on.

### Threads and cost

The device callbacks (`actionControlDevice`, `deviceDeleted`, `deviceStartComm`, `deviceStopComm`, the menu items) only put an
event on the loop's own queue, which is never trimmed (updates of watched devices and variables have another, which drops
its oldest when more than 5000 wait). The loop writes the states and tells the engine, so a switch takes effect within a
fifth of a second; a toggle is worked out by the loop from what it knows, so two toggles in one pass cancel. The plugin's
own state writes arrive back as device updates, which are ignored unless a rule watches that device state. Changing the
stored spec hash does not restart the device. A disabled device means the rule does not run and nothing is written to it.

## Kept versions

```
<Indigo install folder>/Preferences/Plugins/com.simons-plugins.indigo-majordomo/versions/<automation id>/<number>.json
```

Every time a new text of a rule loads, the plugin keeps a copy, so a file edited by hand is versioned too. It keeps the
last 20 per rule and removes older ones; numbers keep rising and are not reused. A text identical to the newest kept
version saves nothing, so a restart or a touch of the file adds none. The versions of a deleted rule stay, so it can be
restored; they accumulate until you remove the folder. Each file is plain JSON with the time saved, where it came from
(`file` for an edit found in the automations folder, `apply` or `rollback` for one an agent saved, with the reason it gave) and the spec text. A text over 256 K characters is not kept: the
rule runs, no version of it is saved, and a problem says so until a smaller text of it is saved. The `versions` action reads them
([agent-actions.md](agent-actions.md#versions)); the plugin never uses git. See
[ADR-0007](adr/0007-spec-versions-are-kept-by-the-plugin-as-plain-files.md).

If a version cannot be saved, the rule still loads and runs. The failure is a persistent problem (`spec versions:<id>`)
that says what went wrong, and the plugin tries again every 5 seconds. Only the latest unsaved text of a rule is held:
if the rule changes again before the retry works, the text in between is not kept, and if the plugin stops first, the
pending one is lost (the log says which rules, at shutdown). A version file that cannot be read is never deleted; the `versions` action lists it as unreadable.

## Persistent problems

A problem that repeats every pass (a failing tick, a folder that cannot be read, an unreadable file) is not
logged every pass. The first occurrence is logged with its traceback. While it lasts, one line every 10
minutes says since when and how many times. When it stops, one line says it cleared. The current ones are
listed under `problems` in `status.json` with `since` and `count`. Problems of the loop and of the Indigo callbacks
stay listed until they have stayed clear for 10 minutes (and one that comes back in that time continues the old
entry); the loop checks this every pass, so a problem whose events stop still clears. Problems with a file or the
folder (could not be read, could not be checked, still changing, could not be removed) clear at once when the file
loads or goes. These intervals use a monotonic clock, so a wall clock set back or forward does not change them.

## Log lines

Each firing is reported once, when it ends, as a line naming the automation, the
outcome and the reason or failing step. An identical line for one automation is
written at most once a minute.

| Outcome | Log level |
|---|---|
| `ran` | info |
| `conditions_unknown`, `trigger_unknown`, `missed`, `skipped_busy`, `abandoned` | warning |
| `failed`, `tripped`, `engine_error` | error |
| `conditions_false`, `running`, `queued` | debug (not shown at the default level) |

A `changes` trigger on something that updates fast (a power meter, say) fires on every change, so it logs a
line per run; the one-line-a-minute limit applies to identical lines, and the next line says how many were held
back ("N more like the last in the past minute").

`tripped` and `engine_error` mean an automation stopped or the engine itself
failed; look at them first.

`log` steps and `notify` steps (route `log`) write to the Indigo event log.

## status.json

`status.json` sits next to the `automations` folder. It is written atomically (a temporary file, then a
rename) when something in it other than `written_at` changed (checked every 5 seconds), and at least every 60
seconds as a heartbeat, so a stale `written_at` means the plugin is not running. On a clean shutdown it is
written once more with `running` false. Fields:

| Field | Meaning |
|---|---|
| `written_at`, `started_at`, `plugin_version`, `running` | when it was written, when the plugin started (both with a UTC offset), which version, and whether it is running |
| `dropped_events`, `last_drop_at` | how many device or variable updates have been dropped because the queue overflowed since the plugin started, and when the last one was (null if none) |
| `folder`, `folder_error` | the automations folder, and why it cannot be listed (null when it can) |
| `problems` | the current persistent problems: `key`, `message`, `since`, `count`. A problem stays listed until it has stayed clear for 10 minutes, and one that comes back in that time continues the old entry |
| `ignored_files` | files not loaded for a reason other than a problem in the spec: `file`, `reason` |
| `automations` | per loaded automation: `file`, `switch` (`on`, `off`, `waiting`, `problem` or `none`: no device), `device_id` (0 for none), `plain_english` (the one-line summary), the engine's `summary` (kept and dropped trace counts, the last problem, whether it is tripped) and its last 10 traces. An entry that could not be built is `{"error": ...}` and the others are still written |
| `failed_files` | files that failed to load: `file`, `since`, and the `problems` with their path in the spec |
| `device_mismatches` | rules whose device is missing or whose spec is gone: `automation`, `name`, `problem`, `device_id` |

Every time the plugin writes itself (`written_at`, `started_at`, `last_drop_at`, `problems[].since`,
`failed_files[].since`) carries a UTC offset. Times inside traces come from the engine and are naive local time.

A step marked `ok` in a trace means Indigo accepted the command, not that the device did it. A plugin action is
"dispatched": Indigo does not say whether the other plugin acted, or whether the action id exists.

## What the event path does not know

When a state is read (for a condition, or the baseline when a file loads), a device that is disabled or has an
error state set is unreadable, and the condition is "unknown". When Indigo reports an update from such a device,
the new value is passed to the engine as it is: the engine has no way to take "unknown" for a `becomes` or
`changes` trigger (only the numeric comparisons treat a value that is not a number as unknown), and passing a
placeholder would make those triggers fire on a change that did not happen. So an update from a disabled or
erroring device is treated as an ordinary value. Gate such an automation on a condition that reads the device.

## The dashboard

The plugin installs a page into Indigo's Web Assets (it can switch a rule's device on or off and does nothing else, ADR-0010) and writes the data it shows, on this same loop
(guarded steps at the end of each pass, so they cannot stop a rule). The page is at
`http(s)://<your Indigo server>/static/pages/majordomo.html`. The settings dialog has "Install and update the dashboard
page" (default on). It also keeps the run history in `run-history.json` next to `status.json`, so a rule's recent runs survive a
restart. See [dashboard.md](dashboard.md).

## Not built yet

- A hard approval gate (a code the agent cannot read) is not planned (ADR-0013); the device switch is a soft gate.
- Checking the device policy when a rule runs, or for an action group's contents.
- Notify routes other than `log`: not planned (ADR-0014). A notification to a phone or by email is a `plugin_action` step.
- Persistence of engine state: a restart re-reads baselines, and `for` timers start again. (The dashboard's run history is kept across restarts; the engine's own traces are not.)
- Checking a plugin action when a rule is loaded or run: it is checked by `validate`, `apply` and `rollback` against the other plugin's Actions.xml (ADR-0014), not at load or run time, and prop values are never checked.
- A watched device or variable being deleted: nothing notices, and the automation simply stops seeing changes.
