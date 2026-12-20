"""Pure-ASGI security middleware: Tailscale login + Host allowlist, CSRF, rate limit, headers."""
from __future__ import annotations

import logging
import re
import secrets
import time
from collections import defaultdict, deque
from http.cookies import SimpleCookie

from .settings import Settings

log = logging.getLogger("careerops.auth")

CSRF_COOKIE = "careerops_csrf"
CSRF_HEADER = "x-csrf-token"
LOGIN_HEADER = "tailscale-user-login"
EXT_PREFIX = "/api/ext/"
EXT_POST_MAX = 262_144
EXT_ORIGIN_RE = re.compile(r"^chrome-extension://[a-p]{32}$")
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32,64}$")

CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
SEC_HEADERS = [
    (b"content-security-policy", CSP.encode()),
    (b"x-frame-options", b"DENY"),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
]


async def _plain(send, status: int, body: bytes = b"forbidden") -> None:
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"text/plain; charset=utf-8"),
                            (b"content-length", str(len(body)).encode()), *SEC_HEADERS]})
    await send({"type": "http.response.body", "body": body})


class SecurityMiddleware:
    def __init__(self, app, settings: Settings):
        self.app, self.s = app, settings
        self.hits: dict[str, deque[float]] = defaultdict(deque)
        self.ext_hits: dict[str, deque[float]] = defaultdict(deque)

    def _rate_limited(self, key: str) -> bool:
        now, q = time.monotonic(), self.hits[key]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= self.s.post_rate_limit:
            return True
        q.append(now)
        return False

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":  # lifespan only; websockets are not served
            if scope["type"] == "lifespan":
                await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        method, path = scope["method"], scope["path"]
        if method == "GET" and path == "/healthz":
            return await self.app(scope, receive, self._wrap(send, None))
        if self.s.dev and LOGIN_HEADER not in headers:
            headers[LOGIN_HEADER] = self.s.dev_login
        # Behind `tailscale serve` -> unix socket, Host is "localhost" and the real name is X-Forwarded-Host.
        # Only trusted when enabled (prod), where the socket is reachable only by root (tailscaled) and hermes.
        raw_host = headers.get("host", "")
        if self.s.trust_forwarded_host and headers.get("x-forwarded-host"):
            raw_host = headers["x-forwarded-host"].split(",")[0].strip()
        host = raw_host.lower().rsplit(":", 1)[0] if not raw_host.startswith("[") \
            else raw_host.lower().split("]")[0] + "]"
        if host not in self.s.hosts:
            if path.startswith(EXT_PREFIX):
                log.warning("ext 403: host not allowed (%r)", host[:80])
            return await _plain(send, 403)
        if path.startswith(EXT_PREFIX) or path == EXT_PREFIX.rstrip("/"):
            return await self._ext(scope, receive, send, headers)
        login = headers.get(LOGIN_HEADER, "").strip().lower()
        if not login or login not in self.s.logins | ({self.s.dev_login.lower()} if self.s.dev else set()):
            return await _plain(send, 403)

        cookie = SimpleCookie(headers.get("cookie", ""))
        token = cookie[CSRF_COOKIE].value if CSRF_COOKIE in cookie else ""
        valid = bool(TOKEN_RE.match(token))
        new_cookie = None
        if not valid:
            token = secrets.token_urlsafe(32)
            new_cookie = token
        scope.setdefault("state", {})["csrf_token"] = token
        scope["state"]["login"] = login

        if method not in ("GET", "HEAD", "OPTIONS"):
            if method != "POST":
                return await _plain(send, 405, b"method not allowed")
            client = f"{login}|{(scope.get('client') or ('?',))[0]}"
            if self._rate_limited(client):
                return await _plain(send, 429, b"slow down")
            sent = headers.get(CSRF_HEADER, "")
            if not valid or not sent or not secrets.compare_digest(sent, token):
                return await _plain(send, 403)
        await self.app(scope, receive, self._wrap(send, new_cookie))

    async def _ext(self, scope, receive, send, headers):
        """/api/ext/*: the Chrome extension API. Separate rules from the HTML app: no CSRF cookie (the browser-set
        Origin must be on the extension allowlist instead), JSON only, own rate limit, CORS for allowed origins only."""
        method = scope["method"]
        origin = headers.get("origin", "").strip().lower().rstrip("/")
        allowed = self.s.ext_allowed_origins
        # Chrome sends no Origin on extension GETs to hosts in host_permissions. Accept that only together with the
        # custom X-CareerOps-Ext header: a web page cannot attach a custom header cross-origin without a CORS preflight
        # (which carries its own Origin and is refused below), and <img>/links/forms cannot set headers at all.
        ext_header = headers.get("x-careerops-ext", "") == "1"
        if origin:
            if origin not in allowed or not EXT_ORIGIN_RE.match(origin):
                log.warning("ext 403: origin %r not allowed", origin[:80])
                return await _plain(send, 403)
        elif not (ext_header and allowed):
            log.warning("ext 403: no Origin and no X-CareerOps-Ext header")
            return await _plain(send, 403)
        if not origin:
            origin = sorted(allowed)[0]
        cors = [(b"access-control-allow-origin", origin.encode()), (b"vary", b"Origin"),
                (b"access-control-allow-methods", b"GET, POST"), (b"access-control-allow-headers", b"content-type, x-careerops-ext"),
                (b"access-control-max-age", b"600"), (b"cache-control", b"no-store")]

        async def reply(status: int, body: bytes = b"forbidden"):
            await send({"type": "http.response.start", "status": status,
                        "headers": [(b"content-type", b"text/plain; charset=utf-8"),
                                    (b"content-length", str(len(body)).encode()), *cors, *SEC_HEADERS]})
            await send({"type": "http.response.body", "body": body})

        if method == "OPTIONS":  # preflight carries no Tailscale-bound secret; it only reveals the allowlist decision
            return await reply(204, b"")
        login = headers.get(LOGIN_HEADER, "").strip().lower()
        if not login or login not in self.s.logins | ({self.s.dev_login.lower()} if self.s.dev else set()):
            log.warning("ext 403: %s", "no Tailscale login header" if not login else "login not allowed")
            return await reply(403)
        if method not in ("GET", "POST"):
            return await reply(405, b"method not allowed")
        now, q = time.monotonic(), self.ext_hits[login]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= self.s.ext_rate_limit:
            return await reply(429, b"slow down")
        q.append(now)
        if method == "POST":
            if headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
                return await reply(415, b"json only")
            length = headers.get("content-length", "")
            if not length.isdigit():
                return await reply(411, b"length required")
            if int(length) > EXT_POST_MAX:
                return await reply(413, b"too large")
        scope.setdefault("state", {})["login"] = login

        async def inner(message):
            if message["type"] == "http.response.start":
                hdrs = [(k, v) for k, v in message.get("headers", []) if k.lower() != b"cache-control"]
                names = {k.lower() for k, _ in hdrs}
                hdrs += [(k, v) for k, v in (*cors, *SEC_HEADERS) if k not in names]
                message = {**message, "headers": hdrs}
            await send(message)
        await self.app(scope, receive, inner)

    def _wrap(self, send, new_cookie: str | None):
        async def inner(message):
            if message["type"] == "http.response.start":
                hdrs = list(message.get("headers", []))
                names = {k.lower() for k, _ in hdrs}
                hdrs += [(k, v) for k, v in SEC_HEADERS if k not in names]
                if new_cookie:
                    flags = "; Path=/; SameSite=Strict" + ("" if self.s.dev else "; Secure")
                    hdrs.append((b"set-cookie", f"{CSRF_COOKIE}={new_cookie}{flags}".encode()))
                message = {**message, "headers": hdrs}
            await send(message)
        return inner
