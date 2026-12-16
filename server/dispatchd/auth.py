"""OAuth 2.1 provider for the MCP SDK, device sign-in pages, and the edge middleware
(rate limits, request size, security headers)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import secrets
from html import escape
from urllib.parse import quote, urlencode, urlsplit

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.server.mcpserver import MCPServer
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from dispatchd.config import Config
from dispatchd.i18n import tr
from dispatchd.store import ACCESS_TTL, DEVICE_TTL, Store, digest, epoch

SCOPE = "dispatchd"
DEVICE_COOKIE = "dispatchd_device"
PRE_COOKIE = "dispatchd_pre"  # binds the link-code form to this browser (login CSRF)
LOOPBACK = {"localhost", "127.0.0.1", "::1"}

# requests per minute and client address
RATE_LIMITS: list[tuple[str, int]] = [
    ("/join/", 10),
    ("/link", 10),
    ("/consent", 30),
    ("/logout", 10),
    ("/register", 10),
    ("/token", 60),
    ("/authorize", 30),
    ("/revoke", 30),
    ("/mcp", 600),
    ("/agent", 600),
    ("/team", 600),
    ("/api/", 240),
]
LINK_CODE_TRIES_PER_IP = 10  # per 10 minutes
LINK_CODE_TRIES_GLOBAL = 200  # per 10 minutes, all addresses together
FORM_PATHS = ("/join/", "/link", "/consent", "/logout")
MAX_FORM_BYTES = 16 * 1024
MAX_CLIENT_INFO = 4096  # Zeichen je registrierter Anwendung; Claude braucht unter 1000
MAX_AUTH_PARAMS = 8192
REGISTER_GLOBAL = 200  # neue Anwendungen je Stunde, alle Adressen zusammen


# -- token models carrying person and device ------------------------------


class DispatchdAuthCode(AuthorizationCode):
    person_id: int
    device_id: int
    family: str


class DispatchdRefreshToken(RefreshToken):
    person_id: int
    device_id: int
    family: str


class DispatchdAccessToken(AccessToken):
    person_id: int
    device_id: int
    kz: str
    name: str
    role: str


def _subject(person_id: int, device_id: int) -> str:
    # MCP sessions are bound to (client, issuer, subject): one session never changes hands.
    return f"{person_id}:{device_id}"


def redirect_uri_allowed(uri: str) -> bool:
    """https anywhere, http only on loopback (native clients). No userinfo, no fragment."""
    parts = urlsplit(uri)
    if parts.fragment or parts.username or parts.password or not parts.hostname:
        return False
    if parts.scheme == "https":
        return True
    return parts.scheme == "http" and parts.hostname in LOOPBACK


def origin_of(uri: str) -> str:
    parts = urlsplit(uri)
    return f"{parts.scheme}://{parts.netloc}"


class OAuthProvider:
    """Implements mcp.server.auth.provider.OAuthAuthorizationServerProvider on Store."""

    def __init__(self, store: Store, config: Config):
        self.store = store
        self.config = config

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        info = self.store.client_info(client_id)
        return OAuthClientInformationFull.model_validate_json(info) if info else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        uris = [str(u) for u in client_info.redirect_uris or []]
        if not uris or not all(redirect_uri_allowed(u) for u in uris):
            self.store.audit("anon", "client.register", None, "rejected:redirect_uri")
            raise RegistrationError("invalid_redirect_uri", "redirect_uris must be https or http on loopback")
        info = client_info.model_dump_json()
        if len(info) > MAX_CLIENT_INFO:  # offen für jeden: nie große Daten dauerhaft speichern
            raise RegistrationError("invalid_client_metadata", "client metadata is too large")
        if not self.store.hit("register:*", REGISTER_GLOBAL, 3600):
            raise RegistrationError("invalid_client_metadata", "too many registrations, try again later")
        self.store.save_client(client_info.client_id, info)
        self.store.audit("anon", "client.register", client_info.client_id, "ok")

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if params.resource and params.resource.rstrip("/") not in (
                self.config.mcp_url, self.config.agent_url, self.config.team_url, self.config.base_url):
            raise AuthorizeError("invalid_target", "unknown resource")
        data = params.model_dump(mode="json")
        if len(json.dumps(data)) > MAX_AUTH_PARAMS:
            raise AuthorizeError("invalid_request", "request is too large")
        tx = self.store.create_auth_tx(client.client_id, data)
        return f"{self.config.base_url}/consent?tx={quote(tx)}"

    async def load_authorization_code(self, client: OAuthClientInformationFull, code: str) -> DispatchdAuthCode | None:
        row = self.store.code(code)
        if row is None or row["client_id"] != client.client_id:
            return None
        p = json.loads(row["params"])
        return DispatchdAuthCode(
            code=code,
            scopes=p["scopes"] or [SCOPE],
            expires_at=epoch(row["expires"]),
            client_id=row["client_id"],
            code_challenge=p["code_challenge"],
            redirect_uri=p["redirect_uri"],
            redirect_uri_provided_explicitly=p["redirect_uri_provided_explicitly"],
            resource=self.config.mcp_url,
            subject=_subject(row["person_id"], row["device_id"]),
            person_id=row["person_id"],
            device_id=row["device_id"],
            family=row["family"],
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: DispatchdAuthCode
    ) -> OAuthToken:
        row = self.store.consume_code(authorization_code.code)  # atomic: one exchange per code
        if row is None:
            raise TokenError("invalid_grant", "authorization code is not valid")
        return self._issue(client.client_id, row["family"], row["person_id"], row["device_id"],
                           authorization_code.scopes)

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> DispatchdRefreshToken | None:
        row = self.store.refresh_token(refresh_token)
        if row is None or row["client_id"] != client.client_id:
            return None
        return DispatchdRefreshToken(
            token=refresh_token,
            client_id=row["client_id"],
            scopes=row["scopes"].split(),
            expires_at=epoch(row["expires"]),
            resource=row["resource"],
            subject=_subject(row["person_id"], row["device_id"]),
            person_id=row["person_id"],
            device_id=row["device_id"],
            family=row["family"],
        )

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: DispatchdRefreshToken, scopes: list[str]
    ) -> OAuthToken:
        row = self.store.rotate_refresh(refresh_token.token)  # reuse or lost race revokes the family
        if row is None:
            raise TokenError("invalid_grant", "refresh token is not valid")
        return self._issue(client.client_id, row["family"], row["person_id"], row["device_id"], scopes)

    def _issue(self, client_id: str, family: str, person_id: int, device_id: int, scopes: list[str]) -> OAuthToken:
        try:
            access, refresh = self.store.issue_tokens(family, client_id, person_id, device_id, scopes,
                                                      self.config.mcp_url)
        except PermissionError:
            raise TokenError("invalid_grant", "device or person is no longer active") from None
        self.store.audit(f"person:{person_id}", "token.issue", f"device:{device_id}", "ok")
        return OAuthToken(access_token=access, expires_in=int(ACCESS_TTL.total_seconds()),
                          scope=" ".join(scopes), refresh_token=refresh)

    async def load_access_token(self, token: str) -> DispatchdAccessToken | None:
        row = self.store.access_token(token)  # checks token, device and person on every request
        if row is None:
            return None
        return DispatchdAccessToken(
            token=token,
            client_id=row["client_id"],
            scopes=row["scopes"].split(),
            expires_at=epoch(row["expires"]),
            resource=row["resource"],
            subject=_subject(row["person_id"], row["device_id"]),
            person_id=row["person_id"],
            device_id=row["device_id"],
            kz=row["kz"],
            name=row["name"],
            role=row["role"],
        )

    async def revoke_token(self, token: DispatchdAccessToken | DispatchdRefreshToken) -> None:
        self.store.revoke_token(token.token)  # revokes the whole family


# -- web pages -------------------------------------------------------------


def rate_ip(ip: str) -> str:
    """Schlüssel für die Zähler: bei IPv6 das /64-Netz, denn so viele Adressen hat jeder Anschluss allein."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return ip[:64]
    if a.version == 4:
        return str(a)
    return str(a.ipv4_mapped or ipaddress.ip_network((int(a) >> 64 << 64, 64)).network_address)


