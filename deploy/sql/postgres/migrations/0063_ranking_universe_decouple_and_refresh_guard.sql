BEGIN;

DO $$
DECLARE
  status_constraint_name TEXT;
BEGIN
  IF to_regclass('core.ranking_refresh_state') IS NOT NULL THEN
    SELECT conname
    INTO status_constraint_name
    FROM pg_constraint
    WHERE conrelid = 'core.ranking_refresh_state'::regclass
      AND contype = 'c'
      AND pg_get_constraintdef(oid) LIKE '%status IN (%'
      AND pg_get_constraintdef(oid) LIKE '%idle%'
      AND pg_get_constraintdef(oid) LIKE '%dirty%'
      AND pg_get_constraintdef(oid) LIKE '%claimed%'
      AND pg_get_constraintdef(oid) LIKE '%failed%'
    ORDER BY conname
    LIMIT 1;

    IF status_constraint_name IS NOT NULL THEN
      EXECUTE format(
        'ALTER TABLE core.ranking_refresh_state DROP CONSTRAINT %I',
        status_constraint_name
      );
    END IF;

    IF NOT EXISTS (
      SELECT 1
      FROM pg_constraint
      WHERE conrelid = 'core.ranking_refresh_state'::regclass
        AND conname = 'ranking_refresh_state_status_check'
    ) THEN
      ALTER TABLE core.ranking_refresh_state
        ADD CONSTRAINT ranking_refresh_state_status_check
        CHECK (status IN ('idle', 'dirty', 'claimed', 'failed', 'guarded'));
    END IF;
  END IF;
END $$;

