"""Regressionstests: Eingaben von außen und aus dem Projekt-Repo dürfen den Dienst weder lähmen noch umlenken."""
import os
import subprocess
import time

import pytest

from dispatchd import auth, roadmap
from dispatchd.kurator import Repo
from test_auth import BASE as BASE_URL, REDIRECT, _consent_tx, _pkce, _register, env  # noqa: F401 (env ist ein Fixture)

BASE = "# A\n\n## Offen\n- [ ] eins ^t-aaaaa\n"


def git(*a, cwd):
    subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x@example.com", *a], cwd=cwd, check=True, capture_output=True)


def make(tmp, fill):
    git("init", "-q", "--bare", "-b", "main", "o.git", cwd=tmp)
    git("clone", "-q", "o.git", "w", cwd=tmp)
    w = tmp / "w"
    git("checkout", "-q", "-B", "main", cwd=w)
    d = w / "projekte/AB/a"
    d.mkdir(parents=True)
    fill(d)
    git("add", "-A", cwd=w)
    git("commit", "-qm", "x", cwd=w)
    git("push", "-q", "origin", "main", cwd=w)
    r = Repo(str(tmp / "srv"), str(tmp / "o.git"))
    r.ensure()
    r.sync()
    return r


@pytest.mark.parametrize("old_clone", [False, True])
def test_symlink_is_never_followed(tmp_path, old_clone):
    victim = tmp_path / "victim.md"
    victim.write_text(BASE)
    r = make(tmp_path, lambda d: os.symlink(victim, d / "roadmap.md"))
    f = tmp_path / "srv/projekte/AB/a/roadmap.md"
    if old_clone:  # Klon aus einer Version, die Links noch anlegte
        f.unlink()
        os.symlink(victim, f)
        r._links_gone = False
        r.sync()
    assert not f.is_symlink()
    r.apply_event("ev-12345678", "AB", "AB/a", [{"op": "open", "text": "neu"}], "2026-12-16")
    assert victim.read_text() == BASE


def test_symlinked_folder_and_template(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "roadmap.md").write_text("geheim")

    def fill(d):
        (d / "roadmap.md").write_text(BASE)
        os.symlink(out, d.parent / "b")
        os.symlink(out, d.parent.parent / "_vorlage")

    r = make(tmp_path, fill)
    r.create_project("AB", "c", "C", "AB", "2026-12-16", "ev-12345679")
    c = tmp_path / "srv/projekte/AB/c/roadmap.md"
    assert not c.exists() or "geheim" not in c.read_text()
    assert [x.name for x in out.iterdir()] == ["roadmap.md"] and (out / "roadmap.md").read_text() == "geheim"


def test_bad_utf8_does_not_break_reading(tmp_path):
    raw = BASE.encode() + b"- [ ] Pr\xfcfen\n"
    r = make(tmp_path, lambda d: (d / "roadmap.md").write_bytes(raw))
    assert [p["key"] for p in r.projects()] == ["AB/a"]
    r.timeline()
    r.origins()
    res = r.apply_event("ev-12345678", "AB", "AB/a", [{"op": "open", "text": "neu"}], "2026-12-16")
    assert res == {"ok": False, "error": "bad_encoding"}
    assert (tmp_path / "srv/projekte/AB/a/roadmap.md").read_bytes() == raw


def test_long_whitespace_is_fast():
    gap = " " * 200_000
    t0 = time.monotonic()
    for line in ("- [ ] a" + gap + "b", "- [ ] a" + gap, "- [ ] a" + gap + "(x) b", "- [ ] a" + gap + "(@AB)",
                 "- 2026-12-16: a" + gap + "b", "- 2026-12-16:" + gap, "- [ ] " + "(" * 200_000 + ")"):
        roadmap.parse("# A\n\n## Offen\n" + line + "\n\n## Entscheidungen\n" + line + "\n")
    roadmap.parse("# A\n" + "".join(f"## H{i}\n" for i in range(20_000)))
    assert time.monotonic() - t0 < 5


