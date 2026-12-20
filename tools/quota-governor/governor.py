#!/usr/bin/env python3
"""Quota governor: keep Hermes on ChatGPT Plus and shed lower tiers to OpenRouter as quota runs low.

Runs on the server as `hermes` (systemd user timer). Each tick it reads the Codex 5h/weekly usage,
picks a level (0 = all Plus, 1 = workers shed, 2 = managers shed too) with hysteresis, and makes each
profile's model/delegation/auxiliary keys match tiers.json. It owns those keys: drift (e.g. after a deploy)
is corrected on the next tick. Level changes are posted to #system via `hermes send`.

Usage: governor.py [--dry-run] [--status] [--force-level N|auto]
"""
import argparse
import fcntl
import json
import pathlib
import subprocess
import sys
from datetime import datetime, timezone

import yaml
from concurrent.futures import ThreadPoolExecutor

HERE = pathlib.Path(__file__).resolve().parent
HERMES_HOME = pathlib.Path.home() / ".hermes"
STATE_DIR = HERMES_HOME / "company" / "state"
STATE = STATE_DIR / "quota-governor.json"
LOG = HERMES_HOME / "logs" / "quota-governor.log"
HERMES = str(pathlib.Path.home() / ".local" / "bin" / "hermes")


def log(msg):
    line = f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} {msg}"
    print(line)
    with LOG.open("a") as f:
        f.write(line + "\n")


def run(*args, timeout=120):
    return subprocess.run([HERMES, *args], capture_output=True, text=True, timeout=timeout)


def fetch_usage():
    """Return (session_used, weekly_used, details, session_resets_at ISO or None) in percent, or None if unavailable."""
    r = run("usage", "--provider", "openai-codex", "--json")
    if r.returncode != 0:
        return None
    data = json.loads(r.stdout)
    used = {w["label"].lower(): float(w["used_percent"]) for w in data.get("windows", [])}
    if "session" not in used or "weekly" not in used:
        return None
    resets = None
    for w in data.get("windows", []):
        if w["label"].lower() == "session":
            resets = w.get("resets_at")
    return used["session"], used["weekly"], data.get("details") or [], resets


def raw_level(s, w, thresholds, minus=0):
    """Highest level whose session OR weekly threshold (minus hysteresis) is reached."""
    for lvl in (2, 1):
        t = thresholds[str(lvl)]
        if s >= t["session"] - minus or w >= t["weekly"] - minus:
            return lvl
    return 0


def parse_ts(v):
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def burn_state(policy, s, resets_at, history, now):
    """Return (rate %/h, projected %, new_history). history = [{"ts","session","resets_at"}] of earlier
    readings. Readings from a previous window (session dropped, or reset time moved) are discarded.
    rate is measured from the oldest kept reading to now; None when there is not enough data."""
    cfg = policy.get("burn") or {}
    keep = []
    for h in history or []:
        t0 = parse_ts(h.get("ts"))
        if t0 is None or t0 > now or (now - t0).total_seconds() > cfg.get("window_minutes", 60) * 60:
            continue
        if h.get("session", 0) > s + 1:  # usage fell: window reset
            keep = []
            continue
        r_old, r_new = parse_ts(h.get("resets_at")), parse_ts(resets_at)
        if r_old and r_new and abs((r_new - r_old).total_seconds()) > 600:  # different 5h window
            keep = []
            continue
        keep.append(h)
    new_hist = keep + [{"ts": now.isoformat(timespec="seconds"), "session": s, "resets_at": resets_at}]
    reset = parse_ts(resets_at)
    if not keep or reset is None:
        return None, None, new_hist
    t0 = parse_ts(keep[0]["ts"])
    span_h = (now - t0).total_seconds() / 3600
    if span_h * 60 < cfg.get("min_span_minutes", 15):
        return None, None, new_hist
    rate = max(0.0, (s - keep[0]["session"]) / span_h)
    hours_left = max(0.0, (reset - now).total_seconds() / 3600)
    return rate, s + rate * hours_left, new_hist


def burn_floor(policy, s, projected):
    """Minimum level demanded by the projection (0 if disabled/unknown)."""
    cfg = policy.get("burn")
    if not cfg or projected is None:
        return 0
    for lvl in (2, 1):
        c = cfg["levels"][str(lvl)]
        if projected >= c["projected"] and s >= c["session_min"]:
            return lvl
    return 0


def next_level(current, s, w, policy, projected=None):
    """Escalate immediately; de-escalate only once usage is `hysteresis` points below a threshold.
    `projected` (end-of-window session % at the current burn rate) can raise the floor (burn_floor) and
    holds the current level until projected < burn.release_below."""
    base = raw_level(s, w, policy["thresholds"])
    target = max(base, burn_floor(policy, s, projected))
    if target >= current:
        return target
    held = max(target, min(current, raw_level(s, w, policy["thresholds"], policy["hysteresis"])))
    cfg = policy.get("burn")
    if cfg and projected is not None and projected >= cfg["release_below"]:
        gate = 2 if s >= cfg["levels"]["2"]["session_min"] else 1 if s >= cfg["levels"]["1"]["session_min"] else 0
        held = max(held, min(current, gate))
    return held


