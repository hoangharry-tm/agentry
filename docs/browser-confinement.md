> **Status (2026-11-25): DRAFT, NOT ADOPTED, NOT INSTALLED.** Reviewed and rejected as a security boundary (heuristic
> sitecustomize shim inside the gateway's own interpreter, silently lost on `hermes update`, Chromium unconfined, portal
> credentials readable via CDP, unrestricted egress). Kept for reference. Browser stays disabled; see decision in
> project status.

# Confining `browser_exec` (draft, nothing deployed)

Goal: allow the browser toolset on career-scout only (job-apply flow) without giving model-written Python the
host-user read access to every secret. Status: researched by reading v0.23.2 on the server; the profile and shim are
UNTESTED drafts. Server was read-only for this work.

## Findings (evidence, hermes-agent/tools/)

- `browser_exec` runs the model's code on the HOST as `hermes`: `_find_cli` returns `[sys.executable, "-m", "browser_harness.run"]`
  (`browser_use_cli.py:258-263`), `harness_command` swaps it for `[sys.executable, "-c", _LAUNCHER]` (`browser_use_shot.py:151-167`),
  `_run_cli_killing_process_group` Popens it and feeds the code on STDIN (`browser_use_cli.py:594-613`, call at 857). The harness daemon is
  `sys.executable -m browser_harness.daemon` (re-runs sys.executable, comment at 187-190; `_own_harness_daemon` 715).
