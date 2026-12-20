-- careerdb schema, migration 1 (idempotent). Later migrations: migrations/NNN_name.sql.
-- Enum columns are validated by the CLI (not CHECK constraints) so adding a value never needs a table rebuild.
CREATE TABLE IF NOT EXISTS companies (
  id          INTEGER PRIMARY KEY,
  name        TEXT NOT NULL UNIQUE COLLATE NOCASE,
  domain      TEXT,
  ats_type    TEXT,            -- greenhouse|lever|ashby|workday|other
  ats_slug    TEXT,
  careers_url TEXT,
  tier        TEXT,
  notes       TEXT,
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
  id            INTEGER PRIMARY KEY,
  company_id    INTEGER NOT NULL REFERENCES companies(id),
  title         TEXT NOT NULL,
  team          TEXT,
  location      TEXT,
  remote        TEXT,          -- remote|hybrid|onsite|unknown
  url           TEXT NOT NULL UNIQUE,
  source        TEXT,
  ats_job_id    TEXT,
  dedupe_key    TEXT NOT NULL UNIQUE,  -- company_id|normalized title|normalized location|ats_job_id
  posted_at     TEXT,
  deadline      TEXT,
  season        TEXT NOT NULL DEFAULT 'Summer 2027',
  requirements  TEXT,
  fit_score     INTEGER CHECK (fit_score IS NULL OR fit_score BETWEEN 0 AND 100),
  fit_reason    TEXT,
  status        TEXT NOT NULL DEFAULT 'new',
  package_path  TEXT,
  applied_at    TEXT,
  notes         TEXT,
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_company ON jobs(company_id);

CREATE TABLE IF NOT EXISTS contacts (
  id               INTEGER PRIMARY KEY,
  name             TEXT NOT NULL,
  title            TEXT,
  company_id       INTEGER REFERENCES companies(id),
  team             TEXT,
  type             TEXT NOT NULL DEFAULT 'other',
  school           TEXT,
  shared_ties      TEXT,
  location         TEXT,
  timezone         TEXT,
  email            TEXT,
  email_verified   INTEGER NOT NULL DEFAULT 0,
  linkedin_url     TEXT,
  source_url       TEXT,
  how_found        TEXT,
  warmth           TEXT NOT NULL DEFAULT 'cold',
  stage            TEXT NOT NULL DEFAULT 'identified',
  last_touch_at    TEXT,
  next_action      TEXT,
  next_action_date TEXT,
  tags             TEXT,
  notes            TEXT,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_contacts_stage ON contacts(stage);
CREATE INDEX IF NOT EXISTS idx_contacts_due ON contacts(next_action_date);

CREATE TABLE IF NOT EXISTS interactions (
  id              INTEGER PRIMARY KEY,
  contact_id      INTEGER NOT NULL REFERENCES contacts(id),
  job_id          INTEGER REFERENCES jobs(id),
  at              TEXT NOT NULL,
  channel         TEXT NOT NULL,
  direction       TEXT NOT NULL,
  summary         TEXT NOT NULL,
  outcome         TEXT,
  transcript_path TEXT,
  draft_path      TEXT
);
CREATE INDEX IF NOT EXISTS idx_interactions_contact ON interactions(contact_id);

CREATE TABLE IF NOT EXISTS drafts (
  id            INTEGER PRIMARY KEY,
  contact_id    INTEGER REFERENCES contacts(id),
  job_id        INTEGER REFERENCES jobs(id),
  kind          TEXT NOT NULL,
  subject       TEXT,
  body          TEXT NOT NULL,
  status        TEXT NOT NULL DEFAULT 'draft',
  created_at    TEXT NOT NULL,
  scheduled_for TEXT
);

CREATE TABLE IF NOT EXISTS job_contacts (
  job_id     INTEGER NOT NULL REFERENCES jobs(id),
  contact_id INTEGER NOT NULL REFERENCES contacts(id),
  relation   TEXT,
  PRIMARY KEY (job_id, contact_id)
);

-- Append-only audit log: every mutating command writes one row here.
CREATE TABLE IF NOT EXISTS events (
  id        INTEGER PRIMARY KEY,
  at        TEXT NOT NULL,
  actor     TEXT NOT NULL,
  entity    TEXT NOT NULL,
  entity_id INTEGER,
  action    TEXT NOT NULL,
  detail    TEXT
);
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'events is append-only'); END;
