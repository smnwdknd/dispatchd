"""Dashboard und Admin: Anmeldung über das Geräte-Cookie, CSRF, Rollen."""

from __future__ import annotations

import json

from test_auth import _browser
from test_e2e import call, env, git, origin_file  # noqa: F401  (env ist die Fixture mit zwei Personen und Git)



async def test_index_and_state_need_the_device_cookie(env):
    async with _browser(env.app) as stranger:
        assert (await stranger.get("/")).status_code == 401
        assert (await stranger.get("/api/state")).status_code == 401
        assert (await stranger.get("/api/admin")).status_code == 401
        assert (await stranger.get("/static/app.css")).status_code == 200  # Gestaltung ist nicht geheim
        assert (await stranger.get("/static/index.html")).status_code == 404
        assert (await stranger.get("/static/../config.py")).status_code == 404
    page = await env.http.get("/")
    assert page.status_code == 200 and "script-src 'self'" in page.headers["content-security-policy"]
    assert "{{BRAND}}" not in page.text


async def test_state_shows_what_waits_for_me_and_respond_needs_csrf(env):
    await call(env, env.oc, "report", {"session_id": "w1", "project": "CD/alpha",
                                       "mentions": [{"person": "CD", "task": "Angebot prüfen"}]})
    s = (await env.http.get("/api/state")).json()  # env.http ist Claras Browser
    assert s["me"]["kz"] == "CD" and s["brand"] == "Dispatchd"
    assert s["web"].startswith("http")  # die Seite in der Claude-App verweist damit auf die Verwaltung
    assert [p["task"] for p in s["for_me"]["proposals"]] == ["Angebot prüfen"]
    assert s["for_me"]["proposals"][0]["via"] == "claude"  # kam aus einem Bericht
    assert {p["key"] for p in s["projects"]} == {"CD/alpha"} and s["projects"][0]["members"] == ["AB", "CD"]
    pid = s["for_me"]["proposals"][0]["id"]
    r = await env.http.post("/api/respond", json={"proposal_id": pid, "accept": True})
    assert r.status_code == 403
    r = await env.http.post("/api/respond", json={"proposal_id": pid, "accept": True}, headers={"x-csrf": "falsch"})
    assert r.status_code == 403 and "Angebot prüfen" not in origin_file(env.origin)
    r = await env.http.post("/api/respond", json={"proposal_id": pid, "accept": True}, headers={"x-csrf": s["csrf"]})
    assert r.status_code == 200 and "angenommen" in r.json()["message"]
    assert "- [ ] Angebot prüfen (@CD, von AB, " in origin_file(env.origin)
    r = await env.http.post("/api/respond", json={"proposal_id": pid, "accept": True}, headers={"x-csrf": s["csrf"]})
    assert r.status_code == 400  # nur einmal
    s = (await env.http.get("/api/state")).json()
    assert s["for_me"]["proposals"] == [] and [t["text"] for t in s["for_me"]["tasks"]] == ["Angebot prüfen"]
    assert "- [ ] Angebot prüfen (@CD, von AB, per Claude, " in origin_file(env.origin)
    assert s["for_me"]["tasks"][0]["via"] == "claude" and s["for_me"]["tasks"][0]["by"] == "AB"


async def test_admin_is_for_admins_only(env):
    assert (await env.http.get("/api/admin")).status_code == 403  # Clara ist hier nur Mitglied
    token = (await env.http.get("/api/state")).json()["csrf"]
    r = await env.http.post("/api/admin/invite", json={"kz": "AB"}, headers={"x-csrf": token})
    assert r.status_code == 403
    env.store.db.execute("UPDATE persons SET role = 'admin' WHERE kz = 'CD'")
    a = (await env.http.get("/api/admin")).json()
    assert {p["kz"] for p in a["people"]} == {"CD", "AB"}
    assert a["connect"]["connector_url"].endswith("/mcp")
    assert a["connect"]["managed_settings"]["enabledPlugins"] == {"dispatchd@dispatchd": True}
    head = {"x-csrf": a["csrf"]}
    assert (await env.http.post("/api/admin/person", json={"kz": "VT", "name": "Vera Test"}, headers=head)).status_code == 200
    assert (await env.http.post("/api/admin/person", json={"kz": "VT", "name": "Doppelt"}, headers=head)).status_code == 400
    assert (await env.http.post("/api/admin/person", json={"kz": "x1", "name": "Falsch"}, headers=head)).status_code == 400
    link = (await env.http.post("/api/admin/invite", json={"kz": "VT"}, headers=head)).json()["link"]
    async with _browser(env.app) as vera:  # der Link meldet ein neues Gerät an
        page = await vera.get(link.removeprefix("http://localhost:8790"))
        assert page.status_code == 200 and "Vera Test" in page.text
    # Sperren: Geräte und Tokens der Person enden sofort
    assert (await env.http.post("/api/admin/active", json={"kz": "AB", "active": False}, headers=head)).status_code == 200
    r = await env.http.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                            headers={"Authorization": f"Bearer {env.oc}", "Accept": "application/json, text/event-stream"})
    assert r.status_code == 401
    assert (await env.http.post("/api/admin/active", json={"kz": "CD", "active": False}, headers=head)).status_code == 400
    assert any(r["action"] == "person.deactivate" for r in env.store.audit_rows())


