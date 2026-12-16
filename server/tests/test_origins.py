"""Herkunft alter Aufgaben aus der git-Historie: wer angelegt hat, wer zugeteilt hat.
Direkte Roadmap-Änderungen aus Claude zählen als Ereignis: im Zeitstrahl, im Signal und bei stop_check."""
import json
import types
from datetime import timedelta

from dispatchd.config import Config
from dispatchd.kurator import Repo
from dispatchd.service import Caller, Service
from dispatchd.store import Store, iso, utcnow
from test_e2e import git

TEAM = "| Name | Kürzel | E-Mail | GitHub | Rolle |\n|---|---|---|---|---|\n" \
       "| Clara | CD | x | firma-konto (Firma), claras-konto (privat) | a |\n| Anni | AB | x | annis-konto | b |\n" \
       "| Neu | NI | x | offen | c |\n"


def commit(repo, name, email, msg, text):
    f = repo / "projekte" / "AB" / "web" / "roadmap.md"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text, encoding="utf-8")
    git("add", "-A", cwd=repo)
    git("-c", f"user.name={name}", "-c", f"user.email={email}", "commit", "-q", "-m", msg, cwd=repo)


def test_made_and_took_from_git(tmp_path):
    git("init", "-q", "-b", "main", str(tmp_path), cwd=tmp_path)
    (tmp_path / "team.md").write_text(TEAM, encoding="utf-8")
    head = "# Web\n\n## Offen\n"
    commit(tmp_path, "annis-konto", "1+annis-konto@users.noreply.github.com", "annis-konto: Stand AB",
           head + "- [ ] Preise klären\n- [ ] Logo prüfen\n")
    commit(tmp_path, "dispatchd", "dispatchd@localhost", "dispatchd: CD start Preise klären",
           head + "- [ ] Preise klären (@CD, läuft, 2026-11-16) ^t-aaaaa\n- [ ] Logo prüfen\n")
    commit(tmp_path, "Acme Team", "2+firma-konto@users.noreply.github.com", "Acme Team: Stand AB",
           head + "- [ ] Preise klären (@CD, läuft, 2026-11-16) ^t-aaaaa\n- [ ] Logo prüfen (@AB)\n")

    s = types.SimpleNamespace(repo=Repo(str(tmp_path)))
    for n in ("_hist", "_commit_who", "_git_people"):
        setattr(s, n, types.MethodType(getattr(Service, n), s))
    p = {"path": "projekte/AB/web/roadmap.md"}

    a = s._hist(p, {"text": "Preise klären"})
    assert a["made"]["kz"] == "AB" and a["made"]["via"] == "claude"          # aus Annis Claude-Sitzung
    assert a["took"]["kz"] == "CD" and a["took"]["how"] == "start" and a["took"]["via"] == "hand"
    b = s._hist(p, {"text": "Logo prüfen"})
    assert b["took"]["kz"] == "CD" and b["took"]["assignee"] == "AB"         # Claras Claude hat Anni eingetragen
    assert s._git_people() == {"firma-konto": "CD", "claras-konto": "CD", "annis-konto": "AB"}
    assert s._hist(p, {"text": "gibt es nicht"}) == {}


def _repo(tmp_path):
    tmp_path.mkdir(exist_ok=True)
    git("init", "-q", "-b", "main", str(tmp_path), cwd=tmp_path)
    (tmp_path / "team.md").write_text(TEAM, encoding="utf-8")
    head = "# Web\n\n## Stand\n"
    commit(tmp_path, "annis-konto", "1+annis-konto@users.noreply.github.com", "annis-konto: Stand AB",
           head + "\n## Offen\n- [ ] Preise klären\n")
    commit(tmp_path, "annis-konto", "1+annis-konto@users.noreply.github.com", "annis-konto: Stand AB",
           head + "2026-11-16 14:26: Kontaktproblem behoben\n\n## Offen\n- [ ] Preise klären\n")
    commit(tmp_path, "dispatchd", "dispatchd@localhost", "dispatchd: CD start Preise klären",
           head + "2026-11-16 14:26: Kontaktproblem behoben\n\n## Offen\n- [ ] Preise klären (@CD, läuft) ^t-aaaaa\n")
    return tmp_path


def test_timeline_names_who_and_reads_stand_lines(tmp_path):
    repo = Repo(str(_repo(tmp_path)))
    s = types.SimpleNamespace(repo=repo)
    for n in ("_who", "_commit_who", "_git_people"):
        setattr(s, n, types.MethodType(getattr(Service, n), s))
    tl = repo.timeline(14)
    kinds = {(e["kind"], e["text"]) for e in tl}
    assert ("stand", "Kontaktproblem behoben") in kinds            # Fließtext ohne Aufgabe wird ein Ereignis
    assert ("new", "Preise klären") in kinds
    assert not any(e["kind"] == "stand" and "Preise" in e["text"] for e in tl)  # „läuft“ setzen ist kein Stand
    stand = next(e for e in tl if e["kind"] == "stand")
    assert s._who(stand["commit"]) == {"kz": "AB", "via": "claude"} and stand["by_server"] is False


