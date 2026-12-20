# DR drill: full rebuild on a throwaway the cloud provider node

Purpose: prove `server/bootstrap.sh` + `server/backup/restore.sh` rebuild the Hermes host from the restic copy, before a
real disaster. It has never been run end to end. This file is the drill script and the list of known gaps found by a
static audit (2026-12-16). Companion to `docs/runbook.md` ("Restore path 3"); where they differ, fix whichever is wrong
and record it under "Results".

Legend: **[OPERATOR]** needs his accounts, console, TTY or password manager. **[AUTO]** a command the coordinator can run once
the node is reachable. **[CHECK]** a checkpoint; stop and investigate if it fails.

## 0. Known gaps to fix or work around BEFORE the drill (static audit)

Severity-ranked. Items 1-5 will break or half-break a real rebuild if not handled.

1. **restore.sh starts the gateway before secrets exist** (`server/backup/restore.sh:63-66`; also stops it at 42-45). With the
   default flags it starts `hermes-gateway.service` right after the rsync, with a restored `config.yaml` but no `.env`/`auth.json`.
   The bootstrap deliberately leaves it stopped (`bootstrap.sh:176-182`). **Drill: always pass `--no-stop`** (skips both stop and
   start). Fix later: make the post-restore start opt-in (`--start`).
2. **Chromium runtime libraries are not installed by bootstrap.** The live box has them as manually installed packages
   (libnss3, libnspr4, libgbm1, libatk1.0-0t64, libatk-bridge2.0-0t64, libcairo2, libcups2t64, libdrm2, libpango-1.0-0,
   libxcomposite1, libxdamage1, libxfixes3, libxrandr2, libxshmfence1, libxkbcommon0, libasound2t64, libatomic1,
   fonts-liberation, fonts-noto-color-emoji). `bootstrap.sh:49-50` installs none of them, and `hermes pm install chromium`
   (line 174) runs as `hermes` with no sudo, and its failure is swallowed (`|| echo`). Result: browser tools fail at first
   use, silently. Fix: add them to A1. Also `libatomic1` is needed by Hermes's Node (installer would want `sudo -n`).
3. **Host `careerdb` / `job-ingest` are silently NOT installed on a fresh box.** `install-host-tools.sh:24` only installs them
   if `/root/job-tools.tgz` exists; bootstrap rsyncs only `server/`, and the tarball is built from `tools/` (header comment
   lines 19-22). Fresh box: prints the "note: not staged" line and continues; the final "remaining steps" list (bootstrap.sh:190-197)
   does not mention it. Cron no-agent scripts and the dashboard's careerdb path break. **Drill: stage the tarball
   (command in step 6a) before or after bootstrap, then re-run `install-host-tools.sh`.**
4. **Phase B locks root SSH before C-E have run.** A failure in C, D or E (network blip, apt lock, Docker repo outage) leaves a box
   where `ssh root@NEW_IP` no longer works (`PermitRootLogin no`, UFW 22 only on tailscale0). Re-run via
   `ssh admin@<tailnet-ip> 'sudo env HERMES_VERSION=... bash /root/hermes-server/bootstrap.sh'` (the script and
   `ADMIN_PUBKEY` check at line 72 work as-is because `admin` already has a key). The runbook does not say this; it is
   the normal retry path, not an emergency one. Last resort: the cloud provider web console.
5. **Secrets/profile state is split across two sources of truth.** The security keys (approvals.mode manual, deny list,
   telemetry off, redact_secrets, terminal.backend docker) live only in the restored `config.yaml`, not in
   `profiles/_shared/*.sets` (runbook line 92). A bootstrap + deploy without a good restore yields an agent with default
   approvals. **Verify `approvals.mode`, the deny list and `terminal.backend` explicitly after restore (step 9).**
6. **Hermes installer is unpinned and its digest is only printed.** `bootstrap.sh:171` downloads `install.sh` from the
   website and runs it; `sha256sum` output is shown but never compared. `--branch v0.23.6` does pin the code (verified:
   with `--branch` != main the installer skips the "latest stable" lookup and clones that tag; tag exists, live box is
   at v0.23.6, commit `a6d60eda2aa6d0bf59189a79647ca8e35600a141`). But the installer script itself can change flags or
   behaviour on any day (it already has `--channel`). Fix: record the expected install.sh sha256 and fail on mismatch, and assert
   `hermes --version` equals `$HERMES_VERSION` after install (line 173 only prints it). Also bump `HERMES_VERSION` in
   `bootstrap.sh:23`, CLAUDE.md and this doc together whenever the live box upgrades.
