#!/bin/bash
# Ship the repo's server/ tree to the server (root-only temp dir, removed afterwards) and run one of its
# scripts there as root.   Usage: scripts/run-server-script.sh install-backup.sh [args...]
# Needs no TTY, so scripts that need the operator (secrets, Tailscale auth) must print instructions and stop.
set -euo pipefail
cd "$(dirname "$0")/.."
[ $# -ge 1 ] || { echo "usage: $0 <script under server/> [args]" >&2; exit 2; }
script=$1; shift
[ -f "server/$script" ] || { echo "no server/$script" >&2; exit 2; }
args=$(printf '%q ' "$@")
COPYFILE_DISABLE=1 tar --no-xattrs -czf - --exclude __pycache__ --exclude dashboard server |
  ssh hermes "sudo bash -c 'set -euo pipefail; d=\$(mktemp -d /root/.ship.XXXXXX); trap \"rm -rf \$d\" EXIT; tar -xzf - -C \$d; bash \$d/server/$script $args'"
