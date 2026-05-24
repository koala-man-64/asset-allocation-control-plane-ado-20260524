BEGIN;

UPDATE core.ranking_schemas
SET config = config - 'universeConfigName',
    updated_at = NOW()
WHERE config IS NOT NULL
  AND config ? 'universeConfigName';

UPDATE core.ranking_schema_revisions
SET config = config - 'universeConfigName'
WHERE config IS NOT NULL
  AND config ? 'universeConfigName';

COMMIT;
