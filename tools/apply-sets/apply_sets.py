#!/usr/bin/env python3
"""Diff-based profile configurator, run on the server as `hermes` by scripts/deploy.sh.

Each `hermes` CLI call costs ~5 s (fresh interpreter), so instead of re-setting every key on every deploy
this reads the profile's config.yaml / .env / profile.yaml directly and only shells out for what differs.
Changes still go through `hermes config set` / `hermes profile describe` / `hermes skills install`, so Hermes
keeps validating them. Secret values are never printed.

Usage: apply_sets.py PROFILE --repo DIR [--description TEXT]
  DIR is an extracted copy of the repo's profiles/ folder.
"""
import argparse
import os
import pathlib
import re
import subprocess
import sys

import yaml

HOME = pathlib.Path.home() / ".hermes"
HERMES = str(pathlib.Path.home() / ".local" / "bin" / "hermes")
SHARED_KEYS = ("OPENROUTER_API_KEY", "FIRECRAWL_API_KEY")  # copied from the default profile's .env
calls = 0


def hermes(profile, *args):
    global calls
    calls += 1
    cmd = [HERMES] + ([] if profile == "default" else ["-p", profile]) + list(args)
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        print(f"  ERROR {' '.join(args[:3])}: {(r.stderr or r.stdout).strip()[-300:]}")
    return r


def read_sets(path):
    """`key = value` lines -> list of (key, raw value)."""
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, _, val = line.partition(" = ")
        out.append((key.strip(), val.strip()))
    return out


def read_env_sets(path):
    """`KEY=VALUE` lines (non-secret .env entries) -> list of (key, value)."""
    if not path.exists():
        return []
    return [tuple(l.split("=", 1)) for l in path.read_text().splitlines()
            if l.strip() and not l.lstrip().startswith("#") and "=" in l]


def parse(raw):
    """Interpret a value the way it will be stored (JSON/YAML scalars and lists); fall back to the string."""
    try:
        return yaml.safe_load(raw)
    except yaml.YAMLError:
        return raw


def lookup(cfg, dotted):
    node = cfg
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def same(current, raw):
    want = parse(raw)
    if current == want:
        return True
    # Numbers/bools stored as strings (or vice versa) — compare textual forms before re-setting.
    return current is not None and not isinstance(current, (dict, list)) and str(current) == str(want)


def apply_config(profile, home, sets):
    cfg = yaml.safe_load((home / "config.yaml").read_text()) or {}
    # Later layers override earlier ones (shared -> profile). Collapse duplicates first, or an override would be
    # compared against the stale pre-run cfg and skipped (bug seen 2026-11-25 with background_review).
    sets = list(dict(sets).items())
    for key, raw in sets:
        if not same(lookup(cfg, key), raw):
            if hermes(profile, "config", "set", key, raw).returncode == 0:
                print(f"  set {key}")


def env_lines(path):
    return path.read_text().splitlines() if path.exists() else []


def write_env(path, lines):
    tmp = path.with_name(path.name + ".new")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, path)


def apply_env(profile, home, env_sets):
    path = home / ".env"
    lines = env_lines(path)
    changed = []

    def put(key, line):
        nonlocal lines
        existing = [l for l in lines if l.startswith(key + "=")]
        if existing == [line]:
            return
        lines = [l for l in lines if not l.startswith(key + "=")] + [line]
        changed.append(key)

    for key, raw in env_sets:
        put(key, f"{key}={raw}")
    if profile != "default":
        default_env = {l.split("=", 1)[0]: l for l in env_lines(HOME / ".env") if re.match(r"^[A-Z_]+=.", l)}
        for key in SHARED_KEYS:
            mine = [l for l in lines if l.startswith(key + "=") and len(l) > len(key) + 1]
            if key in default_env and not mine:
                put(key, default_env[key])
    if changed:
        write_env(path, lines)
        for key in changed:
            print(f"  env {key}")


def has_key(home, key):
    return any(re.match(rf"^{key}=.", l) for l in env_lines(home / ".env"))


def apply_description(profile, home, text):
    meta = home / "profile.yaml"
    current = (yaml.safe_load(meta.read_text()) or {}).get("description") if meta.exists() else None
    if current != text:
        hermes(profile, "profile", "describe", profile, "--text", text)
        print("  description")


def apply_skills(profile, home, skills_file):
    if not skills_file.exists():
        return
    for line in skills_file.read_text().splitlines():
        ident = line.strip()
        if not ident or ident.startswith("#"):
            continue
        name = ident.rsplit("/", 1)[-1]
        if any(p.is_dir() for p in (home / "skills").glob(f"**/{name}")):
            continue
        hermes(profile, "skills", "install", ident, "--yes")
        print(f"  skill {ident}")


def read_names(path):
    """One catalog name per line, `#` comments allowed."""
    if not path.exists():
        return []
    return [l.split("#", 1)[0].strip() for l in path.read_text().splitlines() if l.split("#", 1)[0].strip()]


def apply_plugins(profile, home, names):
    """Install missing catalog plugins (pinned SHA, enabled) and enable installed-but-disabled ones."""
    for name in names:
        if not (home / "plugins" / name).is_dir():
            r = hermes(profile, "plugins", "install", name, "--enable", "--yes-deps")
            if r.returncode == 0:
                print(f"  plugin {name}")
            continue
        cfg = yaml.safe_load((home / "config.yaml").read_text()) or {}
        if name not in (lookup(cfg, "plugins.enabled") or []):
            if hermes(profile, "plugins", "enable", name).returncode == 0:
                print(f"  plugin {name} (enabled)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("profile")
    ap.add_argument("--repo", required=True, type=pathlib.Path)
    ap.add_argument("--description")
    a = ap.parse_args()
    home = HOME if a.profile == "default" else HOME / "profiles" / a.profile
    shared, own = a.repo / "_shared", a.repo / a.profile

    if a.description:
        apply_description(a.profile, home, a.description)
    apply_env(a.profile, home, read_env_sets(shared / "env.sets"))
    apply_skills(a.profile, home, own / "skills.txt")
    apply_plugins(a.profile, home, read_names(shared / "plugins.txt") + read_names(own / "plugins.txt"))
    sets = read_sets(shared / "config.sets") + read_sets(own / "config.sets")
    if has_key(home, "OPENROUTER_API_KEY"):
        sets += read_sets(shared / "openrouter.sets") + read_sets(own / "openrouter.sets")
    else:
        print("  (no OPENROUTER_API_KEY yet: skipped OpenRouter settings)")
    apply_config(a.profile, home, sets)
    print(f"  ({calls} hermes call{'s' if calls != 1 else ''})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
