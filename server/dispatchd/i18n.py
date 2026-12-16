"""Two languages. German is the source text in the code, English lives in locales/en/*.json.

    tr("Vorschlag P{pid} an {name} gesendet.", pid=3, name="Anna")

In German the text is used as it is, in English it is looked up. Missing entries fall back to German;
tests/test_i18n.py fails when one is missing. The web page works the same way with static/en.js.
ponytail: one language per process; use a ContextVar if one instance ever serves both."""

from __future__ import annotations

import json
from pathlib import Path

LANGS = ("de", "en")
HERE = Path(__file__).parent
EN: dict[str, str] = {}
for _f in sorted((HERE / "locales" / "en").glob("*.json")):
    EN.update(json.loads(_f.read_text(encoding="utf-8")))
_lang = "de"


def use(lang: str) -> None:
    global _lang
    if lang not in LANGS:
        raise ValueError("DISPATCHD_LANG must be de or en")
    _lang = lang


def lang() -> str:
    return _lang


def tr(text: str, /, **values) -> str:
    if _lang == "en":
        text = EN.get(text, text)
    return text.format(**values) if values else text


def trn(count: int, one: str, many: str, /, **values) -> str:
    """Singular or plural: trn(3, "1 Aufgabe", "{n} Aufgaben")."""
    return tr(one if count == 1 else many, n=count, **values)


def index_html(brand: str) -> str:
    """The web page with brand name and language filled in."""
    script = '<script src="static/en.js"></script>\n' if _lang == "en" else ""
    html = (HERE / "static" / "index.html").read_text(encoding="utf-8")
    for de in ("Zum Inhalt springen", "Bereiche", "Wird geladen"):
        html = html.replace(de, tr(de))
    return html.replace("{{BRAND}}", brand).replace("{{LANG}}", _lang).replace("{{I18N}}\n", script)
