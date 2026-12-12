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
| `on_device_state(device_id, state, value, now)` | A watched device state has (possibly) changed. A thin wrapper over `on_device_states`. |
| `on_device_states(device_id, {state: value}, now)` | One device update changed these watched states, all at once. An automation fires at most once for the update, whichever of its `when` items match; the first matching item in spec order is the one in `fired_by`. A `for` hold that had already run its time is still a firing of its own. |
| `on_variable(variable_id, value, now)` | A watched variable has (possibly) changed. |
| `tick(now)` | Advance time: time and interval triggers, `for` timers, `delay` steps, queued runs. |
| `watched()` | The device states and variables to subscribe to (switched-on automations only). |
| `traces(id)` | The kept traces, oldest first. They are live: a running trace changes as the run goes on. |
| `summary(id)` | `kept`, `dropped` (traces that fell off the ring, counted by outcome), `last_problem` (the latest `failed` or `engine_error` trace as a dict) and `tripped`, so a noisy automation cannot hide its own failure. `kept` plus the drops adds up to every trace recorded. |

### Threads, ordering and re-entry

The engine owns one re-entrant lock and every public method takes it, so it is safe to
call from several threads.

Value events and ticks are not handled where they arrive. Each is appended to one
first-in first-out pending list and handled, in order, after the outermost call's own
work. An event that arrives from inside a step (a step that changes a state its own
automation watches) is simply appended too. Because a call's own event goes to the back
of the list, a fresh event never overtakes an older one that is still waiting. At most
50 pending events are handled per outermost call; the rest wait for the next call. The
list holds at most 200: on overflow the new event is dropped and one `engine_error`
trace (pending list full, possible loop) is recorded on each automation watching it, at
most once per automation per minute (a dropped tick is recorded on every switched-on
automation).

Only `on_device_state`, `on_variable`, `tick`, `load_automation` and
`remove_automation` handle pending events. The read accessors `watched`, `traces` and
`summary` take the lock and nothing else: they never handle an event and never run a
step.

So a step that changes a state the same automation watches is safe in all three modes:
no step runs twice, an abandoned run stays abandoned, nothing raises and nothing
recurses. Loading, replacing or removing from inside a step is also safe; the running
run is abandoned and its remaining steps do not run.

**Runaway breaker.** An automation that starts more than 30 runs within any 60 seconds
(by the `now` values passed in; the window is half-open, so a start exactly 60 seconds old no longer
counts, and a steady run every 2 seconds never trips) is tripped: one trace with outcome `tripped` says how many,
its current and queued runs are abandoned, and it does nothing more (no firing, no trace per
event) until `load_automation` is called for it again. `summary(id)["tripped"]` says so.
A tripped automation keeps no state across the reload: like a switched-off one it is seeded afresh, so
it neither fires nor loses what happened while it was stopped. `tripped` also counts as a problem
outcome, so `summary(id)["last_problem"]` shows it. Other automations are unaffected. A self-triggering automation therefore stops after 30 runs
and the pending list stops growing. This is the whole of loop protection for now; rate limits
proper are a later slice.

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
update their own state. The exception is a `for` hold that had already run its time
before the event: that is a firing of its own, so `[above 25 for 5m, becomes 40]` with 40
arriving after the 5 minutes gives two firings, whether or not a tick came between.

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

The same holds for any comparison, `becomes` and `changes` included, when the update comes from a device
that is **disabled** or **in an error state**: its states may be stale, so the update is an unknown reading,
the same way an `if` on that device reads unknown. The trace names the device and why. A trace is also written
when a watched device becomes unreadable, even if none of its states changed. The unreadable reason has its own
once-a-day limit per trigger, apart from the other reasons.

When the device is readable again, the plugin hands the engine the current value of every state it watches on
that device, not only those that differ from before. A change that happened meanwhile is then judged against the
value the trigger remembers, by the normal rules: a `becomes` fires only if the value now holds and the remembered
value did not, and an unchanged value fires nothing. If the trigger remembers no value (the automation was
loaded, edited or switched on while the device was unreadable, so it has no baseline), the recovery value becomes
the baseline and nothing fires.

