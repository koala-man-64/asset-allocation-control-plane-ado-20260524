ALTER TABLE gold.market_data
    ADD COLUMN IF NOT EXISTS runner_distance_to_20d_high_pct DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS runner_distance_to_55d_high_pct DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS runner_base_age_days INTEGER,
    ADD COLUMN IF NOT EXISTS runner_volume_dryup_10d_50d DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS runner_close_location_value DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS runner_range_expansion_atr DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS runner_days_since_breakout INTEGER,
    ADD COLUMN IF NOT EXISTS runner_breakout_hold_1d INTEGER,
    ADD COLUMN IF NOT EXISTS runner_failed_breakout_1d INTEGER;

COMMENT ON COLUMN gold.market_data.runner_distance_to_20d_high_pct IS
    'Runner-discovery research input: close divided by prior completed 20-session high minus 1.';
COMMENT ON COLUMN gold.market_data.runner_distance_to_55d_high_pct IS
    'Runner-discovery research input: close divided by prior completed 55-session high minus 1.';
COMMENT ON COLUMN gold.market_data.runner_base_age_days IS
    'Runner-discovery research input: consecutive prior completed sessions within 12 percent below the prior 20-session high.';
COMMENT ON COLUMN gold.market_data.runner_volume_dryup_10d_50d IS
    'Runner-discovery research input: prior 10-session average volume divided by prior 50-session average volume; lower values indicate dry-up.';
COMMENT ON COLUMN gold.market_data.runner_close_location_value IS
    'Runner-discovery research input: close location value within the completed daily high-low range.';
COMMENT ON COLUMN gold.market_data.runner_range_expansion_atr IS
    'Runner-discovery research input: completed-session true range divided by prior completed 14-session ATR.';
COMMENT ON COLUMN gold.market_data.runner_days_since_breakout IS
    'Runner-discovery research input: completed sessions since the latest close above the prior 20-session high.';
COMMENT ON COLUMN gold.market_data.runner_breakout_hold_1d IS
    'Runner-discovery research input: 1 when the session after a 20-day breakout closes above the breakout pivot.';
COMMENT ON COLUMN gold.market_data.runner_failed_breakout_1d IS
    'Runner-discovery research input: 1 when the session after a 20-day breakout closes below the breakout pivot.';

CREATE OR REPLACE VIEW gold.market_data_by_date AS
SELECT * FROM gold.market_data;
