---
parent: Decisions
nav_order: 4
title: "ADR-0004: Each automation is an Indigo device, and its switch is a soft gate"

status: "accepted"
date: 2026-12-08
decision-makers: Simon Clark
consulted: none
informed: none
---
# ADR-0004: Each automation is an Indigo device, and its switch is a soft gate

## Context and Problem Statement

Automations are text files an agent can write. A person must be able to see them and switch them on and off from any
Indigo client, including a phone app, without being at the Mac. The plugin must also keep an automation an agent has
just written, or changed, from acting on the house before a person has looked at it. Indigo cannot tell a person's tap
from an agent's call, so any switch a plugin offers is reachable by both. How do we make rules visible and switchable,
and what does the switch guarantee?

## Decision Drivers

* A rule must be visible and switchable from every client, including the ones on a phone.
* Switching a rule on must be a separate, visible, logged act, not a side effect of writing a spec.
* Rules already running when this arrives must not stop.
* The engine stays pure and Indigo stays behind the single worker thread (ADR-0002 and the threading rule in `running.md`).
* A deleted device or a removed spec must be reported, never silently dead or silently running.

## Considered Options

* A. One Indigo relay device per automation, created by the plugin; its on/off is the switch (a soft gate).
* B. Approval only in the Mac client (a dialog or a plugin window).
* C. The device is the only switch: the spec's `enabled` key is dropped.
* D. The plugin recreates a device a user deleted.

## Decision Outcome

Chosen option: "A", with the details below, because it is the only one that works from a phone and is native to every
Indigo client, trigger and control page. The gate is soft by design: a person, an agent or a script that can switch an
Indigo device can switch a rule on. It makes switching on a separate, visible, logged act and gives the agent write
actions of later slices a place to stop; it is not a defence against a hostile caller. A hard gate (a one-time code sent
to the phone) is a later option once notify routes exist (PRD section 8).

* **The device.** A relay device `automation` in a device folder named "Majordomo", named after the automation, linked to
  its spec by the automation id in the device's plugin props (the name is not the link). On means the rule may run. A
  rule runs only when its spec says `enabled` (the default) **and** its device is on; a spec with `enabled: false` never
  runs, and the device shows that.
* **Status**, a state with exactly four values: on, off, waiting to be switched on, problem. "Waiting" is an off device
  that the plugin itself switched off (or created off) and that nobody has switched on since; a person's off stays "off".
  "Problem" means the spec file has gone or no longer loads, or the device and the spec disagree. Other states: a one-line
  plain-English summary, last fired, last result, run count.
* **Settings** (the plugin's config dialog), each an explicit choice: how new automations start (on, off, or off only if
  they control devices; default the last); what happens when an automation is changed (keep, switch off, or switch off only
  if it now controls devices; default the last); whether setting a variable counts as controlling devices (default yes). A
  rule controls devices when it has any step other than `log`, `notify` or `delay`. A change is a reload with different
  text; a touch with the same text and a plugin restart are not changes. A rule the plugin switches off becomes "waiting"
  and the log says which rule and why.
* **The upgrade rule.** Rules already present the first time this version runs get devices that start **on**, whatever
  the settings say, so nothing a user relies on stops. The settings apply to rules added or changed afterwards. This needs
  a durable way to tell three cases apart, so the plugin keeps a ledger file in its preferences folder
  (`automation-devices.json`, atomic writes). It records the **names of the spec files present the first time this
  version starts** (those rules are upgrades whenever they load: not "when no file is pending", which a transient lookup
  failure can make true early), and per rule the id of the device it was given, how it started and whether on. A rule's
  entry is written **before** its device is created, and a found device's id is written into an entry that lacks it, so a
  crash at any point leaves the rule known and the creation is retried. A recorded upgrade name is used up when the rule's
  entry is written (or its device is removed), and a name whose file did not load at first start is dropped. The entry also
  holds the rule's **intent** (on or off, and whether the plugin put it off), written when it changes and read at start in
  preference to the device's state, so a rule survives restarts while its spec cannot be checked. When the device plainly shows
  on, off or waiting and the ledger disagrees, the answer is off (and the ledger is rewritten to match). A person's switch
  off is always accepted and recorded; only a switch on can be refused. A device whose id differs
  from the id the ledger names is never adopted. Cases: a recorded name with no entry is the
  upgrade (create on); no entry and not a recorded name is a new spec (create per the settings); an entry that holds a
  device id with no such device is a deleted device (report, do not recreate).
* **A lost, unreadable, corrupt or newer-version ledger** is kept aside (`.bad`) and never silently overwritten. Devices that
  exist are used as they are (their on/off and waiting state are in Indigo). A rule with no device and no entry is **not**
  given one, because without the ledger the plugin cannot tell a deleted device from a new rule: it loads off and reported,
  and the menu item makes its device. The two guarantees, that a deleted device does not come back and that a waiting rule
  is not switched on, cannot both hold without the ledger unless the plugin fails closed, so it does.
