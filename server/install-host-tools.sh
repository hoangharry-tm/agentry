#!/bin/bash
# Host-side tools that cron monitor scripts need (they run on the host, not in the sandbox).
# Run from the repo: ssh hermes 'sudo bash -s' < server/install-host-tools.sh
set -euo pipefail
BLOGWATCHER_VERSION=v0.2.1
BLOGWATCHER_SHA256=d2f734157bbc292e77668cfbb3ad25bc4e3a6246b24949deb5d5aa8aeb7b6780
t=$(mktemp -d); trap 'rm -rf "$t"' EXIT
curl -fsSL -o "$t/bw.tgz" "https://github.com/JulienTant/blogwatcher-cli/releases/download/${BLOGWATCHER_VERSION}/blogwatcher-cli_linux_arm64.tar.gz"
echo "${BLOGWATCHER_SHA256}  $t/bw.tgz" | sha256sum -c -
tar -xzf "$t/bw.tgz" -C "$t" blogwatcher-cli
install -m755 -o root -g root "$t/blogwatcher-cli" /usr/local/bin/blogwatcher-cli
install -d -m775 -o hermes -g hermes /home/hermes/shared/career/blogwatcher
echo "blogwatcher-cli $(/usr/local/bin/blogwatcher-cli --version 2>/dev/null || echo installed)"

# ---------------------------------------------------------------------------------------------
# careerdb + job-ingest on the HOST (cron no-agent scripts run on the host as user hermes, not in the
# sandbox). Root-owned, read-only copies under /usr/local/lib; wrappers in /usr/local/bin. Same DB path as the
# sandbox image (careerdb default /home/hermes/shared/career/db). The sandbox keeps its own copy of careerdb.
# Stage the code first (from the repo root), then run this script:
#   COPYFILE_DISABLE=1 tar --no-xattrs -czf - --exclude tests --exclude __pycache__ --exclude .pytest_cache \
#     -C tools careerdb job-ingest mailbox-ingest | ssh hermes "sudo sh -c 'umask 077; cat > /root/job-tools.tgz'"
#   ssh hermes 'sudo bash -s' < server/install-host-tools.sh
# ---------------------------------------------------------------------------------------------
if [ -s /root/job-tools.tgz ]; then
  command -v python3 >/dev/null || { echo "python3 missing" >&2; exit 1; }
  stage=$(mktemp -d /root/.job-tools.XXXXXX)
  tar -xzf /root/job-tools.tgz -C "$stage" --no-same-owner
  for tool in careerdb job-ingest mailbox-ingest; do
    [ -d "$stage/$tool" ] || { echo "job-tools.tgz lacks $tool/" >&2; rm -rf "$stage"; exit 1; }
    rm -rf "/usr/local/lib/$tool.new"
    install -d -m755 -o root -g root "/usr/local/lib/$tool.new"
    (cd "$stage/$tool" && find . -type d -exec install -d -m755 -o root -g root "/usr/local/lib/$tool.new/{}" \;)
    (cd "$stage/$tool" && find . -type f ! -name '*.pyc' -exec install -m644 -o root -g root {} "/usr/local/lib/$tool.new/{}" \;)
    rm -rf "/usr/local/lib/$tool.old"
    [ -d "/usr/local/lib/$tool" ] && mv "/usr/local/lib/$tool" "/usr/local/lib/$tool.old"
    mv "/usr/local/lib/$tool.new" "/usr/local/lib/$tool"
    rm -rf "/usr/local/lib/$tool.old"
  done
  install -m755 -o root -g root /dev/stdin /usr/local/bin/careerdb <<'W'
#!/bin/sh
exec /usr/bin/python3 -I /usr/local/lib/careerdb/careerdb.py "$@"
W
  install -m755 -o root -g root /dev/stdin /usr/local/bin/job-ingest <<'W'
#!/bin/sh
exec /usr/bin/python3 -I /usr/local/lib/job-ingest/job_ingest.py "$@"
W
  install -d -m775 -o hermes -g hermes /home/hermes/shared/career/ingest
  # mailbox-ingest: verification codes for the sandboxed scout (dir 700, file 600 written by the poller)
  install -d -m700 -o hermes -g hermes /home/hermes/shared/career/inbox
  rm -rf "$stage" /root/job-tools.tgz
  sudo -u hermes /usr/local/bin/careerdb --help </dev/null >/dev/null && echo "careerdb installed (host)"
  sudo -u hermes /usr/local/bin/job-ingest --dry-run --source simplify --state-dir /home/hermes/shared/career/ingest </dev/null 2>&1 | tail -1
else
  echo "note: /root/job-tools.tgz not staged; skipped careerdb/job-ingest install (see comment above)"
fi
