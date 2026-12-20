# fill_plan/v1 schema and field rules

## fill_plan.json (schema `fill_plan/v1`, contract with the Chrome extension, see docs/apply-flow.md)
```json
{
  "schema": "fill_plan/v1",
  "job_id": 42,
  "company": "Acme",
  "title": "Software Engineering Intern",
  "apply_url": "https://boards.greenhouse.io/acme/jobs/123",
  "generated_at": "2026-11-25T14:03:00Z",
  "files": [
    {"role": "resume", "filename": "the operator_Last_Resume_Acme.pdf", "path": "/home/hermes/shared/career/packages/acme-swe-intern-42/the operator_Last_Resume_Acme.pdf"}
  ],
  "answers": [
    {"key": "why_company", "label": "Why do you want to work at Acme?", "aliases": ["Why Acme?"],
     "type": "textarea", "value": "...", "options_hint": [], "source": "package", "confidence": "high"}
  ],
  "standard": {"first_name": "", "last_name": "", "email": "", "phone": "", "linkedin_url": "", "github_url": "",
               "website": "", "school": "", "degree": "", "grad_date": "", "location": ""},
  "unanswered": [{"label": "Are you a veteran?", "reason": "not in stored_answers.md"}],
  "notes": "free text for the operator: oddities, deadlines, things to double check"
}
```
Field rules:
- `schema` is exactly `"fill_plan/v1"`. All top-level keys are always present (use `[]`/`""` when empty). UTF-8 JSON, no comments.
- `generated_at`: UTC ISO-8601 with `Z`. `apply_url`: the company/ATS link (never linkedin.com).
- `files[].role` in `resume|cover_letter|transcript`; `filename` = basename; `path` absolute, inside the job's package folder
  (or the docs folder for the transcript). Only these files are ever offered for upload.
- `answers[].key`: stable snake_case id (e.g. `why_company`, `work_auth_canada`, `start_date`); same question -> same key across jobs.
  `label`: question text exactly as on the form. `aliases`: other wordings the form may use. `type` in
  `text|textarea|select|radio|checkbox|date|email|tel|url`. `value`: string (checkbox: `"true"`/`"false"`; date: `YYYY-MM-DD`).
  `options_hint`: for select/radio, the visible option text that best matches `value` first, else `[]`.
  `source` in `profile|story_bank|package|stored_answers`. `confidence` in `high|med|low`: `low` = the operator should read it
  before sending; every `stored_answers` answer is `high`; mapping an answer to an option you did not see is `med`.
- `standard`: identity/education fields from `profile.md` (`grad_date` as `YYYY-MM`; empty string if unknown, never invented).
- `unanswered[]`: `{label, reason}` for every question you cannot answer from the allowed sources.
- Never include passwords, tokens, cookies, or anything from `.env`/`auth.json`.

Known questions come from: the JD and package; and, for Greenhouse/Lever, `internship_inspect {ats, board, job_id}`
(career-scout; returns `questions[{label,type,required,flags}]`, `question_count`, flags such as cover letter/sponsorship/
relatives/salary). Ashby publishes no form questions: cover only the standard fields and note
"form questions not published; extension fills standard fields only". Unknown extra questions the form has at
submit time are fine: the extension leaves them for the operator.