A `for` hold that was running when the device became unreadable is not judged from the recovery update alone.
A recovery value that no longer holds cancels the hold. One that still holds is confirmed by the next re-read,
which fires with the hold's original start (the timer is not restarted). With `changes` and `for`, a recovery
value that differs from the remembered one restarts the wait from then.

If the plugin cannot read whether the device is disabled or in error, it fires nothing for that update and
reports a problem that names the device.

### Baselines are seeded at load

`load_automation` reads each watched device state and variable through the world and
treats the value as the first value seen. So a `for` comparison that already holds
starts its timer at load, and a plain trigger never fires from the seed. A value that
cannot be read at load leaves no baseline and records one `trigger_unknown` trace saying
it could not be read at load; this is how a misspelled state becomes visible.

A `for` comparison that already holds at load starts its timer at load, so it fires D
after **every** restart or reload while the condition keeps holding. That is by design:
the engine cannot know how long it held before it was loaded.

When an automation is **replaced** and both the old and the new version are switched on, a
`when` item identical (dict equality) to one in the old spec keeps its state: a value
item its previous value, phase and running timer, a `time` item its handled occurrences,
an `every` item its next due point. Re-applying a spec with only its name changed 26
minutes into a 30 minute hold still fires at 30 minutes. A changed item is seeded afresh.
A **switched-off** or **tripped** version keeps no state: switching on or reloading seeds from the world
again, so a timer restarts at that moment.

### `for`

| Trigger | Behaviour |
|---|---|
| comparison + `for D` | timer starts when it holds, cancelled if it stops first; fires once at D |
| `changes` + `for D` | fires once there has been no further change for D, counted from the latest change. If the re-read at fire time differs from the last value seen, that is a change seen now: the wait starts again from then |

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
| `time` | fires when a tick sees an occurrence no more than 15 minutes after it was due; later than that it records `missed` (with the due time) once and does not fire. An occurrence due within the 15 minutes **before the load** records one `missed` at load (due before the engine loaded, may already have run) and is not fired; an identical item kept on replace records none |
| `time` with sunrise or sunset | sun times from the world; unreadable: no firing, one `trigger_unknown` trace a day. Readable again later than the grace: `missed`, never a late firing |
| `every D` | fires every D, counted from the load. A late `tick` fires once, not once per missed period. If `now` is found to be earlier than the last scheduled point by more than D (the clock was set back), it reschedules from `now`: no burst, no stall |

The occurrences considered are those anchored on yesterday, today and tomorrow (the
anchor day's clock time, or that day's sunrise or sunset plus the offset, which may
land on the previous or next calendar day), each handled once. Nothing due at or before
the load time ever fires or is reported missed. `sunset+10h` fires the next morning;
`sunrise-10h` fires the evening before. A clock set backwards never fires an occurrence
twice, and if `now` is found more than a day earlier than the latest handled anchor (the clock
was corrected backwards) the handled anchors later than today are dropped so the real days
fire. A tick sequence that skips more than a day does not look further back than yesterday.

A rule that is switched off is loaded but watches nothing and fires nothing (see "Switched on and off").

## Conditions

Every `if` item is **true**, **false** or **unknown**. Unknown is not false.

| Situation | Verdict |
|---|---|
| device state or variable cannot be read | unknown (the trace holds the reason) |
| numeric comparison on a value that is not a number | unknown |
| `equals`, `not_equals`, `one_of` or `not_one_of` where the value read and a value in the rule are of different kinds (a switch, a number, text) | unknown (the trace holds both kinds) |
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

