# careerdb lifecycles and allowed values

## Job status lifecycle
`new` (scout found it) -> `shortlisted` (worth a look) -> `apply` (the operator says apply) -> `package_ready`
(career-apps finished resume/package, set `--package-path`) -> `awaiting_approval` (form filled, waiting for
the operator; scout stops before submit) -> `applied` (only after the operator approved and submission confirmed)
-> `interviewing` -> `offer`.
Side exits: `needs_manual` (CAPTCHA/error: give the operator the link), `rejected`, `closed` (posting gone),
`skipped` (not a fit).

## Contact stage lifecycle
`identified` -> `contacted` -> `replied` -> `call_booked` -> `call_done` -> `referral_asked` -> `referred`;
`dormant` when cadence (day 0, +4, +10) is exhausted. Always log a touch with `interaction add` (it updates
last touch) and set the next action date.

## Company target_status lifecycle
Empty (untriaged) -> `researching` (looking, no decision) -> `targeting` (wants it; find warm contacts, watch jobs)
-> `applying` (at least one application in flight) -> `interviewing`. Side exits: `paused` (revisit later),
`not_a_fit` (decided no; say why in `--notes`). `--priority` 1 = high, 2, 3 = low. `company list --target-status X`
(or `none` for untriaged).

## Keep-in-touch cadence
`contacts.keep_in_touch_days`: empty = default by warmth (hot 14, warm 30, cold 60), `0` = never remind,
otherwise 1-3650. Next due = last touch + cadence; identified/never-touched contacts have no due date.

## Allowed values
- company target_status: researching targeting applying interviewing paused not_a_fit; priority 1-3; tags: comma list
- contact keep-in-touch-days: whole number 0-3650 (empty = default by warmth)
- job status: new shortlisted apply package_ready awaiting_approval applied needs_manual interviewing offer rejected closed skipped
- contact type: alumni recruiter hr hiring_manager engineer professor other; warmth: cold warm hot
- channel: email call linkedin coffee_chat event other; direction: out in
- draft kind: email linkedin thank_you other; draft status: draft approved sent discarded
- ats-type: greenhouse lever ashby workday other; remote: remote hybrid onsite unknown
- job source (free text): greenhouse-api lever ashby workday simplify canada-list linkedin-alert linkedin-manual
- dates: YYYY-MM-DD; fit-score: 0-100

