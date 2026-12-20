#!/bin/bash
# Bootstrap a FRESH Ubuntu 24.04 (arm64) server into the Hermes host described in CLAUDE.md.
# Idempotent: every step checks before changing, so it is safe to re-run. It STOPS (exit 10) and prints
# instructions at the steps only the operator can do (Tailscale login). It never handles secrets and does not
# start the gateway (no bot tokens yet).
#
# Run as root on the new server, from a copy of this repo's server/ directory:
#   rsync -a server/ root@NEW_IP:/root/hermes-server/
#   ssh root@NEW_IP 'ADMIN_PUBKEY="ssh-ed25519 AAAA... operator" bash /root/hermes-server/bootstrap.sh'
#   ... when it stops for Tailscale:  ssh root@NEW_IP 'tailscale up --hostname=hermes'   (open the URL), then re-run.
# Env:
#   ADMIN_PUBKEY / ADMIN_PUBKEY_FILE   public key for the `admin` login (required on first run)
#   HERMES_VERSION                     git tag to install (default v0.23.6, the version CLAUDE.md records)
#
# Phases: A base+users+tailscale (stops until `tailscale up`) -> B lockdown (UFW, sshd, sysctl, unattended)
#         -> C Docker + rootless Docker for hermes -> D Hermes install + chromium + AppArmor + gateway unit
#         -> E host tools + backup system. Then it prints the remaining manual steps (docs/runbook.md).
# Derived from CLAUDE.md and from the live server (sshd -T, ufw status verbose, unit files, apt config),
# copied into server/etc and server/hermes-user. Never run on the live server.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
here=$(dirname "$(readlink -f "$0")")
HERMES_VERSION=${HERMES_VERSION:-v0.23.6}
HUID=1001
export DEBIAN_FRONTEND=noninteractive

say() { printf '\n=== %s\n' "$*"; }
stop_for_operator() { printf '\n>>> ACTION NEEDED (the operator)\n%s\n\nThen re-run this script.\n' "$1"; exit 10; }
as_hermes() {
  runuser -u hermes -- env HOME=/home/hermes XDG_RUNTIME_DIR=/run/user/$HUID \
    DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$HUID/bus DOCKER_HOST=unix:///run/user/$HUID/docker.sock \
    PATH=/home/hermes/.local/bin:/usr/local/bin:/usr/bin:/bin "$@"
}
# install_file SRC DEST MODE OWNER:GROUP -> returns 0 and prints "updated" only if content changed
install_file() {
  if ! cmp -s "$1" "$2" 2>/dev/null; then
    install -D -m "$3" -o "${4%%:*}" -g "${4##*:}" "$1" "$2"; echo "  updated $2"; return 0
  fi
  return 1
}

[ -r /etc/os-release ] && . /etc/os-release
[ "${VERSION_ID:-}" = "24.04" ] || { echo "expected Ubuntu 24.04, got ${PRETTY_NAME:-unknown}" >&2; exit 1; }
[ "$(dpkg --print-architecture)" = arm64 ] || echo "WARNING: not arm64; blogwatcher/sandbox image steps assume aarch64"

# ---------------------------------------------------------------- Phase A
say "A1. base packages"
apt-get update -qq
apt-get install -y -qq ca-certificates curl gnupg git rsync python3 python3-yaml ufw unattended-upgrades \
  needrestart uidmap dbus-user-session slirp4netns ffmpeg openssl apparmor

