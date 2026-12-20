# Runbook: backups, restore, disaster recovery

## What exists

| Copy | Where | Freshness | Survives |
|---|---|---|---|
| 1 | Server `/var/backups/hermes-restic` (restic, root-only) | nightly 03:15 UTC | agent/bad deploy deleting data (roll back any night) |
| 2 | Mac `~/mh_ai/hermes/backups/restic/` | pulled daily 21:00 + on wake | server or the cloud provider account loss |
| 3 | USB stick `HERMES-BAK` (`hermes-restic/`) | mirrored when plugged in (~weekly) | loss of server **and** Mac |

All copies are encrypted restic repos; the Mac/USB copies are plain file copies of copy 1, so they need the
**restic password** (the operator's password manager; never on the USB) to be read. Secrets (`.env`, `auth.json`, bot tokens, browser
profile) and call recordings are in no copy. Transcripts are.

Layout inside a snapshot: normal files at their real paths (`/home/hermes/...`); SQLite dbs live at
`/var/lib/hermes-backup/stage/home/hermes/...` (a consistent copy made with the sqlite backup API). `restore.sh` maps
`stage/` back onto `/` and removes stale `-wal/-shm` files.

Monitoring (all post to #system): nightly failure; weekly check (`restic check --read-data-subset=10%`, nightly job
older than 36 h; Mac/USB copy ages are logged only, since those copies are optional and pulled when the operator chooses;
`REQUIRE_OFFSITE_COPIES=1` in `/etc/hermes-backup.conf` re-enables the 3-day/14-day limits); monthly restore test result.
Status: `ssh hermes 'sudo cat /var/lib/hermes-backup/status.json'`.

## One-time / periodic the operator tasks
1. View the restic password once: `ssh -t hermes 'sudo cat /root/.config/hermes-backup/restic-password'` -> password manager.
2. Optional, when the operator wants an off-server copy: run `scripts/backup-pull.sh` by hand, or `scripts/install-mac-backup.sh`
   for the automatic launchd agent (log `~/Library/Logs/hermes-backup-pull.log`).
   Optional: `brew install restic` to run `restic -r backups/restic snapshots` locally.
3. Format the USB as `HERMES-BAK` (APFS or exFAT), plug in about weekly. macOS may ask to allow the agent to access removable volumes.

## Restore path 1: roll back a the cloud provider image (optional, if the cloud provider Backups is enabled) - about 10 min
the cloud provider console -> server -> Backups -> Restore. Rolls the whole disk (including secrets) back up to 7 days. Then check
Tailscale (`tailscale status`), the gateway, and run the Verify list.

## Restore path 2: restic restore on the same server - about 5 min
Use when data was damaged/deleted but the server is fine.
```
ssh hermes 'sudo restic -r /var/backups/hermes-restic --password-file /root/.config/hermes-backup/restic-password snapshots'
ssh hermes 'sudo /usr/local/lib/hermes-backup/restore.sh --dry-run'                # shows what would be restored
ssh hermes 'sudo /usr/local/lib/hermes-backup/restore.sh --snapshot <id|latest>'   # stops gateway, restores, restarts
```
Overwritten originals are kept in `/var/lib/hermes-backup/pre-restore/<timestamp>/`. Single file: `restic restore <id> --target /tmp/x --include <path>`
(as root, with `RESTIC_REPOSITORY`/`RESTIC_PASSWORD_FILE` set), then copy it back. Add `--dest DIR` to restore into a scratch directory.

## Restore path 3: full rebuild on a new server - about 60-90 min
Needs: the operator's Mac (repo + `backups/restic/` copy, or the USB), the restic password, the cloud provider account, Tailscale login.
Order: **bootstrap -> restore.sh -> secrets -> deploy.sh -> apply-cron.sh -> build-sandbox.sh -> verify**.

1. **Create the server**: the cloud provider an ARM64 VM (arm64), Ubuntu 24.04, , your SSH key. (If the cloud provider is lost, any arm64 Ubuntu 24.04 host works.)
2. **Bootstrap** (from the Mac, repo root):
   ```
   rsync -a server/ root@NEW_IP:/root/hermes-server/
   ssh root@NEW_IP "ADMIN_PUBKEY=\"$(cat ~/.ssh/id_ed25519.pub)\" bash /root/hermes-server/bootstrap.sh"
   ```
   It stops at Tailscale: run `ssh root@NEW_IP 'tailscale up --hostname=hermes'`, open the URL, disable key expiry for the
   machine in the Tailscale admin console, then **re-run the same bootstrap command**. It then locks down UFW/sshd (SSH only on the tailnet),
   installs Docker (rootless for `hermes`), AppArmor, Hermes (pinned `HERMES_VERSION`), the gateway unit (not started), host tools and the backup system.
   Before closing the root session test `ssh admin@<tailscale ip>` in a new terminal, and point `~/.ssh/config` `Host hermes` at the new tailnet IP (remove the old `hermes` machine from Tailscale first so the name/IP is free).
