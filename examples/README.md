# Example automations

The full format is in [`docs/spec-reference.md`](../docs/spec-reference.md). The test suite validates every file here.

The plugin runs files like these. The device and variable ids in them are made
up, so change them to your own before copying one into the automations folder.
The format may still change while the plugin is a preview; react to it in an issue.

Conventions:

- One JSON file per automation. The file name is the automation's `id`.
- A device or variable is named by `id` **and** `name`. The id is what runs.
  The name is checked once, when a spec is applied, to catch an author who
  picked the wrong device. After that a rename in Indigo never breaks
  anything: the automation keeps running on the id and the plugin refreshes
  the name in the file.
- `when`: any one of these fires the automation. A `when` fires on the
  change, once: `at_least: 70` fires when the value crosses to 70 or more,
  and not again until it has dropped below and crossed again. Comparisons:
  `becomes`, `above`, `below`, `at_least`, `at_most`, `changes`.
- `if`: all of these must hold, checked at the moment it fires. An item may
  also be `{"any": [...]}`, `{"all": [...]}` or `{"not": {...}}`, nested as needed.
  A device state or variable can be compared with `one_of`, `not_one_of` and `not_equals` as well as `equals`.
- `unless`: the rule does not run if any of these holds; same items as `if`. See `dishwasher-not-running.json`, which lists the states that count as running with `not_one_of`: an empty or unexpected state counts as not running.
- `then`: steps run in order.
- Durations are strings: `"90s"`, `"10m"`, `"2h"`. Times are `"23:00"` or
  sun-relative: `"sunset-20m"`, `"sunrise+1h"`.
- `{"calendar": {"weekday": ["weekdays"]}}` in `if` limits an automation to some days; see `weekday-morning-lights-off.json`.
- No branching inside `then`, as with a native Indigo trigger. Two outcomes
  are two automations. No embedded scripts.
- `{"log": "text"}` writes a line to the Indigo event log. `notify` sends
  to the route chosen in the plugin's settings, which can itself be the log;
  `via` names a specific route, such as `domio`.
