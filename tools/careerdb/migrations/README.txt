Put numbered migrations here (002_add_something.sql, 003_...). They run in filename order after
schema.sql (version 1); PRAGMA user_version records how many have been applied. Never edit an applied one.

Applied so far: 002_contact_links.sql (contact-to-contact relationships; CLI: careerdb contact link/unlink/links).
003_job_jd_apply_url.sql (jobs.jd_text full job description, jobs.apply_url external application link; CLI: job add/update --jd-text/--jd-text-file/--apply-url).
Migration steps re-check PRAGMA user_version under the write lock, so non-idempotent steps (ALTER TABLE) are safe with concurrent first runs.
Back up career.db before deploying a new migration (it applies itself on the first careerdb command).
004_form_snapshots.sql (form_snapshots: field schemas captured by the careerops-fill Chrome extension, never values; CLI: careerdb form-snapshot add/show; newest 10 kept per job).
005_company_targets_cadence.sql (companies.target_status/priority/industry/location/tags/why_interested, contacts.keep_in_touch_days; CLI: company/contact flags, company list --target-status, contact|company bulk-update).
006_contacts_company_index.sql (index contacts(company_id): fast contacts-at-company counts for the dashboard).
