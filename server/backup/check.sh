#!/bin/bash
# Weekly: restic check (10% of pack data) + nightly freshness. Mac/USB copies are optional (logged only).
# Silent unless something is wrong.
set -uo pipefail
# shellcheck source=common.sh
. "$(dirname "$(readlink -f "$0")")/common.sh"
umask 077
exec 9>"$STATE/lock"; flock -w 3600 9
problems=()
now=$(date +%s)
age_days() { echo $(( (now - $1) / 86400 )); }

out=$(restic check --read-data-subset=10% 2>&1) || problems+=("restic check failed: $(printf '%s' "$out" | tail -n 3 | tr '\n' ' ' | cut -c1-300)")

last_ok=$(python3 -c 'import json;print(json.load(open("'"$STATE"'/status.json")).get("last_ok",0))' 2>/dev/null || echo 0)
[ $(( now - last_ok )) -le 129600 ] || problems+=("last successful nightly backup was over 36h ago")

# The Mac and USB copies are OPTIONAL and pulled when the operator chooses (scripts/backup-pull.sh by hand, or the
# launchd agent from scripts/install-mac-backup.sh), so by default their age is logged, never a failure.
# Set REQUIRE_OFFSITE_COPIES=1 in /etc/hermes-backup.conf to enforce the limits (Mac 3 d, USB 14 d) again.
REQUIRE_OFFSITE_COPIES=0
[ -r /etc/hermes-backup.conf ] && . /etc/hermes-backup.conf
copies=()
for spec in "last_pull_mac:3:Mac" "last_pull_usb:14:USB"; do
  IFS=: read -r f max label <<<"$spec"
  if [ -f "$STATE/$f" ]; then
    m=$(stat -c %Y "$STATE/$f")
    copies+=("$label $(age_days "$m")d old")
    [ "$REQUIRE_OFFSITE_COPIES" != 1 ] || [ "$(age_days "$m")" -le "$max" ] \
      || problems+=("$label copy is $(age_days "$m") days old (limit $max)")
  else
    copies+=("$label never pulled")
    [ "$REQUIRE_OFFSITE_COPIES" != 1 ] || problems+=("$label copy has never been pulled")
  fi
done

if [ ${#problems[@]} -gt 0 ]; then
  msg="[backup] weekly check: $(printf '%s; ' "${problems[@]}")"
  log "$msg"; write_status last_check_ok=0 last_check="$now"
  notify "${msg%; }"
  exit 1
fi
write_status last_check_ok=1 last_check="$now"
log "weekly check ok (optional copies: $(IFS=,; echo "${copies[*]}"))"
