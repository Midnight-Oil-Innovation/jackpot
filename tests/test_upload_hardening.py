"""HTTP-seam tests for hostile and oversized input to /upload and /register (#453).

These run against the real local-filesystem storage backend, so "nothing was
written" is an observation about disk rather than about a stubbed call.
"""

import gzip
import json
import tracemalloc

import pytest

from backend.config import get_settings
from backend.database import execute_query, execute_write
from backend.storage import clear_cache

FASTQ_GZ = gzip.compress(b"@read1\nACGT\n+\nIIII\n")


@pytest.fixture
def local_storage(monkeypatch, tmp_path):
    root = tmp_path / "storage"
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("LOCAL_STORAGE_ROOT", str(root))
    monkeypatch.setenv("JACKPOT_CRED_LOCAL_STORAGE_PRESIGN_SECRET", "x" * 32)
    get_settings.cache_clear()
    clear_cache()
    yield root
    clear_cache()


def _cleanup() -> None:
    ids = "(SELECT id FROM samples WHERE sample_id LIKE 'HARD-%')"
    execute_write(f"DELETE FROM sample_files WHERE sample_id_fk IN {ids}")
    execute_write(
        "UPDATE audit_log SET actor_id = NULL WHERE resource_type = 'sample' AND resource_id IN "
        "(SELECT id::text FROM samples WHERE sample_id LIKE 'HARD-%')"
    )
    execute_write("DELETE FROM samples WHERE sample_id LIKE 'HARD-%'")


@pytest.fixture(autouse=True)
def clean_samples():
    _cleanup()
    yield
    _cleanup()


def _meta(sample_id: str, **overrides) -> dict:
    return {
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
        **overrides,
    }


async def _upload(client, meta: dict, r1_name: str, r2_name: str | None = None, body=FASTQ_GZ):
    files = {"fastq_r1": (r1_name, body, "application/gzip")}
    if r2_name:
        files["fastq_r2"] = (r2_name, FASTQ_GZ, "application/gzip")
    return await client.post(
        "/api/v1/ingest/upload", data={"metadata": json.dumps(meta)}, files=files
    )


CLIENT_CLAIMS_CLEAN = {"scrub_status": "SKIPPED", "pii_scan_status": "COMPLETE"}


async def _assert_platform_set_statuses(client, sample_pk: int) -> None:
    resp = await client.get(f"/api/v1/samples/{sample_pk}")
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["scrub_status"] == "PENDING"
    assert resp.json()["data"]["pii_scan_status"] == "PENDING"


@pytest.mark.asyncio
async def test_upload_ignores_client_supplied_scrub_and_pii_status(client, local_storage):
    resp = await _upload(client, _meta("HARD-UP", **CLIENT_CLAIMS_CLEAN), "HARD-UP_R1.fastq.gz")
    assert resp.status_code == 201, resp.text
    await _assert_platform_set_statuses(client, resp.json()["data"]["id"])


@pytest.mark.asyncio
async def test_register_ignores_client_supplied_scrub_and_pii_status(client, tmp_path):
    r1 = tmp_path / "HARD-REG_R1.fastq.gz"
    r1.write_bytes(FASTQ_GZ)
    resp = await client.post(
        "/api/v1/ingest/register",
        json={
            "sample_metadata": _meta("HARD-REG", **CLIENT_CLAIMS_CLEAN),
            "files": [{"role": "R1", "uri": r1.as_uri()}],
        },
    )
    assert resp.status_code == 201, resp.text
    await _assert_platform_set_statuses(client, resp.json()["data"]["id"])


def _files_under(path) -> list:
    return [p for p in path.rglob("*") if p.is_file()]


@pytest.mark.parametrize(
    "filename",
    [
        "../../HARD_R1.fastq.gz",
        "nested/HARD_R1.fastq.gz",
        "..\\..\\HARD_R1.fastq.gz",
        "..",
        ".hidden_R1.fastq.gz",
        "-rf_R1.fastq.gz",
        "HARD R1.fastq.gz",
        "h" * 300 + "_R1.fastq.gz",
    ],
)
@pytest.mark.asyncio
async def test_upload_refuses_hostile_filename(client, local_storage, filename):
    resp = await _upload(client, _meta("HARD-FN"), filename)
    assert resp.status_code == 422, resp.text
    assert _files_under(local_storage) == []


@pytest.mark.asyncio
async def test_upload_refuses_absolute_filename_without_writing_it(client, local_storage, tmp_path):
    target = tmp_path / "planted_R1.fastq.gz"
    resp = await _upload(client, _meta("HARD-ABS"), str(target))
    assert resp.status_code == 422, resp.text
    assert not target.exists()


@pytest.mark.asyncio
async def test_upload_refuses_hostile_second_filename_before_staging_first(client, local_storage):
    resp = await _upload(client, _meta("HARD-R2"), "HARD-R2_R1.fastq.gz", "../HARD-R2_R2.fastq.gz")
    assert resp.status_code == 422, resp.text
    assert _files_under(local_storage) == []


@pytest.mark.asyncio
async def test_upload_refuses_two_files_with_one_name(client, local_storage):
    resp = await _upload(client, _meta("HARD-DUP"), "HARD_R1.fastq.gz", "HARD_R1.fastq.gz")
    assert resp.status_code == 422, resp.text


HOSTILE_SAMPLE_IDS = ["../../HARD", "HARD/nested", "HARD\\x", "..", "/etc/HARD", "-HARD", "HARD\n"]


