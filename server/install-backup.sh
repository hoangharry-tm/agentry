#!/bin/bash
# Install the backup system on the server (idempotent). Run as root from the shipped server/ tree:
#   scripts/run-server-script.sh install-backup.sh
# Installs restic (apt), the scripts into /usr/local/lib/hermes-backup, the systemd units + timers, the
# root-only repo /var/backups/hermes-restic, and generates the repo password if missing (never printed).
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
here=$(dirname "$(readlink -f "$0")")
LIB=/usr/local/lib/hermes-backup
STATE=/var/lib/hermes-backup
REPO=/var/backups/hermes-restic
CONF=/root/.config/hermes-backup
HEALTH=/var/lib/hermes-health   # sanitized freshness file for the hermes-side ops-health collector

export DEBIAN_FRONTEND=noninteractive
if ! command -v restic >/dev/null || ! command -v rsync >/dev/null || ! command -v python3 >/dev/null; then
  apt-get update -qq && apt-get install -y -qq restic rsync python3
fi
echo "restic: $(restic version | head -1)  ($(dpkg --print-architecture))"

install -d -m755 -o root -g root "$LIB"
install -d -m700 -o root -g root "$STATE" "$STATE/cache" "$REPO" "$CONF" /root/.config
chmod 700 "$STATE" "$STATE/cache" "$REPO" "$CONF"
# Must exist before the units start (ReadWritePaths= fails on a missing path). World-readable on purpose:
# it only ever holds backup-status.json (timestamps + ok/fail), written by common.sh write_status.
install -d -m755 -o root -g root "$HEALTH"
chmod 755 "$HEALTH"
for f in hermes-backup.sh restore.sh restore-test.sh check.sh db-snapshot.py; do
  install -m755 -o root -g root "$here/backup/$f" "$LIB/$f"
done
for f in common.sh includes.txt excludes.txt; do
  install -m644 -o root -g root "$here/backup/$f" "$LIB/$f"
done

if [ ! -s "$CONF/restic-password" ]; then
  (umask 077; openssl rand -base64 32 > "$CONF/restic-password")
  echo "generated restic password (not shown) -> $CONF/restic-password"
fi
chown root:root "$CONF/restic-password"; chmod 600 "$CONF/restic-password"

export RESTIC_REPOSITORY=$REPO RESTIC_PASSWORD_FILE=$CONF/restic-password RESTIC_CACHE_DIR=$STATE/cache
if [ ! -f "$REPO/config" ]; then restic init; else echo "repo already initialised"; fi

# Seed the sanitized file from existing state so the dashboard is not blind until the next job.
[ ! -f "$STATE/status.json" ] || { . "$LIB/common.sh"; write_status >/dev/null 2>&1 || true; }

reload=0
for u in hermes-backup hermes-backup-check hermes-restore-test; do
  for k in service timer; do
    if ! cmp -s "$here/systemd/$u.$k" "/etc/systemd/system/$u.$k"; then
      install -m644 -o root -g root "$here/systemd/$u.$k" "/etc/systemd/system/$u.$k"; reload=1
    fi
  done
done
[ $reload = 0 ] || systemctl daemon-reload
systemctl enable --now hermes-backup.timer hermes-backup-check.timer hermes-restore-test.timer
echo "installed. Password: view once with  ssh -t hermes 'sudo cat $CONF/restic-password'  and store it in your password manager."
