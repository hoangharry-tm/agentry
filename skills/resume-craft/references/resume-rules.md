# Resume rules

Sources: Laszlo Bock (Google SVP People Ops) "My Personal Formula for a Winning Résumé" (2014); The Ladders
eye-tracking study (2018); NN/g F-pattern research; Harvard Career Services resume guides; Tech Interview Handbook
(techinterviewhandbook.org/resume). Where sources disagree, these rules pick one.

## 1. How it gets read
- Recruiters spend about **7.4 s** on the first screen and the most time on **job titles** (Ladders 2018). Simple layouts
  with clear section and title headers, bold titles and bulleted accomplishments did best. Multiple columns, clutter and
  long sentences did worst.
- Eyes follow an **F/E pattern**: the top of the page and the left edge of each line get read. So:
  - Put the most relevant role and bullet in the **top third**. Within a role, put the **strongest bullet first**.
  - The **first 3–4 words** of a bullet carry it: a strong verb plus the thing built. Don't open with filler
    ("Worked on the team that…").
  - Bold sparingly: at most one bold phrase per bullet, and only a JD keyword or a headline number, in the master's style.
- After the skim, a hiring engineer reads closely and will **probe every claim** in an interview.

## 2. Bullet shape: XYZ
Bock: **"Accomplished [X] as measured by [Y], by doing [Z]."** Start with an active verb, measure the result, give a
baseline for comparison, and say what you did.
- Engineering form: **Verb + what you built or changed + how (tech or technique) + measured result (with baseline).**
- Put the result first when it's the most impressive part: "Cut scan time from 45 to 10 min on 700 Java files by
  replacing … with Go worker pools and streaming".
- Y can be speed (latency p95, throughput, build time), scale (users, requests/day, files, rows), cost, time saved,
  quality (bugs, test coverage, accuracy on a defined eval set), adoption, or rank (top 20 of 600 teams).
- Give a **baseline** where you can ("from 45 to 10 min", "3×"). Name the unit and the condition in a few words
  ("p95", "on 700 files", "in load test").
- Every number passes the metrics gate (`metrics-gate.md`). Aim for a number in about half the bullets. Never invent
  one to hit that.
- **No number available:** be concrete about scope (what system, for whom, how big), the hard technical part, and the
  outcome in words ("shipped to all 200 staff", "adopted as the team's default", "replaced a paid vendor tool").
  Concrete beats vague. "Improved performance" is never allowed.

## 3. Verbs and honesty of verbs
- **Use:** Built, Shipped, Deployed, Designed, Implemented, Engineered, Automated, Optimized, Reduced, Cut, Accelerated,
  Scaled, Migrated, Refactored, Integrated, Instrumented, Profiled, Benchmarked, Debugged, Secured, Modeled, Analyzed,
  Trained, Evaluated, Led, Mentored, Coordinated.
- **Banned:** Responsible for, Worked on, Helped, Assisted, Participated in, Involved in, Duties included, Tasked with,
  Utilized. Avoid Leveraged and "Contributed to" unless followed by the specific contribution.
- Don't start more than 2 bullets on the page with the same verb. Use past tense for finished roles and present tense
  only for the current role.
- **Verbs must match reality.** Use "Led", "Designed" or "Architected" only if the operator did that. If ownership is unclear,
  ask the operator in the same batched question as the metrics. Don't quietly downgrade to "helped". the operator decides.

## 4. Organizing content
- Section order (student): Header → Education → Experience → Projects → Skills, the same as the master. No objective or
  summary unless the posting asks for one.
- Experience stays **reverse-chronological**. Tailor by choosing and ordering bullets, not by reordering roles.
- Choose bullets by **JD relevance first, then impact**. Cut anything that proves nothing for this role.
- Projects: pick the 2–3 closest to the role. Title line: name | stack | date. The first bullet says what it is and the
  result. The second gives the hard technical part.
- Skills: only what the operator can defend in an interview. Group as Languages / Frameworks / Tools (the master's labels).
  Put JD-matching items first. Every key JD skill should also appear in a bullet, not only in the skills list.
- Fill exactly one page: no half-empty page, and no line on its own holding 1–3 words (fill it or rephrase).
  At 11pt that means about 14–18 bullets in total.

## 5. Tailoring and ATS
- Mirror JD keywords exactly when true ("PostgreSQL" vs "Postgres", "CI/CD", "REST APIs"). Target ≥ 80% coverage of the
  JD's required skills that the operator genuinely has. Never add a skill he doesn't have.
- Single column, standard headings (Education, Experience, Projects, Skills), no tables, icons or text boxes. The master
  template already meets this.
- Check the text layer: `pdftotext -layout` must read top to bottom in order, with intact numbers and visible URLs.
- Use one date format throughout (e.g. "May 2026 – Jun 2026"). Locations and titles must match `profile.md`.
- File name per the career-apps SOUL.

## 6. Self-review rubric (each bullet must pass all checks)
| Check | Pass when |
|---|---|
| Verb | Strong, specific, true to the operator's role; not banned; not repeated more than twice |
| Specific | Names the system and the technique; a stranger could picture it |
| Evidence | Uses a confirmed or measured number, or concrete scope and outcome; no vague claims |
| Relevant | Proves one of the JD's top 5 requirements, or is clearly the strongest item in its role |
| Tight | 1–2 full lines, one contribution, no filler words ("various", "successfully", "multiple") |
| Defensible | the operator could explain it for 2 minutes in an interview (the ledger has how it was measured) |
Then check the whole page: the top third shows the best match, the 7-second skim (titles + first words) tells the
story, the page is full, and the formats are consistent.
