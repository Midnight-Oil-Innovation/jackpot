"""Ticket #470: a sample is in a site's baseline only after someone who may approve it does.

Seam: the HTTP API, ``/api/v1/pipelines/site-baseline``. Rows the scoring will read are
written through the parser-registration route, the real writer. ``site_baseline`` is also
read directly: ``members`` is what the scoring (#471) is to read. One test reads the
source for writers. A change to what was approved is made the way a writer would make it,
including in SQL where no route does it.
"""

# ruff: noqa: F811 - the fixtures imported below are used as arguments
from __future__ import annotations

import ast
import asyncio
import importlib.util
import re
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text
from test_detection_provenance import VECTOR, _register, seeded  # noqa: F401
from test_run_results import _grant, _make_user, _pk

from backend import site_baseline
from backend.authz.principal import lab_resource_scope, sample_resource
from backend.authz.reseed import GRANT_SOURCE, sync_membership_grants
from backend.authz.scope import scope_uri
from backend.config import get_settings
from backend.database import _get_engine, execute_query, execute_write
from backend.pipeline_schemas import RESULT_SCHEMAS

URL = "/api/v1/pipelines/site-baseline"
BACKEND = Path(__file__).resolve().parents[1] / "backend" / "backend"
WRITE = re.compile(r"(INSERT INTO|UPDATE|DELETE FROM)\s+site_baseline_entries", re.IGNORECASE)


@pytest.fixture
def approvable(client, seeded):
    """A sample of a site with a completed metagenomics run that stored its vector."""

    async def make(site: str | None = None) -> tuple[str, str, str]:
        site = site or f"plant-{uuid.uuid4().hex[:8]}"
        run_id, token, sample_id = seeded("COMPLETE", site=site)
        response = await _register(
            client, run_id, token, sample_id, kmer_vector=VECTOR, unclassified_fraction=0.2
        )
        assert response.status_code == 201, response.text
        _complete(run_id)
        return site, run_id, sample_id

    return make


def _complete(run_id: str) -> None:
    execute_write("UPDATE pipeline_runs SET status = 'COMPLETED' WHERE run_id = :r", {"r": run_id})


async def _approve(client, sample_id: str, run_id: str):
    return await client.post(URL, json={"sample_id": sample_id, "run_id": run_id})


async def _remove(client, sample_id: str):
    return await client.delete(URL, params={"sample_id": sample_id})


async def _baseline(client, site: str) -> list[str]:
    response = await client.get(URL, params={"site": site})
    assert response.status_code == 200, response.text
    return [s["sample_id"] for s in response.json()["data"]["samples"]]


def _audit(sample_id: str) -> list[dict]:
    return execute_query(
        "SELECT action, actor_id, before_state, after_state FROM audit_log "
        "WHERE resource_type = 'sample' AND resource_id = :id "
        "AND action LIKE '%BASELINE%' ORDER BY id",
        {"id": str(_pk(sample_id))},
    )


def _as(monkeypatch, email: str) -> None:
    monkeypatch.setenv("MOCK_USER_EMAIL", email)
    get_settings.cache_clear()


def _member(monkeypatch, group: str, lab_id: int = 1) -> int:
    """Switch to a new user holding what membership of ``group`` in a lab gives."""
    email = f"baseline-{uuid.uuid4().hex[:8]}@example.org"
    user_id = _make_user(email)
    engine, _ = _get_engine()
    with engine.begin() as conn:
        sync_membership_grants(conn, user_id=user_id, lab_id=lab_id, group_name=group)
    _as(monkeypatch, email)
    return user_id


@pytest.fixture
def other_lab():
    lab_id = execute_write(
        "INSERT INTO labs (organization_id, display_name) VALUES (1, :n) RETURNING id",
        {"n": f"baseline-lab-{uuid.uuid4().hex[:8]}"},
    )[0]["id"]
    yield lab_id
    execute_write(
        "DELETE FROM authz_capability_grants WHERE scope_ref = :s",
        {"s": lab_resource_scope(lab_id)},
    )
    execute_write("DELETE FROM labs WHERE id = :id", {"id": lab_id})


