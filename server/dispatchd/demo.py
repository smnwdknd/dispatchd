"""Demo-Ablage für Tests und Vorführungen: ein lokales bare-Repository mit zwei Beispielprojekten.
Enthält keine echten Daten."""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

from dispatchd import i18n, roadmap
from dispatchd.i18n import tr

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

TEMPLATE_EN = """---
project: <Name>
members: []
status: active
created: YYYY-MM-DD
---

# <Name>

## Goal

## Status

## Open

## Decisions
"""


def _project(title: str, members: str, open_items: list[str]) -> str:
    items = "".join(f"- [ ] {x}\n" for x in open_items)
    return (f"---\n{roadmap.field('projekt')}: {title}\n{roadmap.field('mitglieder')}: [{members}]\n"
            f"status: {tr('aktiv')}\n{roadmap.field('angelegt')}: 2026-11-12\n---\n\n"
            f"# {title}\n\n## {tr('Ziel')}\n{tr('Beispielprojekt für den Probebetrieb.')}\n\n"
            f"## {tr('Stand')}\n{tr('Angelegt.')}\n\n"
            f"## {tr('Offen')}\n{items}\n## {tr('Entscheidungen')}\n- 2026-11-12: {tr('Probebetrieb mit Beispieldaten.')}\n")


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
            "projekte/_vorlage/roadmap.md": TEMPLATE_EN if i18n.lang() == "en" else TEMPLATE,
            f"projekte/CD/{tr('probe-eins')}/roadmap.md": _project(tr("Probe eins"), "CD", [tr("Ersten Bericht senden")]),
            f"projekte/AB-CD/{tr('probe-gemeinsam')}/roadmap.md": _project(
                tr("Probe gemeinsam"), "CD, AB", [tr("Vorschlag hin und zurück testen")]),
        }
        for rel, text in files.items():
            f = seed / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text, encoding="utf-8")
        git("add", "-A", cwd=seed)
        git("-c", "user.name=dispatchd", "-c", "user.email=dispatchd@localhost", "commit", "--quiet", "-m",
            tr("Demo-Ablage"), cwd=seed)
        git("push", "--quiet", str(origin), "main", cwd=seed)
    return str(origin)
