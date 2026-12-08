# The dashboard

A read-only page that shows your rules in plain English and what they did recently. The decision behind it is
[ADR-0006](adr/0006-dashboard-is-a-static-page-fed-by-a-data-file.md).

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
- each rule's spec file as loaded, **with the values of plugin action settings hidden** (every setting name stays,
  every value is replaced by "…"; the page says so). Webhook addresses, tokens and phone numbers usually sit there. The
  full file is available through the `get` action.

Do not expose the Web Assets folder, or an Indigo Reflector that points at it, to people you would not show that to.

The page carries the `indigo-page-name`, `indigo-page-icon` and `indigo-page-description` tags, so apps that list pages
from Indigo's Web Assets pages folder, such as dom.io, can show it and open it in their own web view.

## What you see

One column on a phone, the same page wider on a desktop.

- **Header**: the time the data was written and a count line, such as "5 rules · 3 on · 2 off".
- **Notices and banner rows** under it, only when something needs you: the page is stale or cannot load its data, rules
  waiting to be switched on, rules with a problem, and problems of the plugin itself. They stay visible on both tabs.
  Tapping a rule banner switches to the Rules tab, expands nothing, and scrolls to that rule and marks it for a moment.
- **Two tabs**, "Recently" (the page opens here) and "Rules" with its count ("Rules 7"). The choice is kept in the page
  address (`#recently` or `#rules`), so a reload keeps it and back and forward work; the arrow keys move between the
  tabs. The tab bar stays at the top while you scroll. On a wide screen (about 900 pixels and up) there is no tab bar:
  Recently is on the left and Rules on the right. Open rows and the scroll position are remembered for each tab.
