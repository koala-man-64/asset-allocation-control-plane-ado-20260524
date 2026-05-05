DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM core.trade_accounts
        WHERE provider_account_key IS NOT NULL
        GROUP BY provider, environment, provider_account_key
        HAVING COUNT(*) > 1
    ) THEN
        RAISE EXCEPTION 'Cannot add trade account provider key idempotency guard; duplicate provider/environment/provider_account_key rows exist.';
    END IF;
END $$;

ALTER TABLE core.trade_accounts
    DROP CONSTRAINT IF EXISTS trade_accounts_provider_check;

ALTER TABLE core.trade_accounts
    ADD CONSTRAINT trade_accounts_provider_check
    CHECK (provider IN ('alpaca', 'etrade', 'schwab', 'kalshi'));

ALTER TABLE core.trade_orders
    DROP CONSTRAINT IF EXISTS trade_orders_provider_check;

ALTER TABLE core.trade_orders
    ADD CONSTRAINT trade_orders_provider_check
    CHECK (provider IN ('alpaca', 'etrade', 'schwab', 'kalshi'));

ALTER TABLE core.trade_desk_audit_events
    DROP CONSTRAINT IF EXISTS trade_desk_audit_events_provider_check;

ALTER TABLE core.trade_desk_audit_events
    ADD CONSTRAINT trade_desk_audit_events_provider_check
    CHECK (provider IN ('alpaca', 'etrade', 'schwab', 'kalshi'));

CREATE UNIQUE INDEX IF NOT EXISTS uq_trade_accounts_provider_environment_key
    ON core.trade_accounts (provider, environment, provider_account_key)
    WHERE provider_account_key IS NOT NULL;
