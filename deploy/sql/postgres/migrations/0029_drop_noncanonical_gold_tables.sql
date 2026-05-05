BEGIN;

DO $$
DECLARE
  retired_table RECORD;
  dependent_view RECORD;
BEGIN
  FOR retired_table IN
    SELECT
      c.oid AS table_oid,
      c.relname AS tablename
    FROM pg_class c
    JOIN pg_namespace n
      ON n.oid = c.relnamespace
    WHERE n.nspname = 'gold'
      AND c.relkind IN ('r', 'p')
      AND c.relname NOT IN (
        'market_data',
        'finance_data',
        'earnings_data',
        'price_target_data',
        'regime_inputs_daily',
        'regime_macro_inputs_daily',
        'regime_history',
        'regime_latest',
        'regime_transitions',
        'column_lookup',
        'government_signal_congress_events',
        'government_signal_contract_events',
        'government_signal_issuer_daily',
        'government_signal_agency_daily',
        'government_signal_alerts'
      )
  LOOP
    FOR dependent_view IN
      SELECT DISTINCT
        view_namespace.nspname AS view_schema,
        view_class.relname AS view_name,
        view_class.relkind AS view_kind
      FROM pg_depend d
      JOIN pg_rewrite r
        ON r.oid = d.objid
      JOIN pg_class view_class
        ON view_class.oid = r.ev_class
      JOIN pg_namespace view_namespace
        ON view_namespace.oid = view_class.relnamespace
      WHERE d.refobjid = retired_table.table_oid
        AND view_namespace.nspname = 'gold'
        AND view_class.relkind IN ('v', 'm')
    LOOP
      IF dependent_view.view_kind = 'm' THEN
        RAISE NOTICE 'Dropping dependent materialized view %.%', dependent_view.view_schema, dependent_view.view_name;
        EXECUTE format(
          'DROP MATERIALIZED VIEW IF EXISTS %I.%I',
          dependent_view.view_schema,
          dependent_view.view_name
        );
      ELSE
        RAISE NOTICE 'Dropping dependent view %.%', dependent_view.view_schema, dependent_view.view_name;
        EXECUTE format(
          'DROP VIEW IF EXISTS %I.%I',
          dependent_view.view_schema,
          dependent_view.view_name
        );
      END IF;
    END LOOP;

    RAISE NOTICE 'Dropping retired gold table %.%', 'gold', retired_table.tablename;
    EXECUTE format('DROP TABLE IF EXISTS gold.%I', retired_table.tablename);
  END LOOP;
END $$;

COMMIT;
