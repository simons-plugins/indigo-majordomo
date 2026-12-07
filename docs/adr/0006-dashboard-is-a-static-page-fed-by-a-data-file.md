---
parent: Decisions
nav_order: 6
title: "ADR-0006: The dashboard is a static page fed by a data file the plugin writes"

status: "accepted"
date: 2026-12-07
decision-makers: Simon Clark
consulted: none
informed: none
---
# ADR-0006: The dashboard is a static page fed by a data file the plugin writes

## Context and Problem Statement

A person needs to see, from a phone or a desk, which rules exist, which are waiting for them, what each does in plain
English, and what ran recently and why. The plugin already knows all of it (the agent snapshot, the automation devices,
the engine's traces), but the engine's traces are in memory and are lost at a restart. How do we show it, safely and
without putting anything slow or writable in the way of the rules?

## Decision Drivers

* Read-only: the page must not be able to change a rule, a switch or a file.
* Nothing slow in a web request, and nothing that can delay a rule (PRD section 11, ADR-0004's threading rule).
* The logic (ordering, collapsing, counting, wording) must be testable without a browser.
* Rule names, summaries and log text are written by other people and by AI agents, so the page must never treat data as markup.
* "Recently" must not go blank at every restart, and a lost history must not look like a quiet house.
* The same pattern the other plugins in this ecosystem use for their pages.

## Considered Options

* A. A static HTML page in Indigo's Web Assets, fed by a JSON data file the plugin writes beside it.
* B. An HTTP handler in the plugin that builds the page or the data on each request.
* C. The page reads Indigo's own API and rebuilds the picture in the browser.

## Decision Outcome

Chosen option: "A", because it keeps every request away from the plugin: the web server only serves two files, and the
plugin writes the data on its own worker loop, where everything else already happens.

* **The page** `majordomo.html` (two tabs, Recently and Rules, side by side on a wide screen) is bundled in `Contents/Resources/pages/` and copied into
  `<Indigo install folder>/Web Assets/static/pages/` when it is missing or differs. A setting "Install and update the
  dashboard page" (default on) controls the copy; off means the plugin neither copies nor touches the page.
* **The data** `majordomo-dashboard.json` is written beside it, atomically (a temporary file, then `os.replace`), only
  when its content changed (a change that only moves the count or latest time of an existing row waits for the heartbeat),
  and at least every 30 seconds so the page can tell a quiet house from a stopped plugin. A
  final `running: false` is written at shutdown. The data is written whether or not the page is managed, so someone who
  hand-edits the page still gets live data.
* **Read-only.** The page has no controls and makes one request: a GET of its data file. It puts every piece of data on
  screen as text, never as markup (no `innerHTML`, no `eval`), and loads nothing from outside.
* **The logic is in Python** (`dashboard.py`, no `indigo` import): ordering, collapsing, counting and wording are
  tested. The page formats times in the browser's zone and nothing else.
* **No new thread, no callback, no handler.** Building and writing run as guarded steps at the end of the worker loop.
  Every failure (the install folder, the copy, the data write, the history) is a persistent problem with a stable key,
  retried, cleared when it works, and can neither stop nor delay a rule, nor touch the devices or the ledger.
* **Run history is persisted** because the engine's traces are memory only. The plugin keeps a bounded list of finished
  runs in `run-history.json` next to `status.json` (atomic writes; consecutive identical runs of a rule are one record
  with a count) plus a few facts per rule kept outside that cap (last run that acted, last check that did nothing, last failure, total, tracked since), so a rule's last line never depends on the capped list. The engine and its trace ring are not changed. A missing file is a normal first run. A file that cannot
  be read, or has a time that cannot be parsed, is reported, kept aside (`.bad`, never over an earlier copy), the list starts empty, and the data says history
  was lost and since when, which the page shows for a week.
* **Who can see it.** Indigo's web server serves the `static` folder only to signed-in users and holders of an API key (its
  web server documentation describes the `static` folder as served after authentication and the `public` folder as open to
  anyone; this page is never put in `public`). The file holds: rule names, summaries and descriptions; device and variable
  names; the current values that set a rule off or decided a condition; the text of notify steps and error text from Indigo or
  a plugin; the plugin's problem messages (which can include file paths); and each rule's spec as loaded, **with the values
  of plugin action settings hidden** (the names stay, the values become "…", and the page says so), because a webhook
  address, token or phone number would sit there. Anyone who can open the page learns about the house, so do not expose the
  Web Assets folder, or a Reflector pointing at it, to people you would not show that to.
* **Apps that list pages.** The page carries the `indigo-page-name`, `indigo-page-icon` and `indigo-page-description`
  tags in its head, as other Indigo pages do, so apps that list the pages in Indigo's Web Assets pages folder, such as
  dom.io, can show it and open it in their own web view. It sends the API key an app hands it (`?api-key=` or
  `window.INDIGO_CONFIG`) as a bearer token with its one request and otherwise relies on the browser's signed-in session.

### Consequences

* Good, because the page cannot affect a rule, and a failing page or data write cannot either.
* Good, because the logic is unit tested and the page is a thin renderer.
* Good, because "Recently" survives a restart and says so when it could not.
* Bad, because the data is up to a couple of seconds behind, and the page polls every 5 seconds.
* Bad, because the data file is world-readable to anyone Indigo's web server admits, and carries names of devices.
* Bad, because the plugin keeps another durable file (`run-history.json`) next to the ledger and `status.json`.
* Neutral, because the size is bounded for rows and for what one run shows (at most 100 recent rows, 5 runs per rule, capped details) but not for rules: each rule adds its description and up to 20000 characters of spec, so the file grows with the number of rules.
* Neutral, because it has not been tried against a live Indigo web server here: the preview is a static server laid out
  the same way.

### Confirmation

Tests cover the ordering and counting, collapsing across and not across rules and outcomes, each kind of row and its
detail, unknown verdicts shown as unknown, the caps, a rule whose file is gone or failing, an unchanged file not being
rewritten except as a heartbeat, a failing write being a retried and cleared problem while a rule still fires, the page
copy (missing, different, same, setting off, failure), the history (restart, missing file, malformed file or time, facts outside the cap, write volume of a chatty rule), the hiding of plugin action settings, times in the repeated hour of a clock change, the final
`running: false`, and a static check of the page: no `innerHTML`, no `eval`, no external references, one fetch of its own
data file, and the tags above.

## Pros and Cons of the Options

### B. An HTTP handler in the plugin

* Bad, because a request would run on Indigo's web threads and could wait on the engine or the store.
* Bad, because it adds a surface that must be kept read-only by review rather than by construction.

### C. The page reads Indigo's API

* Bad, because the page would have to reconstruct what the plugin already knows, and could not show the plugin's own state, traces or problems.
* Bad, because the page would hold an API key with wider reach than it needs.

## More Information

* Format and behaviour: `docs/dashboard.md`.
* ADR-0004 (the device switch and the threading rule), PRD sections 11 and 12.

## For AI agents
- DO: put any new ordering, counting or wording in `dashboard.py` and test it, not in the page.
- DO: report every failure of the page install, the data write or the history through the problems mechanism, with a stable key.
- DON'T: add a control, a second request, or an HTTP handler to the dashboard without a new ADR.
- DON'T: insert data into the page as markup.
