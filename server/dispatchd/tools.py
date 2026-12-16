"""MCP-Werkzeuge: die Agenten-Schnittstelle. Dünn, die Logik liegt in service.py."""

from __future__ import annotations

import json
from typing import Any

import anyio
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field

from dispatchd.i18n import tr
from dispatchd.service import Refused, Service


class Step(BaseModel):
    text: str = Field(description="One step, one sentence")
    done_when: str = Field(default="", description="How to tell the step is finished")
    who: str = Field(default="", description="Suggested person (short code or first name), must be in members; empty if open")


class Phase(BaseModel):
    name: str = Field(description="Phase name, e.g. 'Grundlagen'")
    steps: list[Step]


class Mention(BaseModel):
    person: str = Field(description="Colleague: short code (e.g. AB), first name or full name")
    task: str = Field(description="What the colleague could do, one sentence")
    done_when: str = Field(default="", description="How to tell it is finished")
    where: str = Field(default="", description="Where the colleague finds what they need. Required as a folder path when the task involves files")


def register(mcp: MCPServer, service: Service, current_person) -> None:
    async def call(fn, *args: Any, **kwargs: Any):
        try:
            return await anyio.to_thread.run_sync(lambda: fn(*args, **kwargs))
        except Refused as e:
            raise ToolError(str(e)) from None

    @mcp.tool(description=(
        "Session heartbeat, normally called by a hook on every user prompt. Returns the greeting on the first "
        "call of a session and afterwards only new items for the user (proposals, answers, messages); empty "
        "text when there is nothing new. In a chat without hooks, call it once at the start of work for the team. "
        "choice: the answer to the start questions, 'privat' (nothing of this session is kept) or a project key."))
    async def pulse(ctx: Context, session_id: str, cwd: str = "", repo: str = "", hook: str = "",
                    choice: str = "") -> str:
        if choice:  # Antwort auf die Startfragen: Fehler gehen an Claude
            return await call(service.pulse, current_person(ctx), session_id, cwd, repo, choice)
        try:
            text = await call(service.pulse, current_person(ctx), session_id, cwd, repo)
        except ToolError:
            return ""  # ein Hook darf die Eingabe nie stören
        if hook and text:  # Aufruf aus einem Hook: Claude Code erwartet die Hook-Ausgabe als JSON
            return json.dumps({"hookSpecificOutput": {"hookEventName": hook, "additionalContext": text}},
                              ensure_ascii=False)
        return text

    @mcp.tool(description=(
        "Called by the Stop hook. Returns empty text, or a JSON object that asks for a report when the session "
        "has gone too long without one. Not meant to be called by the model."))
    async def stop_check(ctx: Context, session_id: str, cwd: str = "", stop_hook_active: str = "") -> str:
        try:
            return await call(service.stop_check, current_person(ctx), session_id, stop_hook_active)
        except ToolError:
            return ""

    @mcp.tool(description=(
        "Report work to the team workspace. session_id: the id named in the greeting or by the hook; leave "
        "empty if you have none. project is a key like 'CD/team-tools'; leave it empty when the greeting "
        "named the project of this session, and name it once when the greeting said it is open. done: finished items, "
        "as task reference (t-xxxxx or h-xxxxxxxx) or as one sentence. opened: new open points. decisions: what "
        "was decided and why. mentions: tasks a colleague could take over; each becomes a proposal the colleague "
        "must accept. stand: one sentence on the current state. goal: the project's new goal, only together with a decision "
        "that says what changed and why. new_project_title: creates a project of the user alone; ai_act then says "
        "who sees the results (intern, kunde, oeffentlich, offen). Nothing worth keeping: nothing=true. Never "
        "include trade secrets, credentials, or names of partners, customers or suppliers.")
        + (f" Also never include: {service.config.confidential}." if service.config.confidential else ""))
    async def report(ctx: Context, session_id: str = "", project: str = "", done: list[str] | None = None,
                     opened: list[str] | None = None, decisions: list[str] | None = None,
                     mentions: list[Mention] | None = None, stand: str = "", nothing: bool = False,
                     new_project_title: str = "", goal: str = "", ai_act: str = "") -> str:
        ment = [m.model_dump() for m in mentions or []]
        return await call(service.report, current_person(ctx), session_id, project, done, opened, decisions,
                          ment, stand, nothing, new_project_title, goal, ai_act)

    @mcp.tool(description=(
        "Change one open task in the project roadmap. Call action=take when you start working on a task "
        "(it then shows as running with the user's initials, and other sessions see it); it is refused when "
        "a colleague owns the task, then tell the user and do not start it. action=drop when the user stops "
        "and the task is free again. action=retext with text when the task is worded wrong. action=discard with "
        "reason when the task is no longer needed. ref is the task id (t-xxxxx or h-xxxxxxxx). project: empty "
        "when the greeting named the project of this session."))
    async def task(ctx: Context, ref: str, action: str, session_id: str = "", project: str = "", text: str = "",
                   reason: str = "") -> str:
        return await call(service.task, current_person(ctx), session_id, ref, action, project, text, reason)

    @mcp.tool(description=(
        "Submit a concept for a new team project (two or more people) as a draft. It is not written to the "
        "roadmap yet: the members review it, the responsible person (owner, default: the user) releases it. Use "
        "the skill projekt-konzept first: ask at most 5 questions, read related projects with status. title: short "
        "project name. members: the colleagues involved. goal: one to three sentences. scope: what is not part of "
        "it. phases: 1 to 8 phases with steps (text, done_when, who). project: only to plan an existing roadmap "
        "that has no tasks yet. draft_id: to revise an open draft after comments. ai_act: who sees the results "
        "(intern, kunde, oeffentlich, offen); it goes into the roadmap header."))
    async def plan(ctx: Context, title: str, members: list[str], goal: str, phases: list[Phase], scope: str = "",
                   owner: str = "", project: str = "", draft_id: str = "", ai_act: str = "") -> str:
        return await call(service.plan, current_person(ctx), title, members, goal,
                          [ph.model_dump() for ph in phases], scope, owner, project, draft_id, ai_act)

    @mcp.tool(description=(
        "Work with a concept draft (D1, D2, ...). action=read shows it with all reviews. action=ok: the user "
        "agrees; action=comment with text: the user wants a change. action=release: only the responsible person, "
        "and only after the user said yes explicitly; it writes the roadmap and sends each suggested step as a "
        "proposal. action=discard: author or responsible person drops it."))
    async def draft(ctx: Context, draft_id: str, action: str, text: str = "") -> str:
        return await call(service.draft, current_person(ctx), draft_id, action, text)

    @mcp.tool(description=(
        "Answer a proposal from a colleague after the user decided. accept=true turns it into a task of the "
        "user in the project roadmap; accept=false declines it, reason is optional."))
    async def respond(ctx: Context, proposal_id: str, accept: bool, reason: str = "") -> str:
        return await call(service.respond, current_person(ctx), proposal_id, accept, reason)

    @mcp.tool(description=(
        "Send a short message to a colleague. It arrives with their next prompt. If the message is about files "
        "(new, changed, needed), location is required: the folder path where they are stored, so the "
        "colleague's Claude can find them. To write or answer in a project chat (messages marked "
        "'" + tr("Projekt-Chat") + " <key>'), set project to that key and leave person empty: all members get it."))
    async def tell(ctx: Context, text: str, person: str = "", location: str = "", project: str = "") -> str:
        if project:
            return await call(service.say, current_person(ctx), project, text, location)
        return await call(service.tell, current_person(ctx), person, text, location)

    @mcp.tool(description=(
        "Read the team state. scope 'me': my open tasks and proposals. 'team': who works on what. "
        "'project:<key>': goal, state, open tasks with references, latest decisions. "
        "'leitstand': my own and team projects (key, slug, roadmap path) for the skill leitstand-einrichten; "
        "only when the Leitstand setup is switched on for me."))
    async def status(ctx: Context, scope: str = "me") -> dict[str, Any]:
        return await call(service.status, current_person(ctx), scope)

    @mcp.tool(description=(
        "Complete dashboard data for the Dispatchd page inside Claude: what waits for the user, stuck tasks, "
        "who works on what, timeline, projects. Meant for that page. In a conversation use status instead."))
    async def dashboard(ctx: Context) -> dict[str, Any]:
        return await call(service.state, current_person(ctx))

    @mcp.tool(description=(
        "Project page inside Claude: read one project (action 'read') or run one action the user clicked there "
        "(task, hand over, chat, proposal, draft). Meant for that page, not for a conversation: use status, task, "
        "report, tell, respond and draft instead."))
    async def board(ctx: Context, action: str, project: str = "", ref: str = "", text: str = "", to: str = "",
                    due: str = "", where: str = "") -> dict[str, Any]:
        return await call(service.board, current_person(ctx), action, project, ref, text, to, due, where)

    @mcp.tool(description=(
        "Send an error report to the admins when a Dispatchd step fails on this computer (setup, plugin, helper "
        "finder, especially on Windows). Call it when the user asks to send the diagnosis, or after a failed setup "
        "step with the user's consent. text: operating system, Claude app version, failed step, exact error "
        "messages, and the content of ~/.dispatchd/finder-diagnose.jsonl if it exists. Never include secrets, "
        "tokens or conversation content."))
    async def diagnose(ctx: Context, text: str) -> str:
        return await call(service.diagnose, current_person(ctx), text)

    @mcp.tool(description=(
        "Administration for the Dispatchd page inside Claude (admins only). Meant for that page, not for a "
        "conversation: never call it on your own. action 'overview': people, devices, last activity, connection "
        "state. 'add': new person (kz, name). 'invite': one-time sign-in link for kz. 'active': switch kz on or off. "
        "'diagnose': latest error reports from colleagues' computers."))
    async def admin(ctx: Context, action: str = "overview", kz: str = "", name: str = "", active: bool = True) -> dict[str, Any]:
        return await call(service.admin, current_person(ctx), action, kz, name, active)
