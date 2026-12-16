"""Dashboard und Admin im Browser. Anmeldung über das Geräte-Cookie, Schreibzugriffe mit CSRF-Token.

Die Oberfläche liegt als feste Dateien in dispatchd/static/ (CSP: nur eigene Quellen).
Daten kommen als JSON aus /api/state und /api/admin."""

from __future__ import annotations

import json
import mimetypes
from pathlib import Path
from typing import Any

import anyio
from mcp.server.mcpserver import MCPServer
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from dispatchd import i18n, plugin_pack
from dispatchd.auth import DEVICE_COOKIE, Web
from dispatchd.config import Config
from dispatchd.i18n import tr
from dispatchd.service import Caller, Refused, Service
from dispatchd.store import Store

STATIC = Path(__file__).parent / "static"
mimetypes.add_type("font/woff2", ".woff2")  # fehlt in schlanken Linux-Images
MAX_JSON = 16 * 1024
CSP_APP = ("default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; font-src 'self'; "
           "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


class Dashboard:
    def __init__(self, store: Store, config: Config, service: Service, web: Web):
        self.store, self.config, self.service, self.web = store, config, service, web

    # -- Hilfen -------------------------------------------------------------

    def _caller(self, request: Request) -> Caller | None:
        d = self.store.device_by_cookie(request.cookies.get(DEVICE_COOKIE))
        return Caller(d["person_id"], d["device_id"], d["kz"], d["name"], d["role"], "web") if d else None

    def _token(self, caller: Caller) -> str:
        return self.web.csrf("api", str(caller.device_id))

    async def _write(self, request: Request, admin: bool = False) -> tuple[Caller, dict[str, Any]] | JSONResponse:
        """Geprüfter Schreibzugriff: Cookie, CSRF-Kopfzeile, Rolle, kleine JSON-Nutzlast."""
        caller = self._caller(request)
        if caller is None:
            return JSONResponse({"error": "not_signed_in"}, 401)
        if not self.web.csrf_ok(request.headers.get("x-csrf"), "api", str(caller.device_id)):
            self.store.audit(f"person:{caller.person_id}", "api.write", request.url.path, "rejected:csrf")
            return JSONResponse({"error": "csrf"}, 403)
        if admin and caller.role != "admin":
            self.store.audit(f"person:{caller.person_id}", "api.admin", request.url.path, "rejected:role")
            return JSONResponse({"error": "forbidden"}, 403)
        body = b""
        async for part in request.stream():  # beim Lesen begrenzen, nicht danach
            body += part
            if len(body) > MAX_JSON:
                return JSONResponse({"error": "too_large"}, 413)
        try:
            data = json.loads(body or b"{}")
        except ValueError:
            return JSONResponse({"error": "bad_json"}, 400)
        if not isinstance(data, dict):
            return JSONResponse({"error": "bad_json"}, 400)
        return caller, data

    # -- Seiten und Dateien ---------------------------------------------------

    async def index(self, request: Request) -> Response:
        if self._caller(request) is None:
            return self.web.not_signed_in()
        html = i18n.index_html(self.config.brand_name)
        return Response(html, media_type="text/html; charset=utf-8", headers={"Content-Security-Policy": CSP_APP})

    async def static(self, request: Request) -> Response:
        name = request.path_params["path"]
        target = (STATIC / name).resolve()
        if STATIC.resolve() not in target.parents or not target.is_file() or target.name == "index.html":
            return Response("Not found", 404, media_type="text/plain")
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "image/svg+xml"):
            ctype += "; charset=utf-8"
        # Schriften ändern sich nie. Skript und Stile prüft der Browser bei jedem Aufruf neu,
        # sonst zeigt er nach einem Update bis zu einer Stunde den alten Stand.
        cache = "public, max-age=2592000" if name.startswith("fonts/") else "no-cache"
        return Response(target.read_bytes(), media_type=ctype, headers={"Cache-Control": cache})

    # -- Daten ----------------------------------------------------------------

    async def state(self, request: Request) -> JSONResponse:
        caller = self._caller(request)
        if caller is None:
            return JSONResponse({"error": "not_signed_in"}, 401)
        data = await anyio.to_thread.run_sync(self.service.state, caller)
        data["csrf"] = self._token(caller)
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    async def respond(self, request: Request) -> JSONResponse:
        got = await self._write(request)
        if isinstance(got, JSONResponse):
            return got
        caller, data = got
        try:
            msg = await anyio.to_thread.run_sync(
                lambda: self.service.respond(caller, data.get("proposal_id"), bool(data.get("accept")),
                                             str(data.get("reason") or "")))
        except Refused as e:
            return JSONResponse({"error": "refused", "message": str(e)}, 400)
        return JSONResponse({"ok": True, "message": msg})

    async def _project_flag(self, request: Request, fn) -> JSONResponse:
        got = await self._write(request)
        if isinstance(got, JSONResponse):
            return got
        caller, data = got
        try:
            msg = await anyio.to_thread.run_sync(lambda: fn(caller, str(data.get("key") or ""), bool(data.get("on"))))
        except Refused as e:
            return JSONResponse({"error": "refused", "message": str(e)}, 400)
        return JSONResponse({"ok": True, "message": msg})

    async def project(self, request: Request) -> JSONResponse:
        caller = self._caller(request)
        if caller is None:
            return JSONResponse({"error": "not_signed_in"}, 401)
        try:
            data = await anyio.to_thread.run_sync(lambda: self.service.project_detail(caller, request.query_params.get("key", "")))
        except Refused as e:
            return JSONResponse({"error": "refused", "message": str(e)}, 404)
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    async def _do(self, request: Request, fn) -> JSONResponse:
        got = await self._write(request)
        if isinstance(got, JSONResponse):
            return got
        caller, data = got
        try:
            msg = await anyio.to_thread.run_sync(lambda: fn(caller, {k: str(v if v is not None else "") for k, v in data.items()}))
        except Refused as e:
            return JSONResponse({"error": "refused", "message": str(e)}, 400)
        return JSONResponse({"ok": True, "message": msg})

    async def task(self, request: Request) -> JSONResponse:
        """Aufgabe ändern. "start" und "prompt" liefern zusätzlich den Auftrag für die Claude-Sitzung."""
        got = await self._write(request)
        if isinstance(got, JSONResponse):
            return got
        caller, data = got
        d = {k: str(v if v is not None else "") for k, v in data.items()}
        key, ref, action = d.get("key", ""), d.get("ref", ""), d.get("action", "")

        def work() -> dict[str, Any]:
            if action == "prompt":
                return {"ok": True, "message": tr("Auftrag für Claude erstellt."),
                        "prompt": self.service.task_prompt(caller, key, ref)}
            msg, new_ref = self.service.task_action(caller, key, ref, action, d.get("value", ""))
            out: dict[str, Any] = {"ok": True, "message": msg}
            if action == "start":
                out["prompt"] = self.service.task_prompt(caller, key, new_ref)
            return out
        try:
            return JSONResponse(await anyio.to_thread.run_sync(work))
        except Refused as e:
            return JSONResponse({"error": "refused", "message": str(e)}, 400)

    async def draft(self, request: Request) -> JSONResponse:
        return await self._do(request, lambda c, d: self.service.draft(
            c, d.get("id", ""), d.get("action", ""), d.get("text", "")))

    async def compose(self, request: Request) -> JSONResponse:
        return await self._do(request, lambda c, d: self.service.compose(
            c, d.get("key", ""), d.get("kind", ""), d.get("text", ""), d.get("to", ""), d.get("due", ""), d.get("where", "")))

    async def project_share(self, request: Request) -> JSONResponse:
        return await self._project_flag(request, self.service.share)

    async def project_hide(self, request: Request) -> JSONResponse:
        return await self._project_flag(request, self.service.hide)

    # -- Admin ----------------------------------------------------------------

    async def admin(self, request: Request) -> JSONResponse:
        caller = self._caller(request)
        if caller is None:
            return JSONResponse({"error": "not_signed_in"}, 401)
        if caller.role != "admin":
            return JSONResponse({"error": "forbidden"}, 403)
        people = await anyio.to_thread.run_sync(self.service.admin_people)
        return JSONResponse({
            "csrf": self._token(caller), "people": people,
            "connect": {"connector_url": self.config.mcp_url, "connector_name": self.config.brand_name,
                        "managed_settings": plugin_pack.managed_settings(self.config)},
            "audit": [{"ts": r["ts"], "actor": r["actor"], "action": r["action"], "target": r["target"],
                       "result": r["result"]} for r in self.store.audit_rows(40)],
            "pending": len(self.store.events("pending", 50)),
        }, headers={"Cache-Control": "no-store"})

    async def _admin_write(self, request: Request, fn) -> JSONResponse:
        got = await self._write(request, admin=True)
        if isinstance(got, JSONResponse):
            return got
        caller, data = got
        try:
            out = fn(caller, data)
        except Refused as e:
            return JSONResponse({"error": "refused", "message": str(e)}, 400)
        # Der Link wird genau einmal angezeigt und nirgends gespeichert.
        return JSONResponse({"ok": True, **({"link": out} if out else {})}, headers={"Cache-Control": "no-store"})

    async def admin_person(self, request: Request) -> JSONResponse:
        return await self._admin_write(request, lambda c, d: self.service.admin_add_person(
            c, str(d.get("kz") or ""), str(d.get("name") or "")))

    async def admin_invite(self, request: Request) -> JSONResponse:
        return await self._admin_write(request, lambda c, d: self.service.admin_invite(c, str(d.get("kz") or "")))

    async def admin_active(self, request: Request) -> JSONResponse:
        return await self._admin_write(request, lambda c, d: self.service.admin_set_active(
            c, str(d.get("kz") or ""), bool(d.get("active"))))

    def install(self, mcp: MCPServer) -> None:
        mcp.custom_route("/", methods=["GET"])(self.index)
        mcp.custom_route("/static/{path:path}", methods=["GET"])(self.static)
        mcp.custom_route("/api/state", methods=["GET"])(self.state)
        mcp.custom_route("/api/respond", methods=["POST"])(self.respond)
        mcp.custom_route("/api/project", methods=["GET"])(self.project)
        mcp.custom_route("/api/task", methods=["POST"])(self.task)
        mcp.custom_route("/api/compose", methods=["POST"])(self.compose)
        mcp.custom_route("/api/draft", methods=["POST"])(self.draft)
        mcp.custom_route("/api/project/share", methods=["POST"])(self.project_share)
        mcp.custom_route("/api/project/hide", methods=["POST"])(self.project_hide)
        mcp.custom_route("/api/admin", methods=["GET"])(self.admin)
        mcp.custom_route("/api/admin/person", methods=["POST"])(self.admin_person)
        mcp.custom_route("/api/admin/invite", methods=["POST"])(self.admin_invite)
        mcp.custom_route("/api/admin/active", methods=["POST"])(self.admin_active)
