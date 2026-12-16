"""OAuth, device sign-in and MCP access against the real ASGI app (no network)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import re
import secrets
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from dispatchd.app import build_app
from dispatchd.config import Config
from dispatchd.store import REUSE_GRACE, digest

BASE = "http://localhost:8790"
REDIRECT = "http://localhost:9999/callback"


@pytest.fixture
async def env(tmp_path):
    config = Config.from_env({"DISPATCHD_BASE_URL": BASE, "DISPATCHD_DATA": str(tmp_path), "DISPATCHD_DEV": "1"})
    app = build_app(config)
    started, stop = asyncio.Event(), asyncio.Event()

    async def lifespan():  # enter and exit the lifespan in one task (anyio cancel scopes)
        async with app.router.lifespan_context(app):
            started.set()
            await stop.wait()

    task = asyncio.create_task(lifespan())
    await started.wait()
    try:
        async with _browser(app) as http:
            yield SimpleNamespace(app=app, store=app.state.store, config=config, http=http)
    finally:
        stop.set()
        await task


def _browser(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE)


def _csrf(html: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


async def _join(env, http=None, kz="CD", name="Clara Dahl", role="member") -> int:
    http = http or env.http
    person_id = env.store.add_person(kz, name, role)
    token = env.store.create_invite(person_id)
    page = await http.get(f"/join/{token}")
    assert page.status_code == 200 and html.escape(name) in page.text
    done = await http.post(f"/join/{token}", data={"csrf": _csrf(page.text)})
    assert done.status_code == 200, done.text
    assert "dispatchd_device" in done.headers["set-cookie"] and "HttpOnly" in done.headers["set-cookie"]
    # Onboarding: Knopf öffnet Claude mit fertigem Einrichtungstext, derselbe Text steht zum Kopieren da.
    from urllib.parse import parse_qs, urlsplit
    link = html.unescape(done.text.split('href="claude://code/new?', 1)[1].split('"', 1)[0])
    prompt = parse_qs(link)["q"][0]
    assert "/plugin/marketplace.json" in prompt and "claude mcp login plugin:dispatchd:dispatchd" in prompt
    assert '"autoUpdate": true' in prompt and len(link) < 14336
    assert html.escape(prompt) in done.text
    return person_id


async def _register(http, redirect=REDIRECT, **extra) -> dict:
    body = {"redirect_uris": [redirect], "client_name": "Claude Test", "token_endpoint_auth_method": "none", **extra}
    r = await http.post("/register", json=body)
    assert r.status_code == 201, r.text
    return r.json()


async def _authorize(http, client: dict, challenge: str, redirect=REDIRECT) -> httpx.Response:
    return await http.get("/authorize", params={
        "response_type": "code", "client_id": client["client_id"], "redirect_uri": redirect,
        "code_challenge": challenge, "code_challenge_method": "S256", "state": "st-1",
        "resource": f"{BASE}/mcp",
    })


async def _consent_tx(http, client, challenge) -> str:
    r = await _authorize(http, client, challenge)
    assert r.status_code == 302, r.text
    loc = urlsplit(r.headers["location"])
    assert f"{loc.scheme}://{loc.netloc}{loc.path}" == f"{BASE}/consent"
    return parse_qs(loc.query)["tx"][0]


async def _code(env, client, challenge) -> str:
    tx = await _consent_tx(env.http, client, challenge)
    page = await env.http.get("/consent", params={"tx": tx})
    assert page.status_code == 200 and "Verbinden" in page.text
    r = await env.http.post("/consent", data={"tx": tx, "csrf": _csrf(page.text), "action": "allow"})
    assert r.status_code == 302, r.text
    loc = urlsplit(r.headers["location"])
    assert f"{loc.scheme}://{loc.netloc}{loc.path}" == REDIRECT
    q = parse_qs(loc.query)
    assert q["state"] == ["st-1"]
    return q["code"][0]


async def _token(http, client, code, verifier, redirect=REDIRECT) -> httpx.Response:
    return await http.post("/token", data={
        "grant_type": "authorization_code", "code": code, "redirect_uri": redirect,
        "client_id": client["client_id"], "code_verifier": verifier,
    })


async def _signed_in_tokens(env, kz="CD") -> tuple[dict, dict]:
    await _join(env, kz=kz)
    client = await _register(env.http)
    verifier, challenge = _pkce()
    code = await _code(env, client, challenge)
    r = await _token(env.http, client, code, verifier)
    assert r.status_code == 200, r.text
    return client, r.json()


async def _mcp_status(app, access_token: str) -> dict:
    headers = {"Authorization": f"Bearer {access_token}"}
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE, headers=headers) as h:
        async with Client(streamable_http_client(f"{BASE}/mcp", http_client=h)) as mcp:
            result = await mcp.call_tool("status", {})
            assert not result.is_error, result
            return result.structured_content["me"]


async def _mcp_raw(http, token: str | None) -> httpx.Response:
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    return await http.post("/mcp", json=body, headers=headers)


# -- 1. full flow ------------------------------------------------------------


async def test_full_flow_status_over_streamable_http(env):
    _, tokens = await _signed_in_tokens(env)
    assert tokens["token_type"] == "Bearer" and tokens["expires_in"] == 3600 and tokens["refresh_token"]
    assert await _mcp_status(env.app, tokens["access_token"]) == {
        "kz": "CD", "name": "Clara Dahl", "role": "member"}


async def test_two_people_get_their_own_identity(env):
    _, sw = await _signed_in_tokens(env, kz="CD")
    async with _browser(env.app) as other:
        env2 = SimpleNamespace(**{**vars(env), "http": other})
        await _join(env2, kz="AB", name="Anni C")
        client = await _register(other)
        verifier, challenge = _pkce()
        code = await _code(env2, client, challenge)
        oc = (await _token(other, client, code, verifier)).json()
    assert (await _mcp_status(env.app, oc["access_token"]))["kz"] == "AB"
    assert (await _mcp_status(env.app, sw["access_token"]))["kz"] == "CD"


# -- 2. defence --------------------------------------------------------------


async def test_mcp_without_token_is_401_with_challenge(env):
    r = await _mcp_raw(env.http, None)
    assert r.status_code == 401
    assert f'resource_metadata="{BASE}/.well-known/oauth-protected-resource/mcp"' in r.headers["www-authenticate"]


async def test_wrong_and_expired_token_are_401(env):
    _, tokens = await _signed_in_tokens(env)
    assert (await _mcp_raw(env.http, "not-a-token")).status_code == 401
    env.store.db.execute("UPDATE oauth_tokens SET expires = '2000-01-01T00:00:00+00:00' WHERE kind = 'access'")
    assert (await _mcp_raw(env.http, tokens["access_token"])).status_code == 401


async def test_invite_get_does_not_consume_and_second_use_fails(env):
    person_id = env.store.add_person("CD", "Clara")
    token = env.store.create_invite(person_id)
    for _ in range(3):  # link previews only GET
        assert (await env.http.get(f"/join/{token}")).status_code == 200
    page = await env.http.get(f"/join/{token}")
    assert (await env.http.post(f"/join/{token}", data={"csrf": _csrf(page.text)})).status_code == 200
    again = await env.http.post(f"/join/{token}", data={"csrf": _csrf(page.text)})
    assert again.status_code == 410
    assert (await env.http.get(f"/join/{token}")).status_code == 410


async def test_invite_post_needs_csrf(env):
    person_id = env.store.add_person("CD", "Clara")
    token = env.store.create_invite(person_id)
    assert (await env.http.post(f"/join/{token}", data={})).status_code == 403
    assert (await env.http.post(f"/join/{token}", data={"csrf": "x"})).status_code == 403
    assert env.store.invite_person(token) is not None  # still unused


async def test_expired_invite_is_rejected(env):
    person_id = env.store.add_person("CD", "Clara")
    token = env.store.create_invite(person_id)
    page = await env.http.get(f"/join/{token}")
    env.store.db.execute("UPDATE invites SET expires = '2000-01-01T00:00:00+00:00'")
    assert (await env.http.get(f"/join/{token}")).status_code == 410
    assert (await env.http.post(f"/join/{token}", data={"csrf": _csrf(page.text)})).status_code == 410


async def test_consent_without_cookie_issues_no_code(env):
    await _join(env)  # someone else is signed in; this browser is not
    async with _browser(env.app) as stranger:
        client = await _register(stranger)
        _, challenge = _pkce()
        tx = await _consent_tx(stranger, client, challenge)
        page = await stranger.get("/consent", params={"tx": tx})
        assert page.status_code == 200 and 'name="code"' in page.text and 'value="allow"' not in page.text
        r = await stranger.post("/consent", data={"tx": tx, "action": "allow", "csrf": "x"})
        assert r.status_code == 401
    assert env.store.db.execute("SELECT COUNT(*) FROM oauth_codes").fetchone()[0] == 0


async def test_consent_post_without_or_with_wrong_csrf_is_rejected(env):
    await _join(env)
    client = await _register(env.http)
    _, challenge = _pkce()
    tx = await _consent_tx(env.http, client, challenge)
    page = await env.http.get("/consent", params={"tx": tx})
    assert (await env.http.post("/consent", data={"tx": tx, "action": "allow"})).status_code == 403
    assert (await env.http.post("/consent", data={"tx": tx, "action": "allow", "csrf": "AAAA"})).status_code == 403
    tx2 = await _consent_tx(env.http, client, challenge)  # token of another transaction does not fit
    r = await env.http.post("/consent", data={"tx": tx2, "action": "allow", "csrf": _csrf(page.text)})
    assert r.status_code == 403
    assert env.store.db.execute("SELECT COUNT(*) FROM oauth_codes").fetchone()[0] == 0


async def test_consent_deny_redirects_with_access_denied(env):
    await _join(env)
    client = await _register(env.http)
    _, challenge = _pkce()
    tx = await _consent_tx(env.http, client, challenge)
    page = await env.http.get("/consent", params={"tx": tx})
    r = await env.http.post("/consent", data={"tx": tx, "csrf": _csrf(page.text), "action": "deny"})
    assert r.status_code == 302 and "error=access_denied" in r.headers["location"]
    # answered once: a second POST on the same transaction is refused
    r = await env.http.post("/consent", data={"tx": tx, "csrf": _csrf(page.text), "action": "allow"})
    assert r.status_code == 400


async def test_wrong_pkce_verifier_is_rejected(env):
    await _join(env)
    client = await _register(env.http)
    _, challenge = _pkce()
    code = await _code(env, client, challenge)
    r = await _token(env.http, client, code, secrets.token_urlsafe(48))
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


async def test_redirect_uri_must_match_registration(env):
    await _join(env)
    client = await _register(env.http)
    verifier, challenge = _pkce()
    r = await _authorize(env.http, client, challenge, redirect="http://localhost:6666/evil")
    assert r.status_code == 400 and "location" not in r.headers
    code = await _code(env, client, challenge)
    r = await _token(env.http, client, code, verifier, redirect="http://localhost:9999/other")
    assert r.status_code == 400


async def test_registration_rejects_unsafe_redirect_uris(env):
    for uri in ("http://evil.example/cb", "javascript://x/%0aalert(1)", "https://user:pw@evil.example/cb"):
        r = await env.http.post("/register", json={"redirect_uris": [uri], "token_endpoint_auth_method": "none"})
        assert r.status_code == 400, uri


async def test_authorization_code_is_single_use_and_reuse_revokes_tokens(env):
    await _join(env)
    client = await _register(env.http)
    verifier, challenge = _pkce()
    code = await _code(env, client, challenge)
    first = await _token(env.http, client, code, verifier)
    assert first.status_code == 200
    assert (await _token(env.http, client, code, verifier)).status_code == 400
    assert (await _mcp_raw(env.http, first.json()["access_token"])).status_code == 401


async def test_refresh_rotation_and_reuse_revokes_family(env):
    client, tokens = await _signed_in_tokens(env)
    refresh = {"grant_type": "refresh_token", "client_id": client["client_id"]}
    r1 = await env.http.post("/token", data={**refresh, "refresh_token": tokens["refresh_token"]})
    assert r1.status_code == 200
    new = r1.json()
    assert new["refresh_token"] != tokens["refresh_token"]
    assert (await _mcp_status(env.app, new["access_token"]))["kz"] == "CD"
    # a second session renews with the same token right away: it gets its own pair, the first stays valid
    r2 = await env.http.post("/token", data={**refresh, "refresh_token": tokens["refresh_token"]})
    assert r2.status_code == 200
    assert (await _mcp_status(env.app, new["access_token"]))["kz"] == "CD"
    assert (await _mcp_status(env.app, r2.json()["access_token"]))["kz"] == "CD"
    # the old refresh token comes back after the grace window: rejected, and the whole family dies
    old = (datetime.now(UTC) - REUSE_GRACE - timedelta(seconds=5)).replace(microsecond=0).isoformat()
    env.store.db.execute("UPDATE oauth_tokens SET used_at = ? WHERE token_hash = ?",
                         (old, digest(tokens["refresh_token"])))
    r3 = await env.http.post("/token", data={**refresh, "refresh_token": tokens["refresh_token"]})
    assert r3.status_code == 400 and r3.json()["error"] == "invalid_grant"
    r4 = await env.http.post("/token", data={**refresh, "refresh_token": new["refresh_token"]})
    assert r4.status_code == 400
    assert (await _mcp_raw(env.http, new["access_token"])).status_code == 401


async def test_revocation_endpoint_kills_the_family(env):
    client, tokens = await _signed_in_tokens(env)
    # SDK quirk: RevocationRequest declares client_secret without default, so public clients send it empty
    r = await env.http.post("/revoke", data={"token": tokens["refresh_token"], "client_id": client["client_id"],
                                             "client_secret": ""})
    assert r.status_code == 200
    assert (await _mcp_raw(env.http, tokens["access_token"])).status_code == 401


async def test_revoked_device_loses_access_immediately(env):
    _, tokens = await _signed_in_tokens(env)
    assert (await _mcp_status(env.app, tokens["access_token"]))["kz"] == "CD"
    device_id = env.store.db.execute("SELECT id FROM devices").fetchone()[0]
    env.store.revoke_device(device_id)
    assert (await _mcp_raw(env.http, tokens["access_token"])).status_code == 401
    assert (await env.http.get("/link")).status_code == 401


async def test_deactivated_person_loses_access_immediately(env):
    client, tokens = await _signed_in_tokens(env)
    env.store.set_person_active(env.store.person_by_kz("CD")["id"], False)
    assert (await _mcp_raw(env.http, tokens["access_token"])).status_code == 401
    r = await env.http.post("/token", data={"grant_type": "refresh_token", "client_id": client["client_id"],
                                            "refresh_token": tokens["refresh_token"]})
    assert r.status_code == 400


async def test_rate_limit_on_join(env):
    codes = [(await env.http.get(f"/join/nothing-{i}")).status_code for i in range(12)]
    assert codes[:10] == [410] * 10
    assert codes[10:] == [429, 429]


async def test_link_code_signs_in_second_device_once(env):
    await _join(env)
    page = await env.http.get("/link")
    shown = await env.http.post("/link", data={"csrf": _csrf(page.text)})
    code = re.search(r"<strong>(\d{4}) (\d{4})</strong>", shown.text)
    code = code.group(1) + code.group(2)

    async with _browser(env.app) as laptop, _browser(env.app) as thief:
        client = await _register(laptop)
        verifier, challenge = _pkce()
        tx = await _consent_tx(laptop, client, challenge)
        form = await laptop.get("/consent", params={"tx": tx})
        r = await laptop.post("/consent", data={"tx": tx, "csrf": _csrf(form.text), "action": "code", "code": code})
        assert r.status_code == 303 and "dispatchd_device" in r.headers["set-cookie"]
        consent = await laptop.get("/consent", params={"tx": tx})
        assert "Clara Dahl" in consent.text

        tx2 = await _consent_tx(thief, client, challenge)
        form2 = await thief.get("/consent", params={"tx": tx2})
        r = await thief.post("/consent", data={"tx": tx2, "csrf": _csrf(form2.text), "action": "code", "code": code})
        assert r.status_code == 400 and "dispatchd_device" not in r.headers.get("set-cookie", "")


async def test_link_code_expires(env):
    await _join(env)
    page = await env.http.get("/link")
    shown = await env.http.post("/link", data={"csrf": _csrf(page.text)})
    m = re.search(r"<strong>(\d{4}) (\d{4})</strong>", shown.text)
    env.store.db.execute("UPDATE link_codes SET expires = '2000-01-01T00:00:00+00:00'")
    async with _browser(env.app) as laptop:
        client = await _register(laptop)
        _, challenge = _pkce()
        tx = await _consent_tx(laptop, client, challenge)
        form = await laptop.get("/consent", params={"tx": tx})
        r = await laptop.post("/consent", data={"tx": tx, "csrf": _csrf(form.text), "action": "code",
                                                "code": m.group(1) + m.group(2)})
        assert r.status_code == 400


async def test_link_code_form_needs_browser_bound_csrf(env):
    """A form posted from another site (no dispatchd_pre cookie) cannot sign the browser in."""
    await _join(env)
    page = await env.http.get("/link")
    shown = await env.http.post("/link", data={"csrf": _csrf(page.text)})
    m = re.search(r"<strong>(\d{4}) (\d{4})</strong>", shown.text)
    async with _browser(env.app) as attacker, _browser(env.app) as victim:
        client = await _register(attacker)
        _, challenge = _pkce()
        tx = await _consent_tx(attacker, client, challenge)
        form = await attacker.get("/consent", params={"tx": tx})
        r = await victim.post("/consent", data={"tx": tx, "csrf": _csrf(form.text), "action": "code",
                                                "code": m.group(1) + m.group(2)})
        assert r.status_code == 403 and "dispatchd_device" not in r.headers.get("set-cookie", "")


async def test_logout_revokes_device_and_tokens(env):
    _, tokens = await _signed_in_tokens(env)
    page = await env.http.get("/logout")
    r = await env.http.post("/logout", data={"csrf": _csrf(page.text)})
    assert r.status_code == 200
    assert (await _mcp_raw(env.http, tokens["access_token"])).status_code == 401


# -- 3. metadata and headers -------------------------------------------------


async def test_metadata_uses_base_url(env):
    m = (await env.http.get("/.well-known/oauth-authorization-server")).json()
    assert m["issuer"] == BASE
    assert m["authorization_endpoint"] == f"{BASE}/authorize"
    assert m["token_endpoint"] == f"{BASE}/token"
    assert m["registration_endpoint"] == f"{BASE}/register"
    assert m["revocation_endpoint"] == f"{BASE}/revoke"
    assert m["code_challenge_methods_supported"] == ["S256"]
    pr = (await env.http.get("/.well-known/oauth-protected-resource/mcp")).json()
    assert pr["resource"] == f"{BASE}/mcp"
    assert pr["authorization_servers"] == [BASE]


async def test_health_is_minimal(env):
    r = await env.http.get("/health")
    assert r.status_code == 200 and r.json() == {"ok": True}


async def test_html_security_headers_and_consent_form_action(env):
    await _join(env)
    client = await _register(env.http)
    _, challenge = _pkce()
    tx = await _consent_tx(env.http, client, challenge)
    page = await env.http.get("/consent", params={"tx": tx})
    csp = page.headers["content-security-policy"]
    assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp and "base-uri 'none'" in csp
    assert "form-action 'self' http://localhost:9999" in csp
    assert page.headers["x-content-type-options"] == "nosniff"
    assert page.headers["referrer-policy"] == "no-referrer"
    assert page.headers["cache-control"] == "no-store"
    plain = await env.http.get("/link")
    assert plain.headers["content-security-policy"].endswith("form-action 'self'")


async def test_html_values_are_escaped(env):
    await _join(env, name="<script>alert(1)</script>")
    client = await _register(env.http, client_name="<img src=x onerror=alert(1)>")
    _, challenge = _pkce()
    tx = await _consent_tx(env.http, client, challenge)
    page = await env.http.get("/consent", params={"tx": tx})
    assert "<script>" not in page.text and "<img" not in page.text
    assert "&lt;script&gt;" in page.text


async def test_unknown_resource_is_refused(env):
    await _join(env)
    client = await _register(env.http)
    _, challenge = _pkce()
    r = await env.http.get("/authorize", params={
        "response_type": "code", "client_id": client["client_id"], "redirect_uri": REDIRECT,
        "code_challenge": challenge, "state": "s", "resource": "https://other.example/mcp"})
    assert r.status_code == 302 and "error=invalid_target" in r.headers["location"]


async def test_confidential_client_needs_its_secret(env):
    await _join(env)
    r = await env.http.post("/register", json={"redirect_uris": [REDIRECT], "client_name": "Web"})
    client = r.json()
    assert client["token_endpoint_auth_method"] == "client_secret_post" and client["client_secret"]
    verifier, challenge = _pkce()
    code = await _code(env, client, challenge)
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
            "client_id": client["client_id"], "code_verifier": verifier}
    assert (await env.http.post("/token", data={**form, "client_secret": "wrong"})).status_code == 401
    ok = await env.http.post("/token", data={**form, "client_secret": client["client_secret"]})
    assert ok.status_code == 200
    assert (await _mcp_status(env.app, ok.json()["access_token"]))["kz"] == "CD"
