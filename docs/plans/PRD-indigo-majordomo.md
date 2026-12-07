# PRD — Majordomo (`indigo-majordomo`)

A general automation engine whose automations are text files an AI agent
writes, validates, runs and explains. One plugin, many automations.

- **Plugin id**: `com.simons-plugins.indigo-majordomo`
- **Name**: Majordomo, one word (chosen 2026-12-06; no plugin of that name in the Indigo Plugin Store on that date)
- **Status**: PRD draft, 2026-12-06. M1 engine built. M2 first slice built (six read-only agent actions `spec_reference`,
  `list`, `get`, `traces`, `validate`, `explain`; see `docs/agent-actions.md`). Decision records: `docs/adr/` (ADR-0002, ADR-0003).
- **Licence**: MIT. Contributions welcome; see `CONTRIBUTING.md`.
- **Standalone**: no dependency on Lamplighter or Home Intelligence. Their
  patterns are copied as ideas; no code or schema is shared.

---

## 1. Summary

Users say they are leaving Indigo for Home Assistant because AI can program
it. Research (2026-12-06) shows HA's own AI tools cannot author automations
either. HA is agent-programmable for three reasons: automation logic is text,
there is a validating write path that reloads one automation, and runs leave
machine-readable traces. Indigo's native automations have none of these: an
automation's actions and conditions can only be set in the Mac client.

This plugin gives Indigo those three things for its own automations, and adds
what HA lacks: a confirmation gate, a device safety policy and rollback.

## 2. Goals

1. An agent with MCP access authors a complete automation (what it watches,
   conditions, actions) with no step in the Mac client.
2. Every write is validated first, and a rejected spec names the exact path
   and reason, so the agent can fix its own mistake.
3. Every run leaves a trace: what fired it, which conditions passed or failed,
   which actions ran and what each returned.
4. Any automation can be dry-run ("what would this do now, or at 23:00?")
   without touching a device.
5. Each automation is visible in Indigo as a device with on/off, last-fired
   and last-result states, so the Mac client, the built-in MCP and dom.io all
   see it.
6. A person stays in charge: new and changed automations follow a safety
   policy (§8), and any version can be rolled back.
7. A dashboard page shows automations, recent traces and anything awaiting
   approval.
8. Stdlib only. No LLM call and no API key inside the plugin: the user's own
   AI client does the authoring.

## 3. Non-goals (v1)

- Creating, editing or depending on native Indigo triggers, schedules or
  action groups. Their actions and conditions cannot be set from code, and
  the plugin does its own watching; see §10 and ADR-0002.
- Replacing Lamplighter (lighting zones) or Home Intelligence (weekly digest).
- A visual rule editor. The dashboard reviews and approves; agents and text
  editors author.
- Device lookup or device control tools. Indigo 2026.1's built-in MCP server has those.
- Generating plugins for new hardware. That is the plugin factory's job.

## 4. What is copied from Home Assistant, and what is not

| HA property | Here |
|---|---|
| Logic is text on disk; UI and agent share one source | One JSON file per automation in a user-visible folder |
| Validating write that reloads one automation | `validate` and `apply` actions; atomic replace; only that automation reloads |
| Traces an agent can read | Per-automation trace ring, readable by action and on the dashboard |
| Huge public corpus of examples | Not available. Mitigated by a small schema, strict validation and a spec reference the agent reads first |
| No confirmation gate, admin-only token, no rollback | Deliberately not copied; see §8 |

## 5. The automation spec

One JSON document per automation. Small on purpose: no expression language,
no embedded code in v1.

- `id`, `name`, `description`, `enabled`
- `when` (one or more, any fires it):
  - device state changes / becomes / crosses a threshold, with optional `for` duration
  - variable changes / becomes
  - time of day, sun-relative time, interval
- `if` (all must hold): device state, variable value, time window, sun up/down,
  calendar (days of the week, months, days of the month, a yearly date range),
  another automation's state (planned, not in the first engine release).
  `any` / `all` / `not` nest up to 16 levels; nested conditions are common in
  real setups, so this is in v1.
- Devices and variables are referenced by `id` and `name`. The id is
  authoritative. The name is checked only when a spec is applied; a later
  rename in Indigo never fails an automation, and the plugin refreshes the
  stored name.
- `then` (in order): device on/off/toggle/brightness/setpoint, set variable,
  execute action group, execute any plugin's action, delay, log (a line in
  the Indigo event log), notify (via a route the user chooses in settings;
  the log is a valid route). No branching and no embedded scripts, matching a
  native trigger: two outcomes are two automations.
- `mode`: what happens if it fires while still running (skip, restart, queue).

Notify routes: `notify` is a thin layer over "execute another plugin's
action". A route maps `title` and `message` (and an optional recipient) onto
one plugin's send action and its own field names, so any plugin with a send
action can be a route: dom.io push, Pushover, email. `via` takes one route or
a list. Routes are defined once in settings, not in each automation. The
trace records a notification as dispatched, not delivered, because Indigo
does not report whether the other plugin succeeded.

