---
parent: Decisions
nav_order: 7
title: "ADR-0007: The plugin keeps previous versions of each spec itself, as plain files"

status: "accepted"
date: 2026-12-08
decision-makers: Simon Clark
consulted: none
informed: none
---
# ADR-0007: The plugin keeps previous versions of each spec itself, as plain files

## Context and Problem Statement

An automation is a text file that a person or an AI agent edits, and a bad edit can switch off a rule someone relies
on. The PRD promises that the previous version is kept and that any kept version can be rolled back to through the same
validate-and-apply path as a change (PRD section 6), and asks whether the spec folder should be a git repository the
plugin commits to (open question 13.3). The plugin also has to decide what counts as a version, how many to keep, and
what happens to the versions of a rule that is deleted. How does the plugin keep history, without adding a dependency
or a new way to fail?

## Decision Drivers

* Standard library only, and no new dependency (CONTRIBUTING).
* Few failure modes, and each one reported honestly, never an empty history that looks like a quiet one.
* A file edited by hand must be versioned too, so a previous text is never lost whatever changed it.
* A deleted rule must be restorable.
* A version must be readable by an agent, and a user must be able to read it without the plugin.

## Considered Options

* A. The plugin keeps copies of each spec itself, as plain files in its own preferences folder.
* B. The spec folder is a git repository the plugin commits to.
* C. No history.

## Decision Outcome

Chosen option: "A", because it needs nothing but the standard library and has the fewest ways to fail, and because a
user who wants unlimited or off-machine history can still put the plain files under git themselves.

The five details, decided together:

* **A version is saved on every successful load of a new text**, not only when a future `apply` action writes one, so a
  file edited by hand is versioned too and its predecessor is never lost. A text equal to the newest kept version of
  that rule saves nothing, so a plugin restart or a touch of the file creates no version. A text equal to an older
  version, but not the newest, is a real change back and is saved. Rules already present when this version first starts
  get version 1 at their first load; nothing else is special about an upgrade.
* **The last 20 versions of each automation are kept.** Older ones are pruned after a successful save. Version numbers
  rise per automation and are never reused (the next number is the highest present plus one, and pruning only removes
  the oldest), so a number always means one text.
* **A deleted automation's versions are kept**, so it can be restored later. They are not removed with the rule.
* **A rollback goes through the same validate-and-apply path as any change** (a later PR; nothing is built for it
  now). A rolled-back rule that controls devices therefore comes back as "waiting" under the ADR-0004 setting for what
  happens when an automation is changed, and a person switches it on again.
* **Each version records** when it was saved (with a UTC offset, like the rest of the plugin), its `source` and an
  optional one-line `reason`. The only source in this PR is the file watcher, `file`. The later write actions add
  `apply` and `rollback` and supply the reason. The save function already takes both.

The files: `<preferences folder>/versions/<automation id>/<number>.json`, the number zero-padded to six digits, one JSON
envelope each (`format`, `number`, `saved_at`, `source`, `reason`, `text`), the text exactly as loaded. A save is written
under a temporary name and moved into place with `os.replace`, and never overwrites a version file.

How it fails, honestly:

* If the folder of a rule's versions cannot be listed, the next number is unknown, so the save **fails**. It never
  guesses 1 and overwrites.
* A failed save never blocks or undoes the load. It is reported as a repeating problem keyed per automation (the
  existing `Problems` mechanism), kept as pending, retried every 5 seconds by the loop, and resolved when it works. Only
  the **latest** unsaved text of a rule is held, and the problem message says so: if the rule changes again before the
  retry succeeds, the text in between is not kept, and if the plugin stops first, the pending text is lost. A version
  that is saved late records the time of the save.
* A version file that cannot be read, is not valid JSON, has the wrong shape or is of a newer format is **never deleted
  for that reason**, never counted out of the next number, and never silently skipped: it is listed as unreadable with
  why, in the `versions` action's reply.
* A text longer than 256 K characters is refused by `save`, before anything is written, because nothing limits the size
  of a spec file and a version that is too large to be read back could not be compared, so every reload would save
  another copy that could never be pruned. The limit is chosen so that a saved envelope (at most 12 bytes per
  character once escaped) always fits under the reader's own cap of 4 MiB. This can never succeed on a retry, so it is
  not retried: it is reported as a problem that says the rule runs but no version of it is kept, and it clears when a
  later text of that rule is saved. Such a rule has no history.
