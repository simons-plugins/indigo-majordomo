---
parent: Decisions
nav_order: 9
title: "ADR-0009: The device policy is enforced at the apply boundary, and ships with the first write action"

status: "accepted"
date: 2026-12-09
decision-makers: Simon Clark
consulted: none
informed: none
---
# ADR-0009: The device policy is enforced at the apply boundary, and ships with the first write action

## Context and Problem Statement

Until now every agent action was read-only. `apply` and `delete` let an AI agent write and remove automation files,
which is the first time an agent can cause a device to be commanded, through a rule a person later switches on. The PRD
(section 8) lists a device policy and a hard approval gate and puts both in milestone M5, after the write actions
(M4). Can the write actions ship first, with only the soft gate of ADR-0004?

They cannot, because the soft gate does not hold against an agent that can switch a rule's Indigo device on. Indigo cannot
tell who sent a command: a tap in a phone app and a call from a script or another plugin are the same `TurnOn`. An agent
that can call `apply` can usually also call the generic device-control tools of an MCP bridge, so it could write a rule
that unlocks a door, switch the rule's device on, and trigger it, without a person looking at anything. The soft gate
makes switching on a separate, visible, logged act; it is not a barrier against the caller it is meant to slow down.
Something that does not depend on who is asking has to refuse the dangerous rules before they are written.

## Decision Drivers

* The first write action must not be able to produce a rule that unlocks a door or disarms an alarm.
* The check must live at the one boundary every agent-written spec goes through (CONTRIBUTING, "Safety"), so a later
  `rollback` gets it for free and no caller can skip it.
* Unknown is not allowed: a device that cannot be read must never pass (CONTRIBUTING, "Failing honestly").
* Minimal: a deny list a person can read and change, not a permission system.
* Indigo's own gate for its built-in MCP server already names what it treats as sensitive; follow it where it is
  documented, and say so where it is not.

## Considered Options

* A. Ship `apply` and `delete` with the soft gate only, and the policy in M5.
* B. Ship the device policy with `apply` (this decision), and the hard gate (a one-time code to the phone) stays in M5.
* C. Check the policy when a rule runs, in the engine, as well.
* D. Ship the hard gate first, then the write actions.

## Decision Outcome

Chosen option: "B". The device policy is pulled forward from M5 and ships with the first write action. The hard gate
is not pulled forward and stays M5; the soft gate of ADR-0004 applies unchanged, and `apply` adds nothing to it and never
switches a rule's device on.

**What is denied.** An applied spec is refused when one of its steps controls a denied device. A device is denied when:

