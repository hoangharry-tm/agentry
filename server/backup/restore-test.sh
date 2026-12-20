#!/bin/bash
# Monthly: restore the latest snapshot to a temp dir, PRAGMA integrity_check every restored db,
# confirm career.db reads, post the result (ok or FAIL) to #system.
set -uo pipefail
# shellcheck source=common.sh
. "$(dirname "$(readlink -f "$0")")/common.sh"
umask 077
exec 9>"$STATE/lock"; flock -w 3600 9
T=$(mktemp -d "$STATE/rtest.XXXXXX"); trap 'rm -rf "$T"' EXIT
fail() { log "FAIL: $1"; write_status last_restore_test_ok=0 last_restore_test="$(date +%s)"; notify "[backup] monthly restore test FAILED: $1"; exit 1; }

snap=$(restic snapshots --latest 1 --json 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin)[-1]["short_id"])') || fail "cannot read snapshots"
restic restore latest --target "$T" >/dev/null 2>"$T/err" || fail "restic restore error: $(tail -c 200 "$T/err" | tr '\n' ' ')"
out=$(python3 - "$T$STATE/stage" <<'PY'
import os, sqlite3, sys
root = sys.argv[1]
n = bad = 0
career = False
for d, _, fs in os.walk(root):
    for f in fs:
        if not f.endswith((".db", ".sqlite", ".sqlite3")):
            continue
        p = os.path.join(d, f)
        n += 1
        try:
            c = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
            r = c.execute("PRAGMA integrity_check").fetchall()
            if r != [("ok",)]:
                raise RuntimeError(r[:3])
            if f == "career.db":
                c.execute("select count(*) from sqlite_master").fetchone()
                career = True
            c.close()
        except Exception as e:
            bad += 1
            print(f"BAD {p}: {e}", file=sys.stderr)
print(f"{n} {bad} {int(career)}")
PY
) || true
read -r n bad career <<<"$out"
[ -n "${n:-}" ] || fail "integrity script crashed"
[ "$n" -gt 0 ] || fail "snapshot $snap contained no databases"
[ "$bad" = 0 ] || fail "snapshot $snap: $bad of $n dbs failed integrity_check"
[ "$career" = 1 ] || fail "snapshot $snap: career.db missing from restore"
write_status last_restore_test_ok=1 last_restore_test="$(date +%s)"
log "restore test ok: snapshot $snap, $n dbs integrity ok"
notify "[backup] monthly restore test OK: snapshot $snap restored, $n databases pass integrity_check, career.db readable."
