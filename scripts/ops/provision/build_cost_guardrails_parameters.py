from __future__ import annotations

import argparse
import json
import os
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


DEFAULT_CONTACT_EMAIL = "rdprokes@gmail.com"
DEFAULT_RESOURCE_GROUP = "AssetAllocationRG"
DEFAULT_ANOMALY_ALERT_HOUR_OF_DAY = 13


def default_budget_definitions() -> list[dict[str, Any]]:
    return [
        {
            "name": "asset-allocation-container-apps",
            "amount": 150,
            "meterCategories": ["Container Apps"],
            "actualThreshold": 80,
            "forecastThreshold": 100,
        },
        {
            "name": "asset-allocation-monitoring",
            "amount": 30,
            "meterCategories": ["Azure Monitor"],
            "actualThreshold": 80,
            "forecastThreshold": 100,
        },
        {
            "name": "asset-allocation-storage",
            "amount": 40,
            "meterCategories": ["Storage"],
            "actualThreshold": 80,
            "forecastThreshold": 100,
        },
        {
            "name": "asset-allocation-container-registry",
            "amount": 20,
            "meterCategories": ["Container Registry"],
            "actualThreshold": 80,
            "forecastThreshold": 100,
        },
        {
            "name": "asset-allocation-postgres",
            "amount": 50,
            "meterCategories": ["Azure Database for PostgreSQL"],
            "actualThreshold": 80,
            "forecastThreshold": 100,
        },
    ]


def build_parameter_payload(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    values = os.environ if env is None else env
    contact_emails = _contact_emails(values)
    start_date = _first_value(values, "COST_GUARDRAILS_START_DATE") or _default_start_date()
    end_date = _first_value(values, "COST_GUARDRAILS_END_DATE") or _default_end_date(start_date)
    _validate_scheduled_action_dates(start_date, end_date)

    return {
        "$schema": "https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#",
        "contentVersion": "1.0.0.0",
        "parameters": {
            "contactEmails": {"value": contact_emails},
            "notificationEmail": {
                "value": _first_value(values, "COST_GUARDRAILS_NOTIFICATION_EMAIL") or contact_emails[0]
            },
            "startDate": {"value": start_date},
            "endDate": {"value": end_date},
            "resourceGroupFilterValues": {
                "value": [
                    _first_value(values, "COST_GUARDRAILS_RESOURCE_GROUP", "RESOURCE_GROUP") or DEFAULT_RESOURCE_GROUP
                ]
            },
            "budgetDefinitions": {"value": _budget_definitions(values)},
            "anomalyAlertEnabled": {
                "value": _bool_value(
                    _first_value(values, "COST_GUARDRAILS_ANOMALY_ALERT_ENABLED"),
                    default=True,
                )
            },
            "anomalyAlertHourOfDay": {
                "value": _hour_of_day(_first_value(values, "COST_GUARDRAILS_ANOMALY_ALERT_HOUR_OF_DAY"))
            },
        },
    }


def _first_value(values: Mapping[str, str], *names: str) -> str:
    for name in names:
        value = values.get(name, "").strip()
        if value:
            return value
    return ""


def _contact_emails(values: Mapping[str, str]) -> list[str]:
    raw_json = _first_value(values, "COST_GUARDRAILS_CONTACT_EMAILS_JSON")
    if raw_json:
        parsed = json.loads(raw_json)
        if not isinstance(parsed, list):
            raise ValueError("COST_GUARDRAILS_CONTACT_EMAILS_JSON must be a JSON array.")
        emails = [_clean_email(item) for item in parsed]
    else:
        raw = _first_value(values, "COST_GUARDRAILS_CONTACT_EMAILS")
        emails = [_clean_email(item) for item in raw.replace(";", ",").split(",") if item.strip()]

    emails = [email for email in emails if email]
    return emails or [DEFAULT_CONTACT_EMAIL]


def _clean_email(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("Cost guardrail contact emails must be strings.")
    email = value.strip()
    if email and "@" not in email:
        raise ValueError(f"Cost guardrail contact email is not an email address: {email}")
    return email


def _budget_definitions(values: Mapping[str, str]) -> list[dict[str, Any]]:
    raw = _first_value(values, "COST_GUARDRAILS_BUDGET_DEFINITIONS_JSON")
    if not raw:
        return default_budget_definitions()

    parsed = json.loads(raw)
    if not isinstance(parsed, list) or not parsed:
        raise ValueError("COST_GUARDRAILS_BUDGET_DEFINITIONS_JSON must be a non-empty JSON array.")

    return [_validated_budget_definition(item) for item in parsed]


def _validated_budget_definition(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise ValueError("Each cost guardrail budget definition must be an object.")

    name = item.get("name")
    meter_categories = item.get("meterCategories")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Each cost guardrail budget definition requires a non-empty name.")
    if "amount" not in item:
        raise ValueError(f"Budget definition '{name}' requires an amount.")
    if not isinstance(meter_categories, list) or not meter_categories:
        raise ValueError(f"Budget definition '{name}' requires at least one meter category.")
    if not all(isinstance(category, str) and category.strip() for category in meter_categories):
        raise ValueError(f"Budget definition '{name}' meter categories must be non-empty strings.")

    budget = {
        "name": name.strip(),
        "amount": int(item["amount"]),
        "meterCategories": [category.strip() for category in meter_categories],
    }
    if "actualThreshold" in item:
        budget["actualThreshold"] = int(item["actualThreshold"])
    if "forecastThreshold" in item:
        budget["forecastThreshold"] = int(item["forecastThreshold"])
    return budget


def _bool_value(raw: str, *, default: bool) -> bool:
    if not raw:
        return default
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"Invalid boolean value for COST_GUARDRAILS_ANOMALY_ALERT_ENABLED: {raw}")


def _hour_of_day(raw: str) -> int:
    if not raw:
        return DEFAULT_ANOMALY_ALERT_HOUR_OF_DAY
    hour = int(raw)
    if hour < 0 or hour > 23:
        raise ValueError("COST_GUARDRAILS_ANOMALY_ALERT_HOUR_OF_DAY must be between 0 and 23.")
    return hour


def _default_start_date() -> str:
    now = datetime.now(timezone.utc)
    return f"{now.year:04d}-{now.month:02d}-01T00:00:00Z"


def _default_end_date(start_date: str) -> str:
    start = datetime.strptime(start_date, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    end = _add_years(start, 5)
    return f"{end.year:04d}-{end.month:02d}-{end.day:02d}T00:00:00Z"


def _validate_scheduled_action_dates(start_date: str, end_date: str) -> None:
    start = datetime.strptime(start_date, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    end = datetime.strptime(end_date, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    latest_allowed_end = _add_years(start, 5)
    if end < start:
        raise ValueError("COST_GUARDRAILS_END_DATE must be on or after COST_GUARDRAILS_START_DATE.")
    if end > latest_allowed_end:
        raise ValueError("COST_GUARDRAILS_END_DATE must be no more than 5 years after COST_GUARDRAILS_START_DATE.")


def _add_years(value: datetime, years: int) -> datetime:
    try:
        return value.replace(year=value.year + years)
    except ValueError:
        return value.replace(year=value.year + years, day=28)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build ARM parameters for cost guardrail deployment.")
    parser.add_argument("--output", required=True, type=Path, help="Destination ARM parameter file path.")
    args = parser.parse_args()

    payload = build_parameter_payload()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
