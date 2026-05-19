BEGIN;

ALTER TABLE IF EXISTS core.ranking_schemas
  ADD COLUMN IF NOT EXISTS archived BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'active',
  ADD COLUMN IF NOT EXISTS intended_use TEXT NOT NULL DEFAULT 'research',
  ADD COLUMN IF NOT EXISTS thesis TEXT NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS what_to_monitor JSONB NOT NULL DEFAULT '[]'::jsonb;

ALTER TABLE IF EXISTS core.ranking_schema_revisions
  ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'active',
  ADD COLUMN IF NOT EXISTS intended_use TEXT NOT NULL DEFAULT 'research',
  ADD COLUMN IF NOT EXISTS thesis TEXT NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS what_to_monitor JSONB NOT NULL DEFAULT '[]'::jsonb;

ALTER TABLE IF EXISTS core.ranking_schema_revisions
  ALTER COLUMN status SET DEFAULT 'active';

UPDATE core.ranking_schema_revisions
SET status = 'active'
WHERE status = 'published';

COMMIT;
