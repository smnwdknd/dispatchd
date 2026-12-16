"""Roadmap.md lesen und gezielt ändern (reine Textfunktionen, kein I/O)."""
import hashlib
import re
from bisect import bisect_right
import secrets
import string

from dispatchd.i18n import lang, tr

DATE = r"\d{4}-\d{2}-\d{2}"
# Alle drei Muster laufen in linearer Zeit, auch bei sehr langen Leerzeichen-Folgen (Test: test_long_whitespace_is_fast).
TASK = re.compile(r"^(\s*)- \[( |x|X)\] ((?:[^\s]|\s++(?=\S))*?)(?:\s* \^(t-[a-z0-9]{5}))?\s*$")
DECISION = re.compile(rf"^\s*- ({DATE}):\s*+(.*\S)\s*$")
META_TAIL = re.compile(r"^(.*)\(([^()]*)\)$")
DISPATCHD_MARK = "<!-- dispatchd -->"
SECTIONS = {"stand": "Stand", "offen": "Offen", "entscheidungen": "Entscheidungen"}  # i18n: ok
# English instances also read and write English roadmaps. Inside the program the German names stay the keys.
EN_SECTIONS = {"status": "stand", "state": "stand", "open": "offen", "tasks": "aufgaben", "phases": "phasen",  # i18n: ok
               "decisions": "entscheidungen", "goal": "ziel"}  # i18n: ok
EN_FIELDS = {"project": "projekt", "members": "mitglieder", "owner": "verantwortlich", "created": "angelegt"}  # i18n: ok
EN_STATUS = {"active": "aktiv", "paused": "pausiert", "done": "fertig"}


def english() -> bool:
    return lang() == "en"


def field(de: str) -> str:
    """Name of a header field in the language of this instance."""
    return next((en for en, d in EN_FIELDS.items() if d == de), de) if english() else de


def new_id(existing: set[str]) -> str:
    alphabet = string.ascii_lowercase + string.digits
    while True:
        i = "t-" + "".join(secrets.choice(alphabet) for _ in range(5))
        if i not in existing:
            return i


def task_ref(body: str) -> str:
    """Stabiler Verweis auf eine Aufgabe ohne Kennung: h- plus 8 Hex-Zeichen aus dem Zeilentext."""
    return "h-" + hashlib.sha1(re.sub(r"\s+", " ", body).strip().encode("utf-8")).hexdigest()[:8]


def _short(text: str, n: int = 240) -> str:
    text = re.sub(r"\s+", " ", text.replace(DISPATCHD_MARK, "")).strip()
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def _split_meta(text: str):
    """Trennt eine Klammer am Ende ab, wenn alle Teile Metadaten sind."""
    out = {"assignee": None, "by": None, "via": None, "due": None, "date": None, "doing": False}
    m = META_TAIL.match(text)
    if not m:
        return text, out
    found = {}
    for part in (p.strip() for p in m.group(2).split(",")):
        if (x := re.fullmatch(r"@(\S+)", part)):
            found["assignee"] = x.group(1)
        elif part != "by hand" and (x := re.fullmatch(r"(?:von|by) (\S+)" if english() else r"von (\S+)", part)):  # i18n: ok
            found["by"] = x.group(1)
        elif part in ("per Claude", "per Hand"):  # Weg: aus einem Claude-Bericht oder von Hand eingegeben
            found["via"] = part[4:].lower()
        elif english() and part in ("via Claude", "by hand"):
            found["via"] = part[4:].lower() if part[0] == "v" else "hand"
        elif (x := re.fullmatch(rf"(?:bis|due) ({DATE})" if english() else rf"bis ({DATE})", part)):  # i18n: ok
            found["due"] = x.group(1)
        elif re.fullmatch(DATE, part):
            found["date"] = part
        elif part == "läuft" or (english() and part == "in progress"):  # i18n: ok
            found["doing"] = True
        else:
            return text, out
    out.update(found)
    return m.group(1).rstrip(), out