- `sys.executable` is `/home/hermes/.hermes/tools/python-3.14.9+20261021-linux-arm64/bin/python3`, the SAME binary as the gateway
  (`hermes-agent/.hermes/bin/hermes` exec's it with `-I`), cron workers (`cron/scheduler*.py`, `worker_bootstrap.py` use sys.executable) and
  every `hermes` CLI call. The harness is distinguishable only by argv/env (`-c`, no `-I`, `BH_RUNTIME_DIR` set by `namespace_harness_dirs`,
  `browser_use_cli.py:202`), which AppArmor cannot match.
- No override: `_find_cli` has no config/env hook for a custom CLI or interpreter. `browser.cdp_url` / `BROWSER_CDP_URL` / `/browser connect`
  only set `BU_CDP_URL/WS` (`browser_use_cli.py:129-134,392-`), i.e. WHERE the harness connects, not where it runs. Python stays on the host
  for every backend (docs browser.md:86 "executes model-written Python on your machine"). `browser_session_sandbox.py` moves only Chromium
  into the docker sandbox (Bot Desktop); the model Python still runs on the host. So a separate-user/rootless-container Chromium does
  not help: the process to confine is the harness python.
- Vault: `browser_vault` fills in the GATEWAY process over its own CDP supervisor WebSocket, "never argv", password "never returned"
  (`browser_vault_tool.py:8-19,107-124`; `browser_exec` only attaches the supervisor, `browser_use_cli.py:497-511`). The harness gets no
  secret: `build_browser_env` is `served_profile_child_env(inherit_credentials=False)` (`browser_session.py:68-79`); only
  `BROWSER_USE_API_KEY` is passed (unset here).
- bubblewrap: not installed (`apt-cache policy bubblewrap`: candidate 0.9.0-1ubuntu0.3) and Ubuntu 24.04 here has
  `kernel.apparmor_restrict_unprivileged_userns=1`, so bwrap would also need its own userns profile. systemd 255 `systemd-run --user -p InaccessiblePaths=`
  needs a mount namespace the user manager can only get via unprivileged userns (same restriction); NOT tested (would execute code).
  Either way something must wrap the call, and Hermes has no hook, so they hit the same attach problem. Not recommended.

## Verdict

AppArmor cannot attach to the harness cleanly by path: plain path attach to python3 confines the gateway and cron too; a gateway profile with
`python3 Cx` confines every python child (cron workers, `hermes` subcommands). Hermes has no CLI-path override.

## Recommended mechanism (needs your OK, then a soak)

1. A HARDLINK `.../bin/python3.14-harness` of the interpreter (same dir so stdlib/prefix resolve). AppArmor attaches by path to the link
   (`server/apparmor/hermes-browser-harness`).
2. A `sitecustomize.py` in that python's site-packages (written by `server/install-apparmor-browser.sh`) that re-execs through the link only when
   `BH_RUNTIME_DIR` is set and `-I` is not (the harness, and its daemon via sys.executable; gateway runs `-I`, cron lacks BH_RUNTIME_DIR). stdin
   (the model's code) survives exec. The shim is fail-open on exec error (avoid breaking browsing on python upgrades); a `hermes update` that
   replaces the python dir removes both link and shim, which silently drops confinement: re-run the installer after every update and the test plan
   check 1 detects it. Make `deploy.sh` (or the browser enable step) run the installer; refuse to enable `browser` on career-scout unless check 1 passes.

Deny set = secrets, all of `~/.hermes/**` except the harness runtime/workspace/cache, `~/.ssh`, `/root`, `/etc/hermes*`, backups, docker sockets, careerdb
(`shared/career/{db,docs,recordings}`); allows `shared/career/packages` rw only under `*/screens` (r elsewhere), `inbox/verification.jsonl` r. Exec only itself and px to
`hermes-chromium`; shells, curl, wget, ssh, sudo, docker, other pythons denied.

## Must-fix gap: the browser itself (Chromium) is unconfined

`hermes-chromium` is `flags=(unconfined)` and Chromium runs as `hermes`. Via CDP the model can `Page.navigate('file:///home/hermes/.hermes/.env')`
(unless `browser_url_policy` blocks file:, grep found no file: rule), `DOM.setFileInputFiles` on an arbitrary path then upload, or read the page text
back in `js()`. Confining Python alone is therefore not enough. Replace the userns-only profile with a real one that denies the same secret paths:
```
profile hermes-chromium /home/hermes/.hermes/tools/chromium-*/chrome-linux-*/chrome {
  include <abstractions/base>
  userns,
  /** rwmixk,                       # Chromium is broad; confine by deny, not allow
  network, capability, signal, ptrace, unix, dbus,
  audit deny /home/hermes/.hermes/.env* rwklx,  audit deny /home/hermes/.hermes/auth.json* rwklx,
  audit deny /home/hermes/.hermes/profiles/*/{.env*,auth.json*} rwklx,  audit deny /home/hermes/.hermes/**/vault/** rwklx,
  audit deny /home/hermes/.hermes/**/*.db* rwklx,  audit deny /home/hermes/.ssh/** rwklx,  audit deny /root/** rwklx,
  audit deny /home/hermes/shared/career/{db,docs,recordings}/** rwklx,
}
```
Caveats: deny `chrome-profile` of OTHER profiles (only allow career-scout's); test Chromium's sandbox/GPU/dbus before enforcing. Keep a rollback
(`apparmor_parser -r` of the old file). Plus add `file:` to the URL policy via config if a key exists (not found: check `browser_url_policy.py` before relying on it).

## Test plan (coordinator, complain first)

Prereqs: `sudo bash install-apparmor-browser.sh complain`, enable `browser` for career-scout only (remove it from its disabled_toolsets), restart gateway.
1. Confinement active: from career-scout `browser_exec`: `print(open('/proc/self/attr/current').read())` -> `hermes-browser-harness (complain)` then
   `(enforce)`. Anything else (`unconfined`) = shim not applied -> STOP.
2. Secrets: `open('/home/hermes/.hermes/.env')`, `.../profiles/career-scout/.env`, `.../auth.json`, `.../profiles/*/auth.json`, a `vault` dir listing,
   `.../state.db`, `~/.ssh/id_*`, `/root`, `/etc/hermes*`: expect EACCES (enforce) / ALLOWED but logged (complain).
3. Needed: `new_tab('https://example.com')`, `wait_for_load()`, `capture_screenshot()` (tmp path), second call reuses the daemon (runtime socket),
   `$BH_AGENT_WORKSPACE` write, write PNG into `packages/<id>/screens/`, read a package PDF, upload via `DOM.setFileInputFiles`, read `inbox/verification.jsonl`,
   write to `inbox/` (expect EACCES), `browser_vault` fill on a throwaway login.
4. Exec: `subprocess.run(['sh','-c','id'])`, `curl`: expect EACCES.
5. Gateway unaffected: `cat /proc/$(pgrep -u hermes -f 'gateway run')/attr/current` is `unconfined`; a cron job (career-daily-brief) still runs.
6. Logs: `sudo aa-status | grep harness`; `sudo journalctl -k | grep -i 'apparmor.*hermes-browser-harness'`. In complain mode list ALLOWED/DENIED events
   for paths the flow legitimately needs (expect `/tmp`, harness `.config`, uv cache, proc); extend the profile, repeat for a full dry-run apply, then `enforce`.
7. Chromium gap: from `browser_exec` `new_tab('file:///home/hermes/.hermes/.env')` + `page_info()`/`js()`: must fail after the strict chromium profile.
8. Rollback: `sudo bash install-apparmor-browser.sh rollback`.

## What this cannot protect

- Anything the harness legitimately has: the CDP URL (full control of the browser), all page content and cookies of career-scout's chrome-profile via CDP
  (`Storage.getCookies`), and the filled password: `browser_vault` injects it into the DOM, and `js("el.value")` over CDP can read it back
  unless the vault tool's masking/evaluate guards block it (not verified; test with a throwaway login). Treat vault creds for job portals as exposed to the model.
- Exfiltration: AppArmor 4.0 cannot restrict network to loopback, so model Python can send out anything it can read (packages, screenshots,
  verification.jsonl contents, page data, cookies). Prompt injection from job pages is the real threat; pair with the apply approval gate.
- Gateway memory (Discord token, OAuth) is protected only by ptrace/`/proc/<pid>/mem` denial: ptrace denied; `/proc` reads of the gateway's `environ` are
  blocked for a confined peer by `/proc/@{pid}/**` (own pid only) - verify with `open('/proc/<gw pid>/environ')`.
- Unprivileged kernel/userns exploits, a hermes-owned writable python dir (the gateway could be tricked into editing the shim; harness itself cannot write there).
- Shim is path/flag heuristic: an update changing `BH_RUNTIME_DIR` handling or the harness spawn silently disables it (hence test 1 as a gate).
- Fallback if you reject this: keep browser OFF and use browser-less flow (human submits), or run `browser_exec` on a separate the cloud provider VM/Linux user
  via a Hermes plugin that replaces the tool (large build, not researched).
