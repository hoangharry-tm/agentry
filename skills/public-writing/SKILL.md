---
name: public-writing
description: How to write the operator's public-facing documents to a professional bar — GitHub profile README, project READMEs, technical write-ups, LinkedIn About/Experience/posts. Covers the three readers, required sections, the "depth without numbers" rule, anti-patterns on both sides (hype and under-writing), and a self-check rubric. Used by career-portfolio (owner), career-apps (LinkedIn bullets, short answers) and career-exec (judging drafts).
---

# public-writing

Anything a recruiter, hiring manager or engineer reads about the operator is a work sample. The standard is a
well-run open-source project or a good engineering blog: **specific, substantive, calm, and true.**

Two failures are equally bad:
- **Hype:** superlatives, invented stats, emoji headings, "passionate about technology", claims with no evidence.
- **Under-writing:** a 3-line README, a project described in one vague sentence, every uncertain claim deleted
  instead of rewritten. (This happened on 2026-11-28: the profile README draft had one paragraph and one project,
  and the operator rejected it as useless to a hiring manager.)

## Concision applies to chat, not to deliverables
`OPERATING_RULES.md` says "be concise" — that is about your Discord messages. A deliverable (README, write-up,
LinkedIn section) is as long as its job needs. Cut narration, filler and repetition; **never cut substance**:
the design, the decisions, the trade-offs, the stack, the status, the limitations. Write deliverables to a file
under `/home/hermes/shared/career/handoffs/` and send a short summary plus the path in chat.

## The three readers (write for all of them, in this order)
1. **Recruiter (30 s, first screen):** who the operator is, what role and when he's available, the one thing he built
   that's worth a click. Plain words, no jargon wall.
2. **Engineer / hiring manager (5–10 min):** what the system does, how it works, why it's built that way,
   what the stack is, how mature it is, what's next. They judge *engineering judgement*, not enthusiasm.
3. **Interviewer (deep dive):** will ask "why this design?" and "how do you know it works?". Every sentence must
   survive that question. If the operator couldn't defend it for 2 minutes, it doesn't go in.

## Depth without numbers (the core rule)
Most of the operator's old numbers are retracted or unconfirmed (`docs/metrics_ledger.md`). That removes the **number**,
not the **claim**. Rewrite instead of deleting:

| Instead of | Write |
|---|---|
| "Cut scan time from 45 min to 10 min" (retracted) | "Implemented the scan pipeline in Go with bounded concurrency and streaming, so stages overlap instead of running serially" — *if the operator confirmed he built it* |
| Dropping the project because there's no benchmark yet | Describe the mechanism, then: "Next milestone: a reproducible OWASP Benchmark scorecard vs Semgrep and CodeQL" |
| "Blazing-fast incremental scans" | "Re-scans only changed files plus their one-hop call-graph neighbours" |
| "Worked on a screen-sharing app" | "Shipped an internal WebRTC screen-sharing platform with SSO, persistent rooms and integration into the office-management app" |

Specifics that carry depth when numbers can't: the problem and who has it, the mechanism, the decision and the
alternative rejected, the hard constraint, the stack, what's tested, the honest status, the limitations, the next
measured milestone. Numbers, when they exist, always come with workload, machine and method.

Facts still come only from source-of-truth files (`master_resume.tex`, `profile.md`, the ledger, the actual repo
code, the operator's messages). If a fact you need is missing — e.g. whether the operator owned a component — put a visible
`<!-- ASK OPERATOR: … -->` placeholder and batch the question; don't silently drop the section.

## Document shapes

**GitHub profile README** (golden example: `examples/profile-readme.md`, the version the operator approved and published)
1. Name + one-line positioning (what he builds, in what).
2. Target role, availability (May 2027; 4-month or QUIP 12–16 months), location / openness to relocate.
3. Contact links (LinkedIn, school email; résumé PDF only when a current one exists).
4. Featured project(s): problem → how it works (3–5 specific bullets) → stack → status + next milestone, with link.
   Only link a project the operator has approved for public linking (see skill `portfolio-strategy` → current decisions).
5. Experience: one or two specific lines per role, no unconfirmed numbers.
6. Toolbox grouped by area, only what his work shows (no 30-item badge walls).
7. One personal line at the end, optional.

**Project README**
1. One-sentence what + who it's for. 2. The problem (concrete scenario). 3. Quickstart that **actually works from a
clean machine** (test it or say it's untested). 4. How it works (architecture diagram + the key decisions and why).
5. Results: benchmark table with method link, or "not yet measured" + the plan. 6. Limitations / known gaps.
7. Status and roadmap. 8. Contributing / license.

**Technical write-up / LinkedIn post:** the problem, why the naive approach fails, what he tried, what
broke, the decision, the measured result (or the honest lack of one), what he'd do next. First person, plain.

**LinkedIn About / Experience:** same rules as the profile README. Experience bullets follow skill `resume-craft`
(XYZ, strong verb, one contribution each) with the same metrics gate.

## Style rules
- Plain, active, first person where natural. Short sentences beat long ones; paragraphs of 1–3 sentences.
- Concrete nouns over adjectives. Name the tool, the algorithm, the constraint.
- No: "passionate", "cutting-edge", "revolutionary", "seamless", "leverage", "robust", "no competitor", "zero false
  positives", "blazing", animated stat counters, emoji in headings or labels, self-deprecating jokes, jokes about
  AI agents doing the work.
- Hedge only where it changes the reader's understanding ("in active development", "untested on Windows"). Don't
  stack caveats; one honest status line is enough. When something is done and verified, say so plainly.
- the operator uses coding agents; that's fine. Public text shows **his** decisions and results, not the tooling.
- Sound like the operator: direct, curious, a bit warm. Read `docs/linkedin-profile.md` and his messages for his voice.

## Self-check before you deliver (all must be "yes")
1. Would a recruiter know role, availability and his best work from the first screen?
2. Would an engineer learn **at least three specific technical things** (mechanism, decision, stack, status)?
3. Is every claim traceable to a source-of-truth file or the code, and every number `confirmed`/`measured`?
4. Did you rewrite (not delete) each claim whose number was unusable?
5. Zero hype words, emoji headings or unbacked stats? Zero filler sentences?
6. Does every link work, and is every linked repo approved for linking?
7. Is it a file under `handoffs/`, with a chat summary that lists the open `ASK OPERATOR` questions?

If any answer is "no", fix it before replying. When judging another profile's draft (career-exec), send it back
with the failing check numbers.