say "A2. users (admin uid 1000 with passwordless sudo and NOT in docker; hermes uid $HUID, no sudo)"
id admin >/dev/null 2>&1 || useradd -m -u 1000 -s /bin/bash admin
id hermes >/dev/null 2>&1 || useradd -m -u $HUID -s /bin/bash hermes
[ "$(id -u hermes)" = "$HUID" ] || { echo "hermes uid is $(id -u hermes), expected $HUID" >&2; exit 1; }
usermod -aG sudo admin
printf 'admin ALL=(ALL) NOPASSWD:ALL\n' > /etc/sudoers.d/90-admin.tmp
visudo -cf /etc/sudoers.d/90-admin.tmp >/dev/null && install -m440 -o root -g root /etc/sudoers.d/90-admin.tmp /etc/sudoers.d/90-admin
rm -f /etc/sudoers.d/90-admin.tmp
chmod 750 /home/hermes
install -d -m700 -o hermes -g hermes /home/hermes/.hermes
grep -q '^hermes:' /etc/subuid || usermod --add-subuids 165536-231071 hermes
grep -q '^hermes:' /etc/subgid || usermod --add-subgids 165536-231071 hermes

say "A3. admin SSH key"
install -d -m700 -o admin -g admin /home/admin/.ssh
if [ -n "${ADMIN_PUBKEY_FILE:-}" ]; then ADMIN_PUBKEY=$(cat "$ADMIN_PUBKEY_FILE"); fi
if [ -n "${ADMIN_PUBKEY:-}" ]; then
  printf '%s\n' "$ADMIN_PUBKEY" > /home/admin/.ssh/authorized_keys
  chown admin:admin /home/admin/.ssh/authorized_keys; chmod 600 /home/admin/.ssh/authorized_keys
fi
[ -s /home/admin/.ssh/authorized_keys ] || { echo "no admin key: set ADMIN_PUBKEY or ADMIN_PUBKEY_FILE (refusing to continue: sshd lockdown would lock you out)" >&2; exit 1; }

say "A4. Tailscale"
if ! command -v tailscale >/dev/null; then
  install -d -m755 /usr/share/keyrings
  curl -fsSL https://pkgs.tailscale.com/stable/ubuntu/noble.noarmor.gpg -o /usr/share/keyrings/tailscale-archive-keyring.gpg
  curl -fsSL https://pkgs.tailscale.com/stable/ubuntu/noble.tailscale-keyring.list -o /etc/apt/sources.list.d/tailscale.list
  apt-get update -qq && apt-get install -y -qq tailscale
fi
systemctl enable --now tailscaled
TS_IP=$(tailscale ip -4 2>/dev/null | head -1 || true)
if [ -z "$TS_IP" ]; then
  stop_for_operator "Tailscale is installed but not logged in. Run:
    tailscale up --hostname=hermes
