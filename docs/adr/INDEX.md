# Architecture Decision Records

Format: [MADR 4.0.0](https://adr.github.io/madr/). Template: [0000-template.md](0000-template.md).
An Accepted ADR is never edited; a new ADR supersedes it.

<!-- adrlog -->

* [ADR-0001](0001-record-architecture-decisions.md) - Record architecture decisions in this repository (accepted)
* [ADR-0002](0002-automations-are-text-specs-owned-by-the-plugin.md) - Automations are text specs owned and run by the plugin (accepted)
* [ADR-0003](0003-no-llm-inside-the-plugin.md) - The plugin makes no LLM calls; the user's own AI client authors (accepted)

* [ADR-0004](0004-each-automation-is-an-indigo-device-with-a-soft-gate.md) - Each automation is an Indigo device, and its switch is a soft gate (accepted)
* [ADR-0005](0005-automation-devices-carry-a-name-prefix.md) - Automation devices carry a name prefix (accepted; amends the naming in ADR-0004)
* [ADR-0006](0006-dashboard-is-a-static-page-fed-by-a-data-file.md) - The dashboard is a static page fed by a data file the plugin writes (accepted)
* [ADR-0007](0007-spec-versions-are-kept-by-the-plugin-as-plain-files.md) - The plugin keeps previous versions of each spec itself, as plain files (accepted)
* [ADR-0008](0008-the-device-is-a-rules-only-switch.md) - A rule's Indigo device is its only switch; the spec's enabled field is removed (accepted; amends the "both must be on" rule in ADR-0004)
* [ADR-0009](0009-device-policy-at-the-apply-boundary.md) - The device policy is enforced at the apply boundary, and ships with the first write action (accepted)
* [ADR-0010](0010-the-dashboard-may-switch-a-rules-device.md) - The dashboard may switch a rule's device on or off, and does nothing else (accepted; amends the read-only rule in ADR-0006)
* [ADR-0011](0011-run-history-is-kept-per-rule-and-merges-only-close-identical-runs.md) - The run history is kept per rule and merges only runs that are close together and identical (accepted; amends the run-history details of ADR-0006)
* [ADR-0012](0012-unless-and-list-comparisons-say-not-these-directly.md) - `unless` and the list comparisons say "not these" directly (accepted; adds to the `if` grammar)
* [ADR-0013](0013-no-hard-approval-gate-the-plugins-own-sentence-is-the-check.md) - No hard approval gate; the plugin's own sentence is the check (accepted; decides the later option named in ADR-0004, ADR-0009 and ADR-0010)
* [ADR-0014](0014-a-rule-names-its-notification-action-directly.md) - A rule names its notification action directly; plugin actions are checked against the other plugin's action file (accepted; amends the M5 list in ADR-0013)
* [ADR-0015](0015-plugin-action-settings-are-shown-not-hidden.md) - Plugin action settings are shown on the dashboard and in the sentence, not hidden (accepted; supersedes the "settings hidden" clause of ADR-0006)
* [ADR-0016](0016-an-agent-may-remove-the-device-of-a-deleted-rule.md) - An agent may remove the device of a rule that no longer exists, through an action that shares the menu item's code (accepted; amends the `delete` clause of ADR-0009)

<!-- adrlogstop -->
