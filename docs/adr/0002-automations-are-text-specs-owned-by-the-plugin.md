---
parent: Decisions
nav_order: 2
title: "ADR-0002: Automations are text specs owned and run by the plugin"

status: "accepted"
date: 2026-12-06
decision-makers: Simon Clark
consulted: none
informed: none
---
# ADR-0002: Automations are text specs owned and run by the plugin

## Context and Problem Statement

Indigo users report moving to Home Assistant because an AI agent can build
their whole setup there. Home Assistant's own AI tools cannot create or edit
automations; its documentation says so. What makes it agent-programmable is
that automation logic is plain text on disk, there is a validating write path
that reloads a single automation, and every run leaves a machine-readable
trace. Community tools and coding agents do the authoring on top of that.

Indigo's native automations offer none of the three. As of Indigo 2026.1:

* Action steps and conditions on triggers, schedules and action groups can
  only be set in the Mac client. The Indigo Object Model documents action
  classes but no property to attach them to, and nothing for conditions.
* Schedules and action groups have no `create()`.
* The built-in MCP server publishes no configuration tools, by design. A
  separate configuration server is planned, with no date.

Where should an agent-authored automation live so an agent can write it,
check it and explain it without a person finishing the job in the Mac client?

## Decision Drivers

* An agent must be able to author the whole automation: what it watches, its
  conditions and what it does.
* The agent must be able to verify its own work. Unverified agent output is
  the main failure reported by Home Assistant users.
* Writes to a house must be safer than Home Assistant's, which has no
  confirmation step, no scoped tokens and no rollback.
* One general engine, not a custom plugin per need.
* Supported Indigo APIs only. Nothing that puts the Indigo database at risk.

## Considered Options

* A. The plugin owns automation specs as text files and runs them itself
* B. Native Indigo triggers created by script do the watching; the plugin does the rest
* C. Edit the Indigo database file
* D. Wait for Indigo's configuration MCP server

## Decision Outcome

Chosen option: "A. The plugin owns automation specs as text files", because
it is the only option that lets an agent author conditions and actions today
through supported APIs.

The plugin does all of its own watching: device changes, variable changes
and time. Option B is rejected, including as an optional bridge, because it
splits each automation across Indigo's database and the spec file.

### Consequences

* Good, because automations are text an agent can write, diff, version and
  roll back, with validation and traces owned by the plugin.
* Good, because safety rules are ours to design.
* Bad, because these are not native triggers: they do not appear in the Mac
  client's trigger list and Indigo's dependency check does not see them.
  Mitigated by representing each automation as a plugin device.
* Bad, because if Indigo ships its configuration server, part of this becomes
  redundant. Validation, traces, dry-run and the dashboard would remain.

### Confirmation

* An agent with only MCP access creates an automation with a condition and
  two actions, receives a validation error for a deliberate mistake, fixes
  it, and reads the trace of the first run, with no step in the Mac client.
* No automation needs a native Indigo trigger, schedule or action group to exist.

## Pros and Cons of the Options

### A. Plugin-owned text specs

* Good, because every part of an automation is authorable from code.
* Good, because it reproduces the three properties that make Home Assistant work for agents.
* Bad, because the automations are plugin-owned, not native.

### B. Native triggers do the watching

* Good, because the result is a real Indigo trigger, visible in the Mac client.
* Good, because the plugin would not need its own change subscriptions for those cases.
* Good, because duplicate, re-wire, move and delete work on Indigo 2026.1.
* Bad, because the action is whatever the donor carried. A trigger made this
  way shipped with its donor's notification text and had to be replaced by hand.
* Bad, because conditions cannot be set, and schedules and action groups
  cannot be created, so the plugin needs its own clock and conditions anyway.
* Bad, because one automation would live half in Indigo's database and half
  in the spec file. The halves can drift, and rollback covers only one.

### C. Edit the database file

* Good, because in principle everything is reachable.
* Bad, because it is unsupported, Indigo holds the database in memory and
  writes it lazily, and a bad edit risks the whole configuration.

### D. Wait for Indigo

* Good, because it would be native.
* Bad, because there is no date.

## More Information

* PRD: `docs/plans/PRD-indigo-majordomo.md`
* Indigo's stated boundary: https://docs.indigodomo.com/2026.1/user/mcp-control/
* Indigo Object Model, actions: https://docs.indigodomo.com/2026.1/scripting/reference/actions/
* Home Assistant, configuring with AI: https://www.home-assistant.io/common-tasks/general/configuring-with-ai/

## For AI agents
- DO: put automation logic in spec files that pass the plugin's validation.
- DON'T: create or depend on native Indigo triggers, schedules or action groups; the plugin does its own watching.
- DON'T: write to the Indigo database file.
- DON'T: add device lookup or device control tools; Indigo's built-in MCP server has them.
