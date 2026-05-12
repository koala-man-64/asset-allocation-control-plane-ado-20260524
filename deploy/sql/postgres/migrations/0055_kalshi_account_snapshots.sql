CREATE TABLE IF NOT EXISTS core.kalshi_account_snapshots (
    account_id text PRIMARY KEY REFERENCES core.trade_accounts (account_id) ON DELETE CASCADE,
    provider_environment text NOT NULL CHECK (provider_environment IN ('demo', 'live')),
    subaccount integer NOT NULL CHECK (subaccount BETWEEN 0 AND 32),
    sync_run_id text,
    snapshot_payload jsonb NOT NULL,
    generated_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_kalshi_account_snapshots_environment_subaccount
    ON core.kalshi_account_snapshots (provider_environment, subaccount);

CREATE INDEX IF NOT EXISTS idx_kalshi_account_snapshots_updated
    ON core.kalshi_account_snapshots (updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_kalshi_account_snapshots_payload_gin
    ON core.kalshi_account_snapshots USING gin (snapshot_payload);

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'backtest_service') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE core.kalshi_account_snapshots TO backtest_service;
    END IF;
END $$;