* The automation id is used as a path component, so the module refuses any id that does not fully match the spec id
  pattern before it touches the disk.

The read side is a new read-only agent action, `versions` (id, and optionally a version number to get that version's
text). It works for a rule that is not loaded, because restoring a deleted rule is the point of keeping versions. Like
the other actions it uses the snapshot, for the readiness check, whether the rule is loaded, the text that is loaded
and the plugin's current problems, and it reads the version files directly, through the module's read-only functions,
on the action's thread. So it fails with the usual "still loading" reply during startup, even for a deleted rule. That is consistent with CONTRIBUTING's rule that an action never calls the engine or
the store: it calls neither, makes no Indigo call, and reads a few small files that the loop writes atomically, so it
sees a whole file or none. Only the loop ever writes. An id with no versions that is not loaded is a failed call, not an
empty list, and a loaded rule with no version yet says why in the reply.

### Consequences

* Good, because history needs nothing beyond the standard library and the preferences folder, and a hand edit is covered.
* Good, because a deleted rule can be restored from its kept versions.
* Good, because every failure is named: an unlistable folder, a failed write, an unreadable file, a failed prune.
* Bad, because the versions of rules that were deleted accumulate (up to 20 small files each) until someone removes the
  folder by hand. There is no clean-up action.
* Bad, because history is bounded at 20 and kept on the same machine as the rules, so it is not a backup.
* Bad, because a version that could not be saved is lost if the rule changes again before the retry works, or if the
  plugin stops first. The problem message and the `versions` reply say so while it is pending.
* Bad, because a rule whose text is over the limit has no kept versions at all, and says so only as a problem.
* Bad, because the `versions` action reads the disk on Indigo's callback thread, which the other read actions avoid. The
  reads are small and bounded (at most 20 readable files, each under the size cap).

### Confirmation

Tests cover: a version on every new load and none for a touch or a restart; a change back to an older text saving;
pruning to exactly 20 with numbers still rising; an unlistable folder failing the save without overwriting; a failed
write leaving no file, a load that still happened, a reported and retried and resolved problem, and only the latest
unsaved text being kept; unreadable, corrupt and newer-format files reported and never deleted or pruned; ids such as
`../x` refused before the disk is touched; a deleted rule's versions still listed; the `versions` action failing for an
unknown id and explaining a loaded rule with no version; and a failure in the version save not stopping the device
record, nor the reverse.

## Pros and Cons of the Options

### A. Plugin-kept copies

* Good, because standard library only, with no new dependency and no other program to depend on.
* Good, because there are few failure modes, and each is one the plugin already handles for its other files.
* Good, because a diff is available from `difflib` when a later slice wants one.
* Good, because the plain files can still be put under git by a user who wants off-machine history.
* Bad, because history is bounded, and not a backup.

### B. The spec folder is a git repository the plugin commits to

* Good, because history is unlimited and a remote gives a backup.
* Bad, because it breaks the standard-library-only rule in spirit: the plugin would shell out to git, and on macOS
  `/usr/bin/git` is a stub until the developer tools are installed.
* Bad, because it adds failure modes: lock files, a dirty tree after a hand edit, a commit identity to configure.
* Bad, because a hand-edited file would need committing before the next write, which is the same detection this ADR
  does without git.

### C. No history

* Good, because nothing to build.
* Bad, because a bad edit, by a person or an agent, loses the previous rule for good, and rollback (PRD section 6) has
  nothing to restore.

## More Information

* ADR-0002 (specs are text owned by the plugin), ADR-0004 (the soft gate and what happens when an automation changes).
* PRD sections 6 and 9, and open question 13.3, which this resolves.
* Format and use: `docs/agent-actions.md` (the `versions` action) and `docs/running.md`.

## For AI agents
- DO: save a version through `spec_versions.SpecVersions.save`, from the plugin's loop only, with a `source` and a reason.
- DO: report a failed save as a persistent problem keyed per automation, and retry it.
- DON'T: shell out to git, or add a dependency, for history.
- DON'T: delete or skip a version file because it cannot be read; list it as unreadable.
- DON'T: use an automation id as a path without checking it against the spec id pattern first.
