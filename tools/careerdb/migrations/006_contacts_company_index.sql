-- Migration 6: index contacts by company. "Contacts at a company" lookups (dashboard company lists/board, job contact
-- counts, careerdb company contacts) scanned every contact per company; with ~1.6k contacts and 600+ companies that
-- made the Career Ops company board take ~0.7 s.
CREATE INDEX IF NOT EXISTS idx_contacts_company ON contacts(company_id);
