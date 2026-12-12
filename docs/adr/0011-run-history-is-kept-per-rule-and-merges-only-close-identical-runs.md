---
parent: Decisions
nav_order: 11
title: "ADR-0011: The run history is kept per rule and merges only runs that are close together and identical"

status: "accepted"
date: 2026-12-12
decision-makers: Simon Clark
consulted: none
informed: none
---
# ADR-0011: The run history is kept per rule and merges only runs that are close together and identical

This amends the details of ADR-0006 that describe the run history: one bounded list in which "consecutive identical
runs of a rule are one record with a count", and "5 runs per rule" in the data file. ADR-0006 is not edited, and its
decision (a static page fed by a data file, a history that survives a restart and says when it was lost) stands.

## Context and Problem Statement

A rule ran at 20:30 and again at 22:00. The page said "Runs (2)", then "Runs, newest first (1)", then showed one card
saying "20:30 to 22:00, ran 2 times, Fired by: At 22:00". The 20:30 firing was never shown, and the trigger shown
belonged only to the later one. The cause was the storage: consecutive records of one rule and outcome were merged
whatever the gap and whatever the trigger, one list of 300 records was shared by every rule, and only 5 per rule were
published. A busy rule could also push every other rule's records out of the list.

How should the history be kept so that every firing a reader sees is its own, a flood still costs little, and one
rule cannot hide another's runs?

## Decision Drivers

* A card must never claim a time, or a trigger, that is not its own.
* A rule that fires every second must not flood the file.
* A rule that mostly checks and does nothing must not push out the runs that acted.
* The caller reading the page, or an agent reading the file, believes what it is told.

## Considered Options

* Keep one shared list and raise its size.
* Keep a list per rule, with separate limits for runs that acted or failed and runs that did nothing, and merge only
  identical runs that are close together.
* Store every firing, with no merging.

## Decision Outcome

Chosen option: "a list per rule, merging only identical runs close together", because it is the only one that bounds
the file, keeps each rule's runs of each kind, and never shows a time or trigger that is not the card's own.

* Each rule keeps its last 20 records of each of three kinds: runs that started or failed, checks that did nothing, and
  the rest (missed reports, unknown, skipped). No kind pushes out another, and the file is also bounded as a whole when
  read.
* Two records of one rule are one, with a count and the first and last time, when they are consecutive for that rule
  (another rule's records in between do not keep them apart; a record of the same rule that is not identical does), the
  later started less than 15 minutes after the earlier one's last time, and they share the outcome, the spec version,
  the engine's note, the steps and their statuses, which `when` item fired (without the value it carried) and the same
  checks with the same true, false or unknown verdicts (without the values read). Both of the last two are stored keys
  worked out when the record is made. The merged record keeps the newest run's values, and the page says so.
* Merging happens once, at ingest. The data file is built from the stored records and never joins them again.
* A record of a run whose conditions were not met says which check stopped it and the value read; a record of a run that
  acted carries one sentence about its checks. A record saved before sentences were kept gets a fixed sentence by
  outcome only. Both are made in Python, from the engine's own condition tree, which now
  keeps `subject`, `op` and `target` on each device-state and variable check beside the `observed` value it already had.
* The data file is format version 3; the history file is version 2. A version 1 history is converted, with its merged
  records left merged and marked as of unknown spacing.

### Consequences

* Good, because each card is one firing or a stretch of unchanged ones, with its own time and trigger.
* Good, because a rule that checks a thousand times cannot evict its own runs that acted, or another rule's records.
* Good, because a device- or variable-triggered rule whose same check keeps stopping it is one record however its
  values move, so it neither fills its 20 slots nor causes a rewrite of the files on every firing.
* Bad, because a merged card shows the newest values only; the earlier readings in it are not kept.
* Bad, because the file can hold up to 60 records per rule (20 of each kind) rather than 300 in all.

### Confirmation

`tests/test_run_history_per_rule.py` pins the 14 minute, 15 minute and 90 minute cases, both limits, the version 1
conversion and the data file; `tests/test_check_verdict.py` pins the sentences and their degradation paths.

## More Information

Amends the run-history details of [ADR-0006](0006-dashboard-is-a-static-page-fed-by-a-data-file.md).

## For AI agents
- DO: keep each rule's records apart; a rule's history must never depend on another rule's activity.
- DO: say when a value was not read; an unread value is "unknown", never a guess.
- DON'T: merge runs whose result or trigger differs, or that are 15 minutes or more apart.