def is_claude(redirect: str) -> bool:
    """Claude leitet an claude.ai oder claude.com weiter, Claude Code an den eigenen Rechner."""
    host = urlsplit(redirect).hostname or ""
    return host in LOOPBACK | {"claude.ai", "claude.com"} or host.endswith((".claude.ai", ".claude.com"))


def client_ip(scope: Scope, trust_proxy: bool) -> str:
    if trust_proxy:
        for key, value in scope.get("headers", []):
            if key == b"x-forwarded-for":
                # rightmost entry is the one our own proxy appended
                return value.decode("latin-1").split(",")[-1].strip()
    client = scope.get("client")
    return client[0] if client else "unknown"


class Web:
    def __init__(self, store: Store, config: Config, provider: OAuthProvider):
        self.store = store
        self.config = config
        self.provider = provider
        self._key = config.secret_key()

    # helpers

    def csrf(self, purpose: str, binding: str) -> str:
        mac = hmac.new(self._key, f"{purpose}|{binding}".encode(), hashlib.sha256).digest()
        return base64.urlsafe_b64encode(mac).decode().rstrip("=")

    def csrf_ok(self, given: object, purpose: str, binding: str) -> bool:
        return isinstance(given, str) and hmac.compare_digest(given.encode(), self.csrf(purpose, binding).encode())

    def page(self, title: str, body: str, status: int = 200, form_action: str = "") -> HTMLResponse:
        brand = escape(self.config.brand_name)
        html = (
            f'<!doctype html><html lang="{escape(self.config.lang)}"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f"<title>{escape(title)} – {brand}</title></head>"
            f"<body><main><h1>{escape(title)}</h1>{body}</main></body></html>"
        )
        csp = ("default-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
               f"form-action 'self'{(' ' + form_action) if form_action else ''}")
        return HTMLResponse(html, status_code=status, headers={"Content-Security-Policy": csp})

    def set_device_cookie(self, response: Response, cookie: str) -> None:
        response.set_cookie(DEVICE_COOKIE, cookie, max_age=int(DEVICE_TTL.total_seconds()), path="/",
                            secure=not self.config.dev, httponly=True, samesite="lax")

    def not_signed_in(self) -> HTMLResponse:
        return self.page(tr("Nicht angemeldet"),
                         tr("<p>Dieses Gerät ist nicht angemeldet. Öffnen Sie Ihren Einladungslink "
                            "oder geben Sie einen Code von einem angemeldeten Gerät ein.</p>"), 401)

    def _invite_invalid(self) -> HTMLResponse:
        return self.page(tr("Einladung ungültig"), tr("<p>Dieser Link ist abgelaufen oder wurde schon benutzt.</p>"), 410)

    def _form_invalid(self) -> HTMLResponse:
        return self.page(tr("Anfrage abgelehnt"), tr("<p>Das Formular ist ungültig. Laden Sie die Seite neu.</p>"), 403)

    def _request_expired(self) -> HTMLResponse:
        return self.page(tr("Anfrage ungültig"), tr("<p>Die Anfrage ist abgelaufen. Starten Sie die Verbindung "
                                                    "in Claude neu.</p>"), 400)

    def label(self, request: Request) -> str:
        return request.headers.get("user-agent", "")[:120]

    # /join/<token>

    async def join_get(self, request: Request) -> Response:
        token = request.path_params["token"]
        person = self.store.invite_person(token)
        if person is None:
            return self._invite_invalid()
        return self.page(
            tr("Gerät anmelden"),
            tr("<p>Sie melden dieses Gerät an als <strong>{name}</strong> ({kz}).</p>",
               name=escape(person['name']), kz=escape(person['kz']))
            + f'<form method="post" action="/join/{escape(quote(token))}">'
            f'<input type="hidden" name="csrf" value="{self.csrf("join", digest(token))}">'
            f'<button type="submit">{tr("Anmelden")}</button></form>',
        )

    async def join_post(self, request: Request) -> Response:
        token = request.path_params["token"]
        form = await request.form()
        if not self.csrf_ok(form.get("csrf"), "join", digest(token)):
            return self._form_invalid()
        result = self.store.redeem_invite(token, self.label(request))
        if result is None:
            self.store.audit("anon", "invite.redeem", None, "rejected")
            return self._invite_invalid()
        person, device_id, cookie = result
        self.store.audit(f"person:{person['id']}", "invite.redeem", f"device:{device_id}", "ok")
        from .plugin_pack import setup_prompt
        prompt = setup_prompt(self.config)
        response = self.page(
            tr("Gerät angemeldet"),
            tr("<p>Dieses Gerät ist jetzt angemeldet als {name}.</p>", name=escape(person['name']))
            + tr("<h2>Jetzt Claude einrichten</h2>"
                 "<p>Klicken Sie auf den Knopf. Die Claude-App öffnet eine neue Sitzung mit fertigem Text. "
                 "Klicken Sie dort auf Senden. Claude erledigt den Rest. Im Browser klicken Sie am Ende noch einmal auf „Verbinden“.</p>")
            + f'<p><a class="btn" href="claude://code/new?{escape(urlencode({"q": prompt}, quote_via=quote))}">'
            + tr("In Claude einrichten") + "</a></p>"
            + tr("<p>Ohne Claude-App oder wenn der Knopf nichts tut: Kopieren Sie diesen Text in eine neue Claude-Code-Sitzung.</p>")
            + f'<textarea readonly rows="14" style="width:100%">{escape(prompt)}</textarea>',
        )
        self.set_device_cookie(response, cookie)
        return response

    # /link

    async def link_get(self, request: Request) -> Response:
        device = self.store.device_by_cookie(request.cookies.get(DEVICE_COOKIE))
        if device is None:
            return self.not_signed_in()
        response = self.page(
            tr("Weiteres Gerät"),
            tr("<p>Erzeugen Sie einen Code und geben Sie ihn auf dem anderen Gerät ein. "
               "Er gilt 10 Minuten und nur einmal.</p>")
            + '<form method="post" action="/link">'
            f'<input type="hidden" name="csrf" value="{self.csrf("link", str(device["device_id"]))}">'
            f'<button type="submit">{tr("Code erzeugen")}</button></form>',
        )
        self.set_device_cookie(response, request.cookies[DEVICE_COOKIE])  # sliding expiry
        return response

    async def link_post(self, request: Request) -> Response:
        device = self.store.device_by_cookie(request.cookies.get(DEVICE_COOKIE))
        if device is None:
            return self.not_signed_in()
        form = await request.form()
        if not self.csrf_ok(form.get("csrf"), "link", str(device["device_id"])):
            return self._form_invalid()
        code = self.store.create_link_code(device["person_id"], device["device_id"])
        self.store.audit(f"person:{device['person_id']}", "linkcode.create", f"device:{device['device_id']}", "ok")
        return self.page(tr("Ihr Code"), f"<p><strong>{code[:4]} {code[4:]}</strong></p>" + tr("<p>Gültig 10 Minuten.</p>"))

    # /consent

    def _tx_context(self, tx: str | None):
        row = self.store.auth_tx(tx)
        if row is None:
            return None, None
        return row, json.loads(row["params"])

    async def consent_get(self, request: Request) -> Response:
        tx = request.query_params.get("tx", "")
        row, params = self._tx_context(tx)
        if row is None:
            return self._request_expired()
        client = await self.provider.get_client(row["client_id"])
        redirect = params["redirect_uri"]
        known = is_claude(redirect)
        device = self.store.device_by_cookie(request.cookies.get(DEVICE_COOKIE))
        if device is None:
            return self._code_form(tx, request)
        brand = escape(self.config.brand_name)
        client_name = escape((client.client_name if client and client.client_name else tr("Unbekannte Anwendung"))[:80])
        response = self.page(
            tr("Mit Claude verbinden") if known else tr("Fremde Anwendung verbinden"),
            ("" if known else tr("<p><strong>Achtung: Diese Anwendung ist nicht Claude.</strong> Nach dem Verbinden liest und ändert sie in Ihrem Namen Projekte und Aufgaben. Brechen Sie ab, wenn Sie die Anwendung nicht kennen.</p>"))
            + tr("<p><strong>{brand}</strong> mit {app} verbinden als <strong>{name}</strong> ({kz})?</p>"
               "<p>Anwendung: {client}<br>Weiterleitung an: <strong>{host}</strong>"
               "</p><p>Verbinden Sie nur, wenn Sie die Verbindung gerade selbst in Claude gestartet haben.</p>",
               brand=brand, app="Claude" if known else tr("dieser Anwendung"), name=escape(device['name']), kz=escape(device['kz']), client=client_name,
               host=escape(urlsplit(redirect).netloc))
            + '<form method="post" action="/consent">'
            f'<input type="hidden" name="tx" value="{escape(tx)}">'
            f'<input type="hidden" name="csrf" value="{self.csrf("consent", f"{tx}|{device["device_id"]}")}">'
            f'<button type="submit" name="action" value="allow">{tr("Verbinden")}</button> '
            f'<button type="submit" name="action" value="deny">{tr("Abbrechen")}</button></form>',
            form_action=origin_of(redirect),  # the POST answers with a redirect to the client
        )
        self.set_device_cookie(response, request.cookies[DEVICE_COOKIE])
        return response

    def _code_form(self, tx: str, request: Request, error: str = "", status: int = 200) -> Response:
        pre = request.cookies.get(PRE_COOKIE) or secrets.token_urlsafe(16)
        response = self.page(
            tr("Gerät anmelden"),
            (f"<p><strong>{escape(error)}</strong></p>" if error else "")
            + tr("<p>Dieses Gerät ist noch nicht angemeldet. Öffnen Sie auf einem angemeldeten Gerät "
                 "die Seite <code>/link</code> und geben Sie den Code hier ein.</p>")
            + '<form method="post" action="/consent">'
            f'<input type="hidden" name="tx" value="{escape(tx)}">'
            f'<input type="hidden" name="csrf" value="{self.csrf("code", f"{tx}|{pre}")}">'
            f'<label>Code <input name="code" inputmode="numeric" autocomplete="one-time-code" maxlength="9" '
            f'required></label> <button type="submit" name="action" value="code">{tr("Weiter")}</button></form>',
            status,
        )
        response.set_cookie(PRE_COOKIE, pre, max_age=900, path="/consent", secure=not self.config.dev,
                            httponly=True, samesite="lax")
        return response

    async def consent_post(self, request: Request) -> Response:
        form = await request.form()
        tx, action = form.get("tx"), form.get("action")
        if not isinstance(tx, str):
            return self.page(tr("Anfrage ungültig"), tr("<p>Die Anfrage ist unvollständig.</p>"), 400)
        row, params = self._tx_context(tx)
        if row is None:
            return self._request_expired()
        if action == "code":
            return self._redeem_code(request, form, tx)
        if action not in ("allow", "deny"):
            return self.page(tr("Anfrage ungültig"), tr("<p>Unbekannte Aktion.</p>"), 400)
        device = self.store.device_by_cookie(request.cookies.get(DEVICE_COOKIE))
        if device is None:
            return self.not_signed_in()
        if not self.csrf_ok(form.get("csrf"), "consent", f"{tx}|{device['device_id']}"):
            self.store.audit(f"person:{device['person_id']}", "consent", row["client_id"], "rejected:csrf")
            return self._form_invalid()
        if self.store.consume_auth_tx(tx) is None:
            return self.page(tr("Anfrage ungültig"), tr("<p>Die Anfrage wurde schon beantwortet.</p>"), 400)
        actor = f"person:{device['person_id']}"
        if action == "deny":
            self.store.audit(actor, "consent", row["client_id"], "denied")
            target = construct_redirect_uri(params["redirect_uri"], error="access_denied", state=params["state"])
        else:
            code = self.store.create_code(row["client_id"], device["person_id"], device["device_id"], params)
            self.store.audit(actor, "consent", row["client_id"], "granted")
            target = construct_redirect_uri(params["redirect_uri"], code=code, state=params["state"])
        return RedirectResponse(target, status_code=302, headers={"Cache-Control": "no-store"})

    def _redeem_code(self, request: Request, form, tx: str) -> Response:
        pre = request.cookies.get(PRE_COOKIE, "")
        if not pre or not self.csrf_ok(form.get("csrf"), "code", f"{tx}|{pre}"):
            return self._code_form(tx, request, tr("Das Formular ist ungültig. Bitte erneut versuchen."), 403)
        ip = rate_ip(client_ip(request.scope, self.config.trust_proxy))
        if not (self.store.hit(f"linkcode:{ip}", LINK_CODE_TRIES_PER_IP, 600)
                and self.store.hit("linkcode:*", LINK_CODE_TRIES_GLOBAL, 600)):
            return self.page(tr("Zu viele Versuche"), tr("<p>Bitte warten Sie einige Minuten.</p>"), 429)
        code = form.get("code")
        result = self.store.redeem_link_code(code, self.label(request)) if isinstance(code, str) else None
        if result is None:
            self.store.audit("anon", "linkcode.redeem", None, "rejected")
            return self._code_form(tx, request, tr("Der Code ist falsch oder abgelaufen."), 400)
        person, device_id, cookie = result
        self.store.audit(f"person:{person['id']}", "linkcode.redeem", f"device:{device_id}", "ok")
        response = RedirectResponse(f"/consent?tx={quote(tx)}", status_code=303)
        self.set_device_cookie(response, cookie)
        response.delete_cookie(PRE_COOKIE, path="/consent")
        return response

    # /logout

    async def logout_get(self, request: Request) -> Response:
        device = self.store.device_by_cookie(request.cookies.get(DEVICE_COOKIE), slide=False)
        if device is None:
            return self.not_signed_in()
        return self.page(
            tr("Abmelden"),
            tr("<p>Dieses Gerät abmelden? Verbindungen zu Claude, die über dieses Gerät erteilt wurden, "
               "enden damit ebenfalls.</p>")
            + '<form method="post" action="/logout">'
            f'<input type="hidden" name="csrf" value="{self.csrf("logout", str(device["device_id"]))}">'
            f'<button type="submit">{tr("Abmelden")}</button></form>',
        )

    async def logout_post(self, request: Request) -> Response:
        device = self.store.device_by_cookie(request.cookies.get(DEVICE_COOKIE), slide=False)
        if device is None:
            return self.not_signed_in()
        form = await request.form()
        if not self.csrf_ok(form.get("csrf"), "logout", str(device["device_id"])):
            return self._form_invalid()
        self.store.revoke_device(device["device_id"])
        self.store.audit(f"person:{device['person_id']}", "device.logout", f"device:{device['device_id']}", "ok")
        response = self.page(tr("Abgemeldet"), tr("<p>Dieses Gerät ist abgemeldet.</p>"))
        response.delete_cookie(DEVICE_COOKIE, path="/", secure=not self.config.dev, httponly=True, samesite="lax")
        return response

    def install(self, mcp: MCPServer) -> None:
        mcp.custom_route("/join/{token}", methods=["GET"])(self.join_get)
        mcp.custom_route("/join/{token}", methods=["POST"])(self.join_post)
        mcp.custom_route("/link", methods=["GET"])(self.link_get)
        mcp.custom_route("/link", methods=["POST"])(self.link_post)
        mcp.custom_route("/consent", methods=["GET"])(self.consent_get)
        mcp.custom_route("/consent", methods=["POST"])(self.consent_post)
        mcp.custom_route("/logout", methods=["GET"])(self.logout_get)
        mcp.custom_route("/logout", methods=["POST"])(self.logout_post)


