#!/usr/bin/env bash
# One-time: install a pinned, checksum-verified uv on the server (root-owned /usr/local/bin/uv).
# Run from the Mac: scripts/install-uv.sh   (uses `ssh hermes` as admin + sudo). No `curl | sh`.
set -euo pipefail
UV_VERSION=0.13.5
UV_SHA256=4bb69cf95ed13f23713bb7bc09f241896ea0c75b7c557e615a20604b82f9c403   # uv-aarch64-unknown-linux-gnu.tar.gz

ssh hermes "sudo bash -s" <<EOF
set -euo pipefail
if [ -x /usr/local/bin/uv ] && /usr/local/bin/uv --version | grep -q " ${UV_VERSION}"; then
  echo "uv ${UV_VERSION} already installed"; exit 0
fi
d=\$(mktemp -d); trap 'rm -rf "\$d"' EXIT
curl -fsSL -o "\$d/uv.tgz" "https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/uv-aarch64-unknown-linux-gnu.tar.gz"
echo "${UV_SHA256}  \$d/uv.tgz" | sha256sum -c -
tar -xzf "\$d/uv.tgz" -C "\$d"
install -o root -g root -m 755 "\$d/uv-aarch64-unknown-linux-gnu/uv" /usr/local/bin/uv
install -o root -g root -m 755 "\$d/uv-aarch64-unknown-linux-gnu/uvx" /usr/local/bin/uvx
/usr/local/bin/uv --version
EOF
