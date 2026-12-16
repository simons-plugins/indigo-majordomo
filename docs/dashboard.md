# The dashboard

A page that shows your rules in plain English, what changed in them, and what they did recently, with one switch for
each rule's Indigo device. The decisions behind it are
[ADR-0006](adr/0006-dashboard-is-a-static-page-fed-by-a-data-file.md) (the page and its data file) and
[ADR-0010](adr/0010-the-dashboard-may-switch-a-rules-device.md) (the switch, which amends ADR-0006's read-only rule).

## Opening it

```
http(s)://<your Indigo server>/static/pages/majordomo.html
```

Indigo's web server serves the `static` folder only to signed-in users and holders of an API key (see its web server
documentation); the page is never put in the `public` folder, which is open to anyone.

**What the page and its data contain.** Anyone who can open the page learns about your house. The data file holds:

- rule names, their one-line summaries and their plain-English descriptions;
- device and variable names;
- the current values that set a rule off or decided a condition (for example "now 35", or "cannot read: ..."), and the
  reasons given for an unknown verdict;
- the text of notify steps and any error text Indigo or a plugin gave when a step failed;
- the plugin's problem messages, which can include file paths on the Indigo Mac;
- the reasons given for each kept version of a rule, and the lines that changed between versions (the values of plugin
  action settings are shown like any other line, ADR-0015);
- each rule's spec file as loaded, in the data file, **with the values of plugin action settings shown** (they are what
  the rule's author typed into the rule, and `get` returns the same text; the page itself shows the diffs, the sentence
  and the Does lines, which carry them too). A plugin's own credentials belong in that plugin's configuration, not in an
  action's settings, so do not put a secret in a rule.

Do not expose the Web Assets folder, or an Indigo Reflector that points at it, to people you would not show that to.

The page carries the `indigo-page-name`, `indigo-page-icon` and `indigo-page-description` tags, so apps that list pages
from Indigo's Web Assets pages folder, such as dom.io, can show it and open it in their own web view.

## What you see

One column on a phone; on a wide screen (about 900 pixels and up) the list of rules is on the left and the open rule is
beside it. The address remembers where you are (`#rule/<id>`, with `/runs` or `/history` for the other views), so a
reload keeps it and back and forward work.

- **Header**: the time the data was written and a count line, such as "5 rules · 3 on · 2 off".
- **Notices and banners** under it, only when something needs you: the page is stale or cannot load its data, rules
  waiting to be switched on or with a problem (tap one to open it), and problems of the plugin itself.
- **The list**, grouped "Needs you" (waiting and problem), "On", "Off". Each row has the rule's name, its status in
  words and colour, and a short generated line saying what starts it.