def _sections(lines: list[str]) -> dict[str, tuple[int, int]]:
    """Abschnittsname (klein) -> (Index der Überschrift, Index der nächsten Überschrift)."""
    heads = [(i, l[3:].strip().lower()) for i, l in enumerate(lines) if l.startswith("## ")]
    ends = [i for i, l in enumerate(lines) if l.startswith("# ") or l.startswith("## ")]
    out = {}
    for i, name in heads:
        if name in out:
            continue
        k = bisect_right(ends, i)
        nxt = ends[k] if k < len(ends) else len(lines)
        out[name] = (i, nxt)
    for name in list(out):  # „Stand — was passiert ist“ zählt als „stand“; ein exakter Name gewinnt
        out.setdefault(re.split(r"[\s—–:(,-]+", name)[0], out[name])
    if english():
        for en, de in EN_SECTIONS.items():
            if en in out:
                out.setdefault(de, out[en])
    return out


HOME = re.compile(r"^(/users/[^/]+|/home/[^/]+|[a-z]:/users/[^/]+)(?=/|$)")
PATH = re.compile(r"(~/[^\s`'\"),;]+|[A-Za-z]:[\\/][^\s`'\"),;]+|/Users/[^\s`'\"),;]+|/home/[^\s`'\"),;]+)")


def norm_path(p: str) -> str:
    """Pfad vergleichbar machen: klein, Schrägstrich vorwärts, Benutzerordner als ~, ohne Schluss-/."""
    p = HOME.sub("~", (p or "").strip().replace("\\", "/").lower())
    return re.sub(r"(/\.)?/*$", "", p)


HOME_DECL = re.compile(r"(?i)\b(master|repo|code|arbeitskopie|lokal[^:`]{0,20}|projekt)\s*:")  # i18n: ok


def path_hints(text: str) -> set[str]:
    """Ordner, die eine Roadmap als ihren Arbeitsort nennt („Code: ~/Code/…“, „master: D:/Projekte/…“).
    Nur Pfade hinter so einer Angabe; bloße Erwähnungen sind oft Verweise auf andere Projekte.
    Eine Datei zählt als ihr Ordner."""
    out = set()
    found = [x for line in text.splitlines() if (d := HOME_DECL.search(line))
             for x in PATH.findall(line[d.end():])]
    for m in found:
        p = norm_path(m)
        if re.search(r"\.[a-z0-9]{1,5}$", p.rsplit("/", 1)[-1]):
            p = p.rsplit("/", 1)[0]
        if p.count("/") >= 2:  # mindestens ~/Code/x oder d:/projekte/x
            out.add(p)
    return out


def parse(text: str) -> dict:
    fm, rest = {}, text
    m = re.match(r"^---\n(.*?)\n---\n?(.*)$", text, re.S)
    if m:
        rest = m.group(2)
        for z in m.group(1).splitlines():
            if ":" in z and not z.lstrip().startswith("#"):
                k, v = z.split(":", 1)
                fm[k.strip()] = v.strip()
    if english():
        for en, de in EN_FIELDS.items():
            if en in fm:
                fm.setdefault(de, fm[en])
        fm["status"] = EN_STATUS.get(str(fm.get("status", "")).lower(), fm.get("status", ""))
    fm["mitglieder"] = [s.strip() for s in str(fm.get("mitglieder", "")).strip("[]").split(",") if s.strip()]
    lines = rest.split("\n")
    # Titel und Status stehen in jeder Begrüßung: kurz halten, egal was im Repo steht
    title = next((l[2:].strip() for l in lines if l.startswith("# ")), "")[:120]
    fm["status"] = str(fm.get("status", ""))[:40]
    secs = _sections(lines)

    def para(*names):
        # tolerant: „Stand — was passiert ist“, „Zielbild“ … zählen auch; die genaue Überschrift gewinnt
        key = next((n for n in names if n in secs), None) or next(
            (k for k in secs for n in names if k.startswith(n)), None)
        if key is None:
            return ""
        a, b = secs[key]
        z = [l for l in lines[a + 1:b] if l.strip() and not l.startswith("#")]
        return _short(" ".join(l.lstrip("- ").strip() for l in z[:4]))

    tasks, phase, in_open = [], None, False
    for l in lines:
        if l.startswith("## ") or l.startswith("# "):
            phase, in_open = None, l.startswith("## ") and l[3:].strip().lower().startswith(
                ("offen", "aufgaben", "vorgehen", "phasen", "plan") + (("open", "tasks", "phases") if english() else ()))  # i18n: ok
        elif l.startswith("### "):  # Phase: Unterüberschrift über Aufgaben, nur unter „Offen“, „Vorgehen“ o. ä.
            name = l[4:].strip()  # beginnt sie mit einem Datum, ist es ein Protokolleintrag, keine Phase
            phase = None if not in_open or re.match(r"\**\d{4}-\d\d-\d\d|\**\d{1,2}\.\d{1,2}\.", name) \
                else _short(name, 80)
        elif (m := TASK.match(l)):
            body, meta = _split_meta(m.group(3))
            tasks.append({"id": m.group(4), "ref": m.group(4) or task_ref(m.group(3)),
                          "done": m.group(2) != " ", "text": body.strip(), **meta, "phase": phase})
    decisions = []
    if "entscheidungen" in secs:
        a, b = secs["entscheidungen"]
        decisions = [{"date": m.group(1), "text": m.group(2)} for l in lines[a + 1:b] if (m := DECISION.match(l))]
    decisions.reverse()  # bei gleichem Datum gilt die untere Zeile als die neuere
    decisions.sort(key=lambda d: d["date"], reverse=True)
    return {
        "frontmatter": fm, "title": title, "goal": para("ziel", "zielbild") or next(  # sonst eine Zeile „Ziel: …“, oft direkt unter dem Titel
            (_short(m.group(1)) for l in lines if (m := re.match((r"^\**(?:Ziel|Goal)" if english() else r"^\**Ziel") + r"\**\s*[:—–-]\s*\**\s*(.+)", l))), ""),
        "stand": para("stand"),
        "tasks": tasks, "decisions": decisions,
        "open_n": sum(not t["done"] for t in tasks), "done_n": sum(t["done"] for t in tasks),
    }


