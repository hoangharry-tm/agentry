---
name: portfolio-strategy
description: the operator's portfolio direction and how to choose, scope and evaluate projects. Covers the ZeroTrust.sh flagship, the public Hermes-ops project, and new projects that solve a real production problem taken from engineering blogs. Includes a selection rubric, a project brief template and a pre-finish checklist. Used by career-portfolio (owner), career-exec (judging) and career-apps (resume linkage).
---

# portfolio-strategy

## the operator's direction (decided 2026-11-25)
- **Thesis:** each resume project shows a *real, hard problem* that production teams face, reproduced faithfully at
  small scale and solved well, with measured results. The message to a hiring manager: "he solved our problem in
  miniature, so he can solve it at our scale". Depth and a bit of novelty beat breadth. No generic projects (todo apps,
  clones, tutorial CRUD, toy demos with no problem behind them).
- **Domain:** software engineering (backend, distributed systems, data/infra, performance, developer tooling, applied
  AI systems). **Not cybersecurity**, with one exception: ZeroTrust.sh. Source problems from any industry (big tech,
  fintech, banking, finance, health, e-commerce, logistics).
- **Flagship: ZeroTrust.sh** (github.com/owner/ZeroTrust.sh). the operator's own Go SAST + LLM-triage tool. Build it
  into a complete, polished product: an OWASP Benchmark (Java) scorecard vs Semgrep/CodeQL (precision/recall/F1),
  scan time and peak memory on public Java codebases (≥ 5 runs), LLM cost per KLOC, a GitHub Action with SARIF output,
  a diff-only PR mode, docs and a write-up. Its measurements replace unverified resume numbers (ledger M1–M3), so link
  each result to its ledger ID.
- **Public Hermes ops:** a sanitized open-source release plus write-up of how the operator runs a multi-agent system safely on a
  small server (quota governor, diff-based deploys, rootless sandboxes, backups with restore tests, tailnet-only
  access). All personal data, IDs and secrets removed. the operator approves every public step.
- **Resume only, no portfolio work:** Medevi, Bravo (private employer code). **Skip:** Volzen, QuantLab, Biomarker, Æthel.
  the operator's other repos are personal fun projects: don't plan work on them.

## Current public-footprint decisions (2026-11-28)
- **GitHub profile README** was rewritten and published by the operator (golden example: skill `public-writing` →
  `examples/profile-readme.md`). Propose changes as diffs against it; don't restart from scratch.
- **ZeroTrust.sh is not linked from the profile yet**, only an unlinked "Currently building" bullet. It gets a
  full Featured section, a link and a pin when it launches: roadmap milestones 1–3 done, first-click problems fixed
  (`go install` module-path mismatch, Quickstart missing `--db-url`, README/report contradiction, no test CI),
  and the VNG relationship question answered by the operator.
- **Pins:** only strong repos. Don't recommend pinning Æthel, kanso, the scraper or the to-do app.
- **Site claims:** ZeroTrust's `site/` shows unbacked stats (e.g. "42 rules, zero false positives"); treat the site as
  untrusted marketing to be fixed in roadmap week 8, never as a source of facts.

## The agreed bank: `/home/hermes/shared/career/docs/project_bank.md`
the operator agreed to 10 new projects (P1–P10), plus the flagships ZeroTrust.sh (F1) and Hermes ops (F2), and their order, on
2026-11-25. That file is the authoritative backlog: each entry has its problem, constraint, build, measurements, resume line
and **source links** (tagged primary/secondary/verify). You own it.
- Keep statuses and the dated `Log` current. Only one new project is `active` at a time, besides ZeroTrust.sh.
- Before a project starts, write its full brief (template below) into `handoffs/` and link it from its entry. Re-read and
  check its sources first. Fix `[verify]` links or mark them dead.
- Propose additions or re-ranking (with sources and rubric scores) to the operator. Never silently reorder or drop a project.
- Weekly, in your digest, report: the active project's milestone status, the next project, and any new problem-bank row
  ≥ 22/25 that would beat a backlog entry.

## Choosing a new project
1. **Find the problem in a real source:** an engineering-blog post, postmortem, paper or talk from a production company,
   from `docs/problem_bank.md` (fed by the techblog cron) or your own research. Read the full post. Cite it.
2. **Identify the constraint that makes it hard:** scale, tail latency, consistency under failure, cost, data skew,
   concurrency, backpressure, schema evolution, cold start, and so on. If the problem is only hard at a scale the operator can't
   simulate, pick another or reproduce the constraint synthetically (a load generator, fault injection, a skewed dataset,
   a throttled network).
3. **Score it** (1–5 each; pick ≥ 20/25 and no score below 3):
   | Criterion | 5 means |
   |---|---|
   | Real problem | A named production company wrote about it, and it costs them money, latency or incidents |
   | Depth | Needs real engineering (algorithms, systems design, failure handling), not glue code |
   | Novelty | A twist the source didn't do, or an open-source gap; not the 1,000th clone |
   | Measurable | Has a clear baseline vs. solution with numbers a resume line can carry |
   | Fit | Strengthens the operator's story (SWE, infra, dev tooling, AI systems) and target roles |
4. **Size it honestly.** A deep project usually takes 3–6 weeks part-time, run as milestones that each ship something
   demonstrable. If the operator asks for less time, say what depth that costs and propose the smallest version that keeps the
   hard part. Never cut the hard part to fit a timebox.

## Project brief template (what you hand to the operator)
- **Problem & source:** 2–3 sentences, plus the links you read.
- **Why it's hard:** the constraint, and why the naive approach fails (with numbers if the source gives them).
- **Small-scale reproduction:** workload, data and fault injection that recreate the constraint faithfully.
- **Approach:** the design, its key trade-offs, and what's novel compared with the source.
- **Baseline & measurements:** what is compared, which metrics (p50/p95/p99, throughput, cost, correctness), and the
  method (skill `resume-craft` → `references/benchmark-playbook.md`).
- **Milestones:** weekly, each with a demo.
- **Resume line it will earn:** XYZ shape, with `[ ]` placeholders for numbers not yet measured.
- **Interview story:** the hardest decision the operator will be able to explain.

## Before you finish (checklist)
- Did I read the actual code, data or full article, not only READMEs and summaries?
- Is this built on the operator's strongest existing artifact, or does it clearly beat building on it?
- Does every recommended project produce at least one resume-grade measured number, linked to its ledger ID where one exists?
- Did I take a clear position, ranked, with the reasons for it?
- Would a senior engineer at a target company find this interesting? If it's generic, replace it.
