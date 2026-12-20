#!/bin/bash
# Run a local shell script on the server as the unprivileged `hermes` user,
# with the env its user services need (systemd --user, rootless Docker, hermes CLI).
# The script is streamed over stdin, so no temp files are written on the server.
# Usage: scripts/run-as-hermes.sh path/to/script.sh   (or: ... - <<'X' ... X)
set -euo pipefail
src="${1:--}"
if [ "$src" = "-" ]; then input=/dev/stdin; else input="$src"; fi
ssh hermes 'sudo -iu hermes env XDG_RUNTIME_DIR=/run/user/1001 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1001/bus DOCKER_HOST=unix:///run/user/1001/docker.sock PATH=/home/hermes/.local/bin:/usr/local/bin:/usr/bin:/bin bash -s' < "$input"