- **Recently**, newest first, across all rules. Tap a row to see what set it off, each condition's verdict (true, false
  or unknown, with the reason), and each step with what it did or its error. Consecutive runs of the same rule with the
  same outcome are one row ("ran 12 times", with the first and last time). A row that only checked its conditions and
  found them false is greyed: "checked, did nothing". "Show earlier" lists more.
  The engine reports a time trigger as "missed" when its due time had passed before the rule was loaded: at startup,
  and also when the rule is added, edited or changed from `enabled: false` to true while the plugin runs (switching a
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
  short: Majordomo stopped during this run"**, or **"never started: Majordomo stopped while it was queued"**. The row shows the
  steps that had run when the plugin last saw the run. It is not a failure of the rule: like a run that was stopped
  part-way, it sets the rule's last line ("Last ran 12:01 · ✗", at the time the run started) and not its "Last
  failure", and it is never merged with another row. After a crash (not a clean stop), a run that finished in the last
  few seconds before it can still show as cut short, because the saved list was not yet updated.
  The time is the Indigo server's clock. Each missed time is its own row (never merged), and a missed row does not count
  as a run or a check, so a rule's last line ignores it.
- **Rules**: those that are not running first (problem, waiting, off, disabled), then those that are running, the one
  that ran most recently first. Each ends with a last line: "Last ran 16:00 today · ✓" (or ✗), or, for a rule that has
  only been checked, "Checked 17:38 today · did nothing", or, for one that has never acted, "Has not run since <when it
  was first seen>". These do not depend on the capped history (see below). Tap a rule for its full plain-English
  description, its last failure, its last few runs ("Earlier runs are no longer kept." when the history holds fewer than
  the rule has had) and its spec file as loaded. Status is shown by word as well as colour: on, off, waiting, problem,
  disabled.

If the plugin wrote `running: false`, the page says "Majordomo is not running; this is how things stood at HH:MM". If the
data is more than about a minute old without that, it says "Majordomo has not updated this page since HH:MM. It may be
stopped; the Indigo event log will say", because the plugin may be running with its write failing. If the file cannot
be fetched or read, the page says so and keeps the last good view, marked as out of date; it never shows an empty list
because a load failed. The page refreshes every 5 seconds without reloading, polls only while it is visible, and rebuilds
its lists only when the data changed, so focus, text selection and an open spec block keep their place.

The page has no controls and makes one request: a GET of its data file. Every piece of data is shown as text.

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
| `version` | the format version, 1. The page refuses a version it does not know |
| `written_at` | when the file was written |
| `running` | false in the final write at shutdown |
| `plugin_version` | the plugin's version |
| `starting` | true until the first scan of the automations folder has finished: the list may be incomplete |
| `headline` | the count line |
| `counts` | `total`, `on`, `off`, `waiting`, `problem`, `disabled` |
| `attention` | banner rows: `kind` (`waiting`, `problem` or `plugin`), `count`, `text`, `rule_id` (the rule to jump to, empty for `plugin`) |
| `history_lost` | null, or `since` and `message` when the run history could not be read (shown for a week) |
| `plugin_problems` | the plugin's current problems: `key`, `message`, `since` |
| `recent` | rows, newest first (a row is below) |
| `rules` | each rule, already ordered: `id`, `name`, `status`, `summary` (one line), `description` (`when`, `only_if`, `steps`: lists of text) and `description_note` (empty unless a spec could not be described), `problem` (text, may be empty), `last_run` (the last run that acted: null, or `when` and `result` `ok` or `failed`), `last_check` (the last check that did nothing: null or `when`), `last_failure` (null, or `when` and `outcome`), `tracked_since` (when the plugin first saw the rule), `runs` (rows), `runs_total`, `runs_kept` and `runs_note`, `spec` (the file as loaded, pretty-printed, plugin action setting values hidden), `spec_note` (that they are hidden, or why there is no spec to show) |

A **row** has `id` (stable while the row exists), `rule_id`, `rule_name`, `outcome` (the engine's word), `kind` (`ran`,
`nothing`, `failed` or `attention`), `text` (such as "ran · 2 steps", "checked, did nothing", "failed at step 2"), `when`
(the latest run), `first_when`, `count`, `trigger` (what set it off), `conditions` (a flat list of `depth`, `text`,
`verdict`, `reason`), `steps` (`index`, `text`, `status` `ok`, `failed` or `not_run`, `error`) and `detail` (the
engine's note).

**Caps**: at most 100 rows in `recent` (`MAX_RECENT`), 5 runs per rule (`MAX_RULE_RUNS`), 20 conditions and 20 steps in one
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

The engine keeps each rule's traces in memory only, so after a restart "Recently" would be empty. The plugin therefore
keeps a bounded list of finished runs (at most 300 records; consecutive identical runs of one rule are one record with
a count, so a rule that fires every second and finds its conditions false costs one record) in `run-history.json`. A new
record is saved within about 5 seconds; a change that only moves counts and times is saved at most every 30 seconds; and
the history is always saved at shutdown. The engine and its trace ring are not changed.

Outside that bound the file also keeps a few facts for each rule, so a rule's last line never depends on the capped
list: its last run that acted, its last check that did nothing, its last failure, how many firings it has had, since
when it has been tracked, and the due times of its time-trigger firings of the last 48 hours (which is how a "missed"
report is recognised as handled). The facts of a rule are dropped once the rule no longer exists (no file, no device,
no problem entry still showing it), and never before the first scan of the automations folder has finished.

Times are stamped from an aware clock (with a UTC offset) at the moment they are written, so the repeated hour of an
autumn clock change does not make the data look an hour old. The engine's own times are not changed.

A missing file is a normal first run. A file that cannot be read, or is not what the plugin wrote (including a time that
cannot be parsed), is reported as a problem, copied aside as `run-history.json.bad` (never over an earlier copy), and the
list starts empty. The data then says the history was lost and since when, and the page shows that line for a week: an
empty "Recently" after that does not mean nothing happened. If the bad file cannot be kept aside either, it is not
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
current time on every request (so the page does not say it is not running). Open rows are not kept between refreshes in
this preview, because its row ids change on every request; in a real install they are stable. To see the "has not
updated" notice instead, serve `tests/fixtures/dashboard-sample.json` as `majordomo-dashboard.json` from any static
server laid out as `/static/pages/`.
