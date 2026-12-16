"""ASGI application: MCP endpoint at /mcp, OAuth endpoints from the SDK, web sign-in pages."""

from __future__ import annotations

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse

from dispatchd import i18n
from dispatchd.auth import SCOPE, AgentAlias, DispatchdAccessToken, EdgeMiddleware, OAuthProvider, Web
from dispatchd.config import Config
from dispatchd.service import Caller
from dispatchd.store import Store


def current_person(ctx: Context) -> Caller:
    """Person and device behind the current MCP request.

    Reads the token the bearer middleware validated for this very HTTP request
    (person active, device not revoked, token not expired or revoked)."""
    request = ctx.request_context.request
    user = request.scope.get("user") if request is not None else None
    token = user.access_token if isinstance(user, AuthenticatedUser) else get_access_token()
    if not isinstance(token, DispatchdAccessToken):
        raise ToolError("not authenticated")
    return Caller(token.person_id, token.device_id, token.kz, token.name, token.role, token.client_id)


def build_app(config: Config | None = None) -> Starlette:
    config = config or Config.from_env()
    i18n.use(config.lang)
    config.data.mkdir(parents=True, exist_ok=True)
    store = Store(config.db_path)
    provider = OAuthProvider(store, config)
    mcp = MCPServer(
        name=config.brand_name,
        auth_server_provider=provider,
        auth=AuthSettings(
            issuer_url=config.base_url,
            resource_server_url=config.mcp_url,
            validate_token_resource=True,
            required_scopes=[SCOPE],
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]
            ),
            revocation_options=RevocationOptions(enabled=True),
        ),
    )
    web = Web(store, config, provider)
    web.install(mcp)

    @mcp.custom_route("/.well-known/oauth-protected-resource/agent", methods=["GET"])
    async def agent_resource(_: Request) -> JSONResponse:  # RFC 9728 für die zweite Adresse
        return JSONResponse({"resource": config.agent_url, "authorization_servers": [config.base_url],
                             "scopes_supported": [SCOPE], "bearer_methods_supported": ["header"]},
                            headers={"Cache-Control": "public, max-age=3600"})

    @mcp.custom_route("/.well-known/oauth-protected-resource/team", methods=["GET"])
    async def team_resource(_: Request) -> JSONResponse:  # RFC 9728 für die dritte Adresse
        return JSONResponse({"resource": config.team_url, "authorization_servers": [config.base_url],
                             "scopes_supported": [SCOPE], "bearer_methods_supported": ["header"]},
                            headers={"Cache-Control": "public, max-age=3600"})

    @mcp.custom_route("/health", methods=["GET"])
    async def health(_: Request) -> JSONResponse:
        return JSONResponse({"ok": True})

    from dispatchd import plugin_pack, tools  # lokal: tools importiert current_person aus diesem Modul nicht
    from dispatchd.kurator import Repo
    from dispatchd.service import Service

    repo = Repo(str(config.data / "repo"), config.repo_remote) if config.repo_remote else None
    service = Service(store, config, repo)
    tools.register(mcp, service, current_person)
    plugin_pack.install(mcp, config)
    from dispatchd.web import Dashboard

    Dashboard(store, config, service, web).install(mcp)

    app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,  # jede Anfrage steht für sich: Neustarts und Updates brechen keine Sitzung
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[config.host, "127.0.0.1:*", "localhost:*", "[::1]:*"],
            allowed_origins=[config.base_url],
        ),
    )
    app.add_middleware(EdgeMiddleware, store=store, config=config)
    app.add_middleware(AgentAlias)  # zuletzt hinzugefügt = ganz außen: Limits und Header greifen auch für /agent
    app.state.store = store
    app.state.config = config
    app.state.service = service
    return app
