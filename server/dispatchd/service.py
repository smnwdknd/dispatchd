"""Fachlogik: Begrüßung, Bericht, Stop-Prüfung, Vorschläge, Zustellung, Lesen.

Kennt weder HTTP noch MCP. Jede Methode bekommt den Aufrufer (aus dem Token) und liefert Text
oder Daten. Fachliche Fehler sind `Refused` mit einem Satz für das Modell.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from dispatchd import guard, roadmap
from dispatchd.config import Config
from dispatchd.i18n import lang, tr, trn
from dispatchd.kurator import GitError, Repo
from dispatchd.store import KZ_RE, Store, iso, utcnow

REF = re.compile(r"^(?:t-[a-z0-9]{5}|h-[0-9a-f]{8})$")
SESSION = re.compile(r"^[\w.:-]{1,128}$")
SNAPSHOT_TTL = 60  # Sekunden
LOOKUP_MIN = 10  # Sekunden: so oft darf eine Anfrage höchstens einen Abgleich außer der Reihe auslösen
MAX_LIST = 40  # Einträge je Liste in einem Bericht
MAX_REVIEWS = 20  # Antworten je Person und Entwurfsversion
ACTIVE_MIN = 10  # „arbeitet gerade“
STUCK_DAYS = 14
RETRY = ("push_failed", "sync_failed", "no_repo")
# Wer einem Kollegen von Dateien erzählt, muss sagen, wo sie liegen: dessen Claude findet sie sonst nicht.
FILE_WORDS = re.compile(
    r"\b(?:dateien?|files?|pdfs?|zeichnung(?:en)?|dokument(?:e|en)?|fotos?|videos?|scans?|exporte?|anhang|anhänge"  # i18n: ok
    r"|[\w-]+\.(?:pdf|docx?|xlsx?|pptx?|step|stp|stl|dxf|dwg|png|jpe?g|zip|csv|txt|md))\b", re.I)
HAS_PATH = re.compile(r"[\w .-]+/[\w .-]+")


@dataclass(frozen=True)
class Caller:
    """Wer ruft auf. Kommt aus dem Token oder dem Geräte-Cookie, nie aus Argumenten."""

    person_id: int
    device_id: int
    kz: str
    name: str
    role: str
    client_id: str = ""


class Refused(Exception):
    """Fachlicher Fehler. Der Text geht an das Modell und enthält nie den abgelehnten Inhalt."""


def _clip(text: Any, n: int) -> str:
    # Steuerzeichen (NUL) und halbe Zeichen lehnt git ab: nie speichern
    return re.sub(r"[\s\x00-\x1f\x7f]+", " ", str(text or "")).encode("utf-8", "ignore").decode().strip()[:n]


def _date_ok(value: str) -> bool:
    try:
        return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", value)) and bool(datetime.fromisoformat(value))
    except ValueError:
        return False


def _ai_act(value: Any) -> str:
    v = str(value or "").strip().lower()
    if v and v not in ("intern", "kunde", "oeffentlich", "offen"):
        raise Refused(tr("ai_act ist intern, kunde, oeffentlich oder offen."))
    return v


def _capfirst(text: str) -> str:
    """Erster Buchstabe groß. Deutsch wie bisher (der Rest wird klein), Englisch lässt Namen und Wörter stehen."""
    return text.capitalize() if lang() == "de" else text[:1].upper() + text[1:]


def _slug(title: str) -> str:
    t = title.lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):  # i18n: ok
        t = t.replace(a, b)
    return re.sub(r"[^a-z0-9]+", "-", t).strip("-")[:60]


class Service:
    def __init__(self, store: Store, config: Config, repo: Repo | None = None):
        self.store = store
        self.config = config
        self.repo = repo
        self._git = threading.Lock()  # der Klon gehört einem Schreiber zur Zeit
        self._looked = -1e9
        self._snap: dict[str, Any] = {"at": -1e9, "projects": [], "timeline": [], "stale": repo is None}
        self.instance = hashlib.sha256(config.secret_key()).hexdigest()[:6]

    # -- Hilfen -------------------------------------------------------------

    def today(self) -> str:
        return datetime.now(ZoneInfo(self.config.tz)).date().isoformat()

    def blocklist(self) -> list[str]:
        path = self.config.data / "blocklist.txt"
        if not path.exists():
            return []
        return [z.strip() for z in path.read_text(encoding="utf-8").splitlines()
                if z.strip() and not z.startswith("#")]

    def in_scope(self, person, cwd: str) -> bool:
        scope = (person["scope"] or self.config.scope or "all").strip()
        if scope == "all" or not cwd:  # ohne cwd ruft das Modell selbst auf (Chat): das ist Absicht
            return True
        return any(p.strip() and p.strip() in cwd for p in scope.split(","))

    @staticmethod
    def resolve_project(cwd: str, projects: list[dict[str, Any]],
                        every: list[dict[str, Any]] | None = None) -> tuple[str | None, str, list[str]]:
        """Projekt einer Sitzung aus dem Arbeitsordner. projects: nur die, an denen die Person beteiligt ist.
        Stufen: 1 Pfad projekte/<Ordner>/<slug>, 2 Ordnername = slug, 3 Ordner, den die Roadmap nennt.
        Gibt (Schlüssel oder None, Regel, Kandidaten) zurück. Nur ein eindeutiger Treffer zählt."""
        cwd = roadmap.norm_path(cwd)
        if not cwd:
            return None, "", []
        if (m := re.search(r"(?:^|/)projekte/([^/]+)/([^/]+)", cwd)):
            hit = [p["key"] for p in projects if p["key"].lower() == f"{m.group(1)}/{m.group(2)}"]
            if hit:
                return hit[0], "pfad", hit

        def pick(scored: list[tuple[int, str]], rule: str):
            if not scored:
                return None
            best = max(s for s, _ in scored)
            keys = sorted({k for s, k in scored if s == best})
            return (keys[0] if len(keys) == 1 else None), rule, keys

        parts = [re.sub(r"^\d+[_-]", "", c).replace("_", "-") for c in cwd.split("/")]
        by_name = [(i, p["key"]) for p in projects for i, c in enumerate(parts) if c == p["slug"].lower()]
        if (r := pick(by_name, "ordnername")):
            return r
        seen: dict[str, int] = {}
        for p in every or projects:  # gezählt über alle Roadmaps, nicht nur die eigenen
            for h in p.get("hints", []):
                seen[h] = seen.get(h, 0) + 1
        # ponytail: ein Ordner, den mehrere Roadmaps nennen (z. B. der Arbeitsbereich), zählt für keine
        by_hint = [(len(h), p["key"]) for p in projects for h in p.get("hints", [])
                   if seen.get(h) == 1 and (cwd == h or cwd.startswith(h + "/"))]
        return pick(by_hint, "ordner in roadmap") or (None, "", [])

    def _sid_or_recent(self, caller, session_id: Any) -> str:
        if str(session_id or "").strip():
            return self._sid(session_id)
        mine = [x for x in self.store.active_sessions(utcnow() - timedelta(hours=1))
                if x["person_id"] == caller.person_id]
        if mine:
            return max(mine, key=lambda x: x["last_seen"])["session_id"]
        return f"auto-{caller.kz}-{self.today()}"

    def _sid(self, session_id: Any) -> str:
        sid = str(session_id or "").strip()
        if not SESSION.match(sid):
            raise Refused(tr("session_id fehlt oder ist ungültig."))
        return sid

    def _guard(self, person_id: int, action: str, texts: list[str], max_len: int = 300) -> None:
        v = guard.check(texts, self.blocklist(), self.config.guard_params, max_len=max_len)
        if v:
            rules = ",".join(sorted({x["rule"] for x in v}))
            self.store.audit(f"person:{person_id}", action, None, f"rejected:{rules}")
            raise Refused(guard.message(v, self.config.lang))

    def _person(self, who: Any):
        """Person über Kürzel, vollen Namen oder Vornamen."""
        w = _clip(who, 80).lstrip("@").lower()
        if not w:
            return None
        people = self.store.persons()
        for p in people:
            if p["kz"].lower() == w or p["name"].lower() == w:
                return p
        first = [p for p in people if p["name"].lower().split()[0] == w]
        return first[0] if len(first) == 1 else None

    def _require_location(self, text: str, location: str) -> None:
        """Nennt ein Text an eine andere Person Dateien, muss der Ablageort dabeistehen."""
        if FILE_WORDS.search(text) and not (HAS_PATH.search(location) or HAS_PATH.search(text)):
            raise Refused(tr("Der Text nennt Dateien, aber keinen Ablageort. Gib den Ordnerpfad an, unter dem sie "
                             "liegen (bei einer mention im Feld where, bei tell im Feld location).")
                          + self._usual() + " " + tr("Kennst du den Ort nicht, frag nach."))

    def _usual(self) -> str:
        """Hinweis auf den üblichen Ablageort, mit führendem Leerzeichen, oder nichts."""
        return " " + tr("Üblich ist: {hint}.", hint=self.config.files_hint) if self.config.files_hint else ""

    def _people_line(self) -> str:
        return ", ".join(f"{p['kz']} {p['name']}" for p in self.store.persons())

    # -- Repo-Schnappschuss ---------------------------------------------------

    def snapshot(self, force: bool = False) -> dict[str, Any]:
        if self.repo is None:
            return self._snap
        if force or time.monotonic() - self._snap["at"] > SNAPSHOT_TTL:
            with self._git:
                if force or time.monotonic() - self._snap["at"] > SNAPSHOT_TTL:
                    try:
                        self.repo.ensure()
                        self.repo.sync()
                        tl = [{**{k: v for k, v in e.items() if k != "commit"}, "who": self._who(e.get("commit"))}
                              for e in self.repo.timeline(14)]
                        self._snap = {"at": time.monotonic(), "projects": self.repo.projects(),
                                      "timeline": tl, "stale": False}
                        try:
                            self._notify_assignments()
                        except Exception:  # ponytail: ein fehlender Hinweis darf den Schnappschuss nie kippen
                            pass
                    except (GitError, OSError):
                        self._snap = {**self._snap, "at": time.monotonic(), "stale": True}
            self.retry_pending()
        return self._snap

    def _look_again(self) -> None:
        """Projekt nicht gefunden: vielleicht ist es neu. Für alle zusammen höchstens alle LOOKUP_MIN Sekunden."""
        if time.monotonic() - self._looked >= LOOKUP_MIN:
            self._looked = time.monotonic()
            self.snapshot(force=True)

    def _mine(self, kz: str, project: dict[str, Any]) -> bool:
        return kz in project["folder"].split("-") or kz in project["frontmatter"].get("mitglieder", [])

    # -- Sichtbarkeit ------------------------------------------------------------
    # Teamprojekt: zwei oder mehr Mitglieder (Ordner und `mitglieder`). Sieht jeder.
    # Eigenes Projekt: ein Mitglied. Sieht das Team erst, wenn der Eigentümer es freigibt.
    # Ausblenden gilt nur für die Person selbst. Alles ist Anzeige, kein Zugriffsschutz: das Repo bleibt lesbar.

    @staticmethod
    def _members(project: dict[str, Any]) -> set[str]:
        return {str(m).strip() for m in project["frontmatter"].get("mitglieder", []) if str(m).strip()} \
            | set(project["folder"].split("-"))

    def _owner(self, project: dict[str, Any]) -> str | None:
        """Eigentümer eines eigenen Projekts, None bei einem Teamprojekt."""
        m = self._members(project)
        return next(iter(m)) if len(m) == 1 else None

    def _view(self, caller) -> tuple[set[str], set[str]]:
        return self.store.shared_keys(), self.store.hidden_keys(caller.person_id)

    def _shown(self, project: dict[str, Any], view: tuple[set[str], set[str]]) -> bool:
        """Steht das Projekt in den Team-Ansichten (Team, Zeitstrahl, Hängt) dieser Person?"""
        shared, hidden = view
        return project["key"] not in hidden and (self._owner(project) is None or project["key"] in shared)

    def share(self, caller, key: str, on: bool) -> str:
        p = self._project(_clip(key, 200))
        if p is None:
            raise Refused(tr("Dieses Projekt gibt es nicht."))
        owner = self._owner(p)
        if owner is None:
            raise Refused(tr("Teamprojekte sieht das Team immer."))
        if owner != caller.kz:
            raise Refused(tr("Nur der Eigentümer gibt ein eigenes Projekt frei."))
        self.store.set_shared(p["key"], caller.person_id, on)
        self.store.audit(f"person:{caller.person_id}", "project.share", p["key"], "on" if on else "off")
        return tr("Das Team sieht dieses Projekt jetzt.") if on else tr("Das Projekt ist jetzt nur für dich sichtbar.")

    def hide(self, caller, key: str, on: bool) -> str:
        p = self._project(_clip(key, 200))
        if p is None:
            raise Refused(tr("Dieses Projekt gibt es nicht."))
        self.store.set_hidden(caller.person_id, p["key"], on)
        return tr("Ausgeblendet. Nur du siehst es nicht mehr.") if on else tr("Wieder eingeblendet.")

    # -- Arbeiten auf der Website ------------------------------------------------
    # Mitglieder ändern Aufgaben direkt. Alle anderen schicken einen Vorschlag.
    # Eine Aufgabe für eine andere Person ist immer ein Vorschlag, den diese annimmt.
    # Ein Klick ist ein Ereignis und ein Commit. Kein Bericht: Sitzung und Stop-Hook bleiben unberührt.

    def _visible(self, caller, p: dict[str, Any]) -> bool:
        owner = self._owner(p)
        return owner is None or owner == caller.kz or p["key"] in self.store.shared_keys()

    def _open_project(self, caller, key: str) -> dict[str, Any]:
        p = self._project(_clip(key, 200))
        if p is None:
            self._look_again()
            p = self._project(_clip(key, 200))
        if p is None or not self._visible(caller, p):
            raise Refused(tr("Dieses Projekt gibt es nicht oder es ist nicht für das Team freigegeben."))
        return p

    def _write(self, caller, project: str, ops: list[dict], summary: str) -> dict[str, Any]:
        event_id = self.store.add_event(caller.person_id, None, "web", project, {"ops": ops, "summary": summary})
        r = self._apply(event_id, caller.kz, project, ops, summary)
        self.store.audit(f"person:{caller.person_id}", "web.write", project, "ok" if r.get("ok") else str(r.get("error")))
        if not r.get("ok"):
            if r.get("error") in RETRY:
                raise Refused(tr("Gespeichert. Die Roadmap ist gerade nicht erreichbar, der Eintrag folgt automatisch."))
            raise Refused(tr("Das ließ sich nicht in die Roadmap schreiben. Lade die Seite neu und versuch es noch einmal."))
        bad = [x for x in r.get("results", []) if not x.get("ok")]
        if bad:
            raise Refused(tr("Diese Aufgabe gibt es so nicht mehr. Lade die Seite neu."))
        return r

    def project_detail(self, caller, key: str) -> dict[str, Any]:
        p = self._open_project(caller, key)
        shared, hidden = self._view(caller)
        names = {x["id"]: x for x in self.store.persons()}
        props = [self._proposal_view(r, names) for r in self.store._all(
            "SELECT * FROM proposals WHERE project = ? AND status = 'open' ORDER BY id DESC LIMIT 30", (p["key"],))]
        return {
            "key": p["key"], "title": p["title"] or p["slug"], "status": p["frontmatter"].get("status", ""),
            "kind": "solo" if self._owner(p) else "team", "owner": self._owner(p),
            "shared": p["key"] in shared, "hidden": p["key"] in hidden,
            "members": sorted(self._members(p)), "can_edit": caller.kz in self._members(p),
            "goal": p["goal"], "stand": p["stand"], "changed": p["changed"],
            "tasks": [{**{k: t[k] for k in ("ref", "text", "done", "doing", "assignee", "by", "via", "due", "date",
                                            "phase")},
                       **self._hist(p, t)} for t in p["tasks"]][:400],
            "phases": self._phases(p["tasks"]),
            "decisions": p["decisions"][:50],
            "activity": [e for e in self.snapshot()["timeline"] if f"{e['folder']}/{e['slug']}" == p["key"]][:60],
            "proposals": props,
            "head": self._head(p, props),
            "chat": [self._chat_view(r, names) for r in self.store.chat(p["key"])],
        }

    @staticmethod
    def _chat_view(r, names) -> dict[str, Any]:
        return {"id": r["id"], "from": names[r["from_person"]]["kz"] if r["from_person"] in names else "?",
                "text": r["text"], "at": r["created"]}

    def say(self, caller, key: str, text: Any, location: Any = "") -> str:
        """Beitrag im Projekt-Chat. Die anderen Beteiligten bekommen ihn auch mit ihrer nächsten Eingabe."""
        p = self._open_project(caller, key)
        if caller.kz not in self._members(p):
            raise Refused(tr("Im Projekt-Chat schreiben nur die Beteiligten."))
        text, location = _clip(text, 1000), _clip(location, 300)
        if not text:
            raise Refused(tr("Die Nachricht ist leer."))
        self._guard(caller.person_id, "chat.guard", [text, location], max_len=1000)
        self._require_location(text, location)
        if location:
            text = tr("{text} Ablageort: {location}", text=text, location=location)
        others = [x for x in self.store.persons() if x["kz"] in self._members(p) and x["id"] != caller.person_id]
        note = tr("(Projekt-Chat {key}) {text}", key=p["key"], text=text)
        self.store.add_chat(p["key"], caller.person_id, text, [(x["id"], note) for x in others])
        self.store.audit(f"person:{caller.person_id}", "chat.say", p["key"], "ok")
        names = ", ".join(x["name"] for x in others)
        return tr("Gesendet. Bei {names} erscheint es mit der nächsten Eingabe in Claude.", names=names) if others \
            else tr("Gespeichert.")

    def hand_over(self, caller, key: str, ref: str, to: Any, where: Any = "") -> str:
        """Offene Aufgabe einer Person vorschlagen. Sie wechselt erst mit der Annahme, die Zeile bleibt dieselbe."""
        p = self._open_project(caller, key)
        if caller.kz not in self._members(p):
            raise Refused(tr("Nur Beteiligte geben Aufgaben weiter."))
        t = next((x for x in p["tasks"] if x["ref"] == _clip(ref, 20) and not x["done"]), None)
        if t is None:
            raise Refused(tr("Diese offene Aufgabe gibt es so nicht mehr. Lade die Seite neu."))
        target = self._person(to)
        if target is None:
            raise Refused(tr("Diese Person ist im Team nicht bekannt."))
        if target["id"] == caller.person_id:
            raise Refused(tr("Für dich selbst gibt es „Übernehmen“."))
        if t["assignee"] == target["kz"]:
            raise Refused(tr("Die Aufgabe liegt schon bei {name}.", name=target["name"]))
        if t["assignee"] and t["assignee"] != caller.kz:
            owner = self._person(t["assignee"])
            raise Refused(tr("Die Aufgabe gehört {name}. Frag zuerst dort nach.",
                             name=owner["name"] if owner else t["assignee"]))
        if self.store._one("SELECT 1 FROM proposals WHERE project = ? AND ref = ? AND status = 'open'", (p["key"], t["ref"])):
            raise Refused(tr("Diese Aufgabe liegt schon als Vorschlag bei jemandem."))
        where = _clip(where, 300)
        if where:
            self._guard(caller.person_id, "web.guard", [where])
        self._require_location(t["text"], where)
        pid = self.store.add_proposal(caller.person_id, target["id"], p["key"], _clip(t["text"], 300), "", where,
                                      via="hand", ref=t["ref"])
        return tr("Vorschlag P{pid} an {name} gesendet. Die Aufgabe wechselt erst mit der Annahme.",
                  pid=pid, name=target["name"])

    def board(self, caller, action: str, project: str = "", ref: str = "", text: str = "", to: str = "",
              due: str = "", where: str = "") -> dict[str, Any]:
        """Projektseite in der Claude-App: lesen und die festen Aktionen, dieselben Regeln wie im Browser."""
        action = _clip(action, 20)
        if action == "read":
            return {"ok": True, "project": self.project_detail(caller, project)}
        out: dict[str, Any] = {"ok": True}
        if action == "prompt":
            out["prompt"] = self.task_prompt(caller, project, ref)
            out["message"] = tr("Auftrag erstellt.")
        elif action in ("done", "reopen", "start", "stop", "assign_me", "unassign", "due"):
            out["message"], new = self.task_action(caller, project, ref, action, due)
            if action == "start":
                out["prompt"] = self.task_prompt(caller, project, new)
        elif action == "hand_over":
            out["message"] = self.hand_over(caller, project, ref, to, where)
        elif action in ("task", "decision", "stand"):
            out["message"] = self.compose(caller, project, action, text, to, due, where)
        elif action == "say":
            out["message"] = self.say(caller, project, text, where)
        elif action in ("accept", "decline"):
            out["message"] = self.respond(caller, ref, action == "accept", text)
        elif action in ("draft_ok", "draft_comment", "draft_release"):
            out["message"] = self.draft(caller, ref, action[6:], text)
        else:
            raise Refused(tr("Diese Aktion gibt es nicht."))
        return out

    def _head(self, p, props) -> dict[str, Any]:
        """Projektkopf: Lage auf einen Blick. Ziel, Phase, Zustand, nächster Schritt, frei, läuft bei.
        Ohne Phasen gilt die ganze Liste „Offen“ als aktuelle Phase."""
        tasks = [t for t in p["tasks"] if not t["done"]]
        phases = self._phases(p["tasks"])
        cur = next((i for i, ph in enumerate(phases) if ph["open"]), None)
        now = [t for t in tasks if cur is None or t.get("phase") == phases[cur]["name"]] or tasks
        names = {x["kz"]: x["name"] for x in self.store.persons()}
        short = lambda t: {"ref": t["ref"], "text": t["text"], "assignee": t["assignee"], "doing": t["doing"]}
        running = [short(t) for t in tasks if t["doing"]]
        nxt = next((t for t in now if not t["doing"]), now[0]) if now else None
        asked = {x.get("ref") for x in props if x.get("ref")}  # liegt als Vorschlag bei jemandem: nicht frei
        free = [short(t) for t in now if not t["assignee"] and t is not nxt and t["ref"] not in asked]
        waiting = sorted({names.get(x["to"], x["to"]) for x in props}
                         | {names.get(kz, kz) for d in self.store.drafts() if d["project"] == p["key"]
                            for kz in self.draft_view(d)["missing"] + [self.draft_view(d)["owner"]]})
        age = self._age((p["changed"] or "")[:10] or None)
        status = p["frontmatter"].get("status", "")
        if status and status != "aktiv":
            state = {"word": status, "tone": None}
        elif waiting:
            state = {"word": tr("wartet auf {names}", names=", ".join(waiting)), "tone": "warn"}
        elif running or (age is not None and age <= 7):
            state = {"word": tr("läuft"), "tone": "ok"}
        elif not tasks:
            state = {"word": tr("keine offenen Aufgaben"), "tone": None}
        elif age is not None and age <= 14:
            state = {"word": tr("ruhig"), "tone": None}
        else:  # ponytail: Projektebene, nicht je Aufgabe; sonst „hängt“ fast jedes Projekt (553 alte Aufgaben)
            state = {"word": tr("ruht seit {age} Tagen", age=age) if age is not None else tr("ruht"), "tone": "warn"}
        return {
            "goal": p["goal"], "state": state,
            "phase": ({"index": cur + 1, "count": len(phases), "name": phases[cur]["name"]} if cur is not None else None),
            "next": short(nxt) if nxt else None,
            "running": running[:8], "free": free[:5], "free_n": len(free),
        }

    def task_action(self, caller, key: str, ref: str, action: str, value: str = "") -> str:
        p = self._open_project(caller, key)
        if caller.kz not in self._members(p):
            raise Refused(tr("Nur Beteiligte ändern Aufgaben. Schick stattdessen einen Vorschlag."))
        t = next((x for x in p["tasks"] if x["ref"] == _clip(ref, 20)), None)
        if t is None:
            raise Refused(tr("Diese Aufgabe gibt es so nicht mehr. Lade die Seite neu."))
        value = _clip(value, 20)
        if action in ("start", "assign_me"):
            self._not_asked(p["key"], t, caller)
        ops = {
            "done": [{"op": "done", "id": t["ref"]}],
            "reopen": [{"op": "reopen", "id": t["ref"]}],
            "start": [{"op": "update", "id": t["ref"], "doing": True}]
            + ([] if t["assignee"] else [{"op": "update", "id": t["ref"], "assignee": caller.kz}]),
            "stop": [{"op": "update", "id": t["ref"], "doing": False}],
            "assign_me": [{"op": "update", "id": t["ref"], "assignee": caller.kz}],
            "unassign": [{"op": "update", "id": t["ref"], "assignee": "", "doing": False}],
            "due": [{"op": "update", "id": t["ref"], "due": value}],
        }.get(_clip(action, 20))
        if ops is None:
            raise Refused(tr("Diese Aktion gibt es nicht."))
        if action == "due" and value and not _date_ok(value):
            raise Refused(tr("Das Datum hat nicht die Form JJJJ-MM-TT."))
        if action == "start" and len(ops) == 2:  # ein Commit, eine Zeile: beide Felder in einer Änderung
            ops = [{"op": "update", "id": t["ref"], "doing": True, "assignee": caller.kz}]
        r = self._write(caller, p["key"], ops, f"{action} {_clip(t['text'], 40)}")
        new_ref = next((x.get("id") for x in r.get("results", []) if x.get("id")), t["ref"])
        if action == "done" and t.get("by"):
            giver = self._person(t["by"])
            if giver is not None and giver["id"] != caller.person_id:
                self.store.add_message(caller.person_id, giver["id"],
                                       tr("Erledigt: „{text}“ ({project}).", text=_clip(t["text"], 200), project=p["key"]))
        return {"done": tr("Erledigt."), "reopen": tr("Wieder offen."), "start": tr("Läuft."), "stop": tr("Pausiert."),
                "assign_me": tr("Du bist jetzt zuständig."), "unassign": tr("Niemand ist mehr zuständig."),
                "due": tr("Termin gespeichert.") if value else tr("Termin entfernt.")}[action], new_ref

    def task_prompt(self, caller, key: str, ref: str) -> str:
        """Auftrag für die Claude-Sitzung des Projekts: was gerade dran ist und wie es zurückgemeldet wird."""
        p = self._open_project(caller, key)
        t = next((x for x in p["tasks"] if x["ref"] == _clip(ref, 20)), None)
        if t is None:
            raise Refused(tr("Diese Aufgabe gibt es so nicht mehr. Lade die Seite neu."))
        who = lambda kz: (self._person(kz)["name"] if kz and self._person(kz) else kz) or ""
        via = {"claude": tr("per Claude"), "hand": tr("per Hand")}.get(t["via"]) or tr("Weg nicht erfasst")
        lines = [tr("Dispatchd-Auftrag von {name}: Wir arbeiten jetzt an dieser Aufgabe.", name=caller.name), "",
                 tr("Projekt: {title} ({key})", title=p["title"] or p["slug"], key=p["key"]),
                 f"Roadmap: {p['path']}",
                 tr("Aufgabe: {text}", text=t["text"]),
                 tr("Kennung: {ref}", ref=t["ref"])]
        meta = [x for x in (tr("zuständig: {who}", who=who(t["assignee"])) if t["assignee"] else "",
                            tr("Termin: {due}", due=t["due"]) if t["due"] else "",
                            tr("vergeben von: {who} ({via})", who=who(t["by"]), via=via) if t["by"] else "") if x]
        if meta:
            lines.append(_capfirst("; ".join(meta)))
        if p["goal"]:
            lines.append(tr("Ziel des Projekts: {goal}", goal=p["goal"]))
        if p["stand"]:
            lines.append(tr("Stand: {stand}", stand=p["stand"]))
        if p["decisions"]:
            d = p["decisions"][0]
            lines.append(tr("Letzte Entscheidung ({date}): {text}", date=d["date"], text=d["text"]))
        if self.config.files_hint:
            lines.append(tr("Dateien: {hint}", hint=self.config.files_hint.replace(
                "<Projekt-Schlüssel>", p["key"]).replace("<project-key>", p["key"])))  # i18n: ok
        lines += ["", tr("So gehst du vor:"),
                  tr("1. Lies die Roadmap. Kläre offene Fragen mit mir, bevor du etwas baust."),
                  tr("2. Halte Zwischenschritte, Entscheidungen und neue offene Punkte mit dem Werkzeug report fest "
                     "(project: {key}).", key=p["key"]),
                  tr("3. Ist die Aufgabe fertig, melde sie mit report und done: [\"{ref}\"]. Dispatchd hakt sie dann ab.",
                     ref=t["ref"])]
        return "\n".join(lines)

    def compose(self, caller, key: str, kind: str, text: str, to: str = "", due: str = "", where: str = "") -> str:
        """Eingabefeld der Projektseite: Aufgabe, Entscheidung oder Stand."""
        p = self._open_project(caller, key)
        text, where, due = _clip(text, 300), _clip(where, 300), _clip(due, 20)
        if not text:
            raise Refused(tr("Das Feld ist leer."))
        if due and not _date_ok(due):
            raise Refused(tr("Das Datum hat nicht die Form JJJJ-MM-TT."))
        self._guard(caller.person_id, "web.guard", [text] + ([where] if where else []))
        member = caller.kz in self._members(p)
        target = self._person(to) if _clip(to, 80) else None
        if _clip(to, 80) and target is None:
            raise Refused(tr("Diese Person ist im Team nicht bekannt."))
        if kind == "task" and target is not None and target["id"] != caller.person_id:
            if FILE_WORDS.search(text) and not (HAS_PATH.search(where) or HAS_PATH.search(text)):
                raise Refused(tr("Der Text nennt Dateien. Trag im Feld Ablageort den Ordnerpfad ein, damit {name} sie findet.",
                                 name=target["name"]) + self._usual())
            pid = self.store.add_proposal(caller.person_id, target["id"], p["key"], text, "", where, via="hand")
            return tr("Vorschlag P{pid} an {name} gesendet. Eine Aufgabe wird daraus erst mit der Annahme.",
                      pid=pid, name=target["name"])
        if not member:
            raise Refused(tr("Nur Beteiligte schreiben direkt in dieses Projekt. Wähle eine Person und schick einen Vorschlag."))
        if kind == "task":
            op = {"op": "open", "text": text, "by": caller.kz, "via": "hand",
                  **({"assignee": caller.kz} if target is not None else {}),
                  **({"due": due} if due else {})}
            r = self._write(caller, p["key"], [op], tr("Aufgabe {text}", text=_clip(text, 40)))
            return tr("Aufgabe {id} angelegt.", id=r["results"][0].get("id", ""))
        if kind == "decision":
            self._write(caller, p["key"], [{"op": "decision", "text": text}],
                        tr("Entscheidung {text}", text=_clip(text, 40)))
            return tr("Entscheidung eingetragen.")
        if kind == "stand":
            self._write(caller, p["key"], [{"op": "stand", "text": text}], tr("Stand {text}", text=_clip(text, 40)))
            return tr("Stand eingetragen.")
        raise Refused(tr("Wähle Aufgabe, Entscheidung oder Stand."))

    def _project(self, key: str) -> dict[str, Any] | None:
        return next((p for p in self.snapshot()["projects"] if p["key"] == key), None)

    def _apply(self, event_id: int, kz: str, project: str, ops: list[dict], summary: str) -> dict[str, Any]:
        if self.repo is None:
            r: dict[str, Any] = {"ok": False, "error": "no_repo"}
        else:
            with self._git:
                try:
                    self.repo.ensure()
                    r = self.repo.apply_event(f"{self.instance}-{event_id}", kz, project, ops, self.today(), summary)
                except (GitError, OSError):
                    r = {"ok": False, "error": "sync_failed"}
                except ValueError:  # Text, den git nicht annimmt: ablehnen, sonst blockiert er die Warteschlange
                    r = {"ok": False, "error": "bad_text"}
        if r.get("ok"):
            status = "applied"
            self._snap["at"] = -1e9  # nächster Lesezugriff holt den neuen Stand
        else:
            status = "pending" if r.get("error") in RETRY else "rejected"
        self.store.set_event(event_id, status, {k: v for k, v in r.items() if k != "known"})
        return r

    def retry_pending(self) -> int:
        """Ereignisse, die am Git gescheitert sind, erneut anwenden."""
        n = 0
        for e in self.store.events("pending", 50):
            p = json.loads(e["payload"])
            if not p.get("ops"):
                continue
            person = self.store.person(e["person_id"])
            if self._apply(e["id"], person["kz"], e["project"], p["ops"], p.get("summary", "")).get("ok"):
                n += 1
        return n

    # -- pulse ----------------------------------------------------------------

    def pulse(self, caller, session_id: Any, cwd: str = "", repo: str = "", choice: str = "") -> str:
        sid = self._sid(session_id)
        person = self.store.person(caller.person_id)
        cwd = "" if cwd.startswith("${") else cwd
        if not self.in_scope(person, cwd):
            return ""  # außerhalb des Geltungsbereichs: nichts speichern, nichts sagen
        try:
            row, new = self.store.touch_session(sid, caller.person_id, _clip(cwd, 500), _clip(repo, 200))
        except PermissionError:
            return ""
        choice = _clip(choice, 120)
        if choice.lower() in ("privat", "private"):  # i18n: ok
            self.store.set_session_private(sid)
            return tr("Gemerkt: Diese Sitzung ist privat. {brand} hält nichts davon fest. "
                      "Ruf in dieser Sitzung keine {brand}-Werkzeuge mehr auf.", brand=self.config.brand_name)
        if choice:
            p = self._project(choice)
            if p is None or not self._mine(caller.kz, p):
                raise Refused(tr("Dieses Projekt gibt es nicht, oder es gehört nicht zu {name}.", name=caller.name))
            self.store.set_session_project(sid, p["key"], overwrite=True)
            return tr("Gemerkt: Diese Sitzung gehört zum Projekt {key} ({title}).",
                      key=p["key"], title=p["title"] or p["slug"]) + " " + self._open_line(p)
        if row["private"]:
            return ""
        place = self._place(caller, sid, row["cwd"] or "") if (new or not row["project"]) else None
        parts = [self._greeting(caller, place, sid) + "\n"
                 + tr("Die session_id dieser Sitzung für report ist {sid}.", sid=sid)] if new else []
        news = self._deliver(caller, sid)
        if news:
            parts.append(news)
        return "\n\n".join(parts)

    def _place(self, caller, sid: str, cwd: str) -> tuple[str | None, list[str]]:
        """Projekt der Sitzung aus dem Arbeitsordner; nur ein eindeutiger Treffer wird gemerkt."""
        snap = self.snapshot()
        mine = [p for p in snap["projects"] if self._mine(caller.kz, p)]
        key, _, cands = self.resolve_project(cwd, mine, snap["projects"])
        if key:
            self.store.set_session_project(sid, key)
        return key, cands

    def _open_line(self, p) -> str:
        todo = [t for t in p["tasks"] if not t["done"]][:6]
        if not todo:  # wer was hat, damit niemand doppelt arbeitet
            return ""
        items = "; ".join(
            tr("{ref} „{text}“", ref=t["ref"], text=_clip(t["text"], 90))
            + (f" (@{t['assignee']}" + (tr(", läuft") if t["doing"] else "") + ")" if t["assignee"]
               else " " + tr("(frei)")) for t in todo)
        return tr("Offen in {key}: {items}.", key=p["key"], items=items)

    def _intake(self, caller, sid: str, mine: list, key: str | None) -> str:
        """Startfragen, wörtlich. Jede Option sagt, was nach dem Klick passiert: niemand muss sie erklären."""
        brand, firm = self.config.brand_name, self.config.firm_name
        for_firm = firm or tr("die Firma")
        in_firm = tr("bei {firm}", firm=firm) if firm else tr("in der Firma")
        # Die Bezeichnungen der Optionen kommen im Text mehrfach vor und müssen überall gleich lauten.
        company, private, question = tr("Firmenprojekt"), tr("Privat"), tr("Nur eine Frage")
        new_proj, alone, others = tr("Neues Projekt"), tr("Allein"), tr("Mit anderen")
        internal, customer, public, unknown = tr("Nur intern"), tr("Kunde/Partner"), tr("Öffentlich"), tr("Weiß noch nicht")
        who_head = tr("Mit wem?")
        first = [p for p in mine if p["key"] == key] + [p for p in mine if p["key"] != key]
        projs = [tr("Label „{title}“, Beschreibung „{state}“ (Schlüssel für pulse: {key})",
                    title=_clip(p["title"] or p["slug"], 40), state=self._head(p, [])["state"]["word"], key=p["key"])
                 for p in first[:3]]
        team = [f"{p['name']} ({p['kz']})" for p in self.store.persons() if p["kz"] != caller.kz]
        opt = lambda a, b: tr("Label „{a}“, Beschreibung „{b}“", a=a, b=b)
        q = lambda h, t, opts: tr("header „{h}“, Frage „{t}“, Optionen: {opts}", h=h, t=t, opts="; ".join(opts))
        return "\n".join([
            tr("[{brand}-Startfragen] PFLICHT, bevor du auf die erste Nachricht eingehst: stelle diese Fragen mit "
               "AskUserQuestion, Wortlaut genau wie hier, ohne eigene Erklärung davor. Erst danach bearbeitest du die "
               "Nachricht. Gibt es andere Startfragen im Kontext (zum Beispiel [Team-Intake]), gelten nur diese hier.",
               brand=brand),
            tr("FRAGE 1: {q}.", q=q(tr("Wofür?"), tr("Wofür ist diese Sitzung?"), [
                opt(company, tr("Arbeit für {firm}. Fortschritte landen im Projektstand, den das Team sieht.", firm=for_firm)),
                opt(private, tr("Nichts davon erscheint im Team-Stand.")),
                opt(question, tr("Keine Projektarbeit, nichts wird festgehalten."))])),
            tr("  {private} oder {question}: rufe pulse mit session_id {sid} und choice „privat“ auf. Danach in dieser "
               "Sitzung keine {brand}-Werkzeuge mehr.", private=private, question=question, sid=sid, brand=brand),
            tr("FRAGE 2 (nur bei {company}): {q}. Bestehendes Projekt: rufe pulse mit session_id {sid} und choice = "
               "Schlüssel des Projekts auf. Ein anderes eigenes Projekt tippt der Nutzer über Other.",
               company=company, sid=sid,
               q=q(tr("Projekt"), tr("An welchem Projekt arbeitest du?"),
                   projs + [opt(new_proj, tr("Danach folgen drei kurze Fragen."))])) if projs else
            tr("FRAGE 2 entfällt: Es gibt noch keine eigenen Projekte. Bei {company} gleich weiter mit FRAGE 3.",
               company=company),
            tr("FRAGE 3 (nur bei {new}): frag zuerst im Chat nach dem Projektnamen. Dann EIN AskUserQuestion-"
               "Aufruf mit zwei Fragen: {q1} UND {q2}.", new=new_proj,
               q1=q(who_head, tr("Allein oder mit anderen?"), [
                   opt(alone, tr("Nur du arbeitest daran. Es startet sofort.")),
                   opt(others, tr("Claude schreibt zuerst einen kurzen Plan. Die anderen sehen ihn, du gibst ihn frei."))]),
               q2=q(tr("Ergebnisse"), tr("Wer sieht die Ergebnisse?"), [
                   opt(internal, tr("Nur Leute {in_firm}.", in_firm=in_firm)),
                   opt(customer, tr("Ergebnisse gehen direkt nach draußen.")),
                   opt(public, tr("Website, LinkedIn, Presse.")),
                   opt(unknown, tr("Lässt sich später ändern."))])),
            tr("  ai_act daraus: {internal} = intern, {customer} = kunde, {public} = oeffentlich, {unknown} = offen.",
               internal=internal, customer=customer, public=public, unknown=unknown),
            tr("  {alone}: report mit session_id {sid}, new_project_title = Projektname, ai_act und, wenn genannt, goal.",
               alone=alone, sid=sid),
            tr("  {others}: {how} Dann Skill projekt-konzept und plan mit members und ai_act.", others=others,
               how=tr("beteiligt ist {name}, keine weitere Frage.", name=team[0]) if len(team) == 1 else
               tr("Namen ankreuzen lassen (AskUserQuestion, multiSelect, 2 bis 4 Namen je Frage, bei mehr als 4 "
                  "gleichmäßig auf mehrere Fragen im selben Aufruf verteilen, header „{header} 1/2“ usw.) aus: {team}.",
                  header=who_head, team=", ".join(team))) if team else
            tr("  {others}: Im Team ist noch niemand sonst angelegt. Sag das und lege das Projekt wie bei {alone} an.",
               others=others, alone=alone),
        ])

    def _greeting(self, caller, place: tuple[str | None, list[str]] | None = None, sid: str = "") -> str:
        brand, name, kz = self.config.brand_name, caller.name, caller.kz
        snap = self.snapshot()
        mine = [p for p in snap["projects"] if self._mine(kz, p)]
        lines = [tr("{brand}: Diese Sitzung gehört zu {name} ({kz}). {brand} pflegt den Stand der Projekte, "
                    "niemand führt Listen von Hand.", brand=brand, name=name, kz=kz)]
        person = self.store.person(caller.person_id)
        if sid and person is not None and person["intake"]:
            lines.insert(0, self._intake(caller, sid, mine, (place or (None, []))[0]))
        if mine:
            shown = ", ".join(f"{p['key']} ({p['title'] or p['slug']})" for p in mine[:25])
            lines.append(tr("Projekte von {name}: {shown} und {n} weitere.", name=name, shown=shown, n=len(mine) - 25)
                         if len(mine) > 25 else tr("Projekte von {name}: {shown}.", name=name, shown=shown))
        elif snap.get("stale"):
            lines.append(tr("Die Projektliste ist gerade nicht erreichbar."))
        tasks = [(p["key"], t) for p in snap["projects"] for t in p["tasks"]
                 if not t["done"] and t["assignee"] == kz]
        if tasks:
            lines.append(tr("Offene Aufgaben für {name}: {items}.", name=name, items="; ".join(
                tr("{ref} „{text}“ ({key})", ref=t["ref"], text=_clip(t["text"], 100), key=key) for key, t in tasks[:8])))
        key, cands = place or (None, [])
        if key and (p := self._project(key)):
            lines.append(tr("Diese Sitzung gehört zum Projekt {key} ({title}), erkannt am Arbeitsordner. "
                            "report braucht dann kein project.", key=key, title=p["title"] or p["slug"]))
            if (o := self._open_line(p)):
                lines.append(o)
        elif len(cands) > 1:
            lines.append(tr("Zu welchem Projekt diese Sitzung gehört, ist nicht eindeutig: {candidates}. Frag einmal "
                            "nach und nenne es im ersten report; danach merkt sich {brand} das Projekt.",
                            candidates=", ".join(cands), brand=brand))
        else:
            lines.append(tr("Zu welchem Projekt diese Sitzung gehört, ist offen. Geht es um Projektarbeit, frag einmal "
                            "nach und nenne es im ersten report; danach merkt sich {brand} das Projekt.", brand=brand))
        usual = tr(", üblich: {hint}", hint=self.config.files_hint) if self.config.files_hint else ""
        lines.append(" ".join([
            tr("Nach einem abgeschlossenen Schritt, einer Entscheidung oder einem neuen offenen Punkt hält das "
               "Werkzeug report das fest (project wie oben)."),
            tr("Beginnt die Arbeit an einer offenen Aufgabe, meldet task mit action take das zuerst; gehört sie "
               "schon jemand anderem, nicht anfangen."),
            tr("Sagt {name}, dass jemand aus dem Team etwas übernehmen könnte, gehört das als mention in denselben "
               "Bericht.", name=name),
            tr("Nicht in Berichte gehören Geschäftsgeheimnisse, Zugangsdaten und Namen von Partnern, Kunden oder "
               "Lieferanten."),
            *([tr("Ebenso nicht: {items}.", items=self.config.confidential)] if self.config.confidential else []),
            tr("Geht es um Dateien für jemand anderen, steht immer der Ablageort dabei (Ordnerpfad{usual}), sonst "
               "findet dessen Claude sie nicht.", usual=usual)]))
        lines.append(tr("Neues Projekt mit mehreren Personen: erst ein Konzept über den Skill projekt-konzept und das "
                        "Werkzeug plan; die verantwortliche Person gibt es frei, dann steht es in der Roadmap."))
        lines.append(tr("Team: {people}.", people=self._people_line()))
        if person is not None and person["leitstand"]:
            lines.append(tr("Leitstand: Für {name} ist die Einrichtung des Leitstands (eigene Übersicht in der "
                            "Claude-App) freigeschaltet. Biete sie einmal an, wenn es passt; dafür gibt es den Skill "
                            "leitstand-einrichten. Nicht ungefragt starten.", name=name))
        return "\n".join(lines)

    def _deliver(self, caller, sid: str | None) -> str:
        items = self.store.undelivered(caller.person_id)
        if not items:
            return ""
        names = {p["id"]: p["name"] for p in self.store.persons()}
        out, has_proposal = [], False
        for it in items:
            if it["kind"] == "proposal":
                has_proposal = True
                z = tr("Vorschlag P{id} von {who} im Projekt {project}: „{task}“.", id=it["id"],
                       who=names.get(it["from_person"], "?"), project=it["project"], task=it["task"])
                if it["done_when"]:
                    z += " " + tr("Fertig, wenn: {done_when}.", done_when=it["done_when"])
                if it["where_text"]:
                    z += " " + tr("Ort: {where}.", where=it["where_text"])
            elif it["kind"] == "answer":
                who = names.get(it["to_person"], "?")
                if it["status"] == "accepted":
                    z = tr("{who} hat Vorschlag P{id} angenommen: „{task}“.", who=who, id=it["id"], task=it["task"])
                else:
                    z = tr("{who} hat Vorschlag P{id} abgelehnt: „{task}“.", who=who, id=it["id"], task=it["task"])
                    if it["reason"]:
                        z += " " + tr("Grund: {reason}.", reason=it["reason"])
            else:
                z = tr("Nachricht von {who}: {text}", who=names.get(it["from_person"], "?"), text=it["text"])
            out.append("- " + z)
            self.store.mark_delivered(caller.person_id, it["kind"], it["id"], sid)
        text = tr("{brand}: Neu für {name}:", brand=self.config.brand_name, name=caller.name) + "\n" + "\n".join(out)
        if has_proposal:
            text += "\n" + tr("Über Annahme oder Ablehnung entscheidet {name} selbst. "
                              "Danach trägt das Werkzeug respond die Antwort ein.", name=caller.name)
        return text

    # -- stop_check -----------------------------------------------------------

    def stop_check(self, caller, session_id: Any, stop_hook_active: Any = "") -> str:
        try:
            sid = self._sid(session_id)
        except Refused:
            return ""
        if str(stop_hook_active).strip().lower() in ("true", "1", "yes"):
            return ""  # Claude läuft schon wegen dieses Hooks weiter: keine Schleife
        s = self.store.session(sid)
        if s is None or s["person_id"] != caller.person_id or s["private"]:
            return ""
        since = datetime.fromisoformat(s["last_report"] or s["first_seen"])
        if utcnow() - since < timedelta(minutes=self.config.report_interval_min):
            return ""
        if self.repo is not None and time.monotonic() - self._looked >= LOOKUP_MIN:
            self._looked = time.monotonic()
            try:
                with self._git:  # nur hier, nach der Frist: den neuesten Stand holen, sonst fehlt der direkte Commit
                    self.repo.sync()
            except (GitError, OSError):
                pass
        path = (self._project(s["project"]) or {}).get("path") if s["project"] else None
        if any(c["kz"] == caller.kz and (path is None or path in c["paths"]) for c in self._direct(since)):
            # Claude hat schon direkt in die Roadmap geschrieben: ein Bericht dazu würde Zeilen doppeln.
            # Kennt die Sitzung ihr Projekt, zählt nur ein Commit in dessen Roadmap, sonst jeder dieser Person.
            # ponytail: der Push des Stop-Hooks kommt oft erst nach diesem Aufruf, dann greift es beim nächsten Stop.
            self.store.mark_report(sid)
            return ""
        mins = int((utcnow() - since).total_seconds() // 60)
        reason = " ".join([
            tr("{brand}: Seit {mins} Minuten gibt es aus dieser Sitzung keinen Bericht.",
               brand=self.config.brand_name, mins=mins),
            tr("Halte jetzt mit dem Werkzeug report fest, was erledigt, neu offen oder entschieden ist, "
               "und nenne erwähnte Kolleginnen und Kollegen als mention."),
            tr("Gab es nichts Festhaltenswertes, rufe report mit nothing=true auf."),
            tr("Die session_id für report ist {sid}.", sid=sid)])
        # additionalContext setzt die Unterhaltung fort, ohne dass Claude Code einen Hook-Fehler anzeigt
        return json.dumps({"hookSpecificOutput": {"hookEventName": "Stop", "additionalContext": reason}},
                          ensure_ascii=False)

    # -- report ---------------------------------------------------------------

    def report(self, caller, session_id: Any, project: str = "", done: list | None = None,
               opened: list | None = None, decisions: list | None = None, mentions: list | None = None,
               stand: str = "", nothing: bool = False, new_project_title: str = "", goal: str = "",
               ai_act: str = "") -> str:
        explicit = bool(str(session_id or "").strip())  # ohne Kennung: geratene Sitzung, kein Projekt daraus
        sid = self._sid_or_recent(caller, session_id)
        ai_act = _ai_act(ai_act)
        try:
            row, _ = self.store.touch_session(sid, caller.person_id)
        except PermissionError:
            raise Refused(tr("Diese session_id gehört zu einer anderen Person.")) from None
        if row["private"]:
            raise Refused(tr("Diese Sitzung ist privat. Davon hält {brand} nichts fest.", brand=self.config.brand_name))
        from_session = not str(project or "").strip() and explicit and bool(row["project"])
        if from_session:
            project = row["project"]
        if nothing:
            self.store.mark_report(sid)
            return tr("Notiert: nichts zu berichten.")
        if any(len(x or []) > MAX_LIST for x in (done, opened, decisions, mentions)):
            raise Refused(guard.message([{"rule": "too_many"}], self.config.lang))
        done = [_clip(x, 400) for x in (done or []) if _clip(x, 400)]
        opened = [_clip(x, 400) for x in (opened or []) if _clip(x, 400)]
        decisions = [_clip(x, 400) for x in (decisions or []) if _clip(x, 400)]
        stand = _clip(stand, 400)
        goal = _clip(goal, 400)
        if goal and not decisions and not new_project_title:  # ein neues Ziel ist eine Entscheidung: der Grund gehört dazu
            raise Refused(tr("Ein neues Ziel braucht eine Zeile in decisions: was sich ändert und warum."))
        ment = [{k: _clip((m or {}).get(k), 400) for k in ("person", "task", "done_when", "where")}
                for m in (mentions or [])]
        if not (done or opened or decisions or ment or stand or goal or new_project_title):
            raise Refused(tr("Der Bericht ist leer. Gab es nichts zu berichten, rufe report mit nothing=true auf."))

        free = ([d for d in done if not REF.match(d)] + opened + decisions + ([stand] if stand else [])
                + ([goal] if goal else [])
                + [m[k] for m in ment for k in ("task", "done_when", "where") if m[k]])
        self._guard(caller.person_id, "report.guard", free)

        targets = []
        for m in ment:
            if not m["task"]:
                raise Refused(tr("Jede mention braucht eine Aufgabe (task)."))
            self._require_location(m["task"] + " " + m["done_when"], m["where"])
            p = self._person(m["person"])
            if p is None:
                raise Refused(tr("Eine erwähnte Person ist im Team nicht bekannt. Bekannt sind: {people}. "
                                 "Frag nach, wer gemeint ist.", people=self._people_line()))
            targets.append(p)

        project = _clip(project, 120)
        proj = self._project(project)
        created = proj is None and bool(new_project_title)
        if created:
            project = self._create_project(caller, new_project_title, ai_act)
            proj = self._project(project)
        if proj is None:
            self._look_again()
            proj = self._project(project)
        if proj is not None and not self._visible(caller, proj):
            proj = None  # fremdes eigenes Projekt ohne Freigabe: wie nicht vorhanden, auch kein Hinweis darauf
        if proj is None:
            mine = [p["key"] for p in self.snapshot()["projects"] if self._mine(caller.kz, p)][:40]
            raise Refused(tr("Dieses Projekt gibt es nicht. Projekte von {name}: {projects}. Für ein neues Projekt "
                             "new_project_title setzen. Im Zweifel einmal nachfragen, zu welchem Projekt die Arbeit "
                             "gehört.", name=caller.name, projects=", ".join(mine) or tr("noch keine")))

        # Teamprojekt: nur Beteiligte schreiben. Ein freigegebenes eigenes Projekt nimmt Berichte von allen an.
        if self._owner(proj) is None and caller.kz not in self._members(proj) and (
                done or opened or decisions or stand or goal or any(x["id"] == caller.person_id for x in targets)):
            raise Refused(tr("Nur Beteiligte schreiben in dieses Projekt. Für andere: report nur mit mention."))
        if explicit:
            self.store.set_session_project(sid, project, overwrite=True)
        by_ref = {t["ref"]: t for t in proj["tasks"]}
        ops: list[dict] = []
        for d in done:
            ops.append({"op": "done", "id": d} if REF.match(d) else {"op": "done_new", "text": d})
        for o in opened:
            ops.append({"op": "open", "text": o, "by": caller.kz, "via": "claude"})
        for m, p in zip(ment, targets):
            if p["id"] == caller.person_id:  # sich selbst etwas vornehmen: direkt eine Aufgabe
                ops.append({"op": "open", "text": m["task"], "assignee": caller.kz, "by": caller.kz, "via": "claude"})
        for d in decisions:
            ops.append({"op": "decision", "text": d})
        if stand:
            ops.append({"op": "stand", "text": stand})
        if goal:
            ops.append({"op": "goal", "text": goal})

        summary = _clip(tr("{done} erledigt, {opened} offen, {decisions} entschieden",
                           done=len(done), opened=len(opened), decisions=len(decisions)), 60)
        payload = {"done": done, "opened": opened, "decisions": decisions, "mentions": ment, "stand": stand,
                   "ops": ops, "summary": summary}
        event_id = self.store.add_event(caller.person_id, sid, "report", project, payload)
        result = self._apply(event_id, caller.kz, project, ops, summary) if ops else {"ok": True, "results": []}

        out = [tr("Projekt {project} angelegt.", project=project)] if created else []
        if result.get("ok"):
            res = result.get("results", [])
            new_ids = [r["id"] for r, op in zip(res, ops) if r.get("ok") and op["op"] in ("open", "done_new")]
            bad = [op.get("id") for r, op in zip(res, ops) if not r.get("ok") and op["op"] == "done"]
            n_ok = sum(1 for r in res if r.get("ok"))
            if ops:
                out.append(tr("Eingetragen in {project} (Projekt dieser Sitzung): {ok} von {total} Einträgen.",
                              project=project, ok=n_ok, total=len(ops)) if from_session else
                           tr("Eingetragen in {project}: {ok} von {total} Einträgen.",
                              project=project, ok=n_ok, total=len(ops)))
                if new_ids:
                    out[-1] += " " + tr("Neue Kennungen: {ids}.", ids=", ".join(new_ids))
            if bad:
                out.append(tr("Unbekannte Kennung: {ids}. Die gültigen Kennungen zeigt status mit scope project:{project}.",
                              ids=", ".join(bad), project=project))
            # wer die Aufgabe vergeben hat, erfährt vom Abschluss
            for r, op in zip(res, ops):
                t = by_ref.get(op.get("id")) if op["op"] == "done" and r.get("ok") else None
                giver = self._person(t["by"]) if t and t.get("by") else None
                if giver is not None and giver["id"] != caller.person_id:
                    self.store.add_message(caller.person_id, giver["id"],
                                           tr("Erledigt: „{text}“ ({project}).", text=_clip(t["text"], 200), project=project))
        elif result.get("error") in RETRY:
            out.append(tr("Der Bericht ist gespeichert. Die Roadmap ist gerade nicht erreichbar, "
                          "der Eintrag folgt automatisch."))
        else:
            out.append(tr("Der Bericht ist gespeichert, aber kein Eintrag konnte in die Roadmap geschrieben werden."))

        for m, p in zip(ment, targets):
            if p["id"] != caller.person_id:
                pid = self.store.add_proposal(caller.person_id, p["id"], project, m["task"], m["done_when"], m["where"],
                                             via="claude")
                out.append(tr("Vorschlag P{pid} an {name} gesendet. Eine Aufgabe wird daraus erst mit der Annahme.",
                              pid=pid, name=p["name"]))
        self.store.mark_report(sid)
        self.store.audit(f"person:{caller.person_id}", "report", project,
                         "ok" if result.get("ok") else str(result.get("error")))
        return " ".join(out)

    def task(self, caller, session_id: Any, ref: str, action: str, project: str = "", text: str = "",
             reason: str = "") -> str:
        """take: ich mache das (läuft, @ich). drop: wieder frei. retext: Text ändern. discard: verwerfen mit Grund."""
        explicit = bool(str(session_id or "").strip())
        sid = self._sid_or_recent(caller, session_id)
        try:
            row, _ = self.store.touch_session(sid, caller.person_id)
        except PermissionError:
            raise Refused(tr("Diese session_id gehört zu einer anderen Person.")) from None
        project = _clip(project, 120) or (row["project"] if explicit else "") or ""
        p = self._project(project)
        if p is None and project:
            self._look_again()
            p = self._project(project)
        if p is None:
            mine = [x["key"] for x in self.snapshot()["projects"] if self._mine(caller.kz, x)][:40]
            raise Refused(tr("Projekt fehlt oder ist unbekannt. Projekte von {name}: {projects}.",
                             name=caller.name, projects=", ".join(mine) or tr("noch keine")))
        if caller.kz not in self._members(p):
            raise Refused(tr("Nur Beteiligte ändern Aufgaben. Für andere: report mit mention."))
        ref, action = _clip(ref, 20), _clip(action, 10)
        t = next((x for x in p["tasks"] if x["ref"] == ref and not x["done"]), None)
        if t is None:
            raise Refused(tr("Diese offene Aufgabe gibt es in {key} nicht. Die Kennungen zeigt status mit "
                             "scope project:{key}.", key=p["key"]))
        owner = self._person(t["assignee"]) if t["assignee"] else None
        other = owner is not None and owner["id"] != caller.person_id
        name = owner["name"] if owner else ""
        if action == "take":
            self._not_asked(p["key"], t, caller)
            if other:  # niemand fängt doppelt an
                raise Refused((tr("„{text}“ gehört {name} und läuft gerade.", text=_clip(t["text"], 80), name=name)
                               if t["doing"] else tr("„{text}“ gehört {name}.", text=_clip(t["text"], 80), name=name))
                              + " " + tr("Nicht doppelt anfangen: {caller} soll {name} fragen, "
                                         "oder report schlägt mit mention eine Übergabe vor.",
                                         caller=caller.name, name=name))
            ops = [{"op": "update", "id": ref, "doing": True, "assignee": caller.kz}]
        elif action == "drop":
            if other:
                raise Refused(tr("Die Aufgabe gehört {name}, nicht {caller}.", name=name, caller=caller.name))
            ops = [{"op": "update", "id": ref, "doing": False, "assignee": ""}]
        elif action == "retext":
            text = _clip(text, 400)
            if not text:
                raise Refused(tr("retext braucht den neuen Text."))
            self._guard(caller.person_id, "task.guard", [text])
            ops = [{"op": "retext", "id": ref, "text": text}]
        elif action == "discard":
            reason = _clip(reason, 300)
            if not reason:
                raise Refused(tr("discard braucht einen Grund (reason)."))
            self._guard(caller.person_id, "task.guard", [reason])
            ops = [{"op": "discard", "id": ref, "reason": reason}]
        else:
            raise Refused(tr("action ist take, drop, retext oder discard."))
        if explicit:
            self.store.set_session_project(sid, p["key"], overwrite=True)
        summary = _clip(f"{action} {t['text']}", 60)
        event_id = self.store.add_event(caller.person_id, sid, "task", p["key"], {"ops": ops, "summary": summary})
        r = self._apply(event_id, caller.kz, p["key"], ops, summary)
        if not r.get("ok"):
            if r.get("error") in RETRY:
                return tr("Gespeichert. Die Roadmap ist gerade nicht erreichbar, der Eintrag folgt automatisch.")
            raise Refused(tr("Das ließ sich nicht in die Roadmap schreiben."))
        new = next((x.get("id") for x in r.get("results", []) if x.get("id")), ref)
        return {"take": tr("Übernommen: {new} läuft jetzt bei {name}. Andere Sitzungen sehen das.", new=new, name=caller.name),
                "drop": tr("Abgegeben: {new} ist wieder frei.", new=new),
                "retext": tr("Text von {new} geändert.", new=new),
                "discard": tr("Verworfen: „{text}“, Grund steht unter Entscheidungen.", text=_clip(t["text"], 80))}[action]

    # -- Konzept neuer Teamprojekte (plan, draft) ---------------------------------

    def plan(self, caller, title: str, members: list | None, goal: str, phases: list | None, scope: str = "",
             owner: str = "", project: str = "", draft_id: Any = "", ai_act: str = "") -> str:
        """Entwurf für ein Teamprojekt. Landet erst nach Freigabe durch die verantwortliche Person in der Roadmap."""
        ai_act = _ai_act(ai_act)
        kzs = {caller.kz}
        for m in members or []:
            p = self._person(m)
            if p is None:
                raise Refused(tr("Unbekannte Person in members. Bekannt sind: {people}.", people=self._people_line()))
            kzs.add(p["kz"])
        if len(kzs) < 2:
            raise Refused(tr("Ein Konzept gibt es nur für Teamprojekte (mindestens zwei Personen). Ein eigenes Projekt "
                             "legt report mit new_project_title an."))
        d0 = self._draft(draft_id) if str(draft_id or "").strip() else None
        if d0 is not None and caller.person_id != d0["owner"]:
            own = self.store.person(d0["owner"])  # Überarbeitung durch den Autor: die Verantwortung bleibt
        else:
            own = self._person(owner) if str(owner or "").strip() else self.store.person(caller.person_id)
        if own is None or own["kz"] not in kzs:
            raise Refused(tr("Die verantwortliche Person (owner) muss zu members gehören."))
        title, goal, scope = _clip(title, 80), _clip(goal, 400), _clip(scope, 400)
        if not title or not goal:
            raise Refused(tr("Titel und Ziel fehlen."))
        clean: list[dict] = []
        for ph in (phases or [])[:9]:
            ph = ph or {}
            steps = []
            for st in (ph.get("steps") or [])[:16]:
                st = st or {}
                who = self._person(st.get("who")) if str(st.get("who") or "").strip() else None
                if str(st.get("who") or "").strip() and (who is None or who["kz"] not in kzs):
                    raise Refused(tr("Jedes who muss eine Person aus members sein."))
                if _clip(st.get("text"), 300):
                    steps.append({"text": _clip(st.get("text"), 300), "done_when": _clip(st.get("done_when"), 200),
                                  "who": who["kz"] if who else ""})
            if _clip(ph.get("name"), 80) and steps:
                clean.append({"name": _clip(ph.get("name"), 80), "steps": steps})
        if not clean or len(clean) > 8 or sum(len(x["steps"]) for x in clean) > 60:
            raise Refused(tr("phases braucht 1 bis 8 Phasen mit Schritten, höchstens 15 je Phase und 60 insgesamt."))
        self._guard(caller.person_id, "plan.guard", [title, goal, scope] + [x["name"] for x in clean]
                    + [v for x in clean for st in x["steps"] for v in (st["text"], st["done_when"]) if v])
        snap = self.snapshot()
        if _clip(project, 120):
            p = self._project(project)
            if p is None or caller.kz not in self._members(p):
                raise Refused(tr("Dieses Projekt gibt es nicht, oder es gehört nicht zu {name}.", name=caller.name))
            if not roadmap.blank(p):
                raise Refused(tr("{key} hat schon Inhalt (Aufgaben, Ziel, Stand oder Entscheidungen). "
                                 "Ein Konzept gibt es nur für neue Projekte.", key=p["key"]))
            key = p["key"]
        else:
            slug = _slug(title)
            same = [p["key"] for p in snap["projects"] if p["slug"] == slug]
            if same:  # keine Dublette, auch nicht in einem anderen Ordner
                raise Refused(tr("Ein Projekt dieses Namens gibt es schon: {same}. Gehört der Plan dazu, "
                                 "project setzen (nur wenn es noch keine Aufgaben hat); sonst einen anderen Titel "
                                 "wählen.", same=", ".join(same)))
            key = f"{'-'.join(sorted(kzs))}/{slug}"
        did = None
        if d0 is not None:
            d = d0
            if d["status"] != "draft" or caller.person_id not in (d["author"], d["owner"]):
                raise Refused(tr("Diesen Entwurf können nur Autor oder Verantwortliche überarbeiten, solange er offen ist."))
            did = d["id"]
        elif any(d["project"] == key for d in self.store.drafts()):
            raise Refused(tr("Für {key} gibt es schon einen offenen Entwurf. Zum Überarbeiten draft_id setzen.", key=key))
        did = self.store.save_draft(did, caller.person_id, own["id"], key, title, ",".join(sorted(kzs)),
                                    json.dumps({"goal": goal, "scope": scope, "phases": clean, "ai_act": ai_act or (
                                        json.loads(d0["payload"]).get("ai_act", "") if d0 is not None else "")},
                                        ensure_ascii=False))
        for kz in sorted(kzs - {caller.kz}):
            self.store.add_message(caller.person_id, self._person(kz)["id"],
                                   tr("Konzept D{id} „{title}“ ({key}) zur Durchsicht. Ziel: {goal} Lesen: draft mit "
                                      "action read. Antwort: action ok oder comment. Freigeben kann {owner}.",
                                      id=did, title=title, key=key, goal=goal, owner=own["name"]))
        return tr("Entwurf D{id} für {key} gespeichert. Die Beteiligten bekommen ihn bei ihrer nächsten Eingabe. "
                  "Freigeben kann {owner}, erst danach steht er in der Roadmap.", id=did, key=key, owner=own["name"])

    def _draft(self, draft_id: Any):
        try:
            d = self.store.draft(int(str(draft_id).strip().lstrip("Dd")))
        except ValueError:
            d = None
        if d is None:
            raise Refused(tr("Diesen Entwurf gibt es nicht."))
        return d

    def draft_view(self, d) -> dict[str, Any]:
        kz = {p["id"]: p["kz"] for p in self.store.persons()}
        pay = json.loads(d["payload"])
        revs = [{"kz": kz.get(r["person_id"], "?"), "kind": r["kind"], "text": r["text"] or "",
                 "current": r["version"] == d["version"], "at": r["created"]} for r in self.store.reviews(d["id"])]
        members = d["members"].split(",")
        oks = {r["kz"] for r in revs if r["kind"] == "ok" and r["current"]}
        return {"id": d["id"], "key": d["project"], "title": d["title"], "members": members, "status": d["status"],
                "owner": kz.get(d["owner"]), "author": kz.get(d["author"]), "version": d["version"],
                "goal": pay["goal"], "scope": pay["scope"], "phases": pay["phases"], "ai_act": pay.get("ai_act", ""),
                "reviews": revs,
                "ok": sorted(oks), "missing": [m for m in members if m not in oks and m != kz.get(d["owner"])],
                "updated": d["updated"]}

    def draft(self, caller, draft_id: Any, action: str, text: str = "") -> str:
        d = self._draft(draft_id)
        v = self.draft_view(d)
        if caller.kz not in v["members"]:
            raise Refused(tr("Diesen Entwurf sehen nur die Beteiligten."))
        action = _clip(action, 10)
        if action == "read":
            lines = [tr("Konzept D{id} (Version {version}, {status}) für {key} „{title}“. "
                        "Verantwortlich: {owner}. Beteiligt: {members}.", id=v["id"], version=v["version"],
                        status=v["status"], key=v["key"], title=v["title"], owner=v["owner"],
                        members=", ".join(v["members"])), tr("Ziel: {goal}", goal=v["goal"])]
            if v["scope"]:
                lines.append(tr("Abgrenzung: {scope}", scope=v["scope"]))
            for n, ph in enumerate(v["phases"], 1):
                lines.append(tr("Phase {n}: {name}", n=n, name=ph["name"]))
                lines += [f"- {st['text']}"
                          + (" " + tr("(fertig, wenn: {done_when})", done_when=st["done_when"]) if st["done_when"] else "")
                          + (f" [{st['who']}]" if st["who"] else "") for st in ph["steps"]]
            lines += [(tr("Durchsicht: {kz} passt", kz=r["kz"]) if r["kind"] == "ok"
                       else tr("Durchsicht: {kz} Kommentar: {text}", kz=r["kz"], text=r["text"]))
                      + ("" if r["current"] else " " + tr("(frühere Version)")) for r in v["reviews"]]
            if v["missing"]:
                lines.append(tr("Noch keine Antwort von: {names}.", names=", ".join(v["missing"])))
            return "\n".join(lines)
        if d["status"] != "draft":
            raise Refused(tr("Der Entwurf ist schon freigegeben.") if d["status"] == "released"
                          else tr("Der Entwurf ist schon verworfen."))
        notify = lambda msg, to: [self.store.add_message(caller.person_id, self._person(k)["id"], msg)
                                  for k in to if k != caller.kz and self._person(k)]
        if action in ("ok", "comment"):
            text = _clip(text, 400)
            if action == "comment" and not text:
                raise Refused(tr("comment braucht den Text."))
            if text:
                self._guard(caller.person_id, "draft.guard", [text])
            if sum(r["person_id"] == caller.person_id and r["version"] == d["version"]
                   for r in self.store.reviews(d["id"])) >= MAX_REVIEWS:
                raise Refused(guard.message([{"rule": "too_many"}], self.config.lang))
            self.store.add_review(d["id"], caller.person_id, d["version"], action, text)
            notify(tr("Zu Konzept D{id} „{title}“: passt.", id=d["id"], title=d["title"]) if action == "ok"
                   else tr("Zu Konzept D{id} „{title}“: Kommentar: {text}", id=d["id"], title=d["title"], text=text),
                   {v["owner"], v["author"]})
            return tr("Notiert.") + " " + (tr("Verantwortlich und Autor erfahren es.") if action == "ok" else
                                           tr("Der Autor kann den Entwurf mit plan und draft_id überarbeiten."))
        if action == "discard":
            if caller.person_id not in (d["owner"], d["author"]):
                raise Refused(tr("Verwerfen können nur Autor oder Verantwortliche."))
            self.store.set_draft_status(d["id"], "draft", "discarded")
            notify(tr("Konzept D{id} „{title}“ wurde verworfen.", id=d["id"], title=d["title"]), v["members"])
            return tr("Konzept D{id} verworfen.", id=d["id"])
        if action != "release":
            raise Refused(tr("action ist read, ok, comment, release oder discard."))
        if caller.person_id != d["owner"]:
            raise Refused(tr("Freigeben kann nur die verantwortliche Person ({owner}).", owner=v["owner"]))
        return self._release(caller, d, v)

    def _release(self, caller, d, v) -> str:
        folder, slug = v["key"].split("/", 1)
        plan = {"title": v["title"], "members": v["members"], "owner": v["owner"], "author": v["author"],
                "goal": v["goal"], "scope": v["scope"], "draft": v["id"], "ai_act": v["ai_act"],
                "phases": [{"name": ph["name"], "steps": [{**st, "want": st["who"],
                                                           "who": st["who"] if st["who"] == v["owner"] else ""}
                                                          for st in ph["steps"]]} for ph in v["phases"]]}
        if self.repo is None:
            raise Refused(tr("Die Projektablage ist nicht eingerichtet."))
        with self._git:
            try:
                self.repo.ensure()
                r = self.repo.write_plan(folder, slug, lambda old: roadmap.render_plan(plan, self.today(), old),
                                         caller.kz, f"{self.instance}-plan-{d['id']}")
            except (GitError, OSError):
                r = {"ok": False, "error": "sync_failed"}
        if not r.get("ok"):
            if r.get("error") == "not_blank":
                raise Refused(tr("{key} hat inzwischen Aufgaben. Der Plan wurde nicht geschrieben.", key=v["key"]))
            raise Refused(tr("Die Roadmap ist gerade nicht erreichbar. Bitte gleich noch einmal freigeben."))
        if not self.store.set_draft_status(d["id"], "draft", "released"):
            return tr("Konzept D{id} war schon freigegeben.", id=d["id"])
        self.store.audit(f"person:{caller.person_id}", "draft.release", v["key"], "ok")
        sent = 0
        for st in r.get("steps", []):
            to = self._person(st.get("want")) if st.get("want") else None
            if to is not None and to["kz"] != caller.kz:  # Aufgabe für jemand anderen: Vorschlag mit Annahme
                self.store.add_proposal(caller.person_id, to["id"], v["key"], st["text"], st["done_when"],
                                        "", via="claude", ref=st["ref"])
                sent += 1
        for kz in v["members"]:
            p = self._person(kz)
            if p and kz != caller.kz:
                self.store.add_message(caller.person_id, p["id"], tr("Konzept D{id} ist freigegeben. "
                                                                     "Die Roadmap steht in {key}.", id=d["id"], key=v["key"]))
        self.snapshot(force=True)
        n = sum(len(ph["steps"]) for ph in v["phases"])
        return (tr("Freigegeben. {key} steht mit {steps} Schritten in {phases} Phasen in der Roadmap.",
                   key=v["key"], steps=n, phases=len(v["phases"]))
                + (" " + trn(sent, "{n} Vorschlag an Beteiligte verschickt.", "{n} Vorschläge an Beteiligte verschickt.")
                   if sent else ""))

    def _not_asked(self, key: str, t, caller) -> None:
        """Liegt die Aufgabe als offener Vorschlag bei jemand anderem, fängt niemand sonst sie an."""
        r = self.store._one("SELECT to_person FROM proposals WHERE project = ? AND ref = ? AND status = 'open'",
                            (key, t["ref"]))
        if r is not None and r["to_person"] != caller.person_id:
            raise Refused(tr("„{text}“ liegt als Vorschlag bei {name}. Nicht doppelt anfangen.",
                             text=_clip(t["text"], 80), name=self.store.person(r["to_person"])["name"]))

    def _create_project(self, caller, title: str, ai_act: str = "") -> str:
        title = _clip(title, 80)
        self._guard(caller.person_id, "project.guard", [title])
        slug = _slug(title)
        if not slug:
            raise Refused(tr("Der Projekttitel ergibt keinen gültigen Ordnernamen."))
        if self.repo is None:
            raise Refused(tr("Die Projektablage ist nicht eingerichtet."))
        event_id = self.store.add_event(caller.person_id, None, "project", f"{caller.kz}/{slug}", {"title": title})
        with self._git:
            try:
                self.repo.ensure()
                r = self.repo.create_project(caller.kz, slug, title, caller.kz, self.today(),
                                             f"{self.instance}-{event_id}", ai_act)
            except (GitError, OSError):
                r = {"ok": False, "error": "sync_failed"}
        ok = bool(r.get("ok")) or r.get("error") == "exists"
        self.store.set_event(event_id, "applied" if ok else "rejected", r)
        if not ok:
            raise Refused(tr("Das Projekt konnte nicht angelegt werden. Bitte später erneut versuchen."))
        self.snapshot(force=True)
        return f"{caller.kz}/{slug}"

    # -- respond, tell ----------------------------------------------------------

    def respond(self, caller, proposal_id: Any, accept: bool, reason: str = "") -> str:
        try:
            pid = int(str(proposal_id).lstrip("Pp"))
        except ValueError:
            raise Refused(tr("Die Nummer des Vorschlags fehlt.")) from None
        p = self.store.proposal(pid)
        if p is None or p["to_person"] != caller.person_id:
            raise Refused(tr("Diesen Vorschlag gibt es für {name} nicht.", name=caller.name))
        if p["status"] != "open":
            raise Refused(tr("Dieser Vorschlag ist schon beantwortet."))
        reason = _clip(reason, 300)
        if reason:
            self._guard(caller.person_id, "respond.guard", [reason])
        if not self.store.answer_proposal(pid, caller.person_id, "accepted" if accept else "declined", reason):
            raise Refused(tr("Dieser Vorschlag ist schon beantwortet."))
        giver = self.store.person(p["from_person"])
        self.store.audit(f"person:{caller.person_id}", "proposal.answer", f"proposal:{pid}",
                         "accepted" if accept else "declined")
        if not accept:
            return tr("Vorschlag P{pid} abgelehnt. {name} erfährt es bei der nächsten Eingabe.", pid=pid, name=giver["name"])
        text = p["task"] + (" " + tr("Fertig, wenn: {done_when}", done_when=p["done_when"]) if p["done_when"] else "")
        new = [{"op": "open", "text": _clip(text, 300), "assignee": caller.kz, "by": giver["kz"], "via": p["via"]}]
        # Vorschlag aus einem freigegebenen Plan: die Zeile steht schon, nur die Person kommt dazu
        ops = [{"op": "update", "id": p["ref"], "assignee": caller.kz}] if p["ref"] else new
        summary = tr("Aufgabe von {kz} angenommen", kz=giver["kz"])
        event_id = self.store.add_event(caller.person_id, None, "accept", p["project"],
                                        {"proposal": pid, "ops": ops, "summary": summary})
        r = self._apply(event_id, caller.kz, p["project"], ops, summary)
        if p["ref"] and r.get("ok") and not all(x.get("ok") for x in r.get("results", [])):
            event_id = self.store.add_event(caller.person_id, None, "accept", p["project"],  # Zeile weg: neu anlegen
                                            {"proposal": pid, "ops": new, "summary": summary})
            r = self._apply(event_id, caller.kz, p["project"], new, summary)
        if r.get("ok"):
            tid = next((x.get("id") for x in r.get("results", []) if x.get("ok")), "")
            return (tr("Vorschlag P{pid} angenommen. Die Aufgabe steht als {tid} in {project}.",
                       pid=pid, tid=tid, project=p["project"])
                    + (" " + tr("Ort: {where}.", where=p["where_text"]) if p["where_text"] else ""))
        return tr("Vorschlag P{pid} angenommen. Der Eintrag in die Roadmap folgt, sobald sie erreichbar ist.", pid=pid)

    def tell(self, caller, person: Any, text: Any, location: Any = "") -> str:
        to = self._person(person)
        if to is None:
            raise Refused(tr("Diese Person ist im Team nicht bekannt. Bekannt sind: {people}.", people=self._people_line()))
        text = _clip(text, 2000)
        if not text:
            raise Refused(tr("Die Nachricht ist leer."))
        location = _clip(location, 300)
        self._guard(caller.person_id, "tell.guard", [text, location], max_len=2000)
        self._require_location(text, location)
        if location:
            text = tr("{text} Ablageort: {location}", text=text, location=location)
        self.store.add_message(caller.person_id, to["id"], text)
        return tr("Nachricht an {name} gespeichert. Sie kommt bei der nächsten Eingabe dort an.", name=to["name"])

    # -- Lesen ----------------------------------------------------------------

    def status(self, caller, scope: str = "me") -> dict[str, Any]:
        scope = _clip(scope, 140) or "me"
        snap = self.snapshot()
        names = {p["id"]: p for p in self.store.persons()}
        if scope == "me":
            return {
                "me": {"kz": caller.kz, "name": caller.name, "role": caller.role},
                "tasks": [{"ref": t["ref"], "text": t["text"], "project": p["key"], "by": t["by"], "via": t["via"], "due": t["due"]}
                          for p in snap["projects"] for t in p["tasks"] if not t["done"] and t["assignee"] == caller.kz],
                "proposals_for_me": [self._proposal_view(r, names) for r in self.store.proposals_for(caller.person_id)],
                "proposals_from_me": [self._proposal_view(r, names) for r in self.store.proposals_from(caller.person_id)],
                "stale": bool(snap.get("stale")),
            }
        if scope == "team":
            return {"people": self.people(caller), "stale": bool(snap.get("stale"))}
        if scope.startswith("project:"):
            p = self._project(scope[8:].strip())
            if p is None:
                raise Refused(tr("Dieses Projekt gibt es nicht."))
            owner = self._owner(p)
            if owner is not None and owner != caller.kz and p["key"] not in self.store.shared_keys():
                raise Refused(tr("Dieses Projekt ist nicht für das Team freigegeben."))
            return {"key": p["key"], "title": p["title"], "status": p["frontmatter"].get("status", ""),
                    "members": p["frontmatter"].get("mitglieder", []), "goal": p["goal"], "stand": p["stand"],
                    "open": [{"ref": t["ref"], "text": t["text"], "assignee": t["assignee"], "by": t["by"], "via": t["via"],
                              "due": t["due"]} for t in p["tasks"] if not t["done"]][:60],
                    "decisions": p["decisions"][:5], "changed": p["changed"]}
        if scope == "leitstand":
            person = self.store.person(caller.person_id)
            if person is None or not person["leitstand"]:
                raise Refused(tr("Die Leitstand-Einrichtung ist für dich nicht freigeschaltet."))
            # Nur Projekte, in denen die Person Mitglied ist: eigene und Teamprojekte. Eigene Projekte anderer nie,
            # auch nicht freigegebene (der Leitstand zeigt die eigene Arbeit).
            return {"firm": self.config.firm_name, "stale": bool(snap.get("stale")), "projects": [
                {"key": p["key"], "slug": p["slug"], "title": p["title"] or p["slug"],
                 "roadmap": f"projekte/{p['key']}/roadmap.md", "team": self._owner(p) is None,
                 "status": p["frontmatter"].get("status", ""), "changed": p["changed"]}
                for p in snap["projects"] if self._mine(caller.kz, p)]}
        raise Refused(tr("scope ist me, team, leitstand oder project:<Schlüssel>."))

    @staticmethod
    def _phases(tasks) -> list[dict[str, Any]]:
        """Phasen in Reihenfolge, mit offenen und erledigten Aufgaben. Aufgaben ohne Phase zählen nicht."""
        out: dict[str, dict[str, Any]] = {}
        for t in tasks:
            if t.get("phase"):
                ph = out.setdefault(t["phase"], {"name": t["phase"], "open": 0, "done": 0})
                ph["done" if t["done"] else "open"] += 1
        return list(out.values())

    def signals(self) -> dict[str, dict[str, Any]]:
        """Je Kürzel: letztes Signal aus Claude, Sitzungen und Sitzungen mit Bericht (14 Tage), letzte Änderung in git."""
        since = (datetime.fromisoformat(self.today()) - timedelta(days=14)).date().isoformat()
        kz = {p["id"]: p["kz"] for p in self.store.persons()}
        out: dict[str, dict[str, Any]] = {}
        for r in self.store._all("SELECT person_id, MAX(last_seen) AS seen, SUM(last_seen >= ?) AS n, "
                                 "SUM(last_seen >= ? AND last_report IS NOT NULL) AS rep FROM sessions "
                                 "WHERE private = 0 GROUP BY person_id", (since, since)):
            out.setdefault(kz.get(r["person_id"], "?"), {}).update(
                claude_seen=r["seen"], sessions_14d=r["n"] or 0, reported_14d=r["rep"] or 0)
        try:
            lines = [] if self.repo is None else self.repo.git(
                "log", "-n", "400", "--format=%an%x09%ae%x09%aI%x09%s", "HEAD", "--", "projekte", check=False).splitlines()
        except Exception:  # ponytail: ohne git fehlt nur diese Zeile
            lines = []
        for z in lines:  # neueste zuerst: der erste Treffer je Person ist die letzte Änderung
            an, ae, at, subj = (z.split("\t", 3) + [""] * 4)[:4]
            k = self._commit_who({"author": an, "email": ae, "at": at, "subject": subj}).get("kz")
            if k:
                out.setdefault(k, {}).setdefault("git_seen", at)
        for c in self._direct(datetime.fromisoformat(since).replace(tzinfo=UTC)):
            if c["kz"]:
                o = out.setdefault(c["kz"], {})
                o["direct_14d"] = o.get("direct_14d", 0) + 1
        return out

    def connections(self) -> dict[str, dict[str, Any]]:
        """Je Kürzel: ist Claude angebunden, und kommt aus Claude Code etwas an?
        Quelle sind die Anmeldungen je Programm (OAuth) und die Meldungen der Hooks (pulse, Tabelle sessions).
        level: ok = Plugin verbunden und Sitzung in 7 Tagen, silent = Plugin verbunden, aber keine Sitzung,
        app = nur die Claude-App (Chat ohne Hooks), expired = Anmeldung abgelaufen, none = nie verbunden."""
        now, week = iso(utcnow()), iso(utcnow() - timedelta(days=7))
        kz = {p["id"]: p["kz"] for p in self.store.persons()}
        out: dict[str, dict[str, Any]] = {}
        # ponytail: „zuletzt“ ist die letzte Token-Erneuerung, also auf etwa eine Stunde genau
        for r in self.store._all("SELECT t.person_id, c.info, MAX(t.created) AS last, "
                                 "MAX(t.kind = 'refresh' AND t.revoked_at IS NULL AND t.expires > ?) AS ok "
                                 "FROM oauth_tokens t JOIN oauth_clients c ON c.client_id = t.client_id "
                                 "GROUP BY t.person_id, t.client_id", (now,)):
            try:
                name = json.loads(r["info"]).get("client_name") or ""
            except (TypeError, ValueError):
                name = ""
            k = "code" if name.startswith("Claude Code") else "app"
            o = out.setdefault(kz.get(r["person_id"], "?"), {"code_at": None, "app_at": None, "code_ok": False,
                                                              "app_ok": False, "pulse_at": None})
            o[k + "_at"] = max(o[k + "_at"] or "", r["last"])
            o[k + "_ok"] = o[k + "_ok"] or bool(r["ok"])
        for r in self.store._all("SELECT person_id, MAX(last_seen) AS seen FROM sessions WHERE private = 0 GROUP BY person_id"):
            out.setdefault(kz.get(r["person_id"], "?"), {"code_at": None, "app_at": None, "code_ok": False,
                                                         "app_ok": False})["pulse_at"] = r["seen"]
        for o in out.values():
            o["level"] = ("ok" if (o.get("pulse_at") or "") >= week else "silent") if o["code_ok"] else \
                "app" if o["app_ok"] else "expired" if (o["code_at"] or o["app_at"]) else "none"
        return out

    # Verwaltung: dieselben Wege für Web-Seite (Cookie + CSRF) und Werkzeug admin (OAuth, Artefakt-Seite).

    def admin_people(self) -> list[dict[str, Any]]:
        sig, link, people = self.signals(), self.connections(), []
        for p in self.store._all("SELECT * FROM persons ORDER BY active DESC, kz"):
            devs = [d for d in self.store.devices(p["id"]) if d["revoked_at"] is None]
            people.append({"kz": p["kz"], "name": p["name"], "role": p["role"], "active": bool(p["active"]),
                           "scope": p["scope"] or self.config.scope, "devices": len(devs),
                           "last_seen": max((d["last_seen"] for d in devs), default=None), **sig.get(p["kz"], {}),
                           "link": link.get(p["kz"], {"level": "none"})})
        return people

    def admin_add_person(self, caller: Caller, kz: str, name: str) -> None:
        kz, name = (kz or "").strip().upper(), (name or "").strip()[:80]
        if not KZ_RE.match(kz) or not name:
            raise Refused(tr("Kürzel (2–4 Buchstaben) und Name sind nötig."))
        if self.store.person_by_kz(kz) is not None:
            raise Refused(tr("Dieses Kürzel gibt es schon."))
        pid = self.store.add_person(kz, name)
        self.store.audit(f"person:{caller.person_id}", "person.add", f"person:{pid}", "ok")

    def admin_invite(self, caller: Caller, kz: str) -> str:
        person = self.store.person_by_kz(kz or "")
        if person is None or not person["active"]:
            raise Refused(tr("Diese Person gibt es nicht."))
        token = self.store.create_invite(person["id"])
        self.store.audit(f"person:{caller.person_id}", "invite.create", f"person:{person['id']}", "ok")
        return f"{self.config.base_url}/join/{token}"

    def admin_set_active(self, caller: Caller, kz: str, active: bool) -> None:
        person = self.store.person_by_kz(kz or "")
        if person is None:
            raise Refused(tr("Diese Person gibt es nicht."))
        if person["id"] == caller.person_id and not active:
            raise Refused(tr("Die eigene Person lässt sich nicht sperren."))
        self.store.set_person_active(person["id"], active)
        if not active:
            for d in self.store.devices(person["id"]):
                if d["revoked_at"] is None:
                    self.store.revoke_device(d["id"])
        self.store.audit(f"person:{caller.person_id}", "person.activate" if active else "person.deactivate",
                         f"person:{person['id']}", "ok")

    def diagnose(self, caller: Caller, text: Any) -> str:
        """Fehlerbericht eines Rechners an die Admins (z. B. Windows-Probleme). Zeilenumbrüche bleiben erhalten."""
        text = str(text or "").strip()[:20000]
        if not text:
            raise Refused(tr("Der Bericht ist leer."))
        if not self.store.hit(f"diagnose:{caller.person_id}", 20, 86400):
            raise Refused(tr("Heute sind schon 20 Berichte angekommen. Morgen wieder."))
        self._guard(caller.person_id, "diagnose.guard", [text], max_len=20000)
        self.store.add_diagnostic(caller.person_id, text)
        self.store.audit(f"person:{caller.person_id}", "diagnose", None, "ok")
        return tr("Der Bericht ist angekommen. Die Admins sehen ihn in der Verwaltung.")

    def admin(self, caller: Caller, action: str, kz: str = "", name: str = "", active: bool = True) -> dict[str, Any]:
        """Werkzeug admin. Nur für die Rolle admin; jede Änderung landet im Protokoll."""
        if caller.role != "admin":
            raise Refused(tr("Nur für Admins."))
        if action == "add":
            self.admin_add_person(caller, kz, name)
        elif action == "invite":
            return {"ok": True, "link": self.admin_invite(caller, kz)}
        elif action == "active":
            self.admin_set_active(caller, kz, active)
        elif action == "diagnose":
            return {"ok": True, "diagnostics": [dict(r) for r in self.store.diagnostics()]}
        elif action != "overview":
            raise Refused(tr("action: overview, add, invite, active oder diagnose."))
        return {"ok": True, "people": self.admin_people(), "pending": len(self.store.events("pending", 50)),
                "join_hint": tr("Der Einladungslink gilt 7 Tage und einmal. Nach dem Anmelden führt die Seite durch die Einrichtung.")}

    def _notify_assignments(self) -> None:
        """Teilt ein direkter Commit (nicht vom Server) einer anderen Person eine Aufgabe zu, erfährt sie das
        einmal mit ihrer nächsten Eingabe. Server-Zuteilungen laufen über Vorschläge und melden sich selbst."""
        try:
            orig = self.repo.origins()
        except Exception:  # ponytail: ohne Historie kein Hinweis, nie ein Fehler
            return
        cutoff = utcnow() - timedelta(days=2)  # ältere Zuteilungen sind schon bekannt
        now = {(p["path"], re.sub(r"\s+", " ", t["text"]).strip()): (p, t)
               for p in self._snap["projects"] for t in p["tasks"] if not t["done"] and t["assignee"]}
        for k, h in orig.items():
            tk = h.get("took")
            if not tk or tk["subject"].startswith("dispatchd:") or k not in now:
                continue
            p, t = now[k]
            try:
                if t["assignee"] != tk["assignee"] or datetime.fromisoformat(tk["at"]) < cutoff:
                    continue
            except ValueError:
                continue
            giver, to = self._person(self._commit_who(tk).get("kz")), self._person(t["assignee"])
            if giver is None or to is None or giver["id"] == to["id"]:
                continue
            msg = tr("Hat dir direkt in der Roadmap {key} zugeteilt: {ref} „{text}“.",
                     key=p["key"], ref=t["ref"], text=_clip(t["text"], 200))
            if not self.store.has_message(to["id"], msg):
                self.store.add_message(giver["id"], to["id"], msg)

    def _direct(self, since: datetime) -> list[dict[str, Any]]:
        """Roadmap-Commits seit since, die nicht vom Server kommen (Claude schreibt direkt), mit Kürzel."""
        try:
            lines = [] if self.repo is None else self.repo.git(
                "log", f"--since={since.isoformat()}", "--format=@%x09%an%x09%ae%x09%aI%x09%s", "--name-only",
                "HEAD", "--", "projekte/*/*/roadmap.md", check=False).splitlines()
        except Exception:  # ponytail: ohne git zählt nur der Bericht
            return []
        out, cur = [], None
        for z in lines:
            if z.startswith("@\t"):
                _, an, ae, at, subj = (z.split("\t", 4) + [""] * 5)[:5]
                try:
                    keep = not subj.startswith("dispatchd:") and datetime.fromisoformat(at) >= since
                except ValueError:
                    keep = False
                cur = {**self._commit_who({"author": an, "email": ae, "at": at, "subject": subj}), "paths": []}
                if keep:
                    out.append(cur)
            elif z.strip() and cur is not None:
                cur["paths"].append(z.strip())
        return out

    def _who(self, c) -> dict[str, Any]:
        """Wer hinter einem Commit steht, ohne Zeitpunkt (für den Zeitstrahl)."""
        if not c:
            return {}
        try:
            return {k: v for k, v in self._commit_who(c).items() if k != "at"}
        except Exception:  # ponytail: ohne team.md fehlt nur der Name
            return {}

    def _hist(self, p, t) -> dict[str, Any]:
        """Herkunft aus der git-Historie: made = wer die Aufgabe angelegt hat, took = wer die Zuständigkeit setzte."""
        if self.repo is None:
            return {}
        try:
            h = self.repo.origins().get((p["path"], re.sub(r"\s+", " ", t["text"]).strip()))
        except Exception:  # ponytail: die Historie ist Zusatzwissen, nie ein Grund für einen Fehler
            return {}
        if not h:
            return {}
        out = {"made": self._commit_who(h["made"])}
        tk = h["took"]
        if tk and (tk["at"], tk["subject"]) != (h["made"]["at"], h["made"]["subject"]):
            out["took"] = {**self._commit_who(tk), "assignee": tk["assignee"]}
        return out

    def _commit_who(self, c) -> dict[str, Any]:
        """Commit -> Kürzel und Weg. Dispatchd-Commits nennen das Kürzel; alle anderen kommen aus einer
        Claude-Sitzung (Stop-Hook) und werden über team.md (Spalte GitHub) zugeordnet."""
        out = {"at": c["at"]}
        if c["subject"].startswith("dispatchd: "):
            kz, _, summary = c["subject"][11:].partition(" ")
            word = summary.split(" ", 1)[0]
            # Die Zusammenfassung eines Berichts beginnt je nach Sprache der Instanz mit „3 erledigt“ oder „3 done“.
            out.update(kz=kz, via="claude" if re.match(r"\d+ (?:erledigt|done)|(take|drop|retext|discard) ", summary) else "hand",  # i18n: ok
                       how=word if word in ("start", "assign_me", "take") else "")
            return out
        m = re.match(r"\d+\+([^@]+)@users\.noreply\.github\.com$", c["email"])
        gp = self._git_people()
        kz = gp.get((m.group(1) if m else "").lower()) or gp.get(c["author"].lower())
        out.update(kz=kz, via="claude", **({} if kz else {"name": c["author"]}))
        return out

    def _git_people(self) -> dict[str, str]:
        """GitHub-Kennung (klein) -> Kürzel, aus der Tabelle in team.md der Projektablage."""
        f = self.repo.path / "team.md"
        try:
            mt = f.stat().st_mtime
        except OSError:
            return {}
        if getattr(self, "_gp", (None,))[0] != mt:
            m = {}
            for row in f.read_text(encoding="utf-8", errors="replace").splitlines():
                c = [x.strip() for x in row.split("|")]
                if len(c) > 5 and re.fullmatch(r"[A-Z]{2,3}", c[2]):
                    for h in re.findall(r"([A-Za-z0-9][A-Za-z0-9-]*)(?:\s*\([^)]*\))?", c[4]):
                        if h.lower() != "offen":
                            m[h.lower()] = c[2]
            self._gp = (mt, m)
        return self._gp[1]

    def _proposal_view(self, r, names) -> dict[str, Any]:
        return {"id": r["id"], "from": names[r["from_person"]]["kz"] if r["from_person"] in names else "?",
                "to": names[r["to_person"]]["kz"] if r["to_person"] in names else "?", "project": r["project"],
                "task": r["task"], "done_when": r["done_when"], "where": r["where_text"], "status": r["status"],
                "reason": r["reason"], "created": r["created"], "via": r["via"], "ref": r["ref"]}

    def people(self, caller) -> list[dict[str, Any]]:
        snap = self.snapshot()
        week = (utcnow() - timedelta(days=7)).isoformat()
        active = {s["person_id"] for s in self.store.active_sessions(utcnow() - timedelta(minutes=ACTIVE_MIN))}
        view = self._view(caller)
        link = self.connections()
        out = []
        for p in self.store.persons():
            moved = [x for x in snap["projects"] if self._mine(p["kz"], x) and (x["changed"] or "") >= week
                     and self._shown(x, view)]
            see = self.config.presence == "team" or caller.role == "admin" or caller.person_id == p["id"]
            out.append({
                "kz": p["kz"], "name": p["name"],
                "working_now": (p["id"] in active) if see else None,
                "link": link.get(p["kz"], {}).get("level", "none"),  # nur die Stufe, keine Zeiten (Präsenz privat)
                "projects": [{"key": x["key"], "title": x["title"] or x["slug"], "changed": x["changed"],
                              "next": next((t["text"] for t in x["tasks"] if not t["done"]), None)}
                             for x in moved[:6]],
            })
        return out

    # -- Dashboard ------------------------------------------------------------

    def _age(self, date: str | None) -> int | None:
        try:
            return (datetime.fromisoformat(self.today()) - datetime.fromisoformat(date)).days if date else None
        except ValueError:
            return None

    def state(self, caller) -> dict[str, Any]:
        """Alles, was das Dashboard zeigt. Dieselbe Quelle wie die Werkzeuge."""
        snap = self.snapshot()
        names = {p["id"]: p for p in self.store.persons()}
        open_tasks = [(p, t) for p in snap["projects"] for t in p["tasks"] if not t["done"]]
        view = self._view(caller)
        shared, hidden = view
        shown = {p["key"] for p in snap["projects"] if self._shown(p, view)}
        # Projektliste: Teamprojekte, eigene (mit Schalter) und freigegebene der Kollegen; fremde private nicht.
        listed = [p for p in snap["projects"] if self._owner(p) in (None, caller.kz) or p["key"] in shared]

        def task(p, t):
            h = self._hist(p, t)  # Alter: Datum in der Zeile, sonst der Commit, der die Aufgabe brachte
            age = self._age(t["date"] or (h.get("made") or {}).get("at", "")[:10] or None)
            return {"ref": t["ref"], "text": t["text"], "project": p["key"], "title": p["title"] or p["slug"],
                    "assignee": t["assignee"], "by": t["by"], "via": t["via"], "due": t["due"], "doing": t["doing"],
                    "age": age, **h}

        titles = {p["key"]: (p["title"] or p["slug"]) for p in snap["projects"]}
        chats = {r["project"]: self._chat_view(r, names) for r in self.store.chat_last()}
        return {
            "brand": self.config.brand_name, "web": self.config.base_url, "tz": self.config.tz, "today": self.today(),
            "stale": bool(snap.get("stale")), "pending": len(self.store.events("pending", 50)),
            "me": {"kz": caller.kz, "name": caller.name, "role": caller.role},
            "for_me": {
                "proposals": [self._proposal_view(r, names) for r in self.store.proposals_for(caller.person_id)],
                "tasks": [task(p, t) for p, t in open_tasks if t["assignee"] == caller.kz],
                "sent": [self._proposal_view(r, names) for r in self.store.proposals_from(caller.person_id, 10)],
                "drafts": [x for x in (self.draft_view(d) for d in self.store.drafts()) if caller.kz in x["members"]],
            },
            "stuck": sorted((x for x in (task(p, t) for p, t in open_tasks if p["key"] in shown)
                             if (x["age"] or 0) >= STUCK_DAYS), key=lambda x: -(x["age"] or 0))[:30],
            "people": self.people(caller),
            "timeline": [{**e, "key": f"{e['folder']}/{e['slug']}",
                          "title": titles.get(f"{e['folder']}/{e['slug']}", e["slug"])} for e in snap["timeline"]
                         if f"{e['folder']}/{e['slug']}" in shown][:200],
            "projects": [{
                "chat": chats.get(p["key"]),
                "key": p["key"], "title": p["title"] or p["slug"], "status": p["frontmatter"].get("status", ""),
                "members": sorted(set(p["frontmatter"].get("mitglieder", [])) | {x for x in p["folder"].split("-")
                                                                                 if any(x == n["kz"] for n in names.values())}),
                "goal": p["goal"], "stand": p["stand"], "open_n": p["open_n"], "done_n": p["done_n"],
                "changed": p["changed"],
                "open": [{"ref": t["ref"], "text": t["text"], "assignee": t["assignee"], "due": t["due"],
                          "doing": t["doing"]} for t in p["tasks"] if not t["done"]][:8],
                "decision": p["decisions"][0] if p["decisions"] else None,
                "kind": "solo" if self._owner(p) else "team", "owner": self._owner(p),
                "shared": p["key"] in shared, "hidden": p["key"] in hidden,
            } for p in listed],
        }
