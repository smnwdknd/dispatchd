"""finder: Team-Werkzeuge team, team_projekt, team_aktion mit ersetztem Server-Aufruf (kein Netz, kein echter Zugang)."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

FINDER = Path(__file__).parents[1] / "dispatchd/plugin/skills/leitstand-einrichten/finder_relay.py"


@pytest.fixture
def relay(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    spec = importlib.util.spec_from_file_location("finder_team", FINDER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    aufrufe: list[tuple[str, dict]] = []

    def stub(name, argumente):
        aufrufe.append((name, argumente))
        return {"ok": True, "echo": name}, False

    monkeypatch.setattr(mod, "_server_werkzeug", stub)
    mod.aufrufe = aufrufe
    return mod


@pytest.mark.parametrize("key", ["", "../x", "a/b c", "a/" + "x" * 90, 5, None, "nur-name"])
def test_team_projekt_lehnt_falschen_schluessel_ab(relay, key):
    r, fehler = relay.team_projekt({"key": key})
    assert fehler is True and r["ok"] is False
    assert relay.aufrufe == []


def test_team_projekt_reicht_durch(relay):
    r, fehler = relay.team_projekt({"key": "team/kundenportal"})
    assert fehler is False and r["ok"] is True
    assert relay.aufrufe == [("board", {"action": "read", "project": "team/kundenportal"})]


def test_team_aktion_unbekannte_aktion(relay):
    r, fehler = relay.team_aktion({"aktion": "delete_all", "key": "team/kundenportal"})
    assert fehler is True and r["ok"] is False
    assert relay.aufrufe == []


@pytest.mark.parametrize("args", [
    {"aktion": "done", "key": "../x"},
    {"aktion": "done", "key": ""},               # diese Aktion braucht ein Projekt
    {"aktion": "done", "key": ["a/b"]},
    {"aktion": "say", "key": "team/p", "text": "x" * 2001},
    {"aktion": "say", "key": "team/p", "text": 5},
])
def test_team_aktion_lehnt_ungueltiges_ab(relay, args):
    r, fehler = relay.team_aktion(args)
    assert fehler is True and r["ok"] is False
    assert relay.aufrufe == []


def test_team_aktion_reicht_durch(relay):
    r, fehler = relay.team_aktion({"aktion": "say", "key": "team/kundenportal", "text": "Hallo", "unbekannt": "wird ignoriert"})
    assert fehler is False and r["ok"] is True
    assert relay.aufrufe == [("board", {"action": "say", "project": "team/kundenportal", "ref": "", "text": "Hallo", "to": "", "due": "", "where": ""})]


def test_team_aktion_ohne_projekt_nur_fuer_entwuerfe(relay):
    r, fehler = relay.team_aktion({"aktion": "draft_ok", "ref": "7"})
    assert fehler is False
    assert relay.aufrufe[0][1]["project"] == ""


def test_team_filtert_auf_team_projekte(relay, monkeypatch):
    dash = {"me": {"kz": "AB"}, "people": [{"kz": "AB", "name": "Anna Berg", "working_now": True}],
            "projects": [{"key": "team/a", "title": "A", "kind": "team"},
                         {"key": "AB/privat", "title": "P", "kind": "own"},
                         {"key": "team/b", "title": "B", "kind": "team", "hidden": True}]}
    monkeypatch.setattr(relay, "_server_werkzeug", lambda n, a: (dash, False))
    r, fehler = relay.team({})
    assert fehler is False and r["ich"] == "AB"
    assert [p["key"] for p in r["projekte"]] == ["team/a"]
    assert r["leute"] == [{"kz": "AB", "name": "Anna Berg", "aktiv": True}]


def test_team_gibt_serverfehler_weiter(relay, monkeypatch):
    monkeypatch.setattr(relay, "_server_werkzeug", lambda n, a: ({"ok": False, "error": "weg"}, True))
    assert relay.team({}) == ({"ok": False, "error": "weg"}, True)


def test_tools_sind_registriert(relay):
    assert {"team", "team_projekt", "team_aktion"} <= set(relay.TOOLS)
    assert relay.TOOLS["team_aktion"]["def"]["annotations"]["readOnlyHint"] is False
    assert relay.TOOLS["team"]["def"]["annotations"]["readOnlyHint"] is True
