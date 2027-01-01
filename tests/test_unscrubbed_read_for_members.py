"""Lab Collaborators and Bioinformatics Users may read pre-scrub reads.

Maintainer decision, 2026-12-31: the read-write member preset holds
``sample:read_unscrubbed`` alongside Lab Lead. Lab Reader, and the instance
roles, do not. Scrubbing is a pipeline a person launches, so until someone does,
a sample's reads are the uploaded ones.
"""

from __future__ import annotations

import importlib.util
import uuid
from pathlib import Path

import pytest
from authz_helpers import sync_grants_from_legacy_roles
from sqlalchemy import text

from backend.authz.principal import lab_resource_scope
from backend.authz.reseed import GRANT_SOURCE, PRESET_GRANTS
from backend.config import get_settings
from backend.database import _get_engine, execute_write

LAB_ID = 1
VERB = "sample:read_unscrubbed"
MIGRATION = "e4b19a6c2d08_grant_read_unscrubbed_to_lab_members_rw"
VERSIONS = Path(__file__).resolve().parents[1] / "backend/db/migrations/versions"


def test_which_presets_hold_the_verb():
    assert {name for name, verbs in PRESET_GRANTS.items() if VERB in verbs} == {
        "lab_lead",
        "lab_member_rw",
    }


@pytest.fixture
def member(monkeypatch):
    """Make a single-role member of the seed lab and act as them."""
    made: list[int] = []

    def become(group: str) -> int:
        email = f"unscrub-{uuid.uuid4().hex[:8]}@example.org"
        user_id = execute_write(
            "INSERT INTO users (email, name, organization_id, is_active) "
            "VALUES (:e, :e, 1, TRUE) RETURNING id",
            {"e": email},
        )[0]["id"]
        execute_write(
            "INSERT INTO lab_membership (user_id, lab_id, permission_group_id, is_lab_director) "
            "SELECT :u, :l, id, FALSE FROM permission_groups WHERE name = :g",
            {"u": user_id, "l": LAB_ID, "g": group},
        )
        sync_grants_from_legacy_roles()
        monkeypatch.setenv("MOCK_USER_EMAIL", email)
        get_settings.cache_clear()
        made.append(user_id)
        return user_id

    yield become
    for user_id in made:
        execute_write(
            "DELETE FROM authz_capability_grants WHERE principal_id = :p", {"p": str(user_id)}
        )
        execute_write("DELETE FROM lab_membership WHERE user_id = :u", {"u": user_id})
        execute_write("UPDATE audit_log SET actor_id = NULL WHERE actor_id = :u", {"u": user_id})
        execute_write("DELETE FROM users WHERE id = :u", {"u": user_id})


@pytest.fixture
def unscrubbed_sample(monkeypatch):
    monkeypatch.setattr(
        "backend.routers.samples.generate_presigned_url",
        lambda bucket, key, ttl_seconds=3600: f"https://example.com/{bucket}/{key}",
    )
    sample_id = f"UNSCRUB-{uuid.uuid4().hex[:8]}"
    row = execute_write(
        "INSERT INTO samples (sample_id, lab_id, project_id, owner_id, source_type, "
        "organism_name, type_of_experiment, library_preparation_method, sequencing_protocol, "
        "sequencing_platform, sequencing_lab, date_collected, date_sequenced, "
        "collection_facility, collection_location_country, sharing_level, fastq_r1_uri, "
        "scrub_status) VALUES (:s, :l, 1, 1, 'Human', "
        "'Severe acute respiratory syndrome coronavirus 2', 'WGS', 'ARTIC', 'ARTIC v4.1', "
        "'Illumina', 'Example Sequencing Lab', '2026-01-15', '2026-01-17', 'Example Hospital', "
        "'United States', 'PRIVATE', :uri, 'PENDING') RETURNING id",
        {"s": sample_id, "l": LAB_ID, "uri": f"gs://jackpot-sequences/{sample_id}/R1.fastq.gz"},
    )[0]
    yield row["id"]
    execute_write("DELETE FROM samples WHERE id = :id", {"id": row["id"]})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("group", "status"),
    [
        ("Lab Director", 200),
        ("Lab Collaborator", 200),
        ("Bioinformatics User", 200),
        ("Lab Reader", 403),
    ],
)
async def test_who_downloads_reads_nobody_has_scrubbed(
    client, member, unscrubbed_sample, group, status
):
    member(group)
    resp = await client.get(f"/api/v1/samples/{unscrubbed_sample}/download")
    assert resp.status_code == status, resp.text


