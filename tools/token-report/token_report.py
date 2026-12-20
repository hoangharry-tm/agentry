#!/usr/bin/env python3
"""Weekly token report over Hermes session DBs (read-only, stdlib only, no LLM).

Usage: token_report.py [--days N] [--json] [--home DIR] [--limit CHARS]
Scans <home>/state.db (default profile) and <home>/profiles/*/state.db.
Prints compact markdown (default <=1900 chars, a Discord message) or JSON.
Never prints message contents: only counts, names, sizes.
"""
import argparse, glob, json, os, sqlite3, sys, time
from collections import defaultdict


def connect(path):
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def find_dbs(home):
    dbs = []
    p = os.path.join(home, "state.db")
    if os.path.exists(p):
        dbs.append(("default", p))
    for p in sorted(glob.glob(os.path.join(home, "profiles", "*", "state.db"))):
        dbs.append((os.path.basename(os.path.dirname(p)), p))
    return dbs


def skill_target(args):
    try:
        a = json.loads(args) if isinstance(args, str) else (args or {})
    except ValueError:
        return None
    if not isinstance(a, dict):
        return None
    name = a.get("name") or "?"
    fp = a.get("file_path")
    return f"{name}/{fp}" if fp else str(name)


def collect(home, days, now=None):
    since = (now or time.time()) - days * 86400
    rows = defaultdict(lambda: dict(sessions=0, api_calls=0, input=0, cache_read=0, cache_write=0, output=0, models=defaultdict(int)))
    skills = defaultdict(lambda: [0, 0])  # target -> [views, chars]
    tools = defaultdict(lambda: [0, 0])   # tool -> [calls, result chars]
    compressions = 0
    for prof, path in find_dbs(home):
        try:
            c = connect(path)
        except sqlite3.Error:
            continue
        try:
            for src, model, pn, n, api, inp, cr, cw, out in c.execute(
                "SELECT source, model, profile_name, 1, api_call_count, input_tokens, cache_read_tokens,"
                " cache_write_tokens, output_tokens FROM sessions WHERE started_at >= ?", (since,)):
                r = rows[(pname := pn or prof, src or "?")]
                r["sessions"] += 1
                r["api_calls"] += api or 0
                r["input"] += inp or 0
                r["cache_read"] += cr or 0
                r["cache_write"] += cw or 0
                r["output"] += out or 0
                r["models"][model or "?"] += (inp or 0) + (cr or 0)
            # tool call -> name/args, from assistant messages in window
            calls = {}
            for sid, tc in c.execute(
                "SELECT m.session_id, m.tool_calls FROM messages m JOIN sessions s ON s.id=m.session_id"
                " WHERE s.started_at >= ? AND m.tool_calls IS NOT NULL", (since,)):
                try:
                    lst = json.loads(tc)
                except (ValueError, TypeError):
                    continue
                for call in lst if isinstance(lst, list) else []:
                    fn = call.get("function") or {}
                    calls[call.get("id") or call.get("call_id")] = (fn.get("name"), fn.get("arguments"))
            for tcid, tname, ln in c.execute(
                "SELECT m.tool_call_id, m.tool_name, LENGTH(m.content) FROM messages m JOIN sessions s ON s.id=m.session_id"
                " WHERE s.started_at >= ? AND m.role='tool'", (since,)):
                name = tname or (calls.get(tcid) or (None,))[0] or "?"
                tools[name][0] += 1
                tools[name][1] += ln or 0
                if name == "skill_view":
                    t = skill_target((calls.get(tcid) or (None, None))[1])
                    if t:
                        skills[t][0] += 1
                        skills[t][1] += ln or 0
            try:
                compressions += c.execute(
                    "SELECT COUNT(*) FROM messages m JOIN sessions s ON s.id=m.session_id"
                    " WHERE s.started_at >= ? AND m._compressed_summary = 1", (since,)).fetchone()[0]
            except sqlite3.Error:
                pass
        except sqlite3.Error as e:
            print(f"warn: {path}: {e}", file=sys.stderr)
        finally:
            c.close()
    out_rows = []
    for (prof, src), r in sorted(rows.items()):
        tin = r["input"] + r["cache_read"]
        out_rows.append(dict(
            profile=prof, source=src, sessions=r["sessions"], api_calls=r["api_calls"], input_total=tin,
            tokens_per_call=round(tin / r["api_calls"]) if r["api_calls"] else 0,
            cache_hit_pct=round(100 * r["cache_read"] / tin, 1) if tin else 0.0, output=r["output"],
            models=dict(sorted(r["models"].items(), key=lambda x: -x[1]))))
    return dict(
        days=days, rows=out_rows,
        skills=[dict(target=k, views=v[0], chars=v[1]) for k, v in sorted(skills.items(), key=lambda x: -x[1][1])[:10]],
        tools=[dict(tool=k, calls=v[0], chars=v[1]) for k, v in sorted(tools.items(), key=lambda x: -x[1][1])[:10]],
        compressions=compressions)


def k(n):
    n = float(n)
    for u, d in (("B", 1e9), ("M", 1e6), ("k", 1e3)):
        if n >= d:
            return f"{n / d:.1f}{u}"
    return str(int(n))


def markdown(d, limit=1900):
    rows = sorted(d["rows"], key=lambda r: -r["input_total"])
    tot_in = sum(r["input_total"] for r in rows)
    tot_calls = sum(r["api_calls"] for r in rows)
    head = [f"**Token report, last {d['days']}d**: {sum(r['sessions'] for r in rows)} sessions, {tot_calls} API calls, "
            f"{k(tot_in)} input, {k(sum(r['output'] for r in rows))} output, {d['compressions']} compressions"]
    tbl = ["`profile/source  sess calls in tok/call cache% out`"]
    for r in rows:
        tbl.append(f"`{(r['profile'] + '/' + r['source'])[:24]:24} {r['sessions']:>3} {r['api_calls']:>4} {k(r['input_total']):>6}"
                   f" {k(r['tokens_per_call']):>6} {r['cache_hit_pct']:>4.0f} {k(r['output']):>5}`")
    models = defaultdict(int)
    for r in rows:
        for m, v in r["models"].items():
            models[m] += v
    ml = ["Models (input): " + ", ".join(f"{m} {k(v)}" for m, v in sorted(models.items(), key=lambda x: -x[1])[:4])] if models else []
    sk = ["Top skill_view: " + "; ".join(f"{s['target'][:28]} x{s['views']} {k(s['chars'])}c" for s in d["skills"][:5])] if d["skills"] else []
    tl = ["Top tool results: " + "; ".join(f"{t['tool']} {k(t['chars'])}c/{t['calls']}" for t in d["tools"][:5])] if d["tools"] else []
    fixed = "\n".join(head + ml + sk + tl)
    out = fixed
    keep = []
    for line in tbl[1:]:
        cand = "\n".join(head + tbl[:1] + keep + [line] + ml + sk + tl)
        if len(cand) > limit:
            break
        keep.append(line)
    if len(tbl) > 1:
        out = "\n".join(head + tbl[:1] + keep + ml + sk + tl) if keep else fixed
    return out[:limit]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--home", default=os.path.expanduser("~/.hermes"))
    ap.add_argument("--limit", type=int, default=1900)
    a = ap.parse_args(argv)
    d = collect(a.home, a.days)
    print(json.dumps(d, indent=1) if a.json else markdown(d, a.limit))
    return 0


if __name__ == "__main__":
    sys.exit(main())
