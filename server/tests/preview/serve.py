"""Vorschau der Oberfläche ohne Anmeldung und ohne echte Daten: python tests/preview/serve.py [port] [de|en]

Liefert dispatchd/static/ und feste Beispieldaten für /api/state, /api/admin und /api/project.
Die Sprache (Standard de) bestimmt Seite, Beispieldaten und Antworten; englische Daten liegen in state.en.json und admin.en.json.
Die Kopfzeile Content-Security-Policy ist dieselbe wie im echten Server."""
import json
import mimetypes
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from dispatchd import i18n  # noqa: E402

ROOT = Path(__file__).resolve().parents[2] / "dispatchd" / "static"
HERE = Path(__file__).parent
CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; font-src 'self'; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


SHARED: dict[str, bool] = {"AB/testumgebung": False, "CD/rechnungen": True}
HIDDEN: dict[str, bool] = {}
EN = False
# Beispieltexte der Projektseite je Sprache (Phasen, Zustandswörter wie vom Server)
WORDS = {"de": {"phases": ("Aufbau", "Betrieb"), "run": "läuft", "wait": "wartet auf {names}"},
         "en": {"phases": ("Build", "Operations"), "run": "running", "wait": "waiting for {names}"}}


def _load(name: str) -> dict:
    stem, ext = name.rsplit(".", 1)
    return json.loads((HERE / (f"{stem}.en.{ext}" if EN else name)).read_text(encoding="utf-8"))


def _state() -> dict:
    """Beispieldaten mit Sichtbarkeit wie im echten Server: Teamprojekt ab zwei Beteiligten."""
    st = _load("state.json")
    me, out = st["me"]["kz"], []
    for p in st["projects"]:
        m = set(p.get("members") or []) | set(p["key"].split("/")[0].split("-"))
        owner = next(iter(m)) if len(m) == 1 else None
        if owner not in (None, me) and not SHARED.get(p["key"]):
            continue
        out.append({**p, "kind": "solo" if owner else "team", "owner": owner,
                    "shared": bool(SHARED.get(p["key"])), "hidden": bool(HIDDEN.get(p["key"]))})
    st["projects"] = out
    return st


def _detail(key: str) -> dict | None:
    """Projektseite aus den Beispieldaten: offene Aufgaben, erledigte aus dem Verlauf, Phasen, Lage."""
    st = _state()
    p = next((x for x in st["projects"] if x["key"] == key), None)
    if p is None:
        return None
    w = WORDS["en" if EN else "de"]
    me = st["me"]["kz"]
    mine = {t["ref"]: t for t in st["for_me"]["tasks"] + st["stuck"]}
    tasks = []
    for i, o in enumerate(p.get("open") or []):
        extra = {k: v for k, v in mine.get(o["ref"], {}).items() if k in ("due", "by")}
        tasks.append({"ref": o["ref"], "text": o["text"].split(". Fertig, wenn")[0].split(". Done when")[0], "done": False,
                      "doing": i == 0 and o.get("assignee") == me, "assignee": o.get("assignee"), "by": None, "via": None,
                      "due": None, "date": None, "phase": w["phases"][0 if i == 0 else 1], **extra})
    for i, e in enumerate(x for x in st["timeline"] if x["key"] == key and x["kind"] == "done"):
        tasks.append({"ref": f"t-done{i}", "text": e["text"], "done": True, "doing": False, "assignee": p["members"][0] if p["members"] else None,
                      "by": None, "via": None, "due": None, "date": e["time"][:10], "phase": w["phases"][0]})
    open_ = [t for t in tasks if not t["done"]]
    phases = [{"name": n, "open": sum(t["phase"] == n for t in open_), "done": sum(t["phase"] == n and t["done"] for t in tasks)} for n in w["phases"]]
    cur = next((i for i, ph in enumerate(phases) if ph["open"]), None)
    now = [t for t in open_ if cur is None or t["phase"] == phases[cur]["name"]] or open_
    short = lambda t: {k: t[k] for k in ("ref", "text", "assignee", "doing")}
    nxt = next((t for t in now if not t["doing"]), now[0] if now else None)
    running = [short(t) for t in open_ if t["doing"]]
    free = [short(t) for t in now if not t["assignee"] and t is not nxt]
    state = ({"word": p["status"], "tone": None} if p["status"] not in ("aktiv", "") else
             {"word": w["run"], "tone": "ok"})
    members = sorted(set(p.get("members") or []) | set(p["key"].split("/")[0].split("-")))
    return {"key": key, "title": p["title"], "status": p["status"], "kind": p["kind"], "owner": p["owner"], "shared": p["shared"],
            "hidden": p["hidden"], "members": members, "can_edit": me in members, "goal": p["goal"], "stand": p["stand"],
            "changed": p["changed"], "tasks": tasks, "phases": phases, "decisions": [p["decision"]] if p.get("decision") else [],
            "activity": [x for x in st["timeline"] if x["key"] == key],
            "proposals": [x for x in st["for_me"]["proposals"] + st["for_me"]["sent"] if x["project"] == key and x["status"] == "open"],
            "head": {"goal": p["goal"], "state": state,
                     "phase": {"index": cur + 1, "count": len(phases), "name": phases[cur]["name"]} if cur is not None else None,
                     "next": short(nxt) if nxt else None, "running": running[:8], "free": free[:5], "free_n": len(free)}}


