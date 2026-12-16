"""Projektseite in der Claude-App: Werkzeug board, Projekt-Chat und Weitergabe offener Aufgaben."""

from __future__ import annotations

import json

from test_e2e import call, env, origin_file  # noqa: F401  (env ist die Fixture mit zwei Personen und Git)

K = "CD/alpha"


async def board(env, who, action, expect_error=False, **kw):
    out = await call(env, who, "board", {"action": action, "project": K, **kw}, expect_error=expect_error)
    return out if expect_error else json.loads(out)


async def _ref(env, who, text):
    return next(t["ref"] for t in (await board(env, who, "read"))["project"]["tasks"] if t["text"] == text)


async def test_hand_over_changes_the_same_line_only_after_accept(env):
    ref = await _ref(env, env.sw, "alte Aufgabe ohne Kennung")
    assert "Anni Test" in (await board(env, env.sw, "hand_over", ref=ref, to="AB"))["message"]
    assert "@AB" not in origin_file(env.origin)  # noch nicht: erst die Annahme zählt
    assert "schon als Vorschlag" in await board(env, env.sw, "hand_over", ref=ref, to="AB", expect_error=True)
    p = (await board(env, env.oc, "read"))["project"]["proposals"][0]
    assert p["ref"] == ref and p["to"] == "AB"
    await board(env, env.sw, "accept", ref=str(p["id"]), expect_error=True)  # nur die angesprochene Person
    await board(env, env.oc, "accept", ref=str(p["id"]))
    text = origin_file(env.origin)
    assert text.count("alte Aufgabe ohne Kennung") == 1 and "@AB" in text  # keine zweite Zeile
    new = await _ref(env, env.sw, "alte Aufgabe ohne Kennung")
    assert "Übernehmen" in await board(env, env.oc, "hand_over", ref=new, to="AB", expect_error=True)


async def test_chat_stays_and_reaches_the_others_once(env):
    await call(env, env.oc, "pulse", {"session_id": "c1"})
    assert "Anni Test" in (await board(env, env.sw, "say", text="Passt Freitag?"))["message"]
    got = await call(env, env.oc, "pulse", {"session_id": "c1"})
    assert "Projekt-Chat CD/alpha" in got and "Passt Freitag?" in got
    assert "Passt Freitag?" not in await call(env, env.oc, "pulse", {"session_id": "c1"})
    await call(env, env.oc, "tell", {"project": K, "text": "Ja, 10 Uhr."})  # Antwort aus der Sitzung
    chat = (await board(env, env.sw, "read"))["project"]["chat"]
    assert [(c["from"], c["text"]) for c in chat] == [("CD", "Passt Freitag?"), ("AB", "Ja, 10 Uhr.")]
    state = env.service.state(_caller(env, "CD"))
    assert state["projects"][0]["chat"]["text"] == "Ja, 10 Uhr."


async def test_chat_rules(env):
    assert "leer" in await board(env, env.sw, "say", text="  ", expect_error=True)
    assert "Ablageort" in await board(env, env.sw, "say", text="Es gibt neue Dateien.", expect_error=True)
    env.store.db.execute("INSERT INTO persons (kz, name, role, created) SELECT 'ZZ', 'Zora Fremd', role, created FROM persons WHERE kz = 'AB'")
    for action, kw in (("say", {"text": "Hallo"}), ("hand_over", {"ref": "x", "to": "AB"})):
        try:
            env.service.board(_caller(env, "ZZ"), action, K, **kw)
            raise AssertionError("muss abgelehnt werden")
        except Exception as e:
            assert "Beteiligte" in str(e)


async def test_board_task_actions_and_unknown(env):
    ref = await _ref(env, env.sw, "alte Aufgabe ohne Kennung")
    r = await board(env, env.sw, "start", ref=ref)
    assert "Dispatchd-Auftrag" in r["prompt"]
    ref = await _ref(env, env.sw, "alte Aufgabe ohne Kennung")
    await board(env, env.sw, "done", ref=ref)
    assert "- [x] alte Aufgabe ohne Kennung" in origin_file(env.origin)
    assert "Aktion" in await board(env, env.sw, "invite", expect_error=True)  # keine Verwaltung über diesen Weg


def _caller(env, kz):
    from dispatchd.service import Caller
    p = env.store._one("SELECT * FROM persons WHERE kz = ?", (kz,))
    return Caller(p["id"], None, p["kz"], p["name"], p["role"], "test")