@pytest.mark.parametrize("line,body,ref", [
    ("- [ ] a ^t-abcde", "a", "t-abcde"), ("- [ ] a  ^t-abcde  ", "a", "t-abcde"), ("  - [x]   a  b ", "  a  b", None),
    ("- [ ] a^t-abcde", "a^t-abcde", None), ("- [ ] ", "", None), ("- [ ] ^t-abcde", "^t-abcde", None),
])
def test_task_pattern_keeps_meaning(line, body, ref):
    m = roadmap.TASK.match(line)
    assert (m.group(3), m.group(4)) == (body, ref)


async def test_registration_is_bounded(env):
    big = await env.http.post("/register", json={"redirect_uris": [REDIRECT], "token_endpoint_auth_method": "none",
                                                 "client_name": "A" * 100_000})
    assert big.status_code == 400
    count = lambda: env.store._one("SELECT count(*) n FROM oauth_clients")["n"]
    assert count() == 0
    unused = await _register(env.http)
    with env.store.tx() as db:
        db.execute("UPDATE oauth_clients SET created = '2020-01-01T00:00:00+00:00'")
    used = await _register(env.http)  # räumt die alte, nie benutzte Anwendung ab
    assert count() == 1 and env.store.client_info(unused["client_id"]) is None
    _, challenge = _pkce()
    await _consent_tx(env.http, used, challenge)
    with env.store.tx() as db:
        db.execute("UPDATE oauth_clients SET created = '2020-01-01T00:00:00+00:00'")
    await _register(env.http)
    assert env.store.client_info(used["client_id"])  # benutzt: bleibt
    r = await env.http.get("/authorize", params={
        "response_type": "code", "client_id": used["client_id"], "redirect_uri": REDIRECT, "code_challenge": challenge,
        "code_challenge_method": "S256", "state": "s" * 20_000, "resource": f"{BASE_URL}/mcp"})
    assert "/consent" not in r.headers.get("location", "")


async def test_registration_has_a_global_limit(env, monkeypatch):
    monkeypatch.setattr(auth, "REGISTER_GLOBAL", 1)
    await _register(env.http)
    r = await env.http.post("/register", json={"redirect_uris": [REDIRECT], "token_endpoint_auth_method": "none"})
    assert r.status_code == 400


# --- Gegenprüfung vom 16.12.2026 ---

def service(tmp_path, fill=lambda d: (d / "roadmap.md").write_text(BASE)):
    from types import SimpleNamespace
    from dispatchd.config import Config
    from dispatchd.service import Service
    from dispatchd.store import Store
    (tmp_path / "g").mkdir()
    repo = make(tmp_path / "g", fill)
    store = Store(tmp_path / "t.db")
    s = Service(store, Config.from_env({"DISPATCHD_DATA": str(tmp_path), "DISPATCHD_BASE_URL": BASE_URL, "DISPATCHD_DEV": "1"}), repo)
    who = {}
    for kz in ("AB", "CD", "EF"):
        pid = store.add_person(kz, kz + " Test", "member")
        who[kz] = SimpleNamespace(person_id=pid, kz=kz, name=kz + " Test", role="member", device_id=1)
    return s, repo, who


def team(d):
    d = d.parent.parent / "AB-CD/t"
    d.mkdir(parents=True)
    (d / "roadmap.md").write_text("---\nmitglieder: [AB, CD]\n---\n" + BASE)


def test_report_writes_only_for_members(tmp_path):
    from dispatchd.service import Refused
    s, repo, who = service(tmp_path, team)
    with pytest.raises(Refused):
        s.report(who["EF"], "s-ef", project="AB-CD/t", done=["t-aaaaa"])
    s.report(who["CD"], "s-cd", project="AB-CD/t", done=["t-aaaaa"])
    assert "[x] eins" in (repo.path / "projekte/AB-CD/t/roadmap.md").read_text()


def test_report_list_limit(tmp_path):
    from dispatchd.service import Refused
    s, _, who = service(tmp_path, team)
    with pytest.raises(Refused):
        s.report(who["CD"], "s-cd", project="AB-CD/t", done=["t-aaaaa"] * 41)