class H(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/":
            return self._send(200, i18n.index_html("Dispatchd").encode(), "text/html; charset=utf-8")
        if path == "/api/state":
            return self._send(200, json.dumps(_state(), ensure_ascii=False).encode(), "application/json")
        if path == "/api/admin":
            return self._send(200, json.dumps(_load("admin.json"), ensure_ascii=False).encode(), "application/json")
        if path == "/api/project":
            from urllib.parse import parse_qs, urlsplit
            d = _detail(parse_qs(urlsplit(self.path).query).get("key", [""])[0])
            if d is None:
                msg = "This project does not exist." if EN else "Dieses Projekt gibt es nicht."
                return self._send(404, json.dumps({"message": msg}).encode(), "application/json")
            return self._send(200, json.dumps(d, ensure_ascii=False).encode(), "application/json")
        if path.startswith("/static/"):
            f = (ROOT / path[8:]).resolve()
            if ROOT in f.parents and f.is_file():
                ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
                return self._send(200, f.read_bytes(), ctype + ("; charset=utf-8" if ctype.startswith(("text/", "application/javascript", "image/svg")) else ""))
        self._send(404, b"Not found", "text/plain")

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        data = json.loads(self.rfile.read(n) or b"{}")
        if self.headers.get("x-csrf") != "demo-csrf":
            return self._send(403, b'{"error":"csrf"}', "application/json")
        if self.path == "/api/admin/invite":
            body = {"ok": True, "link": "https://dispatchd.example.org/join/" + ("EXAMPLE-ONE-TIME-LINK-preview-only" if EN else "BEISPIEL-EINMAL-LINK-nur-Vorschau")}
        elif self.path in ("/api/project/share", "/api/project/hide"):
            (SHARED if self.path.endswith("share") else HIDDEN).__setitem__(data.get("key"), bool(data.get("on")))
            body = {"ok": True, "message": "Saved (preview)." if EN else "Gespeichert (Vorschau)."}
        elif self.path == "/api/respond":
            pid, yes = data.get("proposal_id"), data.get("accept")
            msg = (f"Proposal P{pid} " + ("accepted. The task is in the roadmap as t-demo1." if yes else "declined.")) if EN else \
                (f"Vorschlag P{pid} " + ("angenommen. Die Aufgabe steht als t-demo1 in der Roadmap." if yes else "abgelehnt."))
            body = {"ok": True, "message": msg}
        elif self.path == "/api/task" and data.get("action") in ("start", "prompt"):
            body = {"ok": True, "prompt": ("Work on this task in the project: " if EN else "Arbeite in diesem Projekt an der Aufgabe: ") + str(data.get("ref"))}
        else:
            body = {"ok": True}
        self._send(200, json.dumps(body, ensure_ascii=False).encode(), "application/json")

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8911
    lang = sys.argv[2] if len(sys.argv) > 2 else "de"
    i18n.use(lang)
    EN = lang == "en"
    if EN:
        SHARED.clear()
        SHARED.update({"AB/test-environment": False, "CD/invoices": True})
    print(f"Vorschau: http://localhost:{port}/")
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
