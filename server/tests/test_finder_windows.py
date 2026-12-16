"""finder unter Windows, simuliert auf macOS/Linux: Pfade, .json.tmp-Dateien, Öffnen per os.startfile, UTF-8.
Ersetzt keinen Test an einem echten Windows-Rechner."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

FINDER = Path(__file__).parents[1] / "dispatchd/plugin/skills/leitstand-einrichten/finder_relay.py"
SID = "local_11111111-2222-3333-4444-555555555555"


def _lade(monkeypatch, tmp_path, appdata: Path, lokal: Path):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.setenv("LOCALAPPDATA", str(lokal))
    monkeypatch.setattr(sys, "platform", "win32")
    spec = importlib.util.spec_from_file_location("finder_win", FINDER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _session(ordner: Path, name: str, titel: str, alter_s: float = 0) -> Path:
    d = ordner / "claude-code-sessions" / "acc" / "org"
    d.mkdir(parents=True, exist_ok=True)
    jetzt = int(time.time() * 1000)
    f = d / name
    f.write_text(json.dumps({"sessionId": SID, "title": titel, "lastTurnEdgeAt": jetzt - 5000,
                             "lastActivityAt": jetzt}, ensure_ascii=False), encoding="utf-8")
    if alter_s:
        os.utime(f, (time.time() - alter_s, time.time() - alter_s))
    return f


def test_exe_installer_appdata(monkeypatch, tmp_path):
    roaming, lokal = tmp_path / "Roaming", tmp_path / "Local"
    _session(roaming / "Claude", SID + ".json", "Grüße → Über")
    f = _lade(monkeypatch, tmp_path, roaming, lokal)
    assert f.WIN and f.SESS == str(roaming / "Claude" / "claude-code-sessions")
    o, err = f.sessions_live({})
    assert not err and [x["t"] for x in o["list"]] == ["Grüße → Über"]


def test_msix_und_tmp_datei(monkeypatch, tmp_path):
    roaming, lokal = tmp_path / "Roaming", tmp_path / "Local"
    (roaming / "Claude").mkdir(parents=True)  # leerer Roaming-Ordner ohne Sessions darf nicht gewinnen
    msix = lokal / "Packages" / "Claude_pzs8sxrjxfjjc" / "LocalCache" / "Roaming" / "Claude"
    _session(msix, SID + ".json", "alt", alter_s=60)
    _session(msix, SID + ".json.tmp", "neu")  # Windows-Fehler: .tmp wird nie umbenannt, ist aber aktueller
    f = _lade(monkeypatch, tmp_path, roaming, lokal)
    assert f.SESS == str(msix / "claude-code-sessions")
    o, _ = f.sessions_live({})
    assert [x["t"] for x in o["list"]] == ["neu"]  # eine Session, die jüngste Datei zählt


def test_claude_data_ordner(monkeypatch, tmp_path):
    roaming, lokal = tmp_path / "Roaming", tmp_path / "Local"
    _session(lokal / "Claude-Data" / "claude_pzs8sxrjxfjjc", SID + ".json", "x")
    f = _lade(monkeypatch, tmp_path, roaming, lokal)
    assert f.SESS.endswith(os.path.join("Claude-Data", "claude_pzs8sxrjxfjjc", "claude-code-sessions"))


def test_oeffnen_per_startfile(monkeypatch, tmp_path):
    roaming, lokal = tmp_path / "Roaming", tmp_path / "Local"
    _session(roaming / "Claude", SID + ".json.tmp", "x")
    f = _lade(monkeypatch, tmp_path, roaming, lokal)
    geoeffnet = []
    monkeypatch.setattr(f.os, "startfile", geoeffnet.append, raising=False)
    monkeypatch.setattr(f.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("kein /usr/bin/open")))
    assert f.session_oeffnen({"id": SID}) == ({"ok": True, "id": SID}, False)  # .tmp zählt als vorhanden
    assert f.session_starten({"auftrag": "Prüfe ä"})[0]["ok"] is True
    assert geoeffnet[0] == f"claude://claude.ai/epitaxy/{SID}" and geoeffnet[1].startswith("claude://code/new?q=Pr%C3%BCfe")

    def kaputt(url):
        raise OSError("kein Programm für claude://")
    monkeypatch.setattr(f.os, "startfile", kaputt, raising=False)
    o, err = f.session_oeffnen({"id": SID})
    assert err and "kein Programm" in o["fehler"]


def test_protokoll_utf8_trotz_cp1252(tmp_path):
    """Windows-Standard ist cp1252. Der Server muss trotzdem UTF-8 sprechen und Umlaute und Pfeile ausgeben."""
    anfragen = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "verwaltung", "arguments": {"action": "drop"}}},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "session_starten", "arguments": {"auftrag": " "}}}]
    env = {**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0", "HOME": str(tmp_path)}
    r = subprocess.run([sys.executable, str(FINDER)], input=("\n".join(map(json.dumps, anfragen)) + "\n").encode("utf-8"),
                       capture_output=True, env=env, timeout=10)
    zeilen = [json.loads(z) for z in r.stdout.decode("utf-8").splitlines()]
    assert len(zeilen) == 3, r.stderr.decode("utf-8", "replace")
    assert zeilen[1]["result"]["isError"] is True
    assert "Zeichen" in zeilen[2]["result"]["content"][0]["text"]


def test_fehlerprotokoll(monkeypatch, tmp_path):
    """Werkzeug-Fehler und Lesefehler landen in ~/.dispatchd/finder-diagnose.jsonl, ohne Session-Titel."""
    roaming, lokal = tmp_path / "Roaming", tmp_path / "Local"
    ok = _session(roaming / "Claude", SID + ".json", "Geheimer Titel")
    (ok.parent / "local_99999999-2222-3333-4444-555555555555.json").write_bytes(b"\xff\xfe kaputt")
    f = _lade(monkeypatch, tmp_path, roaming, lokal)
    f.DIAG = str(tmp_path / "diag.jsonl")
    f.sessions_live({})
    f.antwort({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "verwaltung", "arguments": {}}})
    zeilen = [json.loads(z) for z in Path(f.DIAG).read_text(encoding="utf-8").splitlines()]
    assert [z["art"] for z in zeilen] == ["sessions_lesefehler", "werkzeugfehler"]
    assert zeilen[0]["anzahl"] == 1 and zeilen[1]["tool"] == "verwaltung"
    assert "Geheimer Titel" not in Path(f.DIAG).read_text(encoding="utf-8")
    f.sessions_live({})  # gleiche Lage: keine neue Zeile
    assert len(Path(f.DIAG).read_text(encoding="utf-8").splitlines()) == 2
    u = f.umgebung()
    assert u["sessions_ordner_da"] and u["session_dateien"] == 2 and not u["verwaltung_zugang"]


def _lade_eintragen(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    spec = importlib.util.spec_from_file_location("eintragen_win", FINDER.with_name("finder_eintragen.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_eintragen_windows(monkeypatch, tmp_path, capsys):
    e = _lade_eintragen(monkeypatch, tmp_path)
    assert e.config_pfad() == str(tmp_path / "Roaming" / "Claude" / "claude_desktop_config.json")  # nichts da: Standard
    alt = tmp_path / "Roaming" / "Claude" / "claude_desktop_config.json"
    msix = tmp_path / "Local" / "Packages" / "Claude_pzs8sxrjxfjjc" / "LocalCache" / "Roaming" / "Claude" / "claude_desktop_config.json"
    for f, t in ((alt, 100), (msix, 200)):
        f.parent.mkdir(parents=True)
        f.write_text("{}", encoding="utf-8")
        os.utime(f, (t, t))
    assert e.config_pfad() == str(msix)  # die zuletzt geschriebene gilt

    monkeypatch.setattr(e.sys, "executable", r"C:\Users\o\AppData\Local\Microsoft\WindowsApps\python.exe")
    try:
        e.python_befehl()
        raise AssertionError("Store-Platzhalter muss abbrechen")
    except SystemExit as x:
        assert "winget install" in str(x)

    monkeypatch.setattr(e.sys, "executable", r"C:\Users\o\AppData\Local\Programs\Python\Python312\python.exe")
    monkeypatch.setattr(e, "app_laeuft", lambda: False)
    monkeypatch.setattr(e.sys, "argv", ["x", "--probe"])
    e.main()
    o = json.loads(capsys.readouterr().out)
    assert o["config"] == str(msix) and o["finder"]["command"].endswith(r"Python312\python.exe") and not o["app_laeuft"]


def test_eintragen_windows_cli_ist_nicht_die_app(monkeypatch, tmp_path):
    e = _lade_eintragen(monkeypatch, tmp_path)
    aus = {"cli": "C:\\Users\\o\\.local\\bin\\claude.exe\n",
           "app": "C:\\Users\\o\\.local\\bin\\claude.exe\nC:\\Users\\o\\AppData\\Local\\AnthropicClaude\\app-1.2\\claude.exe\n"}
    for fall, erwartet in (("cli", False), ("app", True)):
        monkeypatch.setattr(e.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": aus[fall]})())
        assert e.app_laeuft() is erwartet, fall


def test_inventur_windows_leerer_rechner(monkeypatch, tmp_path):
    import runpy
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    aus = tmp_path / "inventur.json"
    monkeypatch.setattr(sys, "argv", ["inventur.py", "--tage", "60", "--aus", str(aus)])
    monkeypatch.syspath_prepend(str(FINDER.parent))
    sys.modules.pop("finder_relay", None)  # neu laden, damit der Windows-Pfad gilt
    runpy.run_path(str(FINDER.with_name("inventur.py")), run_name="__main__")
    o = json.loads(aus.read_text(encoding="utf-8"))
    assert isinstance(o, dict) and o.get("sessions", []) == []
