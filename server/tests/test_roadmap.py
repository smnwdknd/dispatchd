import difflib

from dispatchd import roadmap

BASE = """---
projekt: X
mitglieder: [CD, AB]
status: aktiv
---

# X

## Ziel
Ziel eins.

## Stand
Altes.

## Offen
- [ ] alt eins ^t-aaaaa
- [x] alt zwei (Notiz)

## Entscheidungen
- 2026-01-02: alt
"""
T = "2026-11-12"


def diff(a, b):
    return [l for l in difflib.ndiff(a.splitlines(), b.splitlines()) if l[:1] in "+-"]


def test_parse_lines():
    t = ("## Offen\n- [ ] A (@AB, von CD, bis 2026-12-01, 2026-11-12) ^t-ab12c\n- [ ] B (Hinweis) ^t-zz999\n"
         "- [x] C\n- [ ] D (2026-11-12, @CD)\n")
    d = roadmap.parse(t)["tasks"]
    assert d[0] == {"id": "t-ab12c", "ref": "t-ab12c", "done": False, "text": "A", "assignee": "AB", "by": "CD",
                    "via": None, "due": "2026-12-01", "date": "2026-11-12", "doing": False, "phase": None}
    assert d[1]["text"] == "B (Hinweis)" and d[1]["assignee"] is None
    assert d[2]["id"] is None and d[2]["done"] and d[2]["text"] == "C"
    assert d[3]["text"] == "D" and d[3]["assignee"] == "CD"


def test_parse_base():
    p = roadmap.parse(BASE)
    assert p["frontmatter"]["mitglieder"] == ["CD", "AB"] and p["title"] == "X"
    assert p["goal"] == "Ziel eins." and p["stand"] == "Altes."
    assert (p["open_n"], p["done_n"]) == (1, 1)
    assert p["decisions"] == [{"date": "2026-01-02", "text": "alt"}]


def test_done_sets_only_checkbox():
    new, res = roadmap.apply(BASE, [{"op": "done", "id": "t-aaaaa"}], T)
    assert res == [{"op": "done", "ok": True, "id": "t-aaaaa"}]
    assert diff(BASE, new) == ["- - [ ] alt eins ^t-aaaaa", "+ - [x] alt eins ^t-aaaaa"]


def test_unknown_id():
    new, res = roadmap.apply(BASE, [{"op": "done", "id": "t-nope1"}], T)
    assert new == BASE and res[0]["ok"] is False and res[0]["error"] == "unknown_id"


def test_done_new_open_decision_stand():
    ops = [{"op": "done_new", "text": "Fertig"},
           {"op": "open", "text": "Neu", "assignee": "AB", "by": "CD", "due": "2026-12-01"},
           {"op": "open", "text": "Schlicht"},
           {"op": "decision", "text": "Wir nehmen A"},
           {"op": "stand", "text": "Läuft"}]
    new, res = roadmap.apply(BASE, ops, T)
    assert all(r["ok"] for r in res)
    added = [l[2:] for l in diff(BASE, new) if l[0] == "+"]
    ids = [r["id"] for r in res if "id" in r]
    assert f"- [x] Fertig ({T}) ^{ids[0]}" in added
    assert f"- [ ] Neu (@AB, von CD, bis 2026-12-01, {T}) ^{ids[1]}" in added
    assert f"- [ ] Schlicht ^{ids[2]}" in added
    assert f"- {T}: Wir nehmen A" in added
    assert f"{T}: Läuft <!-- dispatchd -->" in added
    assert len(added) == 5 and not [l for l in diff(BASE, new) if l[0] == "-"]
    lines = new.splitlines()
    assert lines[lines.index("## Stand") + 1].endswith("<!-- dispatchd -->")
    assert lines[lines.index("## Entscheidungen") + 2].endswith("Wir nehmen A")
    assert lines.index(f"- [ ] Schlicht ^{ids[2]}") < lines.index("## Entscheidungen")


def test_stand_replaces_coord_line():
    one, _ = roadmap.apply(BASE, [{"op": "stand", "text": "Eins"}], T)
    two, _ = roadmap.apply(one, [{"op": "stand", "text": "Zwei"}], "2026-11-13")
    assert two.count("<!-- dispatchd -->") == 1 and "Eins" not in two
    assert "2026-11-13: Zwei <!-- dispatchd -->" in two and "Altes." in two


def test_missing_sections_in_order():
    src = "# Y\n\n## Ziel\nZ\n"
    new, _ = roadmap.apply(src, [{"op": "decision", "text": "d"}, {"op": "open", "text": "o"},
                                 {"op": "stand", "text": "s"}], T)
    heads = [l for l in new.splitlines() if l.startswith("## ")]
    assert heads == ["## Ziel", "## Stand", "## Offen", "## Entscheidungen"]
    assert new.startswith(src) and new.endswith("\n")


def test_no_section_created_when_op_fails():
    new, _ = roadmap.apply("# Y\n", [{"op": "done", "id": "t-xxxxx"}, {"op": "open", "text": " "}], T)
    assert new == "# Y\n"


