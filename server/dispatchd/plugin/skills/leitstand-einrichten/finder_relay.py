#!/usr/bin/env python3
"""finder: lokaler MCP-Server (stdio) für den Leitstand, die lokale Ansicht von Dispatchd.

Tool session_oeffnen(id) öffnet eine Claude-Code-Session in der Desktop-App.
Tool session_starten(auftrag) öffnet eine neue Claude-Code-Session als Entwurf mit vorausgefülltem Auftrag (gesendet wird erst per Klick in der App).
Tool verwaltung(action, …) ruft das Dispatchd-Werkzeug admin mit dem Zugang ~/.dispatchd/verwaltung.json auf (nur Admins mit eingerichtetem Zugang).
Tool sessions_live() liest den Status der Sessions aus dem Speicher der Desktop-App (nur lesend, keine Transkript-Texte).
Ändert nichts am Dateisystem. macOS und Windows. Nur Standardbibliothek. Logs auf stderr, Protokoll auf stdout.
Start: python3 finder_relay.py            (MCP-Server)
       python3 finder_relay.py --selbsttest
"""
import json
import re
import os
import subprocess
import sys

VERSION = "13-dispatchd"
# Fern-Session (Remote Control eines anderen Rechners): die App öffnet sie über dieselbe Route.
FERN_ID = re.compile(r"session_[A-Za-z0-9]{10,64}")
SESSION_ID = re.compile(r"local_[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
HOME = os.path.realpath(os.path.expanduser("~"))
WIN = sys.platform == "win32"


def app_ordner():
    """Datenordner der Claude-Desktop-App. macOS: ~/Library/Application Support/Claude.
    Windows: %APPDATA%\\Claude (.exe-Installer); Store-Version (MSIX): %LOCALAPPDATA%\\Packages\\Claude_*\\LocalCache\\Roaming\\Claude
    oder ab etwa Desktop 4.4 %LOCALAPPDATA%\\Claude-Data\\claude_*. Quellen: anthropics/claude-code#26073, #58678."""
    if not WIN:
        return os.path.join(HOME, "Library", "Application Support", "Claude")
    import glob
    roaming = os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming")
    lokal = os.environ.get("LOCALAPPDATA") or os.path.join(HOME, "AppData", "Local")
    k = [os.path.join(roaming, "Claude")] + sorted(glob.glob(os.path.join(lokal, "Packages", "Claude_*", "LocalCache", "Roaming", "Claude"))) \
        + sorted(glob.glob(os.path.join(lokal, "Claude-Data", "claude_*")))
    mit = [x for x in k if os.path.isdir(os.path.join(x, "claude-code-sessions"))]
    # ponytail: mehrere Kandidaten (Installer gewechselt) → der zuletzt geänderte Session-Ordner ist der aktive
    return max(mit, key=lambda x: os.stat(os.path.join(x, "claude-code-sessions")).st_mtime) if mit else k[0]


def url_oeffnen(url):
    """Öffnet eine claude://-Adresse in der Desktop-App. Gibt None oder eine Fehlermeldung zurück."""
    if WIN:
        try:
            os.startfile(url)  # ponytail: Windows-Gegenstück zu open; nutzt das registrierte Protokoll claude://
        except OSError as e:
            return f"Öffnen fehlgeschlagen: {e}"
        return None
    r = subprocess.run(["/usr/bin/open", url], capture_output=True, text=True, timeout=10)
    return None if r.returncode == 0 else (r.stderr or "open fehlgeschlagen").strip()


def log(*a):
    print(*a, file=sys.stderr, flush=True)


DIAG = os.path.join(HOME, ".dispatchd", "finder-diagnose.jsonl")
DIAG_AN = True  # Selbsttest schaltet aus: seine absichtlichen Fehler gehören nicht ins Protokoll


def diag(art, **daten):
    """Fehlerprotokoll für das Dispatchd-Werkzeug diagnose: Umgebung beim Start und jeder Werkzeug-Fehler.
    Keine Session-Titel, keine Auftragstexte, keine Zugangsdaten. Höchstens 200 Zeilen."""
    if not DIAG_AN:
        return
    import time
    try:
        os.makedirs(os.path.dirname(DIAG), exist_ok=True)
        z = []
        if os.path.exists(DIAG):
            with open(DIAG, encoding="utf-8") as f:
                z = f.read().splitlines()[-199:]
        z.append(json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "v": VERSION, "art": art, **daten}, ensure_ascii=False))
        with open(DIAG, "w", encoding="utf-8") as f:
            f.write("\n".join(z) + "\n")
    except OSError:
        pass  # ponytail: Protokoll darf den Helfer nie stören


