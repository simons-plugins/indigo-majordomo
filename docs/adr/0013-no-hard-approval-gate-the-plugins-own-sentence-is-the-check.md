---
parent: Decisions
nav_order: 13
title: "ADR-0013: No hard approval gate; the plugin's own sentence is the check"

status: "accepted"
date: 2026-12-12
decision-makers: Simon Clark
consulted: none
informed: none
---
# ADR-0013: No hard approval gate; the plugin's own sentence is the check

## Context and Problem Statement

ADR-0004 made each rule's Indigo device a soft gate: a rule an agent writes or changes waits, switched off, until its
device is switched on. It is soft because Indigo cannot tell a person's tap from an agent's call. ADR-0004, ADR-0009
and ADR-0010 each carry a forward reference to a later option to make it hard (ADR-0010: "the planned hard gate"): a
one-time code sent to the owner's phone, which the agent cannot read, required before a rule may run. The PRD
scheduled that for milestone M5, "once notify routes exist".

With the write actions, the page and a first season of real use behind us, should the hard gate be built?

## Decision Drivers

* What the gate would stop must be worth what it costs the owner on every rule change.
* A person approves a rule from plain words, never from the spec's JSON.
* The plugin must not promise a protection it does not give.
* Design for how the plugin is used: a person in a session with an agent, asking for a rule.

## Considered Options

* A. A hard gate at switch-on: a code, tied to the rule's exact text, before the rule may run.
* B. A hard gate before the write: a code before `apply` writes anything.
* C. No hard gate. The soft gate stays, and the write actions reply with the plugin's own sentence for the agent to
  show the person (this decision).
* D. No hard gate, plus a push to the owner every time a rule is changed or switched on.

## Decision Outcome

Chosen option: "C". The hard gate is not built, and the PRD stops promising it.

What protects the owner is not who pressed the switch. It is that the description they read comes from the plugin and
not from the agent. An agent's reply is its claim about what it wrote. The sentence the plugin generates from the spec
is built by fixed code. It names every trigger, condition and step in order, the run mode when it is not the default,
and how many settings a plugin action carries. It does not show those settings' values (so a device named only inside
them is not named), the text of a log or notify step, or anything an action group does; the page's spec block and
`explain` show more. Where the agent's claim and the sentence differ is where the mistakes are: the wrong device, the
wrong time, a missing condition. That sentence already leads the dashboard page. This decision also puts it in the
replies of `validate`, `apply` and `rollback`, under its own key, with a note that it is to be shown to the person
word for word, and only for a spec the plugin accepts. The agent then passes on the plugin's description and does not
compose one. When the plugin cannot put a rule into words, the note says so, so that the agent does not fill the gap.

Why not a hard gate:

* At switch-on (A) it stops one thing only: a rule running that an agent switched on itself. In real use the owner
  reads the rule and tells the agent to switch it on, which is the soft gate doing its job. The code would add a step
  to every rule change and prove only that a person typed it.
* An agent that means harm does not need a rule. It can control devices directly through the tools it already holds.
  What a rule adds is persistence, and the device policy (ADR-0009) already refuses the rules that matter most.
* Before the write (B) the owner would approve text they have not seen, on the agent's description of it.
* It would not hold against an agent with a shell on the server, which can read the plugin's files.

Why not a push on every change (D): in a session the owner has just read the same words, so the push is noise, and
noise teaches people to ignore it. The cases a push would cover are the ones with nobody in the session: an unattended
agent, an agent doing what it was not asked, another person's session. None is how the plugin is used today, and none
is invisible: the page lists a changed rule under "Needs you", and its history shows that an agent wrote it and the
reason given. Once notify routes exist, a setting to send such a notice is small. It is left until someone runs an
unattended agent.

Milestone M5 therefore becomes:

1. Notify routes (PRD section 7), for rules to use. They are no longer a prerequisite for a gate.
2. The device policy checked when a rule runs, the gap ADR-0009 recorded.
3. The plugin's sentence in the replies of `validate`, `apply` and `rollback`.

### Consequences

* Good, because nothing is added to the owner's path for a protection that would rarely act.
* Good, because the docs no longer promise a hard gate.
* Good, because an agent has the plugin's own words to show, before and after it writes.
* Bad, because the gate stays soft: an agent that can switch an Indigo device can switch a rule on unasked. The device
  policy, the page and the rule's history are what stand against that.
* Bad, because the sentence catches gross mistakes and can miss subtle ones. `explain` shows what the rule would do
  now, which covers a little more.
* Bad, because the replay depends on the agent showing the sentence. An agent that leaves it out is the unattended
  case above.
* Bad, because the sentence is returned only for a spec the plugin accepts. It describes the text sent, and `list` or
  `get` after the reload say what actually loaded. Under some settings (a rule that only logs or notifies, or the
  "changed automations: keep" setting) a rule is already running when the person reads the sentence.
* Neutral, because this can be revisited. A hard gate or a change notice can be added by a later ADR if the plugin
  comes to be used with unattended agents.

### Confirmation

* The replies of `validate`, `apply` and `rollback` carry the sentence for a spec the plugin accepts and none for one
  it refuses, and tests pin its exact text against the page's, including for a lead over the page's length limit.
* The PRD's milestone list and section 8 no longer describe a hard gate as planned.

## Pros and Cons of the Options

### A. A hard gate at switch-on

* Good, because a rule could not run on an agent's say-so alone.
* Bad, because of everything under "Why not a hard gate" above.
* Bad, because it adds a second approval state to explain beside on, off and waiting, and needs the dashboard to take
  a code, which ADR-0010 forbids without a further decision.

### B. A hard gate before the write

* Good, because nothing an agent writes would exist without the owner.
* Bad, because the owner approves unseen text.

### D. A push on every change

* Good, because it reaches an owner who is not in the session.
* Bad, because it repeats what the owner has just read in the common case.

## More Information

* ADR-0004 (the soft gate), ADR-0009 (the device policy) and ADR-0010 (the page's one control) stand unchanged. Each
  names the hard gate as a later option; this ADR decides that option: not built.

## For AI agents

* Do not build a code, a second approval state or an approval action without a new ADR.
* After `validate`, `apply` or `rollback`, show the person the reply's sentence exactly as given. Do not paraphrase
  it, and do not switch a rule on unless the person asks.
