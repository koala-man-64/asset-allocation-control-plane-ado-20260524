ALTER TABLE core.intraday_watchlists
    ADD COLUMN IF NOT EXISTS refresh_domains jsonb NOT NULL DEFAULT '["market"]'::jsonb;

UPDATE core.intraday_watchlists
SET refresh_domains = '["market"]'::jsonb
WHERE refresh_domains IS NULL
   OR jsonb_typeof(refresh_domains) <> 'array'
   OR jsonb_array_length(refresh_domains) = 0;

DO $$
BEGIN
    ALTER TABLE core.intraday_watchlists
        ADD CONSTRAINT chk_core_intraday_watchlists_refresh_domains
        CHECK (
            jsonb_typeof(refresh_domains) = 'array'
            AND jsonb_array_length(refresh_domains) > 0
            AND refresh_domains <@ '["market", "currency"]'::jsonb
        );
EXCEPTION
    WHEN duplicate_object THEN NULL;
END $$;

ALTER TABLE core.intraday_symbol_status
    ADD COLUMN IF NOT EXISTS domain text NOT NULL DEFAULT 'market';

ALTER TABLE core.intraday_symbol_status
    ADD COLUMN IF NOT EXISTS last_successful_refresh_at timestamptz;

UPDATE core.intraday_symbol_status
SET
    domain = COALESCE(NULLIF(domain, ''), 'market'),
    last_successful_refresh_at = COALESCE(
        last_successful_refresh_at,
        last_successful_market_refresh_at
    );

DO $$
BEGIN
    ALTER TABLE core.intraday_symbol_status
        ADD CONSTRAINT chk_core_intraday_symbol_status_domain
        CHECK (domain IN ('market', 'currency'));
EXCEPTION
    WHEN duplicate_object THEN NULL;
END $$;

ALTER TABLE core.intraday_symbol_status
    DROP CONSTRAINT IF EXISTS intraday_symbol_status_pkey;

ALTER TABLE core.intraday_symbol_status
    ADD CONSTRAINT intraday_symbol_status_pkey
    PRIMARY KEY (watchlist_id, domain, symbol);

DO $$
BEGIN
    ALTER TABLE core.intraday_refresh_batches
        ADD CONSTRAINT chk_core_intraday_refresh_batches_domain
        CHECK (domain IN ('market', 'currency'));
EXCEPTION
    WHEN duplicate_object THEN NULL;
END $$;

CREATE INDEX IF NOT EXISTS idx_core_intraday_symbol_status_watchlist_domain_updated
    ON core.intraday_symbol_status(watchlist_id, domain, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_core_intraday_refresh_batches_status_domain_created
    ON core.intraday_refresh_batches(status, domain, created_at);
