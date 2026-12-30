"""GET /api/v1/pipelines/catalog: the pipelines a launcher picks from by name (#455)."""

from __future__ import annotations

import pytest
from authz_helpers import sync_grants_from_legacy_roles
from test_pipelines_router_api import (
    SEED_LAB_ID,
    SEED_PROJECT_ID,
    _add_lab_membership,
    _cleanup_catalog_by_id,
    _cleanup_users,
    _ensure_other_lab,
    _insert_catalog,
    _make_user,
    _other_project_id,
    _switch_user,
    _unique,
)

URL = "/api/v1/pipelines/catalog"


@pytest.fixture
def member(monkeypatch):
    """A read-only member of the seed lab, and nothing else."""
    email = f"{_unique('cat')}@example.org"
    _add_lab_membership(_make_user(email), SEED_LAB_ID, "Lab Reader")
    sync_grants_from_legacy_roles()
    _switch_user(email, monkeypatch)
    yield
    _cleanup_users([email])


@pytest.fixture
def catalog():
    """Rows of every visibility; yields {label: (id, name)}."""
    other_lab = _ensure_other_lab()
    rows = {}
    for label, kwargs in {
        "shared": {},
        "own_lab": {"tier": "lab", "scope_lab_id": SEED_LAB_ID},
        "other_lab": {"tier": "lab", "scope_lab_id": other_lab},
        "retired": {"is_active": False},
    }.items():
        name = _unique(f"cat-{label}")
        rows[label] = (_insert_catalog(pipeline_name=name, **kwargs), name)
    yield rows
    for cat_id, _ in rows.values():
        _cleanup_catalog_by_id(cat_id)


@pytest.mark.asyncio
async def test_member_sees_shared_and_own_lab_pipelines_by_name(client, catalog, member):
    resp = await client.get(URL, params={"project_id": SEED_PROJECT_ID, "per_page": 200})

    assert resp.status_code == 200, resp.text
    listed = {p["id"]: p["pipeline_name"] for p in resp.json()["data"]}
    for label in ("shared", "own_lab"):
        cat_id, name = catalog[label]
        assert listed[cat_id] == name
    assert catalog["other_lab"][0] not in listed
    assert catalog["retired"][0] not in listed
    assert "jackpot-plumbing" in listed.values()
    assert list(listed.values()) == sorted(listed.values())
    assert resp.json()["pagination"]["total"] == len(listed)


@pytest.mark.asyncio
async def test_member_is_refused_another_labs_project(client, member):
    project_id = _other_project_id(_ensure_other_lab())

    resp = await client.get(URL, params={"project_id": project_id})

    assert resp.status_code == 403, resp.text
    assert resp.json()["error"]["code"] == "ACCESS_DENIED"


@pytest.mark.asyncio
async def test_unknown_project_is_not_revealed_to_a_member(client, member):
    resp = await client.get(URL, params={"project_id": 999999})
    assert resp.status_code == 403, resp.text


@pytest.mark.asyncio
async def test_unknown_project_is_404_for_the_instance_admin(client, monkeypatch):
    _switch_user("admin@example.org", monkeypatch)
    resp = await client.get(URL, params={"project_id": 999999})
    assert resp.status_code == 404, resp.text
