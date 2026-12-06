# Spec reference

The format of one automation file, as validated by the plugin. One JSON
document per automation, saved as `<id>.json`. Examples: [`examples/`](../examples/).

Rules that apply everywhere:

- An unknown key is an error (a typo such as `"becoms"` is reported, never ignored).
- Every problem is reported at once, each with a path (`if[1].any[0].variable.id`) and a reason.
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
| duration | positive whole number then `s`, `m` or `h`: `"90s"`, `"10m"`, `"2h"` |
| time | `"HH:MM"` (24-hour), or `"sunrise"` / `"sunset"` with an optional offset: `"sunset-20m"`, `"sunrise+1h"` (offset uses the duration units) |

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
| `becomes` | a string, number or `true`/`false` |
| `above`, `below`, `at_least`, `at_most` | a number |
| `changes` | `true` |

## `if` items (exactly one kind per item)

| Kind | Keys |
|---|---|
| device state | `device`, `state`, exactly one of `equals` (string, number or boolean), `above`, `below`, `at_least`, `at_most` |
| variable | `variable`, exactly one of the same comparisons |
| time window | `after` and/or `before` (times); at least one |
| sun | `sun`: `"up"` or `"down"` |
| any | `any`: non-empty list of `if` items; true if one holds |
| all | `all`: non-empty list of `if` items; true if every one holds |
| not | `not`: one `if` item (not a list) |

`any`, `all` and `not` nest to any depth. `for` is not allowed in `if`.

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

## Checks against Indigo

Validation has two stages. The structure checks above need no Indigo. The
reference checks ask Indigo about each device, variable and action group:

| Problem | Meaning |
|---|---|
| no such object | the id does not exist |
| name differs | the id exists but is named differently in Indigo (apply time only; both names are shown) |
| no such state | the device exists but has no state of that name (the available states are listed) |
| could not be checked | the lookup itself failed; this says nothing about whether the object exists, and the spec is not accepted until it can be checked |