* **One answer.** Whether a rule runs is worked out in one place from three facts (the spec: loaded, being checked,
  failing or absent; the device: present, missing, unknown or not made yet; the intent: on, off or waiting), and the engine,
  the device, `status.json` and `list`, `get` and `explain` are all built from it. A lookup that fails is neither "exists"
  nor "deleted": a rule being loaded or not running is switched off with a reported problem; a rule that is running keeps its
  last known answer for 30 seconds of consecutive failed lookups, so a blip does not abandon a run, and is then stopped, and
  starts again by itself when the lookup works. The one rule that runs without a device is an upgrade
  rule whose device could not be made yet, and every surface says so (`on_no_device`).
* **Deciding is pure; creating follows acceptance.** A rule's switch is decided from what is already known before the
  engine loads it; the device, the ledger entry and the stored hash are written only after the engine accepted the spec. A
  decision that fails switches the rule off and says why.
* **The gate cannot be bypassed from inside.** A rule may not switch a Majordomo automation device with a step (validation
  refuses it), and may not watch its own device. An action group or another plugin's action that does it is out of sight and
  not prevented.
* **A changed rule** is told apart from an unchanged one by a hash of its text kept in the device's props, so an edit made
  while the plugin was down is a change when it comes back, and a restart with the same text is not.
* **A deleted device**: the rule stops, the plugin reports the mismatch as a persistent problem (the log and `status.json`),
  the spec file is untouched, and the plugin does not recreate the device by itself. A plugin menu item recreates missing
  devices, switched off and waiting.
* **A removed or invalid spec**: its device is not deleted (triggers or control pages may refer to it); it is marked problem
  and off. A second menu item removes the devices whose spec is gone. When the file comes back the rule is waiting.
* **A device that cannot be created** (a name clash is handled by adding the id; an Indigo error) is a reported problem.
  The rule does not run until it has a device, except in the upgrade pass, where a rule that was already running keeps
  running, and creation is retried every few seconds.
* **Threads.** The device callbacks (`actionControlDevice`, `deviceDeleted`, `deviceStartComm`, the menu items) only
  enqueue; the loop writes states and calls the engine. The plugin's own state writes come back as `deviceUpdated` calls
  that queue nothing unless some rule watches that device state (a rule may watch another rule's device); only changed
  values are written, and the run-related states at most once every 10 seconds per rule.
* **The engine** knows only "switched" (a flag on a loaded rule). A rule that is off is not watched and fires nothing;
  switching it on starts it afresh (baselines are read again, passed times are ignored, an interval counts from then), so
  nothing that happened while it was off fires it. See `engine.md`.

### Consequences

* Good, because every Indigo client, trigger, schedule and control page can see and switch a rule.
* Good, because switching on is logged and separate from writing a spec, which is what the later write actions need.
* Good, because existing rules keep running through the upgrade, and a crash during it is recoverable.
* Bad, because the gate is soft: anyone who can switch an Indigo device can switch a rule on.
* Bad, because the plugin keeps a second durable record (the ledger) next to the devices.
* Neutral, because device state writes go through the loop, so a switch takes effect within a fifth of a second, not at once.

### Confirmation

Tests cover each setting value, the upgrade and a crash half-way through it, a changed, touched and restarted rule, a rule
with its device off, a deleted device and the menu items, a removed spec, a failed creation, that the callbacks touch
nothing but the queue, that the plugin's own state writes loop back to nothing, and that unchanged values are not rewritten.

## Pros and Cons of the Options

### B. Approval only in the Mac client

* Bad, because it cannot be done from a phone, which is the point.

### C. The device is the only switch

* Bad, because a spec an agent wrote with `enabled: false` is a deliberate statement in the file; making the device the
  only switch would let writing a spec decide whether a rule runs.

### D. The plugin recreates a deleted device

* Bad, because a person deleting a device may mean "stop this rule"; recreating it, possibly on, undoes that. The mismatch is
  reported and recreating is a menu item.

## More Information

* PRD sections 7, 8 and 12: `docs/plans/PRD-indigo-majordomo.md`
* Engine semantics: `docs/engine.md`; running it: `docs/running.md`; what agents see: `docs/agent-actions.md`

## For AI agents
- DO: keep the device callbacks to enqueueing, and write only changed device states.
- DO: say in `list`, `get` and `explain` whether a rule is switched on, waiting, or has no device.
- DON'T: switch a rule on from a spec write, or recreate a deleted device without the menu item.
- DON'T: treat the switch as a security boundary.