def rechner():
    """Anzeigename dieses Rechners, z. B. "MacBook Pro" oder "Mac mini"."""
    # ComputerName bleibt stabil; der Hostname wechselt je nach Netz (Mac, Mac.localdomain, MacBook-Pro).
    import socket
    if sys.platform == "darwin":
        try:
            n = subprocess.run(["/usr/sbin/scutil", "--get", "ComputerName"], capture_output=True, text=True, timeout=5).stdout.strip()
            if n:
                return n
        except (OSError, subprocess.SubprocessError):
            pass
    return socket.gethostname().removesuffix(".local").removesuffix(".localdomain").replace("-", " ")


def session_oeffnen(args):
    # ponytail: Artefakte dürfen claude://-Links nicht öffnen, `open` von außen schon
    i = args.get("id")
    fern = isinstance(i, str) and bool(FERN_ID.fullmatch(i))
    if not fern and (not isinstance(i, str) or not SESSION_ID.fullmatch(i)):
        return {"ok": False, "fehler": "id muss local_<uuid> oder session_<id> sein"}, True
    import glob
    if not fern and not session_dateien(i):
        # Session-IDs gelten pro Rechner. Ohne Eintrag hier liegt sie woanders.
        return {"ok": False, "fehler": "nicht_auf_diesem_rechner"}, True
    fehler = url_oeffnen(f"claude://claude.ai/epitaxy/{i}")
    if fehler:
        return {"ok": False, "fehler": fehler}, True
    return {"ok": True, "id": i}, False


def session_starten(args):
    # ponytail: claude://code/new öffnet nur einen Entwurf. Gesendet wird erst per Klick in der App.
    from urllib.parse import urlencode
    a = args.get("auftrag")
    if not isinstance(a, str) or not a.strip() or len(a) > 8000:
        return {"ok": False, "fehler": "auftrag muss Text mit 1 bis 8000 Zeichen sein"}, True
    ordner = os.path.join(HOME, "Code")
    q = {"q": a.strip()}
    if os.path.isdir(ordner):
        q["folder"] = ordner
    fehler = url_oeffnen("claude://code/new?" + urlencode(q))
    if fehler:
        return {"ok": False, "fehler": fehler}, True
    return {"ok": True}, False


SESS = os.path.join(app_ordner(), "claude-code-sessions")
TRANS = os.path.join(HOME, ".claude/projects")
OFFEN = re.compile(r"DEINE SCHRITTE[\s\S]*?\[ \]|❓")
WARTEN_TAGE = 3  # deckt ein Wochenende ab
_offen_cache = {}  # (cli, edge) -> bool; ponytail: wächst pro Turn um einen Eintrag, Neustart leert


