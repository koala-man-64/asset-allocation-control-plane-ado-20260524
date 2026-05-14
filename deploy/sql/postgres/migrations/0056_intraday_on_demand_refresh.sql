BEGIN;

ALTER TABLE core.intraday_monitor_runs
    DROP CONSTRAINT IF EXISTS intraday_monitor_runs_trigger_kind_check;

ALTER TABLE core.intraday_monitor_runs
    ADD CONSTRAINT intraday_monitor_runs_trigger_kind_check
    CHECK (trigger_kind IN ('scheduled', 'manual', 'on_demand'));

INSERT INTO core.intraday_watchlists (
    watchlist_id,
    name,
    description,
    enabled,
    poll_interval_minutes,
    refresh_cooldown_minutes,
    auto_refresh_enabled,
    market_session,
    next_due_at,
    created_at,
    updated_at
)
VALUES (
    'on-demand',
    'On-demand intraday refresh',
    'System watchlist used to bridge enabled on-demand symbols into intraday refresh batches.',
    TRUE,
    1,
    1,
    TRUE,
    'us_equities_regular',
    NULL,
    now(),
    now()
)
ON CONFLICT (watchlist_id) DO UPDATE
SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    poll_interval_minutes = EXCLUDED.poll_interval_minutes,
    refresh_cooldown_minutes = EXCLUDED.refresh_cooldown_minutes,
    auto_refresh_enabled = EXCLUDED.auto_refresh_enabled,
    market_session = EXCLUDED.market_session,
    next_due_at = NULL,
    updated_at = now();

CREATE TABLE IF NOT EXISTS core.intraday_on_demand_symbols (
    symbol TEXT PRIMARY KEY REFERENCES core.symbols(symbol) ON DELETE CASCADE,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    reason TEXT,
    requested_by TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_enqueued_at TIMESTAMPTZ,
    last_refresh_completed_at TIMESTAMPTZ,
    last_error TEXT
);

CREATE INDEX IF NOT EXISTS idx_core_intraday_on_demand_symbols_enabled_symbol
    ON core.intraday_on_demand_symbols(enabled, symbol);

CREATE INDEX IF NOT EXISTS idx_core_intraday_refresh_batches_symbols_gin
    ON core.intraday_refresh_batches USING gin (symbols);

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'backtest_service') THEN
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE core.intraday_on_demand_symbols TO backtest_service;
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE core.intraday_watchlist_symbols TO backtest_service;
  END IF;
END $$;

COMMIT;
