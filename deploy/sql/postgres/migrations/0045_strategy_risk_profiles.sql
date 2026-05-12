BEGIN;

CREATE TABLE IF NOT EXISTS core.strategy_risk_profiles (
  name TEXT PRIMARY KEY,
  description TEXT NOT NULL DEFAULT '',
  preset_class TEXT NOT NULL,
  version INTEGER NOT NULL DEFAULT 1,
  is_system BOOLEAN NOT NULL DEFAULT FALSE,
  config JSONB NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS core.strategy_risk_profile_revisions (
  risk_profile_name TEXT NOT NULL REFERENCES core.strategy_risk_profiles(name) ON DELETE CASCADE,
  version INTEGER NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  preset_class TEXT NOT NULL,
  is_system BOOLEAN NOT NULL DEFAULT FALSE,
  config JSONB NOT NULL,
  status TEXT NOT NULL DEFAULT 'published',
  config_hash TEXT NOT NULL,
  published_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (risk_profile_name, version)
);

CREATE INDEX IF NOT EXISTS idx_core_strategy_risk_profiles_updated_at
  ON core.strategy_risk_profiles(updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_core_strategy_risk_profile_revisions_published_at
  ON core.strategy_risk_profile_revisions(published_at DESC);

ALTER TABLE core.strategy_revisions
  ADD COLUMN IF NOT EXISTS risk_profile_name TEXT REFERENCES core.strategy_risk_profiles(name) ON DELETE RESTRICT,
  ADD COLUMN IF NOT EXISTS risk_profile_version INTEGER;

INSERT INTO core.strategy_risk_profiles (
  name,
  description,
  preset_class,
  version,
  is_system,
  config,
  created_at,
  updated_at
)
VALUES
  (
    'conservative',
    'System preset for lower concentration and lower per-position exposure.',
    'conservative',
    1,
    TRUE,
    '{
      "presetClass": "conservative",
      "positionPolicy": {
        "targetPositionSize": { "mode": "pct_of_allocatable_capital", "value": 3 },
        "maxPositionSize": { "mode": "pct_of_allocatable_capital", "value": 5 },
        "maxOpenPositions": 30
      }
    }'::jsonb,
    NOW(),
    NOW()
  ),
  (
    'balanced',
    'System preset for diversified long-only strategies with moderate concentration.',
    'balanced',
    1,
    TRUE,
    '{
      "presetClass": "balanced",
      "positionPolicy": {
        "targetPositionSize": { "mode": "pct_of_allocatable_capital", "value": 5 },
        "maxPositionSize": { "mode": "pct_of_allocatable_capital", "value": 8 },
        "maxOpenPositions": 20
      }
    }'::jsonb,
    NOW(),
    NOW()
  ),
  (
    'aggressive',
    'System preset for higher concentration and higher per-position exposure.',
    'aggressive',
    1,
    TRUE,
    '{
      "presetClass": "aggressive",
      "positionPolicy": {
        "targetPositionSize": { "mode": "pct_of_allocatable_capital", "value": 8 },
        "maxPositionSize": { "mode": "pct_of_allocatable_capital", "value": 12 },
        "maxOpenPositions": 12
      }
    }'::jsonb,
    NOW(),
    NOW()
  )
ON CONFLICT (name) DO UPDATE
SET
  description = EXCLUDED.description,
  preset_class = EXCLUDED.preset_class,
  is_system = TRUE,
  config = EXCLUDED.config,
  updated_at = NOW()
WHERE core.strategy_risk_profiles.is_system = TRUE;

INSERT INTO core.strategy_risk_profile_revisions (
  risk_profile_name,
  version,
  description,
  preset_class,
  is_system,
  config,
  status,
  config_hash,
  published_at,
  created_at
)
SELECT
  srp.name,
  srp.version,
  srp.description,
  srp.preset_class,
  srp.is_system,
  srp.config,
  'published',
  md5(srp.config::text),
  COALESCE(srp.updated_at, NOW()),
  COALESCE(srp.created_at, NOW())
FROM core.strategy_risk_profiles AS srp
WHERE srp.is_system = TRUE
ON CONFLICT (risk_profile_name, version) DO NOTHING;

UPDATE core.strategy_revisions AS sr
SET
  risk_profile_name = profile_lookup.risk_profile_name,
  risk_profile_version = profile_lookup.risk_profile_version
FROM (
  SELECT
    name AS risk_profile_name,
    version AS risk_profile_version
  FROM core.strategy_risk_profiles
) AS profile_lookup
WHERE COALESCE(NULLIF(BTRIM(COALESCE(sr.config ->> 'riskProfileName', '')), ''), '') = profile_lookup.risk_profile_name
  AND (sr.risk_profile_name IS NULL OR sr.risk_profile_version IS NULL);

COMMIT;
