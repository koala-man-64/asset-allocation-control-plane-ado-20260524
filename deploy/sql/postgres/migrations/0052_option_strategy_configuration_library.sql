BEGIN;

CREATE SCHEMA IF NOT EXISTS core;

CREATE TABLE IF NOT EXISTS core.option_strategy_configs (
  name TEXT PRIMARY KEY,
  description TEXT NOT NULL DEFAULT '',
  version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
  config JSONB NOT NULL,
  archived BOOLEAN NOT NULL DEFAULT FALSE,
  status TEXT NOT NULL DEFAULT 'active',
  intended_use TEXT NOT NULL DEFAULT 'research',
  thesis TEXT NOT NULL DEFAULT '',
  what_to_monitor JSONB NOT NULL DEFAULT '[]'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS core.option_strategy_config_revisions (
  strategy_name TEXT NOT NULL REFERENCES core.option_strategy_configs(name) ON DELETE CASCADE,
  version INTEGER NOT NULL CHECK (version >= 1),
  description TEXT NOT NULL DEFAULT '',
  config JSONB NOT NULL,
  status TEXT NOT NULL DEFAULT 'active',
  intended_use TEXT NOT NULL DEFAULT 'research',
  thesis TEXT NOT NULL DEFAULT '',
  what_to_monitor JSONB NOT NULL DEFAULT '[]'::jsonb,
  config_hash TEXT NOT NULL,
  published_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (strategy_name, version)
);

CREATE TABLE IF NOT EXISTS core.option_strategy_approval_audit (
  event_id TEXT PRIMARY KEY,
  strategy_name TEXT,
  actor TEXT,
  event_type TEXT NOT NULL,
  severity TEXT NOT NULL DEFAULT 'info',
  blocked BOOLEAN NOT NULL DEFAULT FALSE,
  summary TEXT NOT NULL DEFAULT '',
  details JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_core_option_strategy_configs_updated_at
  ON core.option_strategy_configs(updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_core_option_strategy_config_revisions_name_version
  ON core.option_strategy_config_revisions(strategy_name, version DESC);

CREATE INDEX IF NOT EXISTS idx_core_option_strategy_approval_audit_name_created
  ON core.option_strategy_approval_audit(strategy_name, created_at DESC);

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'backtest_service') THEN
    GRANT USAGE ON SCHEMA core TO backtest_service;
    GRANT SELECT ON TABLE core.option_strategy_configs TO backtest_service;
    GRANT SELECT ON TABLE core.option_strategy_config_revisions TO backtest_service;
    GRANT SELECT ON TABLE core.option_strategy_approval_audit TO backtest_service;
  END IF;
END $$;

COMMIT;
