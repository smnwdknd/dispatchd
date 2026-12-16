#!/usr/bin/env python3
"""Trägt den Helfer `finder` in die Config der Claude-Desktop-App ein (macOS und Windows).

Kopiert finder_relay.py nach ~/.dispatchd/ (fester Ort, der Plugin-Ordner wechselt mit jeder Version) und setzt
mcpServers.finder in claude_desktop_config.json. Vorher Sicherung *.bak-<Zeit>. Bricht ab, wenn die App läuft:
sie überschreibt die Datei sonst beim Beenden.
Aufruf (im Terminal, App ganz beendet):  python3 finder_eintragen.py      (Windows: python finder_eintragen.py)
Probe ohne Schreiben:                    python3 finder_eintragen.py --probe [--config PFAD]
"""
import glob, json, os, shutil, subprocess, sys, time

WIN = sys.platform == "win32"
hier = os.path.dirname(os.path.abspath(__file__))
ziel = os.path.expanduser(os.path.join("~", ".dispatchd", "finder_relay.py"))


def config_pfad():
    """macOS: ~/Library/Application Support/Claude. Windows: %APPDATA%\\Claude (.exe-Installer); die Store-Version (MSIX)
    liest eine umgeleitete Kopie unter %LOCALAPPDATA% (anthropics/claude-code#26073). Gibt es mehrere, gilt die jüngste."""
    if not WIN:
        return os.path.expanduser("~/Library/Application Support/Claude/claude_desktop_config.json")
    roaming = os.environ.get("APPDATA") or os.path.expanduser(r"~\AppData\Roaming")
    lokal = os.environ.get("LOCALAPPDATA") or os.path.expanduser(r"~\AppData\Local")
    name = "claude_desktop_config.json"
    k = [os.path.join(roaming, "Claude", name)] \
        + glob.glob(os.path.join(lokal, "Packages", "Claude_*", "LocalCache", "Roaming", "Claude", name)) \
        + glob.glob(os.path.join(lokal, "Claude-Data", "claude_*", name))
    da = [x for x in k if os.path.exists(x)]
    return max(da, key=os.path.getmtime) if da else k[0]


def app_laeuft():
    if WIN:
        # Claude Code (CLI) heißt auch claude.exe, liegt aber unter ~\.local\bin: nur die App zählt.
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "Get-Process claude -ErrorAction SilentlyContinue | ForEach-Object { $_.Path }"],
                           capture_output=True, text=True)
        return any(z.strip() and "\\.local\\" not in z.lower() for z in r.stdout.splitlines())
    # ponytail: ps statt pgrep, pgrep fand die laufende App im Test nicht
    return any(z.strip().endswith(".app/Contents/MacOS/Claude") for z in
               subprocess.run(["/bin/ps", "-axo", "comm"], capture_output=True, text=True).stdout.splitlines())


def python_befehl():
    """Voller Pfad zum laufenden Python. Die App startet Helfer ohne Shell und ohne den PATH des Terminals."""
    if WIN and "WindowsApps" in sys.executable:
        sys.exit("FEHLER: Das ist der Store-Platzhalter für Python, kein echtes Python. Installiere Python mit\n"
                 "  winget install -e --id Python.Python.3.12\n"
                 "und starte das Skript in einem neuen Terminal noch einmal.")
    return sys.executable if WIN else "/usr/bin/python3"


def main():
    if sys.platform not in ("darwin", "win32"):
        sys.exit("FEHLER: Der Helfer finder läuft nur auf macOS und Windows.")
    config = sys.argv[sys.argv.index("--config") + 1] if "--config" in sys.argv else config_pfad()
    probe = "--probe" in sys.argv
    laeuft = app_laeuft()
    if not probe and laeuft:
        sys.exit("FEHLER: Die Claude-App läuft. Beende sie ganz (macOS: ⌘Q; Windows: Rechtsklick auf das Claude-Symbol "
                 "unten rechts in der Taskleiste → Beenden) und starte das Skript dann noch einmal.")

    d = json.load(open(config, encoding="utf-8")) if os.path.exists(config) else {}
    alt = d.get("mcpServers", {}).get("finder")
    neu = {"command": python_befehl(), "args": [ziel]}
    if alt and alt != neu:
        sys.exit(f"FEHLER: Es gibt schon einen anderen Eintrag finder ({alt.get('command')} {alt.get('args')}). Nichts geändert.")
    d.setdefault("mcpServers", {})["finder"] = neu

    if probe:
        print(json.dumps({"config": config, "finder": neu, "schon_da": alt == neu, "app_laeuft": laeuft}, ensure_ascii=False, indent=1))
        return
    os.makedirs(os.path.dirname(ziel), exist_ok=True)
    os.makedirs(os.path.dirname(config), exist_ok=True)
    shutil.copyfile(os.path.join(hier, "finder_relay.py"), ziel)
    if os.path.exists(config):
        shutil.copy2(config, f"{config}.bak-{time.strftime('%Y%m%d-%H%M%S')}")
    with open(config + ".tmp", "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
    os.replace(config + ".tmp", config)
    r = subprocess.run([neu["command"], ziel, "--selbsttest"], capture_output=True, text=True, encoding="utf-8")
    print(r.stdout.strip().splitlines()[-1] if r.stdout else r.stderr)
    print(f"OK: finder eingetragen in {config}. Starte die Claude-App jetzt neu.")


if __name__ == "__main__":
    for strom in (sys.stdout, sys.stderr):
        strom.reconfigure(encoding="utf-8")
    main()
