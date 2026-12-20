# Agentry

A multi-team AI agent system I run on my own hardware, organized like a small company and managed **entirely as infrastructure-as-code** — with a security-first isolation model as the whole point, not an afterthought.

The agent runtime is [Nous Research's open-source Hermes Agent](https://github.com/NousResearch/hermes-agent). What I designed and built around it is the part that matters here: the org structure, the isolation and threat model, the deploy pipeline, a cost-control governor, a tested backup/DR system, and a private dashboard. It has been running in daily use and stays stable enough that I treat it as a real service.

> **Why this exists.** I wanted to run capable, tool-using agents — ones that execute code and browse — without handing them a soft target. The design assumes an agent (or a model it talks to) can be tricked, and tries to make that boring instead of catastrophic: no inbound attack surface, no secrets within reach, nothing it can escalate into.

## Architecture: an agent "company"

Work flows through tiers, the way a real org delegates. Cheap models do the bulk of the work; expensive models are reserved for judgment.

```mermaid
flowchart TD
    H["L0 · HQ / chief of staff<br/><i>cross-team routing, admin, rollups</i>"]
    E1["L1 · Team executive<br/><i>one per team</i>"]
    M1["L2 · Manager"]
    M2["L2 · Manager"]
    M3["L2 · Manager"]
    W["L3 · Workers<br/><i>ephemeral, cheap models</i>"]

    H --> E1
    E1 --> M1 & M2 & M3
    M1 --> W
    M2 --> W
    M3 --> W
```

- **L0 — HQ.** Catches unrouted traffic, handles system admin, sends cross-team summaries.
- **L1 — Team executive.** One per team, each with its own identity and chat interface. Breaks requests into durable task cards for its managers.
- **L2 — Managers.** Specialist roles, each with its own persona, skills, and memory. Hand-offs between them are durable kanban cards, not fire-and-forget calls.
- **L3 — Workers.** Short-lived delegated subagents on cheap models that do scraping, drafting, and extraction. Leaf-only: workers can't spawn workers.

Each tier is pinned to a model class by role, so quality-critical work gets a strong model and everything else stays inexpensive.

## Security & isolation model

This is the core of the project. Each layer assumes the one above it can be compromised.

```mermaid
flowchart TB
    subgraph net["Network"]
      direction TB
      N1["No inbound ports open to the internet"]
      N2["SSH only over a private mesh network (WireGuard-based)"]
      N3["Root SSH login disabled"]
    end
    subgraph host["Host accounts"]
      direction TB
      A1["Admin user · sudo · NOT in the docker group"]
      A2["Agent user · no sudo · its own rootless Docker"]
    end
    subgraph sbx["Per-task sandbox containers"]
      direction TB
      S1["cap-drop ALL · no-new-privileges"]
      S2["CPU / memory / PID limits"]
      S3["Only its own workspace is writable"]
      S4["No secrets in the environment"]
    end
    net --> host --> sbx
```

**Network.** The host opens **no inbound ports** to the public internet. Administration happens only over a private mesh network; root SSH is disabled and the OS applies security updates and reboots on its own.

**Account separation.** The human-admin account has `sudo` but is deliberately **not** in the `docker` group (docker-group membership is root-equivalent). The agent runs as a separate unprivileged user with no `sudo`, driving its **own rootless Docker** — so even a full compromise of the agent user can't reach the host's privileged container daemon.

**Sandboxed execution.** The agent's terminal and browser tools run inside ephemeral containers that drop **all** Linux capabilities, set `no-new-privileges`, cap CPU/memory/PIDs, mount only the agent's own workspace as writable, and carry **no secrets** in their environment. The browser runs under an additional mandatory-access-control (AppArmor) profile.

**Secrets.** Credentials live in `600`-mode files, are never forwarded into sandboxes or to any third-party model provider, and are redacted from logs. Secret scanning runs as a pre-commit hook so nothing sensitive can enter git in the first place.

**Human-in-the-loop.** Destructive and outbound actions require manual approval; unattended jobs keep a deny-list for dangerous commands. The agents draft outbound messages — they never send on their own.

## Infrastructure as code

The server holds **no source of truth**. Everything — personas, config, skills, tooling, deploy and backup scripts — is authored in a private git repo, reviewed, committed, and only then deployed. The server can be rebuilt from the repo plus re-entered secrets.

- **Diff-based deploys.** The deploy tool computes the difference between the repo's desired config and the server's live config and only applies the keys that actually changed, so a no-op deploy is a few seconds and changes are auditable.
- **Cost governor.** A scheduled job owns every agent's model selection and tiers it by usage: strong models while quota is healthy, cheaper fallback providers as usage climbs, with hysteresis so it doesn't flap. Tier policy is declarative — I edit a table, not live config.
- **No hand-editing.** Config is applied through the CLI from the repo; the server is never edited by hand.

## Reliability & disaster recovery

- **Encrypted nightly backups** (restic) of data, config, and databases — with **three copies across two locations** and secrets excluded from every copy.
- **Automated, verified restores.** A monthly job performs a real restore into a scratch location and reports the result; a weekly job runs an integrity check and freshness alarm. The backup job itself only speaks up when something fails.
- **Rebuild-from-scratch path.** A bootstrap script reconstructs a fresh host, and the DR procedure is documented and drilled.

## Stack

`Linux` · `rootless Docker` · `systemd` (user + system units) · private mesh networking · `AppArmor` · `restic` · `Python` (operational CLIs + a small FastAPI/HTMX dashboard served tooling-only over the mesh) · `Bash` · `Nix` · `git` as the source of truth.

## What's in this repo

The real code behind the system: the infrastructure that keeps it safe and reproducible, the agent personas, and the first team built on top of it — a job-search team with its own CRM dashboard. Every personal detail is stripped: names, IDs, addresses, hostnames and secret layout are removed or replaced with `<PLACEHOLDER>` / `REPLACE_WITH_*` tokens, and the actual data lives in databases that are never committed. The demo data in tests and screenshots is synthetic (famous computer scientists stand in as contacts).

**`tools/` — platform tools, with tests**
- `quota-governor/` — tiers every agent's model by usage (strong models while quota is healthy, cheaper fallback providers as it climbs) with hysteresis so it doesn't flap; policy is declarative in `tiers.json`.
- `apply-sets/` — diff-based config applier: computes the delta between desired and live config and applies only the changed keys; also syncs shared skills.
- `ops-health/` — gateway / Docker / task-queue health probe that posts to the alerts channel.
- `token-report/` — parses agent logs into a token-usage report.

**`server/` — host hardening & lifecycle**
- `etc/` — `sshd` hardening, `sysctl`, Docker daemon config, unattended security upgrades, cloud-init hardening.
- `apparmor/` — mandatory-access-control profiles confining the headless browser.
- `backup/` — restic backup, consistent SQLite snapshots, integrity check, and an automated monthly restore test.
- `hermes-user/` — rootless-Docker + systemd user-unit hardening for the unprivileged agent account.
- `bootstrap.sh` — rebuild a fresh host from scratch.

**`scripts/` — deploy & operate**
- `deploy.sh`, `build-sandbox.sh` — ship config/personas and rebuild the sandbox image over a tar stream (no world-readable temp files).
- `check-secrets.sh` — pre-commit secret scanner.
- `run-as-hermes.sh`, `run-server-script.sh` — run commands as the unprivileged agent user / stream a script to the host with the right environment.
- `backup-pull.sh` + `launchd/` — pull an off-host backup copy to a workstation (the second site in 3-2-1).

**`docker/sandbox/Dockerfile`** — the per-task sandbox image the agent's tools run inside.

**`profiles/` — the agent personas & policy**
- One `SOUL.md` per role (HQ chief-of-staff, the team executive, each manager) plus a shared `OPERATING_RULES.md`, and per-profile `config.sets` — the actual security policy as code: manual approvals, dangerous-command deny-lists, telemetry off, secret redaction on. These are the prompts *and* the guardrails that define each agent.

**`tools/careerops/` — the team's dashboard** (FastAPI · Jinja2 · HTMX, ~120 source files with tests)
- A private CRM/ops view of the job-search team: contacts, companies, jobs, an activity feed, a relationship graph, and live SSE updates. Served **tailnet-only over a unix socket** (never a public port) and gated on the mesh identity header; it reads the shared database read-only and writes only through the CLI. The `design/` iteration history and screenshots are left out — app code only.

**job-search team tooling** (`tools/careerdb`, `tools/job-ingest`, `tools/mailbox-ingest`, `skills/`)
- `careerdb` — a small CLI wrapping the SQLite schema so cheap models never write raw SQL.
- `job-ingest` — pulls and dedupes postings from ATS boards (Greenhouse / Lever / Ashby / Workday JSON); synthetic fixtures included.
- `mailbox-ingest` — classifies job-related email with SPF/DKIM-style spoof checks to surface verification codes to the sandboxed scout, nothing more.

**`skills/` — reusable agent skills**
- Procedural guides agents load on demand: job-application tooling, résumé + benchmark discipline (verify every number), portfolio strategy, and a public-writing checklist.

**`docs/` — operational playbooks**
- `runbook.md` (backup/restore + disaster recovery), `dr-drill.md` (a step-by-step full-rebuild drill on a throwaway node), and `browser-confinement.md` (the AppArmor design that sandboxes the headless browser).

## What I took from building it

- **Isolation is cheaper than trust.** It's far easier to reason about "the agent can't do X" than "the agent won't do X." Every design choice leans on the former.
- **Infrastructure-as-code makes security reviewable.** When the whole system is a git repo, "what changed and why" is a diff, and "rebuild it clean" is a script.
- **Operate it like a service.** Daily use, tested restores, and cost controls are what separate a demo from something you actually rely on.

*The agent runtime is Nous Research's Hermes Agent; everything here is what I built around it. The actual databases — real contacts, applications, messages — are never committed; only code, config, and synthetic test data are. Every operational specific (addresses, hostnames, identifiers, secret layout) is stripped or replaced with a placeholder.*
