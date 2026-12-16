import subprocess

import pytest

from dispatchd.kurator import Repo

ROADMAP = """---
projekt: Alpha
mitglieder: [CD]
status: aktiv
---

# Alpha

## Ziel
Ziel.

## Stand
Alt.

## Offen
- [ ] eins ^t-aaaaa
- [ ] zwei ^t-bbbbb

## Entscheidungen
- 2026-01-02: alt
"""
T = "2026-11-12"


def run(*a, cwd=None):
    return subprocess.run(a, cwd=cwd, check=True, capture_output=True, text=True).stdout


def clone_as(origin, path):
    run("git", "clone", "-q", str(origin), str(path), cwd=origin.parent)
    run("git", "config", "user.name", "human", cwd=path)
    run("git", "config", "user.email", "h@x", cwd=path)
    return path


@pytest.fixture
def env(tmp_path):
    origin = tmp_path / "origin.git"
    run("git", "init", "-q", "--bare", "-b", "main", str(origin), cwd=tmp_path)
    seed = tmp_path / "seed"
    seed.mkdir()
    run("git", "init", "-q", "-b", "main", cwd=seed)
    run("git", "config", "user.name", "human", cwd=seed)
    run("git", "config", "user.email", "h@x", cwd=seed)
    for rel, txt in [("projekte/CD/alpha/roadmap.md", ROADMAP), ("projekte/AB/beta/roadmap.md", ROADMAP.replace("Alpha", "Beta")),
                     ("projekte/_vorlage/roadmap.md", "---\nprojekt: <Name>\nmitglieder: [CD]\nstatus: aktiv\nangelegt: JJJJ-MM-TT\n---\n\n"
                      "# <Name>\n\n## Ziel\nEin bis drei Sätze.\n\n## Stand\nDatum, was gilt jetzt.\n\n## Offen\n- [ ] Nächster Schritt\n\n"
                      "## Entscheidungen\n- JJJJ-MM-TT: Entscheidung, Grund.\n")]:
        p = seed / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(txt)
    run("git", "add", "-A", cwd=seed)
    run("git", "commit", "-qm", "init", cwd=seed)
    run("git", "remote", "add", "origin", str(origin), cwd=seed)
    run("git", "push", "-q", "origin", "main", cwd=seed)
    repo = Repo(str(tmp_path / "srv"), remote=str(origin))
    repo.ensure()
    return repo, origin, seed, tmp_path


def log(origin):
    return run("git", "--git-dir", str(origin), "log", "main", "--format=%H%x00%B%x01").split("\x01")[:-1]


def show(origin, rel):
    return run("git", "--git-dir", str(origin), "show", f"main:{rel}", cwd=origin.parent)


def test_ensure_sets_identity(env):
    repo, *_ = env
    assert run("git", "config", "user.name", cwd=repo.path).strip() == "dispatchd"
    assert run("git", "config", "user.email", cwd=repo.path).strip() == "dispatchd@localhost"


def test_apply_one_commit_with_trailer(env):
    repo, origin, *_ = env
    n = len(log(origin))
    r = repo.apply_event("ev-1", "CD", "CD/alpha", [{"op": "done", "id": "t-aaaaa"}, {"op": "decision", "text": "X"}], T,
                         summary="Eins erledigt")
    assert r["ok"] and r["commit"] and len(r["results"]) == 2
    entries = log(origin)
    assert len(entries) == n + 1
    sha, body = entries[0].split("\x00")
    assert sha.strip() == r["commit"]
    assert body.startswith("dispatchd: CD Eins erledigt") and "Dispatchd-Event: ev-1" in body
    txt = show(origin, "projekte/CD/alpha/roadmap.md")
    assert "- [x] eins ^t-aaaaa" in txt and f"- {T}: X" in txt


def test_duplicate_event(env):
    repo, origin, *_ = env
    repo.apply_event("ev-1", "CD", "CD/alpha", [{"op": "open", "text": "N"}], T)
    n = len(log(origin))
    r = repo.apply_event("ev-1", "CD", "CD/alpha", [{"op": "open", "text": "N"}], T)
    assert r == {"ok": True, "duplicate": True} and len(log(origin)) == n
    assert show(origin, "projekte/CD/alpha/roadmap.md").count("- [ ] N") == 1


def test_event_id_not_prefix_match(env):
    repo, origin, *_ = env
    repo.apply_event("ev-10", "CD", "CD/alpha", [{"op": "open", "text": "A"}], T)
    r = repo.apply_event("ev-1", "CD", "CD/alpha", [{"op": "open", "text": "B"}], T)
    assert r["ok"] and not r.get("duplicate")


def test_concurrent_human_push(env):
    repo, origin, seed, tmp = env
    human = clone_as(origin, tmp / "human")

    def interfere(attempt):
        if attempt == 0:
            f = human / "projekte/CD/alpha/roadmap.md"
            f.write_text(f.read_text().replace("- [ ] zwei ^t-bbbbb", "- [ ] zwei ^t-bbbbb\n- [ ] von Hand ^t-hhhhh"))
            run("git", "commit", "-qam", "human edit", cwd=human)
            run("git", "push", "-q", "origin", "main", cwd=human)

    repo.before_push = interfere
    r = repo.apply_event("ev-7", "CD", "CD/alpha", [{"op": "done", "id": "t-aaaaa"}], T)
    assert r["ok"] and r["commit"]
    txt = show(origin, "projekte/CD/alpha/roadmap.md")
    assert "- [x] eins ^t-aaaaa" in txt and "von Hand ^t-hhhhh" in txt
    subjects = [e.split("\x00")[1].splitlines()[0] for e in log(origin)]
    assert subjects[:2] == ["dispatchd: CD", "human edit"]
    assert run("git", "status", "--porcelain", cwd=repo.path) == ""


