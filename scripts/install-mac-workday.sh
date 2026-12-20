#!/bin/bash
# Install (or remove with --uninstall) the launchd agent that runs scripts/workday-pull-mac.sh at 06:40 and
# 18:40 local time, and create the dedicated ingest ssh key if it does not exist. Run once by the operator.
# Does NOT authorise the key on the server: it prints the one command that does.
set -euo pipefail
cd "$(dirname "$0")/.."
repo=$PWD
label=com.hermes.workday-pull
plist=$HOME/Library/LaunchAgents/$label.plist
key=$HOME/.ssh/id_ed25519_hermes_ingest
uid=$(id -u)
if [ "${1:-}" = "--uninstall" ]; then
  launchctl bootout "gui/$uid/$label" 2>/dev/null || true
  rm -f "$plist"; echo "removed $label (the key $key was left in place; revoke it on the server, see docs/runbook.md)"; exit 0
fi
mkdir -p "$HOME/.ssh" "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
chmod 700 "$HOME/.ssh"
if [ ! -f "$key" ]; then
  ssh-keygen -q -t ed25519 -N "" -C "hermes-workday-ingest" -f "$key"
  echo "generated $key"
fi
cat > "$plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$label</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>$repo/scripts/workday-pull-mac.sh</string>
  </array>
  <!-- 06:40 and 18:40 local; launchd runs a missed slot when the Mac wakes. No RunAtLoad: loading does not fire a run. -->
  <key>StartCalendarInterval</key>
  <array>
    <dict><key>Hour</key><integer>6</integer><key>Minute</key><integer>40</integer></dict>
    <dict><key>Hour</key><integer>18</integer><key>Minute</key><integer>40</integer></dict>
  </array>
  <key>ThrottleInterval</key><integer>300</integer>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin</string></dict>
  <key>StandardOutPath</key><string>/dev/null</string>
  <key>StandardErrorPath</key><string>$HOME/Library/Logs/hermes-workday-pull.launchd.log</string>
  <key>Nice</key><integer>10</integer>
  <key>LowPriorityIO</key><true/>
</dict>
</plist>
PLIST
plutil -lint "$plist"
launchctl bootout "gui/$uid/$label" 2>/dev/null || true
launchctl bootstrap "gui/$uid" "$plist"
echo "installed $label: runs 06:40 and 18:40 (log: ~/Library/Logs/hermes-workday-pull.log)."
echo
echo "Public key (authorise it on the server before the first run):"
cat "$key.pub"
echo
echo "Next, from this repo:"
echo "  scripts/run-server-script.sh install-ingest-key.sh \"\$(cat $key.pub)\""
echo "Then test once:  scripts/workday-pull-mac.sh --company TD ; tail $HOME/Library/Logs/hermes-workday-pull.log"
