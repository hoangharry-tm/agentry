#!/bin/bash
# Build the custom sandbox image on the server with the hermes user's rootless Docker.
# Ships docker/sandbox/Dockerfile + tools/careerdb as a tar stream (no temp files in world-readable dirs).
#
# Hermes keeps ONE long-lived sandbox container per profile for the gateway's lifetime, so a rebuilt image is NOT
# picked up by running containers (2026-11-25: 5 of 6 sandboxes still ran the old careerdb after a rebuild).
# After building, this script lists stale sandboxes. With --recycle it removes them and restarts the gateway, but
# only if no Kanban task is running (home/workspace are host bind mounts, so nothing persistent is lost; only
# in-container installs are). With --recycle the gateway is ALWAYS left running (restarted if containers were
# removed, started if it was stopped and nothing needed recycling). Without --recycle it only warns and never
# touches the gateway.
#
# Digest check (always runs after a successful build): each live sandbox container's image Id
# (docker inspect '{{.Image}}') is compared with the new hermes-sandbox-company:latest Id. Any mismatch prints a
# loud "SANDBOX DRIFT:" line. Remediation is `scripts/build-sandbox.sh --recycle`. Containers are NEVER killed
# while a Kanban card is running|claimed (checked first; recycle refuses with exit 1).
#
# Usage: scripts/build-sandbox.sh [--recycle]
#   (no flag)   build, then report drift; read-only on running containers
#   --recycle   build, then remove drifted sandboxes + restart the gateway (only if no card is running|claimed)
set -euo pipefail
cd "$(dirname "$0")/.."
recycle=0
case "${1:-}" in
  "") ;;
  --recycle) recycle=1 ;;
  -h|--help) sed -n '2,/^set -e/p' "$0" | sed '$d'; exit 0 ;;
  *) echo "unknown arg: $1 (usage: $0 [--recycle])" >&2; exit 2 ;;
esac
COPYFILE_DISABLE=1 tar --no-xattrs --exclude tests --exclude __pycache__ --exclude .pytest_cache -czf - -C docker/sandbox Dockerfile -C ../../tools careerdb \
  | ssh hermes 'sudo -iu hermes env XDG_RUNTIME_DIR=/run/user/1001 DOCKER_HOST=unix:///run/user/1001/docker.sock \
      docker build -t hermes-sandbox-company:latest -'

{ echo "RECYCLE=$recycle"; cat <<'X'
set -euo pipefail
want=$(docker image inspect --format '{{.Id}}' hermes-sandbox-company:latest)
busy=0
if hermes -p career-exec kanban list 2>/dev/null | grep -qiE 'running|claimed'; then busy=1; fi
drift=""
for c in $(docker ps --filter label=hermes-agent=1 --format '{{.ID}}'); do
  have=$(docker inspect --format '{{.Image}}' "$c")
  if [ "$have" != "$want" ]; then
    drift="$drift$(docker inspect --format '{{.Name}} ({{index .Config.Labels "hermes-profile"}})' "$c" | sed 's/^\///')"$'\n'
  fi
done
# Recycle path only: always leave the gateway running (operators stop it first in the hard-pause deploy pattern, and
# sandboxes spawn on demand, so there may be nothing to remove). restart when containers were removed (new image must
# be picked up); plain start otherwise (no-op if already active). Runs exactly once per recycle invocation.
ensure_gateway() {
  if [ "$1" = restart ]; then systemctl --user restart hermes-gateway.service
  else systemctl --user start hermes-gateway.service; fi
  sleep 15
  echo "== gateway $(systemctl --user is-active hermes-gateway.service || true)"
}
if [ -z "$drift" ]; then
  echo "== sandboxes: all live containers on the new image ($want)"
  if [ "${RECYCLE:-0}" = 1 ]; then ensure_gateway start; fi
  exit 0
fi
[ "$busy" = 1 ] && echo "!! Kanban card(s) running|claimed: containers will NOT be touched"
echo "SANDBOX DRIFT: live sandbox(es) still on an OLD image (new: $want):"
printf '%s' "$drift" | sed 's/^/  SANDBOX DRIFT: /'
if [ "${RECYCLE:-0}" != 1 ]; then
  echo "!! agents keep the OLD image until recycled: re-run scripts/build-sandbox.sh --recycle (removes them + restarts the gateway)"; exit 0
fi
if [ "$busy" = 1 ]; then
  echo "!! not recycling; retry later with --recycle"
  ensure_gateway start
  exit 1
fi
printf '%s' "$drift" | awk '{print $1}' | xargs -r docker rm -f >/dev/null
ensure_gateway restart
echo "== recycled"
X
} | scripts/run-as-hermes.sh -
