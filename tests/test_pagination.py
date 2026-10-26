"""Direct tests for ``backend.pagination.paginate``.

``paginate`` imports ``execute_query`` inside the function body, so each test
replaces ``backend.database.execute_query`` with a recording fake. No database
is involved: the assertions are on the SQL text and parameters handed to it.
"""

import pytest

from backend.pagination import paginate


def _recorder(calls):
    def fake(query, params=None):
        calls.append((query, params))
        if query.startswith("SELECT COUNT(*)"):
            return [{"total": 7}]
        return [{"id": 1}]

    return fake


def test_paginate_happy_path(monkeypatch):
    calls = []
    monkeypatch.setattr("backend.database.execute_query", _recorder(calls))

    result = paginate("SELECT * FROM t", None, 3, 20, "name", "asc")

    assert result == ([{"id": 1}], 7)
    assert len(calls) == 2
    assert calls[0][0] == "SELECT COUNT(*) AS total FROM (SELECT * FROM t) AS _count_subquery"
    assert calls[0][1] is None
    assert calls[1][0] == "SELECT * FROM t ORDER BY name ASC LIMIT :_limit OFFSET :_offset"
    assert calls[1][1] == {"_limit": 20, "_offset": 40}


@pytest.mark.parametrize(
    "payload",
    [
        "name; DROP TABLE t",
        "created_at--",
        "created_at/*",
        "name UNION SELECT password FROM users",
        "name, (SELECT 1)",
        "NAME",
        " name",
        "",
    ],
)
def test_sort_by_outside_whitelist_is_replaced_not_interpolated(monkeypatch, payload):
    # paginate's documented contract is fallback, not rejection: an unknown
    # sort_by becomes created_at. Assert the whole ORDER BY clause so a fallback
    # to any other column, or a payload that leaks into the SQL, fails.
    calls = []
    monkeypatch.setattr("backend.database.execute_query", _recorder(calls))

    paginate("SELECT * FROM t", None, 1, 10, payload, "asc")

    assert calls[1][0] == "SELECT * FROM t ORDER BY created_at ASC LIMIT :_limit OFFSET :_offset"
    assert all(payload not in query for query, _ in calls if payload)


def test_count_query_failure_propagates_and_skips_page_query(monkeypatch):
    calls = []

    def fake(query, *_):
        calls.append(query)
        raise RuntimeError("db down")

    monkeypatch.setattr("backend.database.execute_query", fake)

    with pytest.raises(RuntimeError, match="db down"):
        paginate("SELECT * FROM t", None, 1, 10, "name", "asc")

    assert len(calls) == 1
    assert calls[0].startswith("SELECT COUNT(*)")


def test_page_query_failure_propagates(monkeypatch):
    def fake(query, *_):
        if query.startswith("SELECT COUNT(*)"):
            return [{"total": 7}]
        raise RuntimeError("page query failed")

    monkeypatch.setattr("backend.database.execute_query", fake)

    with pytest.raises(RuntimeError, match="page query failed"):
        paginate("SELECT * FROM t", None, 1, 10, "name", "asc")


def test_malformed_count_row_raises_instead_of_reporting_zero(monkeypatch):
    # A count row without ``total`` is a driver/query bug; it must surface
    # rather than be reported as an empty result set.
    monkeypatch.setattr("backend.database.execute_query", lambda *_: [{"count": 7}])

    with pytest.raises(KeyError, match="total"):
        paginate("SELECT * FROM t", None, 1, 10, "name", "asc")


def test_caller_params_cannot_override_pagination_keys(monkeypatch):
    calls = []
    monkeypatch.setattr("backend.database.execute_query", _recorder(calls))

    paginate("SELECT * FROM t", {"_limit": 10_000, "_offset": 999}, 2, 10, "name", "asc")

    assert calls[1][1] == {"_limit": 10, "_offset": 10}


@pytest.mark.parametrize(
    ("sort_dir", "expected"),
    [
        ("asc", "ASC"),
        ("ASC", "ASC"),
        ("Desc", "DESC"),
        ("sideways", "DESC"),
        ("", "DESC"),
    ],
)
def test_sort_dir_normalization(monkeypatch, sort_dir, expected):
    calls = []
    monkeypatch.setattr("backend.database.execute_query", _recorder(calls))

    paginate("SELECT * FROM t", None, 1, 10, "created_at", sort_dir)

    assert f"ORDER BY created_at {expected} LIMIT" in calls[1][0]


def test_params_merged_not_mutated(monkeypatch):
    calls = []
    monkeypatch.setattr("backend.database.execute_query", _recorder(calls))
    caller_params = {"org": "x"}

    paginate("SELECT * FROM t WHERE org = :org", caller_params, 1, 10, "name", "asc")

    assert calls[1][1] == {"org": "x", "_limit": 10, "_offset": 0}
    assert caller_params == {"org": "x"}


def test_empty_count_returns_zero(monkeypatch):
    monkeypatch.setattr("backend.database.execute_query", lambda *_: [])

    results, total = paginate("SELECT * FROM t", None, 1, 10, "name", "asc")

    assert results == []
    assert total == 0