# ── Nothing is in a baseline until approved ──────────────────────────────────


async def test_a_completed_run_alone_puts_no_sample_in_any_baseline(client, approvable):
    site, _, sample_id = await approvable()

    assert await _baseline(client, site) == []
    assert site_baseline.listing(site, None) == []
    assert _audit(sample_id) == []


async def test_a_lab_director_approves_and_the_approval_is_audited(client, approvable, monkeypatch):
    site, run_id, sample_id = await approvable()
    director = _member(monkeypatch, "Lab Director")

    response = await _approve(client, sample_id, run_id)

    assert response.status_code == 201, response.text
    assert await _baseline(client, site) == [sample_id]
    [row] = _audit(sample_id)
    assert (row["action"], row["actor_id"]) == ("APPROVE_BASELINE_SAMPLE", director)
    assert (row["after_state"]["site_key"], row["after_state"]["run_id"]) == (site, run_id)


# ── Who may ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("group", ["Lab Collaborator", "Lab Reader"])
async def test_a_lab_member_without_the_capability_cannot_approve(
    client, approvable, monkeypatch, group
):
    site, run_id, sample_id = await approvable()
    _member(monkeypatch, group)

    response = await _approve(client, sample_id, run_id)

    assert response.status_code == 403, response.text
    assert site_baseline.listing(site, None) == []
    assert _audit(sample_id) == []


async def test_the_director_of_another_lab_cannot_approve(
    client, approvable, monkeypatch, other_lab
):
    site, run_id, sample_id = await approvable()
    _member(monkeypatch, "Lab Director", lab_id=other_lab)

    response = await _approve(client, sample_id, run_id)

    assert response.status_code == 403, response.text
    assert site_baseline.listing(site, None) == []


async def test_a_body_cannot_assert_its_way_past_the_capability(client, approvable, monkeypatch):
    """Critical Rule 71: nothing the caller sends lifts the check."""
    site, run_id, sample_id = await approvable()
    _member(monkeypatch, "Lab Collaborator")

    response = await client.post(
        URL,
        json={
            "sample_id": sample_id,
            "run_id": run_id,
            "approved_by_id": 1,
            "platform_admin_self_approve": True,
            "lab_id": 1,
            "site_key": site,
        },
    )

    assert response.status_code in (403, 422), response.text
    assert site_baseline.listing(site, None) == []


async def test_the_capability_is_what_counts_not_the_title(client, approvable, monkeypatch):
    """Lab director is the default holder; a grant of the verb on the sample is enough."""
    site, run_id, sample_id = await approvable()
    email = f"delegate-{uuid.uuid4().hex[:8]}@example.org"
    user_id = _make_user(email)
    scope = sample_resource(_pk(sample_id)).scope
    _grant(user_id, "anomaly:approve_baseline", scope)
    _as(monkeypatch, email)

    response = await _approve(client, sample_id, run_id)

    assert response.status_code == 201, response.text
    assert site_baseline.listing(site, None) != []


async def test_a_lab_member_without_the_capability_cannot_remove(client, approvable, monkeypatch):
    site, run_id, sample_id = await approvable()
    assert (await _approve(client, sample_id, run_id)).status_code == 201
    _member(monkeypatch, "Lab Collaborator")

    response = await _remove(client, sample_id)

    assert response.status_code == 403, response.text
    assert [m["sample_id"] for m in site_baseline.listing(site, None)] == [sample_id]
    assert [r["action"] for r in _audit(sample_id)] == ["APPROVE_BASELINE_SAMPLE"]


async def test_the_baseline_shows_only_samples_the_caller_may_read(
    client, approvable, monkeypatch, other_lab
):
    site, run_id, sample_id = await approvable()
    assert (await _approve(client, sample_id, run_id)).status_code == 201
    _member(monkeypatch, "Lab Director", lab_id=other_lab)

    assert await _baseline(client, site) == []


# ── Removal ──────────────────────────────────────────────────────────────────


