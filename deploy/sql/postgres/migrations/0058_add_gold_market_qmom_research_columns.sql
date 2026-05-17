ALTER TABLE gold.market_data
    ADD COLUMN IF NOT EXISTS qmom_adr_pct_20d DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS qmom_volume_ratio_1d_50d DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS qmom_range_contraction_5d_20d DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS qmom_breakout_close_above_20d_high INTEGER,
    ADD COLUMN IF NOT EXISTS qmom_breakout_distance_20d_pct DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS qmom_trend_filter INTEGER,
    ADD COLUMN IF NOT EXISTS qmom_daily_research_score DOUBLE PRECISION;

COMMENT ON COLUMN gold.market_data.qmom_adr_pct_20d IS
    'Qullamaggie-style research input: 20-session average daily range as (high-low)/close.';
COMMENT ON COLUMN gold.market_data.qmom_volume_ratio_1d_50d IS
    'Qullamaggie-style research input: current completed-session volume divided by prior 50-session average volume.';
COMMENT ON COLUMN gold.market_data.qmom_range_contraction_5d_20d IS
    'Qullamaggie-style research input: prior completed 5-session range divided by prior completed 20-session range; lower values indicate tighter structure.';
COMMENT ON COLUMN gold.market_data.qmom_breakout_close_above_20d_high IS
    'Qullamaggie-style research input: 1 when close is above the prior completed 20-session high, otherwise 0.';
COMMENT ON COLUMN gold.market_data.qmom_breakout_distance_20d_pct IS
    'Qullamaggie-style research input: close divided by the prior completed 20-session high minus 1.';
COMMENT ON COLUMN gold.market_data.qmom_trend_filter IS
    'Qullamaggie-style research input: 1 when close is above the 50-session moving average and 50-session average is above the 200-session average.';
COMMENT ON COLUMN gold.market_data.qmom_daily_research_score IS
    'Non-executable Qullamaggie-style research score from breakout, trend, volume, tightness, and ADR components.';

CREATE OR REPLACE VIEW gold.market_data_by_date AS
SELECT * FROM gold.market_data;