async def test_admin_tool_for_the_page_inside_claude(env):
    """Werkzeug admin: dieselben Wege wie die Web-Verwaltung, nur für Admins, jede Änderung im Protokoll."""
    msg = await call(env, env.sw, "admin", {}, expect_error=True)  # Clara ist hier nur Mitglied
    assert "Nur für Admins" in str(msg)
    await call(env, env.oc, "admin", {"action": "invite", "kz": "AB"}, expect_error=True)
    env.store.db.execute("UPDATE persons SET role = 'admin' WHERE kz = 'CD'")
    o = json.loads(await call(env, env.sw, "admin", {}))
    assert {p["kz"] for p in o["people"]} == {"CD", "AB"} and "link" in o["people"][0]
    o = json.loads(await call(env, env.sw, "admin", {"action": "add", "kz": "vt", "name": "Vera Test"}))
    assert "VT" in {p["kz"] for p in o["people"]}
    assert "gibt es schon" in str(await call(env, env.sw, "admin", {"action": "add", "kz": "VT", "name": "X"}, expect_error=True))
    link = json.loads(await call(env, env.sw, "admin", {"action": "invite", "kz": "VT"}))["link"]
    async with _browser(env.app) as vera:
        page = await vera.get(link.removeprefix("http://localhost:8790"))
        assert page.status_code == 200 and "Vera Test" in page.text
    await call(env, env.sw, "admin", {"action": "active", "kz": "CD", "active": False}, expect_error=True)
    off = json.loads(await call(env, env.sw, "admin", {"action": "active", "kz": "VT", "active": False}))
    assert not next(p for p in off["people"] if p["kz"] == "VT")["active"]
    acts = [r["action"] for r in env.store.audit_rows()]
    assert {"person.add", "invite.create", "person.deactivate"} <= set(acts)


async def test_diagnose_reports_reach_the_admin(env):
    """Werkzeug diagnose: jede Person schickt Fehlerberichte, Zeilen bleiben erhalten, nur Admins lesen sie."""
    bericht = "Windows 11\nfinder start: sessions_ordner_da=false\nFehler: spawn python ENOENT"
    assert "angekommen" in await call(env, env.oc, "diagnose", {"text": bericht})
    assert "leer" in str(await call(env, env.oc, "diagnose", {"text": "  "}, expect_error=True))
    await call(env, env.oc, "admin", {"action": "diagnose"}, expect_error=True)  # Mitglied liest nicht
    env.store.db.execute("UPDATE persons SET role = 'admin' WHERE kz = 'CD'")
    d = json.loads(await call(env, env.sw, "admin", {"action": "diagnose"}))["diagnostics"]
    assert [(x["kz"], x["text"]) for x in d] == [("AB", bericht)]
    assert "diagnose" in [r["action"] for r in env.store.audit_rows()]


def _push(env, tmp, files: dict[str, str]):
    """Legt Projekte direkt im Ursprung an, wie ein Mensch mit Git."""
    work = tmp / "work"
    git("clone", "-q", str(env.origin), str(work), cwd=tmp)
    for rel, text in files.items():
        f = work / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
    for a in (["config", "user.name", "Mensch"], ["config", "user.email", "m@example.org"], ["add", "-A"],
              ["commit", "-q", "-m", "neu"], ["push", "-q", "origin", "main"]):
        git(*a, cwd=work)
    env.service._snap["at"] = -1e9  # nicht 60 s auf den nächsten Abgleich warten


