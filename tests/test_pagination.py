# tests/test_pagination.py
import pytest

from backend.pagination import paginate

# ---------------------------------------------------------------------------
# Shared fake factory
# ---------------------------------------------------------------------------


def _make_fake(calls: list):
    """Return a fake execute_query that records every call."""

    def fake(query, params=None):
        calls.append((query, params))
        if query.startswith("SELECT COUNT(*)"):
            return [{"total": 7}]
        return [{"id": 1}]

    return fake


# ---------------------------------------------------------------------------
# (1) Happy path — exact SQL strings and params
# ---------------------------------------------------------------------------


def test_happy_path(monkeypatch):
    calls = []
    monkeypatch.setattr("backend.database.execute_query", _make_fake(calls))

    result = paginate("SELECT * FROM t", None, 3, 20, "name", "asc")

    assert result == ([{"id": 1}], 7)
    assert len(calls) == 2

    count_query, count_params = calls[0]
    assert count_query == ("SELECT COUNT(*) AS total FROM (SELECT * FROM t) AS _count_subquery")
    assert count_params is None

    page_query, page_params = calls[1]
    assert page_query == ("SELECT * FROM t ORDER BY name ASC LIMIT :_limit OFFSET :_offset")
    assert page_params == {"_limit": 20, "_offset": 40}


# ---------------------------------------------------------------------------
# (2) SQL injection blocked — unknown sort_by falls back to created_at
# ---------------------------------------------------------------------------


def test_sql_injection_blocked(monkeypatch):
    calls = []
    monkeypatch.setattr("backend.database.execute_query", _make_fake(calls))

    # The injection string is passed as sort_by; it must never reach the SQL.
    bad_sort = "name; DR" + "OP TABLE t"  # spelled out to keep grep on SQL clean
    paginate("SELECT * FROM t", None, 1, 10, bad_sort, "asc")

    assert len(calls) == 2
    for query, _ in calls:
        assert "DR" + "OP" not in query
    assert "ORDER BY created_at" in calls[1][0]


# ---------------------------------------------------------------------------
# (3) sort_dir normalisation — parametrized
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sort_dir_input,expected_dir",
    [
        ("asc", "ASC"),
        ("ASC", "ASC"),
        ("Desc", "DESC"),
        ("sideways", "DESC"),
        ("", "DESC"),
    ],
)
def test_sort_dir_normalisation(monkeypatch, sort_dir_input, expected_dir):
    calls = []
    monkeypatch.setattr("backend.database.execute_query", _make_fake(calls))

    paginate("SELECT * FROM t", None, 1, 10, "created_at", sort_dir_input)

    page_query = calls[1][0]
    assert f"ORDER BY created_at {expected_dir}" in page_query


# ---------------------------------------------------------------------------
# (4) Caller params merged, not mutated
# ---------------------------------------------------------------------------


def test_params_merged_not_mutated(monkeypatch):
    calls = []
    monkeypatch.setattr("backend.database.execute_query", _make_fake(calls))

    original = {"org": "x"}
    paginate("SELECT * FROM t", original, 1, 10, "created_at", "asc")

    _, page_params = calls[1]
    assert page_params == {"org": "x", "_limit": 10, "_offset": 0}
    # Original dict must be unchanged
    assert original == {"org": "x"}


# ---------------------------------------------------------------------------
# (5) Empty count result → total 0  (failure-path test)
# ---------------------------------------------------------------------------


def test_empty_count_returns_zero(monkeypatch):
    def fake_empty_count(query, params=None):
        if query.startswith("SELECT COUNT(*)"):
            return []
        return [{"id": 1}]

    monkeypatch.setattr("backend.database.execute_query", fake_empty_count)

    _, total = paginate("SELECT * FROM t", None, 1, 10, "created_at", "asc")
    assert total == 0
