from __future__ import annotations

import os
import re
from datetime import date, datetime
from typing import Any, Iterable, Optional

from psycopg.rows import dict_row

from asset_allocation_contracts.market_signals import (
    MARKET_SIGNAL_EXCLUDED_QUIVER_TABLES,
    MARKET_SIGNAL_SUPPORTED_SOURCES,
    MarketSignalActivityType,
    MarketSignalQualityFlag,
    MarketSignalSource,
    SignalActivityDataQuality,
    SignalActivityEvent,
    SignalActivityFreshness,
    SignalActivityPlot,
    SignalActivityPlotPoint,
    SignalActivityScreenResponse,
)
from asset_allocation_runtime_common.foundation.postgres import connect

_SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9._-]{0,15}$")

_SOURCE_LABELS: dict[MarketSignalSource, str] = {
    "congressional_trading": "Congressional Trading",
    "insider_trading": "Insider Trading",
    "wall_street_bets": "WallStreetBets",
}

_SOURCE_ORDER: dict[MarketSignalSource, int] = {
    "congressional_trading": 0,
    "insider_trading": 1,
    "wall_street_bets": 2,
}

_INSIDER_REQUIRED_COLUMNS = ("buy_count_1d", "sell_count_1d", "notional_proxy_1d")
_WSB_REQUIRED_COLUMNS = ("mentions_1d", "active_symbol_count_1d")


def _normalize_symbol(symbol: Optional[str]) -> Optional[str]:
    if symbol is None:
        return None
    normalized = str(symbol or "").strip().upper()
    if not normalized:
        return None
    if not _SYMBOL_RE.fullmatch(normalized):
        raise ValueError(f"Invalid symbol {symbol!r}.")
    return normalized


