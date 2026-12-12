---
parent: Decisions
nav_order: 12
title: "ADR-0012: `unless` and the list comparisons say \"not these\" directly"

status: "accepted"
date: 2026-12-12
decision-makers: Simon Clark
consulted: none
informed: none
---
# ADR-0012: `unless` and the list comparisons say "not these" directly

This adds to the `if` grammar described in the PRD and in `docs/spec-reference.md`. No Accepted ADR is changed; the
engine's rule that an unreadable value is unknown, not false, is kept and relied on.

## Context and Problem Statement

An owner asked an AI agent for "alert me if the dishwasher is not running". The format has no way to say "is none of
these" or "the rule does not run if any of these holds", so the agent wrote a double negative:

```json
"if": [{ "not": { "any": [ four `equals` checks on operationState ] } }]
```

It is correct, and nobody can read it. The page showed "if not ((Dishwasher Connect operationState is 'Run' or ...))",
the Runs card needed special-case wording to turn it back into "must not be" lines, and an agent that wants to write a
rule like this has to know the trick. Specs are written by agents and read and approved by people, so a form that is hard
to read is a safety problem, not only a style one.

How can a spec say "not these" and "unless this" directly, without changing what any existing spec means?

## Decision Drivers

* Every existing spec keeps its exact meaning, validation result and wording of its checks.
* One evaluation path: a second way to judge a condition is a second place for the three-valued logic to be wrong.
* Unknown is not false (CONTRIBUTING, "Failing honestly"). A "not" form that turns an unreadable value into "true" would
  let a rule act on a device that could not be read.
* A person reading the page, and an agent writing a spec, should meet the same words.

## Considered Options

* A. Only fix the page wording of `not` over `any`, and leave the format as it is.
* B. A general `not_` prefix on every comparison (`not_above`, `not_at_least`, `not_becomes`, ...).
* C. Allow list forms in `when` as well (`becomes_one_of`).
* D. Add `unless`, `one_of`, `not_one_of` and `not_equals` for `if` (this decision).

## Decision Outcome

Chosen option: "D". It removes the double negative at the source, adds only what the owner's rules needed, and keeps
every existing spec as it was.

* **`unless`** is an optional top-level list of `if` items (the same grammar as `if`, groups and the new comparisons
  included, and the same nesting limit counted from each item). The rule does not run if **any** item holds. It may be
  used without `if`; an empty list is refused.
* **`one_of`, `not_one_of`, `not_equals`** are comparisons on a device state or a variable, in `if` and `unless`, not in
  `when`. `one_of` and `not_one_of` take 1 to 20 values (`MAX_LIST_VALUES`) with no duplicates; `not_equals` takes one.
  Values are typed as for `equals`, and each is compared with the same `same_value` function. Exactly one comparison per item still holds across the old and new keys.
* **One evaluation path.** `unless` is not evaluated by code of its own. `conditions_of(spec)` appends
  `{"not": {"any": [<unless items>]}}` to the `if` list and the engine, `explain` and the dry run evaluate that list with
  the one `evaluate`. The `not` node in the trace carries `"unless": true`, so words and paths can say where it came
  from; the rest of the tree is exactly what the written-out `not` and `any` would give. A test checks that for every
  combination of true, false and unknown.
* **Different kinds are unknown.** The value read and every value in the rule must be of the same kind: switch
  (true/false), number or text. If any differs, the item is unknown, with a reason naming both kinds ("the value read is
  a switch (on) but the rule compares it with the text "on""), for all four equality comparisons (`equals`,
  `not_equals`, `one_of`, `not_one_of`). Without this, `same_value` being type-strict made `not_equals "on"` of a
  switch true on every firing, and `equals "true"` inside `unless` (or any `not`) could never hold, while the page
  read as if it worked (found in review). In a list, one value of another kind makes the whole item unknown, even when
  the value read is in the list; it is not skipped. This changes `equals` on a mismatch from false to unknown, which
  does not act either way at the top level and closes the `not` hole. `validate` does not compare literals with live
  values: the engine and `explain` report it when the rule is judged.
