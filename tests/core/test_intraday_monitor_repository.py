from __future__ import annotations

from core import intraday_monitor_repository as repo


class _FakeCursor:
    def __init__(
        self,
        *,
        fetchone_results: list[tuple[object, ...]] | None = None,
        fetchall_results: list[list[tuple[object, ...]]] | None = None,
    ) -> None:
        self.fetchone_results = list(fetchone_results or [])
        self.fetchall_results = list(fetchall_results or [])
        self.execute_calls: list[tuple[str, object]] = []
        self.executemany_calls: list[tuple[str, object]] = []

    def __enter__(self) -> "_FakeCursor":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False

    def execute(self, sql: str, params=None) -> None:
        self.execute_calls.append((sql, params))

    def executemany(self, sql: str, params=None) -> None:
        self.executemany_calls.append((sql, params))

    def fetchone(self):
        if self.fetchone_results:
            return self.fetchone_results.pop(0)
        return None

    def fetchall(self):
        if self.fetchall_results:
            return self.fetchall_results.pop(0)
        return []


class _FakeConnection:
    def __init__(self, cursor: _FakeCursor) -> None:
        self._cursor = cursor

    def __enter__(self) -> "_FakeConnection":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False

    def cursor(self) -> _FakeCursor:
        return self._cursor


def test_get_intraday_health_summary_counts_only_session_open_due_runs(monkeypatch) -> None:
    cursor = _FakeCursor(
        fetchone_results=[
            (3, 2),
            (1,),
            (0,),
            (4,),
            (None,),
        ]
    )
    connection = _FakeConnection(cursor)
    due_calls: list[object] = []

    monkeypatch.setattr(repo, "connect", lambda _dsn: connection)
    monkeypatch.setattr(
        repo,
        "_list_currently_due_watchlists",
        lambda conn: due_calls.append(conn) or [("watch-open", 2, "us_equities_regular")],
    )
    monkeypatch.setattr(repo, "list_intraday_monitor_runs", lambda dsn, **kwargs: [])
    monkeypatch.setattr(repo, "list_intraday_refresh_batches", lambda dsn, **kwargs: [])

    summary = repo.get_intraday_health_summary("postgresql://user:pass@localhost/db")

    assert summary["watchlistCount"] == 3
    assert summary["enabledWatchlistCount"] == 2
    assert summary["dueRunBacklogCount"] == 2
    assert summary["failedRunCount"] == 0
    assert summary["staleSymbolCount"] == 4
    assert summary["refreshBatchBacklogAgeSeconds"] == 0.0
    assert len(due_calls) == 1


def test_append_intraday_watchlist_symbols_adds_symbols_and_queues_non_force_refresh_run(monkeypatch) -> None:
    cursor = _FakeCursor(
        fetchone_results=[("watch-1", True)],
        fetchall_results=[[("AAPL",), ("MSFT",)]],
    )
    connection = _FakeConnection(cursor)
    queued_run = repo.IntradayMonitorRunSummary(
        runId="run-1",
        watchlistId="watch-1",
        triggerKind="manual",
        status="queued",
        forceRefresh=False,
        symbolCount=3,
    )

    monkeypatch.setattr(repo, "connect", lambda _dsn: connection)
    monkeypatch.setattr(repo, "_assert_symbols_exist", lambda conn, symbols: None)
    monkeypatch.setattr(
        repo,
        "get_intraday_watchlist",
        lambda dsn, watchlist_id: repo.IntradayWatchlistDetail(
            watchlistId=watchlist_id,
            name="Tech Momentum",
            enabled=True,
            symbolCount=3,
            symbols=["AAPL", "MSFT", "NVDA"],
        ),
    )
    monkeypatch.setattr(repo, "get_intraday_monitor_run", lambda dsn, run_id: queued_run)

    result = repo.append_intraday_watchlist_symbols(
        "postgresql://user:pass@localhost/db",
        watchlist_id="watch-1",
        payload=repo.IntradayWatchlistSymbolAppendRequest(
            symbols=["msft", " nvda ", "AAPL"],
            reason=" operator add ",
        ),
        actor="operator@example.com",
        request_id="req-1",
    )

    assert result.addedSymbols == ["NVDA"]
    assert result.alreadyPresentSymbols == ["MSFT", "AAPL"]
    assert result.queuedRun is not None
    assert result.queuedRun.forceRefresh is False
    assert cursor.executemany_calls[0][1] == [("watch-1", "NVDA")]
    run_insert = next(call for call in cursor.execute_calls if repo._MONITOR_RUNS_TABLE in call[0])
    assert run_insert[1][3] is False
    audit_insert = next(call for call in cursor.execute_calls if repo._WATCHLIST_EVENTS_TABLE in call[0])
    assert audit_insert[1][2:] == (
        "operator@example.com",
        "req-1",
        "operator add",
        '["NVDA"]',
        '["MSFT","AAPL"]',
        2,
        3,
        '{"queueRun":true,"queuedRunId":"' + run_insert[1][0] + '","runSkippedReason":null}',
    )


