#!/bin/bash
# Restore a Hermes backup snapshot into place (run as root on the server).
#   restore.sh [--snapshot ID|latest] [--repo PATH] [--password-file PATH] [--dry-run] [--no-stop] [--dest DIR]
#
# Snapshot layout (see docs/runbook.md):
#   /home/hermes/...                                   non-db files at their real paths
#   /var/lib/hermes-backup/stage/home/hermes/...       consistent sqlite snapshots; "stage" maps to "/"
# Restore = restic restore into a temp dir, then rsync both trees onto /home/hermes (owner forced to
# hermes). Nothing is deleted: .env/auth.json (never backed up) are left alone. Anything overwritten
# is kept under /var/lib/hermes-backup/pre-restore/<timestamp>/. Stale -wal/-shm of restored dbs are removed.
set -euo pipefail
snap=latest; dry=0; nostop=0; dest=
while [ $# -gt 0 ]; do
  case "$1" in
    --snapshot) snap=$2; shift 2 ;;
    --repo) export RESTIC_REPOSITORY=$2; shift 2 ;;
    --password-file) export RESTIC_PASSWORD_FILE=$2; shift 2 ;;
    --dry-run) dry=1; shift ;;
    --no-stop) nostop=1; shift ;;
    --dest) dest=$2; nostop=1; shift 2 ;;   # restore into DIR instead of /home/hermes (for testing)
    *) echo "unknown arg $1" >&2; exit 2 ;;
  esac
done
[ "$(id -u)" = 0 ] || { echo "run as root (sudo)" >&2; exit 1; }
d=$(dirname "$(readlink -f "$0")")
# shellcheck source=common.sh
if [ -f "$d/common.sh" ]; then . "$d/common.sh"; else . /usr/local/lib/hermes-backup/common.sh; fi
mkdir -p "$STATE" && chmod 700 "$STATE"
ts=$(date -u +%Y%m%dT%H%M%SZ)
T=$(mktemp -d "$STATE/restore.XXXXXX"); trap 'rm -rf "$T"' EXIT
hctl() { runuser -u hermes -- env HOME=$HHOME XDG_RUNTIME_DIR=/run/user/1001 "$@"; }

echo "== restic restore $snap -> $T"
restic restore "$snap" --target "$T"
dest=${dest:-$HHOME}
src_files=$T$HHOME
src_dbs=$T$STATE/stage$HHOME
[ -d "$src_files" ] || [ -d "$src_dbs" ] || { echo "snapshot has no $HHOME data" >&2; exit 1; }
echo "   non-db files: $(find "$src_files" -type f 2>/dev/null | wc -l), dbs: $(find "$src_dbs" -type f 2>/dev/null | wc -l)"
if [ $dry = 1 ]; then echo "DRY RUN: would rsync the above onto $dest (nothing changed)"; exit 0; fi

if [ $nostop = 0 ]; then
  echo "== stopping gateway + governor timer"
  hctl systemctl --user stop hermes-gateway.service hermes-quota-governor.timer 2>&1 || echo "   (not running / not installed yet)"
fi

pre=$STATE/pre-restore/$ts; mkdir -p "$pre"; chmod 700 "$STATE/pre-restore" "$pre"
rs=(rsync -a --chown=hermes:hermes --backup --backup-dir="$pre")
echo "== restoring files"
[ -d "$src_files" ] && "${rs[@]}" "$src_files/" "$dest/"
echo "== restoring databases"
if [ -d "$src_dbs" ]; then
  while IFS= read -r -d '' f; do
    rel=${f#"$src_dbs"/}
    rm -f "$dest/$rel-wal" "$dest/$rel-shm" "$dest/$rel-journal"
  done < <(find "$src_dbs" -type f -print0)
  "${rs[@]}" "$src_dbs/" "$dest/"
fi
chown hermes:hermes "$dest" 2>/dev/null || true; chmod 750 "$dest" 2>/dev/null || true
chmod 750 "$dest/shared" 2>/dev/null || true
echo "   overwritten originals kept in $pre"

if [ $nostop = 0 ]; then
  echo "== starting gateway + governor timer"
  hctl systemctl --user start hermes-quota-governor.timer hermes-gateway.service 2>&1 || echo "   (start manually after deploy.sh)"
fi
echo "Done. Secrets (.env, auth.json, bot tokens) are NOT in backups: re-enter them (docs/runbook.md)."
