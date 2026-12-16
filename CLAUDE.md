# CLAUDE.md — Majordomo

> **Part of the [Indigo workspace](../CLAUDE.md)** — see root for cross-project map, standards, and tooling.

## Project Identity

- **Name**: Majordomo
- **Type**: Indigo plugin (milestone M2, first slice: the engine runs specs from a folder, seven read-only agent actions (`spec_reference`, `list`, `get`, `traces`, `validate`, `explain`, `versions`) answer from a snapshot (`versions` reads the kept spec versions, ADR-0007), and three write actions, `apply`, `delete` and `rollback`, write or remove one spec file, and `remove_devices` deletes the Indigo device of a rule whose file is gone through the menu item's own code (ADR-0016), with a minimal device deny list enforced inside the shared apply path (ADR-0009; `rollback` restores a kept version through that same path, ADR-0007); a dashboard page in Web Assets is fed by a data file the plugin writes and has one control, switching a rule's Indigo device on or off through Indigo's own API (ADR-0006, ADR-0010, `docs/dashboard.md`); each automation is an Indigo relay device whose on/off is a soft approval gate, ADR-0004; `validate`, `apply` and `rollback` check a `plugin_action` step against the other plugin's own Actions.xml (a wrong action id is refused, an unknown prop name is a `warnings` entry, ADR-0014); no hard approval gate, by decision, ADR-0013: `validate`, `apply` and `rollback` reply with the plugin's own `sentence` for the agent to show the person)
- **Shortcut**: `majordomo`
- **Plugin id**: `com.simons-plugins.indigo-majordomo`
- **GitHub**: [simons-plugins/indigo-majordomo](https://github.com/simons-plugins/indigo-majordomo) (public, MIT). Every merge to `main` whose `PluginVersion` has no tag yet publishes a GitHub release with the bundle zip (`.github/workflows/create-release.yml`).
- **Language**: Python 3.10+ (stdlib only — no bundled deps)

## Role in the workspace

A general automation engine whose automations are text specs an AI agent
writes, validates, runs and explains. Standalone: no dependency on Lamplighter
or Home Intelligence. Workspace-level record:
[ADR-0010](../docs/adr/0010-ai-authored-automations-in-standalone-plugin.md).

**This repo is open source and seeks collaborators.** Everything a
contributor needs must be in the repo, not in the workspace or in memory:

- **PRD**: [`docs/plans/PRD-indigo-majordomo.md`](docs/plans/PRD-indigo-majordomo.md)
- **Decisions**: [`docs/adr/INDEX.md`](docs/adr/INDEX.md) — read before any design change
- **Code guidance**: [`CONTRIBUTING.md`](CONTRIBUTING.md) — the rules reviews are held to

## Rules for this repo

- A design change needs an ADR in `docs/adr/` in the same PR. Never edit an
  Accepted ADR; supersede it. If a request contradicts an Accepted ADR, stop
  and surface the conflict.
- The dashboard page may do one thing besides read: switch a rule's own Indigo device on or off (this repo's ADR-0010). Do not add
  an edit, delete, apply or rollback control, a plugin HTTP handler or a second data file read to it without a new ADR.
- Follow `CONTRIBUTING.md`. If you learn a rule a contributor would need,
  put it there, not only here.
- Public docs must stand alone: no references to private notes, the home
  server by name, or workspace-only files.

## Related projects

- [`../indigo-lamplighter/`](../indigo-lamplighter/) — sibling plugin whose layout, plist and test style this follows. Patterns only; no shared code.
- [`../indigo-mcp-lite/`](../indigo-mcp-lite/) — its generic `plugin_execute_action` is the first agent surface (PRD section 9).

## Standards (inherited)

Inherits workspace standards from [root CLAUDE.md](../CLAUDE.md#common-standards-apply-to-every-project-unless-its-claudemd-overrides). Key points:

- **Plugin work requires `/indigo:dev` first**, including one-liners and tests. Do not use `__file__` in plugin code.
- **Version**: `PluginVersion` in `Info.plist` (`YYYY.R.P`); `CFBundleVersion` stays `1.0.0`.
- **Testing**: pytest with a fake `indigo` in `tests/conftest.py`.
- **Merge**: GitHub PR only, never `--admin`, never squash, wait for Simon's go-ahead.