def test_remove_intraday_watchlist_symbols_persists_audit_and_status_cleanup(monkeypatch) -> None:
    cursor = _FakeCursor(
        fetchone_results=[("watch-1",)],
        fetchall_results=[[("AAPL",), ("MSFT",), ("NVDA",)]],
    )
    connection = _FakeConnection(cursor)

    monkeypatch.setattr(repo, "connect", lambda _dsn: connection)
    monkeypatch.setattr(
        repo,
        "get_intraday_watchlist",
        lambda dsn, watchlist_id: repo.IntradayWatchlistDetail(
            watchlistId=watchlist_id,
            name="Tech Momentum",
            enabled=True,
            symbolCount=2,
            symbols=["AAPL", "NVDA"],
        ),
    )

    result = repo.remove_intraday_watchlist_symbols(
        "postgresql://user:pass@localhost/db",
        watchlist_id="watch-1",
        symbols=[" msft ", "TSLA", "MSFT"],
        actor="operator@example.com",
        request_id="req-remove-1",
        reason=" desk remove ",
    )

    assert result.symbols == ["AAPL", "NVDA"]
    delete_status = next(call for call in cursor.execute_calls if repo._SYMBOL_STATUS_TABLE in call[0])
    delete_symbol = next(call for call in cursor.execute_calls if "DELETE FROM core.intraday_watchlist_symbols" in call[0])
    assert delete_status[1] == ("watch-1", ["MSFT"])
    assert delete_symbol[1] == ("watch-1", ["MSFT"])
    audit_insert = next(call for call in cursor.execute_calls if repo._WATCHLIST_EVENTS_TABLE in call[0])
    assert audit_insert[1][2:] == (
        "operator@example.com",
        "req-remove-1",
        "desk remove",
        3,
        2,
        '{"absentSymbols":["TSLA"],"removedSymbols":["MSFT"],"requestedSymbols":["MSFT","TSLA"]}',
    )


def test_remove_intraday_watchlist_symbols_rejects_empty_watchlist(monkeypatch) -> None:
    cursor = _FakeCursor(
        fetchone_results=[("watch-1",)],
        fetchall_results=[[("AAPL",)]],
    )
    connection = _FakeConnection(cursor)

    monkeypatch.setattr(repo, "connect", lambda _dsn: connection)

    try:
        repo.remove_intraday_watchlist_symbols(
            "postgresql://user:pass@localhost/db",
            watchlist_id="watch-1",
            symbols=["AAPL"],
        )
    except ValueError as exc:
        assert str(exc) == "Intraday watchlists must retain at least one symbol."
    else:
        raise AssertionError("Expected empty watchlist removal to fail.")


