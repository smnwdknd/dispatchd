"""Baut die Dashboard-Seite für die Claude-App (Artefakt) aus denselben Dateien wie die Webseite.

    python deploy/build_artifact.py <ausgabe.html> [Connector-Name] [de|en]

Dritter Parameter: Sprache der Seite (Standard de). In en kommt static/en.js dazu, die Hinweise
des Adapters sind englisch, und <html lang> wird per Skript gesetzt (ein Artefakt kann das Attribut nicht setzen).

Unterschiede zur Webseite: alles in einer Datei, Schriften über Google Fonts (die Artefakt-Umgebung
lässt keine eigenen Schriftdateien zu), Daten über den Connector statt über /api, keine Verwaltung.
Veröffentlichen mit capabilities {"mcp": {"servers": [{"server": "<Connector-Name>", "tools": ["dashboard", "respond"]}]}}.
"""
import json
import re
import sys
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1] / "server"
STATIC = SERVER / "dispatchd" / "static"
sys.path.insert(0, str(SERVER))  # i18n.index_html fills brand, language and texts of the page
FONTS = ("https://fonts.googleapis.com/css2?family=Archivo:wdth,wght@62..125,100..900"
         "&family=Inter+Tight:wght@100..900&family=JetBrains+Mono:wght@100..800"
         "&family=Source+Serif+4:ital,opsz,wght@1,8..60,200..900&display=swap")

EXTRA_CSS = """
/* Artefakt: Seitenrand hält die Systemleisten frei, die Kopfleiste klebt unter der oberen Leiste */
.bar-in, main, .foot p { padding-left: max(16px, env(safe-area-inset-left, 0px)); padding-right: max(16px, env(safe-area-inset-right, 0px)); }
@media (min-width: 721px) { .bar-in, main, .foot p { padding-left: max(24px, env(safe-area-inset-left, 0px)); padding-right: max(24px, env(safe-area-inset-right, 0px)); } }
.bar { top: env(safe-area-inset-top, 0px); }
body::before { content: ""; position: fixed; inset: 0 0 auto; height: env(safe-area-inset-top, 0px); z-index: 30; background: var(--bg, Canvas); }
"""

ADAPTER = r"""
(function () {
  var SERVER = %(server)s;
  var ready = null;
  function fail(status, message) { return { status: status, message: message }; }
  var NAME = '„' + SERVER + '“';
  var ALLOW = 'Der Zugriff auf den Connector ' + NAME + ' ist für diese Seite nicht erlaubt. Erlaube ihn im Berechtigungs-Menü des Artefakts und lade die Seite neu.';
  var ADD = 'Der Connector ' + NAME + ' ist in deinem Claude nicht verbunden. Verbinde ihn in den Connector-Einstellungen von claude.ai und lade die Seite neu.';
  var HINTS = {
    cancelled: ALLOW, not_granted: ALLOW, not_in_manifest: ALLOW, approval_required: ALLOW,
    server_not_connected: ADD, server_not_found: ADD,
    needs_reauth: 'Die Anmeldung des Connectors ' + NAME + ' ist abgelaufen. Verbinde ihn in den Connector-Einstellungen von claude.ai neu.',
    selection_required: 'In deinem Claude gibt es mehrere Connectoren mit dem Namen ' + NAME + '. Wähle einen aus, wenn Claude danach fragt, und lade die Seite neu.',
    blocked_by_policy: 'Eine Regel deiner Organisation sperrt den Connector ' + NAME + ' für diese Seite.',
    server_unavailable: SERVER + ' antwortet gerade nicht. Versuch es gleich noch einmal.'
  };
  function mcp() {
    if (!ready) ready = (window.claude && window.claude.use) ? window.claude.use('mcp') : Promise.resolve(null);
    return ready;
  }
  async function call(tool, args) {
    var m = await mcp();
    if (!m) throw fail(503, 'Diese Ansicht darf keine Connectoren nutzen. Öffne die Seite in Claude mit deinem eigenen Konto und erlaube den Zugriff auf ' + NAME + '. (Code: mcp_nicht_verfügbar)');
    var r;
    try { r = await m.callTool(SERVER, tool, args || {}); }
    catch (e) {
      var c = (e && e.code) || 'unbekannt';
      if (c === 'tool_error') throw fail(400, (e && e.message) || null);
      // Jeder Code hat eine eigene Abhilfe. Der Code steht immer dabei, damit die Ursache sichtbar ist.
      var hint = HINTS[c] || ((e && e.message) || 'Abruf fehlgeschlagen.');
      var err = fail(c === 'server_unavailable' ? 502 : 503, hint + ' (Code: ' + c + ')');
      err.retryable = !!(e && e.retryable);
      throw err;
    }
    var p = r && r.payload;
    if (p == null && r && r.content && r.content[0] && typeof r.content[0].text === 'string') {
      try { p = JSON.parse(r.content[0].text); } catch (_) { p = r.content[0].text; }
    }
    return p;
  }
  window.DISPATCHD_API = {
    state: async function () {
      var s;
      try { s = await call('dashboard'); }
      catch (e) {
        if (!e || !e.retryable) throw e;
        await new Promise(function (ok) { setTimeout(ok, 600 + Math.random() * 600); });
        s = await call('dashboard');
      }
      if (s && s.result && !s.me) s = s.result;
      if (!s || typeof s !== 'object' || !s.me) throw fail(500, 'Die Antwort enthält keine Daten.');
      return s;
    },
    respond: async function (id, accept, reason) {
      var p = await call('respond', { proposal_id: String(id), accept: !!accept, reason: reason || '' });
      return { ok: true, message: typeof p === 'string' ? p : ((p && p.result) || 'Gespeichert.') };
    }
  };
})();
"""

