"""team_anmelden.py gegen einen kleinen Test-Server: Rückweg vom Browser, falscher state, Rechte der Datei."""
import http.server
import importlib.util
import json
import stat
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

SKRIPT = Path(__file__).parents[1] / "dispatchd/plugin/skills/leitstand-einrichten/team_anmelden.py"


@pytest.fixture
def lauf(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("team_anmelden", SKRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    monkeypatch.setattr(m, "ZIEL", str(tmp_path / ".dispatchd" / "verwaltung.json"))
    gesehen = {}

    class Server(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"])).decode()
            gesehen[self.path] = body
            out = {"/register": {"client_id": "c", "client_secret": "cs"},
                   "/token": {"access_token": "a", "refresh_token": "r", "expires_in": 60}}[self.path]
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(out).encode())

        def log_message(self, *a):
            pass

    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield m, f"http://127.0.0.1:{s.server_port}", gesehen
    s.shutdown()


def _browser(monkeypatch, m, **aendern):
    def auf(url):
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        assert q["code_challenge_method"] == "S256" and q["redirect_uri"].startswith("http://127.0.0.1:")
        ziel = f"{q['redirect_uri']}?code=x&state={aendern.get('state', q['state'])}"

        def holen():
            try:
                urllib.request.urlopen(ziel).read()
            except urllib.error.HTTPError:
                pass
        threading.Thread(target=holen).start()
    monkeypatch.setattr(m.webbrowser, "open", auf)


def test_sign_in_stores_access(lauf, monkeypatch, capsys):
    m, base, gesehen = lauf
    _browser(monkeypatch, m)
    m.anmelden(base, warten=10)
    z = json.loads(Path(m.ZIEL).read_text())
    assert (z["base"], z["client_id"], z["refresh"], z["access"]) == (base, "c", "r", "a")
    assert "code_verifier=" in gesehen["/token"]
    if sys.platform != "win32":
        assert stat.S_IMODE(Path(m.ZIEL).stat().st_mode) == 0o600
    assert "cs" not in capsys.readouterr().out.split("client_id=")[0]


def test_wrong_state_is_refused(lauf, monkeypatch):
    m, base, gesehen = lauf
    _browser(monkeypatch, m, state="falsch")
    with pytest.raises(SystemExit):
        m.anmelden(base, warten=2)
    assert "/token" not in gesehen and not Path(m.ZIEL).exists()


@pytest.mark.parametrize("args", [[], ["http://example.com"], ["ftp://x"], ["https://a", "https://b"]])
def test_bad_address_is_refused(lauf, monkeypatch, args):
    m, _, _ = lauf
    monkeypatch.setattr(sys, "argv", ["team_anmelden.py", *args])
    with pytest.raises(SystemExit, match="FEHLER"):
        m.main()


def test_existing_access_is_kept(lauf, monkeypatch):
    m, base, _ = lauf
    m.speichern({"alt": 1})
    monkeypatch.setattr(sys, "argv", ["team_anmelden.py", base])
    with pytest.raises(SystemExit, match="schon angemeldet"):
        m.main()
    assert json.loads(Path(m.ZIEL).read_text()) == {"alt": 1}