def _letzte_antwort_offen(cli, edge):
    """True, wenn die letzte Antwort offene Schritte [ ] oder eine ❓-Frage enthält. Liest nur das Dateiende."""
    k = (cli, edge)
    if k in _offen_cache:
        return _offen_cache[k]
    import glob
    g = glob.glob(os.path.join(TRANS, "*", f"{cli}.jsonl")) if re.fullmatch(r"[0-9a-f-]{36}", cli or "") else []
    r = False
    if g:
        with open(g[0], "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - 400_000))
            for zeile in reversed(fh.read().decode("utf8", "ignore").splitlines()):
                try:
                    m = json.loads(zeile)
                except ValueError:
                    continue
                if m.get("type") != "assistant":
                    continue
                t = "".join(c.get("text", "") for c in m.get("message", {}).get("content", []) if isinstance(c, dict) and c.get("type") == "text")
                if t.strip():
                    r = bool(OFFEN.search(t[-3000:]))
                    break
    _offen_cache[k] = r
    return r


def session_dateien(muster="local_*"):
    """Session-Dateien der App. Unter Windows bleiben sie teils als .json.tmp liegen (anthropics/claude-code#58678).
    Je Session gilt die zuletzt geänderte Datei."""
    import glob
    beste = {}
    for f in glob.glob(os.path.join(SESS, "*", "*", muster + ".json")) + glob.glob(os.path.join(SESS, "*", "*", muster + ".json.tmp")):
        k = os.path.basename(f).split(".json")[0]
        try:
            t = os.stat(f).st_mtime
        except OSError:
            continue
        if k not in beste or t > beste[k][0]:
            beste[k] = (t, f)
    return [f for _, f in beste.values()]


def sessions_live(args):
    """Status aller aktiven Sessions der letzten 30 Tage aus dem Speicher der Desktop-App. Gibt keinen Text aus Transkripten zurück.
    s: run = Turn läuft · wait = fertig, letzte Antwort hat offene Schritte oder ❓, letzte Antwort jünger als WARTEN_TAGE · idle = sonst."""
    import glob
    import time
    jetzt, liste, kaputt = time.time(), [], []
    for f in session_dateien():
        try:
            if jetzt - os.stat(f).st_mtime > 30 * 86400:
                continue
            with open(f, encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError) as ex:
            kaputt.append(f"{type(ex).__name__}: {ex}"[:200])
            continue
        i = d.get("sessionId", "")
        if d.get("isArchived") or not SESSION_ID.fullmatch(i):
            continue
        o, e = d.get("turnOpenAt"), d.get("lastTurnEdgeAt")
        if not e and not o:
            continue  # Felder fehlen: Status unbekannt, nicht raten
        e = e or 0
        # Die App setzt lastTurnEdgeAt auch mitten im Turn (Nachricht während der Arbeit); dann ist latestUserFrameAt neuer.
        # Schutz: nur mit Aktivität in den letzten 10 min, sonst zählt ein abgebrochener alter Turn ewig als „läuft“.
        aktiv = jetzt * 1000 - (d.get("lastActivityAt") or 0) < 600_000
        if aktiv and ((o or 0) > e or (d.get("latestUserFrameAt") or 0) > e):
            s = "run"
        # ponytail: Lesen allein erledigt nichts. Offene Schritte warten bis zur Antwort, aber nur, solange die Session
        # höchstens WARTEN_TAGE nach der letzten Antwort. Ein bloßer Blick (Fokus) holt alte Sessions nicht zurück.
        elif jetzt * 1000 - e < WARTEN_TAGE * 86_400_000 and not d.get("scheduledTaskId") and _letzte_antwort_offen(d.get("lastAssistantCliSessionId") or d.get("cliSessionId"), e):
            s = "wait"
        else:
            s = "idle"
        x = {"id": i, "t": str(d.get("title") or "")[:120], "s": s, "e": e, "rt": bool(d.get("scheduledTaskId"))}
        # Rohdaten: Ab finder 11 entscheidet die Seite selbst über run/wait/idle. Regeländerungen brauchen dann keinen App-Neustart.
        # ponytail: „of“ (letzte Antwort offen) nur für Antworten jünger als 14 Tage, sonst false. Länger warten kann die Seite nicht.
        x.update(o=o or 0, la=d.get("lastActivityAt") or 0, lu=d.get("latestUserFrameAt") or 0,
                 of=bool(jetzt * 1000 - e < 14 * 86_400_000 and _letzte_antwort_offen(d.get("lastAssistantCliSessionId") or d.get("cliSessionId"), e)))
        # Remote-Control-Adresse: claude.ai/code/<rc>. Damit öffnet ein anderer Rechner die Session per Fernsteuerung.
        b = [z for z in (d.get("bridgeSessionIds") or []) if isinstance(z, str) and re.fullmatch(r"session_[A-Za-z0-9]{10,64}", z)]
        if b:
            x["rc"] = b[-1]
        liste.append(x)
    global _kaputt_zuletzt
    if len(kaputt) != _kaputt_zuletzt:  # ponytail: nur bei Änderung, sonst schreibt jede Abfrage eine Zeile
        _kaputt_zuletzt = len(kaputt)
        if kaputt:
            diag("sessions_lesefehler", anzahl=len(kaputt), beispiel=kaputt[0], ordner=SESS)
    return {"ok": True, "at": int(jetzt * 1000), "host": rechner(), "list": liste}, False


_kaputt_zuletzt = 0


# Verwaltung für die Leitstand-Seite: ruft das Dispatchd-Werkzeug admin mit einem eigenen Zugang auf.
# Grund: die Desktop-App lädt den claude.ai-Konnektor für Artefakte nicht (Präfix „dispatch“ reserviert, Verbinden hängt).
# Zugang ~/.dispatchd/verwaltung.json (0600): base, client_id, client_secret, refresh; access und bis werden nachgetragen.
# Widerruf: Server-Token-Familie widerrufen oder Datei löschen.
VERWALTUNG = os.path.join(HOME, ".dispatchd", "verwaltung.json")


def _post(url, daten, kopf):
    import urllib.request
    with urllib.request.urlopen(urllib.request.Request(url, data=daten, headers=kopf, method="POST"), timeout=20) as r:
        return {k.lower(): v for k, v in r.headers.items()}, r.read().decode()


def _zugang():
    import time
    from urllib.parse import urlencode
    with open(VERWALTUNG, encoding="utf-8") as f:
        z = json.load(f)
    if z.get("access") and z.get("bis", 0) > time.time() + 60:
        return z
    _, body = _post(z["base"] + "/token", urlencode({"grant_type": "refresh_token", "refresh_token": z["refresh"],
                    "client_id": z["client_id"], "client_secret": z["client_secret"]}).encode(),
                    {"Content-Type": "application/x-www-form-urlencoded"})
    t = json.loads(body)
    z.update(access=t["access_token"], refresh=t.get("refresh_token") or z["refresh"], bis=time.time() + int(t.get("expires_in", 3600)))
    neu = VERWALTUNG + ".neu"
    with os.fdopen(os.open(neu, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        json.dump(z, f)
    os.replace(neu, VERWALTUNG)  # ponytail: ein Rechner, ein Zugang; zwei Rechner mit derselben Datei zerschießen sich die Rotation
    return z


def _rpc(z, sid, methode, params, i):
    kopf = {"Authorization": "Bearer " + z["access"], "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18"}
    if sid:
        kopf["Mcp-Session-Id"] = sid
    msg = {"jsonrpc": "2.0", "method": methode, "params": params, **({"id": i} if i is not None else {})}
    h, body = _post(z["base"] + "/agent", json.dumps(msg).encode(), kopf)
    if i is None:
        return sid, None
    daten = [zl[5:] for zl in body.splitlines() if zl.startswith("data:")]
    return sid or h.get("mcp-session-id"), json.loads(daten[-1] if daten else body)


def verwaltung(args):
    import urllib.error
    aktion = args.get("action", "overview")
    if aktion not in ("overview", "add", "invite", "active", "diagnose"):
        return {"ok": False, "error": "action: overview, add, invite, active oder diagnose"}, True
    a = {"action": aktion, "kz": str(args.get("kz") or "")[:8], "name": str(args.get("name") or "")[:80], "active": bool(args.get("active", True))}
    if not os.path.exists(VERWALTUNG):
        return {"ok": False, "error": "Auf diesem Rechner fehlt der Verwaltungs-Zugang (~/.dispatchd/verwaltung.json)."}, True
    try:
        z = _zugang()
        sid, _ = _rpc(z, None, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                               "clientInfo": {"name": "finder-verwaltung", "version": VERSION}}, 1)
        _rpc(z, sid, "notifications/initialized", {}, None)
        _, r = _rpc(z, sid, "tools/call", {"name": "admin", "arguments": a}, 2)
    except urllib.error.HTTPError as e:
        return {"ok": False, "error": "Zugang abgelaufen oder widerrufen. Neuen Verwaltungs-Zugang einrichten." if e.code in (400, 401) else f"Server antwortet {e.code}."}, True
    except (OSError, ValueError, KeyError) as e:
        return {"ok": False, "error": f"Server nicht erreichbar: {e}"[:200]}, True
    res = r.get("result") or {}
    text = "".join(c.get("text", "") for c in res.get("content") or [])
    if "error" in r or res.get("isError"):
        return {"ok": False, "error": (text or str(r.get("error"))).removeprefix("Error executing tool admin: ")[:300]}, True
    return json.loads(text), False


TOOLS = {
    "session_oeffnen": {
        "fn": session_oeffnen,
        "def": {
            "name": "session_oeffnen",
            "description": "Öffnet eine Claude-Code-Session in der Claude-Desktop-App. Nur IDs der Form local_<uuid>.",
            "inputSchema": {"type": "object", "properties": {"id": {"type": "string", "description": "Session-ID local_<uuid>"}}, "required": ["id"]},
            "outputSchema": {"type": "object", "properties": {"ok": {"type": "boolean"}, "id": {"type": "string"}, "fehler": {"type": "string"}}, "required": ["ok"]},
            "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        },
    },
    "session_starten": {
        "fn": session_starten,
        "def": {
            "name": "session_starten",
            "description": "Öffnet eine neue Claude-Code-Session als Entwurf mit dem Auftrag im Eingabefeld (Ordner ~/Code). Startet nichts von selbst: gesendet wird erst per Klick in der App.",
            "inputSchema": {"type": "object", "properties": {"auftrag": {"type": "string", "description": "Auftragstext, max. 8000 Zeichen"}}, "required": ["auftrag"]},
            "outputSchema": {"type": "object", "properties": {"ok": {"type": "boolean"}, "fehler": {"type": "string"}}, "required": ["ok"]},
            "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
        },
    },
    "verwaltung": {
        "fn": verwaltung,
        "def": {
            "name": "verwaltung",
            "description": "Verwaltung der Dispatchd-Personen für die Leitstand-Seite (nur Admin, mit eigenem Zugang dieses Rechners). action overview, add (kz, name), invite (kz), active (kz, active), diagnose (Fehlerberichte der Kollegen).",
            "inputSchema": {"type": "object", "properties": {"action": {"type": "string", "enum": ["overview", "add", "invite", "active", "diagnose"]}, "kz": {"type": "string"}, "name": {"type": "string"}, "active": {"type": "boolean"}}},
            "outputSchema": {"type": "object", "properties": {"ok": {"type": "boolean"}, "error": {"type": "string"}, "people": {"type": "array"}, "link": {"type": "string"}}, "required": ["ok"]},
            "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True},
        },
    },
    "sessions_live": {
        "fn": sessions_live,
        "def": {
            "name": "sessions_live",
            "description": "Live-Status der Claude-Code-Sessions der letzten 30 Tage (läuft / wartet / ruht) aus dem lokalen Speicher der Desktop-App. Nur lesend, keine Transkript-Texte.",
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {"ok": {"type": "boolean"}, "at": {"type": "number"}, "list": {"type": "array"}}, "required": ["ok"]},
            "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        },
    },
}


def ok(i, r):
    return {"jsonrpc": "2.0", "id": i, "result": r}


def antwort(msg):
    methode, params, hat_id = msg.get("method"), msg.get("params") or {}, "id" in msg
    i = msg.get("id")
    fehler = lambda c, m: {"jsonrpc": "2.0", "id": i, "error": {"code": c, "message": m}}
    if methode == "initialize":
        return ok(i, {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                      "capabilities": {"tools": {}},
                      "serverInfo": {"name": "finder", "version": VERSION}})
    if methode == "ping":
        return ok(i, {})
    if methode == "tools/list":
        return ok(i, {"tools": [t["def"] for t in TOOLS.values()]})
    if methode == "tools/call":
        name = params.get("name")
        if name not in TOOLS:
            return fehler(-32602, f"Unbekanntes Tool: {name}")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            return fehler(-32602, "arguments muss ein Objekt sein")
        try:
            obj, ist_fehler = TOOLS[name]["fn"](args)
        except Exception as e:  # ponytail: Sammel-Catch, damit der Server nie stirbt
            import traceback
            log("Tool-Fehler:", repr(e))
            diag("ausnahme", tool=name, fehler=repr(e)[:300], stelle=traceback.format_exc().strip().splitlines()[-3:])
            obj, ist_fehler = {"ok": False, "fehler": f"interner Fehler: {e}"}, True
        else:
            if ist_fehler and obj.get("fehler") != "nicht_auf_diesem_rechner":
                diag("werkzeugfehler", tool=name, fehler=str(obj.get("fehler") or obj.get("error"))[:300])
        return ok(i, {"content": [{"type": "text", "text": json.dumps(obj, ensure_ascii=False)}],
                      "structuredContent": obj, "isError": ist_fehler})
    if not hat_id:
        return None
    return fehler(-32601, f"Methode nicht gefunden: {methode}")


def umgebung():
    import glob
    import platform
    return {"system": platform.platform(), "python": sys.version.split()[0], "python_pfad": sys.executable,
            "app_ordner": app_ordner(), "sessions_ordner_da": os.path.isdir(SESS),
            "session_dateien": len(session_dateien()), "tmp_dateien": len(glob.glob(os.path.join(SESS, "*", "*", "local_*.json.tmp"))),
            "transkripte_da": os.path.isdir(TRANS), "verwaltung_zugang": os.path.exists(VERWALTUNG)}


def server():
    log(f"finder {VERSION} bereit")
    diag("start", **umgebung())
    for zeile in sys.stdin:
        zeile = zeile.strip()
        if not zeile:
            continue
        try:
            msg = json.loads(zeile)
            if not isinstance(msg, dict):
                raise ValueError("kein Objekt")
        except ValueError:
            print(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}), flush=True)
            continue
        a = antwort(msg)
        if a is not None:
            print(json.dumps(a, ensure_ascii=False), flush=True)


def selbsttest():
    global DIAG_AN
    DIAG_AN = False
    f = []

    def pruefe(name, bed):
        print(("OK    " if bed else "FEHLER") + " " + name)
        if not bed:
            f.append(name)

    for name, i in {"leer": "", "kein String": 5, "Schema-Trick": "local_x;rm -rf ~", "fremde URL": "https://evil.example", "zu lang": "local_ceebfb73-e132-429e-b544-8b75a9c842e8x"}.items():
        pruefe(f"session_oeffnen lehnt ab: {name}", session_oeffnen({"id": i})[1] is True)

    anfragen = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "session_oeffnen", "arguments": {"id": "https://evil.example"}}},
    ]
    r = subprocess.run([sys.executable, os.path.abspath(__file__)], input="\n".join(map(json.dumps, anfragen)) + "\n",
                       capture_output=True, text=True, encoding="utf-8", timeout=10)
    a = {x["id"]: x for x in map(json.loads, r.stdout.splitlines())}
    pruefe("Handshake: 3 Antworten", len(a) == 3)
    pruefe("initialize", a[1]["result"]["serverInfo"]["name"] == "finder")
    t = a[2]["result"]["tools"]
    pruefe("tools/list: vier Tools, nur verwaltung schreibt", sorted(x["name"] for x in t) == ["session_oeffnen", "session_starten", "sessions_live", "verwaltung"] and all(x["annotations"]["readOnlyHint"] is (x["name"] != "verwaltung") for x in t))
    pruefe("verwaltung: falsche action → Fehler ohne Netz", verwaltung({"action": "drop"}) == ({"ok": False, "error": "action: overview, add, invite, active oder diagnose"}, True))
    r, err = sessions_live({})
    pruefe("sessions_live liefert Liste", r["ok"] and not err and isinstance(r["list"], list))
    pruefe("sessions_live: nur erlaubte Felder und Status", all({"id", "t", "s", "e", "rt", "o", "la", "lu", "of"} <= set(x) <= {"id", "t", "s", "e", "rt", "rc", "o", "la", "lu", "of"} and x["s"] in ("run", "wait", "idle") for x in r["list"]))
    pruefe("sessions_live: Rechnername", isinstance(r.get("host"), str) and r["host"] and not r["host"].endswith(".local"))
    pruefe("sessions_live: geplante Läufe warten nie", not any(x["rt"] and x["s"] == "wait" for x in r["list"]))
    pruefe("fremde URL über tools/call → isError, kein open", a[3]["result"]["isError"] is True)
    pruefe("session_starten: leerer Auftrag → Fehler, kein open", session_starten({"auftrag": "  "})[0].get("ok") is False)
    pruefe("session_starten: zu lang → Fehler, kein open", session_starten({"auftrag": "x" * 8001})[0].get("ok") is False)
    pruefe("session_oeffnen: kaputte Fern-ID → Fehler, kein open", session_oeffnen({"id": "session_abc;open -a Calculator"})[0].get("ok") is False)
    pruefe("session_oeffnen: fremde ID → nicht_auf_diesem_rechner", session_oeffnen({"id": "local_00000000-0000-0000-0000-000000000000"})[0].get("fehler") == "nicht_auf_diesem_rechner")
    print("SELBSTTEST " + ("BESTANDEN" if not f else f"FEHLGESCHLAGEN: {len(f)}"))
    return 1 if f else 0


if __name__ == "__main__":
    for strom in (sys.stdin, sys.stdout, sys.stderr):
        strom.reconfigure(encoding="utf-8")
    if "--selbsttest" in sys.argv:
        sys.exit(selbsttest())
    server()