def _clean(text: str) -> str:
    t = re.sub(r"[\s\x00-\x1f\x7f]+", " ", str(text or "")).strip()
    t = t.replace("<!--", "").replace("-->", "")
    t = re.sub(r"\s*\^t-[a-z0-9]{5}$", "", t)
    t = re.sub(r"^(?:#+\s*|-\s*\[[ xX]?\]\s*)+", "", t)
    return t.strip()


def _insert_at_end(lines: list[str], name: str, new: str) -> None:
    a, b = _sections(lines)[name]
    last = a
    for i in range(a + 1, b):
        if lines[i].strip():
            last = i
    lines.insert(last + 1, new)


def _find(lines: list[str], ref: str) -> int | None:
    if ref.startswith("h-"):  # Aufgabe ohne Kennung: über den Zeilentext finden
        return next((i for i, l in enumerate(lines) if (m := TASK.match(l)) and not m.group(4)
                     and task_ref(m.group(3)) == ref), None)
    return next((i for i, l in enumerate(lines) if (m := TASK.match(l)) and m.group(4) == ref), None)


def _with_meta(text: str, meta: dict) -> str:
    """Aufgabentext plus Klammer in fester Reihenfolge: @wer, von wem, per Weg, bis wann, läuft, angelegt."""
    parts = []
    if meta.get("assignee"):
        parts.append("@" + meta["assignee"])
    if meta.get("by"):
        parts.append(tr("von {who}", who=meta["by"]))
    if meta.get("via") in ("claude", "hand"):
        parts.append(tr("per " + meta["via"].capitalize()))
    if meta.get("due"):
        parts.append(tr("bis {date}", date=meta["due"]))
    if meta.get("doing"):
        parts.append(tr("läuft"))
    if meta.get("date"):
        parts.append(meta["date"])
    return text + (f" ({', '.join(parts)})" if parts else "")


