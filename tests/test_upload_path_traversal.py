"""Client-supplied names must not steer where /upload writes.

Runs against the real local-filesystem storage backend, so "nothing was
written" is an observation about disk. The process temp directory is moved two
levels inside ``tmp_path``, so a traversal that does escape lands somewhere the
test can see and pytest cleans up.
"""

import gzip
import json
import tempfile

import pytest

from backend.config import get_settings
from backend.database import execute_write
from backend.storage import clear_cache

FASTQ_GZ = gzip.compress(b"@read1\nACGT\n+\nIIII\n")


@pytest.fixture
def sandbox(monkeypatch, tmp_path):
    scratch = tmp_path / "a" / "b"
    scratch.mkdir(parents=True)
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("LOCAL_STORAGE_ROOT", str(tmp_path / "storage"))
    monkeypatch.setenv("JACKPOT_CRED_LOCAL_STORAGE_PRESIGN_SECRET", "x" * 32)
    get_settings.cache_clear()
    clear_cache()
    yield tmp_path
    get_settings.cache_clear()
    clear_cache()


def _cleanup() -> None:
    ids = "(SELECT id FROM samples WHERE sample_id LIKE '%HARD%')"
    execute_write(f"DELETE FROM sample_files WHERE sample_id_fk IN {ids}")
    execute_write(
        "UPDATE audit_log SET actor_id = NULL WHERE resource_type = 'sample' AND resource_id IN "
        "(SELECT id::text FROM samples WHERE sample_id LIKE '%HARD%')"
    )
    execute_write("DELETE FROM samples WHERE sample_id LIKE '%HARD%'")


@pytest.fixture(autouse=True)
def clean_samples():
    _cleanup()
    yield
    _cleanup()


async def _upload(client, sample_id: str, r1_name: str, r2_name: str | None = None):
    meta = {
        "sample_id": sample_id,
        "organism_name": "Salmonella enterica",
        "source_type": "Isolate",
        "date_collected": "2026-01-15",
        "date_sequenced": "2026-01-17",
        "collection_location_country": "United States",
        "sequencing_platform": "Illumina",
        "sequencing_lab": "Example Sequencing Lab",
        "type_of_experiment": "WGS",
        "library_preparation_method": "Nextera XT",
        "sequencing_protocol": "https://www.protocols.io/view/example",
        "collection_facility": "Example Hospital",
        "lab_id": 1,
        "project_id": 1,
    }
    files = {"fastq_r1": (r1_name, FASTQ_GZ, "application/gzip")}
    if r2_name:
        files["fastq_r2"] = (r2_name, FASTQ_GZ, "application/gzip")
    return await client.post(
        "/api/v1/ingest/upload", data={"metadata": json.dumps(meta)}, files=files
    )


def _files_under(path) -> list:
    return [p for p in path.rglob("*") if p.is_file()]


@pytest.mark.asyncio
async def test_safe_upload_is_written(client, sandbox):
    """Canary: the "no file written" assertions below can see a write."""
    resp = await _upload(client, "HARD-OK.1", "HARD-OK.1_R1.fastq.gz")
    assert resp.status_code == 201, resp.text
    assert [p.name for p in _files_under(sandbox)] == ["HARD-OK.1_R1.fastq.gz"]


@pytest.mark.parametrize(
    "filename",
    [
        "../../HARD_R1.fastq.gz",
        "nested/HARD_R1.fastq.gz",
        "..\\..\\HARD_R1.fastq.gz",
        "/",
        "..",
        ".hidden_R1.fastq.gz",
        "-rf_R1.fastq.gz",
        "HARD R1.fastq.gz",
        "h" * 300 + "_R1.fastq.gz",
    ],
)
@pytest.mark.asyncio
async def test_upload_refuses_hostile_filename(client, sandbox, filename):
    resp = await _upload(client, "HARD-FN", filename)
    assert _files_under(sandbox) == []
    assert resp.status_code == 422, resp.text


@pytest.mark.asyncio
async def test_upload_refuses_absolute_filename_without_writing_it(client, sandbox):
    target = sandbox / "planted_R1.fastq.gz"
    resp = await _upload(client, "HARD-ABS", str(target))
    assert not target.exists()
    assert _files_under(sandbox) == []
    assert resp.status_code == 422, resp.text


@pytest.mark.asyncio
async def test_upload_refuses_hostile_second_filename_before_staging_first(client, sandbox):
    resp = await _upload(client, "HARD-R2", "HARD-R2_R1.fastq.gz", "../HARD-R2_R2.fastq.gz")
    assert resp.status_code == 422, resp.text
    assert _files_under(sandbox) == []


@pytest.mark.parametrize(
    "sample_id",
    ["../../HARD", "HARD/nested", "HARD\\x", "..", "/", "/etc/HARD", "-HARD", "HARD\n"],
)
@pytest.mark.asyncio
async def test_upload_refuses_hostile_sample_id(client, sandbox, sample_id):
    resp = await _upload(client, sample_id, "HARD_R1.fastq.gz")
    assert resp.status_code == 422, resp.text
    assert _files_under(sandbox) == []
