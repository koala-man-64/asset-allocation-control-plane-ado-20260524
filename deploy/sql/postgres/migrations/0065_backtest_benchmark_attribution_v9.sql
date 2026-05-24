BEGIN;

ALTER TABLE core.backtest_run_summary
  ADD COLUMN IF NOT EXISTS benchmark_attribution_json JSONB;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'backtest_run_summary_benchmark_attribution_json_check'
      AND conrelid = 'core.backtest_run_summary'::regclass
  ) THEN
    ALTER TABLE core.backtest_run_summary
      ADD CONSTRAINT backtest_run_summary_benchmark_attribution_json_check
      CHECK (
        benchmark_attribution_json IS NULL
        OR jsonb_typeof(benchmark_attribution_json) = 'object'
      );
  END IF;
END $$;

COMMIT;
