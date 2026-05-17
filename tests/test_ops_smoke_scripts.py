from __future__ import annotations

from pathlib import Path
from io import StringIO

from scripts.ops.schwab_account_data_smoke import EXIT_OK, EXIT_RECONNECT_REQUIRED, run_account_data_smoke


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


class FakeSchwabReadGateway:
    def __init__(self, *, connected: bool = True) -> None:
        self.connected = connected
        self.calls: list[str] = []

    def get_session_state(self):
        self.calls.append("session")
        return {
            "configured": True,
            "connected": self.connected,
            "pending_connect": False,
            "has_access_token": self.connected,
            "has_refresh_token": self.connected,
        }

    def get_account_numbers(self, *, subject):
        self.calls.append(f"account_numbers:{subject}")
        return [{"accountNumber": "123456789", "hashValue": "hash-123456789"}]

    def get_accounts(self, *, subject, fields=None):
        self.calls.append(f"accounts:{subject}:{fields}")
        return [{"securitiesAccount": {"accountNumber": "123456789"}}]

    def get_balance(self, *, account_number, subject):
        self.calls.append(f"balance:{account_number}:{subject}")
        return {"currentBalances": {"cashBalance": "100"}}

    def get_positions(self, *, account_number, subject):
        self.calls.append(f"positions:{account_number}:{subject}")
        return {"securitiesAccount": {"positions": [{"symbol": "MSFT"}]}}

    def list_orders(
        self,
        *,
        subject,
        account_number=None,
        max_results=None,
        from_entered_time=None,
        to_entered_time=None,
        status=None,
    ):
        self.calls.append(
            f"orders:{account_number}:{subject}:{max_results}:{bool(from_entered_time)}:{bool(to_entered_time)}:{status}"
        )
        return [{"orderId": "order-1", "status": "WORKING"}]

    def list_transactions(
        self,
        *,
        account_number,
        subject,
        start_date=None,
        end_date=None,
        types=None,
        symbol=None,
    ):
        self.calls.append(f"transactions:{account_number}:{subject}:{bool(start_date)}:{bool(end_date)}")
        return [{"activityId": "activity-1"}]

    def get_user_preference(self, *, subject):
        self.calls.append(f"user_preference:{subject}")
        return {"streamerInfo": []}


def test_schwab_account_data_smoke_uses_read_paths_only() -> None:
    gateway = FakeSchwabReadGateway()
    output = StringIO()

    result = run_account_data_smoke(
        gateway,
        subject="operator",
        account_limit=1,
        history_days=7,
        order_status="WORKING",
        output=output,
    )

    assert result == EXIT_OK
    assert gateway.calls == [
        "session",
        "account_numbers:operator",
        "accounts:operator:positions",
        "balance:hash-123456789:operator",
        "positions:hash-123456789:operator",
        "orders:hash-123456789:operator:10:True:True:WORKING",
        "transactions:hash-123456789:operator:True:True",
        "user_preference:operator",
    ]
    assert "***6789" in output.getvalue()
    assert "No Schwab preview, place, replace, or cancel calls were executed." in output.getvalue()


def test_schwab_account_data_smoke_stops_before_reads_when_reconnect_required() -> None:
    gateway = FakeSchwabReadGateway(connected=False)
    output = StringIO()

    result = run_account_data_smoke(
        gateway,
        subject="operator",
        account_limit=1,
        history_days=7,
        order_status="WORKING",
        output=output,
    )

    assert result == EXIT_RECONNECT_REQUIRED
    assert gateway.calls == ["session"]
    assert "reconnect_required" in output.getvalue()