def apply(text: str, ops: list[dict], today: str) -> tuple[str, list[dict]]:
    had_nl = text.endswith("\n") or text == ""
    lines = text.split("\n")
    if text.endswith("\n"):
        lines.pop()
    if text == "":
        lines = []
    ids = {m.group(4) for l in lines if (m := TASK.match(l)) and m.group(4)}

    # Zuerst prüfen, welche Operationen gültig sind, und fehlende Abschnitte in fester Reihenfolge anlegen
    plan = []
    need = set()
    for op in ops:
        kind = op.get("op")
        txt = _clean(op.get("text")) if kind in ("done_new", "open", "decision", "stand") else ""
        if kind in ("done", "reopen", "update", "retext", "discard") and op.get("id"):
            if kind == "retext" and not _clean(op.get("text")):
                plan.append((op, False))
                continue
            if kind == "discard":
                need.add("entscheidungen")
            plan.append((op, None))
        elif kind == "goal" and _clean(op.get("text")):
            plan.append((op, _clean(op.get("text"))))
        elif kind in ("done_new", "open", "decision", "stand") and txt:
            plan.append((op, txt))
            need.add({"done_new": "offen", "open": "offen", "decision": "entscheidungen", "stand": "stand"}[kind])
        else:
            plan.append((op, False))
    for name in ("stand", "offen", "entscheidungen"):
        if name in need and name not in _sections(lines):
            if lines and lines[-1].strip():
                lines.append("")
            lines.append("## " + tr(SECTIONS[name]))

    results = []
    for op, txt in plan:
        kind = op.get("op")
        res = {"op": kind, "ok": True}
        if txt is False:
            res.update(ok=False, error="empty_text" if kind in ("done_new", "open", "decision", "stand") else
                       ("missing_id" if kind in ("done", "reopen", "update", "discard") else
                 "empty_text" if kind in ("retext", "goal") else "unknown_op"))
        elif kind == "goal":  # Ziel ersetzen; fehlt der Abschnitt, steht er unter dem Titel
            sec = _sections(lines)
            ab = sec.get("ziel") or sec.get("zielbild")
            if ab is None:
                h1 = next((i for i, l in enumerate(lines) if l.startswith("# ")), -1)
                lines[h1 + 1:h1 + 1] = ["", "## " + tr("Ziel"), txt]
            else:
                lines[ab[0] + 1:ab[1]] = [txt, ""]
        elif kind == "discard":  # Zeile fällt weg, die Entscheidung mit Grund bleibt
            idx = _find(lines, str(op["id"]))
            if idx is None:
                res.update(ok=False, error="unknown_id")
            else:
                gone = _split_meta(TASK.match(lines[idx]).group(3))[0].strip()
                del lines[idx]
                why = _clean(op.get("reason"))
                _insert_at_end(lines, "entscheidungen", f"- {today}: " + tr("Verworfen: „{text}“", text=gone)
                                + (". " + tr("Grund: {why}", why=why) if why else ""))
        elif kind in ("done", "reopen", "update", "retext"):
            ref = str(op["id"])
            idx = _find(lines, ref)
            if idx is None:
                res.update(ok=False, error="unknown_id")
            else:
                m = TASK.match(lines[idx])
                indent, box, body = m.group(1), m.group(2), m.group(3)
                if kind in ("done", "reopen"):  # erledigt oder wieder offen: "läuft" fällt weg
                    box = "x" if kind == "done" else " "
                    txt, meta = _split_meta(body)
                    if meta["doing"]:
                        meta["doing"] = False
                        body = _with_meta(txt.rstrip(), meta)
                elif kind == "retext":  # neuer Text, Klammer und Kennung bleiben
                    body = _with_meta(_clean(op.get("text")), _split_meta(body)[1])
                else:  # update: nur die genannten Felder ändern, alles andere bleibt
                    txt, meta = _split_meta(body)
                    if "assignee" in op:
                        meta["assignee"] = _clean(op.get("assignee")).lstrip("@") or None
                    if "due" in op:
                        d = _clean(op.get("due"))
                        meta["due"] = d if re.fullmatch(DATE, d) else None
                    if "doing" in op:
                        meta["doing"] = bool(op.get("doing"))
                    body = _with_meta(txt.rstrip(), meta)
                if ref.startswith("h-"):  # erste Änderung vergibt eine feste Kennung
                    ref = new_id(ids)
                    ids.add(ref)
                lines[idx] = f"{indent}- [{box}] {body} ^{ref}"
                res["id"] = ref
        elif kind in ("done_new", "open"):
            i = new_id(ids)
            ids.add(i)
            if kind == "done_new":
                row = f"- [x] {txt} ({today}) ^{i}"
            else:
                meta = []
                if (a := _clean(op.get("assignee"))):
                    meta.append("@" + a.lstrip("@"))
                if (b := _clean(op.get("by"))):
                    meta.append(tr("von {who}", who=b))
                if op.get("via") in ("claude", "hand"):
                    meta.append(tr("per " + op["via"].capitalize()))
                if (d := _clean(op.get("due"))):
                    meta.append(tr("bis {date}", date=d))
                if meta:
                    meta.append(today)
                row = f"- [ ] {txt}" + (f" ({', '.join(meta)})" if meta else "") + f" ^{i}"
            _insert_at_end(lines, "offen", row)
            res["id"] = i
        elif kind == "decision":
            _insert_at_end(lines, "entscheidungen", f"- {today}: {txt}")
        elif kind == "stand":
            a, b = _sections(lines)["stand"]
            for i in range(b - 1, a, -1):
                if DISPATCHD_MARK in lines[i]:
                    del lines[i]
            a = _sections(lines)["stand"][0]
            pos = a + 1
            while pos < len(lines) and not lines[pos].strip() and pos < _sections(lines)["stand"][1]:
                pos += 1
            lines.insert(pos, f"{today}: {txt} {DISPATCHD_MARK}")
        results.append(res)
    out = "\n".join(lines)
    if had_nl and lines:
        out += "\n"
    return out, results


