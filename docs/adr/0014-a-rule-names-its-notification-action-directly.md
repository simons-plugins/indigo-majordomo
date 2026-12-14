---
parent: Decisions
nav_order: 14
title: "ADR-0014: A rule names its notification action; plugin actions are checked against Actions.xml"

status: "accepted"
date: 2026-12-14
decision-makers: Simon Clark
consulted: none
informed: none
---
# ADR-0014: A rule names its notification action; plugin actions are checked against Actions.xml

## Context and Problem Statement

PRD section 7 and the milestone M5 list in ADR-0013 planned notify routes: a name set up once in the settings that maps
a notification's `title` and `message` onto one plugin's send action and its own field names, so that a rule says
`notify` `via` that name. On reflection a route hides where an alert goes behind a name whose meaning can change
without the rule changing. An Indigo trigger already carries its own action settings, and with the kept versions
(ADR-0007) a change of destination written into the rule is a visible new version, with a reason.

What is actually new is that an agent, not the person, must now know another plugin's action id and its field names,
and Indigo offers no call to check them. Until now a mistake showed only when the rule ran: `executeAction` does not
report a wrong action id unless it waits, and a prop name the action does not know is silently dropped. Only the
plugin's installed-and-enabled state was checked.

How should a rule send a notification, and how can a wrong action id or field name be found before the rule runs?

## Decision Drivers

* Where an alert goes should be readable in the rule itself, and a change of it visible in the rule's history.
* A mistake an agent makes about another plugin's action must be found when the rule is written, not when it runs.
* What could not be checked must be said in the reply, never read as a pass.
* The smallest change: no new settings, no new devices, no new kinds of object to keep in step with a rule.

## Considered Options

* A. Notify routes as Indigo devices, one per route.
* B. One default route in the plugin's settings.
* C. No routes. A rule names its notification action as a `plugin_action` step, and `validate`, `apply` and `rollback`
  check that step against the other plugin's own Actions.xml (this decision).
* D. Do nothing: keep checking only that the plugin is installed and enabled.

## Decision Outcome

Chosen option: "C". Notify routes are not built. `notify` stays as it is (the only route is `log`; the format still
accepts a list), and a notification to a phone or by email is a `plugin_action` step for the plugin that sends it.

`validate`, `apply` and `rollback` check each `plugin_action` step against the other plugin's
`Contents/Server Plugin/Actions.xml`, after the existing check that the plugin is installed and enabled has passed (a
plugin that is not installed or not enabled keeps its existing problem, and its file is not read):

* **Refused.** An action id that is not in a cleanly read file that lists at least one action is a problem of kind
  `not_found` at `then[i].plugin_action.action_id`. The message names the plugin, and the closest ids the file lists
  (up to 3), or when none is close, up to 10 of them and how many more there are.
* **Warned.** A prop whose name is not one of the action's real input fields (every `Field` under its `ConfigUI` whose
  `type` is not `label` or `separator`), when the action declares at least one: a warning of kind `unknown_prop` at
  `then[i].plugin_action.props.<name>`, naming the closest declared field and listing the declared ones (up to 20).
  An action that has a `deviceFilter` when the step names no `device`: a warning of kind `needs_device` at
  `then[i].plugin_action`.
