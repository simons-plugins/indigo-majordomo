# Spec reference

The format of one automation file, as validated by the plugin. One JSON
document per automation, saved as `<id>.json`. Examples: [`examples/`](../examples/).

Rules that apply everywhere:

- An unknown key is an error (a typo such as `"becoms"` is reported, never ignored).
- Every problem is reported at once, each with a path (`if[1].any[0].variable.id`) and a reason.
  A duplicate JSON key (even deep inside the document) is reported at document level, not at the object that holds it.
- Numbers must be finite: `NaN`, `Infinity` and numbers too large to represent are errors.
- A key holds exactly the type shown. `true` is not a number; `"5"` is not a number.
- No branching, no scripts, no expressions. Two outcomes are two automations.

## Top level

| Key | Required | Value |
|---|---|---|
| `id` | yes | lowercase letters, digits, single dashes (`porch-light-evening`); must equal the file name without `.json` |
| `name` | yes | non-empty string |
| `description` | no | string |
| `when` | yes | non-empty list of `when` items; any one fires the automation |
| `if` | no | list of `if` items; all must hold |
| `unless` | no | non-empty list of `if` items (same grammar as `if`); the rule does not run if **any** of them holds (see "Excluding values and exceptions") |
| `then` | yes | non-empty list of steps, run in order |
| `mode` | no | `skip` (default), `restart`, `queue`: what happens if it fires while still running |

A rule has one on/off switch: its Indigo device. To stop a rule, switch the device off; there is no field in the
spec for it. There is no `enabled` key: a spec that has one, with any value, is refused as an unknown key (the file is
reported as failing, and a version already running is taken out) until the line is removed.

## Building blocks

| Name | Form |
|---|---|
| reference | `{"id": 123, "name": "Porch light"}`. `id` is a positive whole number and is what runs; `name` is a non-empty string, checked only when a spec is applied (a wrong name catches a wrong pick) |
| duration | positive whole number then `s`, `m` or `h`: `"90s"`, `"10m"`, `"2h"`. At most 7 days (`"168h"`); this applies to `for`, `every` and `delay` |
| time | `"HH:MM"` (24-hour), or `"sunrise"` / `"sunset"` with an optional offset: `"sunset-20m"`, `"sunrise+1h"` (offset uses the duration units, at most `12h` either way) |

## `when` items (exactly one kind per item)

| Kind | Keys |
|---|---|
| device state | `device` (reference), `state` (string), exactly one comparison, optional `for` (duration) |
| variable | `variable` (reference), exactly one comparison, optional `for` |
| time | `time` |
| interval | `every` (duration) |

Comparisons in `when` (exactly one):

| Key | Value |
|---|---|
| `becomes` | a string, number or `true`/`false` on a device state; a **string** on a variable |
| `above`, `below`, `at_least`, `at_most` | a number |
| `changes` | `true` |

Indigo variables hold text, so `becomes` and `equals` on a variable must be a
string: write `"true"` or `"5"`, not `true` or `5`. `above`, `below`,
`at_least` and `at_most` are still allowed on a variable: the engine reads the
variable's text as a number, and if it is not a number the comparison is
"unknown", so the automation does not act.

## `if` items (exactly one kind per item)

| Kind | Keys |
|---|---|
| device state | `device`, `state`, exactly one of `equals`, `not_equals` (a string, number or boolean each), `one_of`, `not_one_of` (a list of them), `above`, `below`, `at_least`, `at_most` |
| variable | `variable`, exactly one of `equals`, `not_equals` (a string each), `one_of`, `not_one_of` (a list of strings), `above`, `below`, `at_least`, `at_most` |
| time window | `after` and/or `before` (times); at least one |
| sun | `sun`: `"up"` or `"down"` |
| calendar | `calendar`: an object with at least one of `weekday`, `month`, `monthday`, `between` (see below) |
| any | `any`: non-empty list of `if` items; true if one holds |
| all | `all`: non-empty list of `if` items; true if every one holds |
| not | `not`: one `if` item (not a list) |

`any`, `all` and `not` nest at most 16 levels deep (counted from each item of `if` or `unless`); a deeper group is one
error at the path where the limit is passed. `for` is not allowed in `if` or `unless`.

Exactly one comparison per item, whichever keys: `equals` with `one_of` in one item is an error. The new keys are for
`if` and `unless` only; `when` does not take them.

