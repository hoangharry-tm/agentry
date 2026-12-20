#!/bin/bash
# Pre-commit guard: refuse to commit anything that looks like a secret.
# Install: ln -sf ../../scripts/check-secrets.sh .git/hooks/pre-commit
set -euo pipefail
patterns='(DISCORD_BOT_TOKEN|OPENROUTER_API_KEY|FIRECRAWL_API_KEY|GITHUB_TOKEN|_API_KEY|_SECRET)=[^[:space:]]{8,}|sk-[A-Za-z0-9_-]{20,}|sk-or-v1-[A-Za-z0-9]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|[MN][A-Za-z0-9_-]{23,25}\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{27,}|-----BEGIN [A-Z ]*PRIVATE KEY-----'
hits=$(git diff --cached --name-only --diff-filter=ACM -z | xargs -0 -r grep -I -n -E "$patterns" -- 2>/dev/null || true)
if [ -n "$hits" ]; then
  echo "check-secrets: possible secret in staged files (values hidden):" >&2
  echo "$hits" | cut -d: -f1,2 >&2
  exit 1
fi