# English hints of the adapter: (German text, English text), applied to ADAPTER one by one.
ADAPTER_EN = [
    ("'„' + SERVER + '“'", "'\u201c' + SERVER + '\u201d'"),
    ("'Der Zugriff auf den Connector ' + NAME + ' ist für diese Seite nicht erlaubt. Erlaube ihn im Berechtigungs-Menü des Artefakts und lade die Seite neu.'",
     "'This page is not allowed to use the connector ' + NAME + '. Allow it in the permissions menu of the artifact and reload the page.'"),
    ("'Der Connector ' + NAME + ' ist in deinem Claude nicht verbunden. Verbinde ihn in den Connector-Einstellungen von claude.ai und lade die Seite neu.'",
     "'The connector ' + NAME + ' is not connected in your Claude. Connect it in the connector settings of claude.ai and reload the page.'"),
    ("'Die Anmeldung des Connectors ' + NAME + ' ist abgelaufen. Verbinde ihn in den Connector-Einstellungen von claude.ai neu.'",
     "'The sign-in of the connector ' + NAME + ' has expired. Connect it again in the connector settings of claude.ai.'"),
    ("'In deinem Claude gibt es mehrere Connectoren mit dem Namen ' + NAME + '. Wähle einen aus, wenn Claude danach fragt, und lade die Seite neu.'",
     "'Your Claude has several connectors named ' + NAME + '. Choose one when Claude asks, and reload the page.'"),
    ("'Eine Regel deiner Organisation sperrt den Connector ' + NAME + ' für diese Seite.'",
     "'A rule of your organization blocks the connector ' + NAME + ' for this page.'"),
    ("SERVER + ' antwortet gerade nicht. Versuch es gleich noch einmal.'",
     "SERVER + ' is not answering right now. Try again in a moment.'"),
    ("'Diese Ansicht darf keine Connectoren nutzen. Öffne die Seite in Claude mit deinem eigenen Konto und erlaube den Zugriff auf ' + NAME + '. (Code: mcp_nicht_verfügbar)'",
     "'This view may not use connectors. Open the page in Claude with your own account and allow access to ' + NAME + '. (Code: mcp_not_available)'"),
    ("'unbekannt'", "'unknown'"),
    ("'Abruf fehlgeschlagen.'", "'The request failed.'"),
    ("'Die Antwort enthält keine Daten.'", "'The answer contains no data.'"),
    ("'Gespeichert.'", "'Saved.'"),
]


def build(server: str = "Dispatchd", language: str = "de") -> str:
    from dispatchd import i18n
    before = i18n.lang()
    i18n.use(language)
    try:
        index = i18n.index_html(server)  # brand, language and texts filled in: no placeholder is left
    finally:
        i18n.use(before)
    body = index[index.index("<body>") + 6:index.index("</body>")]
    body = re.sub(r"<script[^>]*></script>\s*", "", body)  # app.js (and en.js) come below, inline
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    css = re.sub(r"@font-face\s*\{[^}]*\}\s*", "", css)  # Schriften kommen von Google Fonts
    assert "url(" not in css, "app.css verweist noch auf Dateien"
    theme = (STATIC / "theme.js").read_text(encoding="utf-8")
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    for name, code in (("theme.js", theme), ("app.js", app)):
        assert "</script" not in code.lower(), f"{name} enthält ein schließendes Script-Tag"
    adapter = ADAPTER % {"server": json.dumps(server, ensure_ascii=False)}
    english = ""
    if language == "en":
        for de, en in ADAPTER_EN:
            assert adapter.count(de) == 1, de
            adapter = adapter.replace(de, en)
        catalog = (STATIC / "en.js").read_text(encoding="utf-8")
        assert "</script" not in catalog.lower(), "en.js enthält ein schließendes Script-Tag"
        english = f"<script>document.documentElement.lang='en';\n{catalog}</script>\n"
    return (
        f"<title>{server}</title>\n"
        '<meta name="claude:viewport-fit-sides" content="cover">\n'
        f'<link rel="stylesheet" href="{FONTS}">\n'
        f"<script>{theme}</script>\n"
        f"<style>\n{css}\n{EXTRA_CSS}</style>\n"
        f"{body.strip()}\n"
        f"<script>{adapter}</script>\n"
        f"{english}"
        f"<script>{app}</script>\n"
    )


if __name__ == "__main__":
    out = Path(sys.argv[1])
    out.parent.mkdir(parents=True, exist_ok=True)
    lang = sys.argv[3] if len(sys.argv) > 3 else "de"
    if lang not in ("de", "en"):
        sys.exit("language must be de or en")
    html = build(sys.argv[2] if len(sys.argv) > 2 else "Dispatchd", lang)
    out.write_text(html, encoding="utf-8")
    print(f"{out} ({len(html) // 1024} KB)")
