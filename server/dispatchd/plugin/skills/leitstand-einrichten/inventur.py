#!/usr/bin/env python3
"""Inventur für die Leitstand-Einrichtung. Nur lesend, nur Metadaten (Namen, Pfade, Datum, Frontmatter-Felder).
Aufruf: python3 inventur.py [--tage 60] [--sektionen sektionen.json] > inventur.json
sektionen.json = Ausgabe von list_sections (optional, sonst fehlt die Spalte).
Liest nie: Transkripte, Code, .env, Configs, Dateiinhalte außer dem Roadmap-Frontmatter.
Roadmaps im Firmen-Repo (Ordner mit team.md und projekte/) zählt sie nicht: Firmenprojekte kommen aus Dispatchd."""
import argparse, glob, json, os, re, subprocess, sys, time
from urllib.parse import urlsplit

HOME = os.path.expanduser("~")
for strom in (sys.stdout, sys.stderr):
    strom.reconfigure(encoding="utf-8")  # Windows nutzt sonst cp1252 und bricht bei Umlauten ab
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from finder_relay import session_dateien  # gleicher Datenordner wie der Helfer, auf macOS und Windows
ap = argparse.ArgumentParser()
ap.add_argument("--tage", type=int, default=60)
ap.add_argument("--sektionen")
ap.add_argument("--aus", help="JSON in diese Datei (UTF-8) statt auf stdout; nötig unter PowerShell 5.1")
a = ap.parse_args()
grenze = time.time() - a.tage * 86400
rel = lambda p: os.path.relpath(p, HOME)
iso = lambda t: time.strftime("%Y-%m-%d", time.localtime(t))
SKIP = {"node_modules", ".git", "Library", ".Trash", "venv", ".venv", "dist", "build", ".cache"}


def walk(root, tiefe):
    """os.walk mit Tiefengrenze und ohne Ballast-Ordner."""
    root = os.path.realpath(root)
    for d, dirs, files in os.walk(root):
        if d[len(root):].count(os.sep) >= tiefe:
            dirs[:] = []
        dirs[:] = [x for x in dirs if x not in SKIP and not x.startswith(".")]
        yield d, dirs, files


def firmen_repo(p):
    """True, wenn p in einem Firmen-Repo liegt (ein Elternordner hat team.md und projekte/)."""
    d = os.path.dirname(p)
    while d != os.path.dirname(d):
        if os.path.isfile(os.path.join(d, "team.md")) and os.path.isdir(os.path.join(d, "projekte")):
            return True
        d = os.path.dirname(d)
    return False


# 1 Sessions der Desktop-App (nur Kopf-Felder)
sessions = []
for f in session_dateien():
    try:
        d = json.load(open(f, encoding="utf-8"))
    except Exception:
        continue
    if not isinstance(d, dict) or not isinstance(d.get("lastActivityAt"), (int, float)):
        continue
    if d.get("isArchived") or d["lastActivityAt"] / 1000 < grenze:
        continue
    sessions.append({"t": d.get("title") or "", "cwd": rel(d.get("cwd") or HOME), "a": iso(d["lastActivityAt"] / 1000)})

# 2 Roadmaps (Obsidian-Vaults und Code-Ordner)
code_roots = [p for p in (f"{HOME}/Code", f"{HOME}/Projects", f"{HOME}/Developer", f"{HOME}/src") if os.path.isdir(p)]
vaults = sorted({os.path.dirname(p) for p in glob.glob(f"{HOME}/*/.obsidian") + glob.glob(f"{HOME}/*/*/.obsidian")})
roadmaps, gesehen = [], set()
for root in vaults + code_roots:
    for d, _, files in walk(root, 6):
        for n in files:
            if n.lower() != "roadmap.md":
                continue
            p = os.path.join(d, n)
            if firmen_repo(os.path.realpath(p)):  # auch über Symlinks aus dem Vault; fremde Kürzel-Ordner damit nie
                continue
            if os.path.realpath(p) in gesehen:  # Symlinks ins Firmen-Repo nur einmal
                continue
            gesehen.add(os.path.realpath(p))
            m = os.path.getmtime(p)
            txt = open(p, encoding="utf-8", errors="replace").read(20000)
            fm = dict(re.findall(r"^(projekt|firma|status|stand|ai-act):\s*(.+)$", txt.split("\n---", 1)[0], re.M))
            roadmaps.append({"pfad": rel(p), "ordner": os.path.basename(d), "geaendert": iso(m), "aktuell": m >= grenze,
                             **fm})  # ponytail: kein „next“ hier, offene Schritte enthalten oft Befehle und Adressen

# 3 Git-Repos (Name, letzter Commit, Remote-Host ohne Zugangsdaten)
repos = []
for root in code_roots:
    for d, dirs, _ in walk(root, 4):
        if not os.path.isdir(os.path.join(d, ".git")):
            continue
        dirs[:] = []
        git = lambda *x: subprocess.run(["git", "-C", d, *x], capture_output=True, text=True, timeout=10).stdout.strip()
        last = git("log", "-1", "--format=%ct")
        url = git("remote", "get-url", "origin")
        host = urlsplit(url).hostname if "://" in url else (url.split("@")[-1].split(":")[0] if url else "")
        repos.append({"pfad": rel(d), "name": os.path.basename(d), "commit": iso(int(last)) if last else "",
                      "aktuell": bool(last) and int(last) >= grenze, "remote": host or ""})

# 4 Cloud-Ordner (nur Ordnernamen, Tiefe 2, geändert im Zeitraum)
cloud = []
for root in glob.glob(f"{HOME}/Library/CloudStorage/*") + glob.glob(f"{HOME}/Nextcloud*"):
    if not os.path.isdir(root) or "sicherung" in root.lower() or "ausgelagert" in root.lower():
        continue
    for d, dirs, _ in walk(root, 2):
        if d != os.path.realpath(root) and os.path.getmtime(d) >= grenze:
            cloud.append({"pfad": rel(d), "geaendert": iso(os.path.getmtime(d))})

out = {"stand": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "tage": a.tage, "sessions": sessions, "roadmaps": roadmaps,
       "repos": repos, "cloud": cloud}
if a.sektionen:
    out["sektionen"] = json.load(open(a.sektionen, encoding="utf-8"))

# Gate: keine Secrets in der Ausgabe
roh = json.dumps(out, ensure_ascii=False)
treffer = re.findall(r"(?i)(?:api[_-]?key|token|passw|secret)[^\"]{0,40}", roh)
treffer = [t for t in treffer if not re.match(r"(?i)token(s)?\b", t)]  # Wort "Token" in Titeln ist erlaubt
if re.search(r"sk-ant-|ghp_|xox[bp]-|AKIA[0-9A-Z]{12}", roh):
    sys.exit("FEHLER: Ausgabe enthält ein Schlüsselmuster. Abbruch, nichts geschrieben.")
out["hinweise"] = treffer[:20]
if a.aus:
    with open(a.aus, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
else:
    json.dump(out, sys.stdout, ensure_ascii=False, indent=1)
print(f"\nInventur: {len(sessions)} Sessions, {len(roadmaps)} Roadmaps, {len(repos)} Repos, {len(cloud)} Cloud-Ordner", file=sys.stderr)