- **A rule**, in one flow:
  - the title, the rule's id, and a status line: the status and what it means, when it last ran, and which kept version
    is loaded;
  - **the switch** (below);
  - for a rule that is waiting, **What changed** directly under the status, with **Approve and switch on** directly under
    the diff. It compares the loaded rule with the version that last ran, when the history knows it (runs record the
    version they used, from this build on), else with the previous kept version (the plugin does not record which
    version was last switched on, and the page says so), else, for a brand-new rule, shows the whole rule as new. A
    changed plugin action setting is an ordinary changed line in the diff, with its real values (a line longer than 200
    characters is cut around the first place its old and new forms differ, and a pair that still reads the same says
    so), and the page says "no change to the rule itself" only for a change in layout alone;
  - the **lead sentence**: one generated sentence saying when the rule acts and what it does, built only from the
    rule's own starts, conditions and steps, never from its description. It names every step in order and never merges
    or moves a delay. A step that runs another plugin's action ends with its settings by name and value, in the spec's order
    in brackets (`with settings (title 'Tumble dryer', body 'The tumble dryer has finished.', playSound true)`). A text
    value is cut at 120 characters (ending `…'`), a list or object is shown as compact JSON, and one step's list stops
    at about 300 characters with `, and N more settings`, so a later step is never pushed out. A rule whose run mode is `restart` or `queue` ends with one more sentence
    (`If it fires again while still running, it starts over.` or `... the new run waits its turn.`). It is kept to 1000
    characters: when it would be longer, the steps that control something are kept first and the rest are counted
    (`and 3 more steps`). The write actions reply with the same sentence (see
    [agent-actions.md](agent-actions.md));
  - the **Author's note**, the rule's own `description` text, kept apart and labelled "Written by the rule's author. The plugin
    does not check it.";
  - three views, **Rule**, **Runs** and **History**. Rule shows **Starts**, **Only if** (absent when there are no
    conditions) and **Does** as plain-English lines, then **Other rules that use these devices**, then the last few runs;
  - **Other rules that use these devices** are the other rules that name any of the same Indigo devices, each with its
    status. It matches devices named directly in the rules. It does not see variables, action groups or devices inside
    another plugin's action settings, and the page says so. A rule whose spec is not loaded cannot be compared, and the
    note says so;
  - **Runs** lists one card per record, newest first, up to 20 of each kind per rule in the data. The tab says
    "Runs (N)" and the heading "N runs, newest first", or "N runs in M rows, newest first" when some cards stand for
    several runs, so the two numbers are always the same runs. Each card reads, top to bottom:
    - the outcome (**Ran**, **Did not run**, **Failed** ...) and the time, to the second ("11:09:41", "yesterday
      20:30:00"; every other time on the page stays to the minute). A card for one run shows its time; for two runs "A and
      B"; for more "N runs between A and B", and, when the plugin kept them as runs less than 15 minutes apart, "each less
      than 15 minutes after the one before". A card for several runs adds "Details are from the latest run.";
    - **Why:** one plain sentence, made by the plugin: why the rule did not run ("it only runs on weekdays, and it was
      Saturday.", "houseMode was away, and it must not be.") or what let it run ("Dishwasher Connect was Ready.");
    - **Started by:** what set it off, in words ("the 22:00 time", "Dishwasher Connect operationState changed to Run"),
      and the version it used ("Version not recorded" for a run from before versions were noted);
    - **Did:** the steps, with what each did or its error, only on a card whose run started (ran, failed, cut short). A
      run that did not start has no list of steps;
    - **Checks:** what the rule needs and what was found, one line each, with a mark: **✓** needed and met, **✗** needed
      and not met, **?** could not be checked ("✓ Dishwasher Connect operationState must not be Run, DelayedStart, Pause
      or Finished. It was Ready."). A mark always means good for the rule running: a `not` over several checks is one
      "must not be" line for each ("✗ houseMode must not be away. It was away." and "✓ alarmArmed must not be true. It
      was false."), so a ✓ never sits beside a statement that could be read as true. The marks are text with labels, and ✗ is amber, not red; red is for failed runs and
      failed steps. There is no true or false anywhere.
    A card from a file written by 2026.13.x has no list of checks and no **Started by** words: it shows its stored
    sentence as the reason exactly as it was stored (less only the engine's "[judged on ...]" note) and its trigger text;
    a row with no sentence at all shows its own words ("checked, did nothing"). A card whose plain words could not be made
    says so in the data and shows that older sentence; the plugin logs it once for the rule.
    Above the list, **All / Acted / Did nothing / Failed / Other** buttons filter the cards and show the number
    of runs in each (every card falls under exactly one, so they add up to All: Other holds missed reports, runs
    skipped, conditions that could not be decided and runs cut short). They work on the runs the data holds, and the page says when that is not all of the rule's history
    ("Showing 23 of the 60 runs recorded": the total is the runs kept plus the runs the history
    recorded as dropped). A data file written by 2026.13.0, which has no `runs_dropped_until`, still draws and shows no
    note; a data file of the previous format
    (version 2) still draws: its cards have no sentence and lead with their own words, and a file newer than the page
    is refused with a message that says so;
  - **History** lists the kept versions newest first (up to 8 are shown, of the 20 the plugin keeps; it says when some
    are left out) with their source (`apply`, `file` or `rollback`), reason and time, and a unified diff against the
    previous kept version. A diff is cut at 120 lines and a line at 200 characters, and the page says when it was cut. A
    version that is not JSON is listed without a diff, with the reason. If the versions cannot be read at all the view
    says so; it never shows an empty list instead.
  - Status is shown by word as well as colour: on, off, waiting, problem.

### Names of another plugin's actions

A step that runs another plugin's action is shown with display names, as `run "Send Note" (Messenger)` (with
its settings after it when it carries any, as in the lead sentence; a run's card, which is made from the step as run, says only
how many, `with 2 settings`): the action's
name read from that plugin's `Actions.xml`, then the plugin's display name. The page and the run records made from now on
use them; the `list` and `get` summary line, the device's summary and `explain` carry the ids (`explain` adds the names in
brackets). The ids are in the rule's spec block on the same page, which is where to check them if two plugins share a
name.

- A name can lag a plugin update or removal by up to 10 minutes. A lookup that fails for a moment makes the sentence
  fall back to ids (`run action sendNote of Messenger`, or with the plugin's id when its name is not known either), so it
  can flip between names and ids, and an open confirm dialog may say the rule changed.
- An action id the plugin does not list reads the same as an `Actions.xml` that could not be read:
  `run action <id> of <Plugin>`.
- Runs already in the history keep the words they were recorded with.
- The same guarded reader of `Actions.xml` (size cap, inside the plugin's folder, no DOCTYPE, ENTITY or NUL) also
  serves the check of a plugin action step when a rule is validated, applied or rolled back (ADR-0014).

### The switch

The page has exactly one control, decided in [ADR-0010](adr/0010-the-dashboard-may-switch-a-rules-device.md): it
switches the rule's own Indigo device on or off, with a `POST` to Indigo's own command API (`/v2/api/command`, message
`indigo.device.turnOn` or `indigo.device.turnOff`, the device id from the data's `device_id`), not to the plugin. It
cannot edit, delete, apply or roll back anything.

- It authenticates the way the page already reads its data: the API key an app hands it (`window.INDIGO_CONFIG`, or
  `?api-key=` in the address) as a bearer token, otherwise the browser's signed-in session. Indigo's documentation says
  the HTTP API takes an API key and does not say that a session alone is accepted for `/v2/api/command`; if Indigo refuses
  it the page shows "The switch was not sent: Indigo did not accept the request (HTTP 401)..." and an API key in the
  address works.
- **Switching on asks you to confirm**: a dialog names the rule and repeats what it will do (the lead sentence). Cancel
  is focused first; Escape closes it. If the rule changes while the dialog is open (its lead sentence, loaded version or
  status), it is redrawn with the new text and a line saying so, and nothing is sent for a press until what it shows is
  what the rule says; if the rule can no longer be switched on (it is already on, has no device, or the plugin stopped) it
  closes with a notice and sends nothing. Switching off needs no confirmation.
- **The page never flips a status itself.** After a press it shows "Sent to Indigo. Waiting for the plugin to confirm."
  once, by the button (while the request is in flight it says "Sending to Indigo…"), and the status changes only when a
  later data refresh shows it (normally within a few seconds). If nothing has changed a minute after the switch was sent
  it says so. The request times out after 15 seconds. Indigo's documentation shows a command's reply as a JSON object and
  describes only the error reply (an `error` key), so the page counts a JSON object without `error` as a reply it
  recognises; a 2xx reply that is anything else (a sign-in page, an empty body) is shown as "Indigo's reply was not
  understood, so this page cannot tell whether the switch was sent". A refusal, or a request that failed or timed out
  ("Could not confirm the switch was sent": it may have reached Indigo with only the reply lost), is shown as such.
- If one entry in the data is malformed, the page leaves it out and says how many it left out. A failure to draw is shown
  as its own notice (a fault in the page, not in the plugin), and the page keeps polling.
- A rule in the **problem** state gets no switch, only "It cannot be switched on until the problem is fixed."; a rule with
  no Indigo device yet says so. While Majordomo is not running the switch is disabled, because nothing could confirm it.
- It is still a soft gate (ADR-0004): it makes switching easier for a person and does nothing about an agent switching the
  device itself.

### Run rows

The engine reports a time trigger as "missed" when its due time had passed before the rule was loaded: at startup,
and also when the rule is added, or edited while the plugin runs (switching a
rule on again does not). It cannot know whether the rule already ran. The dashboard judges it from the saved run
history, once, when it is recorded, and keeps that wording:
- the history shows that due time was handled: no row at all, the existing row tells the story. Each firing by a time
  trigger (still running or finished) is noted by the due time the engine gave it the first time it is seen, kept for
  about 48 hours, and a missed report is matched to it by that same text, so a run still going at shutdown, a firing
  that was late, a pass that took seconds, or a rule with a busy second trigger all still match, and another trigger of
  the rule does not stand in for it. A history file from an earlier build has no such list; for due times before that
  build first loaded the rule, a firing from the due time to 15 minutes after it (the engine's grace), by either end of
  a record, is accepted instead;
- the history covers the due time (it began, and the rule was known, at or before it) and this run of the plugin had
  not yet seen the rule, so the plugin was down or still starting: **"due 12:00 while Majordomo was stopped or
  stalled; no run is recorded"**, shown with a warning (a due time the engine noticed more than 15 minutes late is
  worded the same way whether the plugin was stopped or stalled, so the row does not claim which);
- this run of the plugin was already watching the rule at the due time and noted no firing, so it did not run, and the
  report exists because the rule was changed afterwards (or the rule is newer than the due time): **"due 12:00, before
  this rule was loaded or changed; not run"**, shown muted like "checked, did nothing";
- the history began after the due time, or was lost: **"due 12:00, before run history began; it may have run"**, also
  muted; if the due time is not known, "due earlier, before run history began; it may have run".
A judgement that cannot be made (a fact in the file is not what the plugin wrote) is never "no row": it is the muted
"may have run" row.

A run that was still going when the plugin stopped is not lost. Every run is listed in the history file as open the
first time it is seen (running or queued) and removed once it is seen finished; the engine keeps nothing across a
restart, so a run left open in the file at the next start was cut short. It becomes a row with a warning: **"cut
short: Majordomo stopped during this run"**, or **"never started: Majordomo stopped while it was
queued"**. The row shows the steps that had run when the plugin last saw the run. It is not a failure of the rule: like a run that was stopped
part-way, it sets the rule's last line ("Last ran 12:01 · ✗", at the time the run started) and not its "Last
failure", and it is never merged with another row. After a crash (not a clean stop), a run that finished in the last
few seconds before it can still show as cut short, because the saved list was not yet updated.
The time is the Indigo server's clock. Each missed time is its own row (never merged), and a missed row does not count
as a run or a check, so a rule's last line ignores it.

If the plugin wrote `running: false`, the page says "Majordomo is not running; this is how things stood at HH:MM". If the
data is more than about a minute old without that, it says "Majordomo has not updated this page since HH:MM. It may be
stopped; the Indigo event log will say", because the plugin may be running with its write failing. If the file cannot
be fetched or read, the page says so and keeps the last good view, marked as out of date; it never shows an empty list
because a load failed. The page refreshes every 5 seconds without reloading, polls only while it is visible, and rebuilds
its lists only when the data changed, so focus, text selection and an open spec block keep their place.

The page makes a GET of its data file, and a POST to Indigo's command API only when you press a switch (above). Every
piece of data is shown as text, never as markup. The status line's last-run wording does not depend on the capped
history: "Last ran 16:00 today · ✓" (or ✗), or, for a rule that has only been checked, "Checked 17:38 today · did
nothing", or, for one that has never acted, "Has not run since <when it was first seen>".

## Settings

"Install and update the dashboard page" (default on). On, the plugin copies the bundled page into Web Assets when it is
missing or differs from the bundled one, and logs one line with the address. Off, the plugin does not copy or touch the
page: a copy already installed is left alone, and the log says so once. The data file is written either way, so a
hand-edited page keeps working.

## Where things are

| File | Where | Written by |
|---|---|---|
| `majordomo.html` | `<Indigo install folder>/Web Assets/static/pages/` | copied from the plugin bundle (`Contents/Resources/pages/`) |
| `majordomo-dashboard.json` | the same folder | the plugin, on its worker loop |
| `run-history.json` | `<Indigo install folder>/Preferences/Plugins/com.simons-plugins.indigo-majordomo/` | the plugin |

## The data file

Built by `dashboard.py` (pure Python, tested) from what the plugin already knows. Every key is an ordinary identifier;
ids are always values, never keys. Times are text with a UTC offset.

| Key | Meaning |
|---|---|
| `version` | the format version, 3 (3 added `verdict`, `checks` and `close_together` to a row, `reading` to each condition, and raised `runs` to 20 per rule; 2 added the per-rule fields below and a version on each run). The page draws 2 and 3 and refuses any other version, with a message; an older page refuses 3 |
| `written_at` | when the file was written |
| `running` | false in the final write at shutdown |
| `plugin_version` | the plugin's version |
| `starting` | true until the first scan of the automations folder has finished: the list may be incomplete |
| `headline` | the count line |
| `counts` | `total`, `on`, `off`, `waiting`, `problem` |
| `attention` | banner rows: `kind` (`waiting`, `problem` or `plugin`), `count`, `text`, `rule_id` (the rule to jump to, empty for `plugin`) |
| `history_lost` | null, or `since` and `message` when the run history could not be read (shown for a week) |
| `plugin_problems` | the plugin's current problems: `key`, `message`, `since` |
| `recent` | rows, newest first (a row is below). The page shows each rule's own `runs` instead; this is kept for other readers of the file |
| `rules` | each rule, already ordered: `id`, `name`, `status`, `summary` (one line), `device_id` (the rule's own Indigo device, 0 when it has none: what the switch sends to), `lead` (the generated lead sentence, built only from the spec's starts, conditions and steps; empty when there is no spec or it could not be described), `trigger_summary` (what starts it, one short line), `author_note` (the spec's own `description`, shown apart), `description` (`when`, `only_if`, `steps`: plain-English lines, shown as Starts, Only if and Does) and `description_note` (empty unless a spec could not be described), `others` (other rules naming any of the same devices: `id`, `name`, `status`, `devices`, `summary`) and `others_note` (what that matching does not see, and which rules could not be compared), `current_version` (the kept version with the loaded text, 0 if none) and `current_version_note` (why, when 0), `history` (`versions`: each `number`, `saved_at`, `source`, `reason`, `against` (the version it is compared with, 0 for the first), `diff` (lines starting `+`, `-`, a space or `@@`), `diff_capped` (lines left out) and `diff_note`; and `kept`, `note` and `error`: `error` is non-empty, and `versions` empty, when the kept versions could not be read), `pending_change` (null unless the rule is waiting; else `kind` `last_ran` (against the version recorded as last running), `unchanged` (the loaded text is the one that last ran, so it is waiting because its file was unloaded or failing, not because it changed), `previous`, `new` or `unavailable` (with the reason in `note`: never null for a waiting rule), `from`, `to`, `diff`, `diff_capped`, `note`), `problem` (text, may be empty), `last_run` (the last run that acted: null, or `when` and `result` `ok` or `failed`), `last_check` (the last check that did nothing: null or `when`), `last_failure` (null, or `when` and `outcome`), `tracked_since` (when the plugin first saw the rule), `runs` (rows, newest first: the newest 20 of each of the three kinds the history keeps, mixed by time, so every record kept for the rule is listed), `runs_total` (runs since the rule was first tracked: `runs_kept` plus the runs recorded as dropped; a missed report is not a run), `runs_kept` (runs the kept records stand for, missed reports not counted), `runs_note` (empty, or "N earlier runs are no longer kept." ("1 earlier run is no longer kept."), said only when the history recorded dropping runs to stay within its limits) and `runs_dropped_until` (empty, or when the newest dropped run last ran, as a time with a UTC offset; the page shows it as "..., the latest from 16:00 yesterday."), `spec` (the file as loaded, pretty-printed, with the plugin action setting values), `spec_note` (empty, or why there is no spec to show) |

A **row** has `id` (the rule, the first time to the second and the outcome; a second row that would have the same id gets `|2`, a third `|3`, in time order, so ids are unique and stay the same between rebuilds), `rule_id`, `rule_name`, `outcome` (the engine's word), `kind` (`ran`,
`nothing`, `failed` or `attention`), `text` (such as "ran · 2 steps", "checked, did nothing", "failed at step 2"), `when`
(the latest run), `first_when`, `count`, `trigger` (what set it off), `version` (the kept spec version the run used, 0 when not recorded), `conditions` (a flat list of `depth`, `text`,
`verdict`, `reason` and `reading`: the value a device-state or variable check read, as text such as `'Run'` or `35`,
or null when none was read, because it could not be, or the check is of another kind; null is never a guess), `steps` (`index`, `text`, `status` `ok`, `failed` or `not_run`, `error`) and `detail` (the
engine's note), then, new in format 3:

* `why`, `requirements` and `started_by` (all optional: a file whose rows lack them still draws, and the format version
  stays 3):
  * `why`: one plain sentence, no "Passed:" or "Stopped at:" prefix, no ids, no engine notes. For a run that did not
    run it names the first need that was not met; for one that ran it gives the one or two readings that let it
    ("Dishwasher Connect was Ready."), else "all N checks were met."; a rule with no checks says "it has no checks.";
    it is built from the checks at the top that decided the outcome, never from one inside a group that held. A check
    that could not be read says "<check> could not be read: <reason>."; a value that was read but is not a number where a
    number is needed says "Thermostat temp was warm, which is not a number."; a run that was skipped, tripped, hit an
    internal error or whose trigger could not be told says that instead. For a record written before these existed it
    is the stored `verdict` with anything in square brackets removed;
  * `requirements`: a list of `text` (the need, a sentence), `found` (what was found, a sentence, or empty), `met`
    (`yes`, `no` or `unknown`: a mark means good for the rule running, so "alarmArmed must not be
    true" with "It was false" is `yes`) and `depth` (0, or how far into a group). `met` is also `none` for the one line that is only a note ("10 more checks are
    not shown."), which has no mark. Each top-level `if` item is one line ("all of
    these" is never printed); `any` is "At least one of these must be true:" with its checks one level in; a `not` over
    one check is "must not be ..."; a `not` over several equals checks of one value is one line ("X must not be A, B or
    C"); a `not` over a list of other checks is one "must not be" line for each, at the same depth with no header, but only where
    every check around it must hold (the top, an `all`); inside an either/or group the same list is one line, "All of
    these must hold:", marked with the group's own result, with the "must not be" lines one level in; a `not` over an
    `all` is "At least one of these must be true:" with each check stated negated. A group's mark always follows
    its own checks under its own words. A
    calendar, sun or time-window check says what it needs and what the day or time was; an on/off state reads "must be
    on" and "It was off". Names are the device and variable names without their numeric ids, and state names as they are.
    Up to 30 lines, then "N more checks are not shown.". Empty for a record that has none;
  * `started_by`: what set the run off, in words ("the 22:00 time", "the 5m timer", "Dishwasher Connect operationState
    changed to Run", "... stayed at Run for 5m"), or empty when it cannot be put in words cleanly (the page then shows
    the older trigger text);
* `verdict`: one plain sentence about the checks, empty when the run had none to speak of (a missed firing, say). The page
  does not show it; it is kept for other readers of the file.
  `Stopped at: Dishwasher Connect (1717661374) state operationState was 'Run', which it must not be` for a run stopped
  by a "not", `Stopped at: <subject> was 15, not above 20` for a check that was not met,
  `Passed: Dishwasher Connect (1717661374) state operationState was 'Ready', not 'Run', 'DelayedStart', 'Pause' or
  'Finished'` for one that went ahead, `Could not decide: <check>: <why>` when a value could not be read. It is built in
  `check_verdict.py`, from the engine's own condition tree, never from the page. A value is named only when the trace
  holds it. Where the sentence cannot be put cleanly it is the short form: `Passed: all checks`, or `Stopped at:` and
  the first false check that is not a group, or, when there is none, that the stopping check was not recorded. A record
  saved before sentences were kept is not worked out from what it holds: it gets a fixed sentence by outcome (`Stopped
  at: the check that stopped it was not recorded`, `Could not decide: the check was not recorded`, `Passed: all checks`
  for a run that went ahead, or none). Cut at 400 characters;
* `checks`: what the rule's checks did, for the colour: `passed`, `stopped`, `unknown`, taken from the verdicts the trace
  recorded for any outcome that has them (a run skipped because the rule was busy can still have passed its checks), or
  empty when no checks were recorded;
* `close_together`: true when every run counted in the row came less than 15 minutes (`MERGE_WITHIN`) after the one
  before. False for a row counted by the previous format of the history, where runs were merged whatever the gap: the
  page then says how far apart they were is not known.

**Caps**: at most 8 versions per rule in `history` (`MAX_VERSIONS`), 120 lines in one diff (`MAX_DIFF_LINES`) and 200 characters in one diff line or reason (`MAX_DIFF_TEXT`), at most 100 rows in `recent` (`MAX_RECENT`), 20 rows of each kind per rule in `runs` (`MAX_RULE_RUNS`), 20 conditions and 20 steps in one
row's detail (`MAX_CONDITION_NODES`, `MAX_STEPS`), 200 characters in any one reason, error or step wording (`MAX_TEXT`),
20000 characters of spec per rule (`MAX_SPEC_CHARS`) and 20 plugin problems. A cut list says so ("3 more not shown").
**Rules are not capped**: the file grows with the number of rules (up to about 20 KB of spec each), so a house with a
hundred large rules produces a data file of a few megabytes. That is the truth about the size, not a bound.

A sample file, built by the same code, is in `tests/fixtures/dashboard-sample.json`.

### When it is written

On the worker loop, built at most every 2 seconds. It is written at once when something changed that the page should
see: a new row, a rule's status, a problem, the order of rules. A change that only moves the count or latest time of a
row that already exists (a rule that keeps firing and finding its conditions false, say) waits for the next heartbeat:
the file is written at least every 30 seconds in any case, so the page can tell a quiet house from a stopped plugin. So
the worst case for a count on the page is about 30 seconds for the write, plus the page's 5 second poll and the up to 2
second build, roughly 37 seconds. The write is atomic (a temporary file, then `os.replace`; a failed write removes its
temporary file). A final write with `running: false` is made at shutdown.

## The run history

The engine keeps each rule's traces in memory only, so after a restart a rule's runs would be empty. The plugin therefore
keeps a bounded list of finished runs in `run-history.json`. Each rule keeps its last 20 records of each of three kinds:
runs that started or failed (ran, failed, engine error, tripped, abandoned, cut short: `MAX_ACTED_PER_RULE`), checks that
did nothing (`MAX_NOTHING_PER_RULE`), and the rest, that is missed reports, triggers that could not be told, runs skipped
because the rule was busy, and conditions that could not be decided (`MAX_OTHER_PER_RULE`). No kind can push another out
and no rule can push out another's.

Two records of one rule are merged into one, with a count and the first and last time, when they are consecutive for that
rule (other rules' records in between do not keep them apart; a record of the same rule that is not identical does) and
**all** of these hold: the same outcome, the same version of the spec, the same engine note (`detail`), the same steps
with the same statuses, the same `when` item fired (`trigger_key`: which item, without the value it carried), the same
checks saying the same true, false or unknown (`shape`: every check and its verdict, without the values read), and the
later one started less than 15 minutes after the earlier one's last time (`MERGE_WITHIN`; exactly 15 is not merged). Both
keys are worked out when the record is made, in Python, not read back out of text. So a rule that fires every second
because a device level keeps moving costs one record while the same check keeps stopping it, even though the value in
"Started by" and the readings change; the merged record keeps the newest run's trigger text, readings and sentence, and
the page says the values shown are from the latest. A different check stopping the rule, a changed verdict, a
different engine note or a different step result starts a new record. A rule that fires at 20:30 and again at 22:00 has
two records, each with its own time. Records are merged once, as each run is recorded; the data file is built from the
stored records as they are and never joins them again. The file holds at most `MAX_FILE_RECORDS` records whatever it
says, as a safety bound against a damaged file. When the plugin finds a rule has no file, no device and no problem entry,
it drops that rule's records with its facts; a rule that is only switched off, or whose file fails to load but whose
device remains, keeps both.

Whenever records are removed to stay within these limits (when a run is recorded, when a file is read that holds more
than the limits allow, when runs cut short are added at start-up, and at the `MAX_FILE_RECORDS` bound), the history adds
the removed records' run counts to that rule's `dropped` and sets `dropped_until` to the newest removed run's last time.
A merged record counts all its runs. A missed report is not a run and is not counted. Nothing else counts as dropped: a
deleted rule's records and facts go together (a rule created later with the same id starts at 0), and a history that
could not be read is reported by its own lost notice. This is what the page's "earlier runs are no longer kept" note
and `runs_total` come from; they are not inferred by comparing a counter with the records stored. Both keys are optional
in the file: a file written by 2026.13.0 has neither (nothing is carried over from its old firing counter, `total`, which
is removed on load), and a `dropped` that is not a whole number of at least 0, or a `dropped_until` that is not a time
with a UTC offset, makes the file unreadable in the way below. The history file stays version 2.

A new record is saved within about 5 seconds; a change that only moves counts and times is saved at most every 30 seconds; and
the history is always saved at shutdown. The engine and its trace ring are not changed.

Outside that bound the file also keeps a few facts for each rule, so a rule's last line never depends on the capped
list: its last run that acted, its last check that did nothing, its last failure, since when it has been tracked, how
many runs were dropped to stay within the limits (`dropped`) and when the newest of them last ran (`dropped_until`), and the due times of its time-trigger firings of the last 48 hours (which is how a "missed"
report is recognised as handled). The facts of a rule are dropped once the rule no longer exists (no file, no device,
no problem entry still showing it), and never before the first scan of the automations folder has finished.

Times are stamped from an aware clock (with a UTC offset) at the moment they are written, so the repeated hour of an
autumn clock change does not make the data look an hour old. The engine's own times are not changed.

The file's format is version 2. A version 1 file (one shared list of 300 records) is read and converted: its records
stay exactly as they were, a merged record stays merged and keeps only the two times it ever stored (the individual times
were never saved and are not invented), the new limits are applied, and it is written again as version 2. A file of a
newer version is treated as unreadable, below.

A missing file is a normal first run. A file that cannot be read, or is not what the plugin wrote (including a time that
cannot be parsed), is reported as a problem, copied aside as `run-history.json.bad` (never over an earlier copy), and the
list starts empty. The data then says the history was lost and since when, and the page shows that line for a week: an
empty list of runs after that does not mean nothing happened. If the bad file cannot be kept aside either, it is not
overwritten and the history is not saved.

## When something goes wrong

Each failure is a persistent problem with a stable key, in the event log once and in `status.json` and the dashboard
while it lasts. It is retried, clears itself when it works, and cannot stop or delay a rule.

| Problem key | Cause |
|---|---|
| `installing the dashboard page` | the bundle's page is missing or empty, or Web Assets cannot be written (retried every 30 seconds) |
| `writing the dashboard data` | the data file cannot be written or built |
| `recording run history`, `saving run history` | the history could not be recorded or saved |
| `run history` | the history file could not be read at startup |

## Looking at the page without Indigo

From the repository root:

```
python3 tests/dashboard_sample.py 8765
```

then open `http://localhost:8765/static/pages/majordomo.html`. It serves the page and the sample data, rebuilt around the
current time on every request (so the page does not say it is not running). It also stands in for Indigo's command API: a
switch pressed in the preview changes the sample rule's status in the next data, so the whole press-and-confirm round
trip can be tried. It does not say whether a real Indigo server accepts the command. To see the "has not
updated" notice instead, serve `tests/fixtures/dashboard-sample.json` as `majordomo-dashboard.json` from any static
server laid out as `/static/pages/`.