def _date_or_none(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _datetime_or_none(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    text = str(value).strip()
    if not text:
        return None
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _quality_flags(*values: bool | tuple[bool, MarketSignalQualityFlag]) -> list[MarketSignalQualityFlag]:
    flags: list[MarketSignalQualityFlag] = []
    for value in values:
        if isinstance(value, tuple):
            include, flag = value
            if include and flag not in flags:
                flags.append(flag)
    return flags


def _mapping_quality(mapping_status: str | None, confidence: float | None = None) -> list[MarketSignalQualityFlag]:
    status = str(mapping_status or "").strip().lower()
    return _quality_flags(
        (not status or status == "unknown", "missing_symbol"),
        (status in {"pending_review", "unmapped"}, "unmapped_symbol"),
        (confidence is not None and confidence < 0.6, "low_confidence_mapping"),
    )


def _normalize_sources(sources: Optional[Iterable[str]]) -> list[MarketSignalSource]:
    if not sources:
        return list(MARKET_SIGNAL_SUPPORTED_SOURCES)
    normalized: list[MarketSignalSource] = []
    for raw_source in sources:
        for part in str(raw_source or "").split(","):
            source = part.strip().lower().replace("-", "_").replace(" ", "_")
            if source == "wallstreetbets":
                source = "wall_street_bets"
            if source not in MARKET_SIGNAL_SUPPORTED_SOURCES:
                raise ValueError(f"Unsupported Market Signals source: {raw_source!r}.")
            if source not in normalized:
                normalized.append(source)  # type: ignore[arg-type]
    if not normalized:
        raise ValueError("At least one Market Signals source is required.")
    return sorted(normalized, key=lambda source: _SOURCE_ORDER[source])


def _normalize_text_filters(values: Optional[Iterable[str]]) -> list[str]:
    out: list[str] = []
    for value in values or ():
        for part in str(value or "").split(","):
            normalized = part.strip().lower().replace("-", "_").replace(" ", "_")
            if normalized:
                out.append(normalized)
    return list(dict.fromkeys(out))


def _midpoint(lower: Any, upper: Any) -> float | None:
    try:
        lower_value = float(lower) if lower is not None else None
        upper_value = float(upper) if upper is not None else None
    except Exception:
        return None
    if lower_value is None and upper_value is None:
        return None
    if lower_value is None:
        return upper_value
    if upper_value is None:
        return lower_value
    return (lower_value + upper_value) / 2.0


class MarketSignalsRepository:
    def __init__(self, dsn: Optional[str] = None) -> None:
        self.dsn = (dsn or os.environ.get("POSTGRES_DSN") or "").strip()

    def _require_dsn(self) -> str:
        if not self.dsn:
            raise ValueError("Postgres is required for Market Signals.")
        return self.dsn

    def _fetch_rows(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        with connect(self._require_dsn()) as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(sql, tuple(params))
                rows = cur.fetchall()
        return [dict(row) for row in rows]

    def _fetch_value(self, sql: str, params: Iterable[Any] = ()) -> Any:
        with connect(self._require_dsn()) as conn:
            with conn.cursor() as cur:
                cur.execute(sql, tuple(params))
                row = cur.fetchone()
        return row[0] if row else None

    def _missing_columns(self, *, schema_name: str, table_name: str, columns: tuple[str, ...]) -> list[str]:
        regclass = self._fetch_value("SELECT to_regclass(%s)", (f"{schema_name}.{table_name}",))
        if regclass is None:
            return list(columns)
        rows = self._fetch_rows(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = %s
              AND table_name = %s
              AND column_name = ANY(%s)
            """,
            (schema_name, table_name, list(columns)),
        )
        available = {str(row["column_name"]) for row in rows}
        return [column for column in columns if column not in available]

    def get_activity(
        self,
        *,
        sources: Optional[Iterable[str]] = None,
        from_date: date | None = None,
        to_date: date | None = None,
        symbol: str | None = None,
        query: str | None = None,
        activity_types: Optional[Iterable[str]] = None,
        mapping_statuses: Optional[Iterable[str]] = None,
        minimum_size: float | None = None,
        minimum_count: int | None = None,
        limit: int = 250,
        offset: int = 0,
    ) -> SignalActivityScreenResponse:
        if from_date and to_date and from_date > to_date:
            raise ValueError("from_date must be <= to_date.")

        selected_sources = _normalize_sources(sources)
        normalized_symbol = _normalize_symbol(symbol)
        activity_filters = _normalize_text_filters(activity_types)
        mapping_filters = _normalize_text_filters(mapping_statuses)

        plots: list[SignalActivityPlot] = []
        events: list[SignalActivityEvent] = []
        freshness: list[SignalActivityFreshness] = []
        quality: list[SignalActivityDataQuality] = []

        if "congressional_trading" in selected_sources:
            congress = self._build_congressional_activity(
                from_date=from_date,
                to_date=to_date,
                symbol=normalized_symbol,
                query=query,
                activity_types=activity_filters,
                mapping_statuses=mapping_filters,
                minimum_size=minimum_size,
                minimum_count=minimum_count,
            )
            plots.append(congress[0])
            events.extend(congress[1])
            freshness.append(congress[2])
            quality.append(congress[3])

        if "insider_trading" in selected_sources:
            insider = self._build_insider_activity(
                from_date=from_date,
                to_date=to_date,
                symbol=normalized_symbol,
                query=query,
                activity_types=activity_filters,
                minimum_size=minimum_size,
                minimum_count=minimum_count,
            )
            plots.append(insider[0])
            events.extend(insider[1])
            freshness.append(insider[2])
            quality.append(insider[3])

        if "wall_street_bets" in selected_sources:
            wsb = self._build_wall_street_bets_activity(
                from_date=from_date,
                to_date=to_date,
                symbol=normalized_symbol,
                query=query,
                minimum_size=minimum_size,
                minimum_count=minimum_count,
            )
            plots.append(wsb[0])
            events.extend(wsb[1])
            freshness.append(wsb[2])
            quality.append(wsb[3])

        events.sort(key=lambda event: (event.activity_date, event.source, event.symbol or ""), reverse=True)
        total_events = len(events)
        paged_events = events[int(offset) : int(offset) + int(limit)]

        return SignalActivityScreenResponse(
            plots=plots,
            events=paged_events,
            freshness=freshness,
            data_quality=quality,
            total_events=total_events,
            limit=int(limit),
            offset=int(offset),
        )

    def _congressional_filters(
        self,
        *,
        from_date: date | None,
        to_date: date | None,
        symbol: str | None,
        query: str | None,
        activity_types: list[str],
        mapping_statuses: list[str],
    ) -> tuple[str, list[Any]]:
        filters = ["COALESCE(filed_at, notified_at, traded_at) IS NOT NULL"]
        params: list[Any] = []
        if from_date:
            filters.append("COALESCE(filed_at, notified_at, traded_at)::date >= %s")
            params.append(from_date)
        if to_date:
            filters.append("COALESCE(filed_at, notified_at, traded_at)::date <= %s")
            params.append(to_date)
        if symbol:
            filters.append("issuer_ticker = %s")
            params.append(symbol)
        if query and query.strip():
            pattern = f"%{query.strip()}%"
            filters.append("(issuer_ticker ILIKE %s OR issuer_name ILIKE %s OR asset_name ILIKE %s OR member_name ILIKE %s)")
            params.extend([pattern, pattern, pattern, pattern])
        if activity_types:
            mapped = []
            if "purchase" in activity_types:
                mapped.append("purchase")
            if "sale" in activity_types:
                mapped.extend(["sale", "partial_sale"])
            if mapped:
                filters.append("transaction_type = ANY(%s)")
                params.append(mapped)
        if mapping_statuses:
            filters.append("mapping_status = ANY(%s)")
            params.append(mapping_statuses)
        return " AND ".join(filters), params

    def _build_congressional_activity(
        self,
        *,
        from_date: date | None,
        to_date: date | None,
        symbol: str | None,
        query: str | None,
        activity_types: list[str],
        mapping_statuses: list[str],
        minimum_size: float | None,
        minimum_count: int | None,
    ) -> tuple[SignalActivityPlot, list[SignalActivityEvent], SignalActivityFreshness, SignalActivityDataQuality]:
        source: MarketSignalSource = "congressional_trading"
        where_sql, params = self._congressional_filters(
            from_date=from_date,
            to_date=to_date,
            symbol=symbol,
            query=query,
            activity_types=activity_types,
            mapping_statuses=mapping_statuses,
        )

        rows = self._fetch_rows(
            f"""
            SELECT
                event_id,
                member_name,
                transaction_type,
                asset_name,
                issuer_name,
                issuer_ticker,
                amount_lower_usd,
                amount_upper_usd,
                amount_bucket_label,
                confidence,
                mapping_status,
                late_filing_days,
                updated_at,
                COALESCE(filed_at, notified_at, traded_at) AS activity_time,
                CASE
                  WHEN filed_at IS NOT NULL THEN 'filed_at'
                  WHEN notified_at IS NOT NULL THEN 'notified_at'
                  ELSE 'event_time'
                END AS date_basis
            FROM gold.government_signal_congress_events
            WHERE {where_sql}
            ORDER BY COALESCE(filed_at, notified_at, traded_at) DESC, event_id DESC
            """,
            params,
        )

        events: list[SignalActivityEvent] = []
        daily: dict[date, dict[str, Any]] = {}
        latest_activity: date | None = None
        latest_updated: datetime | None = None
        mapped_symbols: set[str] = set()
        missing_symbol_count = 0
        unmapped_symbol_count = 0

        for row in rows:
            activity_day = _date_or_none(row.get("activity_time"))
            if activity_day is None:
                continue
            midpoint = _midpoint(row.get("amount_lower_usd"), row.get("amount_upper_usd"))
            if minimum_size is not None and midpoint is not None and midpoint < minimum_size:
                continue
            ticker = str(row.get("issuer_ticker") or "").strip().upper() or None
            mapping_status = str(row.get("mapping_status") or "unknown").strip().lower()
            confidence = float(row["confidence"]) if row.get("confidence") is not None else None
            transaction_type = str(row.get("transaction_type") or "unknown").strip().lower()
            is_buy = transaction_type == "purchase"
            is_sell = transaction_type in {"sale", "partial_sale"}
            flags = _mapping_quality(mapping_status, confidence)
            if midpoint is None:
                flags.append("missing_amount_proxy")
            else:
                flags.append("amount_range_midpoint_proxy")
            activity_type: MarketSignalActivityType = "purchase" if is_buy else "sale" if is_sell else "unknown"
            size_unit = "usd_midpoint_proxy" if midpoint is not None else "activity_count"
            size_value = midpoint if midpoint is not None else 1.0

            events.append(
                SignalActivityEvent(
                    event_id=str(row["event_id"]),
                    source=source,
                    activity_date=activity_day,
                    date_basis=str(row.get("date_basis") or "unknown"),  # type: ignore[arg-type]
                    event_time=_datetime_or_none(row.get("activity_time")),
                    symbol=ticker,
                    issuer_name=row.get("issuer_name"),
                    actor_name=row.get("member_name"),
                    asset_name=row.get("asset_name"),
                    activity_type=activity_type,
                    activity_label=str(row.get("transaction_type") or "Congressional disclosure").replace("_", " ").title(),
                    size_value=size_value,
                    size_unit=size_unit,  # type: ignore[arg-type]
                    amount_lower_usd=row.get("amount_lower_usd"),
                    amount_upper_usd=row.get("amount_upper_usd"),
                    amount_bucket_label=row.get("amount_bucket_label"),
                    source_detail="Government signal congressional event",
                    mapping_status=mapping_status if mapping_status else "unknown",  # type: ignore[arg-type]
                    confidence=confidence,
                    late_filing_days=row.get("late_filing_days"),
                    quality_flags=flags,
                    updated_at=_datetime_or_none(row.get("updated_at")),
                )
            )

            bucket = daily.setdefault(
                activity_day,
                {
                    "activity_count": 0,
                    "size_value": 0.0,
                    "active_symbols": set(),
                    "mapped_symbols": set(),
                    "missing_symbols": 0,
                    "buy_count": 0,
                    "sell_count": 0,
                    "lower": 0.0,
                    "upper": 0.0,
                    "midpoint": 0.0,
                    "net": 0.0,
                    "flags": set(),
                },
            )
            bucket["activity_count"] += 1
            bucket["buy_count"] += int(is_buy)
            bucket["sell_count"] += int(is_sell)
            if midpoint is not None:
                bucket["size_value"] += midpoint
                bucket["midpoint"] += midpoint
                bucket["net"] += midpoint if is_buy else -midpoint if is_sell else 0.0
            if row.get("amount_lower_usd") is not None:
                bucket["lower"] += float(row["amount_lower_usd"])
            if row.get("amount_upper_usd") is not None:
                bucket["upper"] += float(row["amount_upper_usd"])
            for flag in flags:
                bucket["flags"].add(flag)
            if ticker:
                bucket["active_symbols"].add(ticker)
                if mapping_status == "mapped":
                    bucket["mapped_symbols"].add(ticker)
                    mapped_symbols.add(ticker)
                elif mapping_status in {"pending_review", "unmapped"}:
                    unmapped_symbol_count += 1
            else:
                bucket["missing_symbols"] += 1
                missing_symbol_count += 1
            updated_at = _datetime_or_none(row.get("updated_at"))
            if latest_updated is None or (updated_at and updated_at > latest_updated):
                latest_updated = updated_at
            latest_activity = max(latest_activity, activity_day) if latest_activity else activity_day

        points: list[SignalActivityPlotPoint] = []
        for activity_day, bucket in sorted(daily.items()):
            if minimum_count is not None and bucket["activity_count"] < minimum_count:
                continue
            point_flags = sorted(bucket["flags"])
            points.append(
                SignalActivityPlotPoint(
                    source=source,
                    activity_date=activity_day,
                    date_basis="filed_at",
                    activity_count=int(bucket["activity_count"]),
                    size_value=float(bucket["size_value"]) if bucket["size_value"] else None,
                    size_unit="usd_midpoint_proxy" if bucket["size_value"] else "activity_count",
                    active_symbol_count=len(bucket["active_symbols"]),
                    mapped_symbol_count=len(bucket["mapped_symbols"]),
                    missing_symbol_count=int(bucket["missing_symbols"]),
                    buy_count=int(bucket["buy_count"]),
                    sell_count=int(bucket["sell_count"]),
                    amount_lower_usd_sum=float(bucket["lower"]) if bucket["lower"] else None,
                    amount_upper_usd_sum=float(bucket["upper"]) if bucket["upper"] else None,
                    amount_midpoint_proxy_usd_sum=float(bucket["midpoint"]) if bucket["midpoint"] else None,
                    net_amount_midpoint_proxy_usd=float(bucket["net"]) if bucket["midpoint"] else None,
                    quality_flags=point_flags if point_flags else ["amount_range_midpoint_proxy"],
                )
            )

        return (
            SignalActivityPlot(source=source, label=_SOURCE_LABELS[source], size_unit="usd_midpoint_proxy", points=points),
            events,
            SignalActivityFreshness(source=source, latest_activity_date=latest_activity, latest_updated_at=latest_updated),
            SignalActivityDataQuality(
                source=source,
                row_count=len(rows),
                mapped_symbol_count=len(mapped_symbols),
                missing_symbol_count=missing_symbol_count,
                unmapped_symbol_count=unmapped_symbol_count,
                excluded_tables=list(MARKET_SIGNAL_EXCLUDED_QUIVER_TABLES),
            ),
        )

    def _build_insider_activity(
        self,
        *,
        from_date: date | None,
        to_date: date | None,
        symbol: str | None,
        query: str | None,
        activity_types: list[str],
        minimum_size: float | None,
        minimum_count: int | None,
    ) -> tuple[SignalActivityPlot, list[SignalActivityEvent], SignalActivityFreshness, SignalActivityDataQuality]:
        source: MarketSignalSource = "insider_trading"
        missing = self._missing_columns(schema_name="gold", table_name="quiver_insider_trading_daily", columns=_INSIDER_REQUIRED_COLUMNS)
        if missing:
            reason = f"Missing daily metric columns: {', '.join(missing)}."
            flags: list[MarketSignalQualityFlag] = ["missing_daily_measure", "source_unavailable"]
            return (
                SignalActivityPlot(source=source, label=_SOURCE_LABELS[source], size_unit="unavailable", unavailable_reason=reason, quality_flags=flags),
                [],
                SignalActivityFreshness(source=source, stale=True, unavailable_reason=reason),
                SignalActivityDataQuality(source=source, unavailable_metric_columns=missing, quality_flags=flags),
            )

        filters = ["1=1"]
        params: list[Any] = []
        if from_date:
            filters.append("as_of_date >= %s")
            params.append(from_date)
        if to_date:
            filters.append("as_of_date <= %s")
            params.append(to_date)
        if symbol:
            filters.append("symbol = %s")
            params.append(symbol)
        if query and query.strip():
            filters.append("symbol ILIKE %s")
            params.append(f"%{query.strip()}%")
        rows = self._fetch_rows(
            f"""
            SELECT as_of_date, symbol, buy_count_1d, sell_count_1d, notional_proxy_1d
            FROM gold.quiver_insider_trading_daily
            WHERE {' AND '.join(filters)}
            ORDER BY as_of_date DESC, symbol
            """,
            params,
        )
        rows = [
            row
            for row in rows
            if ("purchase" not in activity_types or int(row.get("buy_count_1d") or 0) > 0)
            and ("sale" not in activity_types or int(row.get("sell_count_1d") or 0) > 0)
        ]
        return self._build_daily_feature_activity(
            source=source,
            rows=rows,
            count_fields=("buy_count_1d", "sell_count_1d"),
            size_field="notional_proxy_1d",
            size_unit="usd_notional_proxy",
            base_flags=["notional_proxy"],
            minimum_size=minimum_size,
            minimum_count=minimum_count,
        )

    def _build_wall_street_bets_activity(
        self,
        *,
        from_date: date | None,
        to_date: date | None,
        symbol: str | None,
        query: str | None,
        minimum_size: float | None,
        minimum_count: int | None,
    ) -> tuple[SignalActivityPlot, list[SignalActivityEvent], SignalActivityFreshness, SignalActivityDataQuality]:
        source: MarketSignalSource = "wall_street_bets"
        missing = self._missing_columns(schema_name="gold", table_name="quiver_wall_street_bets_daily", columns=_WSB_REQUIRED_COLUMNS)
        if missing:
            reason = f"Missing daily metric columns: {', '.join(missing)}."
            flags: list[MarketSignalQualityFlag] = ["missing_daily_measure", "source_unavailable"]
            return (
                SignalActivityPlot(source=source, label=_SOURCE_LABELS[source], size_unit="unavailable", unavailable_reason=reason, quality_flags=flags),
                [],
                SignalActivityFreshness(source=source, stale=True, unavailable_reason=reason),
                SignalActivityDataQuality(source=source, unavailable_metric_columns=missing, quality_flags=flags),
            )

        filters = ["1=1"]
        params: list[Any] = []
        if from_date:
            filters.append("as_of_date >= %s")
            params.append(from_date)
        if to_date:
            filters.append("as_of_date <= %s")
            params.append(to_date)
        if symbol:
            filters.append("symbol = %s")
            params.append(symbol)
        if query and query.strip():
            filters.append("symbol ILIKE %s")
            params.append(f"%{query.strip()}%")
        rows = self._fetch_rows(
            f"""
            SELECT as_of_date, symbol, mentions_1d, active_symbol_count_1d
            FROM gold.quiver_wall_street_bets_daily
            WHERE {' AND '.join(filters)}
            ORDER BY as_of_date DESC, symbol
            """,
            params,
        )
        return self._build_daily_feature_activity(
            source=source,
            rows=rows,
            count_fields=("mentions_1d",),
            size_field="mentions_1d",
            size_unit="mentions",
            base_flags=["mentions_not_dollars"],
            active_symbol_field="active_symbol_count_1d",
            minimum_size=minimum_size,
            minimum_count=minimum_count,
        )

    def _build_daily_feature_activity(
        self,
        *,
        source: MarketSignalSource,
        rows: list[dict[str, Any]],
        count_fields: tuple[str, ...],
        size_field: str,
        size_unit: str,
        base_flags: list[MarketSignalQualityFlag],
        minimum_size: float | None,
        minimum_count: int | None,
        active_symbol_field: str | None = None,
    ) -> tuple[SignalActivityPlot, list[SignalActivityEvent], SignalActivityFreshness, SignalActivityDataQuality]:
        events: list[SignalActivityEvent] = []
        daily: dict[date, dict[str, Any]] = {}
        latest_activity: date | None = None

        for row in rows:
            activity_day = _date_or_none(row.get("as_of_date"))
            if activity_day is None:
                continue
            activity_count = sum(int(row.get(field) or 0) for field in count_fields)
            size_value = float(row.get(size_field) or 0.0)
            if minimum_size is not None and size_value < minimum_size:
                continue
            if minimum_count is not None and activity_count < minimum_count:
                continue
            symbol = str(row.get("symbol") or "").strip().upper() or None
            if source == "insider_trading":
                buy_count = int(row.get("buy_count_1d") or 0)
                sell_count = int(row.get("sell_count_1d") or 0)
                activity_type: MarketSignalActivityType = (
                    "purchase" if buy_count and not sell_count else "sale" if sell_count and not buy_count else "mixed"
                )
                label = f"{buy_count} buy / {sell_count} sell"
            else:
                buy_count = 0
                sell_count = 0
                activity_type = "mention"
                label = f"{int(size_value)} mentions"
            flags = list(base_flags)
            events.append(
                SignalActivityEvent(
                    event_id=f"{source}:{activity_day.isoformat()}:{symbol or 'UNKNOWN'}",
                    source=source,
                    activity_date=activity_day,
                    date_basis="as_of_date" if source == "insider_trading" else "event_time",
                    symbol=symbol,
                    activity_type=activity_type,
                    activity_label=label,
                    size_value=size_value if size_value else None,
                    size_unit=size_unit,  # type: ignore[arg-type]
                    source_detail="Quiver gold daily feature row",
                    mapping_status="mapped" if symbol else "unknown",
                    quality_flags=flags if symbol else [*flags, "missing_symbol"],
                )
            )
            bucket = daily.setdefault(
                activity_day,
                {
                    "activity_count": 0,
                    "size_value": 0.0,
                    "active_symbols": set(),
                    "mapped_symbols": set(),
                    "buy_count": 0,
                    "sell_count": 0,
                    "mention_count": 0,
                },
            )
            bucket["activity_count"] += activity_count
            bucket["size_value"] += size_value
            bucket["buy_count"] += buy_count
            bucket["sell_count"] += sell_count
            if source == "wall_street_bets":
                bucket["mention_count"] += int(size_value)
            if symbol:
                bucket["active_symbols"].add(symbol)
                bucket["mapped_symbols"].add(symbol)
            if active_symbol_field:
                bucket["active_symbol_count"] = int(bucket.get("active_symbol_count", 0)) + int(row.get(active_symbol_field) or 0)
            latest_activity = max(latest_activity, activity_day) if latest_activity else activity_day

        points: list[SignalActivityPlotPoint] = []
        for activity_day, bucket in sorted(daily.items()):
            active_symbol_count = int(bucket.get("active_symbol_count", len(bucket["active_symbols"])))
            points.append(
                SignalActivityPlotPoint(
                    source=source,
                    activity_date=activity_day,
                    date_basis="as_of_date" if source == "insider_trading" else "event_time",
                    activity_count=int(bucket["activity_count"]),
                    size_value=float(bucket["size_value"]) if bucket["size_value"] else None,
                    size_unit=size_unit,  # type: ignore[arg-type]
                    active_symbol_count=active_symbol_count,
                    mapped_symbol_count=len(bucket["mapped_symbols"]),
                    buy_count=int(bucket["buy_count"]),
                    sell_count=int(bucket["sell_count"]),
                    mention_count=int(bucket["mention_count"]),
                    notional_proxy_usd=float(bucket["size_value"]) if source == "insider_trading" and bucket["size_value"] else None,
                    quality_flags=list(base_flags),
                )
            )

        return (
            SignalActivityPlot(source=source, label=_SOURCE_LABELS[source], size_unit=size_unit, points=points),  # type: ignore[arg-type]
            events,
            SignalActivityFreshness(source=source, latest_activity_date=latest_activity),
            SignalActivityDataQuality(
                source=source,
                row_count=len(rows),
                mapped_symbol_count=len({event.symbol for event in events if event.symbol}),
                missing_symbol_count=sum(1 for event in events if not event.symbol),
            ),
        )
