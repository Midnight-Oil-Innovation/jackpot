"""A file joins an existing file reference only on a full-content-hash match (#459).

Registration never links two different URIs: the hash job does, after
reading both files. The cheap fingerprint (size, first 64 KiB, last
64 KiB) proves nothing, so the cases here are built from files that share it.
"""

import asyncio
import hashlib
import uuid

import pytest
from test_ingest_register import _base_metadata, _cleanup_sample

from backend.config import get_settings
from backend.database import execute_query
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


async def _register(client, sample_id, path, intent="EXTERNAL") -> dict:
    resp = await client.post(
        "/api/v1/ingest/register",
        json={
            "sample_metadata": _base_metadata(sample_id),
            "files": [{"role": "R1", "uri": f"file://{path}", "storage_intent": intent}],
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


async def _refused(client, sample_id, uri) -> None:
    resp = await client.post(
        "/api/v1/ingest/register",
        json={"sample_metadata": _base_metadata(sample_id), "files": [{"role": "R1", "uri": uri}]},
    )
    assert resp.status_code == 422, resp.text
    assert "already registered" in resp.text
    assert execute_query("SELECT 1 FROM samples WHERE sample_id = :s", {"s": sample_id}) == []


def _sha(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def _assert_own_reference(client, registered, path) -> dict:
    row = await _get_file(client, registered["sample_files_id"])
    assert row["uri"] == f"file://{path}"
    assert row["alternate_uris"] in (None, [])
    return row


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
    await _hash_pending_files(monkeypatch)
    victim_row = await _assert_own_reference(client, victim, colliding["original"])
    other_row = await _assert_own_reference(client, other, colliding["forged"])
    assert victim_row["content_hash"] == _sha(colliding["original"])
    assert other_row["content_hash"] == _sha(colliding["forged"])
    assert other_row["sample_id_fk"] != victim_row["sample_id_fk"]


@pytest.mark.asyncio
@pytest.mark.parametrize("hashed_first", [False, True], ids=["lazy", "hashed"])
async def test_true_duplicate_links_once_full_hash_is_known(
    client, colliding, sample_ids, monkeypatch, hashed_first
):
    forged = await _register(client, sample_ids[0], colliding["forged"])
    original = await _register(client, sample_ids[1], colliding["original"])
    if hashed_first:
        await _hash_pending_files(monkeypatch)

    duplicate = await _register(client, sample_ids[2], colliding["copy"], intent="MANAGED")

    # Nothing is linked on the fingerprint's word.
    assert duplicate["deduplicated"] is False
    assert duplicate["sample_files_id"] != original["sample_files_id"]

    await _hash_pending_files(monkeypatch)

    row = await _get_file(client, original["sample_files_id"])
    assert row["alternate_uris"] == [f"file://{colliding['copy']}"]
    assert row["storage_state"] == "EXTERNAL"  # the newcomer's intent is not applied
    merged = await client.get(f"/api/v1/files/{duplicate['sample_files_id']}")
    assert merged.status_code == 404
    await _assert_own_reference(client, forged, colliding["forged"])


@pytest.mark.asyncio
async def test_rewritten_file_does_not_attract_its_old_content(
    client, colliding, sample_ids, monkeypatch
):
    """An EXTERNAL file can change under its stored hash, so the hash is
    re-read before anything is merged into that row."""
    stale = await _register(client, sample_ids[0], colliding["original"])
    await _hash_pending_files(monkeypatch)
    colliding["original"].write_bytes(colliding["forged"].read_bytes())
    newcomer = await _register(client, sample_ids[1], colliding["copy"])

    await _hash_pending_files(monkeypatch)

    row = await _assert_own_reference(client, newcomer, colliding["copy"])
    assert row["content_hash"] == _sha(colliding["copy"])
    stale_row = await _assert_own_reference(client, stale, colliding["original"])
    assert stale_row["content_hash"] is None  # marked for re-hashing

    await _hash_pending_files(monkeypatch)

    stale_row = await _assert_own_reference(client, stale, colliding["original"])
    assert stale_row["content_hash"] == _sha(colliding["forged"])
    await _assert_own_reference(client, newcomer, colliding["copy"])


@pytest.mark.asyncio
async def test_unreadable_reference_is_not_merged_into(client, colliding, sample_ids, monkeypatch):
    gone = await _register(client, sample_ids[0], colliding["original"])
    await _hash_pending_files(monkeypatch)
    colliding["original"].unlink()
    newcomer = await _register(client, sample_ids[1], colliding["copy"])

    await _hash_pending_files(monkeypatch)

    row = await _assert_own_reference(client, newcomer, colliding["copy"])
    assert row["content_hash"] is None
    await _assert_own_reference(client, gone, colliding["original"])


@pytest.mark.asyncio
async def test_another_samples_path_is_refused(client, colliding, sample_ids, monkeypatch):
    """The stored hash of a path says nothing about what is there now."""
    uri = f"file://{colliding['original']}"
    await _register(client, sample_ids[0], colliding["original"])
    await _hash_pending_files(monkeypatch)

    await _refused(client, sample_ids[1], uri)
    colliding["original"].write_bytes(colliding["forged"].read_bytes())
    await _refused(client, sample_ids[2], uri)


@pytest.mark.asyncio
async def test_same_path_twice_for_one_sample_links(client, colliding, sample_ids):
    uri = f"file://{colliding['original']}"
    resp = await client.post(
        "/api/v1/ingest/register",
        json={
            "sample_metadata": _base_metadata(sample_ids[0]),
            "files": [{"role": "R1", "uri": uri}, {"role": "R2", "uri": uri}],
        },
    )
    assert resp.status_code == 201, resp.text
    first, second = resp.json()["data"]["files"]
    assert second["deduplicated"] is True
    assert second["sample_files_id"] == first["sample_files_id"]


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