`unless` has no logic of its own. `conditions_of(spec)` (in `engine_conditions.py`) returns the `if` items followed,
when the spec has an `unless`, by `{"not": {"any": [<unless items>]}}`, and every caller (a run, `explain`) evaluates
that list with the one `evaluate`. The `not` node in the trace carries `"unless": true` so the card and `explain` can
say where it came from; nothing else about it differs. `equals`, `one_of`, `not_one_of` and `not_equals` judge each value with the same `same_value`, but only like with like:
the value read and every value in the rule must be of the same kind, **switch** (true/false), **number** or **text**
(a number is an int or a float; a switch is not a number). If any is of another kind the item is **unknown**, with a
reason that says both (`the value read is a switch (on) but the rule compares it with the text "on"`), never true or
false: otherwise `not_equals "on"` of a switch would be true for ever, and an `equals "true"` inside `unless` could
never hold. Of the same kind, `one_of` is true if any value is the same, `not_one_of` and `not_equals` are its opposite,
and a value that cannot be read is unknown for all of them, never true.

Every item is evaluated (nothing is short-circuited), so the trace shows the
verdict of each item as a tree mirroring the spec.

Time windows: `after` is inclusive and `before` is exclusive, with one end or both.
With both ends, **nominal order** decides whether the window wraps. A clock time is
itself; sunrise counts as 06:00 and sunset as 18:00, each plus its offset.

Every end is resolved on the anchors yesterday, today and tomorrow, because a sun offset can carry
an occurrence over midnight (`sunset+7h` with sunset at 21:30 is 04:30 the next morning).

- **Both ends.** Build the pairs (after, before) by anchor day; `now` is inside when some pair has
  `after <= now < before`. A pair whose `after` is not before its `before` is that day's empty
  window, and a false verdict then says "empty today". Which pairing applies is decided by nominal order:
  - Nominal `after` later than nominal `before` (overnight): pair each `after` with the next anchor
    day's `before`. `after 22:00 before 06:00` is true at 23:30 and 02:00, false at 12:00.
    `after sunset+7h, before 06:00` with sunset at 21:30 is true only from 04:30 to 06:00.
  - Otherwise (same day): pair `after` and `before` of the same anchor day. `after sunset, before 21:00`
    is empty on a day when sunset is 21:00 or later. With sunrise at 07:00 and sunset at 21:30,
    `after sunset+7h, before sunset+10h` is true from 04:30 to 07:30, and `after sunrise-10h, before
    sunrise` from 21:00 to 07:00.
- **One end.** The occurrence, among the three anchors, that falls on `now`'s calendar date decides.
  `after sunset+7h` is true from 04:30 to midnight, `before sunrise-10h` is true from 00:00 to 21:00. If no
  occurrence falls on that date the verdict is false, with a detail saying so.
- **Unreadable sun times.** If an anchor's sun times cannot be read, the verdict is unknown only when that
  anchor could actually change the answer (a pair that starts after `now`, or has already ended, does not
  need it); otherwise the answer comes from the readable ones.

Calendar conditions (`{"calendar": {...}}`): the verdict is **true** when every part given (`weekday`, `month`,
`monthday`, `between`) holds for the local calendar date of `now`, otherwise **false**. It reads nothing from the
world, so it is never unknown, even when the world cannot read anything. The tree node has `kind` `calendar`,
`observed` (the weekday and date it judged, such as `mon 2026-12-07`) and a `detail` with a yes or no per part. `now`
is the time the engine is handed when it handles the firing (not the scheduled time), and conditions are evaluated
once per firing. For a firing of a `time` item the calendar date is the date the time was **due** (the engine accepts
a time up to 15 minutes late): an occurrence due Friday 23:59 and first seen Saturday 00:03 is judged as Friday, and
its trace node says "judged on ... the date this time was due". For every other firing (device, variable, a hold
ending, an interval) it is the date of `now` when the engine handles it. Time windows and sun conditions always use
`now`, even for a late time firing. A `delay` across midnight does not re-evaluate. `evaluate(items, world, now, day)`
takes the optional `day` for this. A day number a month lacks never matches there; a range compares (month, day) and wraps when its
start is after its end; 29 February as an end includes 28 February and as a start begins on 1 March in a year
without one. Details for authors: [spec-reference.md](spec-reference.md).

The steps run only when the result is **true**. False and unknown both mean
"do not act", but they are different outcomes: `conditions_false` and
`conditions_unknown`.

## Switched on and off

