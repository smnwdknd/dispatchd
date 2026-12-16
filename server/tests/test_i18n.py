"""Both languages are complete, and English instances read and write English roadmaps."""
import ast
import json
import re
from pathlib import Path

import pytest

from dispatchd import i18n, roadmap

SRC = Path(i18n.__file__).parent
FIELDS = re.compile(r"\{(\w+)\}")
GERMAN = re.compile(r"[äöüßÄÖÜ„]|\b(?:nicht|keine?|und|oder|der|die|das|den|ist|sind|wird|für|mit|von|noch|bitte|dein|du)\b", re.I)
# German on purpose: search words for both languages, parser tokens and the German half of two-language tables.
ALLOWED = {"guard.py", "i18n.py"}


@pytest.fixture
def english():
    i18n.use("en")
    yield
    i18n.use("de")


def js_catalog() -> dict[str, str]:
    text = (SRC / "static" / "en.js").read_text(encoding="utf-8")
    return json.loads(re.sub(r",\s*}$", "}", text[text.index("{"):].rstrip().rstrip(";")))


def literals(node):
    """String constants in the first argument(s) of tr/trn, also behind a conditional expression."""
    return [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


@pytest.mark.parametrize("path", sorted(SRC.glob("*.py")), ids=lambda p: p.name)
def test_every_message_goes_through_the_catalog(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and n.body and isinstance(n.body[0], ast.Expr)}
    used, inside = set(), set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in ("tr", "trn"):
            for a in n.args:
                used |= {x for x in literals(a) if GERMAN.search(x)}
                inside |= {id(c) for c in ast.walk(a)}
    missing = [m for m in used if m not in i18n.EN]
    assert not missing, f"no English text for: {missing}"
    if path.name in ALLOWED:
        return
    loose = [(n.lineno, n.value) for n in ast.walk(tree)
             if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs and id(n) not in inside
             and GERMAN.search(n.value) and "i18n: ok" not in path.read_text(encoding="utf-8").splitlines()[n.lineno - 1]]
    assert not loose, f"German text outside tr(): {loose}"


@pytest.mark.parametrize("name,cat", [("server", i18n.EN), ("page", js_catalog())])
def test_translations_keep_the_placeholders(name, cat):
    for de, en in cat.items():
        assert en.strip() or not de.strip(), de
        assert set(FIELDS.findall(de)) == set(FIELDS.findall(en)), de
        assert not re.search(r"[äöüßÄÖÜ„]", en), en


def test_page_texts_are_in_the_catalog():
    js = re.sub(r"/\*.*?\*/|(?<!:)//[^\n]*", "", (SRC / "static" / "app.js").read_text(encoding="utf-8"), flags=re.S)
    strings = [m[1].replace("\\'", "'") for m in re.finditer(r"'((?:[^'\\\n]|\\.)*)'", js)]
    cat = js_catalog()
    missing = sorted({s for s in strings if GERMAN.search(s) and s not in cat})
    assert not missing, missing


def test_english_roadmap_round_trip(english):
    new, res = roadmap.apply("# Shop\n", [
        {"op": "open", "text": "Fix the login", "assignee": "AB", "by": "CD", "via": "claude", "due": "2026-12-24"},
        {"op": "open", "text": "Call the customer", "by": "AB", "via": "hand"},
        {"op": "decision", "text": "We use SQLite"}, {"op": "stand", "text": "Beta runs"}], "2026-12-16")
    assert all(r["ok"] for r in res)
    assert "## Open" in new and "## Decisions" in new and "## Status" in new and "Offen" not in new
    assert "(@AB, by CD, via Claude, due 2026-12-24, 2026-12-16)" in new
    new, _ = roadmap.apply(new, [{"op": "update", "id": res[0]["id"], "doing": True}], "2026-12-16")
    d = roadmap.parse(new)
    t = d["tasks"][0]
    assert (t["text"], t["assignee"], t["by"], t["via"], t["due"], t["doing"]) == (
        "Fix the login", "AB", "CD", "claude", "2026-12-24", True)
    assert (d["tasks"][1]["by"], d["tasks"][1]["via"]) == ("AB", "hand")
    assert d["decisions"][0]["text"] == "We use SQLite" and "Beta runs" in d["stand"]


def test_english_instance_reads_german_roadmaps(english):
    d = roadmap.parse("---\nprojekt: X\nmitglieder: [AB]\nstatus: aktiv\n---\n# X\n\n## Ziel\nLos\n\n## Offen\n"
                      "- [ ] Login (@AB, von CD, per Hand, bis 2026-12-24, läuft, 2026-12-01)\n")
    t = d["tasks"][0]
    assert (d["goal"], t["by"], t["via"], t["due"], t["doing"]) == ("Los", "CD", "hand", "2026-12-24", True)
    e = roadmap.parse("---\nproject: X\nmembers: [AB, CD]\nstatus: active\n---\n# X\n\n## Goal\nGo\n")
    assert e["frontmatter"]["mitglieder"] == ["AB", "CD"] and e["goal"] == "Go" and e["frontmatter"]["status"] == "aktiv"


def test_german_instance_is_unchanged():
    assert i18n.lang() == "de" and i18n.tr("Erledigt.") == "Erledigt."
    assert "goal" not in roadmap.parse("# X\n\n## Goal\nGo\n")["goal"].lower()
