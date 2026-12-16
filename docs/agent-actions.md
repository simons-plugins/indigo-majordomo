# Agent actions

Eleven plugin actions let an AI agent, or any other plugin, discover what Majordomo has loaded, check a spec
before it writes one, dry-run an automation, see the earlier versions the plugin has kept of it, save, delete or
roll back one, and remove the Indigo device of a rule that was deleted. Seven are read-only. `apply`, `delete` and
`rollback` write or remove one spec file in the automations folder (nothing else), and `remove_devices` deletes the
Indigo device of a rule whose file is gone; none commands a device. There is no `enable` action and none is
planned: a rule is switched on and off through its Indigo device, which is its only switch, and neither `apply` nor
`rollback` switches a rule on.

## Calling them

Another plugin calls them with Indigo's cross-plugin call:

```python
plugin = indigo.server.getPlugin("com.simons-plugins.indigo-majordomo")
reply = plugin.executeAction("list", props={}, waitUntilDone=True)
reply = plugin.executeAction("get", props={"id": "porch-light"}, waitUntilDone=True)
```

A generic MCP bridge that lists and executes plugin actions can reach them the same way. The actions are declared
with `uiPath="hidden"`, so they do not appear in the Mac client's action menus. The help text an agent reads
(through such a bridge's action listing) is the label field in each action's `ConfigUI`.

`waitUntilDone` must be true to get the reply back. A prop name that is not exactly right is silently dropped by
Indigo, so an action tells you which props it received when one is missing.

## Reply shape

Every reply is one dictionary with the same two keys first:

| Key | Meaning |
|---|---|
| `ok` | `true` when the call was answered. `false` when the call itself was wrong or could not be answered. |
| `error` | Empty when `ok`. Otherwise one message saying what to change in the call, or what is not ready. |

The keys of the action follow, and they are always all present (empty when `ok` is false). Rules that hold at
every depth, because Indigo turns a returned dictionary into XML and a key that is not a valid XML name (an
automation id such as `123`, say) makes the caller hang for about five minutes:

- Keys are fixed and letters only (`lastProblem`, never `last_problem`). Automation ids, file names and other
  user text are always values, in lists of objects, never keys.
- Content shaped by the user (a spec, a trace) is JSON text inside one fixed key (`specJson`, `tracesJson`).
- Characters XML cannot hold are replaced with U+FFFD.
- Before a reply leaves, it is checked for all of the above; one that fails the check becomes `ok: false` with
  `internal error`, so a plugin bug cannot hang the caller.

An unknown id, a missing prop, a bad `limit` or JSON that does not parse is `ok: false`. A call is never
answered with an empty success.

## Where the answers come from

The plugin's loop is the only code that calls the engine and the spec file store. It publishes an immutable
snapshot at least once a second, and at once when an automation loads or goes or a plugin problem appears or
clears (an event that only adds a trace waits for the next second, so a trace can be about a second old). `list`,
`get` and `traces` read that snapshot. `snapshotAt` says when it was built, and `stale` is `true` if it is more
than 30 seconds old, which means the loop has stopped refreshing it. `startedAt` is when the plugin started.

These three actions never answer an empty success while the plugin is not ready:

- Until the first snapshot exists (the plugin is still starting) they answer `ok: false` saying so.
- A new plugin sees the files on its first scan and loads them on the second, about 5 seconds later. Until a scan
  has processed every file seen since start, they answer `ok: false` with `still loading N files; try again in a
  few seconds`. After that first complete scan a file that is new or being edited does not fail the call: it is
  listed in `pendingFiles`. (A file that keeps changing and never settles does not hold the first scan open; it
  is reported as a problem.)
- `list` with an automations folder that cannot be listed and nothing loaded is `ok: false`, naming the folder
  error.

`explain` with an `id` answers the same way (not ready is `ok: false`); with a `spec` it needs no loaded automation.
`validate` and `spec_reference` do not use the snapshot (`validate` uses it only to say whether an id is loaded).

## `spec_reference`

No props. Read this first. Returns the spec format ([spec-reference.md](spec-reference.md)) as Markdown.

Keys: `format` (`"markdown"`), `text`, `pluginVersion`.

The text is the copy shipped inside the plugin bundle. The source is `docs/spec-reference.md`; a test fails if
the two differ, so after editing the docs copy it over `Majordomo.indigoPlugin/Contents/Server Plugin/spec-reference.md`.

```json
{"ok": true, "error": "", "format": "markdown", "text": "# Spec reference\n\nThe format of one automation file...",
 "pluginVersion": "2026.2.0"}
```

## `list`

No props. Keys:

| Key | Meaning |
|---|---|
| `snapshotAt`, `stale`, `pluginVersion` | when the snapshot was built (with a UTC offset), whether it is old, the plugin version |
| `folder`, `folderError` | the automations folder, and why it cannot be listed (empty when it can) |
| `startedAt` | when the plugin started (with a UTC offset) |
| `droppedEvents` | updates dropped because the event queue overflowed since the plugin started |
| `count`, `automations` | every loaded automation, see below |
| `pendingFileCount`, `pendingFiles` | files whose current version has not been processed yet (new, edited, or still changing): `file`. An automation whose file is being edited stays listed with its old version meanwhile |
| `failedFileCount`, `failedFiles` | files that did not load: `file`, `since`, and `problems` (`path`, `kind`, `message`) |
| `ignoredFiles` | files not loaded for a reason other than a problem in the spec: `file`, `reason` |
| `problemCount`, `problems` | the plugin's current persistent problems: `key`, `message`, `since`, `count` |

Each automation: `id`, `name`, `file`, `loadedAt` (when this automation's trace history began: a
replaced version keeps its history, but a file that stopped loading and loaded again starts a new one), `error` (empty unless that entry could not be read just now;
the others are still listed), and the summary: `tripped` (the runaway breaker stopped it), `kept` (traces
kept), `dropped` (a list of `outcome`, `count` for traces that fell off), `lastProblem` and `lastTrace`, each an
object with `outcome`, `detail`, `when` (all empty when there is none; `when` is naive local time).

Each automation also carries the one answer to "is this rule running", which is what the engine is doing (see
[running.md](running.md#the-model)): `switch` is `on` (the device is on and the rule runs), `off` (a person switched it
off), `waiting` (the plugin switched it off, or made it off, and nobody has switched it on since), `problem` (the spec file
is gone or does not load or could not be checked, the device is missing, disabled or could not be looked up, or the
runaway breaker stopped the rule), `on_no_device` (the rule **runs** but has no device yet, because it was running when
devices arrived and making its device is being retried) or `none` (it has no device and does not run). `deviceId` is
0 when there is none. `summaryLine` is one plain-English line made by fixed code, such as
`At 09:00 on weekdays: turn off Kitchen lights and Hall lights.` It is at most 200 characters; when a rule is too long it
is the part that says when that is cut (ending in `...`), and the steps, which are what a person approves, are kept:
steps that control something are always shown, repeated log and notify steps are collapsed (`write to the log (14
times)`; only between two delays, and a delay is never merged: it stays where it is), a step that runs another plugin's
action ends with `with N settings` when it carries any (the count, not the values: the line is at most 200 characters; `sentence` and `explain` list them), and any steps still left out are counted (`and 3 more steps`). A rule runs only when `switch` is `on` or
`on_no_device`: the device is its only on/off, and the spec has no `enabled` key. (In `get` the object called `summary` is the trace summary, so
the line has its own key, `summaryLine`.)
In `summaryLine` a step that runs another plugin's action always carries the ids, so the line is stable and can be
checked: `run action sendNote of plugin com.example.messenger`. (The dashboard page and new run records use display names
instead; the same is true of the device's summary state and description, which carry ids.)

```json
{"ok": true, "error": "", "snapshotAt": "2026-12-07T12:00:11+00:00", "stale": false, "pluginVersion": "2026.2.0",
 "startedAt": "2026-12-07T12:00:00+00:00",
 "folder": ".../Preferences/Plugins/com.simons-plugins.indigo-majordomo/automations", "folderError": "",
 "droppedEvents": 0, "count": 1, "pendingFileCount": 0, "pendingFiles": [],
 "automations": [{"id": "123", "name": "Demo", "file": "123.json",
                  "loadedAt": "2026-12-07T12:00:05+00:00", "error": "", "tripped": false,
                  "kept": 1, "dropped": [],
                  "lastProblem": {"outcome": "", "detail": "", "when": ""},
                  "lastTrace": {"outcome": "ran", "detail": "", "when": "2026-12-07T12:00:10"}}],
 "failedFileCount": 0, "failedFiles": [], "ignoredFiles": [], "problemCount": 0, "problems": []}
```

While the plugin is still loading its files, the same call is:

```json
{"ok": false, "error": "still loading 2 files; try again in a few seconds. This is not an empty list of automations",
 "snapshotAt": "", "count": 0, "automations": [], "...": "every other key empty"}
```

## `get`

Prop `id` (required): an automation id from `list`. Keys: `snapshotAt`, `startedAt`, `stale`, `id`, `name`,
`file`, `loadedAt`, `switch`, `deviceId` and `summaryLine` (as in `list`), `summary` (the same object as in
`list`, without `id`, `name`, `file`, `error`) and `specJson`, the text of the file as it was loaded.

```json
{"ok": true, "error": "", "snapshotAt": "2026-12-07T12:00:11+00:00", "startedAt": "2026-12-07T12:00:00+00:00",
 "stale": false, "id": "123", "name": "Demo", "file": "123.json",
 "loadedAt": "2026-12-07T12:00:05+00:00",
 "summary": {"tripped": false, "kept": 1, "dropped": [],
             "lastProblem": {"outcome": "", "detail": "", "when": ""},
             "lastTrace": {"outcome": "ran", "detail": "", "when": "2026-12-07T12:00:10"}},
 "specJson": "{\"id\": \"123\", \"name\": \"Demo\", \"when\": [...], \"then\": [{\"log\": \"ran\"}]}"}
```

An id that is not loaded is `ok: false` and the message lists the loaded ids:
`no automation with id 'nope' is loaded. Loaded ids: 123. Call the list action for the current ids.`

## `traces`

Props: `id` (required), `limit` (optional whole number from 1 to 50, default 10; anything else is refused, not
clamped; a `limit` text longer than 3 characters is refused). Keys: `snapshotAt`, `startedAt`, `stale`, `id`,
`loadedAt`, `total` (traces kept), `returned`, and `tracesJson`, a JSON array of traces, newest first. A trace has
the fields described in [engine.md](engine.md). An automation that has not fired since `loadedAt` returns `"[]"`
with `total` 0 and `ok: true`: that is a true answer, but it says nothing about firings before `loadedAt` or
before `startedAt` (traces are not kept across a plugin restart).

In a trace's `conditions` tree, each device-state and variable check carries `subject` (such as
`Dishwasher Connect (1717661374) state operationState`, or `variable Mode (5)`), `op` (`equals`, `above`, `below`,
`at_least` or `at_most`), `target` (the value it is compared with) and `observed` (the value read). `observed` is
absent when the value could not be read; the node's `verdict` is then `unknown` and `reason` says why, so an absent
`observed` is never a value. `subject`, `op` and `target` were added in 2026.13.0; `observed` was there before, and a
trace from a plugin of an earlier version has no `subject`, `op` or `target`.

A calendar check also carries `calendar` (the spec's own object), `parts` (a list of `name` and `ok` for each part that
was given), `date` (the day it judged) and `weekday`. A sun check carries `want` (`up` or `down`) and, when the sun times
could be read, `observed`: `before sunrise`, `daytime` or `after sunset`. A time window carries the `after` and `before`
it was given and `observed`, the time of day it judged, as `HH:MM`. A device or variable check also carries `name`
(the name without its id) and, for a device, `state`. These were added in 2026.14.0, for the plain words on the
dashboard; a trace from an earlier version lacks them.

```json
{"ok": true, "error": "", "snapshotAt": "2026-12-07T12:00:11+00:00", "startedAt": "2026-12-07T12:00:00+00:00",
 "stale": false, "id": "123", "loadedAt": "2026-12-07T12:00:05+00:00", "total": 1, "returned": 1, "tracesJson": "[{\"automation_id\": \"123\", \"when\": \"2026-12-07T12:00:10\", ... \"outcome\": \"ran\"}]"}
```

## `validate`

Prop `spec` (required): the whole automation spec as JSON text (one string, not an object). It checks the
structure, then, only if the structure is valid, every device, variable, action group, plugin and notify route
the spec names against Indigo, including that names match and that a device has the state it is watched for or
can do what a step asks. A spec over 256 KB of text is refused. Each distinct lookup is made once per call.
For a plugin action step it also reads the other plugin's own `Actions.xml` (ADR-0014; only for a plugin that is
installed and enabled). Keys:

| Key | Meaning |
|---|---|
| `valid` | no problem found. Read it with `notChecked` |
| `referencesChecked` | false when the structure was already invalid, so no reference was looked at |
| `problemCount`, `problems` | each `path`, `kind`, `message` |
| `warnings` | each `path`, `kind`, `message`, like a problem, but never blocking and never changing `valid`, `ok`, `written` or `sentence`. Kind `unknown_prop` (path `then[i].plugin_action.props.<name>`): the prop is not one of the input fields the action declares, and the action declares at least one (a plugin may read a prop it does not declare, or set its fields at run time, so this can be a false alarm); kind `needs_device` (path `then[i].plugin_action`): the action is set up on a device (it has a `deviceFilter`) and the step names none. At most 20 are listed; with more, a last item of kind `more_warnings` at path `then` says how many were left out. Always present, `[]` when there is none. Warnings are advice: the rule may already be running when they are read. When there is one on a success the `note` starts with a sentence giving the true count and telling you to read them and tell the person |
| `notChecked` | what was not checked, each `path` and `reason`: a plugin action's `action_id` when the other plugin's Actions.xml could not be read or lists no actions (the reason says why), or when the plugin itself did not pass; its `props` (always: the values, and which fields the action needs, are never checked, because Indigo's files do not say; and the names, when the file could not be read or the action declares no fields), and that its `device` suits the plugin's action; `(document)` when no reference was checked at all; `id` when it could not be told whether the id is already loaded |
| `replaces` | an automation with this id is loaded, so saving this spec would replace it. False when the id is not valid, or when that cannot be known yet (then `notChecked` says so) |
| `fileName` | the name the spec must be saved under, `<id>.json`; empty when the id is not valid |
| `sentence` | the plugin's own sentence for what the rule does, the one the dashboard page leads with, kept to 1000 characters as the page keeps it (steps that control something first, the rest counted as `and N more steps`), for example `When variable v changes, it will run "Send Note" (Messenger) with settings (title 'Dryer', message 'Done').` A plugin action step lists its settings by name and value, in brackets and in the spec's order (a value is cut at 120 characters, and a long list ends `and N more settings`). It names things as a person knows them (a plugin action by its display names), where `summaryLine` keeps stable ids. **Filled only when `valid` is true**; empty whenever there is a problem of any kind (structure, a reference, a name that differs), and when the spec cannot be described (see `note`). `validate` does not apply the device policy, so a spec that `apply` would refuse as a lock still gets its sentence here |
| `note` | empty when `valid` is false. When `valid` is true and `sentence` is filled: `Show the person `sentence` exactly as given: do not paraphrase it, and do not switch the rule on unless they ask.` When `valid` is true and `sentence` is empty: `The plugin could not put this rule into words (details in the Indigo event log). Do not describe it yourself: tell the person, and have them read the rule on the page or with `explain` before it is switched on.` Either begins, when `warnings` is not empty, with `N warnings in `warnings`: the plugin could not confirm something about a plugin action step. Read them and tell the person; the rule may already be running.` (`1 warning ... Read it ...` for one; N is the true total, even when the list is capped) |

An `action_id` that a cleanly read Actions.xml does not list is a problem of kind `not_found` at
`then[i].plugin_action.action_id`; the message names the plugin and the closest ids it lists (or up to ten of them
and how many more), each quoted exactly, and says when a listed id differs only in spaces or in upper and lower case.
A separator (an `<Action>` with neither a `Name` nor a `CallbackMethod`) is not an action: it is never listed, never
suggested and a step naming it is refused. A file that could not be read (no folder, missing, over 256 KB, not XML, with a DOCTYPE or
entity, outside the plugin's folder) is never "not found": it is a `notChecked` entry. The file is the one on disk,
which may differ from what a running plugin accepts until it restarts.

A lookup that fails is a problem of kind `lookup_failed`, never a pass: it says nothing about whether the thing
exists. If the reference checker itself fails in an unexpected way the reply is `valid: false` with a
`lookup_failed` problem, not an error and not a pass. JSON that does not parse is `ok: false` (fix the text and
call again). `validate` loads nothing, saves nothing and commands nothing. It does not check that the id is
unused by a different file, so use `replaces` and `list` before saving. It does not apply the device policy: `valid` says
a spec is well formed, not that `apply` would take it (see [`apply`](#apply)).

A spec with a plugin action, valid, with what it did not check:

```json
{"ok": true, "error": "", "valid": true, "referencesChecked": true, "replaces": false, "fileName": "fresh.json",
 "problemCount": 0, "problems": [],
 "warnings": [{"path": "then[1].plugin_action.props.titel", "kind": "unknown_prop",
               "message": "prop 'titel' is not one of the fields action 'sendNote' declares. The closest is 'title'. It declares: 'title', 'message'. A plugin ignores a prop it does not read, so check the spelling; it is a warning because a plugin may read a prop it does not declare"}],
 "sentence": "When variable v changes, it will write to the log and run \"Send Note\" (Messenger) with settings (titel 'x').",
 "note": "1 warning in `warnings`: the plugin could not confirm something about a plugin action step. Read it and tell the person; the rule may already be running. Show the person `sentence` exactly as given: do not paraphrase it, and do not switch the rule on unless they ask.",
 "notChecked": [{"path": "then[1].plugin_action.props",
                 "reason": "the values of a plugin action's props, and which of its fields it needs, are not checked: Indigo's files do not say"}]}
```

```json
{"ok": true, "error": "", "valid": false, "referencesChecked": true, "replaces": false, "fileName": "fresh.json",
 "problemCount": 1, "warnings": [],
 "notChecked": [],
 "problems": [{"path": "when[0].variable", "kind": "not_found",
               "message": "no variable with id 77 exists in Indigo; look up the right id for 'v' (it may be unpublished or deleted)"}]}
```

## `explain`

A dry run: what would this automation do, now or at another time, and with the values it reads or values you
assume. It acts on nothing: no device is commanded, no step runs, no log line or notification is written, and the
engine, its traces and the stored automations are not touched.

Props, all text. Exactly one of `id` and `spec`:

| Prop | Meaning |
|---|---|
| `id` | a loaded automation, as listed by `list` |
| `spec` | the JSON text of a spec that is not loaded, with the same 256 KB limit and the same checks as `validate` (structure, then every reference). A spec with a problem is `ok: false` with `problemCount` and `problems` filled in and nothing else: there is never a partial explanation |
| `at` | optional hypothetical local time: `YYYY-MM-DDTHH:MM[:SS]` (a space may replace the `T`; an offset or `Z` is converted to local time), or `HH:MM` for that time today. Default: the plugin's clock now. A local time that does not exist (the hour skipped when clocks go forward) is refused; one that happens twice (when clocks go back) is taken as its first occurrence. An offset is at most `+-23:59`. A date alone, or anything else, is refused. **`at` moves only the clock.** Device and variable values not given in `assume` are still read now, not as they will be at `at`: when `at` is given and any such value was used, `summary` and a `notChecked` entry (path `at`) say so |
| `assume` | optional JSON text of values that replace live reads (below) |

`assume` mirrors how a spec names things. The id is authoritative; a `name` is accepted but never checked.
Device values are text, a finite number or true/false; variable values must be text, because Indigo variables
hold text (write `"5"`, not `5`). At most 64 KB and 200 values; an unknown key, a duplicate or a bad value is
refused with its path. Two more refusals, both `ok: false` naming each assumption by its path (`assume.devices[0]`):
an assumption the automation never reads (usually a wrong id or state name; `unusedAssumptions` lists them in the
failed reply and is empty otherwise), and a value of another kind (boolean, number or text) than the value the
device reads now, which would give a confident answer about a value the device never has. If the live value cannot
be read the assumption is accepted and `notChecked` says its kind could not be checked:

```json
{"devices": [{"device": {"id": 5, "name": "Porch light"}, "state": "onState", "value": true}],
 "variables": [{"variable": {"id": 9, "name": "house_mode"}, "value": "home"}]}
```

Keys of the reply, after `ok` and `error` (all always present):

| Key | Meaning |
|---|---|
| `snapshotAt`, `startedAt`, `stale` | as in `get`; empty for a `spec`, which is not read from the snapshot |
| `source` | `loaded` (an `id`) or `spec` |
| `id`, `name`, `tripped` | the automation. `tripped` is only known for a loaded one |
| `switch`, `summaryLine` | the state of the rule's device (as in `list`; empty for a `spec` that is not loaded, which has no device yet) and its one-line summary |
| `at`, `atAssumed` | the time used, and whether it came from the `at` prop |
| `verdict` | the `if` tree as the engine evaluates it: `true`, `false` or `unknown` |
| `wouldAct` | true only when the verdict is `true` and the automation is not tripped, and (for a loaded one) its device is on. Unknown is never true |
| `outcome` | `would_run`, `conditions_false`, `conditions_unknown`, `tripped`, or for a loaded rule whose device is not on `switched_off`, `waiting`, `problem` or `no_device` (no device and not running; a rule with `switch` `on_no_device` is running, so its outcome is the conditions' and the summary says it has no device yet). The conditions are still evaluated and `verdict` says what they would be; a rule that is not on does not run whatever they say, and its time clauses give no `nextFire` |
| `summary` | the answer as a sentence. It also says when device and variable values are as read now while `at` was given, and when the snapshot that `switch` and `tripped` came from is stale |
| `whenJson` | JSON text, a list with one object per `when` item (below) |
| `conditionsJson` | JSON text, the `if` tree (calendar nodes: see below the table): each node has `path` (`if[1].any[0]`; the `not` built from `unless` is at `unless` and its items at `unless[0]`, `unless[1]`, ...), `kind`, `verdict`, `detail`, `observed` (the value read), `reason` (why it is unknown) and `source` (`live`, `assumed`, `unreadable`, `clock`, or `sun_times` for a `sun` condition or a window with a sunrise or sunset end, which becomes `unreadable` when the sun times could not be read); groups have `children`. An empty `if` is true |
| `stepsJson` | JSON text, the `then` steps in order: `index`, `kind`, `description` and `wouldRun`. They are described, never run. A plugin action step keeps its plugin id and action id and adds the display names in brackets when known: `ask plugin 'com.example.messenger' [Messenger] to run its action 'sendNote' ["Send Note"] ...` |
| `inputs` | every value read (a value longer than 500 characters of JSON is cut and ends with `...[truncated: ...]`, in `whenJson`, `conditionsJson` and `valueJson` alike; the comparison itself used the whole value): `kind` (`device`, `variable` or `sun`), `id` (0 for `sun`), `name` (for `sun`, the date the times are for), `state`, `source` (`live`, `assumed` or `unreadable`), `valueJson` (empty when unreadable) and `reason` (why it could not be read) |
| `unusedAssumptions` | always empty when `ok`: an assumption nothing reads fails the call, and the failed reply lists them here |
| `problemCount`, `problems` | only when a `spec` is refused: `path`, `kind`, `message` |
| `warnings` | for a `spec`, as in `validate` (a wrong `action_id` refuses the explain as it refuses a validate; a misspelt prop is a warning, so a dry run that says `wouldAct` may still carry one). `[]` for a loaded rule (`id`), which is not reviewed, and on every failure with nothing to report. `explain` has no `note`, so read this key |
| `notChecked` | what explain did not look at, each `path` and `reason`: whether a run is already in progress (what `mode` would do), whether a step would succeed in Indigo, whether a spec that is not loaded is tripped, and what `validate` skips. Always present: path `when` (each `when` item's engine state: its baseline, a hold being timed, time occurrences already handled; explain does not read it, so whether a change would fire a trigger depends on it) and path `runaway` (the breaker could stop a run that `wouldAct` reports) |

A `calendar` node in `conditionsJson` has `kind` `calendar`, `source` `clock`, `observed` such as `sat 2026-12-12`
(the weekday and date it judged) and a `detail` with a yes or no for each part. In `explain` it follows `at`: it
answers "if something fired at `at`", so the date is `at`'s.

Each `whenJson` item has `index`, `kind`, `edgeTriggered` (always true) and `watches`, then by kind:

- `device` and `variable`: `comparison`, `target`, `forDuration`, `source`, `value` (what it reads, or the assumed
  value), `reason`, `holdsNow` (`true`, `false`, `unknown`, or `not applicable` for `changes`), `fires` and
  sometimes `note`.
- `time`: `nextFire`, the next time after `at` it would fire, and `fires`. `nextFire` is always the next
  occurrence of the time, whatever the conditions say. `nextCalendarFire` is the next occurrence on a date where the
  `calendar` conditions in `if` that must all hold (the top level, and plain `all` groups) would hold, looking at
  most 366 days ahead, with `nextCalendarFireReason`. The occurrence's own date is what counts, which is also how the
  engine judges a time firing's calendar conditions. It is empty, with a reason, when there is no calendar
  condition, when one sits inside `any` or `not` (not worked out; `nextFire` still stands), when the rule is
  not switched on or is tripped, when sun times cannot be read for a day that could match, or as `none in the next 366 days
  after <date>; it may hold later`, which is not "never" (never-holding items are refused when validated). Only
  calendar conditions are considered. When `if` has other conditions the reason says the date allows for the calendar
  only and the others are judged when it fires. `nextFire` is empty, with a `reason`,
  when the rule is not switched on or is tripped, and when sunrise or sunset cannot be read for a day that could still
  hold the next time (a past day that cannot be read is skipped; explain never guesses past one that could matter).
- `interval`: `nextFire` is always empty. Where an interval is in its cycle is engine state, which explain does not
  read, so it gives no time rather than an invented one.

**A trigger is edge based.** A `when` item fires when a value changes or crosses its comparison, not because the
value is at some level, and the engine takes its baselines at load. So explain never says a state or variable
trigger would fire now. `holdsNow` says whether the comparison is satisfied at the moment, and `fires` says what
change would fire it: for `above 50`, "the value crossing from at or below 50 to above 50". If it already holds
(and has no `for`), `note` says it will not fire until it stops holding and holds again. With a `for` hold the
engine starts timing when the value starts to hold and fires when the hold ends with no further change, so a value
that already holds may already be being timed: `note` says so, and explain cannot tell, because that is engine
state it does not read (see `notChecked`, path `when`). The `verdict` is about the conditions only:
it answers "if something fired at `at`, would the automation act?", and `whenJson` answers what would fire it.

A device that cannot be read (missing, disabled, in an error state, without that state, or a lookup that failed)
is `unreadable` in `inputs` and `unknown` in the tree, never false, and the automation would not act. A lookup
that failed in Indigo is reported as such in `reason`, not as a missing object.

A worked example: a spec that is not loaded, asked about 17:00 with the house mode assumed to be `home`
(`whenJson`, `conditionsJson` and `stepsJson` are shown decoded and shortened):

```json
{"ok": true, "error": "", "snapshotAt": "", "startedAt": "", "stale": false, "source": "spec",
 "id": "porch-evening", "name": "Porch light in the evening", "tripped": false,
 "at": "2026-12-07T17:00:00", "atAssumed": true, "verdict": "true", "wouldAct": true, "outcome": "would_run",
 "summary": "If one of its when clauses fired at 2026-12-07T17:00:00, its conditions would be true, so its 2 steps would run, in order. That is about the conditions only: whenJson says what would fire each when clause.",
 "whenJson": [{"index": 0, "kind": "device", "edgeTriggered": true, "watches": "device Porch light (5) state onState",
               "comparison": "becomes", "target": true, "source": "live", "value": false, "holdsNow": "false",
               "fires": "fires on the value changing from something other than true to true; the value being at some level does not fire it"},
              {"index": 1, "kind": "time", "watches": "the time of day sunset-20m", "nextFire": "2026-12-08T15:40:00", "...": "..."}],
 "conditionsJson": {"path": "if", "kind": "all", "verdict": "true", "children": [
   {"path": "if[0]", "kind": "variable", "verdict": "true", "detail": "variable house_mode (9) equals 'home'",
    "observed": "home", "source": "assumed"},
   {"path": "if[1]", "kind": "window", "verdict": "true", "detail": "after sunset-20m before 23:00", "source": "clock"}]},
 "stepsJson": [{"index": 0, "kind": "brightness", "description": "set the brightness of device 'Porch light' (5) to 60", "wouldRun": true},
               {"index": 1, "kind": "log", "description": "write 'porch on' to the Indigo event log", "wouldRun": true}],
 "inputs": [{"kind": "device", "id": 5, "name": "Porch light", "state": "onState", "source": "live", "valueJson": "false", "reason": ""},
            {"kind": "variable", "id": 9, "name": "house_mode", "state": "", "source": "assumed", "valueJson": "\"home\"", "reason": ""}],
 "unusedAssumptions": [], "problemCount": 0, "problems": [], "warnings": [],
 "notChecked": [{"path": "mode", "reason": "whether a run of this automation is already in progress, which its mode (skip, restart, queue) would act on"}]}
```

(In the real reply the three `...Json` keys are strings, and `inputs` also lists the sun times that were read.)

## `versions`

The plugin keeps the last 20 versions of each automation's spec, saved whenever a new text loads (so a file edited by
hand is versioned too), and keeps them after the automation is deleted ([ADR-0007](adr/0007-spec-versions-are-kept-by-the-plugin-as-plain-files.md),
[running.md](running.md#kept-versions)). This action shows them. It works for an automation that is not loaded, which is
how a deleted one is found again. Versions saved before 2026.9.0 hold the text as it was loaded, so they may contain an
`enabled` line (the spec format no longer has that key): one put back as it stands will not load until the line is removed.

Props: `id` (required: a loaded automation, or the id of a deleted one) and `number` (optional whole number of 1 or
more: also return that version's text). An `id` that is not a valid automation id is refused before anything is read.
An id that is not loaded and has no kept versions is `ok: false`, never an empty list. Keys, after `ok` and `error`:

| Key | Meaning |
|---|---|
| `snapshotAt`, `startedAt`, `stale` | as in `get` |
| `id`, `loaded` | the id, and whether an automation with it is loaded now |
| `count`, `versions` | the kept, readable versions, newest first: `number`, `savedAt` (with a UTC offset), `source` (`file` for an edit found in the folder, `apply` for one an agent saved, `rollback` for one an agent restored), `reason` (one line, often empty), `size` (bytes of spec text) and `current` (true for the newest version whose text is the loaded one) |
| `currentNumber` | the `number` that is `current`, or 0 when none is: the rule is not loaded, or the loaded text is not among the readable versions (it is newer and not saved yet, or it may be one of the unreadable files; `note` says which is known) |
| `unreadableCount`, `unreadable` | version files that could not be read, each `file` and `reason`. They are never deleted or pruned, so they are reported, not hidden |
| `note` | empty, or what to know: the automation is not loaded, or no version has been saved yet and why, or a newer text was not kept (a save that failed is retried every 5 seconds and shows here, and in `list` under `problems`), or old versions could not be removed |
| `number`, `specJson` | with the `number` prop: that number and the version's spec text, as in `get`; otherwise 0 and empty |

An automation whose snapshot entry could not be read just now is `ok: false` (try again), as in `get`. A loaded automation with no version yet is `ok: true` with `count` 0 and a `note`; it is not a sign that it never
changed. A `number` that is not kept is `ok: false` and names the numbers that are.

```json
{"ok": true, "error": "", "snapshotAt": "2026-12-08T12:00:11+00:00", "startedAt": "2026-12-08T12:00:00+00:00",
 "stale": false, "id": "porch-light", "loaded": true, "currentNumber": 2, "count": 2,
 "versions": [{"number": 2, "savedAt": "2026-12-08T11:58:00+00:00", "source": "file", "reason": "", "size": 412, "current": true},
              {"number": 1, "savedAt": "2026-12-07T09:00:00+00:00", "source": "file", "reason": "", "size": 398, "current": false}],
 "unreadableCount": 0, "unreadable": [], "note": "", "number": 0, "specJson": ""}
```

## `apply`

Saves an automation. Props: `spec` (required: the whole spec as JSON text, one string, at most 256 KB) and `reason`
(optional: one line of at most 200 characters, kept with the saved version). It runs, in this order:

1. Every check `validate` makes, by the same code: the structure, then every device, variable, action group, plugin and
   notify route the spec names, including that names match, and each plugin action step against the other plugin's
   own Actions.xml (ADR-0014).
2. The device policy ([ADR-0009](adr/0009-device-policy-at-the-apply-boundary.md), [running.md](running.md#the-device-policy)):
   the spec is refused if a step runs an action of a denied plugin (whether or not it names a device, and whatever the
   exempt list says), or controls a lock, a garage or door controller, a device flagged `MCPMustConfirm`, a device
   of a denied plugin (the Texecom alarm plugin by default) or a denied device id, unless that id is exempted in the
   plugin's settings. A device that cannot be read is refused, never allowed. The policy is checked here and nowhere else:
   `validate` does not apply it, and a file put in the folder by hand is not checked.
3. Only if both pass, the file is written: a temporary file beside it, then `os.replace`. A rule that already exists is
   written to its own file; a new one to `<id>.json`. Only that file changes, so only that automation reloads, through
   the same scan and checks as a hand edit. The version the loop then keeps is marked `source: apply` with the reason.

If anything fails, nothing is written, the reply is `ok: false` and says what to fix, and `problems` has the same shape
as in `validate` (`path`, `kind`, `message`). A policy refusal has kind `policy_denied` (a device that is denied: the
message names the device and each reason) or `policy_unreadable` (a device the policy could not check). A call that
cannot be answered at all (JSON that does not parse, a policy setting that cannot be read, a plugin that has not loaded
its files yet, a folder that is gone, a file that could not be written) is `ok: false` and says why and that nothing was
written or changed.

**It does not switch the rule on.** The plugin's settings for new and changed automations decide whether the rule
starts on, off or waiting ([ADR-0004](adr/0004-each-automation-is-an-indigo-device-with-a-soft-gate.md)), and a person
switches it on from its Indigo device. Because the loop loads the file a few seconds after the write, the reply cannot
say whether it loaded or what its switch will be: `switch` is always empty, and `note` says it is not known yet. Call
`list` or `get` after about 10 seconds: the rule is in `automations` with its `switch`, or its file is in `failedFiles`
with the problems that stopped it.

Keys, after `ok` and `error` (always all present):

| Key | Meaning |
|---|---|
| `id`, `file` | the automation id and the file name, `<id>.json` |
| `written` | true when the file was written. False when nothing was written: a failure, or the text was identical to what is loaded and the file on disk, read just now, holds exactly that text (the snapshot is not trusted for this: a revert straight after another apply is written), which `note` says |
| `replaced` | an automation with this id was loaded, so its file was replaced |
| `overwroteUnloaded` | the file `<id>.json` was on disk and had not loaded (failing, waiting to be processed, or a hand edit over a loaded rule) and was replaced. No version of that text was kept; `note` says so. Allowed, so that an agent can repair its own failed apply |
| `valid`, `referencesChecked`, `problemCount`, `problems`, `warnings` | as in `validate`, plus the policy problems. A warning never stops the write; on a success with one, `note` ends with the sentence about `warnings` given under `validate` |
| `notChecked` | as in `validate`, plus what the policy could not look at: an action group step (path `then[i].action_group`: its contents cannot be inspected, so it may control a denied device); every action step of another plugin that names no device (path `then[i].plugin_action`: the policy does not know what it controls); and the props of one that names a device (a device id inside them is not inspected) |
| `switch` | always empty: not known when the reply is made |
| `sentence` | the plugin's own sentence for the spec, as in `validate` (display names, kept to 1000 characters). **Filled only on a success**, including the identical-text no-op; empty on every refusal and failure (structure, a reference, a name, the device policy, a stale snapshot, a write that failed), and when the spec cannot be described |
| `note` | what happened and what to do next. On a success it ends with `Show the person `sentence` exactly as given: do not paraphrase it, and do not switch the rule on unless they ask.`, or, when `sentence` is empty, with `The plugin could not put this rule into words (details in the Indigo event log). Do not describe it yourself: tell the person, and have them read the rule on the page or with `explain` before it is switched on.` |

```json
{"ok": true, "error": "", "id": "porch", "file": "porch.json", "written": true, "replaced": false, "valid": true,
 "referencesChecked": true, "problemCount": 0, "problems": [], "warnings": [], "notChecked": [], "switch": "",
 "sentence": "When variable v changes, it will turn on Lamp.",
 "note": "porch.json is written. The plugin loads it on its next scans, in about 5 to 10 seconds, so this reply cannot say yet whether it loaded or what its switch will be: ..."}
```

A refusal:

```json
{"ok": false, "error": "nothing was written: the spec has 1 problem; fix them (validate gives the structure and reference problems for a spec) and call apply again",
 "id": "porch", "file": "", "written": false, "valid": false, "problemCount": 1,
 "problems": [{"path": "then[0].device", "kind": "policy_denied",
               "message": "device 'Back door' (id 6) may not be controlled by an applied automation: it is a lock (its subType is Lock, or its plugin set IsLockSubType). To allow it, add its id to 'Exempt device ids' in the plugin's settings (a person decides that, not the automation)"}],
 "...": "every other key empty, `sentence` and `note` included"}
```

A refusal carries no `sentence`: the plugin does not put into words a rule it will not accept.

**If the new file does not load, what happens to the running version depends on why.** If the plugin reads the file
but it does not load (it is invalid, names a device that is gone, repeats another rule's id, a reference lookup failed,
or the engine refused it), the version of the rule that was running **stops**: the plugin does not keep running an old
version its author believes was replaced. A file in `failedFiles` with such a problem means the rule is not running. If
the file **cannot be read** at all (unreadable: bad encoding, permissions), the version already loaded **keeps running**
and the file is still listed in `failedFiles`; and a file that is still changing is not processed, so the loaded version
is unchanged. So after an `apply`, check that the rule is in `automations`, not only that `failedFiles` is empty. Apply
again with a corrected spec (it may replace the failing file; see `overwroteUnloaded`).

**Line endings.** The plugin reads a spec file with universal newlines, so a spec sent with CRLF line endings
is the same text as its LF copy. `apply` compares the two with line endings normalised, both for "is this the loaded
text" and for "does the file on disk already hold it", so a CRLF copy of the loaded text writes nothing. A spec that
really changed is written to disk exactly as sent, CRLF included (the file is the caller's bytes); the version the loop
keeps is the text as loaded, with LF endings.

`apply`, `delete` and `rollback` all refuse, and change nothing, when the snapshot they read is stale (the loop has stopped
refreshing it) or not ready.

Known limits, said here because the policy is a deny list over what the plugin can see: it cannot look inside an action
group, at a device id carried in another plugin's action props, or at what a device-less plugin action controls; a
virtual device that stands in for a lock (a device group, a masquerade device) has no lock subtype or flag, so list its
id under Denied device ids; an alarm panel is protected only by its plugin id or device id being listed; a garage or door controller is recognised by its
`subType` text ("Garage Controller", "Door Controller"), because Indigo does not document how its own gate tells; and it
is not applied when a rule runs.

A failure after the file is written is not in this reply, which has already returned: a file that the plugin then
refuses to load (a device deleted in between, say) is in `list` under `failedFiles`, and a version that cannot be saved
is a problem `spec versions:<id>` that the plugin retries (the rule still loads and runs).

## `rollback`

Restores a kept version. Props: `id` (required: a loaded automation, or the id of a deleted one), `number` (required: a
version number as listed by `versions`) and `reason` (optional, the same limits as `apply`'s). It is not a second write
path. It reads the text of that kept version and hands it to the same code `apply` runs, so it gets every check `apply`
makes, in the same order: the structure and reference checks, the device policy, the stale-snapshot refusal, the atomic
write under the same lock, and the identical-text no-op (rolling back to the version that is loaded, line endings
aside, writes nothing). A text that no longer validates (a device it names is gone) or that the policy now refuses
(a lock, say) writes nothing, and the reply is `ok: false` with `problems` in `apply`'s shape.

* **A deleted rule is restored**: its kept versions stay, so rolling back to one writes `<id>.json` again (`replaced`
  is false). If that text is the newest kept version, the rule loads again and no new version is saved, because the
  store never saves a text equal to the newest one. The same happens when the loaded text was newer than the newest kept
  version because its own save was failing (a `spec versions:<id>` problem): rolling back to the newest kept version
  replaces the file, the plugin holds only the latest unsaved text of a rule, so the newer text is dropped and never
  kept, and no version is saved (the problem clears, because the text now loaded is the newest kept one).
* **It never switches the rule on, and the setting for changed automations is not always the one that decides.** A
  rule whose file was gone or failing (a deleted rule restored, say), once the plugin has noticed that, has its switch
  cleared, so it comes back **waiting** whatever the settings say. A rule that stayed loaded and whose text really
  changes follows the setting for changed automations (switched off and waiting when the restored rule controls
  devices or runs actions, under the default; unchanged under "keep"). When the restored text is the one the rule last
  loaded nothing counts as changed and no setting is consulted. If the rule's Indigo device was removed, it is a new
  automation and the setting for new automations decides. A person switches it on from its Indigo device, and `switch`
  is always empty, as for `apply`.
* **The version it saves** when the restored text loads has `source: rollback` and the reason
  `rollback to version N`, followed by `: ` and the caller's reason when one was given (so it can be a little over 200
  characters). A file edited by hand before the loop loads the restored text is labelled `file`, as with `apply`. No
  version is saved when the restored text equals the newest kept version (see the first bullet).
* **A known label limit, as for `apply`.** The snapshot is up to a second old. If a rule was deleted just now, so that
  the snapshot still lists it with the restored text as its loaded text although the store has already unloaded it, the
  write stages no claim (nothing would use it up), and the version saved when the rule loads again is labelled `file`,
  not `rollback`.
* **Failures that are not refusals of the text** are `ok: false` and name what to do: an id that is not valid; a
  missing, zero or non-numeric `number`; a `number` with no readable version (the message lists the numbers that can be
  read, and the unreadable files); an id with no kept versions; a version file whose text is a spec with another id
  (refused, so a rollback can only ever write the file of the rule it was asked about).

Keys, after `ok` and `error` (always all present, on success, refusal, no-op and failure): all of `apply`'s keys (so `sentence` too: it describes the version being restored, not the one now loaded, and is empty on a refusal), and
`fromNumber`, the version this call tried to restore (0 when the call failed before a readable version was found, so a
refusal for a text that no longer validates still names the version).

```json
{"ok": true, "error": "", "id": "porch", "file": "porch.json", "written": true, "replaced": true, "valid": true,
 "referencesChecked": true, "problemCount": 0, "problems": [], "warnings": [], "notChecked": [], "switch": "",
 "overwroteUnloaded": false, "fromNumber": 3,
 "note": "The text of version 3 was put through the same checks as apply. porch.json is written. ..."}
```

## `delete`

Prop `id` (required): an automation id from `list`, or the id of a spec file that did not load. Removes the spec
file the rule was loaded from and nothing else (it first checks that the file is inside the automations folder). The kept versions stay (`versions` still lists them), and the rule's Indigo device stays and shows
`problem`, exactly as when a person deletes the file, until it is removed: with the [`remove_devices`](#remove_devices)
action, or by a person with the plugin's menu item Remove Devices of Deleted Automations. The rule stops within a few seconds. An id that is not loaded and has no file is `ok: false` and lists the
loaded ids, never a success; so is a file that could not be removed, or one that was already gone. Keys: `id`, `file`,
`deleted`, `loaded` (the rule was running, not only a file that did not load) and `note`.

```json
{"ok": true, "error": "", "id": "porch", "file": "porch.json", "deleted": true, "loaded": true,
 "note": "porch.json is deleted and nothing else was changed. ..."}
```

## `remove_devices`

Removes the Indigo device of a rule whose file is gone, which `delete` leaves behind (a person's menu item Remove Devices
of Deleted Automations does the same, with the same code, [ADR-0016](adr/0016-an-agent-may-remove-the-device-of-a-deleted-rule.md)).
It also forgets the rule in the plugin's own record, so a new file of that name is a new automation. Writes (it deletes
devices). Prop `id` (optional): a rule id. With no `id` it removes every leftover device; with one, only that rule's.

* **It never removes the device of a rule that still exists.** A rule exists while its file is there, even a file that does
  not load, or one the plugin has not finished reading. An `id` whose file is still there is `ok: false` and says to `delete`
  it first. The plugin notices a deleted file within about ten seconds, so a call straight after `delete` can say the rule still
  exists: call again after a few seconds. An `id` with no leftover (no record of it, or its device was already removed) is
  `ok: false`, never a quiet success.
* **It refuses, and removes nothing, while it cannot tell which devices are leftovers**: the plugin is still loading its
  files (every rule would look deleted), the automations folder cannot be read, or the plugin has not yet read the Indigo
  devices and its own device record. This is `ok: false` with the reason, never an empty list. The menu item has the same refusal.
* **Nothing to remove** with no `id` is `ok: true` with empty lists.
* **A device that Indigo will not delete** is in `failed` with the reason, is still there, and does not stop the others.
  The call is then `ok: false`, so an agent that reads only `ok` does not assume it all worked; `removed` lists what did go.
* **A rule written back since the plugin last scanned keeps its device.** The plugin looks at the disk at the moment of
  removal, not only at what it loaded: a file that has come back (`apply`, `rollback` or a person) since the last scan, up
  to five seconds, means the rule exists and its device stays. A file that cannot be looked at (a permissions error, say)
  is not assumed gone: that rule's device is not removed and it is in `failed` with the reason. Between that look and the
  deletion there remains a window of a few milliseconds; the plugin does not take the lock `apply` writes under, because
  the loop must never wait on another thread's disk write.
* **A folder that was recreated empty is refused.** If the plugin found the automations folder missing during this run and
  made it again, every rule looks deleted, and it cannot tell them from rules whose files were lost with the folder. The
  action then refuses, with or without an `id`, and says so; a person can use the menu item if the removal is intended (the
  menu item logs a warning first, saying how many devices it is removing).
* **If the plugin's own record cannot be saved** after the devices were removed, the removals still stand and `note` says the
  record could not be saved and is retried on a later pass.
* **If it fails part way** (an unexpected error in the plugin), the reply is `ok: false` and says some devices may already
  have been removed. Call `remove_devices` again: it removes only what is still left over and reports it. The same is the
  advice when the reply says the plugin started the request but did not finish it (more than 60 seconds), or when the loop
  did not take the request at all (20 seconds; then nothing was removed).
* **What refers to the device is not checked.** Neither this action nor the menu item asks Indigo what uses a device
  before deleting it. A trigger, control page, schedule, action group or other plugin that used it will refer to nothing, and
  `note` says so. `delete` keeps the device so that a rule written again under the same id comes back to the same one; run
  this only when the rule is not coming back.
* **The device policy of [ADR-0009](adr/0009-device-policy-at-the-apply-boundary.md) does not apply**: it refuses specs that
  would *control* a denied device, and this removes only the plugin's own automation device of a rule that is gone. It
  cannot reach any other device.

Keys, after `ok` and `error`: `id` (the id asked for, empty without one), `removedCount`, `removed`, `failedCount`,
`failed`, `forgottenCount`, `forgotten` and `note`. Each `removed` item is `id` (the rule), `deviceId` and `deviceName`;
each `failed` item is the same with `error`; `forgotten` lists rules (`id`) that had no device left, so nothing was
deleted for them. On a refusal the lists are empty.

```json
{"ok": true, "error": "", "id": "", "removedCount": 1, "removed": [{"id": "porch", "deviceId": 4711,
 "deviceName": "Rule: Porch"}], "failedCount": 0, "failed": [], "forgottenCount": 0, "forgotten": [],
 "note": "Triggers, control pages, schedules, action groups or other plugins that referred to a removed device now refer to nothing; ..."}
```

```json
{"ok": false, "error": "automation 'porch' still exists (its spec file is there or still loading), so its device was not removed. Use the delete action first; ... Nothing was removed",
 "id": "porch", "removedCount": 0, "removed": [], "failedCount": 0, "failed": [], "forgottenCount": 0, "forgotten": [], "note": ""}
```

## Threads

Action callbacks run on a thread other than the plugin's loop. The rule in [running.md](running.md#threads) is
that only the loop touches the engine and the store, so the actions never call either. `validate` calls the
pure validators and the Indigo resolver, which keep no state of their own; it makes the same Indigo lookups the
loop makes when a file loads. A `validate` call runs on Indigo's callback thread, which a plugin's callbacks
share, so device and variable updates (`deviceUpdated`, `variableUpdated`) wait behind it until it returns. It is
bounded (at most 256 KB of spec, each distinct lookup once), and its lookups are quick.

`apply` and `delete` change the disk, but only the spec file: they never call the engine or the store, make no Indigo
command, and write no version. They read the snapshot (for the folder, and whether the rule is loaded and from which
file), run the same pure validators and resolver as `validate`, and the device policy's lookups, which read a device's
properties through a reader that has no way to command anything. They hold a lock, so two calls do not interleave. Before
`apply` writes, it records the text and reason in a small thread-safe holder; the loop reads it when it loads the file, to
mark the version as coming from `apply`, and matches by id and exact text so a hand edit is never labelled as an agent's.

`remove_devices` is the one action that reaches the loop's data, and it does so by asking: it puts a request on the loop's
own queue and waits for the answer (20 seconds for the loop to pick it up, after which the request is withdrawn and
nothing is removed; a request the loop has started is waited for up to 60 seconds more). The loop does the work with
the menu item's function, so the devices are only ever touched by the loop.

`versions` is the one read-only action that reads the disk: it lists and reads the kept version files directly. It calls neither
the engine nor the store and makes no Indigo call. Only the loop writes those files, and it writes each whole and
moves it into place atomically, so a read sees a complete file or none. It is a handful of small files.

`explain` reads live values on that same thread, through a reader of its own, made new for each call, that can look
at devices, variables and sunrise and sunset but has no way to command anything. It evaluates conditions with the
engine's own evaluation code (`engine_conditions.evaluate`), so the two cannot drift, and describes the `when`
items through fresh trigger objects, never the engine's. It makes one Indigo lookup for each distinct value the spec reads
(the first read is kept for the call, so a value used in both a `when` and an `if` is one lookup and one answer,
and the reply agrees with itself), plus, for a `spec`, the reference lookups `validate` makes, and one more per
assumed value to check its kind, so it holds the callback thread about as long as `validate` does.