def _solo(title, kz):
    return f"---\nprojekt: {title}\nmitglieder: [{kz}]\nstatus: aktiv\n---\n\n# {title}\n\n## Offen\n- [ ] etwas tun\n"


async def test_team_projects_first_own_projects_need_sharing_hide_is_personal(env, tmp_path):
    _push(env, tmp_path, {"projekte/CD/solo/roadmap.md": _solo("Solo", "CD"),
                          "projekte/AB/privat/roadmap.md": _solo("Privat", "AB")})
    sw = (await env.http.get("/api/state")).json()
    by = {p["key"]: p for p in sw["projects"]}
    assert set(by) == {"CD/alpha", "CD/solo"}  # das private Projekt von Anni steht bei Clara nicht
    assert by["CD/alpha"]["kind"] == "team" and by["CD/solo"]["kind"] == "solo"
    assert by["CD/solo"]["owner"] == "CD" and by["CD/solo"]["shared"] is False
    team = {x["key"] for p in sw["people"] for x in p["projects"]}
    assert "CD/solo" not in team and "CD/alpha" in team  # Team-Ansicht: nur Teamprojekte
    assert "CD/solo" not in {e["key"] for e in sw["timeline"]}

    oc = (await env.http2.get("/api/state")).json()
    assert {p["key"] for p in oc["projects"]} == {"CD/alpha", "AB/privat"}
    head_oc, head_sw = {"x-csrf": oc["csrf"]}, {"x-csrf": sw["csrf"]}
    # nur der Eigentümer gibt frei, nie ohne CSRF, Teamprojekte gar nicht
    assert (await env.http2.post("/api/project/share", json={"key": "CD/solo", "on": True}, headers=head_oc)).status_code == 400
    assert (await env.http.post("/api/project/share", json={"key": "CD/solo", "on": True})).status_code == 403
    assert (await env.http.post("/api/project/share", json={"key": "CD/alpha", "on": True}, headers=head_sw)).status_code == 400
    r = await env.http.post("/api/project/share", json={"key": "CD/solo", "on": True}, headers=head_sw)
    assert r.status_code == 200
    oc = (await env.http2.get("/api/state")).json()
    assert {p["key"]: p["shared"] for p in oc["projects"]}["CD/solo"] is True
    assert "CD/solo" in {e["key"] for e in oc["timeline"]}

    # Anni blendet das Teamprojekt aus: weg bei Anni, bei Clara unverändert
    assert (await env.http2.post("/api/project/hide", json={"key": "CD/alpha", "on": True}, headers=head_oc)).status_code == 200
    oc = (await env.http2.get("/api/state")).json()
    assert {p["key"]: p["hidden"] for p in oc["projects"]}["CD/alpha"] is True
    assert "CD/alpha" not in {x["key"] for p in oc["people"] for x in p["projects"]}
    assert "CD/alpha" not in {e["key"] for e in oc["timeline"]}
    sw = (await env.http.get("/api/state")).json()
    assert {p["key"]: p["hidden"] for p in sw["projects"]}["CD/alpha"] is False
    assert "CD/alpha" in {e["key"] for e in sw["timeline"]}

    # die Agenten halten sich an dieselbe Regel
    msg = await call(env, env.sw, "status", {"scope": "project:AB/privat"}, expect_error=True)
    assert "nicht für das Team freigegeben" in str(msg)


