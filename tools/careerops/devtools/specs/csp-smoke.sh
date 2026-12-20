#!/usr/bin/env bash
# CSP smoke: load every page in a real browser and fail on any CSP violation or JS error in the console.
# Usage: devtools/specs/csp-smoke.sh [base-url]     (default http://127.0.0.1:8787; start the demo first, see design/WAVE6.md)
set -u
BASE="${1:-http://127.0.0.1:8787}"
cd "$(dirname "$0")/.."
export PATH=/opt/homebrew/bin:$PATH
pw() { node_modules/.bin/playwright-cli -s=csp-smoke "$@"; }
fail=0
pw open "$BASE/" >/dev/null 2>&1
for p in / /contacts /contacts/1 /jobs /jobs/1 /ops /activity /companies /search?q=a /graph; do
  pw goto "$BASE$p" >/dev/null 2>&1
  sleep 1
  out=$(pw console 2>&1)
  # ignore favicon 404s and pages that do not exist yet
  bad=$(printf '%s\n' "$out" | grep -iE "Content Security Policy|securitypolicyviolation|Refused to|Uncaught|TypeError|SyntaxError" || true)
  if [ -n "$bad" ]; then echo "FAIL $p"; echo "$bad"; fail=1; else echo "ok   $p"; fi
done
pw close >/dev/null 2>&1
exit $fail