def _migration():
    spec = importlib.util.spec_from_file_location("_mig_unscrub", VERSIONS / f"{MIGRATION}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _held(conn) -> set[tuple[str, str, str]]:
    return {
        tuple(row)
        for row in conn.execute(
            text(
                "SELECT principal_id, scope_ref, source FROM authz_capability_grants "
                "WHERE capability = :c"
            ),
            {"c": VERB},
        ).all()
    }


def _members(conn, groups: tuple[str, ...]) -> set[tuple[str, str, str]]:
    return {
        (str(user_id), lab_resource_scope(lab_id), GRANT_SOURCE)
        for user_id, lab_id in conn.execute(
            text(
                "SELECT lm.user_id, lm.lab_id FROM lab_membership lm "
                "JOIN permission_groups pg ON pg.id = lm.permission_group_id "
                "WHERE pg.name = ANY(:g)"
            ),
            {"g": list(groups)},
        ).all()
    }


def test_the_migration_issues_and_revokes_exactly_the_members_grants(member):
    """A fresh database gets the verb from the preset, so it is taken away first.

    Whole tuples, not principals: a grant landing at another lab's scope is the
    mistake this migration could actually make.
    """
    for group in ("Lab Director", "Lab Collaborator", "Bioinformatics User", "Lab Reader"):
        member(group)
    migration = _migration()
    engine, _ = _get_engine()
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            leads = _members(conn, ("Lab Director",))
            members = _members(conn, ("Lab Collaborator", "Bioinformatics User"))
            assert leads and len(members) >= 2
            assert leads <= _held(conn)
            conn.execute(
                text(
                    "DELETE FROM authz_capability_grants WHERE capability = :c "
                    "AND principal_id = ANY(:p)"
                ),
                {"c": VERB, "p": [principal for principal, _, _ in members - leads]},
            )
            before = _held(conn)

            migration.issue_grants(conn)
            issued = _held(conn)
            migration.revoke_grants(conn)
            revoked = _held(conn)
        finally:
            trans.rollback()
    assert issued - before == members - leads
    assert revoked == before, "the downgrade leaves every Lab Lead's grant alone"


# ── after a scrub: the original reads are archived, and still reachable ──


@pytest.fixture
def scrubbed_sample(unscrubbed_sample):
    """A sample as the scrubber's load leaves it: originals archived, clean reads current.

    One row of each kind a second scrub would add too: an earlier run's clean
    reads, archived in their turn.
    """
    pk = unscrubbed_sample
    rows = {
        "original": ("gs://jackpot-sequences/up/R1.fastq.gz", "R1.fastq.gz", True, "PENDING"),
        "local": ("file:///srv/jackpot/up/R2.fastq.gz", "R2.fastq.gz", True, "PENDING"),
        "older_clean": ("file:///srv/runs/a/R1.clean.fastq.gz", "a.clean", True, "COMPLETE"),
        "clean": ("file:///srv/runs/b/R1.clean.fastq.gz", "b.clean", False, "COMPLETE"),
    }
    ids = {
        label: execute_write(
            "INSERT INTO sample_files (sample_id_fk, uri, filename, file_type, storage_state, "
            "ingest_method, is_archived, scrub_status, file_size_bytes) "
            "VALUES (:s, :u, :f, 'FASTQ', 'MANAGED', 'gui', :a, :ss, 18) RETURNING id",
            {"s": pk, "u": uri, "f": name, "a": archived, "ss": status},
        )[0]["id"]
        for label, (uri, name, archived, status) in rows.items()
    }
    execute_write("UPDATE samples SET scrub_status = 'COMPLETE' WHERE id = :id", {"id": pk})
    yield pk, ids
    execute_write("DELETE FROM sample_files WHERE sample_id_fk = :id", {"id": pk})


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["Lab Director", "Lab Collaborator", "Bioinformatics User"])
async def test_the_original_reads_of_a_scrubbed_sample_are_listed(
    client, member, scrubbed_sample, group
):
    pk, ids = scrubbed_sample
    member(group)
    resp = await client.get(f"/api/v1/samples/{pk}/original-reads")

    assert resp.status_code == 200, resp.text
    files = {f["id"]: f for f in resp.json()["data"]}
    # Only what a scrub replaced and never cleaned: not the clean reads, old or current.
    assert set(files) == {ids["original"], ids["local"]}
    assert files[ids["original"]]["url"] == "https://example.com/jackpot-sequences/up/R1.fastq.gz"
    # A single-node install has no signer; the path is the way to the file.
    assert files[ids["local"]]["url"] == "file:///srv/jackpot/up/R2.fastq.gz"


@pytest.mark.asyncio
async def test_a_lab_reader_is_refused_the_original_reads(client, member, scrubbed_sample):
    pk, _ = scrubbed_sample
    member("Lab Reader")
    # The premise: they read the sample, and download its cleaned reads.
    assert (await client.get(f"/api/v1/samples/{pk}")).status_code == 200
    resp = await client.get(f"/api/v1/samples/{pk}/original-reads")
    assert resp.status_code == 403, resp.text
    assert "/srv/jackpot" not in resp.text


@pytest.mark.asyncio
async def test_a_lab_reader_no_longer_sees_an_original_path_in_the_file_list(
    client, member, scrubbed_sample
):
    """Canary for the premise above: the ordinary file list shows current files only."""
    pk, ids = scrubbed_sample
    member("Lab Reader")
    resp = await client.get(f"/api/v1/samples/{pk}/files")
    assert [f["id"] for f in resp.json()["data"]] == [ids["clean"]]
