# Majordomo

An automation engine for [Indigo](https://www.indigodomo.com) whose
automations are text files an AI agent can write, validate, run and explain.

**Status: milestone M2, first slice, early.** The engine runs automation specs from a folder
(see [running](docs/running.md)), and six read-only [agent actions](docs/agent-actions.md) let an agent read
the spec format, list and inspect automations, read traces, validate a spec and dry-run an automation. Each automation is also an Indigo device (a relay) that
any client can switch on and off, with settings for which rules start off. Actions that write, the hard approval gate and
the device safety policy are not built yet, so treat it as a preview. See the milestones in the
[PRD](docs/plans/PRD-indigo-majordomo.md).

## Why

In Indigo, what a trigger does and the conditions on it can only be set in
the Mac client, so an AI agent cannot build an automation end to end. Home
Assistant is agent-programmable because its automations are text, writes are
validated, and runs leave traces. Majordomo brings those three properties to
Indigo, and adds what Home Assistant lacks: approval before a new automation
acts, a safety policy for sensitive devices, and rollback.

The plugin makes no AI calls itself. Your own AI client does the authoring
over MCP; the plugin validates, runs and explains.

## Read more

- [PRD](docs/plans/PRD-indigo-majordomo.md): goals, the automation spec, safety, milestones.
- [Running it](docs/running.md): where spec files go, what the log lines and `status.json` mean, what is not built yet.
- [Agent actions](docs/agent-actions.md): the read-only actions an AI agent calls, their props and replies.
- [Spec reference](docs/spec-reference.md): the automation file format, as validated.
- [Engine semantics](docs/engine.md): when an automation fires, three-valued conditions, step failure, modes, traces.
- [Decisions](docs/adr/INDEX.md): what has been decided and why.
- [Contributing](CONTRIBUTING.md): how to help, and the code guidance reviews are held to.

## Contributing

Collaboration is wanted, especially real examples of automations you would
like an agent to be able to write, and review of the ADRs marked "proposed".
Start with [CONTRIBUTING.md](CONTRIBUTING.md).

## What it does today

Put a spec file in the automations folder and the plugin validates it, loads it
and runs it: it watches the device states and variables the spec names, keeps
its own clock for time triggers, acts, and records a trace of every firing.
The read-only agent actions (see [agent-actions](docs/agent-actions.md)) answer questions about it; there are
no menus, and the event log and `status.json` are how a person sees what it is doing. Details in [docs/running.md](docs/running.md).

## Tests

```
python3 -m pytest tests -q
```

No Indigo server or credentials are needed.

## Licence

MIT. See [LICENSE](LICENSE).
