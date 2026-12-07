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
| `enabled` | no | `true` (default) or `false` |
| `when` | yes | non-empty list of `when` items; any one fires the automation |
| `if` | no | list of `if` items; all must hold |
| `then` | yes | non-empty list of steps, run in order |
| `mode` | no | `skip` (default), `restart`, `queue`: what happens if it fires while still running |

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
| device state | `device`, `state`, exactly one of `equals` (string, number or boolean), `above`, `below`, `at_least`, `at_most` |
| variable | `variable`, exactly one of `equals` (a string), `above`, `below`, `at_least`, `at_most` |
| time window | `after` and/or `before` (times); at least one |
| sun | `sun`: `"up"` or `"down"` |
| any | `any`: non-empty list of `if` items; true if one holds |
| all | `all`: non-empty list of `if` items; true if every one holds |
| not | `not`: one `if` item (not a list) |

`any`, `all` and `not` nest at most 16 levels deep; a deeper group is one
error at the path where the limit is passed. `for` is not allowed in `if`.

A window with both `after` and `before` where `after` is later than `before`
wraps past midnight (`"after": "22:00", "before": "06:00"` is the night).
Identical `after` and `before` is an error: the window would be empty.

## `then` steps (exactly one kind per step)

| Kind | Keys |
|---|---|
| turn a device | `device`, `turn`: `"on"`, `"off"` or `"toggle"` |
| dim a device | `device`, `brightness`: whole number 0 to 100 |
| set a heating target | `device`, `heat_setpoint`: number |
| set a cooling target | `device`, `cool_setpoint`: number |
| set a variable | `variable`, `set`: string |
| run an action group | `action_group`: reference |
| run a plugin's action | `plugin_action`: `{"plugin_id": str, "action_id": str, "device"?: reference, "props"?: object}` |
| wait | `delay`: duration |
| write to the event log | `log`: non-empty string |
| notify | `notify`: `{"message": non-empty str, "title"?: str, "via"?: route name, or non-empty list of route names}` |

## How the engine reads a spec

Full detail in [engine.md](engine.md). What an author needs to know:

- **Baseline.** The first value the engine sees for something is a baseline and
  never fires a plain `when`. An automation fires on a change, not on a state.
- **Fire once.** `above 5` fires when the value crosses 5, not on every reading
  above 5. It fires again only after the value has been at or below 5 and crosses again.
- **`for`.** The timer starts when the comparison starts to hold and is cancelled if
  it stops holding. If the first value seen already holds, the timer starts then.
  With `changes`, it fires after no further change for the duration.
- **Time.** A `time` fires once a day. A time that passed before the automation
  was loaded is not fired late. If sunrise or sunset cannot be read, the trigger
  does not fire and a `trigger_unknown` trace says so.
- **Unknown is not false.** An `if` item that cannot be read or compared is
  "unknown": `not` of unknown is unknown, `all` is false if any item is false
  and otherwise unknown if any is, `any` is true if any item is true and
  otherwise unknown if any is. Only a true result runs the steps.
- **Step failure.** If a step fails the remaining steps do not run and the trace
  shows which step failed and why.
- **`mode`.** Matters only when a `delay` keeps a run open: `skip` ignores the new
  firing, `restart` abandons the open run, `queue` runs the new one afterwards.

## Checks against Indigo

Validation has two stages. The structure checks above need no Indigo. The
reference checks ask Indigo about each device, variable and action group:

| Problem | Meaning |
|---|---|
| no such object | the id does not exist |
| name differs | the id exists but is named differently in Indigo (apply time only; both names are shown) |
| no such state | the device exists but has no state of that name (the available states are listed) |
| could not be checked | the lookup itself failed; this says nothing about whether the object exists, and the spec is not accepted until it can be checked |

Checked: devices, variables, action groups, plugin actions (`plugin_id` plus
`action_id`) and the notify routes named in `via` (a notify with no `via` uses
the default route and is not checked).

Not checked yet:

- Whether a device supports a step. A `heat_setpoint` step on a device with no
  heating validates.
- A condition on another automation's state. It is not implemented; the spec
  has no way to write one yet.