and open the printed URL in a browser signed in as the operator's tailnet account.
Afterwards, in the Tailscale admin console (https://login.tailscale.com/admin/machines) choose
'Disable key expiry' for 'hermes' (otherwise the server drops off the tailnet after ~180 days)."
fi
echo "  tailnet IP: $TS_IP"

# ---------------------------------------------------------------- Phase B
say "B1. UFW: default deny in, SSH only on tailscale0, Tailscale direct UDP"
ufw default deny incoming >/dev/null
ufw default allow outgoing >/dev/null
ufw default deny routed >/dev/null
ufw allow in on tailscale0 to any port 22 proto tcp comment 'ssh via tailnet' >/dev/null
ufw allow 41641/udp comment 'tailscale direct' >/dev/null
ufw logging low >/dev/null
sed -i 's/^IPV6=.*/IPV6=yes/' /etc/default/ufw
ufw --force enable >/dev/null
ufw status verbose | sed 's/^/  /'

say "B2. sshd hardening (AllowUsers admin, keys only, no root) - validated before reload"
if [ ! -f /etc/ssh/sshd_config.d/01-hardening.conf ] || ! cmp -s "$here/etc/sshd-01-hardening.conf" /etc/ssh/sshd_config.d/01-hardening.conf; then
  [ -f /etc/ssh/sshd_config.d/01-hardening.conf ] && cp -p /etc/ssh/sshd_config.d/01-hardening.conf /root/sshd-01-hardening.conf.bak
  install -m644 -o root -g root "$here/etc/sshd-01-hardening.conf" /etc/ssh/sshd_config.d/01-hardening.conf
  if sshd -t; then systemctl reload ssh; echo "  sshd reloaded"; else
    echo "sshd -t FAILED; restoring previous config" >&2
    if [ -f /root/sshd-01-hardening.conf.bak ]; then cp -p /root/sshd-01-hardening.conf.bak /etc/ssh/sshd_config.d/01-hardening.conf; else rm -f /etc/ssh/sshd_config.d/01-hardening.conf; fi
    exit 1
  fi
fi
install_file "$here/etc/cloud-99-hardening.cfg" /etc/cloud/cloud.cfg.d/99-hardening.cfg 644 root:root || true
sshd -T | grep -Ei '^(permitrootlogin|passwordauthentication|allowusers|authenticationmethods) ' | sed 's/^/  /'

say "B3. kernel hardening (sysctl) and unattended upgrades (auto reboot 04:00 UTC)"
install_file "$here/etc/sysctl-99-hardening.conf" /etc/sysctl.d/99-hardening.conf 644 root:root && sysctl --system >/dev/null || true
install_file "$here/etc/apt-20auto-upgrades" /etc/apt/apt.conf.d/20auto-upgrades 644 root:root || true
install_file "$here/etc/apt-52unattended-upgrades-local" /etc/apt/apt.conf.d/52unattended-upgrades-local 644 root:root || true
install_file "$here/etc/apt-53unattended-docker" /etc/apt/apt.conf.d/53unattended-docker 644 root:root || true
timedatectl set-timezone Etc/UTC

say "B4. verify the NEW access path before anything else changes"
echo "  From the operator's Mac, in a NEW terminal (keep this session open until it works):"
echo "    ssh -i ~/.ssh/id_ed25519 admin@$TS_IP    (then: sudo -n true && echo ok)"
echo "  After this, update ~/.ssh/config 'Host hermes' HostName to $TS_IP if it changed."

# ---------------------------------------------------------------- Phase C
say "C1. Docker CE from Docker's apt repo (fingerprint-checked) + rootless extras"
if ! command -v dockerd-rootless.sh >/dev/null; then
  install -d -m755 /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  fpr=$(gpg --show-keys --with-colons /etc/apt/keyrings/docker.asc | awk -F: '$1=="fpr"{print $10; exit}')
  [ "$fpr" = "9DC858229FC7DD38854AE2D88D81803C0EBFCD88" ] || { echo "Docker repo key fingerprint mismatch ($fpr)" >&2; rm -f /etc/apt/keyrings/docker.asc; exit 1; }
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu noble stable" > /etc/apt/sources.list.d/docker.list
  apt-get update -qq
  apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin docker-ce-rootless-extras
fi
install_file "$here/etc/docker-daemon-system.json" /etc/docker/daemon.json 644 root:root && systemctl restart docker || true
# Tightening vs. the old host (where rootful Docker ran idle): nothing needs the root daemon, so don't run it.
systemctl disable --now docker.service docker.socket >/dev/null 2>&1 || true

say "C2. rootless Docker for hermes (linger, user manager, socket $HUID)"
loginctl enable-linger hermes
systemctl start "user@$HUID.service"
for i in $(seq 1 30); do [ -S /run/user/$HUID/bus ] && break; sleep 1; done
[ -S /run/user/$HUID/bus ] || { echo "hermes user bus did not come up" >&2; exit 1; }
install -d -m775 -o hermes -g hermes /home/hermes/.config /home/hermes/.config/docker /home/hermes/.config/systemd /home/hermes/.config/systemd/user
install_file "$here/hermes-user/docker-daemon.json" /home/hermes/.config/docker/daemon.json 600 hermes:hermes || true
install_file "$here/hermes-user/docker.service" /home/hermes/.config/systemd/user/docker.service 664 hermes:hermes || true
as_hermes systemctl --user daemon-reload
as_hermes systemctl --user enable --now docker.service
for i in $(seq 1 30); do [ -S /run/user/$HUID/docker.sock ] && break; sleep 1; done
[ -S /run/user/$HUID/docker.sock ] || { echo "rootless docker socket missing" >&2; exit 1; }
for l in 'export XDG_RUNTIME_DIR=/run/user/1001' 'export DOCKER_HOST=unix:///run/user/1001/docker.sock'; do
  grep -qxF "$l" /home/hermes/.bashrc 2>/dev/null || echo "$l" >> /home/hermes/.bashrc
done
chown hermes:hermes /home/hermes/.bashrc
as_hermes docker info --format '  rootless docker ok, server {{.ServerVersion}}' 2>&1 | head -2 || true
getent group docker | grep -qE '(:|,)(hermes|admin)(,|$)' && { echo "ERROR: hermes/admin is in the docker group" >&2; exit 1; } || true

# ---------------------------------------------------------------- Phase D
say "D1. AppArmor profile so Hermes's Chromium keeps its own sandbox"
if install_file "$here/apparmor/hermes-chromium" /etc/apparmor.d/hermes-chromium 644 root:root || ! aa-status 2>/dev/null | grep -q hermes-chromium; then
  apparmor_parser -r /etc/apparmor.d/hermes-chromium && echo "  loaded"
fi

say "D2. Hermes Agent $HERMES_VERSION (official installer, run as hermes)"
if [ ! -x /home/hermes/.hermes/hermes-agent/.hermes/bin/hermes ]; then
  as_hermes bash -c "curl -fsSL https://hermes-agent.nousresearch.com/install.sh -o ~/install-hermes.sh && sha256sum ~/install-hermes.sh && bash ~/install-hermes.sh --branch '$HERMES_VERSION' --skip-browser --skip-computer-use --skip-setup; rm -f ~/install-hermes.sh"
fi
as_hermes hermes --version | head -1
as_hermes hermes pm install chromium || echo "  (chromium install failed; retry: hermes pm install chromium)"

say "D3. gateway systemd user unit + hardening drop-in (NOT started: needs secrets + restored data)"
[ -f /home/hermes/.config/systemd/user/hermes-gateway.service ] || as_hermes hermes gateway install || \
  echo "  (hermes gateway install failed; reference unit saved in server/hermes-user/hermes-gateway.service.reference)"
install -d -m775 -o hermes -g hermes /home/hermes/.config/systemd/user/hermes-gateway.service.d
install_file "$here/hermes-user/gateway-10-hardening.conf" /home/hermes/.config/systemd/user/hermes-gateway.service.d/10-hardening.conf 664 hermes:hermes || true
as_hermes systemctl --user daemon-reload
as_hermes systemctl --user stop hermes-gateway.service 2>/dev/null || true

# ---------------------------------------------------------------- Phase E
say "E1. host tools (blogwatcher-cli) and the backup system"
bash "$here/install-host-tools.sh"
bash "$here/install-backup.sh"
install -d -m750 -o hermes -g hermes /home/hermes/shared

say "Bootstrap finished. Not yet done (see docs/runbook.md, in this order)"
cat <<EOF
  1. Restore data:           ssh hermes 'sudo /usr/local/lib/hermes-backup/restore.sh --repo <copy> --password-file <file>'
                             (copy the repo from the Mac/USB first; the password comes from the operator's password manager)
  2. Re-enter secrets (the operator, in a TTY): ~/.hermes/.env and each profile .env, 'hermes auth add' (ChatGPT OAuth)
  3. scripts/deploy.sh  ->  scripts/apply-cron.sh  ->  scripts/build-sandbox.sh
  4. systemctl --user start hermes-gateway.service (as hermes) and verify (runbook 'Verify')
  Tailscale: key expiry for 'hermes' must be disabled in the admin console; optionally re-attach a the cloud firewall.
EOF