def test_no_trailing_newline_kept():
    src = BASE.rstrip("\n")
    new, _ = roadmap.apply(src, [{"op": "decision", "text": "x"}], T)
    assert not new.endswith("\n") and new.startswith(src + "\n")
    new2, _ = roadmap.apply(src, [{"op": "done", "id": "t-aaaaa"}], T)
    assert not new2.endswith("\n")
    new3, _ = roadmap.apply(BASE, [{"op": "decision", "text": "x"}], T)
    assert new3.endswith("\n") and not new3.endswith("\n\n")


def test_text_normalised():
    new, res = roadmap.apply(BASE, [{"op": "open", "text": "## Erste\nzweite   Zeile"},
                                    {"op": "open", "text": "- [ ] Falle"},
                                    {"op": "decision", "text": "# Titel\n## Zwei"}], T)
    assert all(r["ok"] for r in res)
    assert "## Erste" not in new and "- [ ] Erste zweite Zeile ^" in new
    assert "- [ ] Falle ^" in new and "- [ ] - [ ]" not in new
    assert f"- {T}: Titel ## Zwei" in new
    assert [l for l in new.splitlines() if l.startswith("## ")] == ["## Ziel", "## Stand", "## Offen", "## Entscheidungen"]


def test_bad_ops():
    _, res = roadmap.apply(BASE, [{"op": "x"}, {"op": "open", "text": ""}, {"op": "done"}], T)
    assert [r["ok"] for r in res] == [False] * 3


def test_roundtrip():
    ops = [{"op": "open", "text": "Aufgabe (mit Klammer)", "assignee": "AB", "by": "CD", "due": "2026-12-01"},
           {"op": "done_new", "text": "Erledigt"}, {"op": "decision", "text": "Entscheid"},
           {"op": "stand", "text": "Jetzt so"}]
    new, res = roadmap.apply(BASE, ops, T)
    p = roadmap.parse(new)
    t = {x["id"]: x for x in p["tasks"]}
    a = t[res[0]["id"]]
    assert (a["text"], a["assignee"], a["by"], a["due"], a["date"], a["done"]) == \
        ("Aufgabe (mit Klammer)", "AB", "CD", "2026-12-01", T, False)
    b = t[res[1]["id"]]
    assert (b["text"], b["done"], b["date"], b["assignee"]) == ("Erledigt", True, T, None)
    assert p["decisions"][0] == {"date": T, "text": "Entscheid"}
    assert p["stand"].startswith(f"{T}: Jetzt so")
    assert (p["open_n"], p["done_n"]) == (2, 2)


def test_new_id_unique():
    seen = set()
    for _ in range(200):
        i = roadmap.new_id(seen)
        assert len(i) == 7 and i.startswith("t-") and i not in seen
        seen.add(i)


def test_done_by_text_ref_gives_old_task_an_id():
    old = "## Offen\n- [ ] alte Aufgabe ohne Kennung\n- [ ] zweite\n"
    ref = roadmap.parse(old)["tasks"][0]["ref"]
    assert ref.startswith("h-") and len(ref) == 10
    new, res = roadmap.apply(old, [{"op": "done", "id": ref}], T)
    assert res[0]["ok"] and res[0]["id"].startswith("t-")
    assert new == f"## Offen\n- [x] alte Aufgabe ohne Kennung ^{res[0]['id']}\n- [ ] zweite\n"
    # derselbe Verweis trifft danach nichts mehr
    assert roadmap.apply(new, [{"op": "done", "id": ref}], T)[1][0]["error"] == "unknown_id"


def test_latest_decision_is_the_lower_line_on_the_same_day():
    t = "## Entscheidungen\n- 2026-11-12: früh\n- 2026-11-12: spät\n- 2026-11-01: alt\n"
    assert [d["text"] for d in roadmap.parse(t)["decisions"]] == ["spät", "früh", "alt"]


