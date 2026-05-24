BEGIN;

ALTER TABLE core.intraday_watchlist_events
    DROP CONSTRAINT IF EXISTS intraday_watchlist_events_event_type_check;

ALTER TABLE core.intraday_watchlist_events
    ADD CONSTRAINT intraday_watchlist_events_event_type_check
    CHECK (event_type IN ('symbols_appended', 'symbols_removed'));

COMMIT;