* **Not checked, and said so** in `notChecked`: when the file could not be read (no plugin folder, missing, too big,
  not XML, a DOCTYPE or entity or NUL, a link out of the plugin's folder, an I/O error, or anything unexpected) or lists
  no actions, the id is not checked (entry on `.action_id`, with the reason in plain words) and nothing is refused;
  when the action declares no fields, its prop names are not checked (entry on `.props`); and always, when the step
  has props, that their values, and which fields the action needs, are not checked.

Warnings are a new list, `warnings`, in the replies of `validate`, `apply` and `rollback` (always present, `[]` when
none; each item has `path`, `kind` and `message`, like a problem). A warning never blocks and never changes `valid`,
`ok`, `written` or `sentence`. When a successful reply has one, its `note` gains a sentence telling the agent to read
`warnings` and tell the person; the note's wording is true whether or not the rule is already running. The
list holds at most 20 warnings, then one item of kind `more_warnings` saying how many were left out, and the note
gives the true count. `explain` given a spec runs the same check: it refuses a wrong action id as `validate` does and
carries `warnings` too (for a loaded rule, which is not reviewed, `[]`). `list`, `get` and loading a file from disk are
unchanged.

Why a prop is only a warning: a plugin may read a prop it does not declare. This plugin's own actions take `spec` and
`id` with only a label in their ConfigUI. A refusal would block a working rule; a warning still tells the agent, and
through it the person, about the likely typo.

The file is read with the same guards as the lookup of display names (`docs/dashboard.md`, section "Names of another
plugin's actions"): a size cap, a path that must stay inside the plugin's folder, no DOCTYPE, ENTITY or NUL, and only
the root's own `Action` children. There is one reader for both uses, so the guards cannot drift apart. The names lookup
keeps its contract (it never raises, its cache and its lifetimes are unchanged). The check can tell a file that was
read and parsed from one that could not be, and never turns the second into "action not found" or into "fine".

Details that matter to the check: an `<Action>` with neither a `Name` nor a `CallbackMethod` is a separator in the
plugin's action menu, not an action, so it is refused, never suggested and never listed; when two actions share an id
the first is used (Indigo's own choice is not documented); ids and field names in messages are quoted exactly, and a
listed id that differs from the asked one only in spaces or in upper and lower case is said to; and each step is
reviewed on its own, so one that fails unexpectedly is logged and gets its own `notChecked` entry while what the other
steps found is kept. A file that could not be read in an unexpected way is logged at warning level, once per call.

Loading a spec file from disk is unchanged (the action is not checked on load), and so is the engine at run time.

This ADR amends the M5 list in ADR-0013 without editing it: its item 1, notify routes, is dropped, and the action and
field check described here replaces it. M5 is now this check, and the device policy checked when a rule runs.

### Consequences

* Good, because where an alert goes is written in the rule, and changing it is a new version with a reason.
* Good, because a wrong action id is refused when the rule is written, with the ids the plugin does list.
* Good, because every case that could not be checked is a visible `notChecked` entry.
* Good, because no new setting, device or object is added.
* Bad, because prop values, and which fields an action needs, are still not checked: Indigo's files do not say.
* Bad, because a plugin that declares none gets no prop check, and one whose declared ConfigUI is replaced at run
  time can get a false `unknown_prop` warning (it is only a warning for that reason).
* Bad, because warnings are advisory, and the rule may already be running when they are read (the start setting is
  on, the changed-file setting is "keep", or the text was identical to what is loaded).
* Bad, because only 20 warnings are listed; the rest are counted in a `more_warnings` item and the note.
* Bad, because the action name shown in `sentence` comes from the names lookup's cache and can lag a plugin update by
  up to ten minutes. It is display only, never the verdict: the check reads the file afresh.
* Bad, because the check trusts a file on disk, which can differ from what a running plugin accepts until it restarts.
* Bad, because the rule is tied to one plugin and must be rewritten to change destination. Accepted: that is the point.
* Bad, because the `notify` step stays log-only (the only route is `log`; the format still accepts a list), so the
  step type says less than its name suggests.
* Neutral, because routes can still be added by a later ADR if rules turn out to repeat one action many times.

### Confirmation

* `tests/test_plugin_action_check.py` pins: a wrong action id refused by `validate`, `apply` (nothing written) and
  `rollback`, with exact messages; each way the file cannot be read (missing folder, no folder path, missing file, too
  big, not XML, DOCTYPE, NUL, a link out of the folder, an I/O error, an unexpected exception) not refused and a
  `notChecked` entry with its reason; a file with no actions; an unknown prop and a missing device as warnings that
  leave `valid`, the write and `sentence` alone and lead `note` with the count; an action with no declared fields;
  a disabled or uninstalled plugin keeping its old problem with its file never read; `warnings` present on every reply
  shape of the three actions.
* The same file pins: a separator refused, never suggested or listed, and a file of only separators not a refusal;
  quoted ids and the spaces and case sentences; the cap of 20 with `more_warnings` and the true count in the note;
  one step's unexpected failure kept apart from the others (and logged with its rule, path, plugin and action); an
  unexpected read failure logged once per call and an expected one not logged; `explain` of a spec carrying
  `warnings` and refusing a wrong id, and of a loaded rule carrying `[]`; and a spec file with a wrong id still
  loading.
* The existing tests of the names lookup pass unchanged.

## Pros and Cons of the Options

### A. Notify routes as Indigo devices

* Good, because a rule would say only `via` a name.
* Bad, because the name hides where an alert goes, and its meaning can change without the rule changing.
* Bad, because it needs a new device type and its own configuration to keep in step.

### B. One default route in settings

* Good, because the simplest rule text: `notify` with no `via`.
* Bad, because the destination is outside the rule and its history, and one route fits few homes.

### D. Do nothing

* Good, because there is nothing to build.
* Bad, because a wrong action id or field name is found only when the rule runs, and Indigo does not report it.

## More Information

* ADR-0007 (kept versions) and ADR-0013 (the sentence, and the M5 list this amends).
* Indigo's documentation for Actions.xml: https://docs.indigodomo.com/2026.1/plugin-dev/reference/xml/actions/

## For AI agents

* Look a plugin's action up first (the MCP Lite tool `list_plugin_actions` lists its actions and field names), and
  write a notification as a `plugin_action` step. Do not use `notify` `via` for anything but `log`.
* After `validate`, `apply` or `rollback`, read `warnings` and `notChecked`, and tell the person what they say.
