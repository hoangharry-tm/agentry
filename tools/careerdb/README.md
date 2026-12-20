# careerdb

Small, stdlib-only (Python 3.12+) CLI that lets Hermes career agents read and write the shared
internship-search database without raw SQL. Files: `careerdb.py`, `careerdb` (sh wrapper),
`schema.sql` (migration 1), `migrations/` (later numbered `.sql` files), `tests/`.

## Install

Copy/deploy this directory to the server and symlink the wrapper onto PATH:

```sh
ln -s /path/to/tools/careerdb/careerdb ~/.local/bin/careerdb
careerdb init            # creates $CAREERDB_DIR/career.db (default /home/hermes/shared/career/db)
```

Environment: `CAREERDB_DIR` (DB directory), `HERMES_PROFILE` (actor name written to the audit log).
Flags on every command: `--json`, `--actor NAME`, `--dir PATH`.

## Design choices

- **One DB (`career.db`), not jobs.db + crm.db.** Jobs, contacts, interactions, drafts and `job_contacts`
  reference each other with real foreign keys, and `today` joins across them. Two files would lose
  FK integrity, make "contacts at companies I am applying to" a cross-DB attach, and double the backup/WAL
  handling. Access control is not a reason to split: every career agent needs both.
- **WAL + `busy_timeout=30s`**; every write runs in `BEGIN IMMEDIATE` so concurrent agents queue instead of failing.
- **Migrations**: `schema.sql` is version 1 (idempotent); `migrations/NNN_*.sql` run in order after it.
  `PRAGMA user_version` tracks progress. Applied automatically on every command (and by `init`/`migrate`).
- **Enums validated in Python**, not by CHECK constraints, so errors list the allowed values and new values do
  not require table rebuilds. (`fit_score` 0-100 is also a CHECK.) Input is case/dash-insensitive (`call-booked`).
- **Never delete**: no delete commands exist; use statuses (`skipped`, `closed`, `dormant`, `discarded`).
- **Audit**: every mutation appends to `events` (actor, entity, id, action, JSON detail with old/new values).
  Triggers make `events` reject UPDATE/DELETE. Duplicate-detected adds and failed commands log nothing.
- **Dedupe**: job `url` is UNIQUE and so is `dedupe_key = company_id|normalized title|normalized location|ats_job_id`
  (lowercased, punctuation stripped). `job add` on a duplicate exits 0 with `"duplicate": true` and the existing id.
  Also a duplicate: same company and same posting id (Greenhouse `gh_jid`/`/jobs/<id>`, Lever/Ashby UUID, Workday req id, or `ats_job_id`) under a different URL.
  Contacts dedupe on email, LinkedIn URL, or name+company.
- **Job description storage**: `jobs.jd_text` column (migration 3), not files. The dashboard only sees the DB directory
  (not `/home/hermes/shared/career/jds`), the JD then rides along in DB backups/restic snapshots and `job show`,
  and there is no path to keep in sync. `job list` omits it (large). Cap 100k chars (dashboard form: 20k).
  `jobs.apply_url` is separate from `url` because `url` must stay the unique posting link (LinkedIn) while the
  application happens on another site.
- Known `source` values (free text, not validated): greenhouse-api, lever, ashby, workday, simplify, canada-list,
  linkedin-alert, linkedin-manual.
- **LinkedIn import**: finds the header row after the "Notes:" preamble, matches existing contacts by LinkedIn URL
  (https/host/`www.`/case/trailing-slash insensitive), then email, then name+company. New contacts: warm, stage
  identified, tag `linkedin-1st`, how_found `linkedin-connection`, notes `Connected on LinkedIn: <date>`. Existing
  ones only get company/title (when LinkedIn has one) and the tag; stage/warmth/notes are never touched. Whole import
  is one transaction; `--dry-run` rolls it back.
- Timestamps are UTC ISO strings; dates are `YYYY-MM-DD`. `contacts.last_touch_at` is an extra column.

## Commands

