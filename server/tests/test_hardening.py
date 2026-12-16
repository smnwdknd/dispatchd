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
