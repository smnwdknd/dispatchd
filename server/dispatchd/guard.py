"""Vertraulichkeits-Guard: prüft Texte vor dem Speichern. Treffertexte werden nie zurückgegeben."""
import re

# Schlüsselpräfixe sind case-sensitiv, daher getrennt prüfen
KEY_PREFIX = re.compile(r"(?<![A-Za-z0-9])(?:acs[sa]?_|ghp_|github_pat_|sk-[A-Za-z0-9]|AKIA[0-9A-Z]{8})")
SECRET_WORD = re.compile(r"BEGIN [A-Z ]*PRIVATE KEY|\b(?:password|passwort|token|secret)\s*[=:]\s*\S+", re.I)
PARAM = re.compile(r"(?<![\w.,])\d+(?:[.,]\d+)?\s?(?:°\s?C|°|[µμ]m|mm/s|m/min|mbar|bar|%|nm|rpm)(?!\w)")

MESSAGES = {
    "de": {
        "secret": "Der Text enthält etwas, das wie ein Zugangsschlüssel oder Passwort aussieht. Bitte ohne solche Angaben neu formulieren.",
        "blocklist": "Der Text nennt einen Namen, der nicht in Berichte darf. Bitte allgemein formulieren, etwa „ein Partner“.",
        "param": "Der Text enthält Messwerte oder Prozessparameter mit Einheit. Bitte ohne Zahlenwerte neu formulieren.",
        "too_long": "Mindestens ein Eintrag ist zu lang. Bitte kürzer fassen.",
        "too_many": "Es sind zu viele Einträge. Bitte auf die wichtigsten beschränken.",
    },
    "en": {
        "secret": "The text contains what looks like a credential. Please rephrase without it.",
        "blocklist": "The text names someone who must not appear in reports. Please generalize.",
        "param": "The text contains values with units. Please rephrase without numbers.",
        "too_long": "At least one entry is too long. Please shorten it.",
        "too_many": "There are too many entries. Please keep the most important ones.",
    },
}


def _blocklist_regex(words) -> re.Pattern | None:
    parts = [r"\s+".join(re.escape(w) for w in b.split()) for b in (x.strip() for x in words) if b.strip()]
    if not parts:
        return None
    return re.compile(r"(?<!\w)(?:" + "|".join(parts) + r")(?!\w)", re.I)


def check(texts: list[str], blocklist: list[str] = (), params: bool = False,
          max_len: int = 300, max_items: int = 12) -> list[dict]:
    bl = _blocklist_regex(blocklist)
    out = []
    if len(texts) > max_items:
        out.append({"rule": "too_many", "index": max_items})
    for i, t in enumerate(texts):
        if KEY_PREFIX.search(t) or SECRET_WORD.search(t):
            out.append({"rule": "secret", "index": i})
        if bl and bl.search(t):
            out.append({"rule": "blocklist", "index": i})
        if params and PARAM.search(t):
            out.append({"rule": "param", "index": i})
        if len(t) > max_len:
            out.append({"rule": "too_long", "index": i})
    return out


def message(violations: list[dict], lang: str = "de") -> str:
    msgs = MESSAGES.get(lang, MESSAGES["de"])
    rules = []
    for v in violations:
        if v["rule"] not in rules:
            rules.append(v["rule"])
    return " ".join(msgs[r] for r in rules)
