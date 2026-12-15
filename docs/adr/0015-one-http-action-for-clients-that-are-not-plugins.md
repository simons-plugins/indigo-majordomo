---
parent: Decisions
nav_order: 15
title: "ADR-0015: One HTTP action gives clients that are not plugins the same ten operations"

status: "proposed"
date: 2026-12-15
decision-makers: Simon Clark
consulted: none
informed: none
---
# ADR-0015: One HTTP action gives clients that are not plugins the same ten operations

## Context and Problem Statement

The ten agent actions (`docs/agent-actions.md`) are hidden plugin actions. Only another plugin can call them, with
Indigo's cross-plugin call, so today an AI client reaches Majordomo only through a second plugin that offers a generic
"run a plugin action" tool over MCP. A client that is not a plugin and does not speak MCP cannot reach them at all. The
first such client is a phone app, dom.io, which wants to let its owner ask for a rule by voice, read the plugin's own
sentence on screen and switch the rule on there. Indigo's WebSocket and HTTP APIs run no plugin actions.

Indigo's web server does pass a request to a plugin: a GET or POST to `/message/<plugin id>/<action id>` calls that
action with the request in its props and returns what it replies. ADR-0006 and ADR-0010 each considered a plugin HTTP
handler for the dashboard and rejected it, for two reasons: a request could wait on the engine or the store, and it
would be a second writing surface kept to a policy only by review.

Should the plugin answer HTTP requests, and if so how, without either of those two things becoming true?

## Decision Drivers

* A client needs Majordomo and nothing else: no second plugin, no MCP client.
* One validate-and-apply boundary (`CONTRIBUTING.md`, Safety). A new way in must not be a new way round it.
* A rule behaves the same whichever client wrote it: the same checks, the same device policy, the same start settings.
* Indigo's limits for a request handler: reply within about 15 to 20 seconds, small text only, and on a POST the path
  after the action id is not delivered.
* No LLM in the plugin (ADR-0003). The client brings the model.
* A client must be able to tell "no rules" from "the plugin did not answer".

## Considered Options

* A. One new hidden action that answers HTTP and dispatches to the functions the ten actions already call (this decision).
* B. Make each of the ten actions answer HTTP as well as the cross-plugin call.
* C. No HTTP. Clients go through a plugin that offers an MCP tool for running plugin actions.
* D. A mailbox: the client writes a spec into an Indigo variable or a file, and the plugin picks it up.

## Decision Outcome

Chosen option: "A". The plugin adds one action, `api`, declared `uiPath="hidden"`, reached at
`/message/com.simons-plugins.indigo-majordomo/api`.

1. **The operation is a query argument.** `?op=list`, `?op=apply` and so on, one for each of the ten actions and no
   others. Nothing is read from the path after `api`, so a GET and a POST are addressed the same way.
2. **It adds no code path.** Each operation builds the props its action takes and calls the function that action calls.
   The reply is that function's dictionary, unchanged, with two keys added (rule 6). The device policy stays inside
   `apply` (ADR-0009); the HTTP action has no check of its own and cannot skip one.
3. **GET for the operations that send nothing but an id; POST for the rest.** GET: `spec_reference`, `list`, `get`,
   `traces`, `versions`, with their props as query arguments. POST: `validate`, `explain`, `apply`, `rollback`,
   `delete`, with their props as one JSON object in the body. A wrong verb for the operation is refused with 405, before
   anything else is read.
4. **The reply to Indigo is `status`, `headers` and `content`,** and `content` is one JSON string. The reply dictionary
   itself is never returned to Indigo from this action, so the rule about XML-safe keys does not come into it here; the
   existing reply check still runs, because the same dictionary is what the cross-plugin action returns.
5. **The HTTP status says whether the plugin answered; `ok` says what it answered.** 200 whenever an operation ran,
   whether `ok` is true or false. 400 when `op` is missing or unknown, or a POST body is not a JSON object. 405 for a
   wrong verb. Indigo itself answers 401 (not authorised), 501 (the plugin or the action is not there) and 503 (the
   plugin is disabled). A 400 or 405 body has the same `ok` and `error` keys as any other reply.
6. **Every reply carries `apiVersion` and `pluginVersion`.** `apiVersion` is an integer, 1 to begin with. Adding a key
   or an operation does not change it; removing or renaming one does. A client checks it before it offers anything.
7. **Indigo does the authentication.** The request authenticates to Indigo's web server as every `/message/` request
   does (an Indigo API key in the `Authorization` header). The plugin issues no token and keeps no secret.