async def test_project_page_tasks_and_composer_write_to_the_roadmap(env):
    s = (await env.http.get("/api/state")).json()
    head = {"x-csrf": s["csrf"]}
    d = (await env.http.get("/api/project", params={"key": "CD/alpha"})).json()
    assert d["can_edit"] and d["kind"] == "team" and d["tasks"]
    old = d["tasks"][0]["ref"]
    assert (await env.http.post("/api/compose", json={"key": "CD/alpha", "kind": "task", "text": "Kabelplan prüfen",
                                                      "to": "CD", "due": "2026-12-01"})).status_code == 403  # ohne CSRF
    r = await env.http.post("/api/compose", json={"key": "CD/alpha", "kind": "task", "text": "Kabelplan prüfen",
                                                  "to": "CD", "due": "2026-12-01"}, headers=head)
    assert r.status_code == 200, r.text
    assert "- [ ] Kabelplan prüfen (@CD, von CD, per Hand, bis 2026-12-01" in origin_file(env.origin)
    t = next(x for x in (await env.http.get("/api/project", params={"key": "CD/alpha"})).json()["tasks"]
             if x["text"] == "Kabelplan prüfen")
    r = await env.http.post("/api/task", json={"key": "CD/alpha", "ref": t["ref"], "action": "start"}, headers=head)
    prompt = r.json()["prompt"]  # Starten liefert den Auftrag für die Claude-Sitzung
    assert "Kabelplan prüfen" in prompt and t["ref"] in prompt and "project: CD/alpha" in prompt
    assert "projekte/CD/alpha/roadmap.md" in prompt
    r = await env.http.post("/api/task", json={"key": "CD/alpha", "ref": t["ref"], "action": "prompt"}, headers=head)
    assert r.status_code == 200 and r.json()["prompt"] == prompt  # nur lesen, kein neuer Commit nötig
    for action in ("done", "reopen"):
        assert (await env.http.post("/api/task", json={"key": "CD/alpha", "ref": t["ref"], "action": action},
                                    headers=head)).status_code == 200
    d = {x["ref"]: x for x in (await env.http.get("/api/project", params={"key": "CD/alpha"})).json()["tasks"]}
    assert not d[t["ref"]]["doing"] and not d[t["ref"]]["done"] and d[t["ref"]]["assignee"] == "CD"  # wieder offen, nicht mehr "läuft"
    # alte Aufgabe ohne Kennung: Termin setzen vergibt eine Kennung
    assert (await env.http.post("/api/task", json={"key": "CD/alpha", "ref": old, "action": "due", "value": "2026-12-24"},
                                headers=head)).status_code == 200
    assert "bis 2026-12-24" in origin_file(env.origin)
    # Aufgabe für Anni wird ein Vorschlag, keine Zeile in der Roadmap
    r = await env.http.post("/api/compose", json={"key": "CD/alpha", "kind": "task", "text": "Netzteil messen", "to": "AB"},
                            headers=head)
    assert r.status_code == 200 and "Vorschlag" in r.json()["message"] and "Netzteil messen" not in origin_file(env.origin)
    assert [p["task"] for p in (await env.http.get("/api/project", params={"key": "CD/alpha"})).json()["proposals"]] == ["Netzteil messen"]
    assert (await env.http.get("/api/project", params={"key": "CD/alpha"})).json()["proposals"][0]["via"] == "hand"
    # Entscheidung und Stand; Guard greift auch hier
    for kind, text in (("decision", "Wir nehmen Variante 2"), ("stand", "Prototyp läuft")):
        assert (await env.http.post("/api/compose", json={"key": "CD/alpha", "kind": kind, "text": text}, headers=head)).status_code == 200
    assert "Wir nehmen Variante 2" in origin_file(env.origin) and "Prototyp läuft" in origin_file(env.origin)
    r = await env.http.post("/api/compose", json={"key": "CD/alpha", "kind": "task", "text": "password=hunter2secret"}, headers=head)
    assert r.status_code == 400
    # ein Klick ist kein Bericht: Clara steht nicht als "arbeitet gerade" da
    assert not [x for x in (await env.http.get("/api/state")).json()["people"] if x["kz"] == "CD" and x["working_now"]]


async def test_non_members_only_propose(env, tmp_path):
    _push(env, tmp_path, {"projekte/AB/privat/roadmap.md": _solo("Privat", "AB")})
    oc = (await env.http2.get("/api/state")).json()
    await env.http2.post("/api/project/share", json={"key": "AB/privat", "on": True}, headers={"x-csrf": oc["csrf"]})
    s = (await env.http.get("/api/state")).json()
    head = {"x-csrf": s["csrf"]}
    d = (await env.http.get("/api/project", params={"key": "AB/privat"})).json()
    assert d["can_edit"] is False
    r = await env.http.post("/api/task", json={"key": "AB/privat", "ref": d["tasks"][0]["ref"], "action": "done"}, headers=head)
    assert r.status_code == 400
    r = await env.http.post("/api/compose", json={"key": "AB/privat", "kind": "decision", "text": "x"}, headers=head)
    assert r.status_code == 400
    r = await env.http.post("/api/compose", json={"key": "AB/privat", "kind": "task", "text": "Hilfe anbieten", "to": "AB"}, headers=head)
    assert r.status_code == 200
    await env.http2.post("/api/project/share", json={"key": "AB/privat", "on": False}, headers={"x-csrf": oc["csrf"]})
    assert (await env.http.get("/api/project", params={"key": "AB/privat"})).status_code == 404


