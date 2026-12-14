# PRD — Majordomo (`indigo-majordomo`)

A general automation engine whose automations are text files an AI agent
writes, validates, runs and explains. One plugin, many automations.

- **Plugin id**: `com.simons-plugins.indigo-majordomo`
- **Name**: Majordomo, one word (chosen 2026-12-06; no plugin of that name in the Indigo Plugin Store on that date)
- **Status**: PRD draft, 2026-12-06. M1 engine built. M2 first slice built (seven read-only agent actions `spec_reference`,
  `list`, `get`, `traces`, `validate`, `explain`, `versions`) and the write actions `apply`, `delete` and `rollback`, with
  the device policy at the apply boundary (M4 and the policy part of M5, ADR-0009). See
  `docs/agent-actions.md`. Decision records: `docs/adr/`.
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

- `id`, `name`, `description` (there is no `enabled` key: a rule's Indigo device is its only on/off, ADR-0008)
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
  the Indigo event log), notify (log only; a notification to a
  phone or by email is a plugin action step, see below and ADR-0014). No branching and no embedded scripts, matching a
  native trigger: two outcomes are two automations.
- `mode`: what happens if it fires while still running (skip, restart, queue).

Notifications: there are no notify routes (ADR-0014 replaces the idea this
section first had, a named route mapping `title` and `message` onto one
plugin's send action). A rule names its notification action directly as a
`plugin_action` step (dom.io push, Pushover, email), the way an Indigo
trigger carries its own action settings, so changing where an alert goes is a
new version of the rule, visible in its history. `notify` stays and writes to
the log only. Because the agent must then know another plugin's action id and
field names, `validate`, `apply` and `rollback` check a `plugin_action` step
against that plugin's own Actions.xml: a wrong action id is refused, an
unknown prop name is a warning. The trace records a notification as
dispatched, not delivered, because Indigo does not report whether the other
plugin succeeded.

Known limit: the plugin can watch device states and variables, not another
plugin's custom events (Indigo delivers those only to native triggers). An
automation reacts to the state change behind the event instead. Found with
the first real example, `examples/coffee-tank-refilled.json`.


## 6. Lifecycle

1. **Validate**: schema, then references. Every device, state, variable,
   action group and plugin action named must exist. A lookup that fails is an
   error, never a pass.
2. **Apply**: the device policy first (§8), then an atomic file replace, previous version kept (last N), only that
   automation reloads. Not atomic with anything else. Built (ADR-0009).
3. **Run**: the plugin subscribes to device and variable changes itself and
   keeps its own clock for time-based `when` clauses.
4. **Trace**: fired-by, each condition's verdict, each action's result or error.
5. **Explain / dry-run**: evaluate against live or hypothetical inputs, act on nothing.
6. **Roll back**: restore any kept version through the same validate-and-apply path.

## 7. Visibility in Indigo

Each automation is a plugin device (a relay), created by the plugin in a device folder "Majordomo", named after the
automation with a prefix (default "Rule: ", a setting; ADR-0005) and linked to its spec by the automation id in its props. Built in the device slice; see ADR-0004.
- on/off is the only switch: on means the rule may run, off means it does not. The spec has no `enabled` key
  (ADR-0008; a file that has one does not load), so "paused" is recorded only in Indigo, on the device, and not in a rule's text or its kept versions.
- a status with four values: on, off, waiting to be switched on, problem. "Waiting" is an off device the plugin
  itself switched off (or created off) and nobody has switched on since.
- states: a one-line plain-English summary, `lastFired`, `lastResult`, `runCount`
  (`consecutiveFailures` and unresolved-reference health are not built yet)
- deleting the device stops the rule and the plugin reports the mismatch (log and `status.json`); the spec file is
  untouched and the device is not recreated by itself. A menu item recreates missing devices, off and waiting.
- a removed spec leaves its device, marked problem and off; a second menu item removes such devices.

## 8. Safety

This is the selling point against HA, so it is a v1 requirement, not polish.

- **Device policy** (built with `apply`, ADR-0009): a deny list by default for locks, garage and door
  controllers, alarm panels and anything carrying `MCPMustConfirm`; the user
  can widen or narrow it (plugin settings: denied device ids, denied plugin ids, exempt device ids). The check lives at
  the single apply boundary, not in each caller, and refuses a device it cannot read. Alarm panels are denied by owning
  plugin id (default: the Texecom plugin), as Indigo has no type for them; an action of a denied plugin is refused too.
  Known limits, stated in the ADR: it cannot look inside an action group, another plugin's action props or what a
  device-less plugin action controls, a virtual device standing in for a lock is not caught, a garage or door controller is recognised by its
  documented `subType` text only, a hand-edited file is not checked, and it is not applied when a rule runs.
- **Approval, as a soft gate first**: an automation an agent creates or changes is
  switched off ("waiting to be switched on") when it controls devices, and does not act until its Indigo device is
  switched on, which any client can do (ADR-0004; the plugin's settings choose the rule). It is soft because Indigo
  cannot tell a person's tap from an agent's call: it makes switching on a separate, visible, logged act, not a defence
  against a hostile caller. That is why the device policy above ships with the first write action: an agent that can
  switch a rule's device on could otherwise write and run a rule that unlocks a door. A **hard gate** (a one-time code
  sent to the phone, which the agent cannot read) was considered and not built (ADR-0013). Instead the write actions
  (`validate`, `apply`, `rollback`) reply with the plugin's own sentence describing the rule, for the agent to show the
  person as given.
- **Runaway guards**: per-automation rate limit, loop detection when an
  automation's action fires its own `when`, auto-disable after repeated failures.
- **Unknown is not false**: a device that cannot be read makes a condition
  `unknown`, the trace says so, and the automation does not act on it.

## 9. Agent surface

Plugin actions, discoverable and callable today through mcp-lite's generic
`list_plugin_actions` / `plugin_execute_action`, so v1 needs no mcp-lite change:

`list`, `get`, `validate`, `apply`, `delete`, `explain`, `traces`,
`versions`, `rollback`, `spec_reference`. All are built. `apply`, `delete` and `rollback` are the only ones that write,
and each writes or removes one spec file; neither `apply` nor `rollback` switches a rule on.

There is no `enable` action: a rule is switched on and off through its Indigo device (section 7, ADR-0008).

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

**Status: built** (ADR-0006, ADR-0010, `docs/dashboard.md`): a static page in Web Assets fed by a data file
the plugin writes on its worker loop, with no handler behind it. It shows each rule's state and plain-English summary,
what is waiting to be switched on, and recent runs with their detail, and keeps the run history across restarts.
Approval is the device switch of §7 (ADR-0004), and the page carries it: a rule waiting to be switched on shows what
changed (against the version that last ran, else the previous version, else the whole rule as new) with a confirmed
"Approve and switch on" under it. That is the page's one control, sent to Indigo's own API (ADR-0010); it is still a
soft gate, and an agent can switch the device itself.

## 12. Milestones

- **M0** Skeleton plugin that installs and loads, with tests and repo docs.
- **M1** Engine: device-state and time `when`, `if`, device and variable
  `then`, validation, traces. Specs edited by hand.
- **M2** Agent surface (§9), explain, versions, rollback. The read-only actions and the dry run are built.
- **M2b** Each automation as an Indigo device, with start-mode settings and a plain-English summary (§7, ADR-0004).
- **M3** A dashboard (§11), read-only at first, then with the one switch of ADR-0010. Built.
- **M4** Write actions (`apply`, `delete`, `versions`, `rollback`), validated at one boundary. All four are built;
  `rollback` goes through the same validate-and-apply code as `apply`, policy included (ADR-0007).
- **M4a** The device policy at the apply boundary (§8), pulled forward from M5 to ship with `apply` (ADR-0009). Built.
- **M5** The check of a plugin action step against the other plugin's action file (ADR-0014, built), and the device
  policy checked when a rule runs (and an action group's contents; not built). Notify routes are dropped (ADR-0014).
  The plugin's own sentence in the replies of `validate`, `apply` and `rollback` (ADR-0013) is built.

## 13. Open questions

1. Vocabulary: call each automation a "standing order" in the UI and docs, or keep "automation".
2. ~~Approval starts as the soft gate of ADR-0004 (the device switch, with settings for which rules start off).
   Whether to add a hard gate (a one-time code sent to the phone) once notify routes exist is open.~~ Resolved by
   ADR-0013: no hard gate. The soft gate stays, and the write actions reply with the plugin's own sentence.
3. ~~Whether the spec folder should be a git repository the plugin commits to.~~ Resolved by ADR-0007: no. The plugin
   keeps the last 20 versions of each spec itself, as plain files.
4. Notification: which plugin action is the default (Pushover, dom.io push).
5. Whether to offer an import that reads an existing native trigger's decoded
   contents (via mcp-lite) and proposes an equivalent spec.

## 14. Testing

Follows the workspace degradation-path convention. One adversarial test per
promise, including: validation never passes a spec whose reference lookup
failed; a condition on an unreadable device is `unknown`, not false; a trace
is written when an action raises; apply never leaves a half-written file;
the device-policy check cannot be bypassed by any action.