WITH strategy_base AS (
  SELECT
    s.name,
    COALESCE(s.config, '{}'::jsonb) AS config,
    NULLIF(BTRIM(COALESCE(s.config #>> '{componentRefs,universe,name}', '')), '') AS explicit_universe_name,
    NULLIF(BTRIM(COALESCE(s.config #>> '{componentRefs,universe,version}', '')), '')::INTEGER AS explicit_universe_version,
    NULLIF(BTRIM(COALESCE(s.config #>> '{componentRefs,ranking,name}', '')), '') AS ranking_schema_name,
    NULLIF(BTRIM(COALESCE(s.config #>> '{componentRefs,ranking,version}', '')), '')::INTEGER AS ranking_schema_version,
    NULLIF(BTRIM(COALESCE(s.config ->> 'universeConfigName', '')), '') AS legacy_universe_name,
    NULLIF(BTRIM(COALESCE(s.config ->> 'universeConfigVersion', '')), '')::INTEGER AS legacy_universe_version,
    NULLIF(BTRIM(COALESCE(s.config ->> 'rankingSchemaName', '')), '') AS legacy_ranking_schema_name,
    NULLIF(BTRIM(COALESCE(s.config ->> 'rankingSchemaVersion', '')), '')::INTEGER AS legacy_ranking_schema_version
  FROM core.strategies AS s
),
strategy_candidates AS (
  SELECT
    base.name,
    base.config,
    COALESCE(
      base.explicit_universe_name,
      base.legacy_universe_name,
      NULLIF(BTRIM(COALESCE(rsr.config ->> 'universeConfigName', '')), ''),
      NULLIF(BTRIM(COALESCE(rs.config ->> 'universeConfigName', '')), '')
    ) AS resolved_universe_name,
    COALESCE(
      base.explicit_universe_version,
      base.legacy_universe_version,
      uc.version
    ) AS resolved_universe_version
  FROM strategy_base AS base
  LEFT JOIN core.ranking_schema_revisions AS rsr
    ON rsr.schema_name = COALESCE(base.ranking_schema_name, base.legacy_ranking_schema_name)
   AND rsr.version = COALESCE(base.ranking_schema_version, base.legacy_ranking_schema_version)
  LEFT JOIN core.ranking_schemas AS rs
    ON rs.name = COALESCE(base.ranking_schema_name, base.legacy_ranking_schema_name)
  LEFT JOIN core.universe_configs AS uc
    ON uc.name = COALESCE(
      base.explicit_universe_name,
      base.legacy_universe_name,
      NULLIF(BTRIM(COALESCE(rsr.config ->> 'universeConfigName', '')), ''),
      NULLIF(BTRIM(COALESCE(rs.config ->> 'universeConfigName', '')), '')
    )
),
strategy_patches AS (
  SELECT
    name,
    jsonb_set(
      jsonb_set(
        jsonb_set(
          jsonb_set(config, '{universeConfigName}', to_jsonb(resolved_universe_name), true),
          '{universeConfigVersion}', to_jsonb(resolved_universe_version), true
        ),
        '{componentRefs,universe,name}', to_jsonb(resolved_universe_name), true
      ),
      '{componentRefs,universe,version}', to_jsonb(resolved_universe_version), true
    ) AS updated_config
  FROM strategy_candidates
  WHERE resolved_universe_name IS NOT NULL
    AND resolved_universe_version IS NOT NULL
)
UPDATE core.strategies AS s
SET config = strategy_patches.updated_config,
    updated_at = NOW()
FROM strategy_patches
WHERE s.name = strategy_patches.name
  AND s.config IS DISTINCT FROM strategy_patches.updated_config;

WITH strategy_revision_base AS (
  SELECT
    sr.strategy_name,
    sr.version,
    COALESCE(sr.config, '{}'::jsonb) AS config,
    sr.universe_name,
    sr.universe_version,
    sr.ranking_schema_name,
    sr.ranking_schema_version,
    NULLIF(BTRIM(COALESCE(sr.config #>> '{componentRefs,universe,name}', '')), '') AS explicit_universe_name,
    NULLIF(BTRIM(COALESCE(sr.config #>> '{componentRefs,universe,version}', '')), '')::INTEGER AS explicit_universe_version,
    NULLIF(BTRIM(COALESCE(sr.config #>> '{componentRefs,ranking,name}', '')), '') AS config_ranking_schema_name,
    NULLIF(BTRIM(COALESCE(sr.config #>> '{componentRefs,ranking,version}', '')), '')::INTEGER AS config_ranking_schema_version,
    NULLIF(BTRIM(COALESCE(sr.config ->> 'universeConfigName', '')), '') AS legacy_universe_name,
    NULLIF(BTRIM(COALESCE(sr.config ->> 'universeConfigVersion', '')), '')::INTEGER AS legacy_universe_version,
    NULLIF(BTRIM(COALESCE(sr.config ->> 'rankingSchemaName', '')), '') AS legacy_ranking_schema_name,
    NULLIF(BTRIM(COALESCE(sr.config ->> 'rankingSchemaVersion', '')), '')::INTEGER AS legacy_ranking_schema_version
  FROM core.strategy_revisions AS sr
),
strategy_revision_candidates AS (
  SELECT
    base.strategy_name,
    base.version,
    base.config,
    COALESCE(
      base.universe_name,
      base.explicit_universe_name,
      base.legacy_universe_name,
      NULLIF(BTRIM(COALESCE(rsr.config ->> 'universeConfigName', '')), ''),
      NULLIF(BTRIM(COALESCE(rs.config ->> 'universeConfigName', '')), '')
    ) AS resolved_universe_name,
    COALESCE(
      base.universe_version,
      base.explicit_universe_version,
      base.legacy_universe_version,
      uc.version
    ) AS resolved_universe_version
  FROM strategy_revision_base AS base
  LEFT JOIN core.ranking_schema_revisions AS rsr
    ON rsr.schema_name = COALESCE(base.ranking_schema_name, base.config_ranking_schema_name, base.legacy_ranking_schema_name)
   AND rsr.version = COALESCE(base.ranking_schema_version, base.config_ranking_schema_version, base.legacy_ranking_schema_version)
  LEFT JOIN core.ranking_schemas AS rs
    ON rs.name = COALESCE(base.ranking_schema_name, base.config_ranking_schema_name, base.legacy_ranking_schema_name)
  LEFT JOIN core.universe_configs AS uc
    ON uc.name = COALESCE(
      base.universe_name,
      base.explicit_universe_name,
      base.legacy_universe_name,
      NULLIF(BTRIM(COALESCE(rsr.config ->> 'universeConfigName', '')), ''),
      NULLIF(BTRIM(COALESCE(rs.config ->> 'universeConfigName', '')), '')
    )
),
strategy_revision_patches AS (
  SELECT
    strategy_name,
    version,
    resolved_universe_name,
    resolved_universe_version,
    jsonb_set(
      jsonb_set(
        jsonb_set(
          jsonb_set(config, '{universeConfigName}', to_jsonb(resolved_universe_name), true),
          '{universeConfigVersion}', to_jsonb(resolved_universe_version), true
        ),
        '{componentRefs,universe,name}', to_jsonb(resolved_universe_name), true
      ),
      '{componentRefs,universe,version}', to_jsonb(resolved_universe_version), true
    ) AS updated_config
  FROM strategy_revision_candidates
  WHERE resolved_universe_name IS NOT NULL
    AND resolved_universe_version IS NOT NULL
)
UPDATE core.strategy_revisions AS sr
SET universe_name = strategy_revision_patches.resolved_universe_name,
    universe_version = strategy_revision_patches.resolved_universe_version,
    config = strategy_revision_patches.updated_config
FROM strategy_revision_patches
WHERE sr.strategy_name = strategy_revision_patches.strategy_name
  AND sr.version = strategy_revision_patches.version
  AND (
    sr.universe_name IS DISTINCT FROM strategy_revision_patches.resolved_universe_name
    OR sr.universe_version IS DISTINCT FROM strategy_revision_patches.resolved_universe_version
    OR sr.config IS DISTINCT FROM strategy_revision_patches.updated_config
  );

UPDATE core.ranking_schemas
SET config = config - 'universeConfigName',
    updated_at = NOW()
WHERE config ? 'universeConfigName';

UPDATE core.ranking_schema_revisions
SET config = config - 'universeConfigName'
WHERE config ? 'universeConfigName';

COMMIT;
