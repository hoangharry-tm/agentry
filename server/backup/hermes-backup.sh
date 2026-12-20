#!/bin/bash
# Nightly backup of Hermes data into the local restic repo (copy 1 of 3; see docs/runbook.md).
#   1. snapshot every sqlite db (read-only open + Connection.backup) into $STATE/stage
#   2. restic backup: stage/ + the non-db paths from includes.txt, minus excludes.txt (secrets etc.)
#   3. restic forget --prune (7 daily / 4 weekly / 6 monthly), write status.json
# Failures post to #system; success is silent. Usage: hermes-backup.sh [--dry-run]
set -euo pipefail
# shellcheck source=common.sh
. "$(dirname "$(readlink -f "$0")")/common.sh"
dry=0; [ "${1:-}" = "--dry-run" ] && dry=1
PRUNE_DIRS=(/home/hermes/.hermes/hermes-agent /home/hermes/.hermes/installs /home/hermes/.hermes/cache
  /home/hermes/.hermes/tools /home/hermes/.hermes/sandboxes /home/hermes/.hermes/logs
  /home/hermes/shared/career/recordings)
STAGE=$STATE/stage

list=
on_exit() {
  rc=$?
  [ -z "$list" ] || rm -f "$list"
  if [ $rc -ne 0 ]; then
    log "FAILED (rc=$rc)"
    write_status last_fail="$(date +%s)" last_fail_rc=$rc 2>/dev/null || true
    [ $dry = 1 ] || notify "[backup] FAILED on hermes (rc=$rc). Check: journalctl -u hermes-backup.service" || true
  fi
}
trap on_exit EXIT

# Serialise with other backup jobs and with the Mac's rsync pull (which takes the same lock).
exec 9>"$STATE/lock"
flock -w 3600 9

umask 077
rm -rf "$STAGE"; mkdir -p "$STAGE"

log "snapshotting databases"
homes=("$HHOME/.hermes")
for p in "$HHOME"/.hermes/profiles/*/; do [ -d "$p" ] && homes+=("${p%/}"); done
dbfail=0
python3 "$LIBDIR/db-snapshot.py" "$STAGE" "$HHOME/.hermes,$HHOME/shared" -- "${PRUNE_DIRS[@]}" || dbfail=1

# Build the file list: stage tree + include paths (existing only).
list=$(mktemp "$STATE/files.XXXXXX")
echo "$STAGE" > "$list"
while read -r kind path _; do
  case "$kind" in
    @home) for h in "${homes[@]}"; do [ -e "$h/$path" ] && echo "$h/$path" >> "$list"; done ;;
    @abs)  [ -e "$path" ] && echo "$path" >> "$list" ;;
    ''|'#'*) ;;
    *) log "bad line in includes.txt: $kind $path"; exit 2 ;;
  esac
done < <(grep -Ev '^\s*(#|$)' "$LIBDIR/includes.txt")

args=(backup --files-from "$list" --exclude-file "$LIBDIR/excludes.txt" --host hermes --tag nightly --one-file-system)
if [ $dry = 1 ]; then
  log "DRY RUN: restic backup --dry-run -vv (nothing written to the repo)"
  restic "${args[@]}" --dry-run -vv
  log "dry run done; db snapshot failures: $dbfail"
  exit $dbfail
fi

log "restic backup"
restic "${args[@]}"
[ $dbfail = 0 ] || { log "a db snapshot failed; backup stored what it could"; exit 1; }

log "retention"
restic forget --compact --group-by host,tags --tag nightly --host hermes --keep-daily 7 --keep-weekly 4 --keep-monthly 6 --prune

snap=$(restic snapshots --latest 1 --json | python3 -c 'import json,sys; print(json.load(sys.stdin)[-1]["short_id"])')
write_status last_ok="$(date +%s)" last_snapshot="$snap" repo_bytes="$(du -sb "$RESTIC_REPOSITORY" | cut -f1)"
rm -rf "$STAGE"
log "ok (snapshot $snap)"
