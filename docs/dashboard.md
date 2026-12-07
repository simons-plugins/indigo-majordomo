# The dashboard

A read-only page that shows your rules in plain English and what they did recently. The decision behind it is
[ADR-0006](adr/0006-dashboard-is-a-static-page-fed-by-a-data-file.md).

## Opening it

```
http(s)://<your Indigo server>/static/pages/majordomo.html
```

Indigo's web server asks for the credentials it is configured to ask for. The page and its data contain rule names,
device names, what set each rule off and the results of runs, so anyone who can open the page learns about your house.
It is served from the `static` folder, which needs a sign-in; never copy it into `public`.

The page carries the `indigo-page-name`, `indigo-page-icon` and `indigo-page-description` tags, so apps that list pages
from Indigo's Web Assets pages folder, such as dom.io, can show it and open it in their own web view.

## What you see

One column on a phone, the same page wider on a desktop.

- **Header**: the time the data was written and a count line, such as "5 rules · 3 on · 2 off".
- **Banner rows**, only when something needs you: rules waiting to be switched on, rules with a problem, and problems of
  the plugin itself. Tapping a rule banner jumps to that rule.
- **Recently** (the page opens here), newest first, across all rules. Tap a row to see what set it off, each
  condition's verdict (true, false or unknown, with the reason), and each step with what it did or its error. Consecutive
  runs of the same rule with the same outcome are one row ("ran 12 times", with the first and last time). A row that
  only checked its conditions and found them false is greyed: "checked, did nothing". "Show earlier" lists more.
- **Rules**: those that are not running first (problem, waiting, off, disabled), then those that are running, the one
  that ran most recently first. Tap a rule for its full plain-English description, its last few runs and its spec file as
  loaded. Status is shown by word as well as colour: on, off, waiting, problem, disabled.

If the data file is more than about a minute old, or says the plugin is stopped, the page says "Majordomo is not
running; this is how things stood at HH:MM". If the file cannot be fetched or read, the page says so and keeps the last
good view, marked as out of date; it never shows an empty list because a load failed. The page refreshes every 5 seconds
without reloading and keeps the rows you have open.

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
| `rules` | each rule, already ordered: `id`, `name`, `status`, `summary` (one line), `description` (`when`, `only_if`, `steps`: lists of text), `problem` (text, may be empty), `last_run` (null, or `when` and `result` `ok` or `failed`), `runs` (rows), `spec` (the file as loaded, pretty-printed), `spec_note` (why there is no spec to show) |

A **row** has `id` (stable while the row exists), `rule_id`, `rule_name`, `outcome` (the engine's word), `kind` (`ran`,
`nothing`, `failed` or `attention`), `text` (such as "ran · 2 steps", "checked, did nothing", "failed at step 2"), `when`
(the latest run), `first_when`, `count`, `trigger` (what set it off), `conditions` (a flat list of `depth`, `text`,
`verdict`, `reason`), `steps` (`index`, `text`, `status` `ok`, `failed` or `not_run`, `error`) and `detail` (the
engine's note).

**Caps**, so the file stays small however busy the house is: at most 100 rows in `recent` (`MAX_RECENT`), 5 runs per rule
(`MAX_RULE_RUNS`), 20 conditions and 20 steps in one row's detail (`MAX_CONDITION_NODES`, `MAX_STEPS`), 200 characters
in any one reason, error or step wording (`MAX_TEXT`), 20000 characters of spec (`MAX_SPEC_CHARS`) and 20 plugin
problems. A cut list says so ("3 more not shown").

A sample file, built by the same code, is in `tests/fixtures/dashboard-sample.json`.

### When it is written

On the worker loop, at most every 2 seconds. It is written only when its content changed, and in any case at least every
30 seconds, so the page can tell a quiet house from a stopped plugin. The write is atomic (a temporary file, then
`os.replace`). A final write with `running: false` is made at shutdown.

## The run history

The engine keeps each rule's traces in memory only, so after a restart "Recently" would be empty. The plugin therefore
keeps a bounded list of finished runs (at most 300 records; consecutive identical runs of one rule are one record with
a count, so a rule that fires every second and finds its conditions false costs one record) in `run-history.json`, saved
within about 5 seconds of a change and at shutdown. The engine and its trace ring are not changed.

A missing file is a normal first run. A file that cannot be read, or is not what the plugin wrote, is reported as a
problem, copied aside as `run-history.json.bad` (never over an earlier copy), and the list starts empty. The data then
says the history was lost and since when, and the page shows that line for a week: an empty "Recently" after that does
not mean nothing happened. If the bad file cannot be kept aside either, it is not overwritten and the history is not saved.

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
current time on every request (so the page does not say it is not running). Rows closed and opened again between
refreshes keep their state only in a real install, where row ids are stable; the preview's change on each request.