7. **Tailscale name/IP collision and hostname.** The script and runbook say `tailscale up --hostname=hermes`
   (`bootstrap.sh:85`). If the live node still exists, the drill node becomes `hermes-1`. For a drill use
   `--hostname=hermes-drill` (the script only checks that *an* IPv4 exists, line 82-83, so any name works). Key expiry must be
   disabled in the admin console for real rebuilds; for the drill leave expiry on (node is deleted anyway).
8. **All deploy-side scripts hardcode `ssh hermes`** (`run-as-hermes.sh`, `deploy.sh`, `apply-cron.sh`, `build-sandbox.sh`,
   `deploy-careerops.sh`, `backup-pull.sh`, `sync-agent-learning.sh`). There is no override. Repointing the Mac's
   `Host hermes` at the drill node also redirects the Mac's launchd backup pull to it: it would pull the drill repo
   over `backups/restic/` (the only off-server copy). **During the drill, unload the launchd agents first** (step 1c) and use the
   `HostKeyAlias` trick, or run the drill from a second checkout/ssh config.
9. **Real credentials on the drill node duplicate the live agent.** Discord allows multiple sessions per bot token: two
   gateways would answer every message twice and `courier-*` jobs would double-post to real channels. Use throwaway Discord
   bots/tokens (or do not start the gateway on the drill node), and prefer OpenRouter-only auth; do not run `hermes auth add`
   for the ChatGPT account unless the operator accepts the risk of OAuth refresh-token interference with the live box.
10. **Smaller divergences from CLAUDE.md.**
    - `/root/.ssh/authorized_keys` is not emptied (CLAUDE.md says it is). sshd already refuses root, but the key stays on disk.
      `bootstrap.sh` never touches it.
    - `/var/lib/careerops-state` is listed in `includes.txt` (`@abs`) but `restore.sh` only restores `$HHOME`
      (`restore.sh:36-37`), so dashboard saved views/undo snapshots are not restored. Acceptable for a drill; note it.
    - Unattended 04:00 reboot, linger and the enabled `hermes-gateway.service` unit (installed by `hermes gateway install`,
      stopped but not disabled, `bootstrap.sh:182`): if the node reboots before secrets are entered, the gateway starts without
      tokens. Do the drill within one day, or `systemctl --user disable hermes-gateway` until step 8 is finished.
    - `useradd -u 1000/1001` (`bootstrap.sh:53-54`) hard-fails if the provider image already has those uids; the cloud provider Ubuntu 24.04
      images do not, other providers might.
    - Swallowed failures (`|| true`/`|| echo`): lines 114, 118-121, 140, 160, 174, 177-178, 150-151. Read the bootstrap log, not just
      the exit code. Capture it: `... bootstrap.sh 2>&1 | tee ~/drill-bootstrap.log`.
    - Verified OK (no action): Docker apt key fingerprint `9DC858229FC7DD38854AE2D88D81803C0EBFCD88` (documented fingerprint,
      matches the code check at line 135); blogwatcher v0.2.1 arm64 URL returns 200 and the SHA pin is checked at
      `install-host-tools.sh:9`; Ubuntu's apparmor package ships the `rootlesskit` profile so rootless Docker works under
      `apparmor_restrict_unprivileged_userns=1`; `restic` 0.16.4 from apt on the new host reads the live repo; `uv` is not part of
      bootstrap (only needed for the dashboard: `scripts/install-uv.sh` pins 0.13.5 with SHA256).

## 1. What the operator must provide  [OPERATOR]

a. the cloud provider: account access (console) to create one **a small ARM64 VM** (arm64, 2 vCPU, 4 GB, 40 GB), Ubuntu 24.04, /,
   his SSH public key (`~/.ssh/id_ed25519.pub`). Optionally an API token if he wants the coordinator to create/delete via `hcloud`
   (read+write token scoped to a dedicated empty "dr-drill" project, revoked afterwards). Cost: a few cents.
   Check size first: `ssh hermes 'sudo du -sh /home/hermes'` is 13 GB live; the restore needs roughly 2x the restored size
   (restic temp tree + rsync). Fits 40 GB only if the snapshot is well under ~15 GB. If not, use a an ARM64 VM for the drill.
