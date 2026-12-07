# Agent actions (read-only)

Five plugin actions let an AI agent, or any other plugin, discover what Majordomo has loaded and check a spec
before it writes one. None of them writes a file, changes an automation or commands a device. They are the first
slice of PRD milestone M2; `apply`, `delete`, `enable`, `explain`, `versions` and `rollback` are not built yet.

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
snapshot (at once when a file loads or goes or an event was handled, and at least once a second), and `list`,
`get` and `traces` read that snapshot. So an answer is at most about a second old. `snapshotAt` says when it was
built, and `stale` is `true` if it is more than 30 seconds old, which means the loop has stopped refreshing it.
Until the first snapshot exists (the plugin is still starting) these actions answer `ok: false` saying so; that
is not "no automations". `validate` and `spec_reference` do not use the snapshot.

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
| `droppedEvents` | updates dropped because the event queue overflowed since the plugin started |
| `count`, `automations` | every loaded automation, see below |
| `failedFileCount`, `failedFiles` | files that did not load: `file`, `since`, and `problems` (`path`, `kind`, `message`) |
| `ignoredFiles` | files not loaded for a reason other than a problem in the spec: `file`, `reason` |
| `problemCount`, `problems` | the plugin's current persistent problems: `key`, `message`, `since`, `count` |

Each automation: `id`, `name`, `enabled`, `file`, `error` (empty unless that entry could not be read just now;
the others are still listed), and the summary: `tripped` (the runaway breaker stopped it), `kept` (traces
kept), `dropped` (a list of `outcome`, `count` for traces that fell off), `lastProblem` and `lastTrace`, each an
object with `outcome`, `detail`, `when` (all empty when there is none; `when` is naive local time).

```json
{"ok": true, "error": "", "snapshotAt": "2026-12-07T12:00:11+00:00", "stale": false, "pluginVersion": "2026.2.0",
 "folder": ".../Preferences/Plugins/com.simons-plugins.indigo-majordomo/automations", "folderError": "",
 "droppedEvents": 0, "count": 1,
 "automations": [{"id": "123", "name": "Demo", "enabled": true, "file": "123.json", "error": "", "tripped": false,
                  "kept": 1, "dropped": [],
                  "lastProblem": {"outcome": "", "detail": "", "when": ""},
                  "lastTrace": {"outcome": "ran", "detail": "", "when": "2026-12-07T12:00:10"}}],
 "failedFileCount": 0, "failedFiles": [], "ignoredFiles": [], "problemCount": 0, "problems": []}
```

## `get`

Prop `id` (required): an automation id from `list`. Keys: `snapshotAt`, `stale`, `id`, `name`, `enabled`, `file`,
`summary` (the same object as in `list`, without `id`, `name`, `enabled`, `file`, `error`) and `specJson`, the
text of the file as it was loaded.

```json
{"ok": true, "error": "", "snapshotAt": "2026-12-07T12:00:11+00:00", "stale": false, "id": "123", "name": "Demo",
 "enabled": true, "file": "123.json",
 "summary": {"tripped": false, "kept": 1, "dropped": [],
             "lastProblem": {"outcome": "", "detail": "", "when": ""},
             "lastTrace": {"outcome": "ran", "detail": "", "when": "2026-12-07T12:00:10"}},
 "specJson": "{\"id\": \"123\", \"name\": \"Demo\", \"when\": [...], \"then\": [{\"log\": \"ran\"}]}"}
```

An id that is not loaded is `ok: false` and the message lists the loaded ids:
`no automation with id 'nope' is loaded. Loaded ids: 123. Call the list action for the current ids.`

## `traces`

Props: `id` (required), `limit` (optional whole number from 1 to 50, default 10; anything else is refused, not
clamped). Keys: `snapshotAt`, `stale`, `id`, `total` (traces kept), `returned`, and `tracesJson`, a JSON array of
traces, newest first. A trace has the fields described in [engine.md](engine.md). An automation that has not
fired returns `"[]"` with `total` 0 and `ok: true`: that is a true answer.

```json
{"ok": true, "error": "", "snapshotAt": "2026-12-07T12:00:11+00:00", "stale": false, "id": "123", "total": 1,
 "returned": 1, "tracesJson": "[{\"automation_id\": \"123\", \"when\": \"2026-12-07T12:00:10\", ... \"outcome\": \"ran\"}]"}
```

## `validate`

Prop `spec` (required): the whole automation spec as JSON text (one string, not an object). It checks the
structure, then, only if the structure is valid, every device, variable, action group, plugin and notify route
the spec names against Indigo, including that names match and that a device has the state it is watched for or
can do what a step asks. Keys: `valid`, `referencesChecked` (false when the structure was already invalid, so no
reference was looked at), `problemCount`, `problems` (each `path`, `kind`, `message`).

A lookup that fails is a problem of kind `lookup_failed`, never a pass: it says nothing about whether the thing
exists. If the reference checker itself fails in an unexpected way the reply is `valid: false` with a
`lookup_failed` problem, not an error and not a pass. JSON that does not parse is `ok: false` (fix the text and
call again). `validate` loads nothing, saves nothing and commands nothing. It does not check that the id is
unused, or that the file will be named `<id>.json` as a loaded file must be.

```json
{"ok": true, "error": "", "valid": false, "referencesChecked": true, "problemCount": 1,
 "problems": [{"path": "when[0].variable", "kind": "not_found",
               "message": "no variable with id 77 exists in Indigo; look up the right id for 'v' (it may be unpublished or deleted)"}]}
```

## Threads

Action callbacks run on a thread other than the plugin's loop. The rule in [running.md](running.md#threads) is
that only the loop touches the engine and the store, so the actions never call either. `validate` calls the
pure validators and the Indigo resolver, which keep no state of their own; it makes the same Indigo lookups the
loop makes when a file loads. Indigo runs a plugin's callbacks one at a time on a shared host thread, so a slow
`validate` delays other callbacks; its lookups are quick.