3. **Restore data**: copy the repo onto the server (root-only dir), then restore:
   ```
   ssh hermes 'sudo install -d -m700 /var/lib/hermes-backup/incoming'
   rsync -a --rsync-path="sudo rsync" backups/restic/ hermes:/var/lib/hermes-backup/incoming/     # or from /Volumes/HERMES-BAK/hermes-restic/
   # put the restic password in a root-only file WITHOUT putting it in chat/history, e.g. in a TTY:
   ssh -t hermes 'sudo sh -c "umask 077; read -r -s -p \"restic password: \" p; printf %s \"\$p\" > /var/lib/hermes-backup/incoming.pw"'
   ssh hermes 'sudo /usr/local/lib/hermes-backup/restore.sh --repo /var/lib/hermes-backup/incoming --password-file /var/lib/hermes-backup/incoming.pw'
   ssh hermes 'sudo shred -u /var/lib/hermes-backup/incoming.pw'
   ```
   `bootstrap.sh` generated a *new* repo + password for future backups on the new host; the old repo is only used for this restore
   (afterwards you may `restic copy` it in, or simply keep the old copies as history).
4. **Re-enter secrets** (the operator, in a real TTY: `ssh -t hermes 'sudo -iu hermes nano ~/.hermes/.env'`; never paste secrets in chat). See the checklist below.
5. **Deploy IaC**: `scripts/deploy.sh` (profiles, SOULs, routes, governor), recreate command aliases if missing
   (`ssh hermes` as hermes: `for p in career-exec career-apps ...; do hermes profile alias $p; done` - check `hermes profile alias --help`),
   then `scripts/apply-cron.sh`, `scripts/build-sandbox.sh`, and `scripts/run-as-hermes.sh` -> `bash server/install-host-tools.sh` is already done by bootstrap.
   Career Ops dashboard if used: `scripts/install-uv.sh`, `scripts/deploy-careerops.sh`.
6. **Start**: as hermes `systemctl --user start hermes-gateway.service`; `hermes gateway status`.
7. **Mac**: nothing changes (it pulls from the `hermes` host alias). If the tailnet IP changed, edit `~/.ssh/config`. The next pull seeds the new repo.