# -- edge middleware -------------------------------------------------------


class EdgeMiddleware:
    """Outermost layer: per-address rate limits, form size limit, security headers."""

    def __init__(self, app: ASGIApp, store: Store, config: Config):
        self.app = app
        self.store = store
        self.config = config

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path, method = scope["path"], scope["method"]
        ip = rate_ip(client_ip(scope, self.config.trust_proxy))
        for prefix, limit in RATE_LIMITS:
            if path == prefix.rstrip("/") or path.startswith(prefix):
                if not self.store.hit(f"{prefix}:{ip}", limit):
                    await _plain(429, "Too many requests", {"retry-after": "60"})(scope, receive, send)
                    return
                break
        if method == "POST" and path.startswith(FORM_PATHS):
            length = _header(scope, b"content-length")
            if length is None or not length.isdigit() or int(length) > MAX_FORM_BYTES:
                await _plain(413, "Request too large")(scope, receive, send)
                return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                names = {k.lower() for k, _ in headers}
                extra = [(b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"no-referrer")]
                ctype = next((v for k, v in headers if k.lower() == b"content-type"), b"")
                if ctype.startswith(b"text/html"):
                    extra += [(b"x-frame-options", b"DENY")]
                    if b"content-security-policy" not in names:
                        extra.append((b"content-security-policy",
                                      b"default-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
                                      b"form-action 'self'"))
                    headers = [(k, v) for k, v in headers if k.lower() != b"cache-control"]
                    extra.append((b"cache-control", b"no-store"))
                headers += [(k, v) for k, v in extra if k not in names]
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers", []):
        if key == name:
            return value.decode("latin-1")
    return None


