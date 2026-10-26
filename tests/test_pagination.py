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


def test_sort_by_injection_blocked(monkeypatch):
    calls = []
    monkeypatch.setattr("backend.database.execute_query", _recorder(calls))

    paginate("SELECT * FROM t", None, 1, 10, "name; DROP TABLE t", "asc")

    assert "ORDER BY created_at" in calls[1][0]
    assert all("DROP" not in query for query, _ in calls)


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
