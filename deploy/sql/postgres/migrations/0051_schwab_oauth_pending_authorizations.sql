CREATE SCHEMA IF NOT EXISTS core;

CREATE TABLE IF NOT EXISTS core.schwab_oauth_pending_authorizations (
    state TEXT PRIMARY KEY,
    provider TEXT NOT NULL DEFAULT 'schwab',
    subject TEXT,
    source TEXT NOT NULL,
    callback_url TEXT,
    authorize_url TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL,
    completed_at TIMESTAMPTZ,
    email_sent_at TIMESTAMPTZ,
    email_to TEXT,
    email_sent_count INTEGER NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT schwab_oauth_pending_authorizations_provider_check
        CHECK (provider = 'schwab'),
    CONSTRAINT schwab_oauth_pending_authorizations_status_check
        CHECK (status IN ('pending', 'completed', 'expired', 'cancelled')),
    CONSTRAINT schwab_oauth_pending_authorizations_email_count_check
        CHECK (email_sent_count >= 0),
    CONSTRAINT schwab_oauth_pending_authorizations_expires_after_created_check
        CHECK (expires_at > created_at)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_schwab_oauth_pending_authorizations_one_pending
ON core.schwab_oauth_pending_authorizations (provider)
WHERE status = 'pending';

CREATE INDEX IF NOT EXISTS idx_schwab_oauth_pending_authorizations_status_expires
ON core.schwab_oauth_pending_authorizations (status, expires_at);

CREATE INDEX IF NOT EXISTS idx_schwab_oauth_pending_authorizations_created_at
ON core.schwab_oauth_pending_authorizations (created_at DESC);