async def test_a_removed_sample_stops_counting_and_the_removal_is_audited(client, approvable):
    site, run_id, sample_id = await approvable()
    assert (await _approve(client, sample_id, run_id)).status_code == 201

    response = await _remove(client, sample_id)

    assert response.status_code == 200, response.text
    assert await _baseline(client, site) == []
    assert site_baseline.listing(site, None) == []
    approved, removed = _audit(sample_id)
    assert removed["action"] == "REMOVE_BASELINE_SAMPLE"
    assert removed["before_state"]["site_key"] == site
    assert (await _remove(client, sample_id)).status_code == 404
    assert len(_audit(sample_id)) == 2
    # And it can be approved again.
    assert (await _approve(client, sample_id, run_id)).status_code == 201
    assert await _baseline(client, site) == [sample_id]


async def test_a_second_approval_of_the_same_sample_is_refused(client, approvable):
    _, run_id, sample_id = await approvable()
    assert (await _approve(client, sample_id, run_id)).status_code == 201

    assert (await _approve(client, sample_id, run_id)).status_code == 409
    assert len(_audit(sample_id)) == 1


# ── What an approval covers ──────────────────────────────────────────────────
#
# A change to what was approved ends the approval, with its own audit record. Putting
# the old value back does not bring it back: only a new approval does.


def _assert_ended(site: str, sample_id: str) -> None:
    assert site_baseline.listing(site, None) == []
    approved, ended = _audit(sample_id)
    assert approved["action"] == "APPROVE_BASELINE_SAMPLE"
    assert (ended["action"], ended["actor_id"]) == ("REMOVE_BASELINE_SAMPLE", None)
    assert ended["before_state"] == approved["after_state"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("wwtp_name", "plant-elsewhere"),
        ("date_collected", "2019-01-01"),
    ],
)
async def test_editing_and_restoring_a_sample_does_not_readmit_it(
    client, approvable, monkeypatch, field, value
):
    """A holder of ``sample:update`` alone must not move a sample out and back in."""
    site, run_id, sample_id = await approvable()
    assert (await _approve(client, sample_id, run_id)).status_code == 201
    pk = _pk(sample_id)
    [before] = execute_query("SELECT * FROM samples WHERE id = :id", {"id": pk})
    _member(monkeypatch, "Lab Collaborator")
    url = f"/api/v1/samples/{pk}"

    assert (await client.patch(url, json={field: value})).status_code == 200
    assert (await client.patch(url, json={field: str(before[field])})).status_code == 200

    _assert_ended(site, sample_id)


@pytest.mark.parametrize("column", ["lab_id", "sample_id"])
async def test_a_write_no_route_offers_ends_it_too(client, approvable, other_lab, column):
    """PATCH locks ``lab_id``, and ``sample_id`` for a sample in a run; a job could still."""
    site, run_id, sample_id = await approvable()
    assert (await _approve(client, sample_id, run_id)).status_code == 201
    pk = _pk(sample_id)
    [before] = execute_query("SELECT * FROM samples WHERE id = :id", {"id": pk})
    changed = other_lab if column == "lab_id" else f"RENAMED-{uuid.uuid4().hex[:6]}"

    for value in (changed, before[column]):
        execute_write(f"UPDATE samples SET {column} = :v WHERE id = :id", {"v": value, "id": pk})

    _assert_ended(site, sample_id)


async def test_editing_something_else_keeps_the_approval(client, approvable):
    site, run_id, sample_id = await approvable()
    assert (await _approve(client, sample_id, run_id)).status_code == 201

    response = await client.patch(
        f"/api/v1/samples/{_pk(sample_id)}", json={"collection_facility": "Elsewhere"}
    )

    assert response.status_code == 200, response.text
    assert await _baseline(client, site) == [sample_id]
    assert len(_audit(sample_id)) == 1


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE detection_inputs SET kmer_vector = '[1.0]' WHERE run_id = :r",
        "UPDATE detection_inputs SET unclassified_fraction = 0.9 WHERE run_id = :r",
        "DELETE FROM detection_inputs WHERE run_id = :r",
    ],
)
async def test_an_approval_does_not_carry_over_to_changed_features(client, approvable, change):
    """A reload writes a run's row in place; what was approved is not what is there now."""
    site, run_id, sample_id = await approvable()
    assert (await _approve(client, sample_id, run_id)).status_code == 201

    execute_write(change, {"r": run_id})

    _assert_ended(site, sample_id)


