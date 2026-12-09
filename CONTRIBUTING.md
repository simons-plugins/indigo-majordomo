# Contributing to Majordomo

Majordomo is an open-source (MIT) automation engine for
[Indigo](https://www.indigodomo.com) whose automations are text files an AI
agent can write, validate, run and explain. Collaboration is wanted: ideas,
issues, reviews and code, from people and from AI agents working for them.

It is early. Read the status line in `README.md` before assuming a feature exists.

## Start here

1. `docs/plans/PRD-indigo-majordomo.md`: what it is for and the milestones.
2. `docs/adr/INDEX.md`: the decisions already made, and why.
3. This file: how the code is expected to look.

## Ways to help

- **Use cases.** Open an issue describing an automation you want an agent to
  be able to write. Real examples shape the spec more than anything else.
- **Design review.** ADRs marked "proposed" are open for argument. Comment on
  the pull request or issue that carries them.
- **Code.** Pick an issue, or open one first for anything larger than a fix,
  so the design is agreed before the work is done.

## Design decisions (ADRs)

- A change that alters the design needs an ADR in `docs/adr/`, in the same
  pull request, using `0000-template.md`, with status "proposed".
- An Accepted ADR is not edited. Supersede it with a new one.
- If your change contradicts an Accepted ADR, say so up front. That is a
  conversation, not a rejection.

## Code guidance

These are the rules reviews are held to. Each has a reason; if a rule is
wrong for your case, say why in the pull request.

**Scope**
- Standard library only. No runtime dependencies, no model SDKs, no network
  calls to AI providers (ADR-0003).
- The smallest change that solves the stated problem. No speculative
  options, no refactoring of code the change does not need to touch.
- Python 3.10+. Match the style of the surrounding code; lines up to 120 characters.

**Indigo specifics**
- Use the documented API for the Indigo version in `Info.plist`
  (https://docs.indigodomo.com). Do not guess constants or method names; if
  the docs do not confirm it, test it on a server and say so in the pull request.
- Call `super()` in callbacks that have a base implementation. Log with
  `self.logger`, and unexpected errors with `self.logger.exception`.
- Do not use `__file__` in `plugin.py`; it is undefined under Indigo.
- An action must return quickly, and must return `None`, a string, number or bool, or a list or dict of those.
  A returned dict whose keys are not valid XML names hangs the caller, so a dict reply has fixed, letters-only keys
  and never an id or other user text as a key (ids are values, in a list of objects; see
  `docs/agent-actions.md`). Never call the engine or the store from an action callback, only the loop does.
- Every Indigo callback, including the on/off, `deviceDeleted`, `deviceStartComm` and menu callbacks of the automation
  devices, only filters and enqueues; the loop does the work. Write a device state only when its value changed, with
  keyword arguments (the third positional argument of `updateStateOnServer` is not the display value).
- Never write to the Indigo database file (ADR-0002).

**Failing honestly**

This engine acts on a house, and its caller is usually an AI agent that will
believe what it is told. The most damaging bug is an honest-looking answer
produced when the code could not do its job.

- A lookup that fails is not the same as a thing that does not exist. Indigo
  raises `KeyError` for "no such object" and may raise anything else for "the
  lookup itself failed". Keep them apart, in code and in what is reported.
- "Unknown" is not "false". A condition on a device that cannot be read does
  not pass and does not fail; the automation does not act, and the trace says why.
- Never return an empty result for a failed operation. Raise, or report that
  the answer is incomplete in the response itself.
- No bare `except`, and no `except Exception: pass`.

**Safety**
- Every path that creates or changes an automation goes through the single
  validate-and-apply boundary. Safety checks live there, never only in a caller.
- The dashboard page may switch a rule's own Indigo device on or off and nothing else (ADR-0010). It never edits,
  deletes, applies or rolls back, never shows a switch as done before a data refresh shows it, and puts every piece of
  data on screen as text. Anything more needs an ADR.
- A change that widens what an automation may control (locks, doors, alarm,
  heating) needs its own issue and review.

## Tests

- `python3 -m pytest tests -q`. The suite needs no Indigo server and no credentials.
- `indigo` is replaced by a hand-written fake in `tests/conftest.py` (not `unittest.mock`). The fake must not be
  more forgiving than the documented API: only documented command names exist (a wrong-case name raises
  `AttributeError`), and its `indigo.Dict` refuses the keys and values the real one refuses and lacks the methods
  the real one lacks. If you teach the fake something, cite the documentation page for it.
- For a bug: write a test that reproduces it, then fix it.
- Test the failure paths, not only the happy one. For each promise a function
  makes, ask "when could this return nothing and be wrong?" and test that.
- To prove something did not happen, hand the code a dependency that raises
  if touched.
- A test named `..._returns_empty_when_..._unavailable` that asserts an empty
  result is blessing a bug. Not crashing is right; a bare empty answer is not.

## Pull requests

- One purpose per pull request. Explain what changed and how you tested it,
  including anything you could not test on a live Indigo server.
- Bump `PluginVersion` in `Info.plist` (format `YYYY.R.P`): patch for fixes
  and internal changes, minor for anything a user would notice.
  `CFBundleVersion` stays `1.0.0`.
- Commits are merged as they are, not squashed. Keep them meaningful.
- AI-assisted contributions are welcome. You are responsible for what you
  submit: read it, run it, and say what was and was not verified.

## Reporting problems

Open an issue with the Indigo version, the plugin version, the automation
spec involved and the relevant event log lines. Remove API keys, addresses
and anything else private first.
