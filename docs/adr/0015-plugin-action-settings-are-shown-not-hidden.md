---
parent: Decisions
nav_order: 15
title: "ADR-0015: Plugin action settings are shown, not hidden"

status: "accepted"
date: 2026-12-16
decision-makers: Simon Clark
consulted: none
informed: none
---
# ADR-0015: Plugin action settings are shown, not hidden

This supersedes one clause of ADR-0006: that the dashboard shows each rule's spec "with the values of plugin action
settings hidden" because "a webhook address, token or phone number would sit there". The rest of ADR-0006 stands, and
it is not edited.

## Context and Problem Statement

The dashboard replaced the values of a plugin action's settings (`props`) with `…`, in the rule's spec and in every
diff, and the generated sentence said only how many settings a step carried. On a waiting rule the approval box says
"Read what changed, then approve it", and then showed `"title": "…"`, `"body": "…"`. The person could not read what
they were approving, and a correctly saved rule looked as if it had been saved empty (issue #26). Should the values be
hidden?

## Decision Outcome

No. The values are shown, on the dashboard and in the sentence.

* A rule's settings are what its author typed into the rule. A plugin's credentials live in that plugin's own
  configuration, not in an action's settings, and an agent writing a rule over MCP has no secret to put there.
* The same values are already returned in full by the `get` action, so hiding them on the page protected nothing the
  agent surface did not already give.
* The page is served only to signed-in users and holders of an API key (ADR-0006).
* The cost of hiding was concrete: an approval the person could not read.

What changes:

* The spec in the data file, and every diff the page shows (history and what changed in a waiting rule), carry the real values.
  A changed setting is an ordinary changed line. The special note for a change "only in hidden settings" is gone; the
  data file's `spec_note` stays, and is empty unless there is no spec to show.
* The sentence (`validate`, `apply`, `rollback`, and the page's lead) and `explain` state a plugin action's settings by
  name and value, in the spec's order and in brackets: `with settings (title 'Tumble dryer', playSound true)`. Text is
  quoted, booleans and numbers are plain, a list or object is compact JSON, a value is cut at 120 characters, and one
  step's list stops at about 300 characters with `and N more settings`, so no later step is pushed out of the sentence. The one-line
  `summaryLine` keeps the count (`with 2 settings`), because it is limited to 200 characters in all.

### Consequences

* Good, because the person reads what they approve.
* Bad, because a secret that someone does put in a rule's settings is now visible to everyone the page is served to, in
  the sentence an agent shows, and in kept versions' diffs. The rule is: do not put one there.

## For AI agents

* DON'T put a token, password or webhook address in a plugin action's `props`; use the other plugin's own configuration.
* DO show the person `sentence` as given: it now lists the settings.
