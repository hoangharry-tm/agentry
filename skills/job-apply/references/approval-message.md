# Approval message and mailbox poller

## Approval message
Write `/home/hermes/shared/career/outbox/career-approvals/<UTC ts>.md` (the career-exec courier posts it to #approvals):
```
READY TO SUBMIT job <id> - <Company> - <Title>
Link: <apply_url>
Package: <package path>   Plan: <package>/fill_plan.json (<sha12>)
Resume: <filename>   [Cover letter: <filename>]
Answers:
- <label> -> <value>        (one line each; stored answers marked (stored); low confidence marked (check))
Unanswered (you must answer these yourself): <list or none>
Notes: <notes or none>
Open the link and use the Career Ops extension or the dashboard Copy buttons, then submit yourself, then reply `submitted <id>`
```

## Mailbox poller (optional)
The Gmail poller (docs/mailbox.md) stays useful for LinkedIn job-alert emails. Its portal verification-code part
(`inbox/verification.jsonl`) is OPTIONAL and unused by this flow: agents never sign up or log in to portals. Disabled/future:
vault logins, browser filling, screenshots, auto-submit.
