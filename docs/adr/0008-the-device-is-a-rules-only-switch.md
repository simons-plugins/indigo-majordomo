---
parent: Decisions
nav_order: 8
title: "ADR-0008: A rule's Indigo device is its only switch; the spec's enabled field is removed"

status: "accepted"
date: 2026-12-08
decision-makers: Simon Clark
consulted: none
informed: none
---
# ADR-0008: A rule's Indigo device is its only switch; the spec's enabled field is removed

This amends ADR-0004's rule that "a rule runs only when its spec says `enabled` **and** its device is on", and its
rejection of option C ("the device is the only switch"). ADR-0004 is not edited.

## Context and Problem Statement

A rule has had two switches: `enabled` (true or false, in the spec text) and its Indigo relay device (on, off or
waiting). A rule ran only when both were on, and a rule that was on in Indigo but `enabled: false` in its file showed a
display text of "disabled" so that a person switching it on was not misled. Is the second switch worth having?

`enabled` is older than the devices. It was added when the spec was the only place a rule could be stopped, and it would
not have been added had devices existed first. Nothing uses it: every live rule and every example says `true`. It is a
second thing to check when a rule does not run. And since any caller with ordinary Indigo device control can switch the
device, `enabled: false` gave an author nothing they could not already do with the device.

## Decision Drivers

* When a rule does not run, there should be one place to look.
* A rule's state must be what Indigo shows, on every client, and not depend on a field in a file.
* A change must not leave a rule running that its author believes is off.
* Few people are affected: the plugin is pre-release and the files in use are known and rewritten with this change.

## Considered Options

* A. Keep both switches, and make the display clearer.
* B. Keep both, and refuse to switch the device on while the spec says `enabled: false`.
* C. The device is the only switch: the `enabled` field is removed from the format.

## Decision Outcome

Chosen option: "C", because it removes a second switch that nothing used and that the first could always override in
practice, and leaves one answer to "is this rule on?", the one Indigo already shows everywhere.

* **The spec.** `enabled` is removed from the format outright. It is no longer a known top-level key, so a spec that
  carries it, with any value (true included), is refused by the ordinary unknown-key check, with its generic message
  (`unknown key 'enabled'; allowed keys here: ...`). There is no special case in validation.
* **No compatibility path.** The plugin is pre-release and has one known user, whose rule files are rewritten without the
  line in the same change of version (2026.9.0). Accepting `true`, or refusing only `false`, would be code, tests and
  documentation kept for nobody. The cost is that a file still carrying the line fails to load until the line is removed;
  `docs/running.md` says to delete it before installing.
* **Why a refusal, not an ignore.** Ignoring the key would leave a rule running that its author believes is off, which is
  the one outcome this change must not allow. A file that fails validation is handled as any other edit that stops
  validating: a version already loaded is taken out of the engine ("the file no longer loads"), the file is listed as
  failing with the reason (`list`, `status.json` and the log), and the rule's device shows `problem` (so does the
  dashboard). The device is kept. When the line is removed the rule loads again and, as after any failed load, is
  `waiting` to be switched on.
* **The engine** knows only "switched". The rule's device states, the replies (`list`, `get`, `explain`), `status.json` and
  the dashboard drop the `enabled` notion: the `specEnabled` device state, the `disabled` display text and dashboard
  status, and the `enabled` key in replies are removed rather than left as a key that is always true.
* **Existing devices** that still carry a `specEnabled` state are refreshed on start (`stateListOrDisplayStateIdChanged`
  is already called for every started automation device, ADR-0004), after which the server no longer lists the state, and
  the plugin never writes it.
* **The planned `enable` agent action is dropped.** It was never built. A rule is switched on and off through its device.

### Consequences

* Good, because a rule has one on/off and every surface agrees with it.
* Good, because there is one fewer field for an agent to get wrong and one fewer state to explain.
* Good, because a stale `enabled: false` cannot make a device that shows "on" quietly not run.
* Bad, because "paused" is no longer recorded in a rule's text or in its kept versions (ADR-0007): it lives only in Indigo,
  on the device. Restoring an old version of a rule does not restore whether it was paused.
* Bad, because a file that still has an `enabled` line, of any value, used to load and now fails, and its rule stops until
  the line is removed. This is deliberate (see above); the known files are rewritten in the same change.
* Bad, because kept versions (ADR-0007) saved before 2026.9.0 hold the text as it was loaded, so they contain the `enabled`
  line, and one restored as it stands will not load until the line is removed.
* Neutral, because the gate remains soft (ADR-0004, PRD section 8): anyone who can switch an Indigo device can switch a
  rule on. This change neither adds to that nor removes any of it.

### Confirmation

Tests cover that a spec with an `enabled` key, true or false (and any other value), is refused as an unknown key with the
generic message, by validation, by `explain`, by the engine and as a new file (no device is made); that a spec without it
loads and runs when the device is on and not when it is off; that a running rule edited to add the line stops, is reported
as failing and shows `problem`, and comes back waiting when the line is removed; that a device that still carries
`specEnabled` starts cleanly and the state is never written; that the replies, `status.json` and the dashboard carry no
`enabled` or `disabled`; and that the engine runs a rule on its switch alone.

## Pros and Cons of the Options

### A. Keep both, display clearer

* Bad, because it keeps a second switch, and a second place to look, for no use anyone has.

### B. Keep both, refuse switching on while `enabled` is false

* Bad, because the device is then not the on/off it appears to be, and a refused switch is a surprise on a phone, where
  nobody can see why.

## More Information

* ADR-0004: `docs/adr/0004-each-automation-is-an-indigo-device-with-a-soft-gate.md`
* ADR-0007: `docs/adr/0007-spec-versions-are-kept-by-the-plugin-as-plain-files.md`
* Spec format: `docs/spec-reference.md`; running it: `docs/running.md`; what agents see: `docs/agent-actions.md`

## For AI agents
- DO: stop a rule by switching its Indigo device off; there is no field in the spec for it.
- DO: leave `enabled` out of every spec.
- DON'T: add an `enabled` key to a spec (any value): it is an unknown key and the file will not load. Do not read `enabled`
  from a reply: it is no longer returned.
