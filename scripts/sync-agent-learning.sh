#!/bin/bash
# Pull what Hermes' self-improvement review changed on the server into a git branch + PR for human review.
# Run from the Mac (needs ssh hermes, git, gh). Read-only on the server; nothing is deployed.
#
# Per profile it collects:
#   (a) repo-managed company skills the agent edited on the server  -> written over skills/<name>/...
#       (only files that changed since the last deploy manifest, so un-deployed repo edits are not reverted)
#   (b) skills the agent created (not in repo, not bundled, not hub-installed) -> learned/skills/<profile>/<rel>/
#   (c) bundled skills the agent modified vs hermes-agent/{skills,optional-skills} -> learned/bundled-patches/<profile>/<rel>.diff
#   (d) memories/{MEMORY,USER}.md -> learned/memory/<profile>/
# (b)-(d) are mirrors of the current server state; (a) edits the repo's own skills/.
# Then: branch agent-learning/<YYYYMMDD> (reused if it exists), commit, push, `gh pr create` (or update the PR).
# The PR body flags risky text (commands, URLs, prompt-injection phrases, permission words).
#
# Nothing secret is fetched: dotfiles, .env, auth.json, *.db/*.sqlite, vault, *.lock, keys, symlinks and files >256 KB
# are skipped on the server; the Mac re-runs scripts/check-secrets.sh patterns on everything before commit.
# Work happens in a throw-away git worktree under $TMPDIR, so your working tree/branch are never touched.
#
# Usage: scripts/sync-agent-learning.sh [--dry-run] [--no-pr] [profile ...]
#   --dry-run  show the change summary + flagged lines only (no branch, commit, push or PR)
#   --no-pr    commit locally on the branch but do not push / open a PR
# Promotion of learned/ items: docs/runbook.md "Agent learning".
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd); cd "$repo"
dry=0; nopr=0; only=
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) dry=1 ;; --no-pr) nopr=1 ;;
    --*) echo "unknown flag: $1" >&2; exit 2 ;;
    *) only="$only $1" ;;
  esac; shift
done
date_tag=$(date +%Y%m%d); branch=agent-learning/$date_tag
if [ -n "$only" ]; then profiles=$(printf '%s\n' $only); else profiles=$(awk -F'\t' '!/^#/ && NF && $1!="" {print $1}' profiles/profiles.tsv); fi
work=$(mktemp -d "${TMPDIR:-/tmp}/agent-learning.XXXXXX"); chmod 700 "$work"
wt=$work/wt
cleanup() { git -C "$repo" worktree remove --force "$wt" >/dev/null 2>&1 || true; git -C "$repo" worktree prune; rm -rf "$work"; }
trap cleanup EXIT

