"""Settings from environment variables. Nothing else reads os.environ."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

_TRUE = {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Config:
    base_url: str  # public origin, no trailing slash, e.g. https://dispatchd.example.com
    data: Path
    brand_name: str = "Dispatchd"
    firm_name: str = ""  # Name der Firma in den Startfragen, z. B. "Acme"; leer: "die Firma"
    lang: str = "de"
    report_interval_min: int = 20
    presence: str = "private"
    scope: str = "all"
    repo_remote: str | None = None
    dev: bool = False
    trust_proxy: bool = False
    tz: str = "Europe/Berlin"
    guard_params: bool = False
    confidential: str = ""  # was außerdem nie in Berichte darf, z. B. "Preise, Verträge"; geht als Hinweis an Claude
    files_hint: str = ""  # wo das Team Dateien ablegt, z. B. "Netzlaufwerk, Ordner Projekte/<Kürzel>/<Projekt>/"

    @property
    def mcp_url(self) -> str:
        return self.base_url + "/mcp"

    @property
    def agent_url(self) -> str:
        """Zweite Adresse desselben MCP-Endpunkts, nur für das Plugin. Claude Code unterdrückt einen
        Plugin-Server, dessen Adresse schon ein Connector trägt. Mit eigener Adresse bleibt er bestehen."""
        return self.base_url + "/agent"

    @property
    def team_url(self) -> str:
        """Dritte Adresse desselben Endpunkts für den claude.ai-Connector „Team Dispatchd“.
        /mcp und /agent sind in der Organisation schon an alte Connectoren vergeben."""
        return self.base_url + "/team"

    @property
    def host(self) -> str:
        return urlsplit(self.base_url).netloc

    @property
    def db_path(self) -> Path:
        return self.data / "dispatchd.db"

    def secret_key(self) -> bytes:
        """Server secret for CSRF tokens. Created once with mode 0600."""
        path = self.data / "secret.key"
        if not path.exists():
            self.data.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(secrets.token_bytes(32))
        key = path.read_bytes()
        if len(key) < 32:
            raise RuntimeError(f"{path} is too short")
        return key

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Config:
        env = dict(os.environ if env is None else env)
        dev = env.get("DISPATCHD_DEV", "").lower() in _TRUE
        raw = env.get("DISPATCHD_BASE_URL", "").strip()
        if not raw:
            raise ValueError("DISPATCHD_BASE_URL is required")
        parts = urlsplit(raw)
        if parts.scheme not in ("https", "http") or not parts.hostname:
            raise ValueError("DISPATCHD_BASE_URL must be an absolute http(s) URL")
        if parts.scheme == "http" and not dev:
            raise ValueError("DISPATCHD_BASE_URL must use https (http only with DISPATCHD_DEV=1)")
        if parts.path not in ("", "/") or parts.query or parts.fragment:
            raise ValueError("DISPATCHD_BASE_URL must be an origin without path, query or fragment")
        presence = env.get("DISPATCHD_PRESENCE", "private")
        if presence not in ("private", "team"):
            raise ValueError("DISPATCHD_PRESENCE must be 'private' or 'team'")
        if env.get("DISPATCHD_LANG", "de") not in ("de", "en"):
            raise ValueError("DISPATCHD_LANG must be 'de' or 'en'")
        return cls(
            base_url=f"{parts.scheme}://{parts.netloc}",
            data=Path(env.get("DISPATCHD_DATA", "./data")).resolve(),
            brand_name=env.get("DISPATCHD_BRAND_NAME", "Dispatchd"),
            firm_name=env.get("DISPATCHD_FIRM_NAME", "").strip(),
            lang=env.get("DISPATCHD_LANG", "de"),
            report_interval_min=int(env.get("DISPATCHD_REPORT_INTERVAL_MIN", "20")),
            presence=presence,
            scope=env.get("DISPATCHD_SCOPE", "all"),
            repo_remote=env.get("DISPATCHD_REPO_REMOTE") or None,
            dev=dev,
            trust_proxy=env.get("DISPATCHD_TRUST_PROXY", "").lower() in _TRUE,
            tz=env.get("DISPATCHD_TZ", "Europe/Berlin"),
            guard_params=env.get("DISPATCHD_GUARD_PARAMS", "").lower() in _TRUE,
            confidential=env.get("DISPATCHD_CONFIDENTIAL", "").strip(),
            files_hint=env.get("DISPATCHD_FILES_HINT", "").strip(),
        )
