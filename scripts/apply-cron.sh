#!/bin/bash
# Install cron jobs declared in cron/jobs.json (prompts in cron/prompts/) on the server.
# Idempotent: each job is removed by name and recreated, so the repo is the source of truth.
# Usage: scripts/apply-cron.sh [--dry-run]
set -euo pipefail
cd "$(dirname "$0")/.."
gen() {
  python3 - <<'P'
import json, shlex, pathlib
jobs = json.loads(pathlib.Path("cron/jobs.json").read_text())
print("set -euo pipefail")
print("exec 9>~/.hermes/.apply-cron.lock; flock 9  # serialize concurrent installs")
for j in jobs:
    h = f"hermes -p {shlex.quote(j['profile'])} cron"
    no_agent = bool(j.get("no_agent"))
    prompt = "" if no_agent else pathlib.Path("cron/prompts", j["prompt"]).read_text().strip()
    print(f"echo '== {j['profile']} / {j['name']}'")
    # Host-side scripts (monitor_script, no-agent script, extra_scripts) ship to the owning profile's scripts dir.
    home = "$HOME/.hermes" if j["profile"] == "default" else f"$HOME/.hermes/profiles/{j['profile']}"
    ship = []
    for key in ("monitor_script", "script"):
        if j.get(key):
            ship.append(j[key])
    ship += j.get("extra_scripts", [])
    for sname in dict.fromkeys(ship):
        import base64
        body = base64.b64encode(pathlib.Path("cron/scripts", sname).read_bytes()).decode()
        print(f"mkdir -p {home}/scripts && echo {body} | base64 -d > {home}/scripts/{sname} "
              f"&& chmod 750 {home}/scripts/{sname}")
    # Remove every existing job with this name by ID (name lookup refuses ambiguous duplicates).
    awk = "'/^ +[0-9a-f]+ \\[/ {id=$1} $1==\"Name:\" && $2==n {print id}'"
    print(f"for id in $({h} list --all 2>/dev/null | awk -v n={shlex.quote(j['name'])} {awk}); do "
          f"{h} remove \"$id\" >/dev/null; done")
    args = [h, "create", shlex.quote(j["schedule"])] + ([shlex.quote(prompt)] if prompt else []) + [
            "--name", shlex.quote(j["name"]), "--deliver", shlex.quote(j["deliver"]),
            "--timezone", "America/Toronto", "--no-wrap-response"]
    if j.get("failure_deliver"):
        args += ["--failure-deliver", shlex.quote(j["failure_deliver"])]
    for s in j.get("skills", []):
        args += ["--skill", shlex.quote(s)]
    if no_agent:
        args += ["--no-agent", "--script", shlex.quote(j["script"])]
        if j.get("interpreter"):
            args += ["--interpreter", shlex.quote(j["interpreter"])]
    if j.get("monitor_script"):
        args += ["--monitor-script", shlex.quote(j["monitor_script"])]
    if j.get("continuity"):
        args += ["--continuity"]
    if j.get("paused"):
        args += ["--paused", "--paused-reason", shlex.quote(j.get("paused_reason", "paused in repo"))]
    print(" ".join(args) + " | tail -1")
P
}
if [ "${1:-}" = "--dry-run" ]; then gen | cut -c1-220; exit 0; fi
gen | scripts/run-as-hermes.sh -