* its `MCPMustConfirm` property is set (Indigo's own per-device override, `api/mcp.md`, "A device control is gated
  when");
* it is a lock: its `subType` is `Lock`, or `IsLockSubType` is set (the same two tests Indigo's list gives);
* it is a garage or door controller (see below);
* its owning plugin's id is in a plugin setting. Indigo has no device type for an alarm panel, so plugins are named. The
  default value is `com.racarter.indigoplugin.texecom`;
* its id is in a plugin setting of denied device ids.

A device whose id is in a third setting, exempt device ids, is allowed whatever else applies, and is not looked up.
**An action of a denied plugin is refused too**, whether or not the step names a device: a `plugin_action` step whose
`plugin_id` is in the denied-plugins setting is `policy_denied`. The exempt list does not lift this, because an exemption
is for one device and the action may not be about that device. (An action step that names an exempt device of a plugin
that is not denied is allowed.) The three settings are in the plugin's config dialog and are comma-separated lists. A saved setting that is not a list of ids
is an error that refuses the call, never a shorter list. A setting that was never saved takes its default; one saved empty
is empty.

**What is covered.** A device step (`turn`, `brightness`, `heat_setpoint`, `cool_setpoint`), the `device` of another
plugin's action step, and any action step of a denied plugin. Devices a rule only watches (`when`, `if`) are not
controlled and are not checked. The only alarm-panel protection is by plugin id and device id: a panel whose plugin is
not listed is not recognised.

**Unknown is not allowed.** A device that cannot be read is refused, with the failure named. "No such device"
(`KeyError`) and "the lookup failed" (anything else) are different messages but both refuse. A property that cannot be
read is a failed lookup, never "not set". Each device is looked up once per call.

**What cannot be covered, and is said.**

* An **action group** step runs steps this plugin cannot see, so it may control a denied device. It is allowed, and the
  `apply` reply says so in `notChecked` (path `then[i].action_group`). Plugin action steps of a plugin that is not
  denied are allowed with a `notChecked` entry of one of two kinds: a step that names a device and has non-empty `props`
  gets path `then[i].plugin_action.props` (the device is checked; a device id inside the props is not), and a step that
  names no device, with or without `props`, gets path `then[i].plugin_action` (the policy does not know what it controls).
* A **virtual device that stands in for a lock** (a device group, a masquerade device) has no lock `subType` and carries
  no `IsLockSubType` or `MCPMustConfirm`, so it is not caught. List its id under Denied device ids.
* **Files edited by hand** in the automations folder are the owner's and are not policy-checked. The owner can write
  anything, and `validate` does not apply the policy either: it answers whether a spec is well formed, not whether
  `apply` would take it.
* **How Indigo detects a garage or door controller is not documented.** `api/mcp.md` says only "the device is a garage or
  door controller". What the documentation does show is the `subType` text of such devices: "Garage Controller" and "Door
  Controller" in the Alexa plugin's device listing (`plugins/alexa/operations.md`), "Garage Controller" in the device
  `subType` example (`scripting/guides/python-packages.md`), and `kRelayDeviceSubType` with the members `GarageController`
  and `DoorController` (`plugin-dev/reference/xml/devices.md`). This plugin refuses a device whose `subType`, ignoring
  case, spaces and punctuation, is one of those two. `IsOpenCloseSubType` (`scripting/reference/devices/capabilities.md`)
  is not used: that page says it only relabels an on/off device, and it covers blinds and shades too. So a garage or door
  device that Indigo's own gate catches by some other means, or whose plugin leaves `subType` empty, is not caught here.
  The user's lists are the remedy, and this has not been tested against a real garage controller.
* **Where `MCPMustConfirm` lives is not documented either**: the page calls it "the device's `MCPMustConfirm` plugin
  property", set in the Web Server's advanced configuration. The reader therefore looks for it, and for
  `IsLockSubType`, in the device's `pluginProps`, its `sharedProps` and every plugin's entry of its `globalProps`. Finding
  it in more than one place is harmless; finding it in none when it is set somewhere else is the risk, and has not been
  checked on a server.

**Where it is enforced.** In `apply` only, after `validate`'s checks and before anything is written. If anything
fails nothing is written and the reply is `ok: false` with the problems, in the shape `validate` uses. The refusal names
each denied device, its path and the reason. A later `rollback` goes through `apply` and so through the policy. The engine
does not check the policy when a rule runs (option C): a rule the owner put in the folder by hand, or one that was applied
before the policy changed, runs as written. Changing a setting does not unload anything.

**How `apply` writes.** It writes the whole spec to a temporary file in the automations folder (its name starts with a dot,
which the scan ignores) and moves it into place with `os.replace`, under a lock so that two calls do not interleave. A
rule that already exists is written to its own file, `<id>.json`; a new rule to the same name. A rule loaded from a file
not named for its id is refused (it could not load anyway: the id must equal the file name). Text identical to what is
loaded, with the file not failing and the file on disk, read at that moment under the write lock, holding exactly that
text, writes nothing and says so; the snapshot is up to a second old and is not trusted for what is on disk, so a revert
straight after another `apply` is written. A claim (see below) is used up only by a load of its own text, and writing the
loaded text back drops the claim of the text it replaces. Only that file changes, so only
that automation reloads, through the same scan and the same checks as a hand edit; the loop, not the action, loads it.

`apply` and `delete` both refuse when the plugin's snapshot is stale (the loop has stopped refreshing it, using the same
30-second test as `list` and `get`) or not ready: what is loaded, and from which file, is not known, so nothing is
written or deleted and the reply says why. The policy settings are read once per call.

**A file on disk that has not loaded.** If `<id>.json` is failing, waiting to be processed (a hand edit over a loaded rule
too) or not yet seen, `apply` replaces it: an agent must be able to repair its own failed apply. It says so with
`overwroteUnloaded` and a sentence in `note`, because no version of the replaced text was ever kept. `replaced` still
means only that a loaded rule had this id; the flag is worked out from the file on disk, read under the write lock (at
most the text's length plus one character of it), so it is true when the write replaced a file that was not the loaded
text, including a changed text from an `apply` a moment earlier that never loaded, and false when there was no file or it
held the loaded text. What happens if the new file then fails to load depends on why. If the store reads the file but it
does not load (invalid, a device gone, a duplicate id, a failed reference lookup, an engine refusal), the version of the
rule that was running stops (the store removes a rule whose file no longer loads, rather than run an old version its
author believes was replaced), so such a file in `failedFiles` means the rule is not running. If the file cannot be read
at all, the version already loaded keeps running and the file is still listed; a file still changing is not processed.
The reply's `note` says both.

**A known label limit.** When `apply` writes the loaded text back over a changed file that has not loaded, it stages no
claim, so if the loop has meanwhile loaded the changed text (the snapshot was stale by a moment), the reload of the
original is saved as `file`, not `apply`. The store skips a file whose text is the loaded text, so a claim staged in the
common case would never be used up and would label a later hand edit that returned to that text as the agent's; that
is the worse error, so it is not staged.

**Who saves the version.** ADR-0007 says only the loop writes version files, and the loop saves a version when a new text
loads. `apply` runs on another thread and must not change that. Before it writes, it records the text and the reason in a
small thread-safe holder (`AppliedTexts`). When the loop loads a spec it asks the holder: if the text is exactly the one
`apply` wrote, the version is saved with source `apply` and the reason (the two fields ADR-0007 already defines);
otherwise the source is `file`, as before. The holder is matched by id and exact text, so a file edited by hand after an
`apply` is never labelled as an agent's. If the write fails, the record is put back as it was. A later load of any text of
that id, or a `delete`, uses the record up. A save that fails after the file was written is the existing retry of
ADR-0007: the rule loads and runs, the version is retried every five seconds, and the pending version keeps its source
and reason.

**What the reply says.** `written`, `replaced`, the file name, and the same `valid`, `problems` and `notChecked` as
`validate`. It does not say what the rule's switch will be, because the plugin's settings and the loop decide that
after the file loads, a few seconds later: `switch` is empty and the note says it is not known yet and where to look
(`list`, `get`, and `failedFiles`). A file that is written but then refused at load (a device deleted in between) is reported there, not in the
`apply` reply, which has already returned.

**`delete`.** Removes the spec file the rule was loaded from (or `<id>.json` for a file that did not load), and nothing
else; before removing it, it checks that the file's real directory is the automations folder. Kept versions stay (ADR-0007). The rule's device stays and shows
`problem`, exactly as when a person deletes the file, until the menu item that removes the devices of deleted
automations is run. An id that is neither loaded nor a file in the folder is a failed call that lists the loaded ids.
The id is checked against the id pattern before any path is built.

### Consequences

* Good, because the first write action refuses a rule whose steps control a lock, a garage or door controller, a flagged
  device, or a device or plugin the owner has listed, and the check does not depend on who is calling.
* Good, because the check lives at one boundary, which `rollback` will use.
* Good, because every failure refuses and says why; unknown is not allowed.
* Bad, because the policy is a deny list over what the plugin can see. An action group, another plugin's props and what a
  device-less plugin action controls, a virtual device standing in for a lock, a garage controller with no `subType`, an
  alarm panel whose plugin is not listed, and anything Indigo does not mark are out of reach, and the reply and these
  docs say so.
* The policy is therefore a backstop, not a review. Where a home uses devices or action groups that Indigo does not mark
  (a virtual device for a gate lock, an action group that disarms an alarm), neither this plugin nor Indigo's own MCP
  gate can know what they do. The owner is responsible for reading a rule as written before switching it on; the rule's
  text, its kept versions and `explain` exist so that they can.
* Bad, because a hand-edited file bypasses the policy, by design.
* Bad, because the policy is not applied when a rule runs: tightening a setting does not stop a rule already applied.
* Neutral, because the soft gate is still soft. This decision does not make it hard; it stops the worst rules from existing.

### Confirmation

Tests cover each denial reason, a denied plugin and device id, an exemption (and that an exempt device is not looked up),
a device that cannot be read, a property that cannot be read, a setting that cannot be parsed, an action group step and a
plugin action's device, that the policy is not touched when the spec is structurally invalid, that `validate` does not
apply it, that a failed write leaves the old file and no temporary file, that a failed write leaves no claim that the agent
wrote a later identical file, that a version from `apply` carries its source and reason and one from a hand edit does not,
that a version that cannot be saved after the file is written is retried with its source, that a rule that fails to load
after the write is reported by `list`, that nothing switches a rule on, that `delete` removes only the file and only inside the automations folder, that an action of a denied plugin is refused with and without a device and despite an exemption, that a stale snapshot refuses both actions, and that replacing a file that had not loaded is allowed and said.

## Pros and Cons of the Options

### A. Soft gate only, policy in M5

* Bad, because for the whole of M4 an agent could write and switch on a rule that controls a lock.

### C. Also check when a rule runs

* Good, because it would also cover hand edits and rules applied before a setting changed.
* Bad, because it makes a person's own hand-written rule fail at run time for a reason that is not in the file, and
  because the engine would need the same device facts on every firing. A later ADR can add it.

### D. Hard gate first

* Bad, because it needs notify routes that do not exist yet, and delays the write actions for a larger feature.

## More Information

* PRD sections 8, 9 and 12: `docs/plans/PRD-indigo-majordomo.md`
* ADR-0004 (the soft gate), ADR-0007 (versions: source and reason), ADR-0008 (the device is the only switch)
* The actions: `docs/agent-actions.md`; the settings: `docs/running.md`
* The Indigo 2026.1 documentation pages cited above (`api/mcp.md`, `scripting/reference/devices/capabilities.md`,
  `plugins/alexa/operations.md`, `scripting/guides/python-packages.md`, `plugin-dev/reference/xml/devices.md`) are at
  https://docs.indigodomo.com/2026.1/

## For AI agents
- DO: keep the policy check inside `apply`, after the reference checks and before any write, and refuse a device it cannot read.
- DO: say in the reply what the policy could not inspect (action groups, another plugin's props).
- DON'T: add a way to write a spec file that skips the policy, or to switch a rule's device on from `apply`.
- DON'T: treat the deny list as complete; it is what the plugin can see.