Known limit: the plugin can watch device states and variables, not another
plugin's custom events (Indigo delivers those only to native triggers). An
automation reacts to the state change behind the event instead. Found with
the first real example, `examples/coffee-tank-refilled.json`.


## 6. Lifecycle

1. **Validate**: schema, then references. Every device, state, variable,
   action group and plugin action named must exist. A lookup that fails is an
   error, never a pass.
2. **Apply**: atomic file replace, previous version kept (last N), only that
   automation reloads. Not atomic with anything else.
3. **Run**: the plugin subscribes to device and variable changes itself and
   keeps its own clock for time-based `when` clauses.
4. **Trace**: fired-by, each condition's verdict, each action's result or error.
5. **Explain / dry-run**: evaluate against live or hypothetical inputs, act on nothing.
6. **Roll back**: restore any kept version through the same validate-and-apply path.

## 7. Visibility in Indigo

Each automation is a plugin device, created by the plugin:
- on/off is enabled/disabled
- states: `lastFired`, `lastResult`, `runCount`, `consecutiveFailures`,
  `approvalState`, `connected`-style health for unresolved references
- deleting the device does not delete the spec silently; the plugin reports the mismatch

## 8. Safety

This is the selling point against HA, so it is a v1 requirement, not polish.

- **Device policy**: a deny list by default for locks, garage and door
  controllers, alarm panels and anything carrying `MCPMustConfirm`; the user
  can widen or narrow it. The check lives at the single apply boundary, not
  in each caller.
- **Approval**: an automation an agent creates or changes starts in a
  `pending` state and does not act until approved. Where approval happens
  (dashboard, Indigo device, or auto-approve for low-risk targets) is open (§13).
- **Runaway guards**: per-automation rate limit, loop detection when an
  automation's action fires its own `when`, auto-disable after repeated failures.
- **Unknown is not false**: a device that cannot be read makes a condition
  `unknown`, the trace says so, and the automation does not act on it.

## 9. Agent surface

Plugin actions, discoverable and callable today through mcp-lite's generic
`list_plugin_actions` / `plugin_execute_action`, so v1 needs no mcp-lite change:

`list`, `get`, `validate`, `apply`, `delete`, `enable`, `explain`, `traces`,
`versions`, `rollback`, `spec_reference`.

Constraints already known in this workspace:
- An action's return value must use keys that are valid XML names, or the
  caller hangs for about five minutes.
- `plugin_execute_action` has no confirmation gate, so the plugin enforces §8 itself.
- Dedicated mcp-lite tools (as Lamplighter has) are a later option if the
  generic path proves clumsy.

## 10. Native Indigo triggers: not used

The plugin does all of its own watching. It does not create, duplicate or
depend on native Indigo triggers (ADR-0002).

A bridge was considered: a native trigger does the watching and its one
action tells the plugin which automation to run. It was dropped because it
saves little and costs a lot:

- one automation would live half in Indigo's database and half in the spec
  file, and the two can drift
- versioning and rollback would cover only the plugin's half
- schedules cannot be created from code, so time-based automations need the
  plugin's own clock anyway
- durations and thresholds are limited to what a native trigger can express
- it needs a donor trigger made by hand

It can be revisited if Indigo makes trigger actions and conditions scriptable.

## 11. Dashboard

An HTML page synced into Indigo's Web Assets, as Lamplighter and UniFi
Protect do. Shows: automations and their state, recent traces, pending
approvals with a readable summary and a diff against the previous version.
Any handler behind it must return immediately; nothing slow runs in an IWS request.

Layout and approval interaction to be discussed before building.

## 12. Milestones

- **M0** Skeleton plugin that installs and loads, with tests and repo docs.
- **M1** Engine: device-state and time `when`, `if`, device and variable
  `then`, validation, traces. Specs edited by hand.
- **M2** Agent surface (§9), explain, versions, rollback.
- **M3** Safety policy and approval flow (§8).
- **M4** Dashboard (§11).

## 13. Open questions

1. Vocabulary: call each automation a "standing order" in the UI and docs, or keep "automation".
2. Where approval happens, and whether low-risk automations auto-approve.
3. Whether the spec folder should be a git repository the plugin commits to.
4. Notification: which plugin action is the default (Pushover, dom.io push).
5. Whether to offer an import that reads an existing native trigger's decoded
   contents (via mcp-lite) and proposes an equivalent spec.

## 14. Testing

Follows the workspace degradation-path convention. One adversarial test per
promise, including: validation never passes a spec whose reference lookup
failed; a condition on an unreadable device is `unknown`, not false; a trace
is written when an action raises; apply never leaves a half-written file;
the device-policy check cannot be bypassed by any action.
