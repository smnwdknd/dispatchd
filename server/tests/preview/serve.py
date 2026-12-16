"""Vorschau der Oberfläche ohne Anmeldung und ohne echte Daten: python tests/preview/serve.py [port]

Liefert dispatchd/static/ und feste Beispieldaten für /api/state und /api/admin.
Die Kopfzeile Content-Security-Policy ist dieselbe wie im echten Server."""
import json
import mimetypes
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "dispatchd" / "static"
HERE = Path(__file__).parent
CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; font-src 'self'; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


SHARED: dict[str, bool] = {"AB/testumgebung": False, "CD/rechnungen": True}
HIDDEN: dict[str, bool] = {}


def _state() -> dict:
    """Beispieldaten mit Sichtbarkeit wie im echten Server: Teamprojekt ab zwei Beteiligten."""
    st = json.loads((HERE / "state.json").read_text(encoding="utf-8"))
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
            html = (ROOT / "index.html").read_text(encoding="utf-8").replace("{{BRAND}}", "Dispatchd")
            return self._send(200, html.encode(), "text/html; charset=utf-8")
        if path == "/api/state":
            return self._send(200, json.dumps(_state(), ensure_ascii=False).encode(), "application/json")
        if path == "/api/admin":
            return self._send(200, (HERE / "admin.json").read_bytes(), "application/json")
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
            body = {"ok": True, "link": "https://dispatchd.example.org/join/BEISPIEL-EINMAL-LINK-nur-Vorschau"}
        elif self.path in ("/api/project/share", "/api/project/hide"):
            (SHARED if self.path.endswith("share") else HIDDEN).__setitem__(data.get("key"), bool(data.get("on")))
            body = {"ok": True, "message": "Gespeichert (Vorschau)."}
        elif self.path == "/api/respond":
            body = {"ok": True, "message": f"Vorschlag P{data.get('proposal_id')} " + ("angenommen. Die Aufgabe steht als t-demo1 in der Roadmap." if data.get("accept") else "abgelehnt.")}
        else:
            body = {"ok": True}
        self._send(200, json.dumps(body, ensure_ascii=False).encode(), "application/json")

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8911
    print(f"Vorschau: http://localhost:{port}/")
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