8. **Start settings apply as they do today.** Whether a new or changed rule runs is decided by the plugin's settings for
   new and changed automations (ADR-0004) and nothing in the request can change that. As for any caller, `apply` cannot
   say what the switch will be; the client calls `get` afterwards.
9. **The dashboard does not use it.** ADR-0006 and ADR-0010 stand: the page reads its data file and has its one control.
10. **Threads.** A request runs the action's callback, on the thread and under the bounds `docs/agent-actions.md`
    already describes for the ten actions (a 256 KB spec at most, each lookup once, the write lock in `apply`, `delete`
    and `rollback`). It never calls the engine or the store.

What this asks of a client that shows a rule to a person: put `sentence` on screen exactly as the plugin gave it, and
when it is empty say that the plugin could not describe the rule, as the `note` already tells an agent to (ADR-0013). A
client with a screen of its own can do better than an agent in a chat, because its own code can display the sentence
without a model passing it on.

The two objections from ADR-0006 and ADR-0010 are met by rules 2 and 10: a request waits on nothing the ten actions do
not already wait on, and the surface is the existing one by construction, with a test that fails if they differ.

### Consequences

* Good, because any HTTP client can read, check, explain and write rules with only Majordomo installed.
* Good, because the plugin's problems, warnings, refusals and sentence reach the client unchanged.
* Good, because there is still one place a rule is checked and one place it is written.
* Bad, because there are now two ways to call each operation, and both must be documented and tested.
* Bad, because a holder of an Indigo API key can now write a rule without another plugin installed. With that key they
  can already command every device through Indigo's own API; what a rule adds is that it stays, and the device policy
  and the start settings apply to it as to any other.
* Bad, because the consequence in ADR-0003 that the user "needs an AI client connected over MCP" is no longer the only
  way. The decision there (no LLM in the plugin) is unchanged.
* Neutral, because it has not been measured whether a spec at the 256 KB limit passes through Indigo's Reflector in a
  POST. If it does not, the limit for this action is lowered and documented.

### Confirmation

* A test gives each of the ten operations to both surfaces with the same props and compares the replies, apart from the
  two added keys.
* A test hands the action a spec function that raises if called, and shows that a wrong verb, a missing or unknown `op`
  and a body that is not a JSON object are each refused first.
* A test shows that a refused `apply` over HTTP writes nothing, with a store that raises if written.
* A test shows `list` over HTTP while the plugin is still loading is `ok: false` with the loading message, not an empty
  list.
* On a live server: with no MCP plugin enabled, a rule with one condition and two steps is created by POST, appears as
  its start settings say, and is read back with `get`. This and the Reflector size check are stated in the pull request
  as done or not done.

## Pros and Cons of the Options

### A. One new action

* Good, because the ten actions and their callers are untouched.
* Good, because the HTTP rules (verbs, status, JSON text) live in one small place.
* Bad, because `op` is a second name for something that already has an action id.

### B. Each action answers both ways

* Good, because there is nothing new in `Actions.xml`.
* Bad, because every action would have to tell a web request from a plugin call by the shape of its props, and return a
  different type to each. A mistake there breaks the surface that works today.

### C. No HTTP

* Good, because nothing is added.
* Bad, because a phone app would need an MCP client and its owner a second plugin, for one kind of call.

### D. A mailbox

* Good, because a client that can write a variable needs nothing new.
* Bad, because there is no reply: no problems, no refusal, no sentence. The client could not say what happened.

## More Information

* Indigo's rules for a plugin answering HTTP: the 2026.1 documentation page
  `plugin-dev/reference/plugin-py/http-requests.md`, at https://docs.indigodomo.com/2026.1/. That a POST loses the path
  after the action id is not in that page; it was measured on Indigo 2025.2 with another plugin and is the reason for
  rule 1.
* ADR-0003 (no LLM in the plugin), ADR-0004 (start settings), ADR-0006 and ADR-0010 (the dashboard, and the two
  objections answered here), ADR-0009 (the device policy), ADR-0013 (the plugin's sentence).
* `docs/agent-actions.md` gains a section for the HTTP action when it is built. Nothing is built by this ADR.

## For AI agents
- DO: add an operation to the HTTP action only when the same action exists for plugins, and dispatch to the same function.
- DO: return `content` as a JSON string, with `apiVersion` and `pluginVersion` in it.
- DO: refuse a wrong verb, an unknown `op` or a bad body before reading anything else.
- DON'T: read an id from the URL path, or add a check, a default or a start mode that only the HTTP action has.
- DON'T: call the engine or the store from the action, or use it from the dashboard page.
- DON'T: answer an empty list or an empty success when the plugin could not answer.
