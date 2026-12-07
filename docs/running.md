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
the loop publishes; see [agent-actions.md](agent-actions.md).) Every pass (five a second) it takes the time once,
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
  due point of an `every` item), as long as both versions are enabled; a changed item is seeded afresh. A reload
  of a disabled or runaway-stopped version keeps nothing, and it clears a runaway stop.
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
| `automations` | per loaded automation: `file`, `enabled`, the engine's `summary` (kept and dropped trace counts, the last problem, whether it is tripped) and its last 10 traces. An entry that could not be built is `{"error": ...}` and the others are still written |
| `failed_files` | files that failed to load: `file`, `since`, and the `problems` with their path in the spec |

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

## Not built yet

- Actions an AI agent can call to write, delete or enable an automation (the read-only ones, including the
  `explain` dry run, exist: see [agent-actions.md](agent-actions.md)).
- Approval of new or changed automations before they act.
- The device safety policy (a deny list for locks, doors, alarms).
- Notify routes other than `log`.
- Automations as Indigo devices, with their own states.
- Persistence of engine state: a restart re-reads baselines, and `for` timers start again.
- Checking that a plugin action id exists (only the plugin is checked).
- A watched device or variable being deleted: nothing notices, and the automation simply stops seeing changes.