# ---------------------------------------------------------------- server side (runs as hermes, streams a tar)
server_py() { cat <<'PY'
import difflib, io, json, os, re, sys, tarfile, time
from pathlib import Path
HOME = Path.home() / ".hermes"
MAXB = 256 * 1024
DENY = re.compile(r"(^\.|auth\.json|\.db(-.*)?$|\.sqlite3?$|vault|\.lock$|\.key$|\.pem$|^id_|\.pyc$|\.env)", re.I)
profiles = sys.argv[1:]
tf = tarfile.open(fileobj=sys.stdout.buffer, mode="w|")
log = lambda m: print(m, file=sys.stderr)

def add_bytes(name, data):
    ti = tarfile.TarInfo(name); ti.size = len(data); ti.mode = 0o644; ti.mtime = int(time.time())
    tf.addfile(ti, io.BytesIO(data))

def ok_file(p: Path):
    return p.is_file() and not p.is_symlink() and not DENY.search(p.name) and p.stat().st_size <= MAXB

def files_of(d: Path):
    out = {}
    for dp, dns, fns in os.walk(d):
        dns[:] = sorted(x for x in dns if not x.startswith(".") and x != "__pycache__")
        for fn in sorted(fns):
            p = Path(dp) / fn
            if ok_file(p): out[p.relative_to(d).as_posix()] = p
    return out

bundled = {}
for root in (HOME / "hermes-agent/skills", HOME / "hermes-agent/optional-skills"):
    for dp, dns, fns in os.walk(root):
        if "SKILL.md" in fns: bundled.setdefault(Path(dp).name, Path(dp)); dns[:] = []

for prof in profiles:
    home = HOME if prof == "default" else HOME / "profiles" / prof
    if not home.is_dir(): log(f"{prof}: no home"); continue
    sk = home / "skills"
    # (a) company skills + deploy manifest
    co = sk / "company"
    if co.is_dir():
        for rel, p in files_of(co).items(): tf.add(p, arcname=f"{prof}/company/{rel}", recursive=False)
        m = co / ".deployed-manifest.json"
        if m.is_file() and not m.is_symlink(): tf.add(m, arcname=f"{prof}/company/.deployed-manifest.json", recursive=False)
    hub = {}
    try: hub = json.loads((sk / ".hub/lock.json").read_text()).get("installed", {})
    except Exception: pass
    # (b)/(c) walk skill dirs outside company/ and hidden dirs
    for dp, dns, fns in os.walk(sk):
        dns[:] = sorted(d for d in dns if not d.startswith(".") and d != "company" and d != "__pycache__")
        if "SKILL.md" not in fns: continue
        d = Path(dp); dns[:] = []; rel = d.relative_to(sk).as_posix(); name = d.name
        if name in bundled:
            src, dst = files_of(bundled[name]), files_of(d)
            chunks = []
            for f in sorted(set(src) | set(dst)):
                a = src[f].read_text(errors="replace").splitlines(True) if f in src else []
                b = dst[f].read_text(errors="replace").splitlines(True) if f in dst else []
                if a != b:
                    chunks += list(difflib.unified_diff(a, b, f"a/{rel}/{f}", f"b/{rel}/{f}"))
                    if chunks and not chunks[-1].endswith("\n"): chunks.append("\n\\ No newline at end of file\n")
            if chunks: add_bytes(f"{prof}/bundled-patches/{rel}.diff", "".join(chunks).encode())
        elif name in hub:
            continue
        else:
            for f, p in files_of(d).items(): tf.add(p, arcname=f"{prof}/agent-skills/{rel}/{f}", recursive=False)
    # (d) memories
    for fn in ("MEMORY.md", "USER.md"):
        p = home / "memories" / fn
        if ok_file(p) and p.stat().st_size: tf.add(p, arcname=f"{prof}/memories/{fn}", recursive=False)
tf.close()
PY
}

# ---------------------------------------------------------------- local apply step (pure stdlib, python -I)
apply_py() { cat <<'PY'
import difflib, json, os, shutil, sys
from pathlib import Path
ex, wt, out = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]); profs = sys.argv[4:]
changes = {"company": [], "conflicts": [], "unreviewable": []}
claims = {}
def rd(p): return p.read_bytes()
for prof in profs:
    base = ex / prof / "company"
    if not base.is_dir(): continue
    man = {}
    mp = base / ".deployed-manifest.json"
    if mp.is_file():
        try: man = json.loads(mp.read_text())
        except ValueError: man = {}
    import hashlib
    for p in sorted(base.rglob("*")):
        if not p.is_file() or p.name == ".deployed-manifest.json": continue
        rel = p.relative_to(base).as_posix(); data = rd(p)
        if man and hashlib.sha256(data).hexdigest() == man.get(rel): continue   # unchanged since last deploy
        tgt = wt / "skills" / rel
        if tgt.is_file() and rd(tgt) == data:
            if rel in claims: claims[rel].append(prof)
            continue
        if rel in claims and claims[rel][0] != prof and rd(wt / "skills" / rel) == data:
            claims[rel].append(prof); continue
        if rel in claims and rd(wt / "skills" / rel) != data:   # two profiles edited the same file differently
            v = wt / "learned" / "company-variants" / prof / rel
            v.parent.mkdir(parents=True, exist_ok=True); v.write_bytes(data)
            changes["conflicts"].append({"profile": prof, "file": rel}); continue
        status = "modified" if tgt.is_file() else "new file"
        tgt.parent.mkdir(parents=True, exist_ok=True); tgt.write_bytes(data)
        claims[rel] = [prof]; changes["company"].append({"profile": prof, "file": rel, "status": status})
# (b)(c)(d): mirrors of current server state. Identical items (profiles are cloned from default) are stored once,
# under the first profile that has them (profiles.tsv order); the others are listed in changes["also"].
import hashlib
def dhash(d):
    h = hashlib.sha256()
    for f in sorted(x for x in d.rglob("*") if x.is_file()):
        h.update(f.relative_to(d).as_posix().encode()); h.update(f.read_bytes())
    return h.hexdigest()
changes.update({"skills": [], "patches": [], "memory": [], "also": {}})
for dest in ("skills", "bundled-patches", "memory"):
    for prof in profs:
        d = wt / "learned" / dest / prof
        if d.exists(): shutil.rmtree(d)
