#!/usr/bin/env bash
# Reusable full-page screenshot set: pages x widths (1440, 390) x themes (dark, light).
# Usage: devtools/specs/shots.sh <base-url> <out-dir> [page ...]
#   default pages: / /jobs /jobs/1 /contacts/1 /ops   (files: <page>-<width>-<theme>.png, "/" is named "overview")
# Needs the demo running (see design/WAVE7.md). Uses its own named playwright session (SESSION env, default wave-a).
set -u
BASE="${1:?base url}"; OUT="${2:?output dir}"; shift 2
PAGES=("$@"); [ ${#PAGES[@]} -eq 0 ] && PAGES=(/ /jobs /jobs/1 /contacts/1 /ops)
mkdir -p "$OUT"; OUT="$(cd "$OUT" && pwd)"
cd "$(dirname "$0")/.."
export PATH=/opt/homebrew/bin:$PATH
S="${SESSION:-wave-a}"
pw() { node_modules/.bin/playwright-cli -s="$S" "$@"; }
pw open "$BASE/" >/dev/null 2>&1
for w in 1440 390; do
  h=900; [ "$w" = 390 ] && h=844
  pw resize "$w" "$h" >/dev/null 2>&1
  for th in dark light; do
    for p in "${PAGES[@]}"; do
      name=$([ "$p" = "/" ] && echo overview || echo "${p#/}" | tr '/?=&' '----')
      sep='?'; case "$p" in *\?*) sep='&';; esac
      pw goto "$BASE$p${sep}theme=$th" >/dev/null 2>&1
      sleep 1
      pw screenshot --full-page --filename="$OUT/$name-$w-$th.png" >/dev/null 2>&1 && echo "ok   $name-$w-$th" || echo "FAIL $name-$w-$th"
    done
  done
done
pw close >/dev/null 2>&1
