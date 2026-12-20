#!/usr/bin/env python3
"""Drift-aware sync of the repo's skills/ into <profile>/skills/company/ (called by scripts/deploy.sh).

Hermes' self-improvement review edits skills in place, so a blind `rm -rf company && cp -r` destroys
those edits. Instead we keep <company>/.deployed-manifest.json = {relpath: sha256} of what the last
deploy wrote, and per top-level skill directory:

  drift file = present on the server, differs from the manifest AND differs from the repo version
               (new files the agent added also count; a server file that already equals the repo
               is not drift, so merging an agent-learning PR and deploying it just works)
  skill with drift  -> NOT touched, "DRIFT: <profile> <file> - run scripts/sync-agent-learning.sh"
                       (unless --force-skills: overwritten, the old copy is backed up)
  skill without drift -> replaced by the repo version if it differs
  no manifest yet (first deploy) -> overwrite as before, after backing up the old company/ dir

Pure stdlib, no hermes CLI calls. Usage: sync_company_skills.py <profile> <repo_skills> <company_dir>
[--force-skills] [--backup-dir DIR]
"""
import argparse, hashlib, json, os, shutil, sys, tarfile, time
from pathlib import Path

MANIFEST = ".deployed-manifest.json"


def walk(root: Path) -> dict:
    out = {}
    if not root.is_dir():
        return out
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d != "__pycache__"]
        for fn in fns:
            p = Path(dp) / fn
            rel = p.relative_to(root).as_posix()
            if rel == MANIFEST or fn.endswith(".pyc") or p.is_symlink():
                continue
            out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def skill_of(rel: str) -> str:
    return rel.split("/", 1)[0] if "/" in rel else ""  # "" = loose files at the company root


def backup(company: Path, profile: str, backup_dir: Path, skills=None):
    if not company.is_dir():
        return None
    backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    dest = backup_dir / f"skills-company.{profile}.{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{os.getpid()}.tar.gz"
    with tarfile.open(dest, "w:gz") as tf:
        for child in sorted(company.iterdir()):
            if skills is None or child.name in skills:
                tf.add(child, arcname=f"company/{child.name}")
    os.chmod(dest, 0o600)
    return dest


def sync(profile, repo, company, force=False, backup_dir=None):
    """Returns dict(drift=[(skill, rel)], synced=[skill], first=bool). Mutates company/."""
    repo_h, cur_h = walk(repo), walk(company)
    mpath = company / MANIFEST
    man = None
    if mpath.is_file():
        try:
            man = json.loads(mpath.read_text())
        except ValueError:
            man = None
    res = {"drift": [], "synced": [], "first": man is None, "backup": None}
    skills = {skill_of(r) for r in (*repo_h, *cur_h, *(man or {}))}
    skills.discard("")
    new_man = {}
    if man is None:
        # first deploy with this mechanism: overwrite as before, but keep a copy of anything that differs
        if any(cur_h.get(r) != repo_h.get(r) for r in {*repo_h, *cur_h}) and cur_h and backup_dir:
            res["backup"] = backup(company, profile, backup_dir)
        man = {}
    for sk in sorted(skills):
        pre = sk + "/"
        r = {k: v for k, v in repo_h.items() if k.startswith(pre)}
        c = {k: v for k, v in cur_h.items() if k.startswith(pre)}
        m = {k: v for k, v in man.items() if k.startswith(pre)}
        if res["first"]:
            drift = []
        else:
            drift = sorted(k for k, v in c.items() if v != m.get(k) and v != r.get(k))
        if drift and not force:
            res["drift"] += [(sk, k) for k in drift]
            new_man.update(m)  # keep the old baseline so the drift is still seen next time
            continue
        if drift and force and backup_dir:
            res["backup"] = backup(company, profile, backup_dir, {sk})
        if c != r:
            shutil.rmtree(company / sk, ignore_errors=True)
            if r:
                shutil.copytree(repo / sk, company / sk, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            res["synced"].append(sk)
        new_man.update(r)
    # loose files at the company root (e.g. DESCRIPTION.md)
    for rel, h in repo_h.items():
        if "/" not in rel:
            if cur_h.get(rel) != h:
                company.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(repo / rel, company / rel)
            new_man[rel] = h
    company.mkdir(parents=True, exist_ok=True)
    if new_man != (json.loads(mpath.read_text()) if mpath.is_file() and not res["first"] else None):
        tmp = company / (MANIFEST + ".tmp")
        tmp.write_text(json.dumps(new_man, indent=1, sort_keys=True) + "\n")
        os.replace(tmp, mpath)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("profile"); ap.add_argument("repo"); ap.add_argument("company")
    ap.add_argument("--force-skills", action="store_true")
    ap.add_argument("--backup-dir")
    a = ap.parse_args()
    res = sync(a.profile, Path(a.repo), Path(a.company), a.force_skills, Path(a.backup_dir) if a.backup_dir else None)
    for sk, rel in res["drift"]:
        print(f"  DRIFT: {a.profile} skills/company/{rel} — run scripts/sync-agent-learning.sh")
    if res["backup"]:
        print(f"  skills/company backup: {res['backup']}")
    if res["synced"]:
        print(f"  skills/company synced ({', '.join(res['synced'])}{'; first run, manifest written' if res['first'] else ''})")
    elif res["first"]:
        print("  skills/company manifest written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