PLACEHOLDERS = {"nächster schritt", "ein bis drei sätze.", "datum, was gilt jetzt.",  # i18n: ok
                "next step", "one to three sentences.", "date, what is true now."}  # aus projekte/_vorlage


def blank(d: dict) -> bool:
    """Roadmap frisch aus der Vorlage: keine echte Aufgabe, kein Ziel, kein Stand, keine Entscheidung.
    Nur so eine darf ein freigegebener Plan ersetzen; alles andere ginge verloren."""
    real = lambda x: bool((x or "").strip()) and (x or "").strip().lower() not in PLACEHOLDERS
    return not (any(real(t["text"]) for t in d["tasks"]) or real(d["goal"]) or real(d["stand"]) or d["decisions"])


def is_blank(text: str) -> bool:
    return blank(parse(text))


def render_plan(plan: dict, today: str, old: str = "") -> tuple[str, list[dict]]:
    """Roadmap aus einem freigegebenen Konzept. plan: title, members, owner, author, goal, scope, draft,
    phases [{name, steps [{text, done_when, who}]}]. who ist nur gesetzt, wenn es die verantwortliche Person ist;
    alle anderen bekommen einen Vorschlag. Rückgabe: Text und je Schritt {ref, text, done_when, who}.
    Weitere Kopfzeilen einer alten Roadmap (firma, ai-act, repo) bleiben erhalten."""
    ours = {"projekt", "mitglieder", "verantwortlich", "status", "angelegt"} | (set(EN_FIELDS) if english() else set())
    keep = []
    if old.startswith("---\n") and (end := old.find("\n---", 4)) > 0:
        keep = [l for l in old[4:end].splitlines() if l.split(":", 1)[0].strip() not in ours and l.strip()]
    ids: set[str] = set()
    title = _clean(plan["title"]).replace(":", " -")  # wie create_project: ein Doppelpunkt bricht den Kopf
    head = (["---", f"{field('projekt')}: {title}", f"{field('mitglieder')}: [{', '.join(plan['members'])}]",
             f"{field('verantwortlich')}: {plan['owner']}", "status: " + tr("aktiv"), f"{field('angelegt')}: {today}"] + keep
            + ([f"ai-act: {plan['ai_act']}"] if plan.get("ai_act") and not any(l.startswith("ai-act:") for l in keep)
               else []) + ["---", ""])
    body = [f"# {title}", "", "## " + tr("Ziel"), _clean(plan["goal"]), ""]
    if _clean(plan.get("scope")):
        body += ["## " + tr("Abgrenzung"), _clean(plan["scope"]), ""]
    body += ["## " + tr("Stand"), f"{today}: " + tr("Plan freigegeben (Konzept D{draft}).", draft=plan["draft"]), "",
             "## " + tr("Offen")]
    steps = []
    for ph in plan["phases"]:
        body += ["", f"### {_clean(ph['name'])}"]
        for st in ph["steps"]:
            ref = new_id(ids)
            ids.add(ref)
            text = _clean(st["text"]) + (" " + tr("Fertig, wenn: {text}", text=_clean(st["done_when"])) if _clean(st.get("done_when")) else "")
            meta = {"assignee": st.get("who") or None, "by": plan["author"], "via": "claude", "date": today}
            body.append(f"- [ ] {_with_meta(text, meta)} ^{ref}")
            steps.append({"ref": ref, "text": _clean(st["text"]), "done_when": _clean(st.get("done_when")),
                          "who": st.get("who"), "want": st.get("want")})
    body += ["", "## " + tr("Entscheidungen"),
             f"- {today}: " + tr("Plan freigegeben von {owner} nach Durchsicht im Team (Konzept D{draft}).",
                                owner=plan["owner"], draft=plan["draft"]), ""]
    return "\n".join(head + body), steps
