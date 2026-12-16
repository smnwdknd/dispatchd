#!/usr/bin/env python3
"""Meldet diesen Rechner für die Team-Projekte im Leitstand an (macOS und Windows, nur Standardbibliothek).

Öffnet die Anmeldeseite des Servers im Browser (OAuth mit PKCE, Rückweg nur über 127.0.0.1) und legt den Zugang nach
~/.dispatchd/verwaltung.json (nur für den Nutzer lesbar). Der Zugang hat genau die Rechte der angemeldeten Person.
Kein Token erscheint in der Ausgabe. Widerruf: das Gerät auf der Webseite abmelden oder die Datei löschen.
Aufruf:  python3 team_anmelden.py https://dispatchd.example.com [--neu]
"""
import base64, hashlib, http.server, json, os, secrets, sys, time, urllib.request, webbrowser
from urllib.parse import parse_qs, urlencode, urlsplit

ZIEL = os.path.join(os.path.expanduser("~"), ".dispatchd", "verwaltung.json")
WARTEN = 300  # Sekunden bis zum Abbruch


def _post(url, daten, typ):
    r = urllib.request.Request(url, daten, {"Content-Type": typ, "User-Agent": "dispatchd-finder"})
    with urllib.request.urlopen(r, timeout=20) as a:
        return json.loads(a.read())


def speichern(zugang):
    os.makedirs(os.path.dirname(ZIEL), mode=0o700, exist_ok=True)
    with os.fdopen(os.open(ZIEL + ".neu", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        json.dump(zugang, f)
    os.replace(ZIEL + ".neu", ZIEL)


def anmelden(base, warten=WARTEN):
    antwort, state = {}, secrets.token_urlsafe(24)

    class Rueckweg(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            u = urlsplit(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            echt = u.path == "/callback" and secrets.compare_digest(q.get("state", "").encode(), state.encode())
            if echt:
                antwort.update(q)
            self.send_response(200 if echt else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(("Antwort erhalten. Du kannst diesen Tab schließen." if echt else "Ungültige Anfrage.").encode())

        def log_message(self, *a):  # die Adresse enthält den Code: nie protokollieren
            pass

    with http.server.HTTPServer(("127.0.0.1", 0), Rueckweg) as s:
        s.timeout = 1
        zurueck = f"http://127.0.0.1:{s.server_port}/callback"
        c = _post(base + "/register", json.dumps({
            "client_name": "Leitstand (Helfer finder)", "redirect_uris": [zurueck],
            "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
            "token_endpoint_auth_method": "client_secret_post"}).encode(), "application/json")
        geheim = secrets.token_urlsafe(48)
        url = base + "/authorize?" + urlencode({
            "response_type": "code", "client_id": c["client_id"], "redirect_uri": zurueck, "state": state, "scope": "dispatchd",
            "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(geheim.encode()).digest()).rstrip(b"=").decode(),
            "code_challenge_method": "S256", "resource": base + "/agent"})
        print("Die Anmeldeseite öffnet sich im Browser. Falls nicht, öffne diese Adresse selbst:\n" + url, flush=True)
        webbrowser.open(url)
        ende = time.time() + warten
        while not antwort and time.time() < ende:
            s.handle_request()
    if "code" not in antwort:
        sys.exit("FEHLER: " + ("Die Anmeldung wurde abgelehnt." if antwort else "Keine Anmeldung innerhalb der Wartezeit.") + " Nichts geändert.")
    t = _post(base + "/token", urlencode({
        "grant_type": "authorization_code", "code": antwort["code"], "redirect_uri": zurueck, "client_id": c["client_id"],
        "client_secret": c["client_secret"], "code_verifier": geheim}).encode(), "application/x-www-form-urlencoded")
    speichern({"base": base, "client_id": c["client_id"], "client_secret": c["client_secret"], "refresh": t["refresh_token"],
               "access": t["access_token"], "bis": time.time() + int(t.get("expires_in", 3600))})


def main():
    args = [a for a in sys.argv[1:] if a != "--neu"]
    u = urlsplit(args[0]) if len(args) == 1 else None
    if not u or not u.hostname or not (u.scheme == "https" or u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost")):
        sys.exit("FEHLER: Aufruf mit der Server-Adresse: python3 team_anmelden.py https://… [--neu]")
    if os.path.exists(ZIEL) and "--neu" not in sys.argv:
        sys.exit("Dieser Rechner ist schon angemeldet. Nichts geändert. Neu anmelden: mit --neu starten.")
    try:
        anmelden(args[0].rstrip("/"))
    except (OSError, ValueError, KeyError) as e:
        sys.exit(f"FEHLER: Server-Anmeldung fehlgeschlagen ({type(e).__name__}). Nichts geändert.")
    print("OK: Dieser Rechner ist für die Team-Projekte angemeldet. Lade den Leitstand neu.")


if __name__ == "__main__":
    for strom in (sys.stdout, sys.stderr):
        strom.reconfigure(encoding="utf-8")
    main()
