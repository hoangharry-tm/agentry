# Career Ops

Private CRM and agent-ops dashboard for the Hermes career team. Server-rendered (FastAPI + Jinja2 + HTMX 2,
SSE live updates), no Node and no build step. Pages: Overview, Contacts (saved views, filters, sort, CSV, stage board),
Contact page, Jobs (board + table), Job page, Ops (one lane per manager), Activity, Companies, global search.

## Run in dev

```sh
cd tools/careerops
uv sync                      # Python 3.15 (uv installs it if missing)
CAREEROPS_DEV=1 uv run careerops-dev      # http://127.0.0.1:8787  (CAREEROPS_DEV_PORT to change)
```

`careerops-dev` refuses to start unless `CAREEROPS_DEV=1`, binds `127.0.0.1` only, injects the Tailscale login header,
seeds a temp `career.db` (via the real `careerdb` CLI) plus a fixture `kanban.db`, cron files and governor state, then runs
uvicorn with uvloop/httptools.

## Tests

```sh
uv run pytest -q
uv run ruff check
```

Tests use the real CLI at `../careerdb/careerdb` against temp dirs.

## Production entry

`uvicorn careerops.app:app --uds /run/careerops/app.sock --loop uvloop --http httptools --workers 1` (production: unix socket, published by `tailscale serve`; see server/systemd/careerops.service)
(one worker: pub/sub is in-process). Install with `uv sync --frozen --no-dev`. Deployment units and scripts are not in this package.

## Environment (prefix `CAREEROPS_`)

| var | default | meaning |
|---|---|---|
| `CAREERDB_DIR` | `/home/hermes/shared/career/db` | directory holding live `career.db` (WAL) |
| `CAREERDB_BIN` | `/opt/careerops/current/careerdb/careerdb` | careerdb wrapper used for ALL writes |
| `KANBAN_DB` | `/home/hermes/.hermes/kanban.db` | kanban snapshot (SQLite, replaced by atomic rename) |
| `HERMES_HOME` | `/home/hermes/.hermes` | base for `profiles/<p>/cron/jobs.json` and `company/state/quota-governor.json` |
| `ALLOWED_LOGINS` | empty (nobody) | comma list of Tailscale logins allowed in |
| `ALLOWED_HOSTS` | `localhost,127.0.0.1` | comma list of accepted Host headers (port ignored) |
| `DEV` | `false` | dev mode: injects login header, cookie not `Secure` |
| `DEV_LOGIN` | `dev@example.com` | login injected in dev mode |
| `POST_RATE_LIMIT` | `30` | POSTs per minute per client |
| `POLL_INTERVAL`, `HEARTBEAT_INTERVAL`, `CACHE_TTL`, `WRITE_TIMEOUT` | 1, 15, 5, 35 (s) | tuning |

Lanes (profile, Discord channels, guild) live in `src/careerops/lanes.json`.

## Architecture

- `db.py`: aiosqlite read-only pool for `career.db` (`mode=ro`, `query_only=ON`). Kanban reads always use a fresh
  short-lived ro connection, so a snapshot replaced by rename is never read through a stale inode. Missing tables or
  columns degrade to empty views. 5 s TTL cache for aggregates, invalidated by the watcher.
- `queries.py`: all page SQL (parameterized). `ops.py`: kanban lanes, cron status and governor (JSON cached by mtime).
- `actions.py`: Pydantic-validated forms, then `asyncio.create_subprocess_exec(careerdb ... --json --actor operator-dashboard)`
  (argv list, no shell, `--flag=value` form so values starting with `-` are safe, 35 s timeout, one global lock, minimal env).
  Job status from the UI: shortlisted, skipped, closed, rejected, interviewing, offer. Draft status: approved, discarded.
  Contact edit forms carry the originally rendered values (`o_*`) and only changed fields are sent, so a stale form cannot
  overwrite a newer agent edit.
- `live.py`: one background task polls `MAX(id)` of careerdb `events` and kanban `task_events` / `task_comments` every 1 s
  (kanban: skipped when the file's inode/mtime/size are unchanged and no `-wal` exists), publishes to an in-process pub/sub
  (bounded per-subscriber queues, drop-oldest, 500-frame ring for `Last-Event-ID` resume). `/events/stream` is SSE with a
  15 s heartbeat. Pages mark a `#live` region that re-fetches its own URL (`hx-select`) on topics such as `contacts`,
  `contact-42`, `jobs`, `job-7`, `kanban`, `lane-<profile>`, `activity`, `overview`. Agent events also produce a toast.
- Not live: Discord conversation text; only its effects (cards, comments, DB writes).

## Security notes

- Every request except `GET /healthz` needs `Tailscale-User-Login` in `ALLOWED_LOGINS` and a Host in `ALLOWED_HOSTS` (else 403).
  Only trust that header behind `tailscale serve` on loopback; never expose the port directly.
- CSRF: double-submit token (cookie `careerops_csrf`, SameSite=Strict, Secure outside dev, readable by JS) echoed in
  `X-CSRF-Token` by `app.js` on every htmx request; required on all POSTs. In-memory per-client POST rate limit.
- Strict CSP (`default-src 'self'`, no inline script/style, no inline handlers), `X-Frame-Options: DENY`, `nosniff`,
  `Referrer-Policy: no-referrer`. htmx is configured with `allowEval=false` and no indicator styles. Jinja autoescape on.
  CSV export neutralizes formula cells.
- The app never writes to the databases itself (ro connections); request bodies are never logged.
- htmx 2.0.11 and htmx-ext-sse 2.2.4 are vendored in `static/vendor/` with `SHA256SUMS` (checked by a test).