b. Tailscale: login to his tailnet when the script stops (step 3). Plan to delete the machine entry afterwards.
c. On the Mac: stop the launchd backup pull and the optional agent-learning/workday agents so nothing touches the drill node:
   `launchctl bootout gui/$(id -u)/<label>` for each label in `~/Library/LaunchAgents/*hermes*` (list them first;
   re-bootstrap them after the drill).
d. The **restic repository password** from his password manager (never typed into chat) and the latest repo copy:
   Mac `backups/restic/` (or USB `HERMES-BAK/hermes-restic/`). Confirm freshness: `restic -r backups/restic snapshots` (needs
   `brew install restic`) shows a snapshot under 48 h old.
e. Throwaway credentials: a new Discord application/bot token (or none), a test OpenRouter key if a model call is to be tested.
   He enters them himself in a TTY.
f. Time: 60-90 min, and a Mac terminal that is on the tailnet.

## 2. Provision  [OPERATOR or AUTO with API token]

1. Create the a small ARM64 VM (Ubuntu 24.04, his key, no the cloud provider firewall needed for the drill). Note `NEW_IP`.
2. `ssh -i ~/.ssh/id_ed25519 root@NEW_IP true` works.
3. Make a drill ssh alias without disturbing the live one, in `~/.ssh/config`:
   ```
   Host hermes-drill
     HostName <NEW tailnet IP, filled after step 3>
     User admin
     IdentityFile ~/.ssh/id_ed25519
     HostKeyAlias hermes-drill
   ```
   The scripts only know `hermes`. When running them (steps 6-8), swap `Host hermes` -> drill for the duration (comment out the
   live block, keep `HostKeyAlias hermes-drill` on it), and restore it afterwards. Do this only with the launchd agents unloaded (1c).

CHECK: root login works on the public IP, `uname -m` = aarch64, `lsb_release -rs` = 24.04.

## 3. Bootstrap phases A-B (stops for Tailscale)  [AUTO + OPERATOR at the Tailscale prompt]

From the repo root on the Mac (this is a clean clone of `main`, at the commit being tested; note `git rev-parse HEAD` in Results):
```
rsync -a server/ root@NEW_IP:/root/hermes-server/
ssh root@NEW_IP "ADMIN_PUBKEY=\"$(cat ~/.ssh/id_ed25519.pub)\" bash /root/hermes-server/bootstrap.sh" 2>&1 | tee ~/drill-bootstrap-1.log
```
Expected: A1-A3 complete, A4 prints `>>> ACTION NEEDED (the operator)` and exits **10**.

