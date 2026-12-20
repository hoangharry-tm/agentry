---
name: resume-craft
description: How to write the operator's resume and cover letter to a high bar. Covers the tailoring workflow on the master LaTeX template, the metrics gate (every number confirmed by the operator or measured by a benchmark), XYZ bullets, F-pattern layout, verbs, ATS checks and a self-review rubric. Used by career-apps (writes), career-portfolio (benchmarks) and career-interview (defending numbers).
---

# resume-craft

The standard: every line is **true, specific, and defensible in an interview**. A strong qualitative bullet beats an
inflated number, and a measured number beats both. the operator wrote some numbers in `master_resume.tex` before they were
verified, so **being in the master does not make a number usable**. The metrics ledger decides.

## Files
- `/home/hermes/shared/career/docs/master_resume.tex`: the operator's master. Template and content source. Never overwrite it.
- `/home/hermes/shared/career/docs/metrics_ledger.md`: status of every number (owner: career-apps). Format: `references/metrics-gate.md`.
- `/home/hermes/shared/career/evidence/<metric-id>/`: benchmark evidence from career-portfolio.

## Tailored resume workflow (career-apps)
1. **Read the JD analysis.** List the top 5 requirements and the exact keywords (spelling as in the JD).
2. **Copy the template.** `cp master_resume.tex <package>/<name>.tex`. The preamble, font, margins, macros, header and
   section order stay byte-identical to the master. Never write your own LaTeX layout.
3. **Pick content.** For each requirement, choose the master bullet or project that proves it best. Keep experience
   reverse-chronological. Bullet budget: 3–4 for the most relevant role, 2–3 for the others, 2–3 per project, 2–3 projects.
4. **Metrics gate.** List every number you plan to use and look each one up in the ledger (`references/metrics-gate.md`).
   Use only `confirmed` or `measured` numbers. If any are `unconfirmed`, send the operator **one** batched `kanban_block` question
   before finishing. Never drop or soften a bullet silently: either ask or write the strongest honest version.
5. **Write bullets** per `references/resume-rules.md`: XYZ shape, strong verb first, one contribution per bullet,
   1–2 full lines, JD keywords used honestly.
6. **Compile and check.** Run `pdflatex` twice. Then check: 1 full page with no half-empty bottom;
   `diff <(sed '/begin{document}/q' master_resume.tex) <(sed '/begin{document}/q' <copy>.tex)` is empty;
   `pdftotext -layout` gives the right reading order and no split numbers (`1, 800` means write `1{,}800`).
7. **Self-review** with the rubric in `references/resume-rules.md`. Every bullet must pass. Then send to a `fast` worker
   for an ATS keyword check and a proofread.
8. **Write `package.md`**: changes made, keywords covered (as a %), which numbers were used and their ledger status,
   what was held back and why, and open questions for the operator.

## Cover letter
Only when the posting asks for one or the operator requests it. Follow `references/cover-letter.md`. The same metrics gate
applies.

## When a number is not usable
- **the operator says it's an estimate:** use it only if he OKs the wording (e.g. "~4×"), and record that in the ledger.
- **the operator says it's not real, or doesn't answer:** remove the **number**, not the bullet. Rewrite it as the strongest
  qualitative bullet (scope, the hard technical part, the mechanism, the outcome in words). Drop a whole bullet only
  when the underlying work itself is unconfirmed (e.g. the operator hasn't said he owned that part), and then ask him. If it can be measured, open a benchmark request to career-portfolio
  (`references/metrics-gate.md` → Benchmark requests). Note it in `package.md`.
- **Master clean-up:** after ledger changes, write `docs/master_resume.proposed.tex` plus a short diff summary, and ask
  the operator to approve it. He replaces the master himself, or tells you to.

## Benchmarks (career-portfolio)
Follow `references/benchmark-playbook.md`. A resume number must come from a reproducible run whose wording matches what
was measured.
