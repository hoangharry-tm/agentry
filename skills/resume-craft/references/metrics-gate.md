# Metrics gate

Every number on a resume, cover letter, short answer or LinkedIn draft must have a ledger row with status `confirmed`
or `measured`. Counts that are just facts (team size, number of bullets, dates) still go in the ledger once the operator
confirms them.

## Ledger: `/home/hermes/shared/career/docs/metrics_ledger.md` (owner: career-apps)
One table. Never delete rows: change the status and append a note with the date.

| ID | Where | Claim (as worded in master) | Status | the operator's note (how measured, scope, own vs team) | Evidence | Updated |
|---|---|---|---|---|---|---|

Statuses:
A non-usable status removes the **number** only. The work behind it stays: rewrite the line qualitatively (mechanism,
scope, hard part) unless the operator hasn't confirmed the work itself. Deleting claims wholesale is a failure, not caution.

- `unconfirmed`: in the master, not yet checked with the operator. **Not usable.**
- `confirmed`: the operator says it's real and gives one line on how it was measured, plus whether it was his own work or the
  team's. Usable as worded, or reworded within what he said.
- `estimate`: the operator says it's a rough recollection. Usable only with the wording he approved (e.g. "~4×"), never as a
  precise number.
- `retracted`: the operator says it's not real or not defensible. **Never use it.** Suggest a benchmark if possible.
- `benchmark-requested`: a career-portfolio card exists (card id in Evidence).
- `measured`: reproducible evidence exists in `shared/career/evidence/<ID>/`. Use the measured number and its own
  wording, which may differ from the master.
- `not-benchmarkable`: the code isn't accessible (e.g. a past employer's). Use a confirmed scale fact or a qualitative
  bullet instead.

## Asking the operator (one batch per package, at most 8 items)
Use `kanban_block` with numbered items. Make each one answerable with a letter plus a line:
```
Before I finalize the <company> resume I need these numbers checked (reply e.g. "1a: load test with k6, 50 VUs, my work").
1. M8 Medevi "50 → 1,800 req/s": (a) real, say how it was measured · (b) rough estimate · (c) not real / can't defend
2. M2 VNG "45 → 10 min on 700 Java files": (a) · (b) · (c). Also: did you write the Go concurrency part yourself?
```
When he answers: update the ledger rows, comment on the card, unblock, and continue. Answers in one package carry over
to all later packages, so never ask the same thing twice.

## Benchmark requests (career-apps → career-portfolio, sideways handoff)
For a `retracted` or `unconfirmed` number whose code the operator owns or can rebuild, create a card for `career-portfolio`:
- Title: `Benchmark M<ID>: <what>`
- Body: the claim and its resume context, what would be worth measuring (metric, baseline vs change), the repo/path or
  how to rebuild it, constraints (no employer-confidential code), and the definition of done: an evidence folder +
  resume-ready wording.
Set the ledger status to `benchmark-requested` with the card id. When the result card comes back, set `measured` (or
keep the bullet qualitative if the result is weak) and note the wording.

## Interview consistency
career-interview prepares the operator to explain every number on a submitted resume from the ledger note and evidence
folder. A number the operator can't explain in 2 minutes shouldn't be on the page.
