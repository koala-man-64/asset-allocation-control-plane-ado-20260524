from __future__ import annotations

from pathlib import Path


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def test_kalshi_smoke_script_loads_env_files_and_exposes_operator_flags() -> None:
    repo_root = _repo_root()
    script = repo_root / "scripts" / "ops" / "kalshi_nyc_weather_smoke.py"
    text = script.read_text(encoding="utf-8")

    assert "DEFAULT_ENV_PATHS" in text
    assert "--env-file" in text
    assert "--environment" in text
    assert "--market-ticker" in text
    assert "Loaded env files:" in text
    assert "Using the current process environment only." in text
    assert "KALSHI_PRIVATE_KEY_PATH" in text


def test_ops_readme_documents_kalshi_env_loading_and_market_override() -> None:
    repo_root = _repo_root()
    readme = repo_root / "scripts" / "ops" / "README.md"
    text = readme.read_text(encoding="utf-8")
    kalshi_weather_section = text.split("## Kalshi NYC Weather Smoke Script", 1)[1].split(
        "## Demo Broker Trading Lifecycle Smoke",
        1,
    )[0]

    assert "mirrors the env-file loading pattern used by the Schwab" in kalshi_weather_section
    assert "KALSHI_DEMO_API_KEY_ID" not in kalshi_weather_section
    assert "KALSHI_LIVE_API_KEY_ID" in kalshi_weather_section
    assert "--market-ticker" in kalshi_weather_section
    assert "--env-file" in kalshi_weather_section


def test_demo_trading_lifecycle_smoke_exposes_demo_safety_controls() -> None:
    repo_root = _repo_root()
    script = repo_root / "scripts" / "ops" / "demo_trading_lifecycle_smoke.py"
    text = script.read_text(encoding="utf-8")

    assert "--provider" in text
    assert "--environment" in text
    assert "--monitor-seconds" in text
    assert "--sample-interval-seconds" in text
    assert "--acknowledge-demo-trade" in text
    assert "Refusing to trade without --acknowledge-demo-trade." in text
    assert "Alpaca lifecycle smoke supports only --environment paper." in text
    assert "Kalshi lifecycle smoke supports only --environment demo." in text
    assert "KALSHI_DEMO_API_KEY_ID" in text
    assert "KALSHI_DEMO_PRIVATE_KEY_PEM" in text
    assert "--kalshi-side" in text


def test_ops_readme_documents_demo_trading_lifecycle_smoke() -> None:
    repo_root = _repo_root()
    readme = repo_root / "scripts" / "ops" / "README.md"
    text = readme.read_text(encoding="utf-8")

    assert "demo_trading_lifecycle_smoke.py" in text
    assert "--acknowledge-demo-trade" in text
    assert "Alpaca `paper`" in text
    assert "Kalshi `demo`" in text
    assert "reduce-only sell" in text