* **Unknown stays unknown.** An `unless` item that cannot be read leaves the outcome unknown unless something else
  already makes it false (`not` of unknown is unknown, and `any` is true if any item is true, otherwise unknown if any
  is unknown). A value that cannot be read is unknown for `one_of`, `not_one_of` and `not_equals` alike, never true:
  `not_one_of` of nothing read does not pass.
* **Words.** The sentence at the top of a rule reads `unless A or B`, `X is not 'a', 'b' or 'c'` and `X is not 'a'`, and
  never `not ((...))`. A `not` over one check is turned round, a top-level `not` over an `any` is an `unless`, and a
  nested one has a single pair of brackets. The Runs card says "X must not be A, B or C." for `not_one_of`, "X must be
  A, B or C." for `one_of`, and gives each `unless` item its own "must not be" line, with the reason naming the item
  that stopped the rule.
* Everything that walks conditions was extended: reference checking (a device or variable named only in `unless` must
  exist, and a rule may not watch its own device from there), `device_refs` and "other rules that use these devices",
  `explain` and its paths (`unless[0]`), the run history's shape, the page's "Only if" lines, and the reference text an
  agent reads. The device policy is unchanged: it looks at what steps control, and a device that is only watched, in `if`
  or `unless`, is not checked (ADR-0009).

### Consequences

* Good, because the dishwasher rule is one line of `not_one_of`, reads as one sentence, and needs no special-case
  wording on the card.
* Good, because `unless` cannot disagree with `not` over `any`: it is that tree.
* Good, because every spec written before this change validates, evaluates and reads as it did (golden tests).
* Bad, because some rules can now be written two or three ways (`not_one_of`, `unless` with `one_of`, or `not` over
  `any` of `equals`), which is a choice an author has to make and a reviewer has to recognise as the same rule.
  The reference text steers agents: `not_one_of` / `not_equals` when excluding values of one thing, `unless` for separate
  exceptions, `not` only when neither fits. The old form stays valid and is worded as the new one.
* Bad, because `not_one_of` and `not_equals` pass for every value that was not listed, including empty text and states
  the author did not think of; when the good values are few and known, `one_of` is safer. The reference text says so.
* Bad, because items under `unless` sit two levels deeper in the trace tree (the `not` and its `any`), so the Runs card,
  which indents at most 8 levels, reaches that limit two groups sooner than under `if`. The validator's limit of 16 is
  the same for both and is not changed.
* Bad, because the wording of a rule that used `not` changes on the page (an existing rule's lead sentence and "Only if"
  line read differently, though they mean what they did).
* Neutral, because `when` is unchanged: a trigger on "becomes one of" needs a separate decision about what firing means
  when the value moves between two listed values.

### Confirmation

`tests/test_unless_engine.py` (the equivalence table and the three comparisons, including unreadable values),
`tests/test_unless_validation.py` (every refusal and its path), `tests/test_unless_walkers.py` (every walker),
`tests/test_unless_words.py` (the sentence, the card and the verdict) and `tests/test_unless_regression.py` (old specs
unchanged, against a golden file made before the change).

## Pros and Cons of the Options

### A. Only fix the page wording

* Good, because nothing changes for authors.
* Bad, because the agent still writes, and a person still approves, a double negative; the problem is in what is written,
  not only in how it is shown.

### B. A general `not_` prefix on every comparison

* Good, because it is regular.
* Bad, because most of it duplicates a key that exists (`not_above` is `at_most`, `not_at_least` is `below`) and the rest
  is meaningless (`not_becomes` and `not_changes` in `when`). Only the equality comparisons have no inverse, so only they
  get one.

### C. List forms in `when`

* Bad, because a trigger fires on a change, and "becomes one of" has to say what it does when the value moves from one
  listed value to another. That is its own decision, and nothing asked for it.

## More Information

Builds on the `if` grammar and the unknown rule in `docs/engine.md`, and does not change [ADR-0009](0009-device-policy-at-the-apply-boundary.md).

## For AI agents
- DO: use `not_one_of` / `not_equals` to exclude values of one thing, `unless` for separate exceptions, and `not` only when neither fits.
- DO: expect an unreadable value to leave the rule not acting, whichever of the new forms is used.
- DON'T: write `not` over `any` of `equals`, or a top-level `not` over `any`, for what these say.
- DON'T: use the new comparisons in `when`.
