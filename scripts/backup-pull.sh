#!/bin/bash
# Copy 2 + 3 of the Hermes backups: pull the (encrypted) restic repo from the server to this Mac, then
# mirror it to the USB stick when it is plugged in. Needs no restic password: the repo is copied as-is.
#
#   scripts/backup-pull.sh [--scheduled] [--no-usb]
#     --scheduled  (used by launchd) skip the pull if the last good pull was under 6 h ago
#
# Env overrides (testing): HERMES_BACKUP_DIR, HERMES_USB_VOLUME (default /Volumes/HERMES-BAK).
# The server end uses `ssh hermes` + `sudo rsync` (admin has passwordless sudo) and takes the server's
# backup lock for the duration, so we never copy a half-written repo. Freshness markers are written
# on the server (/var/lib/hermes-backup/last_pull_{mac,usb}); the weekly server check alerts on stale ones.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
DEST=${HERMES_BACKUP_DIR:-$PWD/backups/restic}
USB=${HERMES_USB_VOLUME:-/Volumes/HERMES-BAK}
STAMP=$(dirname "$DEST")/.last_pull_ok
scheduled=0; usb=1
for a in "$@"; do case $a in --scheduled) scheduled=1 ;; --no-usb) usb=0 ;; *) echo "unknown arg $a" >&2; exit 2 ;; esac; done
log() { printf '%s %s\n' "$(date '+%F %T')" "$*"; }
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=15 -o ServerAliveCountMax=4)
mark() { "${SSH[@]}" hermes "sudo touch /var/lib/hermes-backup/last_pull_$1" 2>/dev/null; }
rc=0

if [ $scheduled = 1 ] && [ -f "$STAMP" ] && [ $(( $(date +%s) - $(stat -f %m "$STAMP") )) -lt 21600 ]; then
  log "pull skipped: last good pull under 6h ago"
else
  mkdir -p "$DEST"; chmod 700 "$(dirname "$DEST")" "$DEST"
  if ! "${SSH[@]}" hermes true 2>/dev/null; then
    log "server unreachable (Tailscale off?); skipping pull"; rc=1
  else
    log "pulling /var/backups/hermes-restic -> $DEST"
    # Hold the server's backup lock (flock) while rsync reads the repo; --delay-updates keeps the
    # local copy consistent if the transfer dies half way.
    if rsync -rltz --delete --delay-updates -e "ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=15 -o ServerAliveCountMax=4" \
         --rsync-path="sudo flock -w 900 /var/lib/hermes-backup/lock rsync" \
         hermes:/var/backups/hermes-restic/ "$DEST/"; then
      if [ -f "$DEST/config" ] && [ -n "$(ls -A "$DEST/snapshots" 2>/dev/null)" ]; then
        touch "$STAMP"; mark mac && log "pull ok ($(du -sh "$DEST" | cut -f1), $(ls "$DEST/snapshots" | wc -l | tr -d ' ') snapshots)" \
          || log "pull ok, but could not write the freshness marker on the server"
      else
        log "pull finished but the repo copy looks empty/invalid"; rc=1
      fi
    else
      log "rsync failed"; rc=1
    fi
  fi
fi

if [ $usb = 1 ]; then
  if [ -d "$USB" ] && [ -f "$DEST/config" ]; then
    log "mirroring to $USB"
    # exFAT/APFS-safe: no owner/perm preservation, tolerant mtime resolution.
    if rsync -rt --delete --modify-window=2 "$DEST/" "$USB/hermes-restic/"; then
      mark usb && log "usb mirror ok" || log "usb mirror ok, but could not write the marker (server unreachable)"
    else
      log "usb mirror FAILED"; rc=1
    fi
  else
    log "USB not mounted at $USB (or nothing to mirror); skipping"
  fi
fi
exit $rc
