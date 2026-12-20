#!/bin/bash
# Authorise the Mac's Workday-ingest key for admin@ on the server, restricted to ONE forced command:
# `sudo -n -u hermes /usr/local/bin/job-ingest --import-candidates -`, tailnet source addresses only, no pty/
# forwarding/agent. Run as root via:  scripts/run-server-script.sh install-ingest-key.sh "<ssh-ed25519 pubkey line>"
# Idempotent: a line for the same key (or the same comment) is replaced, never duplicated.
# Revoke: delete the line containing "hermes-workday-ingest" from /home/admin/.ssh/authorized_keys.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
pub=${1:-}
# strictly: one line, "ssh-ed25519 <base64 of an ed25519 blob> [comment]" with no quotes/options/whitespace tricks
re='^ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA[A-Za-z0-9+/]{44}( [A-Za-z0-9._@-]*)?$'
[[ "$pub" =~ $re ]] || { echo "not a valid ssh-ed25519 public key line" >&2; exit 2; }
key=$(printf '%s' "$pub" | awk '{print $2}')
dir=/home/admin/.ssh; file=$dir/authorized_keys
[ -d "$dir" ] || { echo "$dir missing" >&2; exit 1; }
touch "$file"
new="restrict,command=\"sudo -n -u hermes /usr/local/bin/job-ingest --import-candidates -\",from=\"100.64.0.0/10,fd7a:115c:a1e0::/48\" ssh-ed25519 $key hermes-workday-ingest"
tmp=$(mktemp "$dir/.authorized_keys.XXXXXX")
trap 'rm -f "$tmp"' EXIT
# drop any existing line with this key blob or the ingest comment (fixed-string match), then append ours
grep -vF -e "$key" -e " hermes-workday-ingest" "$file" > "$tmp" || true
printf '%s\n' "$new" >> "$tmp"
chown --reference="$file" "$tmp"; chmod --reference="$file" "$tmp"
mv "$tmp" "$file"; trap - EXIT
echo "ingest key installed ($(grep -c . "$file") lines in $file)"