Each loaded rule has a switch, the state of its Indigo device (see [running.md](running.md#automation-devices)). The
engine only knows the flag. `Engine(world, switch_of)` asks `switch_of(automation_id)` each time a rule loads (the
adapter keeps that answer); `set_switch(id, on, now)` changes it afterwards. A rule runs only when it is switched on; the spec has no
switch of its own (it has no `enabled` key: a spec that carries one does not validate).

- **Off.** The rule's current run and queued runs are abandoned (outcome `abandoned`, "switched off"), its triggers are not
  looked at, and it is not in `watched()`. Nothing is recorded for the changes and times that pass while it is off.
- **On.** The rule starts afresh, as a load does: each watched value is read again and becomes the new baseline, so a
  change made while it was off never fires it; each `time` item ignores every occurrence up to now, so a time that passed
  while it was off does not fire late (and is not reported as `missed`); an `every` item counts from now; a `for` hold
  starts again; a runaway stop is cleared (as a reload clears it).
- **Loading while off** (a rule whose device is off, at startup or after a reload) reads no baselines; the rule is seeded
  when it is switched on. A reload keeps the identical `when` items' state only when both versions are on.
- `summary(id)` has `switched`, and `runs`: how many runs finished with outcome `ran`, counted beyond the 50 traces kept.

## Steps and modes

Steps run in order through the world. A step's status `ok` means the world *accepted* it (Indigo took the command), not that the device did it: the engine cannot see the effect, and the result text says what is known. A `delay` suspends the run; `tick` (or any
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

One record per firing, one per `trigger_unknown`, `missed` or `tripped`, and one per `engine_error`.
Fields: `automation_id`, `when`, `fired_by` (which `when` item and why: `previous` and
`new`, or `value`, `held_for` and `since` for a hold, `due` for an interval, `occurrence`
for a time), `conditions` (the verdict tree, with a `reason` on each unknown; a device-state or variable
check also keeps `subject`, `op`, `target` and, when it could be read, the value read as `observed`), `steps`
(each with `status` `ok`, `failed` or `not run`, plus `result` or `error`, and `at`, when it
ran or completed; a delay's result states when it actually resumed, so a late resume is
visible), `outcome` and an optional `detail`.

A run is visible from the moment it exists: its trace enters the ring at once as
`running` (or `queued` while it waits in the queue) and is updated in place. The ring never
evicts a `running` or `queued` trace: the oldest finished one goes instead, and a drop is
counted under the final outcome the trace had.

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
| `trigger_unknown` | a trigger could not be used: a time that could not be worked out, a value that is not a number, an update from a disabled or errored device, a value that could not be read at load or at the end of a hold |
| `missed` | a `time` occurrence was first seen more than 15 minutes after it was due |
| `engine_error` | the engine itself failed for this automation (exception type and text in `detail`), or its pending events were dropped; the other automations were not affected |
| `tripped` | the runaway breaker stopped the automation (the count and window are in `detail`) |

The last 50 traces of each automation are kept. `summary(id)` counts the traces that
fell off by outcome and keeps the latest `failed` or `engine_error` one. `Trace.to_dict()`
returns a deep copy of plain data that `json.dumps(..., allow_nan=False)` accepts, whatever
the world returned: a value JSON cannot hold (NaN, infinity, a set, bytes, an object)
becomes `{"repr": "...", "type": "..."}`, so it cannot be mistaken for text. Changing the
returned dict changes nothing in the engine or the loaded spec.

## Notes for whoever embeds the engine

- Take `now` under one lock of your own, so it never goes backwards between calls from different
  threads (the engine copes with a clock set back, but a reordered `now` is noise).
- Reload only the automation whose spec changed. Any reload clears a trip and, for a switched-off or
  tripped version, its state.
- Log every `tripped` and `engine_error` trace prominently: they mean an automation stopped or the
  engine failed, and nobody is watching the ring.
- The baseline is read inside `load_automation`, so the world must be able to answer reads at that moment.

## Not in the engine core

Persistence, files, approval, the device safety policy, rate limits, dry-run
and anything that imports `indigo` belong to later slices.
