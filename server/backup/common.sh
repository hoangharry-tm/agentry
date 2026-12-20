# Shared by the hermes-backup scripts (sourced, not executed). Runs as root from system units.
# shellcheck shell=bash
export RESTIC_REPOSITORY="${RESTIC_REPOSITORY:-/var/backups/hermes-restic}"
export RESTIC_PASSWORD_FILE="${RESTIC_PASSWORD_FILE:-/root/.config/hermes-backup/restic-password}"
STATE=/var/lib/hermes-backup
# Sanitized, world-readable freshness file for the ops-health dashboard (hermes user reads it; see write_status).
HEALTH_DIR=/var/lib/hermes-health
export RESTIC_CACHE_DIR="$STATE/cache"   # /root is read-only under ProtectHome=read-only
LIBDIR=/usr/local/lib/hermes-backup
HHOME=/home/hermes
NOTIFY_TARGET="discord:REPLACE_WITH_SYSTEM_CHANNEL_ID"   # #system (same channel the quota governor uses)

log() { printf '%s %s\n' "$(date -u +%FT%TZ)" "$*"; }

# Post a message to #system. Runs the hermes CLI in a fresh transient unit as the `hermes` user:
# the CLI writes lock files under ~/.hermes, which the (ProtectSystem=strict) backup unit cannot do,
# and `runuser` inside the sandbox hits the same read-only filesystem. Never include secrets in $1.
notify() {
  timeout 120 systemd-run --wait --pipe --collect -q \
    -p User=hermes -p NoNewPrivileges=yes -p UMask=0077 -p WorkingDirectory="$HHOME" \
    -E HOME="$HHOME" -E XDG_RUNTIME_DIR=/run/user/1001 \
    timeout 90 "$HHOME/.local/bin/hermes" send --to "$NOTIFY_TARGET" "$1" >/dev/null 2>&1 \
    || log "WARN: notify failed (message: $1)"
}

# Write $STATE/status.json atomically. usage: write_status key=value ...  (merges into the old file)
# Then republish the SANITIZED freshness view to $HEALTH_DIR/backup-status.json (0644, root-owned): ONLY
# timestamps and ok/fail verdicts, derived by an allowlist. Never snapshot ids, sizes, paths, rc, messages.
# A publish failure only warns; it can never fail a backup job.
write_status() {
  python3 - "$STATE/status.json" "$HEALTH_DIR" "$@" <<'PY'
import json, os, sys, time
p, hdir = sys.argv[1], sys.argv[2]
try:
    d = json.load(open(p))
except Exception:
    d = {}
for kv in sys.argv[3:]:
    k, v = kv.split("=", 1)
    d[k] = int(v) if v.lstrip("-").isdigit() else v
tmp = p + ".tmp"
with open(tmp, "w") as f:
    json.dump(d, f, indent=1)
os.replace(tmp, p)

def num(k):
    v = d.get(k)
    return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None
def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)) if t else None
def verdict(k):
    v = d.get(k)
    return None if v is None else ("ok" if v == 1 else "fail")
try:
    now = int(time.time())
    ok, fail = num("last_ok"), num("last_fail")
    pub = {
        "schema": 1,
        "published_at": now,
        "last_success": ok,
        "last_success_iso": iso(ok),
        "last_failure": fail,
        "last_status": None if not (ok or fail) else ("fail" if fail and (not ok or fail > ok) else "ok"),
        "last_backup_age_seconds": None if not ok else max(0, now - ok),
        "last_check_result": verdict("last_check_ok"),
        "last_check_at": num("last_check"),
        "last_restore_test_result": verdict("last_restore_test_ok"),
        "last_restore_test_at": num("last_restore_test"),
    }
    os.makedirs(hdir, mode=0o755, exist_ok=True)
    out = os.path.join(hdir, "backup-status.json")
    fd = os.open(out + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    with os.fdopen(fd, "w") as f:
        json.dump(pub, f, indent=1)
    os.chmod(out + ".tmp", 0o644)
    os.replace(out + ".tmp", out)
except Exception as e:
    print("WARN: health publish failed: %s" % type(e).__name__, file=sys.stderr)
PY
}