def test_push_failed_leaves_no_residue(env):
    repo, origin, seed, tmp = env
    human = clone_as(origin, tmp / "human")
    count = {"n": 0}

    def always(attempt):
        count["n"] += 1
        f = human / "projekte/AB/beta/roadmap.md"
        f.write_text(f.read_text() + f"\n<!-- {attempt} -->\n")
        run("git", "commit", "-qam", f"h{attempt}", cwd=human)
        run("git", "pull", "-q", "--rebase", "origin", "main", cwd=human)
        run("git", "push", "-q", "origin", "main", cwd=human)

    repo.before_push = always
    r = repo.apply_event("ev-9", "CD", "CD/alpha", [{"op": "done", "id": "t-aaaaa"}], T)
    assert r == {"ok": False, "error": "push_failed"} and count["n"] == 3
    assert run("git", "status", "--porcelain", cwd=repo.path) == ""
    assert run("git", "rev-parse", "HEAD", cwd=repo.path) == run("git", "rev-parse", "origin/main", cwd=repo.path)
    assert "[x] eins" not in show(origin, "projekte/CD/alpha/roadmap.md")


def test_unknown_project_and_no_change(env):
    repo, origin, *_ = env
    r = repo.apply_event("ev-2", "CD", "CD/nope", [{"op": "open", "text": "x"}], T)
    assert r["ok"] is False and r["error"] == "unknown_project" and set(r["known"]) == {"CD/alpha", "AB/beta"}
    n = len(log(origin))
    r = repo.apply_event("ev-3", "CD", "CD/alpha", [{"op": "done", "id": "t-zzzzz"}], T)
    assert r["ok"] is False and r["error"] == "ops_failed" and len(log(origin)) == n
    r = repo.apply_event("ev-4", "CD", "CD/alpha", [{"op": "done", "id": "t-aaaaa"}], T)
    r = repo.apply_event("ev-5", "CD", "CD/alpha", [{"op": "done", "id": "t-aaaaa"}], T)
    assert r["ok"] and r["commit"] is None and len(log(origin)) == n + 1


def test_bad_event_id(env):
    repo, *_ = env
    assert repo.apply_event("a b\n", "CD", "CD/alpha", [], T)["error"] == "bad_event_id"


@pytest.mark.parametrize("folder,slug", [("CD", "../x"), ("..", "x"), ("CD", "a/b"), ("_vorlage", "x"), ("CD", ""),
                                         ("CD", "-x"), ("CD/..", "x")])
def test_create_project_rejects(env, folder, slug):
    repo, origin, *_ = env
    n = len(log(origin))
    assert repo.create_project(folder, slug, "T", "CD", T, "ev-c") == {"ok": False, "error": "bad_name"}
    assert len(log(origin)) == n and not (repo.path.parent / "x").exists()


def test_create_project_from_template(env):
    repo, origin, *_ = env
    r = repo.create_project("CD", "gamma", "Gamma: Neu", "CD", T, "ev-c1")
    assert r["ok"] and r["commit"] and r["key"] == "CD/gamma"
    txt = show(origin, "projekte/CD/gamma/roadmap.md")
    assert "JJJJ" not in txt and "<Name>" not in txt and f"angelegt: {T}" in txt and "Nächster Schritt" not in txt
    assert "Dispatchd-Event: ev-c1" in log(origin)[0]
    assert repo.create_project("CD", "gamma", "G", "CD", T, "ev-c2")["error"] == "exists"
    assert repo.create_project("CD", "gamma", "G", "CD", T, "ev-c1") == {"ok": True, "duplicate": True}


def test_create_project_without_template(env):
    repo, origin, seed, tmp = env
    run("git", "rm", "-q", "-r", "projekte/_vorlage", cwd=seed)
    run("git", "commit", "-qm", "rm tpl", cwd=seed)
    run("git", "push", "-q", "origin", "main", cwd=seed)
    assert repo.create_project("AB", "delta", "Delta", "AB", T, "ev-d")["ok"]
    from dispatchd import roadmap
    p = roadmap.parse(show(origin, "projekte/AB/delta/roadmap.md"))
    assert p["frontmatter"]["mitglieder"] == ["AB"] and p["frontmatter"]["status"] == "aktiv" and p["title"] == "Delta"


def test_projects_and_timeline(env):
    repo, origin, *_ = env
    repo.apply_event("ev-t1", "CD", "CD/alpha", [{"op": "done", "id": "t-aaaaa"}, {"op": "open", "text": "Neu da"},
                                                 {"op": "decision", "text": "Weg A"}], T)
    repo.create_project("CD", "gamma", "Gamma", "CD", T, "ev-t2")
    repo.sync()
    ps = repo.projects()
    keys = {p["key"] for p in ps}
    assert keys == {"CD/alpha", "AB/beta", "CD/gamma"}
    a = next(p for p in ps if p["key"] == "CD/alpha")
    assert a["folder"] == "CD" and a["slug"] == "alpha" and a["path"] == "projekte/CD/alpha/roadmap.md"
    assert a["changed"] and a["done_n"] == 1 and a["open_n"] == 2 and a["title"] == "Alpha"
    assert ps[0]["key"] == "CD/gamma" or ps[0]["changed"] >= ps[-1]["changed"]
    tl = repo.timeline(14)
    got = {(e["slug"], e["kind"], e["text"].split(" (")[0].split(" ^")[0], e["by_server"]) for e in tl}
    assert ("alpha", "done", "eins", True) in got
    assert ("alpha", "new", "Neu da", True) in got
    assert ("alpha", "decision", "Weg A", True) in got
    assert ("gamma", "project_new", "Projekt angelegt", True) in got
    assert ("alpha", "project_new", "Projekt angelegt", False) in got
