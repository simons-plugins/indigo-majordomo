# Majordomo

A plugin for [Indigo](https://www.indigodomo.com) that runs automations written as
plain text files, so an AI assistant can write them, check them, test them without
touching a device, and explain afterwards what happened and why.

> **majordomo** (noun): the chief steward of a large household, who runs the house on
> the owner's behalf. You tell the majordomo what you want; they keep the standing
> orders, see them carried out, and report back. From Italian *maggiordomo* and
> Spanish *mayordomo*, from Medieval Latin *major domus*, "chief of the house".

That is the job of this plugin. You say what you want in your own words to your AI
assistant. The assistant writes it down as a standing order. Majordomo checks the
order makes sense, carries it out, and keeps a record of every time it acted.

**Status: early preview, for test users.** It runs real automations today. An
assistant can read, check, dry-run and explain them, see their earlier versions, and
save, delete or roll back one, and remove the device of a deleted one. A saved automation that controls devices waits for you to
switch it on, and an automation that controls a lock, a garage or door controller or a listed alarm
panel is refused. See [what works today](#what-works-today) and [what is coming](#what-is-coming).

## Why it exists

In Indigo, what a trigger does and the conditions on it can only be set in the Mac
client. An AI assistant can switch a light for you, but it cannot build you an
automation from start to finish.

Home Assistant users can do that, for three plain reasons: its automations are text,
a bad one is refused with a reason, and every run leaves a record a machine can read.
Majordomo gives Indigo the same three things. It also aims to add what Home Assistant
lacks: a person stays in charge of what goes live, and any change can be undone.

The plugin itself contains no AI and needs no API key. Your own assistant does the
writing. Majordomo does the checking, the running and the explaining, and it works
with no internet connection.

## What an automation looks like

One small file per automation. This one turns the tree lights off at 09:00 on weekdays:

```json
{
  "id": "tree-lights-off-weekday-morning",
  "name": "Tree lights off on weekday mornings",
  "when": [ { "time": "09:00" } ],
  "if":   [ { "calendar": { "weekday": ["weekdays"] } } ],
  "then": [
    { "device": { "id": 281819432, "name": "Kitchen tree lights" }, "turn": "off" }
  ]
}
```

- **`when`** is what sets it off. Any one of several can.
- **`if`** is what must be true at that moment. All must hold.
- **`then`** is what it does, in order.

You do not have to write these yourself; that is the assistant's job. They are
readable so that you can check what it wrote.

## What works today

**It can react to**

- a device state changing, reaching a value, or crossing a threshold, optionally
  only after staying that way for a while ("above 25 for 10 minutes")
- a variable changing or reaching a value
- a time of day, a time relative to sunrise or sunset, or a repeating interval

**It can check**

- device states and variable values
- time windows, including overnight ones, and whether the sun is up
- the calendar: days of the week, months, days of the month, and a yearly date
  range such as 1 December to 6 January
- any of these combined with "any of", "all of" and "not", and exceptions with "unless"
- a value being one of a list, none of a list, or not a given value

**It can do**

- turn a device on or off, toggle it, dim it, set a heating or cooling target
- set a variable
- run an action group, or any other plugin's action
- wait, write to the Indigo event log, and notify (to the event log; a notification to a phone or by email is a plugin action step, checked against the other plugin's own action file when a rule is validated or applied)

**An assistant can ask it** (seven read-only requests, and four that write)

| Request | What it gets back |
|---|---|
| The spec reference | The exact file format, so it writes valid files first time |
| List automations | Every automation and its state |
| Get one | The file as loaded, and how it has been doing |
| Its traces | Each time it fired: what set it off, each condition's verdict, what each step did |
| Validate a file | Every problem at once, each with its location and how to fix it |
| Explain (dry run) | "What would this do now, at 23:00, or if this sensor read 5?", with nothing executed |
| Versions | The last 20 saved versions of an automation, even a deleted one, and the text of any of them |
| Apply a file | Checks it like Validate, then refuses it if a step would control a lock, a garage or door controller, a device Indigo asks you to confirm, or an alarm panel you listed. Only if it passes, writes the file; it never switches the rule on |
| Roll back | Takes a saved version, including one of a deleted automation, and puts it through the same checks as Apply (a device that is gone, or one the safety list now refuses, stops it). It never switches the rule on |
| Delete a file | Removes the automation's file and nothing else: the saved versions stay, and its device shows "problem" until you remove it |
| Remove devices | Deletes the Indigo device of an automation whose file is gone (one, or all of them), the same as the menu item "Remove Devices of Deleted Automations". It never touches the device of an automation that still exists, and it does not check what else in Indigo uses the device |

**A page shows it all, and has one switch**

- Your rules in plain English, with what is waiting for you and exactly what changed in it, the other rules that use the
  same devices, each rule's saved versions with a diff, and what ran recently and why. Open it at
  `http(s)://<your Indigo server>/static/pages/majordomo.html`; the plugin installs it for you.
- The page has exactly one control: it can switch a rule's own Indigo device on or off, the same switch you have in any
  Indigo client (switching on asks you to confirm). It cannot edit, delete, apply or roll back anything.
  See [the dashboard](docs/dashboard.md) and [ADR-0010](docs/adr/0010-the-dashboard-may-switch-a-rules-device.md).

**It is careful**

- A file that refers to a device, state or variable that does not exist is refused,
  with the reason.
- A device that cannot be read makes a condition "unknown", never "false", and an
  automation does not act on unknown.
- An automation that starts more than 30 times in a minute is stopped.
- Nothing fires merely because the plugin started.

**Each automation is an Indigo device**

- The plugin creates one on/off device per automation, in a "Majordomo" device
  folder, with a one-line plain-English summary of what it does.
- Each device's name starts with a prefix (default "Rule: ", set in the plugin's
  settings), so a rule is not mistaken for a real device once you move it. Rename
  one yourself and the plugin leaves your name alone.
- An automation runs only while its device is on, so you can see it and switch it
  from any Indigo client.
- The plugin's settings choose whether new and changed automations start switched
  on, or wait for you to switch them on. By default, one that controls devices waits.
- This is a soft gate: it makes switching on a separate, visible act, but Indigo
  cannot tell your tap from an assistant's request. See
  [the decision record](docs/adr/0004-each-automation-is-an-indigo-device-with-a-soft-gate.md).

**It keeps an assistant away from the dangerous devices**

- When an assistant saves an automation, a step that controls a lock, a garage or door controller, a device that has
  Indigo's "must confirm" flag, a device of a plugin you list (the Texecom alarm plugin is listed by default) or a
  device id you list is refused, with the device and the reason, and so is any action of a plugin you list. A device it
  cannot read is refused too.
- You can widen or narrow the list in the plugin's settings. It cannot see inside an action group, so one that
  controls such a device is not caught (the reply says so), nor is a device that stands in for a lock (a device group
  or masquerade device: list its id), nor an alarm panel whose plugin you have not listed, and a file you put in the folder
  by hand is not checked. It is a backstop: read a rule as written before you switch it on.
  See [the decision record](docs/adr/0009-device-policy-at-the-apply-boundary.md).

## What is coming

In this order:

1. **The device policy checked when a rule runs**, not only when it is applied (see the decision record, ADR-0009).

Not planned: a visual rule editor, and creating or editing Indigo's own triggers
and schedules. Majordomo does its own watching and leaves yours alone.

## Trying it

You need Indigo with plugin API 3.6 or later. It is developed and tested on Indigo 2026.1.

1. Download `Majordomo.indigoPlugin.zip` from the
   [latest release](https://github.com/simons-plugins/indigo-majordomo/releases/latest) and unzip it.
2. Double-click `Majordomo.indigoPlugin` to install it, and enable it.
3. The plugin creates a folder for automations:

   ```
   <Indigo install folder>/Preferences/Plugins/com.simons-plugins.indigo-majordomo/automations/
   ```

4. Put an automation file in that folder. It is picked up within about ten seconds,
   and the Indigo event log says whether it loaded or why it was refused. The
   [examples](examples/) are a starting point; their device ids are made up, so
   change them to yours.
5. Open the dashboard at `http(s)://<your Indigo server>/static/pages/majordomo.html`
   (Indigo's web server asks you to sign in). The plugin installs the page itself.

**With an assistant.** The requests above are ordinary Indigo plugin actions, so
any MCP server that can run a plugin's actions can reach them.
[Indigo MCP Lite](https://github.com/simons-plugins/indigo-mcp-lite) does. A good
first prompt is: *"Read Majordomo's spec reference, then write an automation that
does X, validate it and explain it, then apply it."* Apply writes the file and the plugin loads it a few
seconds later; the assistant checks with List that it did. You can still put a file in the folder yourself.

**While it is a preview**

- Start with automations that only write to the log or notify, then move on to ones
  that switch things.
- With the default settings, a new automation that controls devices waits until you
  switch its device on. One that only logs or notifies starts straight away.
- To stop one, switch its device off. Deleting its file also stops it. A rule's device is its
  only on/off: the spec has no `enabled` key (a file that has one does not load).
- [Running it](docs/running.md) explains the log lines and the `status.json` file
  that shows what the plugin is doing.

Please report what you tried, what you expected and what happened in an
[issue](https://github.com/simons-plugins/indigo-majordomo/issues). Automations you
wanted and could not express are the most useful reports of all.

## For contributors

Collaboration is wanted. Everything you need is in this repository.

- [CONTRIBUTING.md](CONTRIBUTING.md): how to help, and the rules reviews are held to.
- [Decisions](docs/adr/INDEX.md): what has been decided and why. Read these before
  proposing a design change; a design change needs a decision record in the same
  pull request.
- [PRD](docs/plans/PRD-indigo-majordomo.md): goals, safety, milestones and open questions.
- [Spec reference](docs/spec-reference.md): the automation file format, as validated.
- [Engine semantics](docs/engine.md): when an automation fires, three-valued
  conditions, step failure, modes and traces.
- [Agent actions](docs/agent-actions.md): what an assistant can call, with inputs and replies.

How the code is laid out:

- **The engine is pure Python** with no Indigo import, so all of its behaviour is
  tested without a server.
- **A thin adapter** connects it to Indigo. One worker thread does all the work;
  Indigo's callbacks only queue events.
- **Standard library only.** No bundled dependencies, no network calls, no model calls.

Run the tests with:

```
python3 -m pytest tests -q
```

No Indigo server or credentials are needed. The suite has over a thousand tests and
runs in a few seconds.

Good first contributions: a real automation you would like an assistant to be able
to write (as an issue or an example file), a report from trying the preview, or a
review of an open pull request.

## Licence

MIT. See [LICENSE](LICENSE).
