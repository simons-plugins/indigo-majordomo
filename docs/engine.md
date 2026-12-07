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
| `load_automation(spec, now)` | Load or replace one; `InvalidSpec` if it fails `validate_spec`. Reads each watched value once (see below). Others untouched. |
| `remove_automation(id)` | Remove one: abandons its runs, returns its final trace list, drops its traces. `KeyError` if not loaded. |
| `on_device_state(device_id, state, value, now)` | A watched device state has (possibly) changed. |
| `on_variable(variable_id, value, now)` | A watched variable has (possibly) changed. |
| `tick(now)` | Advance time: time and interval triggers, `for` timers, `delay` steps, queued runs. |
| `watched()` | The device states and variables to subscribe to (enabled automations only). |
| `traces(id)` | The kept traces, oldest first. They are live: a running trace changes as the run goes on. |
| `summary(id)` | `kept`, `dropped` (traces that fell off the ring, counted by outcome) and `last_problem` (the latest `failed` or `engine_error` trace as a dict), so a noisy automation cannot hide its own failure. |

### Threads and re-entry

The engine owns one re-entrant lock and every public method takes it, so it is
safe to call from several threads. A value event (`on_device_state`,
`on_variable`) or `tick` that arrives while the same thread is already inside the
engine, typically because a step changed a state the automation watches, is not
handled on the spot. It is appended to a pending list and handled, in order, after
the outermost call finishes. At most 50 pending events are handled per outermost
call; any left over wait for the next call. So a step that changes a state its own
automation watches is safe in every mode: no step runs twice, an abandoned run stays
abandoned, nothing recurses. Loading, replacing or removing from inside a step is
also safe; the running run is abandoned and its remaining steps do not run.

Loop detection and rate limits are a later slice. Until then an automation whose step
keeps re-triggering itself runs at most 51 times per call into the engine.

Every comparison on a value the world returns happens inside a guarded read. A value of
the wrong shape (None where a time is expected, a timezone-aware time next to a naive
`now`) makes a condition `unknown` or a trigger `trigger_unknown`, with the reason, and
never an exception. One automation's unexpected failure is recorded as an `engine_error`
trace for that automation and the others carry on.

Durations follow the wall clock the caller passes as `now`: a `delay` or `for` that spans
a daylight-saving change is an hour out, because the engine never converts between zones.

## When an automation fires

Each `when` item remembers the last value it saw. The first value is a
**baseline**: it never fires a plain trigger, so a plugin restart does not fire
everything that happens to be true.

| Comparison | Fires when |
|---|---|
| `becomes X` | the new value equals X and the previous did not |
| `above N`, `below N`, `at_least N`, `at_most N` | it holds for the new value and did not for the previous |
| `changes` | the new value differs from the previous (NaN equals NaN, so a repeated NaN does not fire) |

A trigger fires on the change, **once**. It fires again only after the
comparison has stopped holding and then holds again.

One event that matches several `when` items of the same automation causes **one**
firing. The first matching item is recorded in `fired_by`; the other items still
update their own state.

- Device state values are compared as they come. `becomes true` never matches
  `1`, and `becomes 1` never matches `true`.
- Variable values are text. `becomes` compares text exactly (`"True"` is not
  `"true"`). The numeric comparisons read the text as a number.

### Unknown values are not "stopped holding"

For `above`, `below`, `at_least` and `at_most`, a value that is not a usable number
(None, NaN, infinity, non-numeric text, a bool, a list) is **unknown**. The trigger's
previous value, phase and any `for` timer are left exactly as they were, and nothing
fires or re-arms. Readings 3, 7, None, 7, "", 7 on `above 5` fire once. A None in the
middle of a `for 30m` hold does not restart it. Each such trigger records a
`trigger_unknown` trace naming the value, at most once a day.

### Baselines are seeded at load

`load_automation` reads each watched device state and variable through the world and
treats the value as the first value seen. So a `for` comparison that already holds
starts its timer at load, and a plain trigger never fires from the seed. A value that
cannot be read at load leaves no baseline and records one `trigger_unknown` trace saying
it could not be read at load; this is how a misspelled state becomes visible.

When an automation is **replaced**, a `when` item identical (dict equality) to one in
the old spec keeps its previous value, phase and running timer instead of being
reseeded. Re-applying a spec with only its name changed 26 minutes into a 30 minute
hold still fires at 30 minutes. A changed item is seeded afresh.

### `for`

| Trigger | Behaviour |
|---|---|
| comparison + `for D` | timer starts when it holds, cancelled if it stops first; fires once at D |
| `changes` + `for D` | fires once there has been no further change for D, counted from the latest change |

A `changes` baseline starts nothing. A hold is noticed by `tick` or by the next
event, whichever comes first.

When `tick` finds a hold has run its time, it **re-reads the value through the world**
before firing. Still holding: it fires. Readable and no longer holding: the timer is
cancelled and nothing fires. Unreadable (or not a number): it does not fire, stays
timing, and records `trigger_unknown` (once a day per trigger); it fires on a later
tick once the value is readable and holding. An event that arrives after the hold has
run its time fires on the value that held; the event itself is the news.

### Time and interval

| `when` | Behaviour |
|---|---|
| `time` | fires when a tick sees an occurrence no more than 15 minutes after it was due; later than that it records `missed` (with the due time) once and does not fire |
| `time` with sunrise or sunset | sun times from the world; unreadable: no firing, one `trigger_unknown` trace a day. Readable again later than the grace: `missed`, never a late firing |
| `every D` | fires every D, counted from the load. A late `tick` fires once, not once per missed period. If `now` is found to be earlier than the last scheduled point by more than D (the clock was set back), it reschedules from `now`: no burst, no stall |

