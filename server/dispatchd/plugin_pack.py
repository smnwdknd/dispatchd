"""Liefert das Claude-Code-Plugin dieser Instanz aus: marketplace.json und ein Zip-Archiv.

Die Vorlage liegt in dispatchd/plugin/. Das Archiv ist deterministisch (feste Zeitstempel),
damit die Prüfsumme stabil bleibt, solange sich weder Vorlage noch Adresse ändern."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from dispatchd import __version__
from dispatchd.config import Config

NAME = "dispatchd"  # Kennung von Marketplace, Plugin und MCP-Server; nicht die Marke
TEMPLATE = Path(__file__).parent / "plugin"


def build(config: Config) -> tuple[bytes, str]:
    # Die Hooks sprechen den MCP-Server an, den das Plugin selbst mitbringt (plugin:<name>:<name>).
    # Der Name ist in CLI und Desktop-App gleich. Der claude.ai-Connector heißt in der CLI
    # "claude.ai <Name>", in der Desktop-App aber anders, und taugt deshalb nicht als Ziel.
    values = {"{{PLUGIN_NAME}}": NAME, "{{BRAND_NAME}}": config.brand_name,
              "{{BASE_URL}}": config.base_url, "{{VERSION}}": __version__}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(p for p in TEMPLATE.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
            text = f.read_text(encoding="utf-8")
            for k, v in values.items():
                text = text.replace(k, v)
            info = zipfile.ZipInfo(f.relative_to(TEMPLATE).as_posix(), date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, text.encode("utf-8"))
    data = buf.getvalue()
    return data, hashlib.sha256(data).hexdigest()


def managed_settings(config: Config) -> dict:
    """Der Eintrag für die verwalteten Einstellungen der Organisation."""
    return {
        "extraKnownMarketplaces": {
            NAME: {"source": {"source": "url", "url": f"{config.base_url}/plugin/marketplace.json"},
                   "autoUpdate": True}
        },
        "enabledPlugins": {f"{NAME}@{NAME}": True},
    }


def setup_prompt(config: Config) -> str:
    """Text, den Claude Code beim Kollegen ausführt: Plugin installieren, Auto-Update, Anmeldung.
    ponytail: Anmeldung per `script` (Pseudo-Terminal) nur auf macOS/Linux geprüft; sonst /mcp von Hand."""
    m = f"{config.base_url}/plugin/marketplace.json"
    return (
        f"Richte {config.brand_name} für mich ein. Führe die Schritte selbst aus und frag nur, wenn etwas fehlschlägt.\n"
        f"1. claude plugin marketplace add {m}\n"
        f"2. claude plugin marketplace update {NAME}\n"
        f"3. claude plugin install {NAME}@{NAME}\n"
        f"4. claude plugin update {NAME}@{NAME}\n"
        "   Meldet ein Befehl „already“, ist das in Ordnung.\n"
        f"5. Automatische Updates: Ergänze in ~/.claude/settings.json unter \"extraKnownMarketplaces\" → \"{NAME}\" "
        "den Eintrag \"autoUpdate\": true. Ändere sonst nichts an der Datei.\n"
        f"6. Anmeldung: Auf macOS oder Linux starte im Hintergrund `script -q /dev/null claude mcp login plugin:{NAME}:{NAME}`. "
        f"Sag mir dann: „Im Browser öffnet sich {config.brand_name}. Klicke dort auf Verbinden.“ Warte, bis der Befehl fertig ist. "
        f"Auf Windows oder wenn das nicht klappt: Sag mir, ich soll /mcp tippen, plugin:{NAME}:{NAME} wählen und Authenticate klicken.\n"
        f"7. Prüfe mit `claude mcp list`, dass bei plugin:{NAME}:{NAME} „Connected“ steht.\n"
        f"8. Sag mir zum Schluss in einem Satz: Neue Sitzung starten, dann ist {config.brand_name} aktiv.\n"
        f"Schlägt ein Schritt fehl: Frag mich, ob du einen Fehlerbericht an die Admins schicken darfst. Bei Ja nutze nach "
        f"der Anmeldung das Tool diagnose von {config.brand_name} (Betriebssystem, Claude-Version, Schritt, Fehlermeldung). "
        "Nie Zugangsdaten mitschicken."
    )


def install(mcp: MCPServer, config: Config) -> None:
    data, sha = build(config)
    archive = f"/plugin/{NAME}-{__version__}.zip"
    catalog = {
        "name": NAME,
        "owner": {"name": config.brand_name},
        "description": f"{config.brand_name}: team workspace for Claude",
        "plugins": [{
            "name": NAME,
            "description": "Reports finished work, delivers proposals from colleagues, keeps roadmaps current.",
            "source": {"source": "archive", "url": config.base_url + archive, "sha256": sha},
        }],
    }

    @mcp.custom_route("/plugin/marketplace.json", methods=["GET"])
    async def marketplace(_: Request) -> JSONResponse:
        return JSONResponse(catalog, headers={"Cache-Control": "max-age=60"})

    @mcp.custom_route(archive, methods=["GET"])
    async def plugin_zip(_: Request) -> Response:
        return Response(data, media_type="application/zip", headers={"Cache-Control": "max-age=60"})


if __name__ == "__main__":  # python -m dispatchd.plugin_pack: Einstellungen zum Kopieren
    print(json.dumps(managed_settings(Config.from_env()), indent=2))
