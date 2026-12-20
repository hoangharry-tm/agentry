# careerdb: contact links, warm paths, manual jobs (full text of rules 9-11)

9. **Record who knows whom.** Whenever you learn how two contacts are connected (an intro, a referral, former
   colleagues, same school or class, who reports to whom), save it with `contact link A B --kind K` (add the
   contact first if needed). For `introduced_by`, `referred_by`, `reports_to` the order matters: A is the person
   who was introduced/referred/reports, B is the introducer/referrer/manager. Add `--note`/`--source` with the
   evidence. Never guess a relationship. The Career Ops graph and warm-path finder depend on these links.
10. **Warm paths.** `careerdb job list --with-contacts` adds a `contacts` column (people the operator knows at that job's
   company, incl. his LinkedIn connections); `careerdb company contacts <company>` lists them. The scout (career-scout)
   must name those people (or say "no known contacts") whenever it posts a high-fit job (fit >= 70). The network agent
   (career-network) orders outreach by this: contacts at companies with open high-fit jobs first, warm/hot ones
   before cold. Check events for a contact before reaching out (rule 7).
For shared-context QUIP outreach, match the name, placement, and email in the original opt-in PDF against the contact row. `email_verified: 0` is not a deliverability claim; a matching opt-in listing is source evidence for manual advice outreach. Check for duplicate identities and prior interactions and drafts across matches before queueing.

11. **Manual jobs.** Jobs with `source = linkedin-manual` were pasted by the operator (from LinkedIn): `url` is the posting,
    `apply_url` the external application link, `jd_text` the full description (see `job show`). Treat the JD as ground
    truth for fit scoring and tailoring; never open linkedin.com to enrich it.

