# careerdb command cheat-sheet

```sh
careerdb company upsert --name "Stripe" --ats-type greenhouse --ats-slug stripe --careers-url URL --tier 1
careerdb company upsert --name "Stripe" --target-status targeting --priority 1 --industry Fintech \
    --location "Toronto" --tags payments,infra --why-interested "one line"
careerdb company list --target-status targeting             # or --target-status none (untriaged)
careerdb contact update 3 --keep-in-touch-days 14           # 0 = never remind, "" = default by warmth
echo '[{"id":3,"fields":{"stage":"replied","tags_add":["warm-intro"]}}]' | careerdb contact bulk-update --json-file -
echo '[{"id":1,"fields":{"target_status":"paused","priority":3}}]' | careerdb company bulk-update --json-file -
# bulk-update: max 500 items, all-or-nothing, fields validated like update (+ tags_add/tags_remove), one event per
# changed record with "bulk": true. --json returns {"ok":true,"changed":N,"before":[...]}; `before` is a re-playable undo body.
careerdb job add --company "Stripe" --title "Software Engineer Intern" --url URL --location "NYC" \
    --remote hybrid --source greenhouse-api --ats-job-id 123 --deadline 2026-12-15 \
    --fit-score 82 --fit-reason "one line why" --requirements "short text"
careerdb job update 7 --fit-score 90 --notes "..."          # also --package-path, --team, --deadline ...
careerdb job status 7 shortlisted --note "why"
careerdb job list --status new --min-fit 70 --since 2026-11-01 --limit 20
careerdb job show 7                                         # includes jd_text, apply_url, company_contacts
careerdb job list --with-contacts --min-fit 70               # `contacts` = people the operator knows at the company
careerdb company contacts "Stripe"                          # warm paths for one company
careerdb job add --company "Acme" --title "Intern" --url POSTING_URL --source linkedin-manual \
    --apply-url PORTAL_URL --jd-text-file jd.txt             # JD from a file or `-` (stdin); --jd-text "..." also works
careerdb job link 7 3 --relation referrer                   # link contact 3 to job 7

careerdb contact add --name "Ada Lovelace" --company Stripe --type alumni --source-url URL --how-found "team page" \
    --tags ml,alumni --next-action "intro email" --next-action-date 2026-11-25
careerdb contact update 3 --stage contacted --warmth warm
careerdb contact show 3                                     # includes the contact's links
careerdb contact link 5 3 --kind introduced_by --note "Ada introduced me to Raj by email"   # 5 was introduced by 3
careerdb contact link 5 9 --kind reports_to                 # 5 reports to 9 (kinds: introduced_by knows former_colleague referred_by reports_to classmate)
careerdb contact import-quip /home/hermes/shared/career/imports/quip/*.pdf --dry-run   # then without --dry-run
careerdb contact link 3 8 --kind former_colleague --source URL
careerdb contact links 5                                    # list; fix a mistake with: contact unlink 5 3 --kind introduced_by
careerdb contact import-linkedin Connections.csv [--dry-run]   # the operator's LinkedIn export; idempotent (tag linkedin-1st)
careerdb contact list --due            # next action due today or earlier
careerdb contact list --stage replied --type alumni --company Stripe --tag ml

careerdb interaction add --contact 3 --channel email --direction out --summary "Sent intro" \
    --stage contacted --next-action "follow up" --next-action-date 2026-11-29   # also --job, --outcome, --transcript-path
careerdb draft add --contact 3 --kind email --subject "..." --body "..."
careerdb draft list --status draft
careerdb draft status 4 approved       # only after the operator approves
careerdb draft edit 4 --body-file - --expected-body-sha256 <hash from draft show> [--dry-run]   # fix a body in place

careerdb today [--json]                # daily digest
careerdb events --by operator-dashboard --since 24h   # what the operator changed in the dashboard (audit log, newest first)
careerdb export jobs --out /home/hermes/shared/career/jobs.csv
careerdb sql "SELECT status, COUNT(*) n FROM jobs GROUP BY status"     # read-only
```
Tables for `sql`/`export`: companies, jobs, contacts, interactions, drafts, job_contacts, contact_links, events.