async def test_draft_on_the_website_csrf_members_owner(env):
    zz = env.store.add_person("ZZ", "Zora Test")
    sw = env.store.person_by_kz("CD")
    ph = [{"name": "A", "steps": [{"text": "Schritt eins"}]}]
    env.store.save_draft(None, sw["id"], sw["id"], "CD-ZZ/geheim", "Geheim", "CD,ZZ",
                         '{"goal": "Ziel", "scope": "", "phases": [{"name": "A", "steps": [{"text": "x", "done_when": "", "who": ""}]}]}')
    await call(env, env.sw, "plan", {"title": "Webkonzept", "members": ["AB"], "goal": "Ziel.", "phases": ph})
    s, oc = (await env.http.get("/api/state")).json(), (await env.http2.get("/api/state")).json()
    assert [x["title"] for x in s["for_me"]["drafts"]] == ["Webkonzept", "Geheim"]
    assert [x["title"] for x in oc["for_me"]["drafts"]] == ["Webkonzept"]       # fremde Entwürfe sieht Anni nicht
    r = await env.http2.post("/api/draft", json={"id": "1", "action": "read"}, headers={"x-csrf": oc["csrf"]})
    assert r.status_code == 400                                                  # nicht beteiligt
    r = await env.http2.post("/api/draft", json={"id": "2", "action": "ok"})
    assert r.status_code == 403                                                  # ohne CSRF-Token
    r = await env.http2.post("/api/draft", json={"id": "2", "action": "release"}, headers={"x-csrf": oc["csrf"]})
    assert r.status_code == 400                                                  # Anni ist nicht verantwortlich
    r = await env.http2.post("/api/draft", json={"id": "2", "action": "ok"}, headers={"x-csrf": oc["csrf"]})
    assert r.status_code == 200
    r = await env.http.post("/api/draft", json={"id": "2", "action": "release"}, headers={"x-csrf": s["csrf"]})
    assert r.status_code == 200 and "Freigegeben" in r.json()["message"]
    assert "projekte/AB-CD/webkonzept/roadmap.md" in git("ls-tree", "-r", "--name-only", "main", cwd=env.origin)
    assert zz  # dritte Person existiert nur für den fremden Entwurf


TEMPLATE = ("---\nprojekt: {t}\nfirma: Acme\nmitglieder: [CD, AB]\nstatus: aktiv\nangelegt: 2026-11-16\nai-act: intern\n---\n\n"
            "# {t}\n\n## Ziel\nEin bis drei Sätze.\n\n## Stand\nDatum, was gilt jetzt.\n\n## Offen\n- [ ] Nächster Schritt\n\n"
            "## Entscheidungen\n- JJJJ-MM-TT: Entscheidung, Grund.\n")