The occurrences considered are those anchored on yesterday, today and tomorrow (the
anchor day's clock time, or that day's sunrise or sunset plus the offset, which may
land on the previous or next calendar day), each handled once. Nothing due at or before
the load time ever fires or is reported missed. `sunset+10h` fires the next morning;
`sunrise-10h` fires the evening before. A clock set backwards never fires an occurrence
twice. A tick sequence that skips more than a day does not look further back than yesterday.

`"enabled": false` automations are loaded but watch nothing and fire nothing.

## Conditions

Every `if` item is **true**, **false** or **unknown**. Unknown is not false.

| Situation | Verdict |
|---|---|
| device state or variable cannot be read | unknown (the trace holds the reason) |
| numeric comparison on a value that is not a number | unknown |
| `sun`, or a window using sunrise/sunset, and the sun times cannot be read | unknown |
| the world returns a value of the wrong shape (None for a time, aware next to naive) | unknown (the trace holds the reason) |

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

Time windows: `after` is inclusive and `before` is exclusive, with one end or both.
With both ends, **nominal order** decides whether the window wraps. A clock time is
itself; sunrise counts as 06:00 and sunset as 18:00, each plus its offset.

- Nominal `after` later than nominal `before`: an overnight window, true when `now` is at or
  after `after` or before `before`, using the actual times. `after 22:00 before 06:00` is
  true at 23:30 and 02:00, false at 12:00.
- Otherwise: a same-day window, true from `after` until `before`. If on a given day the
  actual `after` is at or later than the actual `before`, the window is empty that day and
  the verdict is false, with a detail saying so. Example: `after sunset, before 21:00` is a
  same-day window (nominal 18:00 against 21:00); when sunset is 21:30 it is empty, so it is
  false at midday and not an accidental overnight window.
The steps run only when the result is **true**. False and unknown both mean
"do not act", but they are different outcomes: `conditions_false` and
`conditions_unknown`.

## Steps and modes

Steps run in order through the world. A `delay` suspends the run; `tick` (or any
later call that reaches the run) resumes it once the time has passed. Every delay
in a run waits, counted from when that delay step starts. The engine never blocks.

If a step raises an `Exception`, its text is recorded on that step, the remaining
steps are marked `not run` and the outcome is `failed`. Earlier steps keep their results.
If `execute` raises something that is not an `Exception` (such as `KeyboardInterrupt`),
the step is first marked failed ("interrupted") and the run failed, then it propagates, so
the step is never executed a second time and the trace never says `ran`.

`mode` decides what happens when an automation fires and its conditions are
true while an earlier run is still in progress (possible only with `delay`):

| Mode | Behaviour |
|---|---|
| `skip` | the new firing records `skipped_busy` and does nothing |
| `restart` | the current run is abandoned (outcome `abandoned`, its unfinished steps `not run`) and a new run starts |
| `queue` | the new run starts after the current one, and any earlier queued ones, finish; first in, first out. At most 10 runs wait: a firing beyond that records `skipped_busy` and says the queue is full |

Conditions are evaluated at the moment of firing, in every mode; a queued run is not
checked again when it starts. Replacing an automation abandons its current and queued
runs. Removing one does the same and returns its final traces.

## Traces

One record per firing, one per `trigger_unknown` or `missed`, and one per `engine_error`.
Fields: `automation_id`, `when`, `fired_by` (which `when` item and why: `previous` and
`new`, or `value`, `held_for` and `since` for a hold, `due` for an interval, `occurrence`
for a time), `conditions` (the verdict tree, with a `reason` on each unknown), `steps`
(each with `status` `ok`, `failed` or `not run`, plus `result` or `error`, and `at`, when it
ran or completed; a delay's result states when it actually resumed, so a late resume is
visible), `outcome` and an optional `detail`.

A run is visible from the moment it exists: its trace enters the ring at once as
`running` (or `queued` while it waits in the queue) and is updated in place.

| Outcome | Meaning |
|---|---|
| `running` | a run is in progress (or waiting on a `delay`) |
| `queued` | `queue` mode: waiting for the earlier runs to finish |
| `ran` | every step succeeded |
| `conditions_false` | conditions were false; nothing ran |
| `conditions_unknown` | a condition could not be decided; nothing ran |
| `failed` | a step raised, or was interrupted; later steps did not run |
| `skipped_busy` | `skip` mode with a run in progress, or `queue` mode with a full queue |
| `abandoned` | `restart`, or the automation was replaced or removed, mid-run |
| `trigger_unknown` | a trigger could not be used: a time that could not be worked out, a value that is not a number, a value that could not be read at load or at the end of a hold |
| `missed` | a `time` occurrence was first seen more than 15 minutes after it was due |
| `engine_error` | the engine itself failed for this automation (exception type and text in `detail`); the other automations were not affected |

The last 50 traces of each automation are kept. `summary(id)` counts the traces that
fell off by outcome and keeps the latest `failed` or `engine_error` one. `Trace.to_dict()`
returns a deep copy of plain data that `json.dumps(..., allow_nan=False)` accepts, whatever
the world returned: a value JSON cannot hold (NaN, infinity, a set, bytes, an object)
becomes `{"repr": "...", "type": "..."}`, so it cannot be mistaken for text. Changing the
returned dict changes nothing in the engine or the loaded spec.

## Not in the engine core

Persistence, files, approval, the device safety policy, rate limits, dry-run
and anything that imports `indigo` belong to later slices.
