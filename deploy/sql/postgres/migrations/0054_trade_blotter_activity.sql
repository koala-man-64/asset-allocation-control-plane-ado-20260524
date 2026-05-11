CREATE TABLE IF NOT EXISTS core.trade_blotter_activity (
    row_id text PRIMARY KEY,
    account_id text NOT NULL REFERENCES core.trade_accounts (account_id) ON DELETE RESTRICT,
    provider text NOT NULL CHECK (provider IN ('alpaca', 'etrade', 'schwab', 'kalshi')),
    environment text NOT NULL CHECK (environment IN ('paper', 'sandbox', 'live')),
    provider_event_id text,
    provider_order_id text,
    event_type text NOT NULL CHECK (
        event_type IN (
            'fill',
            'order',
            'cancel',
            'fee',
            'cash_adjustment',
            'dividend',
            'interest',
            'journal',
            'settlement',
            'deposit',
            'withdrawal',
            'other'
        )
    ),
    symbol text,
    source_observed_at timestamptz,
    occurred_at timestamptz NOT NULL,
    ingested_at timestamptz NOT NULL DEFAULT now(),
    event_payload jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_trade_blotter_activity_provider_event
    ON core.trade_blotter_activity (account_id, provider, provider_event_id)
    WHERE provider_event_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_trade_blotter_activity_account_occurred
    ON core.trade_blotter_activity (account_id, occurred_at DESC);

CREATE INDEX IF NOT EXISTS idx_trade_blotter_activity_provider_order
    ON core.trade_blotter_activity (provider, provider_order_id)
    WHERE provider_order_id IS NOT NULL;

COMMENT ON TABLE core.trade_blotter_activity IS
    'Broker-normalized account activity/blotter ledger. Rows are append/upserted by provider event identity and retained for at least seven years.';