def test_update_keeps_text_meta_and_id_round_trip():
    t = ("# X\n\n## Offen\n- [ ] ohne Kennung\n- [ ] Kabel (rot) prüfen (@CD, von AB, bis 2026-11-20, 2026-11-01) ^t-aaaaa\n"
         "- [x] fertig ^t-bbbbb\n")
    h = roadmap.parse(t)["tasks"][0]["ref"]
    new, res = roadmap.apply(t, [{"op": "update", "id": h, "assignee": "CD", "doing": True}], T)
    nid = res[0]["id"]
    assert res[0]["ok"] and nid.startswith("t-")  # erste Änderung vergibt eine feste Kennung
    new, res = roadmap.apply(new, [{"op": "update", "id": "t-aaaaa", "due": "", "doing": True},
                                   {"op": "reopen", "id": "t-bbbbb"}, {"op": "update", "id": "t-zzzzz", "due": ""}], T)
    assert [r["ok"] for r in res] == [True, True, False]
    d = {x["ref"]: x for x in roadmap.parse(new)["tasks"]}
    assert d[nid]["assignee"] == "CD" and d[nid]["doing"] and d[nid]["text"] == "ohne Kennung"
    k = d["t-aaaaa"]  # Text mit Klammer, von wem und Anlegedatum bleiben, nur der Termin fällt weg
    assert (k["text"], k["by"], k["date"], k["due"], k["doing"]) == ("Kabel (rot) prüfen", "AB", "2026-11-01", None, True)
    assert d["t-bbbbb"]["done"] is False
    fin, _ = roadmap.apply(new, [{"op": "done", "id": "t-aaaaa"}], T)  # erledigt: "läuft" fällt weg, Rest bleibt
    k = {x["ref"]: x for x in roadmap.parse(fin)["tasks"]}["t-aaaaa"]
    assert k["done"] and not k["doing"] and (k["by"], k["date"]) == ("AB", "2026-11-01")
    back, _ = roadmap.apply(new, [{"op": "update", "id": "t-aaaaa", "doing": False}], T)
    assert "läuft" not in [l for l in back.splitlines() if "t-aaaaa" in l][0]


def test_via_round_trip_and_old_lines():
    text = "# X\n\n## Offen\n- [ ] A (@AB, von CD, per Hand, 2026-11-16) ^t-aaaaa\n- [ ] B (@AB, von CD, 2026-11-16) ^t-bbbbb\n"
    out, _ = roadmap.apply(text, [{"op": "update", "id": "t-aaaaa", "due": "2026-12-01"},
                                  {"op": "open", "text": "C", "assignee": "CD", "by": "AB", "via": "claude"}], "2026-11-16")
    assert "- [ ] A (@AB, von CD, per Hand, bis 2026-12-01, 2026-11-16) ^t-aaaaa" in out
    assert "- [ ] B (@AB, von CD, 2026-11-16) ^t-bbbbb" in out  # alte Zeile ohne Weg bleibt unverändert
    assert "- [ ] C (@CD, von AB, per Claude, 2026-11-16) ^t-" in out


def test_tolerant_headings_and_phases():
    text = ("# P\n\n## Zielbild\nEin Gerät, das misst.\n\n## Stand — was passiert ist\nPrototyp läuft.\n\n"
            "## Vorgehen — was noch wie passieren muss\n### Phase 1: Aufbau\n- [x] Gehäuse\n### Phase 2: Test\n"
            "- [ ] Messen\n\n## Offen\n- [ ] Ohne Phase\n")
    d = roadmap.parse(text)
    assert d["goal"] == "Ein Gerät, das misst." and d["stand"] == "Prototyp läuft."
    assert [(t["text"], t["phase"]) for t in d["tasks"]] == [
        ("Gehäuse", "Phase 1: Aufbau"), ("Messen", "Phase 2: Test"), ("Ohne Phase", None)]
    # die genaue Überschrift gewinnt vor einer, die nur so anfängt
    d2 = roadmap.parse("# P\n\n## Stand (alt)\nalt\n\n## Stand\nneu\n")
    assert d2["stand"] == "neu"
    assert roadmap.parse("# P\n\nZiel: Messen in Minuten.\n\n## Offen\n")["goal"] == "Messen in Minuten."


def test_goal_retext_discard_and_tolerant_sections():
    from dispatchd.roadmap import apply, parse
    src = ("# P\n\n## Ziel\nAltes Ziel.\n\n## Stand — was passiert ist\nalt\n\n## Offen\n"
           "- [ ] Erst A (@AB, läuft) ^t-aaaaa\n- [ ] B weg ^t-bbbbb\n\n## Entscheidungen — warum\n- 2026-11-01: Start.\n")
    out, res = apply(src, [{"op": "goal", "text": "Neues Ziel."}, {"op": "retext", "id": "t-aaaaa", "text": "Erst A, genauer"},
                           {"op": "discard", "id": "t-bbbbb", "reason": "doppelt"}, {"op": "stand", "text": "neu"}], "2026-11-16")
    assert all(r["ok"] for r in res)
    d = parse(out)
    assert d["goal"] == "Neues Ziel." and "Altes Ziel" not in out
    assert "- [ ] Erst A, genauer (@AB, läuft) ^t-aaaaa" in out          # Klammer und Kennung bleiben
    assert "B weg" not in out.split("## Entscheidungen")[0]
    assert "- 2026-11-16: Verworfen: „B weg“. Grund: doppelt" in out
    assert out.count("## Stand") == 1 and out.count("## Entscheidungen") == 1  # kein zweiter Abschnitt
    out2, _ = apply("# Q\n\n## Offen\n", [{"op": "goal", "text": "Ziel neu."}], "2026-11-16")
    assert parse(out2)["goal"] == "Ziel neu."
    _, bad = apply(src, [{"op": "retext", "id": "t-aaaaa", "text": " "}, {"op": "discard", "id": "t-zzzzz"}], "2026-11-16")
    assert [r.get("error") for r in bad] == ["empty_text", "unknown_id"]