@pytest.mark.parametrize("sample_id", [*HOSTILE_SAMPLE_IDS, 12345])
@pytest.mark.asyncio
async def test_upload_refuses_hostile_sample_id(client, local_storage, sample_id):
    resp = await _upload(client, _meta(sample_id), "HARD_R1.fastq.gz")
    assert resp.status_code == 422, resp.text
    assert _files_under(local_storage) == []


@pytest.mark.parametrize("sample_id", HOSTILE_SAMPLE_IDS)
@pytest.mark.asyncio
async def test_register_refuses_hostile_sample_id(client, tmp_path, sample_id):
    r1 = tmp_path / "HARD_R1.fastq.gz"
    r1.write_bytes(FASTQ_GZ)
    resp = await client.post(
        "/api/v1/ingest/register",
        json={"sample_metadata": _meta(sample_id), "files": [{"role": "R1", "uri": r1.as_uri()}]},
    )
    assert resp.status_code == 422, resp.text
    assert execute_query("SELECT 1 FROM samples WHERE sample_id = :s", {"s": sample_id}) == []


@pytest.mark.parametrize(
    ("sample_id", "files"),
    [("../../HARD", "HARD_R1.fastq.gz"), ("HARD-CSV", "../../HARD_R1.fastq.gz")],
)
@pytest.mark.asyncio
async def test_csv_refuses_hostile_names(client, sample_id, files):
    meta = _meta(sample_id, files=files)
    csv_body = ",".join(meta) + "\n" + ",".join(str(v) for v in meta.values()) + "\n"
    resp = await client.post("/api/v1/ingest/csv", files={"file": ("m.csv", csv_body, "text/csv")})
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["success"] == 0
    assert resp.json()["data"]["failed"] == 1


@pytest.mark.asyncio
async def test_repeat_sample_id_upload_does_not_overwrite_staged_file(client, local_storage):
    first = await _upload(client, _meta("HARD-OVR"), "HARD-OVR_R1.fastq.gz")
    assert first.status_code == 201, first.text
    (staged,) = _files_under(local_storage)

    attacker = gzip.compress(b"@other\nTTTT\n+\nIIII\n")
    # The insert fails on the unique sample_id; the ASGI transport re-raises it.
    with pytest.raises(Exception, match="samples_sample_id_key"):
        await _upload(client, _meta("HARD-OVR"), "HARD-OVR_R1.fastq.gz", body=attacker)
    assert staged.read_bytes() == FASTQ_GZ


@pytest.mark.asyncio
async def test_upload_memory_does_not_grow_with_file_size(client, local_storage, tmp_path):
    record = b"@r\n" + b"A" * 1000 + b"\n+\n" + b"I" * 1000 + b"\n"
    big = tmp_path / "HARD-BIG_R1.fastq.gz"
    # compresslevel=0 keeps the file on the wire as large as its content.
    with gzip.open(big, "wb", compresslevel=0) as out:
        for _ in range(20_000):
            out.write(record)
    size = big.stat().st_size
    assert size > 40_000_000

    with big.open("rb") as body:
        tracemalloc.start()
        try:
            resp = await _upload(client, _meta("HARD-BIG"), big.name, body=body)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

    assert resp.status_code == 201, resp.text
    assert peak < size / 4, f"peak {peak} bytes for a {size} byte upload"
    assert resp.json()["data"]["files"][0]["file_size_bytes"] == size
    (staged,) = _files_under(local_storage)
    assert staged.stat().st_size == size


# sample_type_ww is outside the DLP scan's field set, so only an enum value may
# reach it (Critical Rule 43).
PII_TEXT = "Jane Doe, SSN 123-45-6789"


def _wastewater(sample_id: str, **overrides) -> dict:
    return _meta(
        sample_id,
        source_type="Wastewater",
        population_served=5000,
        sample_type="grab",
        sample_matrix="raw_wastewater",
        pretreatment=["none"],
        concentration_method="PEG precipitation",
        flow_rate_mgd=1.5,
        **overrides,
    )


@pytest.mark.parametrize(
    "meta",
    [
        _wastewater("HARD-WW") | {"sample_type": PII_TEXT},
        _wastewater("HARD-WW") | {"sample_type_ww": PII_TEXT},
        _wastewater("HARD-WW") | {"sample_type": [PII_TEXT]},
        _meta("HARD-WW", sample_type_ww=PII_TEXT),
    ],
    ids=["sample_type", "column-name", "non-string", "non-wastewater-column-name"],
)
@pytest.mark.asyncio
async def test_free_text_sample_type_is_refused(client, local_storage, tmp_path, meta):
    r1 = tmp_path / "HARD-WW_R1.fastq.gz"
    r1.write_bytes(FASTQ_GZ)
    uploaded = await _upload(client, meta, r1.name)
    registered = await client.post(
        "/api/v1/ingest/register",
        json={"sample_metadata": meta, "files": [{"role": "R1", "uri": r1.as_uri()}]},
    )
    for resp in (uploaded, registered):
        assert resp.status_code == 422, resp.text
        assert PII_TEXT not in resp.text
    assert execute_query("SELECT 1 FROM samples WHERE sample_id = 'HARD-WW'") == []


@pytest.mark.asyncio
async def test_sample_type_is_not_mapped_for_other_source_types(client, local_storage):
    resp = await _upload(client, _meta("HARD-ISO", sample_type="grab"), "HARD-ISO_R1.fastq.gz")
    assert resp.status_code == 201, resp.text
    assert resp.json()["data"]["sample_type_ww"] is None