### Secrets re-entry checklist (not in any backup)
- `~/.hermes/.env` (default profile = Hermes HQ) and `~/.hermes/profiles/<p>/.env` for each of career-exec, career-apps, career-portfolio,
  career-scout, career-network, career-interview: the Discord bot token for that bot (Hermes HQ token in the default profile, Career Exec token in
  career-exec; `DISCORD_*` names per `gateway/discord-ids.md`), `DISCORD_ALLOWED_USERS` (the operator's ID), OpenRouter key, Firecrawl and any other
  API keys the profile used. `scripts/deploy.sh` writes the non-secret lines from `profiles/_shared/env.sets`; `awk -F= '{print $1}' ~/.hermes/.env` on the old
  server (if still reachable) lists the key names. Mode 600, owner hermes.
- ChatGPT Plus OAuth (`auth.json`): in a TTY `ssh -t hermes 'sudo -iu hermes hermes auth add'` (per profile that needs it), then `hermes auth status`.
- Browser logins (career-scout job sites, GitHub PAT for the portfolio agent): log in again on the new server's browser profile.
- Discord bots: tokens come from the Discord developer portal (reset the token if you cannot find the old one).
- Tailscale: re-login done at bootstrap. the cloud firewall: recreate if you use one.

### Verify (after any restore)
- `ssh hermes 'sudo sshd -T | grep -E "permitrootlogin|passwordauth|allowusers"; sudo ufw status verbose; sudo ss -tlnp'` - no new public listeners.
- As hermes: `hermes config get approvals.mode` = manual; `hermes gateway status`; `hermes auth status`; `hermes profile list`.
  (The approvals/deny/telemetry keys live in config.yaml, which is restored from backup; they are not in `profiles/_shared/config.sets`.)
- `docker ps` as hermes works on `unix:///run/user/1001/docker.sock`; sandbox image `hermes-sandbox-company:latest` exists (`scripts/build-sandbox.sh`).
- Discord: `/whoami` in a channel of each bot answers; run `tools/careerdb` read of `career.db`.
- `sudo systemctl list-timers | grep hermes-` shows backup, check, restore-test; run `sudo systemctl start hermes-backup.service` and confirm `status.json` updates.
- `systemctl --user list-timers` (hermes) shows the quota governor.

## Drill (the operator + coordinator, later)
Not yet performed. Do once on a throwaway a small ARM64 VM (costs cents; delete afterwards):
1. Create a a small ARM64 VM Ubuntu 24.04 with the operator's key. 2. Run path 3 steps 2-3 against it (restore from the Mac copy). 3. Confirm `restore.sh` completes,
`career.db` and `state.db` pass `PRAGMA integrity_check`, profile dirs and memories are present. 4. Re-enter dummy/real secrets for one bot and
check it answers; run `scripts/deploy.sh --dry-run`. 5. Delete the server and its Tailscale machine entry. Record the real timings here.

## Housekeeping notes
- Add or remove backed-up paths in `server/backup/includes.txt` / `excludes.txt`, then `scripts/run-server-script.sh install-backup.sh`.
- Check what a snapshot holds: `restic ls latest | grep -E '(^|/)\.env$|auth\.json|/recordings/'` must print nothing.
- The pull holds the server's backup lock (a few seconds); a nightly run waits for it.
- Test a failure post: `systemd-run`/drop-in with a bad `RESTIC_REPOSITORY` (see `server/backup/common.sh` `notify`).

## Cron: delivery model and couriers
- `cron/jobs.json` + `scripts/apply-cron.sh [--dry-run]` own all cron jobs. Entries may set `"no_agent": true` + `"script"` (+ optional
  `"interpreter"`, `"extra_scripts"`): script is shipped from `cron/scripts/` to the owning profile's `scripts/` dir and run on the host as
  `hermes` with no LLM; stdout is delivered, empty stdout is silent. `"deliver": "local"` saves output only to `~/.hermes/cron/output/`.
- v0.23.2 bug: cron jobs owned by routed satellite profiles (career-scout/apps/portfolio/network/interview) cannot deliver to Discord
  (`platform 'discord' not configured`). So satellites use `deliver: local` and write digests to
  `/home/hermes/shared/career/outbox/<job>/<ts>.md`; career-exec `courier-*` jobs (every 10 min, no LLM) post new files to the channel
  and move them to `outbox/<job>/sent/` (ledger `$HOME/.hermes/courier-state/seen`). Failure notices for couriers go to #system;
  satellite job failures are only visible in `hermes -p <p> cron list`.
- Courier map: courier-portfolio (career-techblog-intel -> #portfolio), courier-networking (career-outreach-plan -> #networking),
  courier-jobboard (career-job-scout -> #job-board). Debug: `ls outbox/<job>` (unsent) and `outbox/<job>/sent`; run one now with
  `hermes -p career-exec cron run <id>`. A file is posted at most once; delete the ledger line to resend.
- Messages over Discord's limit are split by Hermes; each courier run prints at most ~6000 chars, the rest follows next tick.

## Agent learning (self-improvement review -> human-reviewed git)
Hermes' background review patches/creates skills and writes memory on the server. We keep that, but nothing it learns is deployed
or kept without a reviewed PR.

**Where things live (server, per profile; default = `~/.hermes`, others `~/.hermes/profiles/<p>`):** repo skills `skills/company/<name>/`
(deployed from `skills/`), agent-created skills `skills/<category>/<name>/` (not in `hermes-agent/{skills,optional-skills}`, not in
`skills/.hub/lock.json`), bundled skills (same dirs; compared with the originals under `~/.hermes/hermes-agent/`), memory
`memories/{MEMORY,USER}.md`. Profiles are cloned from default, so identical items appear once under the first profile
(`learned/ALSO-IN.json` lists the rest).

**Pull (Mac):** `scripts/sync-agent-learning.sh [--dry-run] [--no-pr] [profile ...]`. Read-only on the server (tar stream through
`run-as-hermes.sh`, no server temp files; dotfiles/.env/auth.json/db/vault/lock/key files, symlinks and >256 KB files are never
read). It works in a throw-away git worktree off `origin/main` (your tree is not touched), then writes:
- `skills/<name>/...` - repo-managed skill files the agent changed since the last deploy (compared with the
  `<profile>/skills/company/.deployed-manifest.json` that deploy.sh writes; un-deployed repo edits are never "reverted");
- `learned/skills/<profile>/<rel>/` - new agent-created skills; `learned/bundled-patches/<profile>/<rel>.diff` - edits to bundled
  skills; `learned/memory/<profile>/{MEMORY,USER}.md` - memory (may be personal; repo is private). These three are mirrors of the
  current server state, so an item disappears from `learned/` once it is gone on the server;
- `learned/company-variants/` only if two profiles edited the same repo-skill file differently.
Then it runs the `check-secrets.sh` patterns over everything (abort on a hit), commits to `agent-learning/<YYYYMMDD>` (reused and
updated if it already exists), pushes and opens/updates the PR. The PR body has a per-profile summary and a "risky content" list
(commands, URLs, "ignore previous", permission words). Read the diff, not just the list. `--dry-run` shows the summary only.

**Deploy guard:** `scripts/deploy.sh` no longer overwrites agent-edited skills. A server file that differs from the last deploy AND from
the repo prints `DRIFT: <profile> <file> - run scripts/sync-agent-learning.sh`; that skill is skipped, other skills still sync. Resolve:
run the sync, merge the PR, deploy (the server file now equals the repo, so no drift). Reject the change instead: `scripts/deploy.sh
--force-skills <profile>` (old copy saved to `~/.hermes/backups/skills-company.<profile>.<ts>.tar.gz`). The first deploy after this
change has no manifest: it overwrites as before but backs up `skills/company` first.

**Promote a learned skill (agent-created):** after merging the PR,
1. `git mv learned/skills/<profile>/<rel> skills/<name>` (flat name; the merged PR already holds the content). Deploy copies `skills/` to
   `skills/company/` on EVERY profile; per-profile skills are not supported by deploy.sh/apply_sets. If it must be limited, say so in the
   skill's description/when-to-use or keep it only in `learned/`.
2. `scripts/deploy.sh`. 3. Remove the agent's original so the name is not defined twice (company/ copy + category copy): for each profile
   in `learned/ALSO-IN.json` plus the owner: `scripts/run-as-hermes.sh - <<<'rm -rf ~/.hermes/profiles/<p>/skills/<category>/<name>'`
   (default profile: `~/.hermes/skills/...`). The review may recreate it if it re-learns the lesson; promoting makes it load from company/.
Not promoting: just leave it in `learned/` (record only) or delete the server copy the same way.
**Bundled-skill patches** cannot be deployed from the repo (bundled skills are upstream-owned; Hermes keeps user-modified copies on update).
To keep an improvement, copy the idea into a company skill under `skills/`; to drop it: `hermes -p <p> skills reset <name>` as hermes.
**Memory** files are a review/audit trail only; edit live memory on the server (or ask the agent) if an entry is wrong.

**Weekly schedule (Mac, not installed by default):** `scripts/launchd/com.operator.hermes-agent-learning.plist` (Sunday 20:00, log
`~/Library/Logs/hermes-agent-learning.log`). Needs `gh auth status` ok and ssh to `hermes` working without a prompt. Install:
```
sed -e "s|__REPO__|$PWD|g" -e "s|__HOME__|$HOME|g" scripts/launchd/com.operator.hermes-agent-learning.plist > ~/Library/LaunchAgents/com.operator.hermes-agent-learning.plist
plutil -lint ~/Library/LaunchAgents/com.operator.hermes-agent-learning.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.operator.hermes-agent-learning.plist
# run once now: launchctl kickstart gui/$(id -u)/com.operator.hermes-agent-learning
# remove: launchctl bootout gui/$(id -u)/com.operator.hermes-agent-learning && rm ~/Library/LaunchAgents/com.operator.hermes-agent-learning.plist
```

## Workday via the Mac

Workday's Cloudflare answers the the cloud provider IP with a bot challenge (counted as `blocked` in job-ingest). We do not evade it: the Workday
fetch runs on the Mac (home IP, same public API) and the candidates are shipped to the server, which re-validates every field
(`job-ingest --import-candidates -`: format string, 2 MB / 1000 candidate caps, ATS sources only, each candidate re-normalised, company_meta whitelisted) and writes the CRM.
Install: (1) `scripts/install-mac-workday.sh` (creates `~/.ssh/id_ed25519_ingest`, installs launchd `com.hermes.workday-pull` at 06:40/18:40, prints the public key);
(2) `scripts/run-server-script.sh install-ingest-key.sh "$(cat ~/.ssh/id_ed25519_ingest.pub)"` (admin authorized_keys line with `restrict`, tailnet `from=`, forced command = the import, nothing else);
(3) test: `scripts/workday-pull-mac.sh --company TD; tail ~/Library/Logs/hermes-workday-pull.log` (silent skip when the Mac is off the tailnet).
Revoke: `ssh hermes "sudo sed -i '/ hermes-workday-ingest\$/d' /home/admin/.ssh/authorized_keys"`, then `scripts/install-mac-workday.sh --uninstall` and delete the key files on the Mac.
The server copy of job-ingest must include the import mode (redeploy it) before the first run; the server-side Workday source can stay in the watchlist (blocked there, harmless).
