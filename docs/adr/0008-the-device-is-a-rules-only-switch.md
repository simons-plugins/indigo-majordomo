---
parent: Decisions
nav_order: 8
title: "ADR-0008: A rule's Indigo device is its only switch; the spec's enabled field is retired"

status: "accepted"
date: 2026-12-08
decision-makers: Simon Clark
consulted: none
informed: none
---
# ADR-0008: A rule's Indigo device is its only switch; the spec's enabled field is retired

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
* Files already written must keep loading where that is safe.

## Considered Options

* A. Keep both switches, and make the display clearer.
* B. Keep both, and refuse to switch the device on while the spec says `enabled: false`.
* C. The device is the only switch: the `enabled` field is retired.

## Decision Outcome

Chosen option: "C", because it removes a second switch that nothing used and that the first could always override in
practice, and leaves one answer to "is this rule on?", the one Indigo already shows everywhere.

* **The spec.** `enabled` stays a known key so existing files keep loading. Absent or `true` is accepted and has no
  effect. `enabled: false` is a validation error whose message says the field is retired and that the rule is stopped by
  switching its Indigo device off. A value that is not true or false keeps its existing error.
* **Why refuse `false` and not ignore it.** Accepting it and ignoring it would leave a rule running that its author
  believes is off, which is the one outcome this change must not allow. A file that fails validation is handled as any
  other edit that stops validating: a version already loaded is taken out of the engine ("the file no longer loads"), the
  file is listed as failing with the reason (`list`, `status.json` and the log), and the rule's device
  shows `problem` (so does the dashboard). The device is kept. When the line is removed the rule loads again and, as after any failed load,
  is `waiting` to be switched on.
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
* Bad, because a file with `enabled: false` that used to load now fails, and the rule stops until the line is removed. This
  is deliberate (see above); nothing in use is known to carry it.
* Neutral, because the gate remains soft (ADR-0004, PRD section 8): anyone who can switch an Indigo device can switch a
  rule on. This change neither adds to that nor removes any of it.

### Confirmation

Tests cover that `enabled: false` is refused with a message that says what to do and a non-boolean keeps its own error;
that `true` and an absent field both load and run when the device is on; that a running rule edited to `enabled: false`
stops, is reported as failing and shows `problem`, and comes back waiting when the line is removed; that a device that
still carries `specEnabled` starts cleanly and the state is never written; that the replies, `status.json` and the
dashboard carry no `enabled` or `disabled`; and that the engine runs a rule on its switch alone.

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
- DO: leave `enabled` out of a new spec.
- DON'T: add `enabled: false` to a spec, or read `enabled` from a reply: it is refused and no longer returned.