def test_unknown_project_syncs_once(tmp_path, monkeypatch):
    from dispatchd.service import Refused
    s, repo, who = service(tmp_path, team)
    s.snapshot()
    n, real = [], repo.sync
    monkeypatch.setattr(repo, "sync", lambda: (n.append(1), real()))
    for _ in range(5):
        with pytest.raises(Refused):
            s.task(who["CD"], "s-cd", "t-aaaaa", "take", project="AB-CD/gibtesnicht")
        with pytest.raises(Refused):
            s._open_project(who["CD"], "AB-CD/gibtesnicht")
    assert len(n) == 1


def test_origins_starts_git_once_per_state(tmp_path, monkeypatch):
    repo = make(tmp_path, lambda d: (d / "roadmap.md").write_text(BASE))
    assert repo.origins()[("projekte/AB/a/roadmap.md", "eins")]["made"]["author"] == "x"
    monkeypatch.setattr(repo, "git", lambda *a, **k: pytest.fail("git je Aufruf"))
    for _ in range(50):
        repo.origins()


def test_origins_reads_bounded(tmp_path, monkeypatch):
    from dispatchd import kurator
    monkeypatch.setattr(kurator, "MAX_HISTORY", 300)
    assert isinstance(make(tmp_path, lambda d: (d / "roadmap.md").write_text(BASE + "- [ ] lang\n" * 5000)).origins(), dict)


@pytest.mark.parametrize("value,ok", [("2026-12-16", True), ("2026-99-99", False), ("2026-02-30", False), ("", False)])
def test_impossible_date(value, ok):
    from dispatchd.service import _date_ok
    assert _date_ok(value) is ok


def test_nul_does_not_block_queue(tmp_path):
    s, repo, who = service(tmp_path, team)
    r = s._write(who["CD"], "AB-CD/t", [{"op": "open", "text": "a\x00b"}], "x\x00y")
    assert r["ok"] and b"\x00" not in (repo.path / "projekte/AB-CD/t/roadmap.md").read_bytes()


def test_title_and_status_are_short():
    d = roadmap.parse("---\nstatus: " + "s" * 5000 + "\n---\n# " + "T" * 5000 + "\n")
    assert len(d["title"]) <= 120 and len(d["frontmatter"]["status"]) <= 40


def test_stale_lock_is_removed(tmp_path):
    repo = make(tmp_path, lambda d: (d / "roadmap.md").write_text(BASE))
    (repo.path / ".git/index.lock").touch()
    Repo(str(repo.path), repo.remote).sync()  # Neustart des Dienstes
    assert not (repo.path / ".git/index.lock").exists()


def test_rate_key_and_claude_hosts():
    assert auth.rate_ip("2001:db8:1:2:3::4") == auth.rate_ip("2001:db8:1:2:ffff::1") != auth.rate_ip("2001:db8:1:3::1")
    assert auth.rate_ip("::ffff:192.0.2.1") == auth.rate_ip("192.0.2.1") == "192.0.2.1"
    assert auth.is_claude("https://claude.ai/api/mcp/auth_callback") and auth.is_claude("http://localhost:1/x")
    assert not auth.is_claude("https://claude.ai.example.com/x") and not auth.is_claude("https://notclaude.ai/x")


@pytest.mark.parametrize("redirect,warns", [(REDIRECT, False), ("https://claude.ai/api/mcp/auth_callback", False),
                                            ("https://example.com/cb", True)])
async def test_consent_page_names_foreign_applications(env, redirect, warns):  # noqa: F811
    from urllib.parse import parse_qs, urlsplit
    from test_auth import _authorize, _join
    await _join(env)
    client = await _register(env.http, redirect)
    r = await _authorize(env.http, client, _pkce()[1], redirect)
    page = await env.http.get("/consent", params={"tx": parse_qs(urlsplit(r.headers["location"]).query)["tx"][0]})
    assert page.status_code == 200 and "Verbinden" in page.text
    assert ("ist nicht Claude" in page.text) is warns and ("mit Claude verbinden als" in page.text) is not warns
