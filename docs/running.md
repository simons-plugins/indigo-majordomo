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

## How a file is picked up

The folder is rescanned every 5 seconds, by modification time and size.

- **New file**: validated, then loaded. The first values it watches are read and
  become its baseline, so nothing fires merely because the plugin started.
- **Changed file**: validated again and reloaded. Only that automation reloads.
  Reloading starts it from fresh state and clears a runaway stop.
- **Unchanged file**: never reloaded.
- **Deleted file**: its automation is removed.
- **Changed to an invalid file**: the old automation is removed and the log
  says so. An old version the author believes was replaced never keeps running.
- **File that cannot be read** (half written, permissions): logged once, tried
  again on the next scan, and never treated as a deletion. The version already
  loaded keeps running.

A file with problems is not loaded. Every problem is logged once per version of
the file, with its path in the spec and a message. Names in references are not
checked at load.

If a problem is only "could not be checked" (Indigo failed to answer a lookup,
or a plugin a step uses is not enabled yet), the file is retried on every scan
without logging again, and loads when the check can be made. If the outcome
changes, it is logged again.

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

`tripped` and `engine_error` mean an automation stopped or the engine itself
failed; look at them first.

`log` steps and `notify` steps (route `log`) write to the Indigo event log.

## status.json

`status.json` sits next to the `automations` folder. It is rewritten (atomically,
at most every 5 seconds) when something in it changes. It holds, for each loaded
automation, its file name, whether it is enabled, the engine's `summary` (kept
and dropped trace counts, the last problem, whether it is tripped) and its
recent traces; and a list of files that failed to load with their problems.

## Not built yet

- Actions an AI agent can call to write, validate, dry-run or explain an automation.
- Approval of new or changed automations before they act.
- The device safety policy (a deny list for locks, doors, alarms).
- Notify routes other than `log`.
- Automations as Indigo devices, with their own states.
- Persistence of engine state: a restart re-reads baselines, and `for` timers start again.
- Checking that a plugin action id exists (only the plugin is checked).