async def test_plan_for_existing_roadmap_owner_stays_and_proposed_step_is_not_free(env, tmp_path):
    _push(env, tmp_path, {"projekte/CD/vorlage-neu/roadmap.md": TEMPLATE.format(t="Vorlage neu"),
                          "projekte/CD/mit-aufgabe/roadmap.md": _solo("Mit Aufgabe", "CD"),
                          "projekte/CD/mit-stand/roadmap.md": "# Mit Stand\n\n## Stand\n2026-11-01: Messung läuft.\n\n## Offen\n"})
    ph = [{"name": "Start", "steps": [{"text": "Anfangen", "who": "CD"}, {"text": "Prüfen", "who": "AB"}]}]
    for key in ("CD/mit-aufgabe", "CD/mit-stand"):                # Inhalt darf nie überschrieben werden
        no = await call(env, env.sw, "plan", {"title": "X", "members": ["AB"], "goal": "Z.", "phases": ph,
                                              "project": key}, expect_error=True)
        assert "schon Inhalt" in no
    # Anni schreibt den Entwurf, Clara ist verantwortlich; Annis Überarbeitung ändert das nicht
    await call(env, env.oc, "plan", {"title": "Vorlage neu", "members": ["CD"], "owner": "CD", "goal": "Ziel A.",
                                     "phases": ph, "project": "CD/vorlage-neu"})
    await call(env, env.oc, "plan", {"title": "Vorlage neu", "members": ["CD"], "goal": "Ziel B.", "phases": ph,
                                     "project": "CD/vorlage-neu", "draft_id": "D1"})
    assert env.service.draft_view(env.store.draft(1))["owner"] == "CD"
    no = await call(env, env.oc, "draft", {"draft_id": "D1", "action": "release"}, expect_error=True)
    assert "verantwortliche Person" in no
    await call(env, env.sw, "draft", {"draft_id": "D1", "action": "release"})
    text = git("show", "main:projekte/CD/vorlage-neu/roadmap.md", cwd=env.origin)
    assert "firma: Acme" in text and "ai-act: intern" in text and "verantwortlich: CD" in text
    assert "Nächster Schritt" not in text and "Ein bis drei Sätze" not in text and "Ziel B." in text
    # „Prüfen“ liegt als Vorschlag bei Anni: Clara kann es weder übernehmen noch starten
    ref = next(z for z in text.splitlines() if "Prüfen" in z).rsplit("^", 1)[1]
    no = await call(env, env.sw, "task", {"session_id": "w9", "project": "CD/vorlage-neu", "ref": ref, "action": "take"},
                    expect_error=True)
    assert "liegt als Vorschlag bei Anni Test" in no
    s = (await env.http.get("/api/state")).json()
    r = await env.http.post("/api/task", json={"key": "CD/vorlage-neu", "ref": ref, "action": "start"},
                            headers={"x-csrf": s["csrf"]})
    assert r.status_code == 400
    head = (await env.http.get("/api/project", params={"key": "CD/vorlage-neu"})).json()["head"]
    assert "Prüfen" not in [t["text"] for t in head["free"]] and "Anni Test" in head["state"]["word"]