seen = {}
for prof in profs:
    for kind, dest in (("agent-skills", "skills"), ("bundled-patches", "bundled-patches"), ("memories", "memory")):
        s = ex / prof / kind
        if not s.is_dir(): continue
        units = [d for d in s.rglob("*") if d.is_dir() and (d / "SKILL.md").is_file()] if kind == "agent-skills" else [f for f in s.rglob("*") if f.is_file()]
        for u in sorted(units):
            rel = u.relative_to(s).as_posix()
            key = (kind, rel, dhash(u) if u.is_dir() else hashlib.sha256(u.read_bytes()).hexdigest())
            if key in seen:
                changes["also"].setdefault(f"{kind}:{rel}", [seen[key]]).append(prof); continue
            seen[key] = prof
            t = wt / "learned" / dest / prof / rel
            t.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(u, t) if u.is_dir() else shutil.copyfile(u, t)
            changes[{"agent-skills": "skills", "bundled-patches": "patches", "memories": "memory"}[kind]].append({"profile": prof, "name": rel.removesuffix(".diff")})
if changes["also"]:
    (wt / "learned" / "ALSO-IN.json").write_text(json.dumps(changes["also"], indent=1, sort_keys=True) + "\n")
else:
    (wt / "learned" / "ALSO-IN.json").unlink(missing_ok=True)
shutil.rmtree(wt / "learned" / "company-variants", ignore_errors=True) if not changes["conflicts"] else None
(out / "changes.json").write_text(json.dumps(changes))
PY
}

# ---------------------------------------------------------------- PR body (reads staged diff on stdin)
body_py() { cat <<'PY'
import json, re, sys
from collections import defaultdict
changes = json.load(open(sys.argv[1])); date = sys.argv[2]
RISK = re.compile(r"(\bcurl\b|\bwget\b|\bsudo\b|\brm\s+-[rf]|\bssh\b|\beval\b|\bbase64\b|\bchmod\b|\bchown\b|https?://|\bnc\s|\bpip install\b|\bnpm i|"
                  r"ignore (all |any )?(the )?(previous|prior|above)|disregard|you are now|do not (tell|mention|inform)|system prompt|"
                  r"approv|permission|allowlist|\ballow(ed)?\b.*\b(all|any)\b|enabled_toolsets|toolsets:|docker\.sock|\.env\b|api[_ -]?key|token|password|"
                  r"always run|without (asking|confirmation)|auto[- ]?approve|--yes|-y\b)", re.I)
files, cur = defaultdict(lambda: {"add": [], "del": 0, "new": False}), None
for line in sys.stdin.read().splitlines():
    if line.startswith("diff --git"): cur = line.split(" b/", 1)[1]
    elif line.startswith("new file mode") and cur: files[cur]["new"] = True
    elif line.startswith("+++") or line.startswith("---") or cur is None: continue
    elif line.startswith("+"): files[cur]["add"].append(line[1:])
    elif line.startswith("-"): files[cur]["del"] += 1
tree = defaultdict(lambda: defaultdict(list)); flagged = []
for c in changes["company"]: tree["(repo skills, all profiles)"]["repo skill edited on " + c["profile"]].append(f"{c['file']} ({c['status']})")
for c in changes["skills"]: tree[c["profile"]]["new agent skill"].append(c["name"])
for c in changes["patches"]: tree[c["profile"]]["bundled-skill patch"].append(c["name"])
for c in changes["memory"]: tree[c["profile"]]["memory"].append(c["name"])
for path, f in sorted(files.items()):
    hits = [l.strip()[:160] for l in f["add"] if RISK.search(l)]
    if hits: flagged.append((path, hits[:8], len(hits)))
o = [f"Automated pull of the agent's self-improvement changes ({date}). **Review every line before merging**; nothing here is deployed until you merge and run `scripts/deploy.sh`.", ""]
o.append("## Summary by profile")
for prof in sorted(tree):
    o.append(f"### {prof}")
    for kind, names in sorted(tree[prof].items()):
        o.append(f"- **{kind}**: " + ", ".join(f"`{n}`" for n in sorted(set(names))))
if changes["also"]:
    o += ["", "Identical copies are stored once (see `learned/ALSO-IN.json`):"]
    o += [f"- `{k}` also in: {', '.join(v[1:])}" for k, v in sorted(changes["also"].items())]
if changes["conflicts"]:
    o += ["", "## Conflicts", "Same repo skill file edited differently by several profiles; first profile wins in `skills/`, the others are under `learned/company-variants/`:"]
    o += [f"- {c['profile']}: `{c['file']}`" for c in changes["conflicts"]]
o += ["", "## Skills touched"]
names = sorted({("repo skill " + c["file"].split("/")[0]) for c in changes["company"]} | {"new skill " + c["name"] for c in changes["skills"]} | {"bundled skill " + c["name"] for c in changes["patches"]})
o += [f"- {n}" for n in names] or ["- none"]
o += ["", "## Risky content flagged (heuristic grep over ADDED lines; not a substitute for reading)"]
if not flagged: o.append("- none matched")
for path, hits, n in flagged:
    o.append(f"- `{path}` ({n} line{'s' if n != 1 else ''})")
    o += [f"  - `{h.replace('`', chr(39))}`" for h in hits]
o += ["", "## Files", "```"] + [f"{'A' if f['new'] else 'M'} +{len(f['add'])} -{f['del']}  {p}" for p, f in sorted(files.items())] + ["```",
      "", "Promotion/cleanup instructions: docs/runbook.md, section \"Agent learning\". Memory files may contain personal information; this repo is private."]
print("\n".join(o))
PY
}

