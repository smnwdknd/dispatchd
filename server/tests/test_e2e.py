"""Gate G3/G4: Ende-zu-Ende über den echten /mcp-Endpunkt, zwei Personen, echtes Git (bare origin)."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import subprocess
import zipfile
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from test_auth import BASE, _browser, _code, _join, _pkce, _register, _token

from dispatchd import roadmap
from dispatchd.app import build_app
from dispatchd.config import Config
from dispatchd.store import iso, utcnow

ROADMAP = """---
projekt: Alpha
mitglieder: [CD, AB]
status: aktiv
angelegt: 2026-11-01
---

# Alpha

## Ziel
Testprojekt.

## Stand
Altes.

## Offen
- [ ] alte Aufgabe ohne Kennung

## Entscheidungen
- 2026-11-01: Start.
"""


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def origin_file(origin) -> str:
    return git("show", "main:projekte/CD/alpha/roadmap.md", cwd=origin)


@pytest.fixture
async def env(tmp_path):
    origin, seed = tmp_path / "origin.git", tmp_path / "seed"
    git("init", "-q", "--bare", "-b", "main", str(origin), cwd=tmp_path)
    git("init", "-q", "-b", "main", str(seed), cwd=tmp_path)
    f = seed / "projekte" / "CD" / "alpha" / "roadmap.md"
    f.parent.mkdir(parents=True)
    f.write_text(ROADMAP, encoding="utf-8")
    for a in (["config", "user.name", "Mensch"], ["config", "user.email", "m@example.org"], ["add", "-A"],
              ["commit", "-q", "-m", "seed"], ["push", "-q", str(origin), "main"]):
        git(*a, cwd=seed)
    config = Config.from_env({"DISPATCHD_BASE_URL": BASE, "DISPATCHD_DATA": str(tmp_path / "data"),
                              "DISPATCHD_DEV": "1", "DISPATCHD_REPO_REMOTE": str(origin)})
    app = build_app(config)
    started, stop = asyncio.Event(), asyncio.Event()

    async def lifespan():
        async with app.router.lifespan_context(app):
            started.set()
            await stop.wait()

    task = asyncio.create_task(lifespan())
    await started.wait()
    try:
        async with _browser(app) as http, _browser(app) as http2:
            e = SimpleNamespace(app=app, store=app.state.store, service=app.state.service, config=config,
                                http=http, http2=http2, origin=origin)
            e.sw = await _tokens(e, http, "CD", "Clara Dahl")
            e.oc = await _tokens(e, http2, "AB", "Anni Test")
            yield e
    finally:
        stop.set()
        await task


async def _tokens(env, http, kz, name) -> str:
    await _join(env, http=http, kz=kz, name=name)
    client = await _register(http)
    verifier, challenge = _pkce()
    code = await _code(SimpleNamespace(http=http), client, challenge)
    r = await _token(http, client, code, verifier)
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


async def call(env, token, tool, args, expect_error=False):
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=env.app), base_url=BASE, headers=headers) as h:
        async with Client(streamable_http_client(f"{BASE}/mcp", http_client=h)) as mcp:
            result = await mcp.call_tool(tool, args, raise_on_error=False) if _has_raise(mcp) else await _call(mcp, tool, args)
    text = "".join(getattr(c, "text", "") for c in result.content)
    assert bool(result.is_error) == expect_error, text
    return result.structured_content if tool == "status" and not expect_error else text


def _has_raise(mcp) -> bool:
    import inspect
    return "raise_on_error" in inspect.signature(mcp.call_tool).parameters


async def _call(mcp, tool, args):
    try:
        return await mcp.call_tool(tool, args)
    except Exception as e:  # Client wirft bei Werkzeug-Fehlern: in ein Ergebnis übersetzen
        return SimpleNamespace(content=[SimpleNamespace(text=str(e))], is_error=True, structured_content=None)


async def test_loop_report_proposal_accept_done(env, monkeypatch):
    # 1. Begrüßung nur beim ersten Mal
    hello = await call(env, env.sw, "pulse", {"session_id": "s1", "cwd": "/work/alpha"})
    assert "Clara Dahl" in hello and "CD/alpha" in hello and "AB Anni Test" in hello
    assert "gehört zum Projekt CD/alpha" in hello and "(frei)" in hello  # am Ordnernamen erkannt
    assert await call(env, env.sw, "pulse", {"session_id": "s1", "cwd": "/work/alpha"}) == ""
    # aus dem Hook: JSON-Hülle für Claude Code, leer bleibt leer
    wrapped = json.loads(await call(env, env.sw, "pulse", {"session_id": "s1b", "hook": "UserPromptSubmit"}))
    assert wrapped["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
    assert "CD/alpha" in wrapped["hookSpecificOutput"]["additionalContext"]
    assert await call(env, env.sw, "pulse", {"session_id": "s1b", "hook": "UserPromptSubmit"}) == ""

    # 2. Stop-Prüfung: erst nach Ablauf der Frist, nie in der Schleife
    assert await call(env, env.sw, "stop_check", {"session_id": "s1"}) == ""
    env.store.db.execute("UPDATE sessions SET first_seen = ? WHERE session_id = 's1'",
                         (iso(utcnow() - timedelta(minutes=30)),))
    block = json.loads(await call(env, env.sw, "stop_check", {"session_id": "s1", "stop_hook_active": "false"}))
    ctx = block["hookSpecificOutput"]
    assert ctx["hookEventName"] == "Stop" and "report" in ctx["additionalContext"] and "s1" in ctx["additionalContext"]
    assert await call(env, env.sw, "stop_check", {"session_id": "s1", "stop_hook_active": "true"}) == ""
    assert await call(env, env.oc, "stop_check", {"session_id": "s1"}) == ""  # fremde Sitzung

    # 3. Bericht: alte Aufgabe abhaken, neuer Punkt, Entscheidung, Erwähnung
    ref = roadmap.parse(ROADMAP)["tasks"][0]["ref"]
    out = await call(env, env.sw, "report", {
        "session_id": "s1", "project": "CD/alpha", "done": [ref], "opened": ["Neuer Punkt"],
        "decisions": ["Wir nehmen Weg A, weil er weniger kostet"],
        "mentions": [{"person": "Anni", "task": "Testprotokoll prüfen", "done_when": "Protokoll abgelegt",
                      "where": "CD/alpha"}],
    })
    assert "Vorschlag P1 an Anni Test" in out and "3 von 3" in out
    text = origin_file(env.origin)
    assert "- [x] alte Aufgabe ohne Kennung ^t-" in text and "- [ ] Neuer Punkt (von CD, per Claude, " in text
    assert ": Wir nehmen Weg A, weil er weniger kostet" in text
    assert "Testprotokoll" not in text  # ein Vorschlag ist noch keine Aufgabe
    assert git("log", "-1", "--format=%s", "main", cwd=env.origin).startswith("dispatchd: CD")
    assert await call(env, env.sw, "stop_check", {"session_id": "s1"}) == ""  # Bericht setzt die Uhr zurück

    # 3b. Claude schreibt direkt (Stop-Hook pusht nach origin): das zählt wie ein Bericht, keine Erinnerung
    env.store.db.execute("UPDATE sessions SET last_report = ? WHERE session_id = 's1'",
                         (iso(utcnow() - timedelta(minutes=30)),))
    assert "report" in await call(env, env.sw, "stop_check", {"session_id": "s1"})
    work = env.origin.parent / "direkt"
    git("clone", "-q", str(env.origin), str(work), cwd=env.origin.parent)
    (work / "team.md").write_text("| Name | Kürzel | E-Mail | GitHub | Rolle |\n|---|---|---|---|---|\n"
                                  "| Clara | CD | x | sw-konto | a |\n", encoding="utf-8")
    f = work / "projekte" / "CD" / "alpha" / "roadmap.md"
    f.write_text(f.read_text(encoding="utf-8").replace("## Stand\n", "## Stand\n2026-11-16: direkt geschrieben\n"),
                 encoding="utf-8")
    git("add", "-A", cwd=work)
    git("-c", "user.name=sw-konto", "-c", "user.email=1+sw-konto@users.noreply.github.com", "commit", "-q",
        "-m", "sw-konto: Stand CD", cwd=work)
    git("push", "-q", "origin", "main", cwd=work)
    monkeypatch.setattr("dispatchd.service.LOOKUP_MIN", 0)  # im Test vergehen zwischen zwei Prüfungen keine 10 Sekunden
    assert await call(env, env.sw, "stop_check", {"session_id": "s1"}) == ""
    assert env.store.session("s1")["last_report"] > iso(utcnow() - timedelta(minutes=1))

    # 3c. report ohne project: das Projekt der Sitzung gilt; unbekannter Ort verlangt das Projekt einmal
    out = await call(env, env.sw, "report", {"session_id": "s1", "stand": "Stand ohne Projektangabe"})
    assert "Eingetragen in CD/alpha (Projekt dieser Sitzung)" in out
    assert "Stand ohne Projektangabe" in origin_file(env.origin)
    hello9 = await call(env, env.sw, "pulse", {"session_id": "s9", "cwd": "/irgendwo/anders"})
    assert "ist offen" in hello9
    refused = await call(env, env.sw, "report", {"session_id": "s9", "opened": ["x"]}, expect_error=True)
    assert "CD/alpha" in refused                                   # nennt die Projekte zur Auswahl
    await call(env, env.sw, "report", {"session_id": "s9", "project": "CD/alpha", "nothing": True})
    assert env.store.session("s9")["project"] is None             # „nothing“ prüft kein Projekt, merkt also keins
    await call(env, env.sw, "report", {"session_id": "s9", "project": "CD/alpha", "stand": "Stand aus s9"})
    assert env.store.session("s9")["project"] == "CD/alpha"       # ausdrücklich genannt: gemerkt

    # 4. Anni bekommt den Vorschlag einmal und nimmt an
    news = await call(env, env.oc, "pulse", {"session_id": "s2", "cwd": "/work"})
    assert "Vorschlag P1 von Clara Dahl" in news and "Testprotokoll prüfen" in news
    assert "Vorschlag P1" not in await call(env, env.oc, "pulse", {"session_id": "s2"})
    await call(env, env.sw, "respond", {"proposal_id": "P1", "accept": True}, expect_error=True)  # nicht seiner
    ok = await call(env, env.oc, "respond", {"proposal_id": "P1", "accept": True})
    assert "angenommen" in ok and "t-" in ok
    await call(env, env.oc, "respond", {"proposal_id": "P1", "accept": False}, expect_error=True)  # nur einmal
    text = origin_file(env.origin)
    line = next(z for z in text.splitlines() if "Testprotokoll prüfen" in z)
    assert line.startswith("- [ ] Testprotokoll prüfen Fertig, wenn: Protokoll abgelegt (@AB, von CD, ")
    tid = line.rsplit("^", 1)[1]

    # 5. Clara erfährt die Annahme, Anni erledigt, Clara erfährt den Abschluss
    assert "Anni Test hat Vorschlag P1 angenommen" in await call(env, env.sw, "pulse", {"session_id": "s1"})
    me = await call(env, env.oc, "status", {"scope": "me"})
    assert [t["ref"] for t in me["tasks"]] == [tid]
    done = await call(env, env.oc, "report", {"session_id": "s2", "project": "CD/alpha", "done": [tid]})
    assert "1 von 1" in done
    assert f"- [x] Testprotokoll prüfen" in origin_file(env.origin)
    assert "Erledigt: „Testprotokoll prüfen" in await call(env, env.sw, "pulse", {"session_id": "s1"})

    # 6. Lesen
    proj = await call(env, env.sw, "status", {"scope": "project:CD/alpha"})
    assert proj["title"] == "Alpha" and [t["text"] for t in proj["open"]] == ["Neuer Punkt"]
    team = await call(env, env.sw, "status", {"scope": "team"})
    assert {p["kz"] for p in team["people"]} == {"CD", "AB"}
    # Anwesenheit ist privat: Clara sieht seine eigene, nicht die von Anni
    seen = {p["kz"]: p["working_now"] for p in team["people"]}
    assert seen["CD"] is True and seen["AB"] is None


async def test_guard_rejects_and_never_echoes(env):
    before = len(env.store.events())
    out = await call(env, env.sw, "report", {"session_id": "s1", "project": "CD/alpha",
                                             "opened": ["Zugang: passwort: hunter2geheim"]}, expect_error=True)
    assert "hunter2geheim" not in out and "Zugangsschlüssel" in out, out
    assert len(env.store.events()) == before  # nichts im Journal
    assert "hunter2geheim" not in origin_file(env.origin)
    assert any(r["action"] == "report.guard" and r["result"] == "rejected:secret" for r in env.store.audit_rows())


async def test_blocklist_and_unknowns(env):
    (env.config.data / "blocklist.txt").write_text("Musterfirma GmbH\n", encoding="utf-8")
    out = await call(env, env.sw, "report", {"session_id": "s1", "project": "CD/alpha",
                                             "decisions": ["Wir liefern an die musterfirma gmbh"]}, expect_error=True)
    assert "musterfirma" not in out.lower()
    out = await call(env, env.sw, "report", {"session_id": "s1", "project": "CD/gibtsnicht", "opened": ["x"]},
                     expect_error=True)
    assert "CD/alpha" in out
    out = await call(env, env.sw, "report", {"session_id": "s1", "project": "CD/alpha",
                                             "mentions": [{"person": "Niemand", "task": "x"}]}, expect_error=True)
    assert "AB Anni Test" in out
    assert "Testprotokoll" not in origin_file(env.origin)


async def test_nothing_and_empty(env):
    await call(env, env.sw, "pulse", {"session_id": "s9"})
    assert "nichts" in await call(env, env.sw, "report", {"session_id": "s9", "nothing": True})
    assert env.store.session("s9")["last_report"] is not None
    await call(env, env.sw, "report", {"session_id": "s9", "project": "CD/alpha"}, expect_error=True)


async def test_new_project_and_self_mention(env):
    out = await call(env, env.oc, "report", {
        "session_id": "s3", "project": "", "new_project_title": "Prüfstand Größe 2",
        "opened": ["Angebot einholen"], "mentions": [{"person": "AB", "task": "Skizze zeichnen"}]})
    assert "AB/pruefstand-groesse-2" in out
    text = git("show", "main:projekte/AB/pruefstand-groesse-2/roadmap.md", cwd=env.origin)
    assert "- [ ] Angebot einholen (von AB, per Claude, " in text and "- [ ] Skizze zeichnen (@AB, von AB, per Claude, " in text


async def test_scope_keeps_private_sessions_out(env):
    env.store.db.execute("UPDATE persons SET scope = 'acme-workspace' WHERE kz = 'CD'")
    assert await call(env, env.sw, "pulse", {"session_id": "p1", "cwd": "/Users/x/privat/tagebuch"}) == ""
    assert env.store.session("p1") is None
    assert "Clara" in await call(env, env.sw, "pulse", {"session_id": "p2", "cwd": "/Users/x/acme-workspace/a"})


async def test_git_outage_is_retried(env):
    service, real = env.service, env.service.repo.apply_event
    service.repo.apply_event = lambda *a, **k: {"ok": False, "error": "push_failed"}
    out = await call(env, env.sw, "report", {"session_id": "s1", "project": "CD/alpha", "opened": ["Später"]})
    assert "folgt automatisch" in out and "Später" not in origin_file(env.origin)
    assert [e["status"] for e in env.store.events("pending")] == ["pending"]
    service.repo.apply_event = real
    assert service.retry_pending() == 1
    assert "- [ ] Später (von CD, per Claude, " in origin_file(env.origin) and env.store.events("pending") == []


async def test_tell(env):
    assert "Anni Test" in await call(env, env.sw, "tell", {"person": "ab", "text": "Der Drucker ist frei."})
    assert "Nachricht von Clara Dahl: Der Drucker ist frei." in await call(env, env.oc, "pulse", {"session_id": "s4"})
    await call(env, env.sw, "tell", {"person": "AB", "text": "token=abcdef123456"}, expect_error=True)


async def test_plugin_is_served_with_matching_checksum(env):
    cat = (await env.http.get("/plugin/marketplace.json")).json()
    src = cat["plugins"][0]["source"]
    assert cat["name"] == "dispatchd" and src["source"] == "archive" and src["url"].startswith(BASE + "/plugin/")
    data = (await env.http.get(src["url"].removeprefix(BASE))).content
    assert hashlib.sha256(data).hexdigest() == src["sha256"]
    z = zipfile.ZipFile(io.BytesIO(data))
    assert json.loads(z.read(".claude-plugin/plugin.json"))["name"] == "dispatchd"
    assert json.loads(z.read(".mcp.json"))["mcpServers"]["dispatchd"] == {"type": "http", "url": f"{BASE}/agent"}
    hooks = json.loads(z.read("hooks/hooks.json"))["hooks"]
    assert hooks["Stop"][0]["hooks"][0] == {
        "type": "mcp_tool", "server": "plugin:dispatchd:dispatchd", "tool": "stop_check",
        "input": {"session_id": "${session_id}", "cwd": "${cwd}", "stop_hook_active": "${stop_hook_active}"},
        "timeout": 10}
    assert hooks["UserPromptSubmit"][0]["hooks"][0]["input"]["hook"] == "UserPromptSubmit"
    assert "{{" not in z.read("skills/team-report/SKILL.md").decode()


async def test_report_without_session_id_uses_recent_or_daily_session(env):
    hello = await call(env, env.sw, "pulse", {"session_id": "abc-123", "cwd": "/w"})
    assert "session_id dieser Sitzung für report ist abc-123" in hello
    await call(env, env.sw, "report", {"project": "CD/alpha", "opened": ["Ohne Kennung gemeldet"]})
    assert env.store.session("abc-123")["last_report"] is not None  # zuletzt aktive eigene Sitzung
    await call(env, env.oc, "report", {"project": "CD/alpha", "nothing": True})  # Chat ohne Hook, ohne pulse
    assert [r["session_id"] for r in env.store.db.execute("SELECT session_id FROM sessions WHERE person_id = 2")][0].startswith("auto-AB-")


@pytest.mark.parametrize("alias", ["agent", "team"])
async def test_alias_address_is_the_same_endpoint_with_its_own_metadata(env, alias):
    prm = (await env.http.get(f"/.well-known/oauth-protected-resource/{alias}")).json()
    assert prm["resource"] == f"{BASE}/{alias}" and prm["authorization_servers"] == [BASE]
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    head = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    r = await env.http.post(f"/{alias}", json=body, headers=head)
    assert r.status_code == 401 and f"oauth-protected-resource/{alias}" in r.headers["www-authenticate"]
    r = await env.http.post("/mcp", json=body, headers=head)
    assert "oauth-protected-resource/mcp" in r.headers["www-authenticate"]
    # ein Client, der sich für /agent anmeldet (resource = .../agent), bekommt ein gültiges Token
    from urllib.parse import parse_qs, urlsplit
    from test_auth import REDIRECT, _csrf
    client = await _register(env.http)
    verifier, challenge = _pkce()
    r = await env.http.get("/authorize", params={
        "response_type": "code", "client_id": client["client_id"], "redirect_uri": REDIRECT,
        "code_challenge": challenge, "code_challenge_method": "S256", "state": "st-1", "resource": f"{BASE}/{alias}"})
    assert r.status_code == 302, r.text
    tx = parse_qs(urlsplit(r.headers["location"]).query)["tx"][0]
    page = await env.http.get("/consent", params={"tx": tx})
    r = await env.http.post("/consent", data={"tx": tx, "csrf": _csrf(page.text), "action": "allow"})
    code = parse_qs(urlsplit(r.headers["location"]).query)["code"][0]
    r = await env.http.post("/token", data={"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
                                            "client_id": client["client_id"], "code_verifier": verifier,
                                            "resource": f"{BASE}/{alias}"})
    assert r.status_code == 200, r.text
    tok = r.json()
    head["Authorization"] = "Bearer " + tok["access_token"]
    r = await env.http.post(f"/{alias}", json=body, headers=head)
    assert r.status_code == 200 and "stop_check" in r.text
    r = await env.http.post("/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                                            "client_id": client["client_id"], "resource": f"{BASE}/{alias}"})
    assert r.status_code == 200, r.text


async def test_dashboard_tool_gives_the_same_state_as_the_web(env):
    await call(env, env.oc, "report", {"session_id": "d1", "project": "CD/alpha",
                                       "mentions": [{"person": "CD", "task": "Angebot freigeben"}]})
    headers = {"Authorization": f"Bearer {env.sw}"}
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=env.app), base_url=BASE, headers=headers) as h:
        async with Client(streamable_http_client(f"{BASE}/mcp", http_client=h)) as mcp:
            via_tool = (await mcp.call_tool("dashboard", {})).structured_content
    via_web = (await env.http.get("/api/state")).json()
    via_web.pop("csrf")
    assert via_tool == via_web
    assert [p["task"] for p in via_tool["for_me"]["proposals"]] == ["Angebot freigeben"]


async def test_files_for_a_colleague_need_a_location(env):
    out = await call(env, env.sw, "tell", {"person": "AB", "text": "Es gibt neue Dateien für das Gehäuse."},
                     expect_error=True)
    assert "Ablageort" in out
    ok = await call(env, env.sw, "tell", {"person": "AB", "text": "Es gibt neue Dateien für das Gehäuse.",
                                          "location": "Projekte/CD/alpha/Zeichnungen"})
    assert "Anni Test" in ok
    assert "Ablageort: Projekte/CD/alpha/Zeichnungen" in await call(env, env.oc, "pulse", {"session_id": "f1"})
    # ein Pfad im Text selbst genügt, und Nachrichten ohne Dateibezug bleiben frei
    await call(env, env.sw, "tell", {"person": "AB", "text": "Die Zeichnung liegt unter Projekte/CD/alpha/v2."})
    await call(env, env.sw, "tell", {"person": "AB", "text": "Der Startbildschirm ist fertig."})
    # dasselbe für Vorschläge
    out = await call(env, env.sw, "report", {"session_id": "f2", "project": "CD/alpha", "mentions": [
        {"person": "AB", "task": "Die neue gehaeuse.step prüfen"}]}, expect_error=True)
    assert "Ablageort" in out
    out = await call(env, env.sw, "report", {"session_id": "f2", "project": "CD/alpha", "mentions": [
        {"person": "AB", "task": "Die neue gehaeuse.step prüfen", "where": "Projekte/CD/alpha/CAD"}]})
    assert "Vorschlag" in out
    assert "Ort: Projekte/CD/alpha/CAD" in await call(env, env.oc, "pulse", {"session_id": "f1"})


async def test_task_take_drop_retext_discard_goal(env):
    await call(env, env.sw, "pulse", {"session_id": "s1", "cwd": "/work/alpha"})      # Projekt CD/alpha erkannt
    await call(env, env.oc, "pulse", {"session_id": "s2", "cwd": "/work"})
    ref = roadmap.parse(ROADMAP)["tasks"][0]["ref"]
    ok = await call(env, env.sw, "task", {"session_id": "s1", "ref": ref, "action": "take"})
    assert "läuft jetzt bei Clara Dahl" in ok
    line = next(z for z in origin_file(env.origin).splitlines() if "alte Aufgabe" in z)
    assert "(@CD, läuft" in line
    tid = line.rsplit("^", 1)[1]                                   # erste Änderung vergibt die feste Kennung
    no = await call(env, env.oc, "task", {"session_id": "s2", "project": "CD/alpha", "ref": tid, "action": "take"},
                    expect_error=True)
    assert "gehört Clara Dahl und läuft gerade" in no           # niemand fängt doppelt an
    await call(env, env.oc, "task", {"session_id": "s2", "project": "CD/alpha", "ref": tid, "action": "drop"},
               expect_error=True)
    assert "wieder frei" in await call(env, env.sw, "task", {"session_id": "s1", "ref": tid, "action": "drop"})
    assert "Anni Test" in await call(env, env.oc, "task", {"session_id": "s2", "project": "CD/alpha", "ref": tid,
                                                          "action": "take"})
    await call(env, env.oc, "task", {"session_id": "s2", "ref": tid, "action": "retext", "text": "Aufgabe neu gefasst"})
    text = origin_file(env.origin)
    assert f"- [ ] Aufgabe neu gefasst (@AB, läuft" in text and "alte Aufgabe" not in text
    await call(env, env.oc, "task", {"session_id": "s2", "ref": tid, "action": "discard"}, expect_error=True)  # ohne Grund
    await call(env, env.oc, "task", {"session_id": "s2", "ref": tid, "action": "discard", "reason": "doppelt"})
    text = origin_file(env.origin)
    assert "- [ ] Aufgabe neu gefasst" not in text and "Verworfen: „Aufgabe neu gefasst“. Grund: doppelt" in text
    await call(env, env.sw, "report", {"session_id": "s1", "goal": "Neues Ziel."}, expect_error=True)  # ohne Grund
    await call(env, env.sw, "report", {"session_id": "s1", "goal": "Neues Ziel.",
                                       "decisions": ["Ziel enger gefasst, weil der Kunde nur Teil A braucht"]})
    d = roadmap.parse(origin_file(env.origin))
    assert d["goal"] == "Neues Ziel." and "Testprojekt." not in origin_file(env.origin)


async def test_concept_draft_review_release(env):
    ph = [{"name": "Aufbau", "steps": [{"text": "Gehäuse bauen", "done_when": "steht", "who": "CD"},
                                       {"text": "Sensor prüfen", "who": "Anni"}]},
          {"name": "Test", "steps": [{"text": "Messen"}]}]
    base = {"title": "Testumgebung", "goal": "Eine Testumgebung, die in fünf Minuten steht.", "phases": ph}
    no = await call(env, env.sw, "plan", {**base, "members": []}, expect_error=True)
    assert "Teamprojekte" in no                                      # allein: kein Konzept
    no = await call(env, env.sw, "plan", {**base, "title": "Alpha", "members": ["AB"]}, expect_error=True)
    assert "CD/alpha" in no                                          # Dublette, auch über Ordner hinweg
    await call(env, env.sw, "plan", {**base, "members": ["Anni"], "ai_act": "extern"}, expect_error=True)
    out = await call(env, env.sw, "plan", {**base, "members": ["Anni"], "scope": "Keine Serienfertigung.",
                                           "ai_act": "kunde"})
    assert "Entwurf D1 für AB-CD/testumgebung" in out
    assert "testumgebung" not in git("ls-tree", "-r", "--name-only", "main", cwd=env.origin)  # noch nicht in der Roadmap

    hello = await call(env, env.oc, "pulse", {"session_id": "c1", "cwd": "/work"})
    assert "Konzept D1" in hello and "projekt-konzept" in hello
    assert "Gehäuse bauen" in await call(env, env.oc, "draft", {"draft_id": "D1", "action": "read"})
    await call(env, env.oc, "draft", {"draft_id": "D1", "action": "comment", "text": "Bitte Kalibrierung ergänzen"})
    no = await call(env, env.oc, "draft", {"draft_id": "D1", "action": "release"}, expect_error=True)
    assert "verantwortliche Person" in no                            # nur Clara gibt frei
    ph[1]["steps"].append({"text": "Kalibrieren", "done_when": "Abweichung unter 1 %"})
    await call(env, env.sw, "plan", {**base, "members": ["Anni"], "scope": "Keine Serienfertigung.",
                                     "draft_id": "D1"})                # überarbeitet: Version 2, ersetzt den Inhalt
    st = env.service.draft_view(env.store.draft(1))
    assert st["version"] == 2 and st["missing"] == ["AB"]            # der Kommentar zählt nicht als „passt“
    await call(env, env.oc, "draft", {"draft_id": "D1", "action": "ok"})

    out = await call(env, env.sw, "draft", {"draft_id": "D1", "action": "release"})
    assert "4 Schritten in 2 Phasen" in out and "1 Vorschlag an" in out
    no = await call(env, env.sw, "draft", {"draft_id": "D1", "action": "release"}, expect_error=True)
    assert "schon freigegeben" in no
    assert len(git("log", "--oneline", "--grep=plan testumgebung", "main", cwd=env.origin).splitlines()) == 1
    text = git("show", "main:projekte/AB-CD/testumgebung/roadmap.md", cwd=env.origin)
    d = roadmap.parse(text)
    assert d["goal"] == base["goal"] and "verantwortlich: CD" in text and "## Abgrenzung" in text
    assert "ai-act: kunde" in text                                   # aus dem Intake, bleibt bei Überarbeitung
    assert [x["name"] for x in env.service._phases(d["tasks"])] == ["Aufbau", "Test"]
    assert "Gehäuse bauen Fertig, wenn: steht (@CD, von CD, per Claude" in text  # Claras Schritt direkt bei ihm

    news = await call(env, env.oc, "pulse", {"session_id": "c1"})
    assert "Sensor prüfen" in news and "freigegeben" in news
    pid = next(r["id"] for r in env.store.proposals_for(env.store.person_by_kz("AB")["id"]))
    assert "angenommen" in await call(env, env.oc, "respond", {"proposal_id": f"P{pid}", "accept": True})
    text = git("show", "main:projekte/AB-CD/testumgebung/roadmap.md", cwd=env.origin)
    assert text.count("Sensor prüfen") == 1                          # Annahme setzt nur die Person, keine zweite Zeile
    t = next(x for x in roadmap.parse(text)["tasks"] if x["text"].startswith("Sensor prüfen"))
    assert t["assignee"] == "AB" and t["phase"] == "Aufbau"


async def test_intake_questions_private_and_choice(env):
    hello = await call(env, env.oc, "pulse", {"session_id": "q1", "cwd": "/work/x"})
    assert "[Dispatchd-Startfragen]" in hello and "Wofür ist diese Sitzung?" in hello
    assert "Nichts davon erscheint im Team-Stand." in hello and "choice „privat“" in hello and "q1" in hello
    assert "beteiligt ist Clara Dahl (CD), keine weitere Frage" in hello  # nur ein Kollege: keine Namensfrage
    assert "(Schlüssel für pulse: CD/alpha)" in hello and "Schlüssel CD/alpha“" not in hello
    env.store.set_person_intake(env.store.person_by_kz("CD")["id"], False)
    assert "Startfragen" not in await call(env, env.sw, "pulse", {"session_id": "q2", "cwd": "/work/x"})

    assert "privat" in await call(env, env.oc, "pulse", {"session_id": "q1", "choice": "privat"})
    assert await call(env, env.oc, "pulse", {"session_id": "q1", "cwd": "/work/geheim"}) == ""
    assert env.store.session("q1")["cwd"] == ""                      # Ordner vergessen, auch danach
    await call(env, env.oc, "report", {"session_id": "q1", "opened": ["x"]}, expect_error=True)
    await call(env, env.oc, "pulse", {"session_id": "q3", "cwd": "/work/x"})
    with env.store.tx() as db:  # beide Sitzungen alt genug für eine Erinnerung
        db.execute("UPDATE sessions SET first_seen = '2020-01-01T00:00:00+00:00' WHERE session_id IN ('q1','q3')")
    assert await call(env, env.oc, "stop_check", {"session_id": "q1"}) == ""
    assert await call(env, env.oc, "stop_check", {"session_id": "q3"}) != ""

    await call(env, env.oc, "report", {"session_id": "q4", "new_project_title": "Solo", "ai_act": "extern",
                                       "opened": ["a"]}, expect_error=True)
    out = await call(env, env.oc, "report", {"session_id": "q4", "new_project_title": "Solo Test", "ai_act": "kunde",
                                             "opened": ["Erster Schritt"]})
    assert "AB/solo-test" in out
    assert "ai-act: kunde" in git("show", "main:projekte/AB/solo-test/roadmap.md", cwd=env.origin)
    await call(env, env.oc, "pulse", {"session_id": "q5", "cwd": "/work/x"})
    assert "Erster Schritt" in await call(env, env.oc, "pulse", {"session_id": "q5", "choice": "AB/solo-test"})
    assert env.store.session("q5")["project"] == "AB/solo-test"
    await call(env, env.oc, "pulse", {"session_id": "q5", "choice": "XX/gibts-nicht"}, expect_error=True)


async def test_intake_new_person_alone(env):
    tok = await _tokens(env, env.http, "NI", "Nils Neu")
    hello = await call(env, tok, "pulse", {"session_id": "n1", "cwd": "/home/nils"})
    assert "FRAGE 2 entfällt" in hello and "Label „Neues Projekt“" not in hello
    assert "2 bis 4 Namen je Frage" in hello and "Anni Test (AB)" in hello
    out = await call(env, tok, "report", {"session_id": "n1", "new_project_title": "Nilss Test", "ai_act": "intern"})
    assert "NI/nilss-test" in out                                     # genau der Aufruf aus den Startfragen
    out = await call(env, tok, "report", {"session_id": "n2", "new_project_title": "Nilss Zweites",
                                          "ai_act": "offen", "goal": "Ein Ziel."})
    assert "NI/nilss-zweites" in out
    text = git("show", "main:projekte/NI/nilss-zweites/roadmap.md", cwd=env.origin)
    assert "ai-act: offen" in text and "Ein Ziel." in text
    await call(env, tok, "pulse", {"session_id": "n3", "choice": "privat"})
    assert all(s["session_id"] != "n3" for s in env.store.active_sessions(datetime(2000, 1, 1, tzinfo=UTC)))