async def test_leitstand_switch_off_by_default_and_private_projects_never_reach_others(env, tmp_path):
    """Leitstand: Schalter je Person, Vorgabe aus. Ein nicht freigegebenes eigenes Projekt von CD (Merker im Titel)
    erscheint bei AB auf keinem Weg, auch nicht über die Leitstand-Liste."""
    merker = "Zebrafink Merker 7Q"
    _push(env, tmp_path, {"projekte/CD/zebrafink/roadmap.md": _solo(merker, "CD").replace("etwas tun", "Merkaufgabe Q9"),
                          "projekte/CD/geteilt/roadmap.md": _solo("Geteilt", "CD")})
    assert not any(p["leitstand"] for p in env.store.persons())  # Vorgabe aus, für alle
    await call(env, env.oc, "status", {"scope": "leitstand"}, expect_error=True)
    assert "Leitstand:" not in await call(env, env.oc, "pulse", {"session_id": "l0", "cwd": "/work/x"})

    sw = (await env.http.get("/api/state")).json()  # CD gibt ein anderes eigenes Projekt frei: das darf AB sehen
    assert (await env.http.post("/api/project/share", json={"key": "CD/geteilt", "on": True},
                                headers={"x-csrf": sw["csrf"]})).status_code == 200
    env.store.set_person_leitstand(env.store.person_by_kz("AB")["id"], True)
    seen = [await call(env, env.oc, "pulse", {"session_id": "l1", "cwd": "/work/x"})]
    assert "Leitstand:" in seen[0] and "leitstand-einrichten" in seen[0]
    ls = await call(env, env.oc, "status", {"scope": "leitstand"})
    assert {p["key"] for p in ls["projects"]} == {"CD/alpha"}  # nur wo AB Mitglied ist, nichts Freigegebenes von CD
    assert ls["projects"][0]["slug"] == "alpha" and ls["projects"][0]["roadmap"] == "projekte/CD/alpha/roadmap.md"
    for scope in ("me", "team", "leitstand"):
        seen.append(str(await call(env, env.oc, "status", {"scope": scope})))
    seen.append(str(await call(env, env.oc, "status", {"scope": "project:CD/zebrafink"}, expect_error=True)))
    seen.append(await call(env, env.oc, "dashboard", {}))
    for path, params in (("/api/state", None), ("/api/project", {"key": "CD/zebrafink"})):
        seen.append((await env.http2.get(path, params=params)).text)
    blob = "\n".join(seen)
    assert "CD/geteilt" in blob  # Gegenprobe: der Weg zeigt Freigegebenes, der Merker fehlt also wirklich
    assert merker not in blob and "zebrafink" not in blob.lower()

    # Wege, auf denen AB den Schlüssel selbst nennt: Eingabe darf zurückkommen, Inhalt nie
    ref = (await call(env, env.sw, "status", {"scope": "project:CD/zebrafink"}))["open"][0]["ref"]
    echo = [await call(env, env.oc, "pulse", {"session_id": "l3", "cwd": "/home/oc/projekte/CD/zebrafink"}),
            await call(env, env.oc, "pulse", {"session_id": "l4", "cwd": "/home/oc/Code/zebrafink"})]
    for args, tool in (({"session_id": "l3", "choice": "CD/zebrafink"}, "pulse"),
                       ({"session_id": "l3", "project": "CD/zebrafink", "opened": ["x"]}, "report"),
                       ({"ref": ref, "action": "take", "project": "CD/zebrafink"}, "task")):
        try:
            echo.append(str(await call(env, env.oc, tool, args)))
        except AssertionError as e:  # abgelehnt oder nicht: geprüft wird nur, was zurückkommt
            echo.append(str(e))
    head = {"x-csrf": (await env.http2.get("/api/state")).json()["csrf"]}
    for path, body in (("/api/task", {"key": "CD/zebrafink", "ref": ref, "action": "take"}),
                       ("/api/compose", {"key": "CD/zebrafink", "kind": "task", "text": "x"}),
                       ("/api/project/share", {"key": "CD/zebrafink", "on": True}),
                       ("/api/project/hide", {"key": "CD/zebrafink", "on": True}),
                       ("/api/draft", {"key": "CD/zebrafink"}), ("/api/respond", {"proposal_id": 1, "accept": True})):
        echo.append((await env.http2.post(path, json=body, headers=head)).text)
    echo.append((await env.http2.get("/api/admin")).text)
    blob = "\n".join(echo)
    assert merker not in blob and "Merkaufgabe" not in blob, blob
    roadmap = git("show", "main:projekte/CD/zebrafink/roadmap.md", cwd=env.origin)
    assert "AB" not in roadmap and roadmap.count("- [ ]") == 1  # report und task schreiben nicht in fremde Projekte
    await call(env, env.oc, "report", {"session_id": "l5", "project": "CD/geteilt", "opened": ["y"]})  # freigegeben: geht
    assert "Leitstand:" not in await call(env, env.sw, "pulse", {"session_id": "l2", "cwd": "/work/x"})  # CD bleibt aus


async def test_diagnose_echter_windows_bericht(env):
    """Ein realistischer Bericht mit Windows-Pfaden und Traceback kommt durch den Wächter."""
    zeilen = [
        {"t": "2026-12-08T10:00:00", "v": "13-dispatchd", "art": "start", "system": "Windows-11-10.0.26100-SP0",
         "python": "3.12.8", "python_pfad": "C:\\Users\\anni\\AppData\\Local\\Programs\\Python\\Python312\\python.exe",
         "app_ordner": "C:\\Users\\anni\\AppData\\Roaming\\Claude", "sessions_ordner_da": True, "session_dateien": 6,
         "tmp_dateien": 1, "transkripte_da": True, "verwaltung_zugang": False},
        {"t": "2026-12-08T10:00:05", "v": "13-dispatchd", "art": "ausnahme", "tool": "sessions_live",
         "fehler": "UnicodeDecodeError: 'charmap' codec can't decode byte 0x81 in position 12",
         "stelle": ["  File \"C:\\Users\\anni\\.dispatchd\\finder_relay.py\", line 201, in sessions_live",
                    "    d = json.load(f)", "UnicodeDecodeError: 'charmap' codec can't decode byte 0x81"]},
    ]
    bericht = "Windows 11, Claude 1.2.3, Schritt 7 finder_eintragen\n" + "\n".join(json.dumps(z) for z in zeilen)
    assert "angekommen" in await call(env, env.oc, "diagnose", {"text": bericht})