def desired(policy, tier, level):
    """Config keys this tier should have at this level. Worker routes become advanced-delegation
    model_map options (shed levels override single routes)."""
    t = policy["tiers"][tier]
    want, routes = {}, {}
    for layer in ["plus", "shed1", "shed2"][: level + 1]:
        for key, val in t[layer].items():
            if key == "routes":
                routes.update(val)
            elif key == "aux":
                # provider+model only; never base_url (it would override the provider, see tiers.json _doc)
                for task in policy.get("aux_tasks", []):
                    want[f"auxiliary.{task}.provider"], want[f"auxiliary.{task}.model"] = val
            else:
                want[key] = val
    if routes:
        want["delegation.backend"] = "model_map"
        want["delegation.backends.model_map.options"] = [
            {"name": name, "description": policy["route_descriptions"][name],
             "provider": routes[name][0], "model": routes[name][1], "reasoning_effort": routes[name][2]}
            for name in policy["route_order"]]
        want["delegation.backends.model_map.default"] = policy["route_default"]
    return want


def config_path(profile):
    return HERMES_HOME / "config.yaml" if profile == "default" else HERMES_HOME / "profiles" / profile / "config.yaml"


def current_value(cfg, dotted):
    node = cfg
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def reconcile(policy, level, dry_run):
    def one(item):
        profile, tier = item
        changed = []
        path = config_path(profile)
        if not path.exists():
            log(f"skip {profile}: no config.yaml")
            return changed
        cfg = yaml.safe_load(path.read_text()) or {}
        for key, val in desired(policy, tier, level).items():
            if current_value(cfg, key) == val:
                continue
            changed.append(f"{profile}:{key}={val}")
            if not dry_run:
                raw = json.dumps(val) if isinstance(val, (list, dict)) else str(val)
                r = run("-p", profile, "config", "set", key, raw)
                if r.returncode != 0:
                    log(f"ERROR set {profile} {key}: {r.stderr.strip()[:200]}")
        return changed

    # Profiles have separate config files; each `hermes config set` costs ~5 s, so run profiles in parallel.
    with ThreadPoolExecutor(max_workers=4) as pool:
        return [c for part in pool.map(one, policy["profiles"].items()) for c in part]


def notify(policy, text):
    r = run("send", "--to", policy["notify"], text, timeout=60)
    if r.returncode != 0:
        log(f"notify failed: {r.stderr.strip()[:200]}")


LEVEL_TEXT = {
    0: "all tiers on ChatGPT Plus",
    1: "L3 workers + side tasks (compression/titles/review) moved to OpenRouter; managers + execs on Plus",
    2: "L3 workers, side tasks + L2 managers on OpenRouter; only HQ/execs on Plus",
}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="show what would change, change nothing")
    ap.add_argument("--status", action="store_true", help="print state and usage, change nothing")
    ap.add_argument("--force-level", help="pin a level (0/1/2) or 'auto' to release the pin")
    args = ap.parse_args()

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    lock = open(STATE_DIR / "quota-governor.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("another governor run is in progress")
        return 0

    policy = json.loads((HERE / "tiers.json").read_text())
    state = json.loads(STATE.read_text()) if STATE.exists() else {"level": 0, "pinned": None}

    if args.force_level is not None:
        state["pinned"] = None if args.force_level == "auto" else int(args.force_level)

    usage = fetch_usage()
    if args.status:
        print(json.dumps({"state": state, "usage": usage}, indent=2))
        return 0

    old = state["level"]
    now = datetime.now(timezone.utc)
    rate = projected = None
    history = state.get("history", [])
    if usage:
        rate, projected, history = burn_state(policy, usage[0], usage[3], history, now)
    if state.get("pinned") is not None:
        new = state["pinned"]
    elif usage is None:
        log("usage unavailable; keeping level %d" % old)
        new = old
    else:
        new = next_level(old, usage[0], usage[1], policy, projected)

    changed = reconcile(policy, new, args.dry_run)
    s, w = (usage[0], usage[1]) if usage else (None, None)
    burn_txt = "" if rate is None else f" rate={rate:.1f}%/h projected={projected:.0f}%"
    burn_hit = (usage is not None and new > raw_level(s, w, policy["thresholds"])
                and burn_floor(policy, s, projected) >= new)
    if changed or new != old:
        log(f"level {old}->{new} session={s} weekly={w}{burn_txt}{' burn-triggered' if burn_hit else ''} changes={changed}{' (dry-run)' if args.dry_run else ''}")
    if args.dry_run:
        return 0

    if new != old:
        pin = " (pinned manually)" if state.get("pinned") is not None else ""
        why = (f" Burn-triggered: session {s}% rising {rate:.0f}%/h projects to {projected:.0f}% "
               "before the 5h window resets.") if burn_hit and new > old else ""
        notify(policy, f"⚖️ Quota governor: level {old} → {new}{pin}: {LEVEL_TEXT[new]}. "
                       f"Plus usage: session {s}%, weekly {w}%.{why}")
    if usage and w is not None and w >= policy["suggest_banked_reset_at_weekly"] and not state.get("reset_suggested"):
        banked = [d for d in usage[2] if "banked" in d.lower()]
        if banked:
            notify(policy, f"⚠️ Weekly Plus quota at {w}%. {banked[0]}. Activate one only if a big task is waiting "
                           "(I won't do it automatically).")
            state["reset_suggested"] = True
    if w is not None and w < 50:
        state["reset_suggested"] = False

    state["level"] = new
    state["last_run"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    state["last_usage"] = {"session": s, "weekly": w}
    if usage:
        state["history"] = history
    STATE.write_text(json.dumps(state, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
