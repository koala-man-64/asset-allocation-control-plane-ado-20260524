CREATE TABLE IF NOT EXISTS core.trade_account_activities (
    row_id text PRIMARY KEY,
    account_id text NOT NULL REFERENCES core.trade_accounts (account_id) ON DELETE CASCADE,
    provider text NOT NULL CHECK (provider IN ('alpaca', 'etrade', 'schwab', 'kalshi')),
    environment text NOT NULL CHECK (environment IN ('paper', 'sandbox', 'live')),
    event_type text NOT NULL CHECK (
        event_type IN (
            'fill',
            'cancel',
            'fee',
            'cash_adjustment',
            'dividend',
            'interest',
            'journal'
        )
    ),
    occurred_at timestamptz NOT NULL,
    order_id text,
    provider_order_id text,
    provider_activity_id text,
    provider_activity_type text,
    symbol text,
    side text CHECK (side IS NULL OR side IN ('buy', 'sell')),
    status text CHECK (
        status IS NULL OR status IN (
            'draft',
            'previewed',
            'submitted',
            'accepted',
            'partially_filled',
            'filled',
            'cancel_pending',
            'cancelled',
            'rejected',
            'expired',
            'unknown_reconcile_required'
        )
    ),
    row_payload jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_trade_account_activities_provider_activity
    ON core.trade_account_activities (provider, environment, account_id, provider_activity_id)
    WHERE provider_activity_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_trade_account_activities_account_occurred
    ON core.trade_account_activities (account_id, occurred_at DESC, row_id DESC);

CREATE INDEX IF NOT EXISTS idx_trade_account_activities_provider_order
    ON core.trade_account_activities (provider, provider_order_id)
    WHERE provider_order_id IS NOT NULL;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'backtest_service') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE core.trade_account_activities TO backtest_service;
    END IF;
END $$;