A window with both `after` and `before` where `after` is later than `before`
wraps past midnight (`"after": "22:00", "before": "06:00"` is the night).
Identical `after` and `before` is an error: the window would be empty.

## Excluding values and exceptions: `not_one_of`, `not_equals`, `unless`

Three comparisons say "not these" directly, so a rule does not have to be written with `not` and `any`:

| Key | Holds when the value | Value |
|---|---|---|
| `one_of` | equals any item | a list of 1 to 20 values, no duplicates |
| `not_one_of` | equals none of them | a list of 1 to 20 values, no duplicates |
| `not_equals` | is not this | one value |

Values follow `equals` exactly: a string, number or boolean on a device state, a string on a variable, and the same
equality (`5` equals `5.0`). A list with no values, a duplicate, a nested
list or a value of the wrong type is an error, at the path of the list item. A value that cannot be read is
**unknown** for all three, never true: `not_one_of` and `not_equals` on a device that is offline do not pass, so the
rule does not act.

`unless` is a list of `if` items at the top of the spec. **The rule does not run if any one of them holds.** It means
exactly `{"not": {"any": [ ...the unless items... ]}}` added to the end of `if`, and is judged by the same logic,
including unknown: an `unless` item that cannot be read leaves the outcome unknown (the rule does not act) unless
something else already makes it false. A spec may have `unless` without `if`. An empty list is an error.

```json
{
  "id": "dishwasher-not-running",
  "name": "Dishwasher is not running",
  "when": [{ "time": "20:30" }, { "time": "22:00" }],
  "if": [
    { "device": { "id": 1300000012, "name": "Dishwasher Connect" }, "state": "operationState",
      "not_one_of": ["Run", "DelayedStart", "Pause", "Finished"] }
  ],
  "then": [{ "notify": { "message": "The dishwasher is not running." } }]
}
```

