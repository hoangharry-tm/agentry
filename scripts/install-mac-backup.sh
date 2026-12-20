#!/bin/bash
# Install (or remove with --uninstall) the launchd agent that runs scripts/backup-pull.sh:
# daily 21:00, at login/load, and whenever a volume mounts (USB HERMES-BAK). Run once by the operator.
set -euo pipefail
cd "$(dirname "$0")/.."
repo=$PWD
label=com.operator.hermes-backup-pull
plist=$HOME/Library/LaunchAgents/$label.plist
uid=$(id -u)
if [ "${1:-}" = "--uninstall" ]; then
  launchctl bootout "gui/$uid/$label" 2>/dev/null || true
  rm -f "$plist"; echo "removed $label"; exit 0
fi
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs" "$repo/backups"
chmod 700 "$repo/backups"
sed -e "s|__REPO__|$repo|g" -e "s|__HOME__|$HOME|g" scripts/launchd/$label.plist > "$plist"
plutil -lint "$plist"
launchctl bootout "gui/$uid/$label" 2>/dev/null || true
launchctl bootstrap "gui/$uid" "$plist"
echo "installed $label (log: ~/Library/Logs/hermes-backup-pull.log). It runs now, daily 21:00 and on volume mount."
echo "USB: format a drive named HERMES-BAK (APFS or exFAT) and plug it in about weekly."
