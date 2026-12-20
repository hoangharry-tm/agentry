-- Migration 4: application-form field schemas captured by the operator's Chrome extension (careerops-fill).
-- fields_json is a JSON array of field descriptors (label, name, type, required, options, section): NEVER values.
-- career-apps reads the latest snapshot to regenerate a job's fill_plan.json so answers match the real form.
CREATE TABLE IF NOT EXISTS form_snapshots (
  id          INTEGER PRIMARY KEY,
  job_id      INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  url_origin  TEXT NOT NULL,
  captured_at TEXT NOT NULL,
  captured_by TEXT NOT NULL,
  fields_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_form_snapshots_job ON form_snapshots(job_id, id);
