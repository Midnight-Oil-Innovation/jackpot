"""Client-supplied names must not steer where /upload writes, or what it overwrites.

Runs against the real local-filesystem storage backend, so "nothing was
written" is an observation about disk. The process temp directory is moved two
levels inside ``tmp_path``, so a traversal that does escape lands somewhere the
test can see and pytest cleans up.
"""

import gzip
import json
import tempfile

import pytest
from authz_helpers import sync_grants_from_legacy_roles

from backend.config import get_settings
from backend.database import execute_query, execute_write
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


async def _upload(
    client,
    sample_id: str,
    r1_name: str,
    r2_name: str | None = None,
    *,
    lab_id: int = 1,
    body: bytes = FASTQ_GZ,
):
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
        "lab_id": lab_id,
        "project_id": execute_query(
            "SELECT id FROM projects WHERE lab_id = :l ORDER BY id LIMIT 1", {"l": lab_id}
        )[0]["id"],
    }
    files = {"fastq_r1": (r1_name, body, "application/gzip")}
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


OTHER_EMAIL = "hard-other-lab@example.org"


@pytest.fixture
def other_lab():
    """A second lab, and a collaborator whose only rights are in it."""
    lab_id = execute_write(
        "INSERT INTO labs (organization_id, display_name, description, created_by_id) "
        "VALUES (1, 'HARD Other Lab', 'second lab', 1) RETURNING id"
    )[0]["id"]
    execute_write(
        "INSERT INTO projects (lab_id, display_name, description, created_by_id) "
        "VALUES (:l, 'HARD Other Project', 'second lab', 1)",
        {"l": lab_id},
    )
    user_id = execute_write(
        "INSERT INTO users (email, name, organization_id, is_active) "
        "VALUES (:e, :e, 1, TRUE) RETURNING id",
        {"e": OTHER_EMAIL},
    )[0]["id"]
    execute_write(
        "INSERT INTO lab_membership (user_id, lab_id, permission_group_id, is_lab_director) "
        "SELECT :u, :l, id, FALSE FROM permission_groups WHERE name = 'Lab Collaborator'",
        {"u": user_id, "l": lab_id},
    )
    sync_grants_from_legacy_roles()
    yield lab_id
    execute_write("DELETE FROM lab_membership WHERE user_id = :u", {"u": user_id})
    execute_write("UPDATE audit_log SET actor_id = NULL WHERE actor_id = :u", {"u": user_id})
    execute_write("DELETE FROM users WHERE id = :u", {"u": user_id})
    execute_write("DELETE FROM projects WHERE lab_id = :id", {"id": lab_id})
    execute_write("DELETE FROM labs WHERE id = :id", {"id": lab_id})


@pytest.mark.asyncio
async def test_repeat_upload_from_another_lab_keeps_first_labs_bytes(
    client, sandbox, other_lab, monkeypatch
):
    first = await _upload(client, "HARD-OVR", "HARD-OVR_R1.fastq.gz")
    assert first.status_code == 201, first.text
    (staged,) = _files_under(sandbox)

    monkeypatch.setenv("MOCK_USER_EMAIL", OTHER_EMAIL)
    get_settings.cache_clear()
    other = gzip.compress(b"@other\nTTTT\n+\nIIII\n")
    # Reaching the unique sample_id at INSERT proves the request got past
    # authorization and staging; the ASGI transport re-raises the error.
    with pytest.raises(Exception, match="samples_sample_id_key"):
        await _upload(client, "HARD-OVR", "HARD-OVR_R1.fastq.gz", lab_id=other_lab, body=other)
    assert staged.read_bytes() == FASTQ_GZ
    assert execute_query("SELECT lab_id FROM samples WHERE sample_id = 'HARD-OVR'") == [
        {"lab_id": 1}
    ]
