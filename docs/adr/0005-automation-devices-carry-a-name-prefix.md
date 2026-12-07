---
parent: Decisions
nav_order: 5
title: "ADR-0005: Automation devices carry a name prefix"

status: "accepted"
date: 2026-12-07
decision-makers: Simon Clark
consulted: none
informed: none
---
# ADR-0005: Automation devices carry a name prefix

This amends ADR-0004's "named after the automation": the device is named after the automation with a prefix. ADR-0004 is
not edited.

## Context and Problem Statement

Each automation is an Indigo relay device (ADR-0004). The plugin makes it in a "Majordomo" folder, but people move and
rename devices freely, and the plugin finds them by id. Once a device is out of its folder, a rule called "Kitchen lights
on" looks like any other switch. A person scanning a device list, or an AI assistant choosing a device to switch, can take
a rule for a real device. How do we keep rules recognisable wherever they end up?

## Decision Drivers

* A rule must be recognisable by name alone, in any client and to any assistant, whatever folder it is in.
* A person's own naming must win: the plugin must not fight a rename.
* Rules that already have devices must get the same treatment as new ones, without a menu item to remember.
* A failed rename must never change whether a rule runs.

## Considered Options

* A. A name prefix setting (default "Rule: "), applied to new devices and once to existing ones.
* B. Rely on the folder, a tag or the device type.
* C. Keep the prefix on the device for ever: rename it back whenever it changes.

## Decision Outcome

Chosen option: "A", because a name is the one thing every client, trigger list and assistant shows. A folder is lost when
the device is moved, and tags and types are not always shown.

* **The setting.** `namePrefix` in the plugin's config dialog, default `Rule: `, blank for none. A missing setting (an
  install from before it existed) means the default.
* **New devices** are named prefix plus the automation's name, and made unique as before.
* **Existing devices** are renamed during the ordinary reconcile pass, once per device per prefix value. The ledger entry
  records the prefix last applied (`prefix`; a missing key means none yet, so the ledger stays at version 1).
* **A person's rename is respected.** A device already named with the prefix is only recorded, never doubled. A name the
  person changed afterwards is never put back: nothing happens while the setting is unchanged.
* **A changed setting** swaps the prefix for each device: if its name still starts with the prefix recorded earlier, that
  is removed and the new one added; if the person has renamed it away from the old prefix, the new one is just put in front
  (when it is not blank). A blank setting removes the old prefix where it is still present.
* **A rename can be replayed safely.** It is written to the ledger entry first (`renaming`, the new name and the prefix it
  applies, then cleared) and made after that. If that write fails nothing is renamed. If a later write fails, the next
  pass finds the device already has the recorded name and takes the rename as done.
* **Devices whose spec file is gone or failing** are renamed too: the device is what people see, whatever state the spec is in.
* **After a lost or unreadable ledger**, the devices found are taken as already carrying the prefix (the plugin cannot tell
  whether a person renamed them), so none is renamed. A genuine upgrade (an entry with no `prefix`) is renamed.
* **A clash** with another device's name (compared without regard to case) gets the automation id added, then a number
  after it, until the name is free; the same applies when a device is made.
* **A failed rename** is a persistent problem (`device:rename:<automation id>`), is not recorded, and is tried again every
  few seconds. It never changes whether the rule runs or what its switch says. A device that cannot be looked up is left
  alone; the existing device checks report that.
* The log names the rule by the spec's name, never by the prefixed device name.

### Consequences

* Good, because a rule is recognisable in any list and to any assistant, wherever it was moved.
* Good, because a person can rename a device, or the setting, without the plugin undoing it.
* Bad, because existing devices are renamed on upgrade; a trigger or control page that finds one by name must use the new
  name (references by id are not affected).
* Bad, because a device renamed by hand to something that already starts with the prefix is indistinguishable from one
  the plugin named.

* Neutral, because three things are not verified on a live server: that a rename through `replaceOnServer` leaves the
  device's states untouched, how a server reports a duplicate name (the tests assume an error is raised), and whether a
  text field keeps trailing whitespace (the default `Rule: ` depends on it).

### Confirmation

Tests cover a new device, a missing setting, a blank setting, the once-only rename of an existing device, no doubling, a
person's rename across passes and a restart, a changed setting with and without a hand rename, a name clash, a rename that
fails (the rule keeps running and the rename is retried), and a device that cannot be looked up.

## Pros and Cons of the Options

### B. Rely on the folder, a tag or the device type

* Bad, because the folder is lost when the device is moved, and not every client shows tags or types.

### C. Keep the prefix for ever

* Bad, because it overrides a person's own naming.

## More Information

* ADR-0004: `docs/adr/0004-each-automation-is-an-indigo-device-with-a-soft-gate.md`
* Running it: `docs/running.md`

## For AI agents
- DO: name a rule by its spec's name in logs and replies, not by its prefixed device name.
- DON'T: rename a device the plugin has already applied the current prefix to.