def test_enqueue_intraday_on_demand_refresh_queues_only_unblocked_symbols(monkeypatch) -> None:
    cursor = _FakeCursor(
        fetchone_results=[
            (["AAPL", "MSFT", "NVDA"], ["AAPL", "MSFT"], ["NVDA"]),
        ]
    )
    connection = _FakeConnection(cursor)

    monkeypatch.setattr(repo, "connect", lambda _dsn: connection)

    summary = repo.enqueue_intraday_on_demand_refresh(
        "postgresql://user:pass@localhost/db",
        execution_name="intraday-on-demand-refresh-job-abc",
    )

    assert summary.enabledSymbolCount == 3
    assert summary.enqueuedSymbolCount == 2
    assert summary.skippedSymbolCount == 1
    assert summary.batchCount == 2
    assert summary.queuedSymbols == ["AAPL", "MSFT"]
    assert summary.skippedSymbols == ["NVDA"]

    run_insert = next(
        call
        for call in cursor.execute_calls
        if f"INSERT INTO {repo._MONITOR_RUNS_TABLE}" in call[0] and "'on_demand'" in call[0]
    )
    assert run_insert[1][1:] == (
        repo._ON_DEMAND_WATCHLIST_ID,
        "intraday-on-demand-refresh-job-abc",
        2,
        2,
        2,
    )
    batch_insert = cursor.executemany_calls[0]
    assert repo._REFRESH_BATCHES_TABLE in batch_insert[0]
    assert [row[4] for row in batch_insert[1]] == ['["AAPL"]', '["MSFT"]']
    status_insert = cursor.executemany_calls[1]
    assert repo._SYMBOL_STATUS_TABLE in status_insert[0]
    assert status_insert[1] == [
        (repo._ON_DEMAND_WATCHLIST_ID, "AAPL", run_insert[1][0]),
        (repo._ON_DEMAND_WATCHLIST_ID, "MSFT", run_insert[1][0]),
    ]


def test_enqueue_refresh_batches_groups_symbols_by_domain() -> None:
    cursor = _FakeCursor()
    connection = _FakeConnection(cursor)

    batch_count, symbol_count = repo._enqueue_refresh_batches(
        connection,
        run_id="run-1",
        watchlist_id="watch-1",
        refresh_requests=[
            repo.IntradayRefreshRequest(domain="market", symbols=["aapl", "AMZN"]),
            repo.IntradayRefreshRequest(domain="currency", symbols=["eurusd"]),
        ],
    )

    assert batch_count == 2
    assert symbol_count == 3
    batch_insert = cursor.executemany_calls[0]
    assert repo._REFRESH_BATCHES_TABLE in batch_insert[0]
    assert [(row[3], row[4], row[5]) for row in batch_insert[1]] == [
        ("currency", "E", '["EURUSD"]'),
        ("market", "A", '["AAPL","AMZN"]'),
    ]
    status_insert = cursor.executemany_calls[1]
    assert repo._SYMBOL_STATUS_TABLE in status_insert[0]
    assert status_insert[1] == [
        ("watch-1", "market", "AAPL", "run-1"),
        ("watch-1", "market", "AMZN", "run-1"),
        ("watch-1", "currency", "EURUSD", "run-1"),
    ]


def test_claim_next_intraday_refresh_batch_filters_by_domain(monkeypatch) -> None:
    cursor = _FakeCursor(fetchone_results=[("batch-currency",)])
    connection = _FakeConnection(cursor)
    expected_batch = repo.IntradayRefreshBatchSummary(
        batchId="batch-currency",
        runId="run-1",
        watchlistId="watch-1",
        domain="currency",
        bucketLetter="E",
        status="claimed",
        symbols=["EURUSD"],
        symbolCount=1,
    )

    monkeypatch.setattr(repo, "connect", lambda _dsn: connection)
    monkeypatch.setattr(repo, "get_intraday_refresh_batch", lambda dsn, batch_id: expected_batch)

    result = repo.claim_next_intraday_refresh_batch(
        "postgresql://user:pass@localhost/db",
        execution_name="intraday-currency-refresh-job-abc",
        domain="currency",
    )

    assert result is not None
    batch, claim_token = result
    assert batch.domain == "currency"
    claim_execute = cursor.execute_calls[0]
    assert "domain = %s" in claim_execute[0]
    assert claim_execute[1][0:2] == ("currency", "currency")
    assert claim_execute[1][2] == claim_token
    assert claim_execute[1][3] == "intraday-currency-refresh-job-abc"
