"""FastAPI application factory."""
from __future__ import annotations

import contextlib
import hashlib
import re
from pathlib import Path
from urllib.parse import urlencode

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.datastructures import MutableHeaders
from starlette.middleware.gzip import GZipMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

from . import queries as q
from . import viz
from .actions import CareerDB
from .auth import SecurityMiddleware
from .db import CareerDBMissing, Repo
from .live import Live
from .settings import PKG, Settings, get_settings
from .state import StateStore


def _ago(v) -> str:
    d = q.parse_ts(v)
    if not d:
        return "—"
    secs = int((q.utcnow() - d).total_seconds())
    future = secs < 0
    secs = abs(secs)
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if secs >= n:
            s = f"{secs // n}{unit}"
            break
    else:
        s = "now" if secs < 10 else f"{secs}s"
    if s == "now":
        return s
    return f"in {s}" if future else f"{s} ago"


def _dt(v) -> str:
    d = q.parse_ts(v)
    return d.strftime("%b %d %H:%M") if d else "—"


def _label(v) -> str:
    return str(v).replace("_", " ") if v not in (None, "") else "—"


def _duration(secs) -> str:
    if secs is None:
        return "—"
    m, s = divmod(int(secs), 60)
    return f"{m}m {s}s" if m else f"{s}s"


def _qurl(base: str, params: dict, **over) -> str:
    merged = {**params, **over}
    clean = {k: v for k, v in merged.items() if v not in (None, "", False)}
    return base + ("?" + urlencode(clean, doseq=True) if clean else "")


_BUILD_RE = re.compile(r"^v/([0-9a-f]{10})/(.+)$")
_IMMUTABLE = "public, max-age=31536000, immutable"


def static_build(root: Path) -> str:
    """First 10 hex chars of sha256 over every static file's relative path and bytes (sorted), computed once at startup."""
    h = hashlib.sha256()
    for f in sorted(p for p in root.rglob("*") if p.is_file()):
        h.update(f.relative_to(root).as_posix().encode() + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()[:10]


class VersionedStatic(StaticFiles):
    """Same directory under `/static/<path>` (no-cache + ETag revalidation) and `/static/v/<build>/<path>`.

    The current build is immutable for a year; any other build (a page left open across a deploy) is still served, but
    no-cache. Traversal protection is StaticFiles' own (the stripped path goes through the same realpath check).
    """

    def __init__(self, *, build: str, **kw):
        super().__init__(**kw)
        self.build = build

    async def get_response(self, path: str, scope: Scope):
        m = _BUILD_RE.match(path)
        resp = await super().get_response(m.group(2) if m else path, scope)
        if resp.status_code in (200, 304):
            resp.headers["Cache-Control"] = _IMMUTABLE if m and m.group(1) == self.build else "no-cache"
        return resp


class CoRefresh:
    """Contract 3: every successful (2xx) write response carries `HX-Trigger: co-refresh` so the page re-renders at once.

    One place instead of one per route, so a new POST endpoint cannot forget it. Failures (4xx/5xx) never carry it;
    the extension API (/api/ext) is not htmx and is left alone.
    """

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"].startswith("/api/ext"):
            return await self.app(scope, receive, send)

        async def wrapped(message):
            if message["type"] == "http.response.start" and 200 <= message["status"] < 300:
                h = MutableHeaders(raw=message.setdefault("headers", []))
                if "hx-trigger" not in h:
                    h["HX-Trigger"] = "co-refresh"
            await send(message)

        await self.app(scope, receive, wrapped)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        repo = Repo(settings)
        app.state.repo = repo
        app.state.db = CareerDB(settings)
        app.state.live = Live(settings, repo)
        app.state.live.start()
        try:
            yield
        finally:
            await app.state.live.stop()
            await app.state.db.close()
            await repo.close()

    app = FastAPI(title="Career Ops", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.settings = settings
    templates = Jinja2Templates(directory=str(PKG / "templates"))  # autoescape on for .html
    templates.env.filters.update(ago=_ago, dtfmt=_dt, label=_label, duration=_duration)
    static_dir = PKG / "static"
    build = static_build(static_dir)
    app.state.static_build = build
    templates.env.globals.update(qurl=_qurl, today=q.today, lanes=None, asset=lambda p: f"/static/v/{build}/{str(p).lstrip('/')}")
    viz.register(templates.env)
    app.state.templates = templates
    app.state.state = StateStore(settings.state_path)  # saved views + bulk undo (state.py); disabled if the dir is unwritable
    app.mount("/static", VersionedStatic(directory=str(static_dir), build=build), name="static")

    from .routes import bulk as bulk_routes
    from .routes import companies as company_routes
    from .routes import ext as ext_routes
    from .routes import graph as graph_routes
    from .routes import pages, stream, views, writes
    views.register_globals(templates.env, app.state.state)
    app.include_router(pages.router)
    app.include_router(company_routes.router)
    app.include_router(writes.router)
    app.include_router(views.router)
    app.include_router(bulk_routes.router)
    app.include_router(stream.router)
    app.include_router(graph_routes.router)
    app.include_router(ext_routes.router)
    if settings.dev:  # token reference: dev only, the route does not exist (404) otherwise
        from .routes import design as design_routes
        app.include_router(design_routes.router)

    from fastapi.responses import FileResponse

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon():
        return FileResponse(PKG / "static" / "favicon.svg", media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})

    @app.exception_handler(CareerDBMissing)
    async def _missing(request: Request, exc: CareerDBMissing):
        return HTMLResponse("<h1>career.db not available</h1><p>The database file does not exist yet.</p>",
                            status_code=503)

    app.add_middleware(CoRefresh)
    app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=6)  # skips text/event-stream, images, fonts by default
    app.add_middleware(SecurityMiddleware, settings=settings)
    return app


app = create_app()  # `uvicorn careerops.app:app`; settings come from CAREEROPS_* env
