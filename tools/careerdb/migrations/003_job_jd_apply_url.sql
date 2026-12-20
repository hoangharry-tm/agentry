-- Migration 3: manual job intake. `jd_text` holds the full job description the operator pasted (or an agent captured);
-- `apply_url` is the external application/portal link, distinct from `url` (the posting, which stays the dedupe key,
-- e.g. a linkedin.com/jobs/view/... link). Both are nullable, so old rows and old `job add` calls keep working.
ALTER TABLE jobs ADD COLUMN jd_text TEXT;
ALTER TABLE jobs ADD COLUMN apply_url TEXT;
