#!/usr/bin/env bash
# DRAFT, NOT INSTALLED: see docs/browser-confinement.md status note.
# Install the browser-harness confinement (docs/browser-confinement.md). Run ON THE SERVER as root:
#   scp -r server/apparmor/hermes-browser-harness server/install-apparmor-browser.sh hermes:/tmp/   (or scripts/run-server-script.sh)
#   sudo bash install-apparmor-browser.sh complain   # default: load in complain mode + create hardlink + shim
#   sudo bash install-apparmor-browser.sh enforce    # after a clean complain-mode soak
#   sudo bash install-apparmor-browser.sh rollback   # remove shim, unload profile (hardlink kept harmlessly)
# Idempotent. Does not touch the gateway, config or hermes-chromium.
set -euo pipefail
mode="${1:-complain}"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
prof_src="$here/apparmor/hermes-browser-harness"; [ -f "$prof_src" ] || prof_src="$here/hermes-browser-harness"
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }

pydir=$(ls -d /home/hermes/.hermes/tools/python-*/ | sort -V | tail -1); pydir=${pydir%/}
real="$pydir/bin/python3.14"; link="$pydir/bin/python3.14-harness"
[ -x "$real" ] || { echo "no $real" >&2; exit 1; }
site="$(ls -d "$pydir"/lib/python3.14/site-packages 2>/dev/null | head -1)"; [ -n "$site" ] || { echo "no site-packages" >&2; exit 1; }
shim="$site/sitecustomize.py"

case "$mode" in
rollback)
  [ -f "$shim" ] && grep -q hermes-browser-harness-shim "$shim" && rm -f "$shim" && echo "shim removed"
  apparmor_parser -R /etc/apparmor.d/hermes-browser-harness 2>/dev/null || true
  rm -f /etc/apparmor.d/hermes-browser-harness; echo "rolled back (restart nothing: next browser_exec uses plain python)"; exit 0;;
complain|enforce) ;;
*) echo "usage: $0 complain|enforce|rollback" >&2; exit 2;;
esac

# 1. profile
install -m644 -o root -g root "$prof_src" /etc/apparmor.d/hermes-browser-harness
if [ "$mode" = enforce ]; then sed -i 's/flags=(complain)/flags=()/' /etc/apparmor.d/hermes-browser-harness
else sed -i 's/flags=()/flags=(complain)/' /etc/apparmor.d/hermes-browser-harness; fi
apparmor_parser -r /etc/apparmor.d/hermes-browser-harness
echo "profile loaded ($mode)"

# 2. hardlink of the interpreter (same dir so sys.prefix detection works); refreshed if python was upgraded
if [ ! "$real" -ef "$link" ]; then ln -f "$real" "$link"; echo "hardlink $link"; fi

# 3. shim: ONLY the browser-harness process (env BH_RUNTIME_DIR set by namespace_harness_dirs, non-isolated -I flag
#    unset) re-execs through the hardlink. Gateway/cron/hermes CLI never match. Fail-open is deliberate (else
#    browser breaks on python update); the test plan checks the confined state explicitly.
cat > "$shim" <<'PY'
# hermes-browser-harness-shim
import os, sys
if (os.environ.get("BH_RUNTIME_DIR") and not sys.flags.isolated
        and not sys.executable.endswith("-harness") and os.path.exists(sys.executable + "-harness")):
    try:
        _t = sys.executable + "-harness"
        os.execv(_t, [_t] + sys.orig_argv[1:])
    except OSError:
        pass
PY
chmod 644 "$shim"; echo "shim $shim"
aa-status | grep -q hermes-browser-harness && echo "OK: profile active"
echo "Next: run the test plan in docs/browser-confinement.md, soak in complain mode, then '$0 enforce'."
