-- Migration 5: company targeting + per-contact keep-in-touch cadence (Career Ops wave 8).
-- companies.target_status: researching|targeting|applying|interviewing|paused|not_a_fit (CLI-validated; NULL = untriaged).
-- companies.priority: 1 high, 2, 3 low (CLI-validated 1-3). tags: same comma format as contacts.tags.
-- contacts.keep_in_touch_days: NULL = default by warmth (hot 14, warm 30, cold 60); 0 = never remind.
ALTER TABLE companies ADD COLUMN target_status TEXT;
ALTER TABLE companies ADD COLUMN priority INTEGER;
ALTER TABLE companies ADD COLUMN industry TEXT;
ALTER TABLE companies ADD COLUMN location TEXT;
ALTER TABLE companies ADD COLUMN tags TEXT;
ALTER TABLE companies ADD COLUMN why_interested TEXT;
ALTER TABLE contacts ADD COLUMN keep_in_touch_days INTEGER;
CREATE INDEX IF NOT EXISTS idx_companies_target_status ON companies(target_status);