def test_direct_commit_counts_and_resets_stop_check(tmp_path):
    root = _repo(tmp_path / "repo")
    # ein alter Commit von Clara (Autorzeit vor der Sitzung) zählt nicht
    f = root / "projekte" / "AB" / "web" / "roadmap.md"
    f.write_text(f.read_text(encoding="utf-8") + "\nNotiz\n", encoding="utf-8")
    git("add", "-A", cwd=root)
    git("-c", "user.name=Acme Team", "-c", "user.email=2+firma-konto@users.noreply.github.com", "commit", "-q",
        "--date=2026-01-01T10:00:00+01:00", "-m", "Acme Team: Stand CD", cwd=root)
    config = Config.from_env({"DISPATCHD_BASE_URL": "https://d.example.org", "DISPATCHD_DATA": str(tmp_path / "data"),
                              "DISPATCHD_DEV": "1"})
    store = Store(tmp_path / "d.db")
    sw, oc = store.add_person("CD", "Clara"), store.add_person("AB", "Anni")
    svc = Service(store, config, Repo(str(root)))
    for pid, sid in ((sw, "s-sw"), (oc, "s-oc")):
        store.touch_session(sid, pid)
        store.db.execute("UPDATE sessions SET first_seen = ? WHERE session_id = ?",
                         (iso(utcnow() - timedelta(minutes=30)), sid))
    c_sw, c_oc = Caller(sw, 1, "CD", "Clara", "member", "c"), Caller(oc, 2, "AB", "Anni", "member", "c")

    assert svc.stop_check(c_oc, "s-oc") == ""                     # Annis Claude hat schon direkt geschrieben
    assert store.session("s-oc")["last_report"]                    # und das zählt wie ein Bericht
    assert json.loads(svc.stop_check(c_sw, "s-sw"))["hookSpecificOutput"]["hookEventName"] == "Stop"
    sig = svc.signals()
    assert sig["AB"]["direct_14d"] == 2 and sig["AB"]["reported_14d"] == 1
    assert "direct_14d" not in sig.get("CD", {})                  # Server-Commit und alter Commit zählen nicht


def test_stop_check_counts_only_the_session_project(tmp_path):
    root = _repo(tmp_path / "repo")                               # Annis Commits ändern nur AB/web
    store = Store(tmp_path / "d.db")
    oc = store.add_person("AB", "Anni")
    svc = Service(store, Config.from_env({"DISPATCHD_BASE_URL": "https://d.example.org",
                                          "DISPATCHD_DATA": str(tmp_path / "data"), "DISPATCHD_DEV": "1"}),
                  Repo(str(root)))
    svc._project = lambda k: {"path": f"projekte/{k}/roadmap.md"}
    c = Caller(oc, 2, "AB", "Anni", "member", "c")
    for sid, project in (("a", "AB/zwei"), ("b", "AB/web")):
        store.touch_session(sid, oc)
        store.set_session_project(sid, project)
        store.db.execute("UPDATE sessions SET first_seen = ? WHERE session_id = ?",
                         (iso(utcnow() - timedelta(minutes=30)), sid))
    assert svc.stop_check(c, "a")                                 # Commit in fremde Roadmap: Erinnerung bleibt
    assert svc.stop_check(c, "b") == ""                           # Commit ins eigene Projekt: zählt als Bericht


def test_direct_assignment_notifies_once(tmp_path):
    root = _repo(tmp_path / "repo")
    f = root / "projekte" / "AB" / "web" / "roadmap.md"            # Annis Claude teilt Clara „Logo“ zu
    f.write_text(f.read_text(encoding="utf-8") + "- [ ] Logo prüfen (@CD)\n", encoding="utf-8")
    git("add", "-A", cwd=root)
    git("-c", "user.name=annis-konto", "-c", "user.email=1+annis-konto@users.noreply.github.com", "commit", "-q",
        "-m", "annis-konto: Stand AB", cwd=root)
    store = Store(tmp_path / "d.db")
    sw, oc = store.add_person("CD", "Clara"), store.add_person("AB", "Anni")
    svc = Service(store, Config.from_env({"DISPATCHD_BASE_URL": "https://d.example.org",
                                          "DISPATCHD_DATA": str(tmp_path / "data"), "DISPATCHD_DEV": "1"}),
                  Repo(str(root)))
    svc._snap = {**svc._snap, "projects": svc.repo.projects()}
    svc._notify_assignments()
    svc._notify_assignments()                                      # zweimal: trotzdem nur ein Hinweis
    got = store.undelivered(sw)
    assert len(got) == 1 and got[0]["from_person"] == oc and "Logo prüfen" in got[0]["text"]
    assert not store.undelivered(oc)                               # „Preise klären“ hat Clara selbst gestartet
