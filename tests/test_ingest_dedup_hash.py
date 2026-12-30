"""A file joins an existing file reference only on a full-content-hash match (#459).

The cheap fingerprint (size, first 64 KiB, last 64 KiB) only nominates
candidates, so every case here is built from files that share it.
"""

import asyncio
import hashlib
import uuid

import pytest
from test_ingest_register import _base_metadata, _cleanup_sample

from backend.config import get_settings
from backend.file_fingerprint import cheap_fingerprint
from backend.jobs import compute_full_content_hash


def _fastq(tag: str, middle_base: str) -> bytes:
    """Valid FASTQ, ~420 KiB, differing only in one record far from both ends."""
    records = []
    for i in range(2000):
        base = middle_base if i == 1000 else "A"
        records.append(f"@{tag}-{i:05d}\n{base * 80}\n+\n{'I' * 80}\n")
    return "".join(records).encode()


@pytest.fixture
def colliding(tmp_path):
    """Three files: ``original``, a same-content ``copy``, and a ``forged``
    file with the original's fingerprint and different content."""
    tag = uuid.uuid4().hex
    paths = {}
    for name, base in (("original", "C"), ("copy", "C"), ("forged", "G")):
        paths[name] = tmp_path / f"{name}.fastq"
        paths[name].write_bytes(_fastq(tag, base))
    original, forged = paths["original"], paths["forged"]
    assert cheap_fingerprint(str(original)) == cheap_fingerprint(str(forged))
    assert original.read_bytes() != forged.read_bytes()
    return paths


@pytest.fixture
def sample_ids():
    ids = [f"DDH-{uuid.uuid4().hex[:10]}" for _ in range(4)]
    yield ids
    for sid in ids:
        _cleanup_sample(sid)


async def _register(client, sample_id, path) -> dict:
    resp = await client.post(
        "/api/v1/ingest/register",
        json={
            "sample_metadata": _base_metadata(sample_id),
            "files": [{"role": "R1", "uri": f"file://{path}"}],
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["data"]["files"][0]


async def _get_file(client, file_id) -> dict:
    resp = await client.get(f"/api/v1/files/{file_id}")
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


async def _hash_pending_files(monkeypatch) -> None:
    # Other tests leave gs:// rows behind; the sweep must not try to reach them.
    monkeypatch.setenv("SKIP_REMOTE_FULL_HASH", "true")
    get_settings.cache_clear()
    await asyncio.wait_for(compute_full_content_hash(), timeout=60)


@pytest.mark.asyncio
@pytest.mark.parametrize("hashed_first", [False, True], ids=["lazy", "hashed"])
async def test_fingerprint_collision_gets_own_reference(
    client, colliding, sample_ids, monkeypatch, hashed_first
):
    victim = await _register(client, sample_ids[0], colliding["original"])
    if hashed_first:
        await _hash_pending_files(monkeypatch)

    other = await _register(client, sample_ids[1], colliding["forged"])

    assert other["deduplicated"] is False
    assert other["sample_files_id"] != victim["sample_files_id"]
    victim_row = await _get_file(client, victim["sample_files_id"])
    other_row = await _get_file(client, other["sample_files_id"])
    assert victim_row["alternate_uris"] in (None, [])
    assert other_row["uri"] == f"file://{colliding['forged']}"
    assert other_row["sample_id_fk"] != victim_row["sample_id_fk"]

    # The background reconciliation keeps them apart too.
    await _hash_pending_files(monkeypatch)
    for row_id, name in (
        (victim["sample_files_id"], "original"),
        (other["sample_files_id"], "forged"),
    ):
        row = await _get_file(client, row_id)
        assert row["content_hash"] == hashlib.sha256(colliding[name].read_bytes()).hexdigest()


@pytest.mark.asyncio
@pytest.mark.parametrize("hashed_first", [False, True], ids=["lazy", "hashed"])
async def test_true_duplicate_links_among_colliding_candidates(
    client, colliding, sample_ids, monkeypatch, hashed_first
):
    # The oldest candidate is the wrong one: every candidate has to be checked.
    await _register(client, sample_ids[0], colliding["forged"])
    original = await _register(client, sample_ids[1], colliding["original"])
    if hashed_first:
        await _hash_pending_files(monkeypatch)

    duplicate = await _register(client, sample_ids[2], colliding["copy"])

    assert duplicate["deduplicated"] is True
    assert duplicate["sample_files_id"] == original["sample_files_id"]
    row = await _get_file(client, original["sample_files_id"])
    assert row["alternate_uris"] == [f"file://{colliding['copy']}"]


@pytest.mark.asyncio
async def test_unreadable_candidate_is_not_linked(client, colliding, sample_ids):
    """Identity that cannot be verified is not assumed."""
    first = await _register(client, sample_ids[0], colliding["original"])
    colliding["original"].unlink()

    second = await _register(client, sample_ids[1], colliding["copy"])

    assert second["deduplicated"] is False
    assert second["sample_files_id"] != first["sample_files_id"]


@pytest.mark.asyncio
async def test_registered_path_overwritten_with_colliding_content_is_refused(
    client, colliding, sample_ids, monkeypatch
):
    """One URI holds one reference, so changed bytes at it are a 422."""
    await _register(client, sample_ids[0], colliding["original"])
    await _hash_pending_files(monkeypatch)
    colliding["original"].write_bytes(colliding["forged"].read_bytes())

    resp = await client.post(
        "/api/v1/ingest/register",
        json={
            "sample_metadata": _base_metadata(sample_ids[1]),
            "files": [{"role": "R1", "uri": f"file://{colliding['original']}"}],
        },
    )

    assert resp.status_code == 422, resp.text
    assert "different content" in resp.text


@pytest.mark.asyncio
async def test_same_sra_accession_still_links(client, sample_ids):
    """An accession names immutable content and cannot be byte-hashed."""
    uri = f"sra://SRR{uuid.uuid4().int % 10**9}"
    files = []
    for sid in sample_ids[:2]:
        resp = await client.post(
            "/api/v1/ingest/register",
            json={"sample_metadata": _base_metadata(sid), "files": [{"role": "R1", "uri": uri}]},
        )
        assert resp.status_code == 201, resp.text
        files.append(resp.json()["data"]["files"][0])

    assert files[1]["deduplicated"] is True
    assert files[1]["sample_files_id"] == files[0]["sample_files_id"]
