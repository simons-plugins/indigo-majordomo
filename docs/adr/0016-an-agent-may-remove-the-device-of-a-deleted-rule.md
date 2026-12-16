---
parent: Decisions
nav_order: 16
title: "ADR-0016: An agent may remove the device of a rule that no longer exists"

status: "accepted"
date: 2026-12-16
decision-makers: Simon Clark
consulted: none
informed: none
---
# ADR-0016: An agent may remove the device of a rule that no longer exists

This amends one sentence of ADR-0009 (`delete`): that the rule's device stays "until the menu item that removes the
devices of deleted automations is run". The rest of ADR-0009 and ADR-0004 stands, and neither is edited.

## Context and Problem Statement

`delete` removes a rule's file and keeps its Indigo device, marked `problem`, because triggers or control pages may refer
to it. Removing such a device was a menu item in the Mac client. An agent working over MCP or the HTTP API cannot run a
menu item or delete another plugin's device, so after a `delete` the device was stranded until a person went to the Mac.
Should an agent be able to remove it?

## Decision Outcome

Yes, through a `remove_devices` action that runs the menu item's own code.

* An agent may remove the device of a rule that **no longer exists** (its file is absent and it is not loaded). Never the
  device of a rule that exists, including one whose file is present but failing or still loading: that is a refusal that
  says to `delete` first.
* The action and the menu item share one function, so they cannot drift. It refuses, and removes nothing, when the plugin
  cannot tell which devices are leftovers (still loading, the folder unreadable, the devices not yet known). Both got that
  guard with this decision; the menu item had only the still-loading one.
* A rule is gone only if its file is also absent from the disk at the moment of removal (a file written back since the last
  scan keeps its device), and an agent's call is refused after the plugin recreated a missing automations folder empty.
* `delete` itself still leaves the device. A rule deleted and then written again under the same id keeps the same device
  and anything that refers to it; removing it is a separate, later act.
* The device policy of ADR-0009 is about what a rule may *control*, and does not apply: the only device this removes is the
  plugin's own automation device of a deleted rule.
* The plugin does not ask Indigo what refers to a device before deleting it, as the menu item never did. The reply says
  that what referred to it will now refer to nothing.

### Consequences

* Good, because an agent can finish what it started (`delete`, then `remove_devices`) without a person at the Mac.
* Bad, because an agent that removes a device too soon breaks whatever referred to it. The two-step shape, the refusal for a
  rule that exists, and the note in the reply are the mitigation; a dependency check is a possible later decision.

## For AI agents

* DO call `delete` first and `remove_devices` only when the rule is not coming back.
* DON'T add a way to remove the device of a rule that still exists, or make `delete` remove the device.
* DO keep the menu item and the action on one function.
