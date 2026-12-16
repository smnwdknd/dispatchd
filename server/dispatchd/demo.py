"""Demo-Ablage für Tests und Vorführungen: ein lokales bare-Repository mit zwei Beispielprojekten.
Enthält keine echten Daten."""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

TEMPLATE = """---
projekt: <Name>
mitglieder: []
status: aktiv
angelegt: JJJJ-MM-TT
---

# <Name>

## Ziel

## Stand

## Offen

## Entscheidungen
"""


def _project(title: str, members: str, open_items: list[str]) -> str:
    items = "".join(f"- [ ] {x}\n" for x in open_items)
    return (f"---\nprojekt: {title}\nmitglieder: [{members}]\nstatus: aktiv\nangelegt: 2026-11-12\n---\n\n"
            f"# {title}\n\n## Ziel\nBeispielprojekt für den Probebetrieb.\n\n## Stand\nAngelegt.\n\n"
            f"## Offen\n{items}\n## Entscheidungen\n- 2026-11-12: Probebetrieb mit Beispieldaten.\n")


def make_demo_repo(path: str) -> str:
    origin = Path(path)
    if origin.exists():
        return str(origin)

    def git(*args: str, cwd: Path) -> None:
        subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, timeout=60)

    origin.parent.mkdir(parents=True, exist_ok=True)
    git("init", "--quiet", "--bare", "-b", "main", str(origin), cwd=origin.parent)
    with tempfile.TemporaryDirectory() as tmp:
        seed = Path(tmp)
        git("init", "--quiet", "-b", "main", ".", cwd=seed)
        files = {
            "projekte/_vorlage/roadmap.md": TEMPLATE,
            "projekte/CD/probe-eins/roadmap.md": _project("Probe eins", "CD", ["Ersten Bericht senden"]),
            "projekte/AB-CD/probe-gemeinsam/roadmap.md": _project("Probe gemeinsam", "CD, AB",
                                                                  ["Vorschlag hin und zurück testen"]),
        }
        for rel, text in files.items():
            f = seed / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text, encoding="utf-8")
        git("add", "-A", cwd=seed)
        git("-c", "user.name=dispatchd", "-c", "user.email=dispatchd@localhost", "commit", "--quiet", "-m",
            "Demo-Ablage", cwd=seed)
        git("push", "--quiet", str(origin), "main", cwd=seed)
    return str(origin)