async def test_reloading_the_same_features_keeps_the_approval(client, approvable):
    site, run_id, sample_id = await approvable()
    assert (await _approve(client, sample_id, run_id)).status_code == 201

    execute_write(
        "UPDATE detection_inputs SET kmer_vector = kmer_vector, "
        "unclassified_fraction = unclassified_fraction, total_reads = 7 WHERE run_id = :r",
        {"r": run_id},
    )

    assert await _baseline(client, site) == [sample_id]
    assert len(_audit(sample_id)) == 1


async def test_an_archived_sample_leaves_the_baseline(client, approvable):
    site, run_id, sample_id = await approvable()
    assert (await _approve(client, sample_id, run_id)).status_code == 201

    assert (await client.delete(f"/api/v1/samples/{_pk(sample_id)}")).status_code == 200

    _assert_ended(site, sample_id)
    assert (await _approve(client, sample_id, run_id)).status_code == 404


async def test_a_newer_run_of_an_approved_sample_does_not_replace_what_was_approved(
    client, approvable, seeded
):
    site, run_id, sample_id = await approvable()
    assert (await _approve(client, sample_id, run_id)).status_code == 201
    newer, token, _ = seeded("COMPLETE", site=site)
    execute_write(
        "UPDATE pipeline_runs SET sample_ids = CAST(:ids AS INTEGER[]), "
        "input_scrub_status = jsonb_build_object(CAST(:pk AS TEXT), 'COMPLETE') "
        "WHERE run_id = :r",
        {"ids": [_pk(sample_id)], "pk": _pk(sample_id), "r": newer},
    )
    registered = await _register(client, newer, token, sample_id, kmer_vector=VECTOR)
    assert registered.status_code == 201, registered.text
    _complete(newer)

    [member] = site_baseline.listing(site, None)

    assert member["run_id"] == run_id


async def test_an_unknown_sample_is_refused_like_a_forbidden_one(client, monkeypatch):
    """Existence is itself the secret, so the two answers are the same."""
    _member(monkeypatch, "Lab Collaborator")

    assert (await _approve(client, "NO-SUCH-SAMPLE", "run")).status_code == 403
    assert (await _remove(client, "NO-SUCH-SAMPLE")).status_code == 403


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE samples SET wwtp_name = 'plant-moved' WHERE sample_id = :s",
        "UPDATE detection_inputs SET unclassified_fraction = 0.9 WHERE sample_id = :s",
    ],
)
async def test_an_approval_waits_for_a_change_in_flight(client, approvable, change):
    """An approval that read the old row would be one the change's trigger never saw."""
    site, run_id, sample_id = await approvable()
    engine, _ = _get_engine()

    with engine.connect() as other:
        writing = other.begin()
        other.execute(text(change), {"s": sample_id})
        approval = asyncio.create_task(_approve(client, sample_id, run_id))
        done, _ = await asyncio.wait({approval}, timeout=1)
        writing.commit()
        response = await approval

    assert not done, "the approval did not wait for the uncommitted write"
    assert response.status_code == 201, response.text
    # And what it approved is what is stored now.
    now = "plant-moved" if "wwtp_name" in change else site
    [member] = [m for m in site_baseline.listing(now, None) if m["sample_id"] == sample_id]
    if now != site:
        assert site_baseline.listing(site, None) == []
    else:
        assert member["unclassified_fraction"] == 0.9


