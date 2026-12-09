---
parent: Decisions
nav_order: 10
title: "ADR-0010: The dashboard may switch a rule's device on or off, and does nothing else"

status: "accepted"
date: 2026-12-09
decision-makers: Simon Clark
consulted: none
informed: none
---
# ADR-0010: The dashboard may switch a rule's device on or off, and does nothing else

This amends ADR-0006's rule that the page is read-only and "must not be able to change a rule, a switch or a file".
ADR-0006 is not edited.

## Context and Problem Statement

The dashboard is where a person reads a rule that is waiting to be switched on, and what changed in it. To approve it
they must leave the page, find the rule's Indigo device in another client and switch it there. Reading and approving are
one act for the person, but the page makes them two. Can the page carry the switch, without giving up what made it
safe to leave open?

## Decision Drivers

* Whoever can open the page is already signed in to Indigo, or holds an API key, and can switch the device there. The page must add no power, only fewer steps.
* Approving belongs next to reading: the diff of a waiting rule is on this page.
* The gate in ADR-0004 is soft: anyone who can switch an Indigo device can switch a rule. The page must not pretend to make it harder or easier for an agent.
* ADR-0006's other drivers stand: nothing slow in a web request, no handler in the plugin, one data file, and all data shown as text.
* The page must never claim a state it has not seen.

## Considered Options

* A. Keep the page read-only (ADR-0006 as it is).
* B. One control: switch the rule's Indigo device on or off, sent to Indigo's own API with the credentials the viewer's page already has.
* C. A plugin HTTP handler that switches rules, and edits, deletes or rolls back as well.

## Decision Outcome

Chosen option: "B", because it removes a step where it matters (approving a rule the person has just read) and adds
nothing a signed-in person could not already do, while C would put a writing surface in the plugin that ADR-0006 and
ADR-0009 deliberately kept out.

* **One control.** The page gains exactly one thing it can do: switch a rule's own Indigo device on or off, with the
  device id the data file carries (`device_id`). It is sent to Indigo's own API (`POST /v2/api/command`, the messages
  `indigo.device.turnOn` and `indigo.device.turnOff`), not to the plugin. There is no edit, delete, apply or rollback
  from the page, no plugin HTTP handler, and still one data file read.
* **Credentials.** The request carries what the page already uses to read its data: the API key an app hands it
  (`window.INDIGO_CONFIG`, or `?api-key=`) as a bearer token, else the browser's signed-in session.
* **Switching on is confirmed.** It needs a confirm step that names the rule and repeats what it does (its generated
  lead sentence). Switching off needs none.
* **The page never flips its own display.** After a press it shows "Sent to Indigo. Waiting for the plugin to confirm."
  once, by the button, and the status changes only when a later data refresh shows the new state. If no change arrives
  within about a minute the page says so plainly ("The rule has not changed a minute after the switch was sent ...", without claiming more than the page knows)
  instead of pretending. A request Indigo refuses or cannot be reached is shown as failed, with the reason.
* **A rule in the problem state gets no switch**, only a line saying it cannot be switched on until the problem is fixed.
  (The plugin refuses the switch-on in that state in any case, ADR-0004.)
* **Honest limits.** This makes the soft gate easier for a person and does nothing about an agent switching the device
  itself; that remains the planned hard gate (PRD section 8). Safety now rests on reviewed code, not on the page being
  unable to act, so the page's code is held to the same review as the plugin's.

### Consequences

* Good, because reading a rule's diff and approving it happen in one place.
* Good, because the plugin gains nothing: no handler, no new thread, no second data file, no new write path.
* Bad, because the page is no longer incapable of acting. A defect in it (a wrong device id, a switch sent without the confirm) now matters, and is covered by tests and review, not by construction.
* Bad, because the page cannot see Indigo's own reply to a command once it is accepted: success is shown only when the plugin's next data write reflects it, which is normally a few seconds (a change of status is written at once; the page polls every 5 seconds) and which the page waits a minute for.
* Neutral, because the page needs a credential Indigo accepts for a command. In a signed-in browser whether the session alone is accepted for `POST /v2/api/command` is not stated in the Indigo documentation (the HTTP API page describes API keys; the WebSocket page says a session authenticates); if Indigo refuses it, the page says so rather than guessing, and an API key in the address (`?api-key=`) works.

### Confirmation

Tests check, on the page text: exactly two requests exist (the GET of the data file and the one POST to
`/v2/api/command`); the only messages are the two named above; a switch-on is sent only from the confirm step; there is
no optimistic status change (the status text is only ever set from data); the problem state has no switch; every
inserted text goes through `textContent`. Tests on the data check that `device_id` is the rule's own device. Not
testable without a live Indigo server: that Indigo accepts the command with the session or key, and the round trip to a
changed status.

## Pros and Cons of the Options

### A. Read-only

* Good, because the page cannot act at all.
* Bad, because approving means leaving the page where the diff is.

### C. A plugin handler

* Bad, because a request would run on Indigo's web threads and could wait on the engine or the store (ADR-0006).
* Bad, because it makes a second writing surface that must be kept to a policy by review.

## More Information

* ADR-0004 (the soft gate), ADR-0006 (the page and its data file), ADR-0007 (versions, which the diff is made from).
* The command format: the Indigo 2026.1 documentation pages `api/http.md` (`POST /v2/api/command`) and `api/messages.md` (`indigo.device.turnOn`, `indigo.device.turnOff`), at https://docs.indigodomo.com/2026.1/.

## For AI agents
- DO: keep the page's one control to the switch of a rule's own device, through Indigo's own API.
- DO: show a switch as done only after a data refresh shows it.
- DON'T: add an edit, delete, apply or rollback control, a plugin HTTP handler or a second data file read to the page without a new ADR.
- DON'T: treat the page's switch as a hard gate: an agent can still switch the device itself.