The page reads this as "At 20:30 or at 22:00, if Dishwasher Connect operationState is not 'Run', 'DelayedStart', 'Pause'
or 'Finished', it will send a notification." The same exclusion written as `"unless": [{ ...the same device and state...,
"one_of": [ ...the four values... ] }]` reads "unless Dishwasher Connect operationState is 'Run', 'DelayedStart',
'Pause' or 'Finished'". Separate exceptions go in `unless`, one item each:

```json
"unless": [
  { "variable": { "id": 1300000012, "name": "guests_staying" }, "equals": "true" },
  { "variable": { "id": 1300000014, "name": "holiday" }, "equals": "true" }
]
```

On the Runs card each item is one "must not be" line, and the reason names the one that stopped the rule
("holiday was true, and it must not be.").

**Which form to write.** Most rules can be said in more than one way; choose the first that fits:

1. Excluding values of **one thing**: `not_one_of` (several values) or `not_equals` (one). Not `not` over `any` of `equals`.
2. **Separate exceptions** (different devices or variables, a window, the sun): `unless`, one item each. Not `not`
   over `any`.
3. `not` only when neither fits: to negate a group (`all`, a calendar) or one check that has no inverse key.

Do not write `not` over `any` at the top of `if` for what `unless` says, and do not write `not` over a single `equals`
for what `not_equals` says.

**Match the kind of the value.** Write `true` or `false` for a switch state, a number for a number, and text in quotes for
text: `"on"` is text, not a switch, and `1` is a number, not `true`. When the value read and a value in the rule are of
different kinds (a switch against `"on"`, the text `"1"` against `1`), the check is **unknown**, not true and not
false: the Runs card and `explain` say "could not be compared" and name both kinds, and the rule does not act. This
holds for `equals`, `not_equals`, `one_of` and `not_one_of`, and one value of another kind in a list makes the whole
check unknown. `validate` does not look at live values, so check the kind with `explain`.

**`not_one_of` and `not_equals` pass for every value you did not list**, including empty text and states you did not
think of. When the good values are few and known, prefer `one_of` with those. Use `not_one_of` only when "anything but
these" is what is meant.

Depth: the items of `unless` sit two levels deeper in the trace tree than those of `if` (the `not` and its `any`), so
the Runs card, which indents at most 8 levels, reaches that limit two groups sooner there. The limit of 16 nested groups
in the spec is the same for both.

## Calendar conditions

`{"calendar": {...}}` is an `if` item about today's date. It is a condition, not a trigger, so it works with every
kind of `when`: "at 09:00" plus weekdays, "motion" plus weekends. It is not the time window (`after` / `before`,
which is about the time of day). Give at least one of these four parts; when several are given, all must hold. An
unknown key is refused.

| Part | Value |
|---|---|
| `weekday` | non-empty list of `mon` `tue` `wed` `thu` `fri` `sat` `sun`, and the shorthands `weekdays` (mon to fri) and `weekends` (sat, sun) |
| `month` | non-empty list of `jan` `feb` `mar` `apr` `may` `jun` `jul` `aug` `sep` `oct` `nov` `dec` |
| `monthday` | non-empty list of whole numbers 1 to 31, and `"last"` for the last day of the month |
| `between` | `{"from": "MM-DD", "to": "MM-DD"}`: a yearly date range, both ends inclusive, no year |

Names are lowercase and exactly as shown: three letters for days and months, plus the two shorthands `weekdays` and
`weekends` (`Mon`, `monday` and `december` are refused, and the error lists the accepted ones). A name listed twice is refused, including a day that a shorthand already covers
(`["weekdays", "tue"]`). A list may mix `"last"` with numbers: `[1, 15, "last"]`.

```json
{ "calendar": { "weekday": ["weekdays"] } }
{ "calendar": { "month": ["dec", "jan"] } }
{ "calendar": { "between": { "from": "12-01", "to": "01-06" } } }
{ "calendar": { "weekday": ["sat", "sun"], "month": ["jun", "jul", "aug"], "monthday": [1, "last"] } }
```

How it is evaluated:

- **A day a month does not have never matches there.** `monthday: [31]` matches in January, March, May, July,
  August, October and December and in no other month; 30 and 29 never match in February where it has fewer days.
  A calendar item that can never hold is refused when the spec is validated, at the path of the `calendar`
  item: `monthday: [30, 31]` with `month: ["feb"]`, `month: ["jan"]` with a range in June, or `monthday: [31]` with a
  range inside April. The check tries every day of a 28 year span, so a combination that holds only rarely (Friday the
  13th, or 29 February on a Monday) is accepted. `"last"` is the 28th, 29th, 30th or 31st, whichever ends that month.
- **A range is compared by month and day.** `from` and `to` are both included. If `from` comes after `to` the range
  wraps over new year: `{"from": "12-01", "to": "01-06"}` is 1 December to 6 January. `from` equal to `to` is that
  one day each year. The dates must exist (`04-31` and `02-30` are refused, with the path of the end). `02-29` is
  accepted and is compared as a month and day, so in a year with no 29 February, as an end it includes 28 February
  and nothing after it, and as a start the range begins on 1 March.
- **Which date.** Conditions are evaluated once, when the engine handles a firing, never again while the steps run.
  The calendar date used depends on what fired:
  - A firing of a **`time` item** is judged on the date that time was **due**, however late the engine handled it.
    "At 23:59 on weekdays" means the occurrence's day: a 23:59 occurrence on Friday that the engine first sees at
    00:03 on Saturday (it accepts a time up to 15 minutes late) runs, and one due on Sunday and seen at 00:03 on Monday
    does not.
  - Any other firing (a device or variable change, a `for` hold ending, an `every` interval) is judged on the date of
    the engine's local wall clock when it handles it.
  - The **time window and sun conditions** are different: they always use the moment the engine handled the firing,
    not the due time, so the same late 23:59 firing is judged by a window as 00:03.
  The trace's calendar node shows the date it was judged on and, for a time firing, says it is the due date. A `delay`
  that crosses midnight does not re-check the calendar: the later steps run. A run waiting in the `queue` mode was checked when it fired, not when
  it starts. Clock changes (daylight saving) do not shift the date: it is the local one.
- **Never unknown.** It needs only the clock, so its verdict is always true or false.
- **Not supported:** dates with a year, "the nth weekday of the month", cron expressions, holidays by name, and
  timezones other than the machine's.

## `then` steps (exactly one kind per step)

| Kind | Keys |
|---|---|
| turn a device | `device`, `turn`: `"on"`, `"off"` or `"toggle"` |
| dim a device | `device`, `brightness`: whole number 0 to 100 |
| set a heating target | `device`, `heat_setpoint`: whole number (a current limit, see below) |
| set a cooling target | `device`, `cool_setpoint`: whole number (a current limit, see below) |
| set a variable | `variable`, `set`: string |
| run an action group | `action_group`: reference |
| run a plugin's action | `plugin_action`: `{"plugin_id": str, "action_id": str, "device"?: reference, "props"?: object}`. `props` must be what an `indigo.Dict` accepts: booleans, numbers, strings, and lists or objects of those (nested), never `null`; keys are ASCII with no spaces, start with a letter and do not start with `xml`. Look the action up first (if the MCP Lite plugin is installed, its tool `list_plugin_actions` lists a plugin's actions and their field names): a wrong `action_id` is refused, a prop name the action does not declare is a warning, and prop values are not checked. A step's `props` are shown on the dashboard and in the rule's sentence, so do not put a password, token or secret address in them (a plugin's own credentials belong in that plugin's configuration) |
| wait | `delay`: duration |
| write to the event log | `log`: non-empty string |
| write a message to the log | `notify`: `{"message": non-empty str, "title"?: str, "via"?: route name, or non-empty list of route names}`; the only route is `log` |

A step may not act on a **Majordomo automation device** (the Indigo device the plugin makes for each automation; it is its
on/off switch): a `device` in a step, or in a `plugin_action`, that is one is refused, with the path of the step. That keeps
the switch and the runaway breaker out of any rule's reach. Watching another automation's device in `when` or `if` is
allowed; watching the rule's own device is refused (its run states change every time it runs, so it would fire itself). An
action group, or another plugin's action, that switches such a device is not seen and not prevented.

## How the engine reads a spec

Full detail in [engine.md](engine.md). What an author needs to know:

- **Baseline.** When an automation is loaded, the engine reads each device state and
  variable it watches once and treats the value as the first value seen. A `when` never
  fires from that first value. An automation fires on a change, not on a state. A value
  that cannot be read at load is reported by a `trigger_unknown` trace (this is how a
  misspelled state shows up).
- **Fire once.** `above 5` fires when the value crosses 5, not on every reading
  above 5. It fires again only after the value has been at or below 5 and crosses again.
  One event that matches several `when` items causes one firing (a `for` hold that had
  already run its time is a firing of its own).
- **Unknown is not "stopped holding".** A reading that is not a usable number (None, NaN,
  non-numeric text, a bool) is ignored by `above`, `below`, `at_least` and `at_most`: it
  neither fires nor re-arms nor cancels a `for` timer, and a `trigger_unknown` trace
  names it (at most once a day).
  The same applies to every comparison, `becomes` and `changes` included, when a device update comes
  from a device that is disabled or in an error state: it is unknown, not a value. The `trigger_unknown` trace
  names the device and why. A trace is also written when a watched device becomes unreadable, even with no state
  change; this reason has its own once-a-day limit. When the device is readable again, the current value of each
  state the automation watches is judged against the value the trigger remembers. If it remembers none (the
  automation was loaded, edited or switched on while the device was unreadable), the recovery value becomes the
  baseline and nothing fires. A `for` hold that was running is not judged from the recovery update alone: a value
  that no longer holds cancels it, and one that still holds is confirmed by the next re-read and fires with its
  original start.
- **`for`.** The timer starts when the comparison starts to hold and is cancelled if
  it stops holding. If the value at load already holds, the timer starts then. Before
  firing, the engine reads the value again: still holding fires, no longer holding
  cancels, unreadable waits and says so. With `changes`, it fires after no further change
  for the duration. A `for` comparison that already holds when the plugin starts fires D
  after every restart, by design. Replacing an automation keeps the state of an identical
  `when` item only when both versions are switched on; switching on starts afresh.
- **Time.** A `time` fires once a day if the engine sees it within 15 minutes of when it
  was due. Later than that it is recorded as `missed` and does not fire. A time that
  passed before the automation was loaded is not fired; if it was due within the 15
  minutes before the load, one `missed` trace says it may already have run. If sunrise
  or sunset cannot be read, the trigger does not fire and a `trigger_unknown` trace says so.
- **Time windows.** `after` is inclusive, `before` exclusive, and sun offsets may carry an end over
  midnight, so each end is looked at on yesterday, today and tomorrow. With both ends, you are inside
  when some (`after`, `before`) pair contains now. Whether the window wraps past midnight is decided by the
  nominal order of the ends (a clock time is itself, sunrise counts as 06:00 and sunset as 18:00, plus
  offsets): `after sunset, before 21:00` is a same-day window, empty (false) on a day when sunset is 21:00
  or later; `after sunset+7h, before 06:00` is overnight, and with sunset at 21:30 true only from 04:30 to
  06:00. With one end, the occurrence falling on today decides: `after sunset+7h` is true from 04:30 to
  midnight, `before sunrise-10h` from midnight to 21:00.
- **Calendar.** A `calendar` item reads a local date and weekday (the due date for a time firing, otherwise the
  date the engine handles the firing) and never returns unknown (see Calendar conditions above).
- **Unknown is not false.** An `if` item that cannot be read or compared is
  "unknown" (`unless` items included: see above): `not` of unknown is unknown, `all` is false if any item is false
  and otherwise unknown if any is, `any` is true if any item is true and
  otherwise unknown if any is. Only a true result runs the steps.
- **One update, one firing.** When one device update changes several states an automation watches, the
  automation fires at most once for that update; the first matching `when` item (in spec order) is recorded.
- **Step results.** A step marked `ok` was accepted by Indigo; the effect is not checked. A plugin action is
  "dispatched": Indigo does not say whether the other plugin acted, or whether the action id exists.
- **Step failure.** If a step fails the remaining steps do not run and the trace
  shows which step failed and why.
- **`mode`.** Matters only when a `delay` keeps a run open: `skip` ignores the new
  firing, `restart` abandons the open run, `queue` runs the new one afterwards (first in,
  first out, at most 10 waiting; more are recorded `skipped_busy`).
- **Traces.** Every firing leaves a trace with an `outcome`: `running`, `queued`, `ran`,
  `conditions_false`, `conditions_unknown`, `failed`, `skipped_busy`, `abandoned`,
  `trigger_unknown`, `missed`, `engine_error` or `tripped`. A run is visible from the moment it
  starts and is never dropped from the kept traces while it is running or queued.
- **Runaway breaker.** An automation that starts more than 30 runs in 60 seconds is stopped
  (outcome `tripped`) until it is loaded again; reloading starts it from fresh state.
- **Clock.** Durations (`delay`, `for`, `every`) follow the wall clock the engine is given, so
  a delay that spans a daylight-saving change is an hour out.

## Checks against Indigo

Validation has two stages. The structure checks above need no Indigo. The
reference checks ask Indigo about each device, variable and action group:

| Problem | Meaning |
|---|---|
| no such object | the id does not exist |
| name differs | the id exists but is named differently in Indigo (apply time only; both names are shown) |
| no such state | the device exists but has no state of that name (the available states are listed) |
| unsupported | the device exists but cannot do what a step asks (a brightness step on a relay, a setpoint on a lamp) |
| could not be checked | the lookup itself failed; this says nothing about whether the object exists, and the spec is not accepted until it can be checked |

Checked: devices (and the states named), variables, action groups, plugin actions
and the notify routes named in `via` (a notify with no `via` uses the default
route and is not checked). Names are not checked when the plugin loads a file
from its folder: a rename in Indigo never stops an automation.

- A plugin action is checked first by its plugin: it must be installed and enabled. A plugin that is installed
  but not enabled is reported as "could not be checked" (it may not have started yet) and the file is tried again.
- Then, when you validate, apply or roll back, the plugin reads the other plugin's own `Actions.xml`. An `action_id`
  that file does not list is **refused** (problem kind `not_found`, with the closest ids it does list). A prop name
  that is not one of the action's declared input fields, or an action that is set up on a device when the step names
  none, is a **warning** (in `warnings`, kinds `unknown_prop` and `needs_device`): it never blocks, but tell the
  person. Prop values, and which fields an action needs, are never checked, because Indigo's files do not say.
  If the file cannot be read, or lists no actions, nothing is refused: `notChecked` says so. The action is not
  checked when the plugin loads a file from its folder, so a wrong id written into a file by hand is "dispatched"
  at run time: Indigo does not report that the other plugin ignored it.
- The only notify route is `log`; any other name is reported as not found. A notification to a phone or by email
  is not a route: write it as a `plugin_action` step for the plugin that sends it (the action's own fields hold the
  title and message), and look that action up first.
- A step needs a device that can do it (problem kind `unsupported`, at the step): `brightness` needs a dimmer
  device, `heat_setpoint` and `cool_setpoint` need a thermostat device, and `turn` (on, off, toggle) needs a device
  that has an on state. If that cannot be looked up it is "could not be checked", never "unsupported".

Not checked yet:

- Whether a thermostat supports heating or cooling specifically (only that it is a thermostat).
- A condition on another automation's state. It is not implemented; the spec
  has no way to write one yet.

Current limits:

- Setpoints must be whole numbers. Indigo documents the setpoint value as an integer and a fractional value has
  not been tried on a server, so a spec with `19.5` is rejected for now.
