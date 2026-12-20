#!/bin/bash
# Workday's Cloudflare answers the the cloud provider datacenter IP with a bot challenge, so the Workday fetch runs HERE
# (home IP, public API, no evasion) and the resulting candidates are shipped to the server over the tailnet.
# The server validates every field again and writes the CRM (job-ingest --import-candidates -); this script
# never touches the database. Scheduled by launchd (scripts/install-mac-workday.sh), twice daily.
#
#   scripts/workday-pull-mac.sh [--company NAME]     (extra args go to the export, e.g. for a manual test)
#
# The server end is a dedicated ssh key whose authorized_keys line forces `job-ingest --import-candidates -`
# (server/install-ingest-key.sh), so no remote command is sent. Silent skip (exit 0) when the server is
# unreachable (Mac off the tailnet). Log: ~/Library/Logs/hermes-workday-pull.log.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
LOG=${HERMES_WORKDAY_LOG:-$HOME/Library/Logs/hermes-workday-pull.log}
KEY=${HERMES_INGEST_KEY:-$HOME/.ssh/id_ed25519_hermes_ingest}
HOST=${HERMES_INGEST_HOST:-your-host.example}
mkdir -p "$(dirname "$LOG")"
# keep the log small: trim to the last 500 lines once it passes ~200 KB
if [ -f "$LOG" ] && [ "$(stat -f %z "$LOG")" -gt 200000 ]; then tail -n 500 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"; fi
exec >>"$LOG" 2>&1
log() { printf '%s %s\n' "$(date '+%F %T')" "$*"; }

[ -f "$KEY" ] || { log "no ingest key at $KEY (run scripts/install-mac-workday.sh)"; exit 1; }
# Reachability probe: a TCP connect only (an ssh probe would run the forced import command).
if ! /usr/bin/nc -z -G 8 "$HOST" 22 2>/dev/null; then
  log "server unreachable (Tailscale off?); skipping"; exit 0
fi

tmp=$(mktemp "${TMPDIR:-/tmp}/workday-export.XXXXXX")
trap 'rm -f "$tmp"' EXIT
log "exporting workday candidates"
# macOS python's TLS can fail against some hosts; the code falls back to curl, and this forces it.
if ! JOB_INGEST_FETCHER=curl python3 -I tools/job-ingest/job_ingest.py --source workday --export-candidates - "$@" > "$tmp"; then
  log "export FAILED (every selected source failed); nothing sent"; exit 1
fi
log "shipping $(wc -c < "$tmp" | tr -d ' ') bytes"
out=$(ssh -T -i "$KEY" -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=15 -o ServerAliveCountMax=4 \
      admin@"$HOST" < "$tmp" 2>&1) && rc=0 || rc=$?
# no output from the server = imported fine; anything printed is a "needs attention" message
if [ $rc -ne 0 ] || [ -n "$out" ]; then log "server said (rc=$rc): $out"; fi
if [ $rc -eq 0 ]; then log "done"; else log "import FAILED rc=$rc"; fi
exit $rc
