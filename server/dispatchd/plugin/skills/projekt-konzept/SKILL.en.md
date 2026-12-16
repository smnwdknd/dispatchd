---
name: projekt-konzept
description: Write a draft for a new team project in {{BRAND_NAME}} before anything goes into a roadmap. Use when the user starts a new project with colleagues ("new project with Anni", "we want to tackle X"), when a fresh roadmap has no real tasks yet, or when a colleague's draft (D1, D2, ...) needs a review.
---

# Draft for a new team project

A team project starts with a draft, not with a copied template. The responsible person releases it; only then does {{BRAND_NAME}} write the roadmap and send each suggested step to the person it is meant for.

## Before you draft
1. Check with `status` (scope team) whether a similar project exists. Exists: show it to the user and ask whether the work belongs there. Never create a duplicate.
2. Ask the user at most 5 short questions, one at a time, only what you cannot infer: goal, what is out of scope, who takes part, who is responsible, what must be done first.
3. Read related projects the user names, so the plan builds on what is known.

## The draft
Call `plan` with:
- `title`: short project name.
- `members`: everyone involved (at least one colleague besides the user). One person only: this is not a team project; use `report` with `new_project_title` instead.
- `owner`: the responsible person who releases the plan. Default is the user.
- `goal`: one to three sentences, measurable where possible.
- `scope`: what is deliberately not part of it.
- `phases`: 1 to 8 phases in order. Each step is one sentence, `done_when` says how to tell it is finished, `who` suggests a person or stays empty.
- `project`: only when a fresh roadmap for it already exists without real tasks.
- `ai_act`: who sees the results, if the user already answered it. Pass exactly one of these values: `intern` (internal only), `kunde` (customer or partner), `oeffentlich` (public), `offen` (not decided yet). It goes into the roadmap header.

Tell the user in one line that the draft went to the team and who releases it.

## Review
- The greeting and later hook messages announce drafts of colleagues. Read them with `draft` action `read` and show the user the goal, the phases and the steps.
- The user agrees: `draft` action `ok`. The user wants a change: action `comment` with one clear sentence.
- Comments came in and you are the author: revise with `plan` and `draft_id`. Earlier "ok" answers then no longer count.
- Release (action `release`) only when the user is the responsible person and said yes explicitly. Never release on your own.

## Never put into a draft
Trade secrets{{CONFIDENTIAL}}, passwords or tokens, names of partners, customers or suppliers. Describe instead: "the customer of project X".
