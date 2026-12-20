from __future__ import annotations

import shutil
import sqlite3
import subprocess

import httpx
import pytest

from careerops.app import create_app
from careerops.dev import DEFAULT_BIN, make_hermes_home, make_kanban, seed_career
from careerops.settings import Settings

LOGIN = "operator@example.com"


@pytest.fixture(scope="session")
def seed_template(tmp_path_factory):
    d = tmp_path_factory.mktemp("seed") / "db"
    seed_career(d)
    c = sqlite3.connect(d / "career.db")
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    c.close()
    return d


@pytest.fixture
def env(tmp_path, seed_template):
    db = tmp_path / "db"
    db.mkdir()
    shutil.copy(seed_template / "career.db", db / "career.db")
    make_kanban(tmp_path / "kanban.db")
    make_hermes_home(tmp_path / "home")
    return tmp_path


def make_settings(root, **over) -> Settings:
    base = dict(careerdb_dir=root / "db", kanban_db=root / "kanban.db", hermes_home=root / "home",
                careerdb_bin=DEFAULT_BIN, allowed_logins=LOGIN, allowed_hosts="testserver,localhost,127.0.0.1",
                dev=False, post_rate_limit=1000, poll_interval=0.2, state_dir=root / "state")
    base.update(over)
    return Settings(**base)


@pytest.fixture
def settings(env) -> Settings:
    return make_settings(env)


class Client:
    def __init__(self, http: httpx.AsyncClient):
        self.http = http
        self.token: str | None = None

    async def get(self, path, **kw):
        kw.setdefault("headers", {"Tailscale-User-Login": LOGIN})
        return await self.http.get(path, **kw)

    async def post(self, path, data=None, csrf=True, **kw):
        if csrf and self.token is None:
            await self.get("/")
            self.token = self.http.cookies.get("careerops_csrf")
        headers = {"Tailscale-User-Login": LOGIN, **kw.pop("headers", {})}
        if csrf:
            headers.setdefault("X-CSRF-Token", self.token)
        return await self.http.post(path, data=data or {}, headers=headers, **kw)


@pytest.fixture
async def app(settings):
    application = create_app(settings)
    async with application.router.lifespan_context(application):
        yield application


@pytest.fixture
async def client(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="https://testserver") as http:
        yield Client(http)


def cli(settings: Settings, *args: str, actor: str = "career-test") -> dict:
    import json
    p = subprocess.run([settings.careerdb_bin, *args, "--json", "--actor", actor, "--dir", str(settings.careerdb_dir)],
                       capture_output=True, text=True, check=True)
    return json.loads(p.stdout)


def event_rows(settings: Settings) -> list[sqlite3.Row]:
    c = sqlite3.connect(f"file:{settings.career_db_path}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    rows = c.execute("SELECT * FROM events ORDER BY id").fetchall()
    c.close()
    return rows
