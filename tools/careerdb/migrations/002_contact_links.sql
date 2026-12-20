-- Migration 2: contact-to-contact relationships (powers the Career Ops connection graph).
-- Directional kinds keep a_id -> b_id meaning "a was <kind> b": introduced_by (a was introduced by b),
-- referred_by (a was referred by b), reports_to (a reports to b). Symmetric kinds (knows, former_colleague,
-- classmate) are stored with a_id < b_id so the same pair can never be recorded twice.
CREATE TABLE IF NOT EXISTS contact_links (
  id         INTEGER PRIMARY KEY,
  a_id       INTEGER NOT NULL REFERENCES contacts(id) ON DELETE CASCADE,
  b_id       INTEGER NOT NULL REFERENCES contacts(id) ON DELETE CASCADE,
  kind       TEXT NOT NULL CHECK (kind IN ('introduced_by','knows','former_colleague','referred_by','reports_to','classmate')),
  note       TEXT,
  source     TEXT,
  created_at TEXT NOT NULL,
  created_by TEXT NOT NULL,
  UNIQUE (a_id, b_id, kind),
  CHECK (a_id <> b_id),
  CHECK (kind IN ('introduced_by','referred_by','reports_to') OR a_id < b_id)
);
CREATE INDEX IF NOT EXISTS idx_contact_links_b ON contact_links(b_id);