@pytest.mark.parametrize(
    "spoil",
    [
        "UPDATE detection_inputs SET kmer_vector = NULL WHERE run_id = :r",
        "UPDATE pipeline_runs SET status = 'RUNNING' WHERE run_id = :r",
        "UPDATE pipeline_runs SET pipeline_name = 'jackpot-sc2' WHERE run_id = :r",
        # A row naming a sample the run never took in, as a renamed sample would find.
        "UPDATE pipeline_runs SET sample_ids = '{}' WHERE run_id = :r",
    ],
)
async def test_a_row_the_scoring_could_not_use_cannot_be_approved(client, approvable, spoil):
    site, run_id, sample_id = await approvable()
    execute_write(spoil, {"r": run_id})

    response = await _approve(client, sample_id, run_id)

    assert response.status_code == 422, response.text
    assert site_baseline.listing(site, None) == []
    assert _audit(sample_id) == []


async def test_a_sample_with_no_site_cannot_be_approved(client, approvable):
    _, run_id, sample_id = await approvable()
    execute_write("UPDATE samples SET wwtp_name = NULL WHERE sample_id = :s", {"s": sample_id})

    assert (await _approve(client, sample_id, run_id)).status_code == 422


async def test_one_labs_approvals_are_not_another_labs_baseline(client, approvable, other_lab):
    """Two labs may write the same site name; one must not move the other's scores."""
    site, run_id, sample_id = await approvable()
    assert (await _approve(client, sample_id, run_id)).status_code == 201

    assert site_baseline.members(site, None, lab_id=other_lab) == []
    # A scorer with no lab gets nothing, not every lab's.
    assert site_baseline.members(site, None, lab_id=None) == []  # pyright: ignore[reportArgumentType]
    [member] = site_baseline.members(site, None, lab_id=1)
    assert member["sample_id"] == sample_id
    assert member["kmer_vector"] == pytest.approx(VECTOR)
    assert "kmer_vector" not in site_baseline.listing(site, None)[0]


# ── Writers and the migration ────────────────────────────────────────────────


def test_every_writer_of_the_baseline_goes_through_the_approver_check():
    """A second writer would be a second place to forget who may change a baseline."""
    modules = {
        path.relative_to(BACKEND).as_posix(): path.read_text() for path in BACKEND.rglob("*.py")
    }
    writers = [name for name, source in modules.items() if WRITE.search(source)]
    assert writers == ["site_baseline.py"]
    # The registration route inserts into a table it is given by name; never this one.
    assert "site_baseline_entries" not in RESULT_SCHEMAS

    checked = {}
    for node in ast.parse(modules["site_baseline.py"]).body:
        if not isinstance(node, ast.FunctionDef):
            continue
        source = ast.get_source_segment(modules["site_baseline.py"], node) or ""
        if WRITE.search(source):
            checked[node.name] = "_require_approver(user, sample_id, db)" in source

    # The canary: both writers are found, so an empty scan cannot pass.
    assert checked == {"approve": True, "remove": True}


def test_the_migration_issues_the_verb_to_lab_directors_at_their_lab():
    """A fresh database gets it from the preset, so the rows are deleted first."""
    spec = importlib.util.spec_from_file_location(
        "_mig_b7d40e1f9a25",
        BACKEND.parent / "db/migrations/versions"
        "/b7d40e1f9a25_site_baseline_entries_and_approver_grant.py",
    )
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    held = (
        "SELECT principal_id, scope_ref, source FROM authz_capability_grants "
        "WHERE capability = 'anomaly:approve_baseline'"
    )

    engine, _ = _get_engine()
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            directors = set(
                conn.execute(
                    text(
                        "SELECT lm.user_id::text FROM lab_membership lm JOIN permission_groups pg "
                        "ON pg.id = lm.permission_group_id WHERE pg.name = 'Lab Director'"
                    )
                ).scalars()
            )
            assert directors, "the seed has a Lab Director"
            conn.execute(
                text(
                    "DELETE FROM authz_capability_grants "
                    "WHERE capability = 'anomaly:approve_baseline'"
                )
            )

            migration.issue_grants(conn)

            rows = conn.execute(text(held)).all()
        finally:
            trans.rollback()
    assert {row[0] for row in rows} == directors
    assert all(row[1] != scope_uri() and row[2] == GRANT_SOURCE for row in rows)