def _plain(status: int, text: str, headers: dict[str, str] | None = None) -> Response:
    return Response(text, status_code=status, media_type="text/plain", headers=headers)


class AgentAlias:
    """Macht /agent und /team zu weiteren Adressen von /mcp (siehe Config.agent_url, Config.team_url).

    Innen läuft alles als /mcp. Nach außen bleibt die Adresse stimmig: Der 401-Hinweis nennt die
    Metadaten der jeweiligen Adresse, damit der Client die Resource-Angabe mit seiner Adresse vergleichen kann."""

    PRM_MCP = b"/.well-known/oauth-protected-resource/mcp"
    ALIASES = {"/agent": b"/.well-known/oauth-protected-resource/agent",
               "/team": b"/.well-known/oauth-protected-resource/team"}

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        prm = self.ALIASES.get(scope["path"]) if scope["type"] == "http" else None
        if prm is None:
            await self.app(scope, receive, send)
            return
        inner = {**scope, "path": "/mcp", "raw_path": b"/mcp"}

        async def send_fixed(message: Message) -> None:
            if message["type"] == "http.response.start":
                message = {**message, "headers": [
                    (k, v.replace(self.PRM_MCP, prm) if k.lower() == b"www-authenticate" else v)
                    for k, v in message.get("headers", [])]}
            await send(message)

        await self.app(inner, receive, send_fixed)
