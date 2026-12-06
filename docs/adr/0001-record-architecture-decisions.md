---
parent: Decisions
nav_order: 1
title: "ADR-0001: Record architecture decisions in this repository"

status: "accepted"
date: 2026-12-06
decision-makers: Simon Clark
consulted: none
informed: none
---
# ADR-0001: Record architecture decisions in this repository

## Context and Problem Statement

Majordomo is open source and is meant to attract collaborators. A decision
that lives in a maintainer's head, a chat log or a private note will be
re-argued by the next contributor, or silently broken. Where do the reasons
behind this plugin's design live?

## Decision Drivers

* A new contributor, human or AI agent, must be able to find out why the code
  is shaped the way it is without asking.
* Decisions must be reviewable in the same pull request as the code they govern.

## Considered Options

* ADRs in `docs/adr/` in this repository, MADR 4.0.0 format
* Decisions in issues, pull request descriptions and code comments only

## Decision Outcome

Chosen option: "ADRs in `docs/adr/`", because it is the only option a
contributor can read offline, grep, and change through review.

### Consequences

* Good, because every load-bearing design choice has one findable home.
* Bad, because it is a small tax on any change that alters the design.

### Confirmation

A pull request that changes behaviour an Accepted ADR describes either
conforms to it or adds a superseding ADR in the same pull request.

## More Information

* Format: MADR 4.0.0, https://adr.github.io/madr/
* Template: `0000-template.md`. Index: `INDEX.md`.
* An Accepted ADR is not edited. It is superseded by a new one.

## For AI agents
- DO: read `docs/adr/INDEX.md` before proposing a design change.
- DO: add a new ADR, status "proposed", when a change contradicts an Accepted one.
- DON'T: edit an Accepted ADR to make a change fit.
