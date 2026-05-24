BEGIN;

CREATE TABLE IF NOT EXISTS core.generated_strategy_provenance (
  provenance_id TEXT PRIMARY KEY,
  strategy_name TEXT NOT NULL,
  strategy_version INTEGER NOT NULL CHECK (strategy_version >= 1),
  generation_request_id TEXT NOT NULL CHECK (BTRIM(generation_request_id) <> ''),
  prompt_fingerprint TEXT NOT NULL CHECK (LENGTH(BTRIM(prompt_fingerprint)) >= 16),
  prompt_summary TEXT NOT NULL CHECK (BTRIM(prompt_summary) <> ''),
  source_context JSONB NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(source_context) = 'array'),
  model TEXT NOT NULL CHECK (BTRIM(model) <> ''),
  generated_at TIMESTAMPTZ NOT NULL,
  output_fingerprint TEXT NOT NULL CHECK (LENGTH(BTRIM(output_fingerprint)) >= 16),
  assumptions JSONB NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(assumptions) = 'array'),
  warnings JSONB NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(warnings) = 'array'),
  unresolved_requirements JSONB NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(unresolved_requirements) = 'array'),
  actor TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CONSTRAINT fk_core_generated_strategy_provenance_revision
    FOREIGN KEY (strategy_name, strategy_version)
    REFERENCES core.strategy_revisions(strategy_name, version)
    ON DELETE RESTRICT,
  CONSTRAINT uq_core_generated_strategy_provenance_revision
    UNIQUE (strategy_name, strategy_version)
);

CREATE INDEX IF NOT EXISTS idx_core_generated_strategy_provenance_generation_request
  ON core.generated_strategy_provenance(generation_request_id);

CREATE INDEX IF NOT EXISTS idx_core_generated_strategy_provenance_strategy_revision
  ON core.generated_strategy_provenance(strategy_name, strategy_version);

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'backtest_service') THEN
    GRANT USAGE ON SCHEMA core TO backtest_service;
    GRANT SELECT ON TABLE core.generated_strategy_provenance TO backtest_service;
  END IF;
END $$;

COMMIT;
