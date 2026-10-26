"""Direct tests for ``backend.pagination.paginate``.

``paginate`` imports ``execute_query`` inside the function, so each test
replaces ``backend.database.execute_query`` with a recorder. No database.
"""

import pytest

from backend.pagination import paginate


@pytest.fixture
def patched(monkeypatch):
    """Record every (query, params) paginate sends; return the calls list."""
    calls: list[tuple[str, dict | None]] = []

    def fake(query, params=None):
        calls.append((query, params))
        if query.startswith("SELECT COUNT(*)"):
            return [{"total": 7}]
        return [{"id": 1}]

    monkeypatch.setattr("backend.database.execute_query", fake)
    return calls


def test_happy_path_return_value_and_queries(patched):
    result = paginate("SELECT * FROM t", None, 3, 20, "name", "asc")

    assert result == ([{"id": 1}], 7)
    assert len(patched) == 2
    count_query, count_params = patched[0]
    page_query, page_params = patched[1]
    assert count_query == "SELECT COUNT(*) AS total FROM (SELECT * FROM t) AS _count_subquery"
    assert count_params is None
    assert page_query == "SELECT * FROM t ORDER BY name ASC LIMIT :_limit OFFSET :_offset"
    assert page_params == {"_limit": 20, "_offset": 40}


def test_sql_injection_sort_by_rejected(patched):
    paginate("SELECT * FROM t", None, 1, 10, "name; DROP TABLE t", "asc")

    count_query, _ = patched[0]
    page_query, _ = patched[1]
    assert "ORDER BY created_at" in page_query
    assert "DROP" not in count_query
    assert "DROP" not in page_query


@pytest.mark.parametrize(
    ("sort_dir", "expected_token"),
    [
        ("asc", "ASC"),
        ("ASC", "ASC"),
        ("Desc", "DESC"),
        ("sideways", "DESC"),
        ("", "DESC"),
    ],
)
def test_sort_dir_normalisation(patched, sort_dir, expected_token):
    paginate("SELECT * FROM t", None, 1, 10, "name", sort_dir)

    page_query, _ = patched[1]
    assert page_query == (
        f"SELECT * FROM t ORDER BY name {expected_token} LIMIT :_limit OFFSET :_offset"
    )


def test_params_merged_not_mutated(patched):
    caller_params = {"org": "x"}

    paginate("SELECT * FROM t WHERE org = :org", caller_params, 1, 10, "name", "asc")

    _, page_params = patched[1]
    assert page_params == {"org": "x", "_limit": 10, "_offset": 0}
    assert caller_params == {"org": "x"}


@pytest.mark.parametrize(
    ("page", "per_page"),
    [(0, 10), (-1, 10), (1, 0), (1, -5), (0, 0)],
)
def test_non_positive_page_or_per_page_rejected_before_any_query(patched, page, per_page):
    # A page of 0 would send OFFSET -per_page and Postgres would answer with a
    # server error; files.py and samples.py take ``page: int = 1`` with no ge=1,
    # so the value can reach paginate. It must fail before either query runs.
    with pytest.raises(ValueError, match="page and per_page must be >= 1"):
        paginate("SELECT * FROM t", None, page, per_page, "name", "asc")

    assert patched == []


def test_empty_count_returns_zero(monkeypatch):
    def fake(query, params=None):
        if query.startswith("SELECT COUNT(*)"):
            return []
        return [{"id": 1}]

    monkeypatch.setattr("backend.database.execute_query", fake)

    results, total = paginate("SELECT * FROM t", None, 1, 10, "name", "asc")

    assert total == 0
    assert results == [{"id": 1}]