```sh
careerdb company upsert --name "Stripe" --ats-type greenhouse --ats-slug stripe --careers-url https://stripe.com/jobs --tier 1
careerdb company list [--tier 1] [--target-status targeting|none]
careerdb company upsert --name "Stripe" --target-status targeting --priority 1 --industry Fintech --location Toronto \
    --tags payments,infra --why-interested "payments infra, strong alumni network"
careerdb contact update 3 --keep-in-touch-days 14     # empty = default by warmth (hot 14, warm 30, cold 60); 0 = never remind
# Bulk (one transaction, all-or-nothing, max 500; same validation as update; tags_add/tags_remove supported;
# one events row per changed record with "bulk": true). `before` in the --json result replays as an undo body.
echo '[{"id": 3, "fields": {"stage": "replied", "tags_add": ["intro"]}}]' | careerdb contact bulk-update --json-file - --json
echo '[{"id": 1, "fields": {"target_status": "paused"}}]' | careerdb company bulk-update --json-file - --json

careerdb job add --company Stripe --title "Software Engineer Intern" --url https://boards.greenhouse.io/stripe/jobs/123 \
    --location "Remote, US" --remote remote --source greenhouse-api --ats-job-id 123 --deadline 2026-12-15 \
    --fit-score 82 --fit-reason "ML infra team, matches Python/Go"
careerdb job update 7 --fit-score 90 --notes "referrer found"
careerdb job status 7 shortlisted --note "the operator approved in Discord"
careerdb job list --status new,shortlisted --min-fit 70 --since 2026-11-01 --limit 20
careerdb job show 7
careerdb job link 7 3 --relation referrer
careerdb job list --with-contacts --min-fit 70    # adds `contacts`: people I know at the job's company; --source linkedin-manual filters
careerdb company contacts Stripe                  # who I know there (same company, or same domain/email domain)

# Form schemas captured by the operator's Chrome extension (field labels/options only, never values; newest 10 kept per job)
careerdb form-snapshot show 7                     # latest snapshot: url_origin, captured_at, fields[{label,name,id,type,required,options,section}]
careerdb form-snapshot show 7 --all               # list snapshots
echo '[{"label":"First name","type":"text","required":true}]' | careerdb form-snapshot add 7 --origin https://boards.example.com --fields-file -   # the dashboard does this (actor operator-extension)

# Manual intake (the operator pasted a job he found on LinkedIn): url = posting (dedupe key), apply-url = external portal
careerdb job add --company "Acme" --title "Backend Intern" --url https://www.linkedin.com/jobs/view/123 \
    --source linkedin-manual --apply-url https://acme.wd1.example.com/apply/9 --jd-text-file jd.txt   # or --jd-text-file - for stdin

# LinkedIn data export (Settings > Data privacy > Get a copy of your data > Connections)
careerdb contact import-linkedin ~/Connections.csv --dry-run --actor operator
careerdb contact import-linkedin ~/Connections.csv --actor operator
# Same export, activity METADATA only (no message/invite text is stored): one linkedin interaction per contact,
# day and direction; tags li-messaged / li-invite-sent / li-invite-received / li-endorsed-them / li-endorsed-me;
# last_touch_at only moves forward; warmth only rises (two-way thread: hot if last <= 365 days, else warm).
# Pending invitations to/from people not yet in the CRM create cold contacts (how_found linkedin-invitation).
careerdb contact import-linkedin-activity --messages messages.csv --invitations Invitations.csv \
    --endorsements-given Endorsement_Given_Info.csv --endorsements-received Endorsement_Received_Info.csv --dry-run

careerdb contact add --name "Ada Lovelace" --company Stripe --type alumni --school MIT --email ada@stripe.com \
    --source-url https://stripe.com/team --how-found "team page" --tags ml,alumni --next-action "intro email" --next-action-date 2026-11-25
careerdb contact update 3 --stage contacted --warmth warm
careerdb contact show 3
careerdb contact list --due                      # next_action_date <= today
careerdb contact list --stage replied --type alumni --company Stripe --tag ml

careerdb interaction add --contact 3 --job 7 --channel email --direction out --summary "Sent intro" \
    --stage contacted --next-action "follow up" --next-action-date 2026-11-29
careerdb draft add --contact 3 --kind email --subject "Quick question" --body "Hi Ada, ..."
careerdb draft list --status draft
careerdb draft status 4 approved                 # draft|approved|sent|discarded
careerdb draft show 4                            # includes body_sha256
careerdb draft edit 4 --body-file new.txt --expected-body-sha256 <body_sha256> [--dry-run]   # status=draft only; --body-file - reads stdin

careerdb today                                   # markdown digest; add --json for JSON
careerdb events --by operator-dashboard --since 24h  # audit log, newest first (--entity, --entity-id, --limit)
careerdb export jobs --out /home/hermes/shared/career/jobs.csv
careerdb sql "SELECT status, COUNT(*) n FROM jobs GROUP BY status"
```

Run `careerdb <command> --help` for all flags. Allowed values:

| field | values |
|---|---|
| ats_type | greenhouse lever ashby workday other |
| remote | remote hybrid onsite unknown |
| job status | new shortlisted apply package_ready ready_to_submit awaiting_approval(legacy) applied needs_manual interviewing offer rejected closed skipped |
| contact type | alumni recruiter hr hiring_manager engineer professor other |
| warmth | cold warm hot |
| stage | identified contacted replied call_booked call_done referral_asked referred dormant |
| channel | email call linkedin coffee_chat event other |
| direction | out in |
| company target_status | researching targeting applying interviewing paused not_a_fit (empty = untriaged); priority 1-3 |
| keep-in-touch days | 0-3650 (empty = default by warmth; 0 = never remind) |
| draft kind / status | email linkedin thank_you other / draft approved sent discarded |

## Output and errors

Default output is a human table (lists) or `key: value` lines (single records). `--json` prints one JSON
document. Errors go to stderr as `error: <how to fix>` (with `--json`: `{"error": "..."}` on stdout), exit code 1.
Argparse usage errors exit 2.

`today` sections: job counts by status; new jobs with fit >= 70 created since yesterday (`--min-fit`);
contacts whose next action is due (excluding dormant); drafts pending review; jobs awaiting approval;
deadlines in the next 7 days for jobs not yet applied/closed. `--date YYYY-MM-DD` overrides "today".

`sql` opens the DB with `mode=ro` and `query_only`, accepts only SELECT/WITH, and runs a single statement
(default `--limit 200`).

## Tests

```sh
python3 -m pytest -q        # from this directory; needs pytest only for tests, not for the tool
```

## Known limitations

- `export` is CSV only. No concurrent-schema-change protection beyond idempotent migrations.
- Status transitions are not enforced (any valid status can follow any other); the lifecycle lives in the skill.
- Warm-path counts use the same company (or domain); "Stripe" and "Stripe, Inc." are different companies.
- Company names match exactly (case-insensitive); "Stripe" and "Stripe, Inc." would be two companies.
- `job list --since` filters on `created_at`, not `posted_at`. `contact list --due` uses the server's local date,
  `today` too (the server is UTC).
