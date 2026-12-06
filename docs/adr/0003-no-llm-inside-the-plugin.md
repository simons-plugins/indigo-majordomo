---
parent: Decisions
nav_order: 3
title: "ADR-0003: The plugin makes no LLM calls; the user's own AI client authors"

status: "accepted"
date: 2026-12-06
decision-makers: Simon Clark
consulted: none
informed: none
---
# ADR-0003: The plugin makes no LLM calls; the user's own AI client authors

## Context and Problem Statement

Majordomo exists so AI agents can write automations. Should the plugin itself
call a language model, or should it be a tool that an external agent drives?

## Decision Drivers

* Running automations must be deterministic and must work with no internet.
* No API key, model choice or per-token cost should be built into a plugin
  that runs a house.
* Users already have an AI client (Claude, ChatGPT, a coding agent) and will
  have a better one next year.
* A contributor must be able to run the whole test suite with no credentials.

## Considered Options

* A. No LLM in the plugin. An external agent authors through the plugin's actions.
* B. The plugin calls a model itself to turn requests into specs.

## Decision Outcome

Chosen option: "A. No LLM in the plugin", because it keeps the engine
deterministic and offline, and leaves model choice and cost with the user.

### Consequences

* Good, because the engine's behaviour is fully testable and reproducible.
* Good, because there are no credentials to store and no vendor to depend on.
* Bad, because the plugin cannot offer "describe it in words" on its own; the
  user needs an AI client connected over MCP.
* Neutral, because the plugin must therefore explain itself well to an agent:
  a spec reference, precise validation errors, traces and dry-run.

### Confirmation

The plugin has no network client for any model provider, stores no model
credentials, and its test suite passes with networking disabled.

## More Information

* PRD goal 8 and section 9: `docs/plans/PRD-indigo-majordomo.md`

## For AI agents
- DO: improve what the plugin tells an authoring agent (errors, traces, the spec reference).
- DON'T: add a model SDK, an API key setting or a model call to the plugin.
