# Engine semantics

How the engine decides when an automation fires, whether it may act, what its
steps do and what it records. For contributors and for agents writing specs.
The format itself is in [spec-reference.md](spec-reference.md).

The engine core is plain Python with no `indigo` import. It reaches the outside
only through the `World` interface (`engine_world.py`): read a device state,
read a variable, get sun times, execute one step. It never sleeps and never
reads a clock: every entry point takes `now`.

## Entry points (`engine.py`)

| Call | Purpose |
|---|---|
| `load_automation(spec, now)` | Load or replace one; `InvalidSpec` if it fails `validate_spec`. Others untouched. |
| `remove_automation(id)` | Remove one, with its traces. |
| `on_device_state(device_id, state, value, now)` | A watched device state has (possibly) changed. |
| `on_variable(variable_id, value, now)` | A watched variable has (possibly) changed. |
| `tick(now)` | Advance time: time and interval triggers, `for` timers, `delay` steps, queued runs. |
| `watched()` | The device states and variables to subscribe to (enabled automations only). |
| `traces(id)` | The kept traces, oldest first. |

## When an automation fires

Each `when` item remembers the last value it saw. The first value is a
**baseline**: it never fires a plain trigger, so a plugin restart does not fire
everything that happens to be true.

| Comparison | Fires when |
|---|---|
| `becomes X` | the new value equals X and the previous did not |
| `above N`, `below N`, `at_least N`, `at_most N` | it holds for the new value and did not for the previous |
| `changes` | the new value differs from the previous |

A trigger fires on the change, **once**. It fires again only after the
comparison has stopped holding and then holds again.

- Device state values are compared as they come. `becomes true` never matches
  `1`, and `becomes 1` never matches `true`. A device value that is not a
  number never satisfies `above` and the others.
- Variable values are text. `becomes` compares text exactly (`"True"` is not
  `"true"`). The numeric comparisons read the text as a number; text that is
  not a number never matches, and this is not an error.

### `for`

| Trigger | Behaviour |
|---|---|
| comparison + `for D` | timer starts when it holds, cancelled if it stops first; fires once at D |
| `changes` + `for D` | fires once there has been no further change for D, counted from the latest change |

If the very first value already satisfies the comparison, the timer starts at
that moment, so a freezer that is already too warm when the plugin starts still
alerts after D. A `changes` baseline starts nothing. A plain trigger never fires
from a baseline. A hold is noticed by `tick` or by the next event, whichever
comes first.

### Time and interval

| `when` | Behaviour |
|---|---|
| `time` | fires when `tick` first sees `now` at or past today's time, once a day; not for a time before the load |
| `time` with sunrise or sunset | sun times from the world; unreadable: no firing, one `trigger_unknown` trace a day |
| `every D` | fires every D, counted from the load. A late `tick` fires once, not once per missed period. |

`"enabled": false` automations are loaded but watch nothing and fire nothing.

## Conditions

Every `if` item is **true**, **false** or **unknown**. Unknown is not false.

| Situation | Verdict |
|---|---|
| device state or variable cannot be read | unknown (the trace holds the reason) |
| numeric comparison on a value that is not a number | unknown |
| `sun`, or a window using sunrise/sunset, and the sun times cannot be read | unknown |

| x | `not x` |
|---|---|
| true | false |
| false | true |
| unknown | unknown |

| `all` | true | false | unknown |
|---|---|---|---|
| any child false | | **false** | |
| otherwise, any child unknown | | | **unknown** |
| otherwise | **true** | | |

`any` is the mirror: true if any child is true, else unknown if any child is
unknown, else false. The top-level `if` list is an `all`; a missing or empty
`if` is true.

Every item is evaluated (nothing is short-circuited), so the trace shows the
verdict of each item as a tree mirroring the spec.

Time windows: `after` is inclusive and `before` is exclusive. With both, an
`after` later than `before` wraps past midnight (`after 22:00 before 06:00`
is true at 23:30 and 02:00, false at 12:00). Sun-relative ends use that day's sun times.

The steps run only when the result is **true**. False and unknown both mean
"do not act", but they are different outcomes: `conditions_false` and
`conditions_unknown`.

## Steps and modes

Steps run in order through the world. A `delay` suspends the run; `tick`
resumes it once the time has passed. The engine never blocks.

If a step raises, the exception text is recorded on that step, the remaining
steps are marked `not run` and the outcome is `failed`. Earlier steps keep their results.

`mode` decides what happens when an automation fires and its conditions are
true while an earlier run is still in progress (possible only with `delay`):

| Mode | Behaviour |
|---|---|
| `skip` | the new firing records `skipped_busy` and does nothing |
| `restart` | the current run is abandoned (outcome `abandoned`, its unfinished steps `not run`) and a new run starts |
| `queue` | the new run starts after the current one, and any earlier queued ones, finish |

Conditions are evaluated at the moment of firing, in every mode. Replacing or
removing an automation abandons its current and queued runs.

## Traces

One record per firing, and one per `trigger_unknown`. Fields: `automation_id`,
`when`, `fired_by` (which `when` item, and the previous and new value, or the
time), `conditions` (the verdict tree, with a `reason` on each unknown), `steps`
(each with `status` `ok`, `failed` or `not run`, plus `result` or `error`),
`outcome` and an optional `detail`.

| Outcome | Meaning |
|---|---|
| `ran` | every step succeeded |
| `conditions_false` | conditions were false; nothing ran |
| `conditions_unknown` | a condition could not be decided; nothing ran |
| `failed` | a step raised; later steps did not run |
| `skipped_busy` | `skip` mode and a run was in progress |
| `abandoned` | `restart`, or the automation was replaced or removed, mid-run |
| `trigger_unknown` | a `time` trigger could not work out its time |

The last 50 traces of each automation are kept. A run still waiting on a
`delay` is added when it finishes. `Trace.to_dict()` returns plain data that `json.dumps` accepts.

## Not in the engine core

Persistence, files, approval, the device safety policy, rate limits, dry-run
and anything that imports `indigo` belong to later slices.