- **[OPERATOR]** `ssh root@NEW_IP 'tailscale up --hostname=hermes-drill'`, open the URL, approve. (Real rebuild: `--hostname=hermes`, then
  disable key expiry in https://login.tailscale.com/admin/machines.)
- CHECK: `ssh root@NEW_IP 'tailscale ip -4'` returns 100.x. Confirm the Mac sees it: `tailscale ping <ip>`.
- Update the `hermes-drill` HostName to that IP now.

## 4. Bootstrap phases B-E  [AUTO]

Re-run the same command (public root SSH still works for this run; it is the run that applies the lockdown). From here on, root SSH is gone.
```
ssh root@NEW_IP "ADMIN_PUBKEY=\"$(cat ~/.ssh/id_ed25519.pub)\" bash /root/hermes-server/bootstrap.sh" 2>&1 | tee ~/drill-bootstrap-2.log
```
- **Before the session ends** [AUTO]: in a second Mac terminal `ssh hermes-drill 'sudo -n true && echo ok'`. If this fails, do not
  close the root session until it is fixed.
- If the script dies in C-E: retry with `ssh hermes-drill 'sudo env HERMES_VERSION=v0.23.6 bash /root/hermes-server/bootstrap.sh'`
  (gap 4). Never run it with bare `bash` as admin.

Checkpoints (all **[CHECK]**, run via `ssh hermes-drill`):
| Check | Command | Expect |
|---|---|---|
| sshd | `sudo sshd -T \| grep -E 'permitrootlogin\|passwordauth\|allowusers'` | no / no / admin |
| firewall | `sudo ufw status verbose` | deny in; 22/tcp on tailscale0; 41641/udp |
| listeners | `sudo ss -tlnp` | nothing on the public IP (only tailscaled/local) |
| docker group | `getent group docker` | neither admin nor hermes (script aborts otherwise) |
| rootless docker | `sudo -u hermes env XDG_RUNTIME_DIR=/run/user/1001 DOCKER_HOST=unix:///run/user/1001/docker.sock docker info --format '{{.ServerVersion}}'` | version, no error |
| root docker | `systemctl is-enabled docker.service` | disabled |
| hermes version | `sudo -iu hermes hermes --version` | v0.23.6 (and `git -C ~/.hermes/hermes-agent rev-parse HEAD` = `a6d60eda...`) |
| chromium | `sudo -iu hermes hermes pm install chromium` | no error; also see gap 2 (libs) |
| gateway unit | `sudo -u hermes env XDG_RUNTIME_DIR=/run/user/1001 systemctl --user is-active hermes-gateway` | `inactive` (**must not be active**) |
| backup timers | `systemctl list-timers \| grep hermes-` | backup, check, restore-test |
| blogwatcher | `blogwatcher-cli --version` | v0.2.1 |
| new repo | `sudo ls /var/backups/hermes-restic/config` | exists (a new repo and password were generated) |

Grep the logs for swallowed failures: `grep -nE 'failed|WARN|ERROR|note:' ~/drill-bootstrap-*.log`.

## 5. Stage host tools  [AUTO]  (gap 3)

```
COPYFILE_DISABLE=1 tar --no-xattrs -czf - --exclude tests --exclude __pycache__ --exclude .pytest_cache \
  -C tools careerdb job-ingest mailbox-ingest | ssh hermes-drill "sudo sh -c 'umask 077; cat > /root/job-tools.tgz'"
ssh hermes-drill 'sudo bash -s' < server/install-host-tools.sh
```
CHECK: prints `careerdb installed (host)`; `/usr/local/bin/careerdb` and `/usr/local/bin/job-ingest` exist.

## 6. Restore data  [AUTO + OPERATOR for the password]

1. Copy the repo (root-only dir on the server):
   ```
   ssh hermes-drill 'sudo install -d -m700 /var/lib/hermes-backup/incoming'
   rsync -a --rsync-path="sudo rsync" backups/restic/ hermes-drill:/var/lib/hermes-backup/incoming/   # or /Volumes/HERMES-BAK/hermes-restic/
   ```
2. **[OPERATOR]** put the restic password in a root-only file without it appearing in chat or history (TTY required):
   `ssh -t hermes-drill 'sudo sh -c "umask 077; read -r -s -p \"restic password: \" p; printf %s \"\$p\" > /var/lib/hermes-backup/incoming.pw"'`
3. Dry run, then restore with the gateway left alone (gap 1):
   ```
   ssh hermes-drill 'sudo /usr/local/lib/hermes-backup/restore.sh --repo /var/lib/hermes-backup/incoming --password-file /var/lib/hermes-backup/incoming.pw --dry-run'
   ssh hermes-drill 'sudo /usr/local/lib/hermes-backup/restore.sh --repo /var/lib/hermes-backup/incoming --password-file /var/lib/hermes-backup/incoming.pw --no-stop'
   ssh hermes-drill 'sudo shred -u /var/lib/hermes-backup/incoming.pw'
   ```
   Time the restore (record in Results). Expect non-db file and db counts, "Done. Secrets ... are NOT in backups".
4. CHECKS (**[CHECK]**, as hermes via `sudo -iu hermes`):
   - `sqlite3` is not necessarily installed; use `python3 -I -c` with `PRAGMA integrity_check` on `~/.hermes/state.db`, kanban db and
     `/home/hermes/shared/career/db/career.db` (expect `ok`). Also `ls ~/.hermes/profiles` shows the six career profiles, `memories/` present.
   - `/home/hermes/.hermes` is mode 700, `.env` and `auth.json` absent (never in backup): `ls ~/.hermes/.env` fails.
   - `sudo restic ... ls latest | grep -E '(^|/)\.env$|auth\.json|/recordings/'` prints nothing (runbook housekeeping).
   - `hermes config get approvals.mode` = manual; `terminal.backend` = docker; deny list present (gap 5).
   - `careerdb` (host wrapper) reads: `sudo -u hermes /usr/local/bin/careerdb --help` and a count query supported by its CLI.

## 7. Re-enter secrets  [OPERATOR, TTY only, never in chat]

- `ssh -t hermes-drill 'sudo -iu hermes nano ~/.hermes/.env'` and each `~/.hermes/profiles/<p>/.env` (career-exec, career-apps,
  career-portfolio, career-scout, career-network, career-interview): throwaway Discord token(s), `DISCORD_ALLOWED_USERS`, test OpenRouter key.
  Names only are listed in the runbook checklist; mode 600 owner hermes (`install -m600` or `umask 077`).
- ChatGPT OAuth (`hermes auth add`) only if accepted (gap 9). Browser logins and the GitHub PAT: skip for the drill.
- CHECK: `awk -F= '/^[A-Z_]+=/{print $1, ($2==""?"EMPTY":"set")}' ~/.hermes/.env` (names only, run on the server as hermes). `stat -c %a` = 600.

## 8. Deploy IaC, cron, sandbox  [AUTO]  (with `Host hermes` temporarily pointed at the drill node)

```
scripts/deploy.sh --dry-run        # expect only server-side script, no errors
scripts/deploy.sh                  # creates/updates profiles, SOULs, routes, skills, installs governor timer
ssh hermes-drill: for p in career-exec career-apps career-portfolio career-scout career-network career-interview; do hermes profile alias $p; done
scripts/apply-cron.sh
scripts/build-sandbox.sh           # builds hermes-sandbox-company:latest on the rootless Docker (needs internet, a few minutes)
```
Optional dashboard: `scripts/install-uv.sh`, `scripts/deploy-careerops.sh`. It uses `tailscale serve` on the drill node (tailnet-only; never
Funnel); the health check in the script is the pass criterion. Skip if time is short; the data check in step 6 already covers careerdb.

CHECKS: `hermes profile list` shows all profiles; `hermes -p career-exec cron list` shows the jobs; `docker images` shows
`hermes-sandbox-company:latest`; deploy prints "DRIFT:" only if skills diverged (expected none on first deploy);
`systemctl --user list-timers` shows `hermes-quota-governor.timer`.

## 9. Start the gateway and verify  [AUTO; Discord part OPERATOR]

```
ssh hermes-drill 'sudo -iu hermes env XDG_RUNTIME_DIR=/run/user/1001 systemctl --user start hermes-gateway.service'
```
Only with throwaway tokens (gap 9). CHECKS:
- `hermes gateway status` active; `journalctl --user -u hermes-gateway -n 50` has no auth or crash-loop errors; `ss -tlnp` shows no new listeners.
- `hermes auth status`, `hermes profile list`, `hermes config get approvals.mode` = manual.
- **[OPERATOR]** `/whoami` (or any message) answered by the throwaway bot in one channel.
- Sandbox: run a trivial agent terminal command and confirm the container exists with `docker inspect` (caps dropped, no secrets in env names, only `/home/hermes/shared` mounted rw).
- Backups on the new host: `sudo systemctl start hermes-backup.service`, then `sudo cat /var/lib/hermes-backup/status.json` is fresh and
  `sudo systemctl list-timers | grep hermes-` shows the three timers.
- Dashboard (if deployed): `scripts/deploy-careerops.sh` health check passed; open the printed tailnet URL; `/health` panel loads.

Pass criteria: restore completes; `PRAGMA integrity_check` ok on career/state/kanban dbs; profiles + memories present; secrets absent until step 7;
gateway starts only after step 7 and answers; sandbox image builds; deploy and apply-cron run clean; no public listeners; backup service runs.

## 10. Teardown  [OPERATOR]

1. Stop the gateway if started; delete the throwaway Discord bot or reset its token; revoke any test API keys.
2. `rm -P`/`shred` any secrets files on the Mac; remove `/root/job-tools.tgz` is already deleted by the script.
3. Tailscale admin console: delete machine `hermes-drill`.
4. the cloud provider: delete the server (and the project/API token if one was created).
5. Mac: restore `Host hermes` in `~/.ssh/config` to the live IP (<SERVER_MESH_IP>), remove the `hermes-drill` block and its `known_hosts` lines
   (`ssh-keygen -R hermes-drill`), re-bootstrap the launchd agents unloaded in 1c, and run `ssh hermes true` to confirm the live host.
   Check `backups/restic/` was not modified during the drill (`ls -l --time=ctime`, or `restic check` on it).
6. Fill in "Results" below and fix the gaps you hit in the scripts/runbook (commit).

## Results (fill in after the drill)

| Date | Repo commit | Node | Phase | Time | Outcome / fixes needed |
|---|---|---|---|---|---|
| | | a small ARM64 VM | provision -> bootstrap A-B | | |
| | | | bootstrap B-E | | |
| | | | restore | | |
| | | | deploy + cron + sandbox | | |
| | | | gateway + verify | | |
