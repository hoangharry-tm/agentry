"""Configuration (env prefix CAREEROPS_). No secrets live here."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

PKG = Path(__file__).resolve().parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CAREEROPS_", env_file=None, extra="ignore")

    careerdb_dir: Path = Path("/home/hermes/shared/career/db")
    kanban_db: Path = Path("/home/hermes/.hermes/kanban.db")
    hermes_home: Path = Path("/home/hermes/.hermes")
    careerdb_bin: str = "/opt/careerops/current/careerdb/careerdb"
    allowed_logins: str = ""  # comma separated Tailscale logins
    allowed_hosts: str = "localhost,127.0.0.1"  # comma separated, port ignored
    trust_forwarded_host: bool = False  # prod: tailscale serve -> unix socket sends Host: localhost
    dev: bool = False
    dev_login: str = "dev@example.com"
    actor: str = "operator-dashboard"
    # Chrome extension API (/api/ext/*): comma separated chrome-extension://<id> origins; empty = API disabled
    ext_origins: str = ""
    ext_actor: str = "operator-extension"
    ext_rate_limit: int = 120  # requests per minute (any method) per login on /api/ext/*
    # Dashboard-owned state (saved views, bulk undo). Prod: /var/lib/careerops-state (systemd StateDirectory=careerops-state).
    # Unset in dev -> <careerdb_dir>/../state (the dev demo's temp dir); unset otherwise -> the prod path (disabled if unwritable).
    state_dir: Path | None = None
    packages_dir: Path = Path("/home/hermes/shared/career/packages")
    post_rate_limit: int = 30  # POSTs per minute per client
    poll_interval: float = 1.0
    heartbeat_interval: float = 15.0
    cache_ttl: float = 5.0
    write_timeout: float = 35.0
    careerdb_worker: bool = True  # persistent `careerdb serve --stdio` child; false = one spawn per write
    dev_fail_writes: bool = False  # dev only (ignored unless dev): every write returns a simulated failure after 400 ms

    @property
    def logins(self) -> set[str]:
        return {x.strip().lower() for x in self.allowed_logins.split(",") if x.strip()}

    @property
    def hosts(self) -> set[str]:
        return {x.strip().lower() for x in self.allowed_hosts.split(",") if x.strip()}

    @property
    def ext_allowed_origins(self) -> set[str]:
        return {x.strip().lower().rstrip("/") for x in self.ext_origins.split(",") if x.strip()}

    @property
    def state_path(self) -> Path:
        if self.state_dir is not None:
            return self.state_dir
        return self.careerdb_dir.parent / "state" if self.dev else Path("/var/lib/careerops-state")

    @property
    def career_db_path(self) -> Path:
        return self.careerdb_dir / "career.db"


@lru_cache
def load_lanes() -> dict:
    return json.loads((PKG / "lanes.json").read_text())


def get_settings() -> Settings:
    return Settings()
