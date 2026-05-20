BEGIN;

DO $$
BEGIN
  IF to_regclass('core.symbol_catalog_current') IS NOT NULL
     AND to_regclass('core.symbol_profiles') IS NOT NULL
     AND to_regclass('core.symbols') IS NOT NULL THEN
    EXECUTE $view$
CREATE OR REPLACE VIEW core.symbol_catalog_current AS
WITH latest_finance AS (
    SELECT DISTINCT ON (symbol)
        symbol,
        market_cap
    FROM gold.finance_data
    ORDER BY symbol, date DESC
),
market_liquidity AS (
    SELECT
        symbol,
        AVG(COALESCE(close, 0) * COALESCE(volume, 0)) FILTER (WHERE rn <= 20) AS avg_dollar_volume_20d
    FROM (
        SELECT
            symbol,
            close,
            volume,
            ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY date DESC) AS rn
        FROM gold.market_data
    ) ranked
    GROUP BY symbol
)
SELECT
    s.symbol,
    s.name,
    s.description,
    s.sector,
    s.industry,
    s.industry_2,
    s.country,
    s.exchange,
    s.asset_type,
    s.ipo_date,
    s.delisting_date,
    p.listing_status_norm AS status,
    COALESCE(
        s.is_optionable,
        CASE
            WHEN upper(trim(COALESCE(s.optionable, ''))) IN ('Y', 'YES', 'TRUE', 'T', '1') THEN TRUE
            WHEN upper(trim(COALESCE(s.optionable, ''))) IN ('N', 'NO', 'FALSE', 'F', '0') THEN FALSE
            ELSE NULL
        END
    ) AS is_optionable,
    s.source_nasdaq,
    s.source_massive,
    s.source_alpha_vantage,
    p.security_type_norm,
    p.exchange_mic,
    p.country_of_risk,
    p.sector_norm,
    p.industry_group_norm,
    p.industry_norm,
    p.is_adr,
    p.is_etf,
    p.is_cef,
    p.is_preferred,
    p.share_class,
    p.listing_status_norm,
    p.issuer_summary_short,
    p.source_kind,
    p.source_fingerprint,
    p.ai_model,
    p.ai_confidence,
    p.validation_status,
    p.updated_at,
    latest_finance.market_cap AS market_cap_usd,
    CASE
        WHEN latest_finance.market_cap >= 200000000000 THEN 'mega'
        WHEN latest_finance.market_cap >= 10000000000 THEN 'large'
        WHEN latest_finance.market_cap >= 2000000000 THEN 'mid'
        WHEN latest_finance.market_cap >= 300000000 THEN 'small'
        WHEN latest_finance.market_cap IS NOT NULL THEN 'micro'
        ELSE NULL
    END AS market_cap_bucket,
    market_liquidity.avg_dollar_volume_20d,
    CASE
        WHEN market_liquidity.avg_dollar_volume_20d >= 50000000 THEN 'high'
        WHEN market_liquidity.avg_dollar_volume_20d >= 10000000 THEN 'medium'
        WHEN market_liquidity.avg_dollar_volume_20d IS NOT NULL THEN 'low'
        ELSE NULL
    END AS liquidity_bucket,
    CASE
        WHEN LOWER(COALESCE(s.asset_type, '')) IN ('stock', 'common stock', 'equity')
             AND COALESCE(p.is_etf, FALSE) = FALSE
             AND COALESCE(p.is_cef, FALSE) = FALSE
             AND COALESCE(p.is_preferred, FALSE) = FALSE
        THEN TRUE
        ELSE FALSE
    END AS is_tradeable_common_equity,
    (
        (
            CASE WHEN COALESCE(NULLIF(trim(s.name), ''), NULL) IS NOT NULL THEN 1 ELSE 0 END +
            CASE WHEN COALESCE(NULLIF(trim(s.exchange), ''), NULL) IS NOT NULL THEN 1 ELSE 0 END +
            CASE WHEN COALESCE(NULLIF(trim(COALESCE(p.sector_norm, s.sector)), ''), NULL) IS NOT NULL THEN 1 ELSE 0 END +
            CASE WHEN COALESCE(NULLIF(trim(COALESCE(p.industry_norm, s.industry)), ''), NULL) IS NOT NULL THEN 1 ELSE 0 END +
            CASE WHEN market_liquidity.avg_dollar_volume_20d IS NOT NULL THEN 1 ELSE 0 END +
            CASE WHEN latest_finance.market_cap IS NOT NULL THEN 1 ELSE 0 END +
            CASE WHEN COALESCE(NULLIF(trim(p.security_type_norm), ''), NULL) IS NOT NULL THEN 1 ELSE 0 END +
            CASE WHEN COALESCE(NULLIF(trim(p.listing_status_norm), ''), NULL) IS NOT NULL THEN 1 ELSE 0 END
        ) / 8.0
    ) AS data_completeness_score
FROM core.symbols AS s
LEFT JOIN core.symbol_profiles AS p
    ON p.symbol = s.symbol
LEFT JOIN latest_finance
    ON latest_finance.symbol = s.symbol
LEFT JOIN market_liquidity
    ON market_liquidity.symbol = s.symbol
$view$;
  END IF;
END $$;

DROP INDEX IF EXISTS core.idx_core_symbols_status;
ALTER TABLE IF EXISTS core.symbols DROP COLUMN IF EXISTS status;

DROP INDEX IF EXISTS public.idx_public_symbols_status;
ALTER TABLE IF EXISTS public.symbols DROP COLUMN IF EXISTS status;

COMMIT;
