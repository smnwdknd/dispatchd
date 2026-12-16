---
name: team-report
description: How to report work to the team's {{BRAND_NAME}} workspace. Use when a unit of work is finished, a decision was made, a new open point appeared, the user mentions that a colleague could or should do something, or a hook asks for a report.
---

# Reporting to {{BRAND_NAME}}

The user never maintains lists. You report for them with the `report` tool of the `{{PLUGIN_NAME}}` server (or of the {{BRAND_NAME}} connector, whichever this session has).

## When to report
- A task or a clear step is finished.
- A decision was made.
- A new open point appeared.
- The user says a colleague could or should do something ("das könnte Anni machen").
- A Stop hook says a report is due.

Do not report after every message. Nothing worth keeping happened: call `report` with `nothing: true`.

## How to report
- `project`: leave it empty when the greeting named the project of this session. Otherwise a project key from the greeting (`<folder>/<slug>`); unsure which: ask the user once. The session remembers it after the first report.
- `done`: finished items. Use the task id (`t-xxxxx`) when the item exists, otherwise one short sentence.
- `opened`: new open points, one short sentence each.
- `decisions`: what was decided and why, one sentence each.
- `mentions`: one entry per colleague task with `person`, `task`, `done_when` and `where` (project, file or place). A mention becomes a proposal. The colleague must accept it. Tell the user in one line that the proposal was sent.
- Write plain sentences a colleague understands without this conversation.

## Working on a task
- Before you start an open task from the roadmap, call `task` with `action: take` and its id. Other sessions then see that it runs. Refused because a colleague owns it: tell the user and do not start it.
- The user stops a task without finishing it: `task` with `action: drop`.
- A task is worded wrong: `action: retext` with the new text. A task is no longer needed: `action: discard` with a reason.
- The goal of the project changes: `report` with `goal` and a `decisions` line that says what changed and why.

## Files for a colleague
Whenever you tell a colleague about files (new, changed, or needed for a task), always give the storage location as a folder path: in `where` of a mention, in `location` of `tell`. The colleague's Claude cannot find files without it. You do not know the location: ask the user. A message about files without a location is rejected.

## Never put into a report
Trade secrets{{CONFIDENTIAL}}, passwords or tokens, names of partners, customers or suppliers, private matters. Describe instead: "the customer of project X", "the paste supplier". A rejected report names the rule. Rewrite it without the content and send it again.

## Proposals and messages for the user
The greeting and later hook messages list proposals from colleagues. Show each to the user and ask whether to accept. Call `respond` only after the user answered. Never start the work of a proposal unasked.