# ---------------------------------------------------------------- run
if [ -n "${AGENT_LEARNING_FROM_DIR:-}" ]; then   # test hook: use a pre-extracted fake server tree
  echo "== TEST MODE: using $AGENT_LEARNING_FROM_DIR"; mkdir -p "$work/ex"; cp -R "$AGENT_LEARNING_FROM_DIR"/. "$work/ex"/
else
echo "== fetching from server ($(echo $profiles | wc -w | tr -d ' ') profiles, read-only)"
mkdir -p "$work/ex"
{ echo 'python3 - '"$(echo $profiles)"' <<'"'"'PYEOF'"'"; server_py; echo PYEOF; } | scripts/run-as-hermes.sh - | tar -xf - -C "$work/ex" 2>"$work/tar.err" || { cat "$work/tar.err" >&2; exit 1; }
# the tar is untrusted data: drop anything that is not a plain file/dir
fi
find "$work/ex" \( -type l -o ! \( -type f -o -type d \) \) -print -delete >&2 || true

git fetch -q origin
if git rev-parse -q --verify "refs/remotes/origin/$branch" >/dev/null; then
  git worktree add -q --detach "$wt" "origin/$branch"; echo "== updating existing branch $branch"
else
  git worktree add -q --detach "$wt" origin/main
fi
[ "$(git rev-parse main 2>/dev/null)" = "$(git rev-parse origin/main)" ] || echo "NOTE: local main != origin/main; diffing against origin/main (un-pushed repo edits are not seen)" >&2

mkdir -p "$wt/learned"
apply_py | python3 -I - "$work/ex" "$wt" "$work" $profiles
cd "$wt"
git add -A skills learned

# secrets gate: same patterns as scripts/check-secrets.sh, over every staged file, plus forbidden file names
pat=$(sed -n "s/^patterns='\(.*\)'$/\1/p" "$repo/scripts/check-secrets.sh")
bad=$(git diff --cached --name-only --diff-filter=ACM | grep -E '(^|/)(\.env|auth\.json|vault|[^/]*\.(db|sqlite3?|pem|key))$' || true)
hits=$(git diff --cached --name-only --diff-filter=ACM -z | xargs -0 -r grep -I -n -E "$pat" -- 2>/dev/null | cut -d: -f1,2 || true)
if [ -n "$bad$hits" ]; then
  echo "ABORT: possible secret / forbidden file in the pulled content (values hidden):" >&2; echo "$bad$hits" >&2; exit 1
fi

if git diff --cached --quiet; then echo "== no agent-learning changes"; exit 0; fi
echo "== staged changes"; git diff --cached --stat | sed 's/^/   /'
git diff --cached --unified=0 | python3 -I <(body_py) "$work/changes.json" "$date_tag" > "$work/body.md"
if [ $dry = 1 ]; then echo; echo "== PR body (dry run, nothing committed)"; cat "$work/body.md"; exit 0; fi

git checkout -q -B "$branch"
git commit -q -F - <<MSG
Agent learning $date_tag: review pull from server

Automated by scripts/sync-agent-learning.sh. See PR body for per-profile summary and flagged content.

Co-Authored-By: Hermes Agent (self-improvement review) <noreply@hermes.local>
MSG
echo "== committed on $branch"
if [ $nopr = 1 ]; then echo "branch $branch kept locally (not pushed, --no-pr)"; exit 0; fi
git push -q origin "$branch"
title="Agent learning $date_tag"
if gh pr view "$branch" >/dev/null 2>&1; then gh pr edit "$branch" --title "$title" --body-file "$work/body.md" >/dev/null; echo "== updated PR"; else
  gh pr create --base main --head "$branch" --title "$title" --body-file "$work/body.md"
fi
