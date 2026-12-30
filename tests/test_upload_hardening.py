"""HTTP-seam tests for hostile, malformed and oversized ingest input (#453, #458).

These run against the real local-filesystem storage backend, so "nothing was
written" is an observation about disk rather than about a stubbed call.
"""

import gzip
import itertools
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
    with gzip.GzipFile(big, "wb", compresslevel=0) as out:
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


# ── Content of the file itself (#458) ────────────────────────────────────────


def _reads(n: int, start: int = 0) -> bytes:
    """``n`` well-formed records of varying length."""
    return b"".join(
        b"@r%d\n%s\n+\n%s\n" % (i, b"ACGTN" * (i % 40 + 1), b"I#5?F" * (i % 40 + 1))
        for i in range(start, start + n)
    )


async def _assert_refused(resp, local_storage, *expected: str, status: int = 400) -> None:
    assert resp.status_code == status, resp.text
    message = resp.json()["error"]["message"]
    for text in expected:
        assert text in message
    assert _files_under(local_storage) == []
    assert execute_query("SELECT 1 FROM samples WHERE sample_id LIKE 'HARD-%'") == []


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (_reads(2) + b"@cut\nACGT\n", "ends partway through record 3"),
        (_reads(2) + b"@cut\nACGT\n+\nII", "record 3: quality has 2 characters"),
        (_reads(2) + b"@cut\nACGT\n+\n", "record 3: quality has 0 characters"),
        (_reads(20_000) + b"r\nACGT\n+\nIIII\n" + _reads(5), "record 20001: header"),
        (_reads(20_000) + b"@r\nAC-T\n+\nIIII\n" + _reads(5), "record 20001: sequence"),
        (_reads(1) + b"@r\nACGT\n-\nIIII\n", "record 2: third line"),
        (_reads(1) + b"@r\nACGT\n+\nII I\n", "record 2: quality has a character"),
        (_reads(1) + b"\x00" * 64, "ends partway through record 2"),
    ],
    ids=[
        "cut-after-sequence",
        "cut-inside-quality",
        "cut-before-quality",
        "bad-header-mid-file",
        "bad-base-mid-file",
        "no-plus",
        "bad-quality-char",
        "trailing-junk",
    ],
)
@pytest.mark.asyncio
async def test_upload_refuses_malformed_record(client, local_storage, content, expected):
    resp = await _upload(
        client, _meta("HARD-BAD"), "HARD-BAD_R1.fastq.gz", body=gzip.compress(content)
    )
    await _assert_refused(resp, local_storage, "HARD-BAD_R1.fastq.gz", expected)


@pytest.mark.asyncio
async def test_upload_refuses_malformed_record_in_an_uncompressed_file(client, local_storage):
    resp = await _upload(
        client, _meta("HARD-TXT"), "HARD-TXT_R1.fastq", body=_reads(3) + b"@cut\nACGT\n"
    )
    await _assert_refused(resp, local_storage, "record 4")


@pytest.mark.parametrize(
    ("name", "content", "expected"),
    [
        ("HARD_R1.fastq.gz", gzip.compress(_reads(5_000))[:-200], "truncated or corrupt gzip"),
        ("HARD_R1.fastq.gz", gzip.compress(_reads(5))[:5], "corrupted or truncated"),
        ("HARD_R1.fastq.gz", gzip.compress(_reads(5)) + b"junk", "truncated or corrupt gzip"),
        ("HARD_R1.fastq.gz", _reads(5), "not gzip-compressed"),
        ("HARD_R1.fastq", gzip.compress(_reads(5)), "is gzip-compressed"),
        ("HARD_R1.csv", b"a,b\n1,2\n", "not a FASTQ or FASTA file"),
    ],
    ids=["cut-stream", "cut-header", "trailing-bytes", "plain-named-gz", "gz-named-plain", "csv"],
)
@pytest.mark.asyncio
async def test_upload_refuses_broken_container(client, local_storage, name, content, expected):
    resp = await _upload(client, _meta("HARD-GZ"), name, body=content)
    await _assert_refused(resp, local_storage, expected)


@pytest.mark.parametrize(
    "content",
    [
        gzip.compress(_reads(30_000)),  # several read chunks long
        gzip.compress(_reads(10)) + gzip.compress(_reads(10, start=10)),
        gzip.compress(_reads(3).replace(b"\n", b"\r\n")),
        gzip.compress(_reads(3).rstrip(b"\n")),
        gzip.compress(_reads(3) + b"\n\n"),
        gzip.compress(b"@trimmed\n\n+\n"),
        gzip.compress(b"@r desc 1:N:0\nacgtRYKM\n+r desc 1:N:0\n!~!~!~!~\n"),
    ],
    ids=["large", "two-members", "crlf", "no-final-newline", "blank-tail", "empty-read", "iupac"],
)
@pytest.mark.asyncio
async def test_upload_accepts_well_formed_fastq(client, local_storage, content):
    resp = await _upload(client, _meta("HARD-OK"), "HARD-OK_R1.fastq.gz", body=content)
    assert resp.status_code == 201, resp.text


async def _upload_pair(client, sample_id: str, r1: bytes, r2: bytes, r2_name: str | None = None):
    r2_name = r2_name or f"{sample_id}_R2.fastq.gz"
    return await client.post(
        "/api/v1/ingest/upload",
        data={"metadata": json.dumps(_meta(sample_id))},
        files={
            "fastq_r1": (f"{sample_id}_R1.fastq.gz", r1, "application/gzip"),
            "fastq_r2": (r2_name, r2, "application/gzip"),
        },
    )


@pytest.mark.parametrize(("r1_reads", "r2_reads"), [(3, 2), (2, 3), (30_000, 29_999)])
@pytest.mark.asyncio
async def test_upload_refuses_mismatched_read_counts(client, local_storage, r1_reads, r2_reads):
    resp = await _upload_pair(
        client, "HARD-CNT", gzip.compress(_reads(r1_reads)), gzip.compress(_reads(r2_reads))
    )
    await _assert_refused(
        resp,
        local_storage,
        f"HARD-CNT_R1.fastq.gz has {r1_reads}",
        f"HARD-CNT_R2.fastq.gz has {r2_reads}",
    )


@pytest.mark.asyncio
async def test_upload_refuses_a_bad_second_file_before_staging_the_first(client, local_storage):
    resp = await _upload_pair(client, "HARD-R2BAD", FASTQ_GZ, gzip.compress(_reads(1) + b"@cut\n"))
    await _assert_refused(resp, local_storage, "HARD-R2BAD_R2.fastq.gz", "record 2")


@pytest.mark.asyncio
async def test_upload_refuses_fasta_paired_with_fastq(client, local_storage):
    resp = await _upload_pair(
        client, "HARD-MIX", FASTQ_GZ, gzip.compress(b">s\nACGT\n"), "HARD-MIX_R2.fasta.gz"
    )
    await _assert_refused(resp, local_storage, "HARD-MIX_R2.fasta.gz has 0")


@pytest.fixture
def limits(monkeypatch):
    def _set(**values: int):
        for name, value in values.items():
            monkeypatch.setenv(name.upper(), str(value))
        get_settings.cache_clear()

    yield _set
    get_settings.cache_clear()


# 24 MB of well-formed reads that gzip to about 100 KB: a bomb that record
# checks alone would accept.
_BOMB = gzip.compress((b"@b\n" + b"A" * 1000 + b"\n+\n" + b"I" * 1000 + b"\n") * 12_000)


@pytest.mark.asyncio
async def test_upload_refuses_decompression_bomb(client, local_storage):
    assert len(_BOMB) * 30 < 16 << 20
    resp = await _upload(client, _meta("HARD-BOMB"), "HARD-BOMB_R1.fastq.gz", body=_BOMB)
    await _assert_refused(resp, local_storage, "expands more than 30 times", status=413)


@pytest.mark.asyncio
async def test_upload_refuses_fasta_decompression_bomb(client, local_storage):
    bomb = gzip.compress(b">s\n" + b"A" * 24_000_000)
    resp = await _upload(client, _meta("HARD-FAB"), "HARD-FAB.fasta.gz", body=bomb)
    await _assert_refused(resp, local_storage, "expands more than 30 times", status=413)


@pytest.mark.asyncio
async def test_upload_refuses_a_file_that_decompresses_past_the_limit(
    client, local_storage, limits
):
    limits(max_upload_decompressed_bytes=1000)
    resp = await _upload(
        client, _meta("HARD-DEC"), "HARD-DEC_R1.fastq.gz", body=gzip.compress(_reads(100))
    )
    await _assert_refused(resp, local_storage, "more than 1000 bytes", status=413)


@pytest.mark.asyncio
async def test_upload_ratio_limit_is_configurable(client, local_storage, limits):
    limits(max_upload_compression_ratio=10_000)
    resp = await _upload(client, _meta("HARD-RAT"), "HARD-RAT_R1.fastq.gz", body=_BOMB)
    assert resp.status_code == 201, resp.text


@pytest.mark.parametrize("oversize", ["r1", "r2"])
@pytest.mark.asyncio
async def test_upload_refuses_oversize_file(client, local_storage, limits, oversize):
    big = gzip.compress(_reads(200), compresslevel=0)
    limits(max_upload_file_bytes=len(big) - 1)
    pair = (big, FASTQ_GZ) if oversize == "r1" else (FASTQ_GZ, big)
    resp = await _upload_pair(client, "HARD-SIZE", *pair)
    await _assert_refused(
        resp,
        local_storage,
        f"HARD-SIZE_{oversize.upper()}.fastq.gz is {len(big)} bytes",
        f"limit is {len(big) - 1}",
        status=413,
    )


@pytest.mark.asyncio
async def test_upload_refuses_oversize_body_from_its_declared_length(client, local_storage, limits):
    limits(max_upload_file_bytes=1000)
    body = gzip.compress(_reads(20_000), compresslevel=0)
    resp = await _upload(client, _meta("HARD-BODY"), "HARD-BODY_R1.fastq.gz", body=body)
    await _assert_refused(resp, local_storage, "Request body is larger", status=413)


@pytest.mark.asyncio
async def test_upload_stops_reading_an_oversize_body_with_no_declared_length(
    client, local_storage, limits
):
    limits(max_upload_file_bytes=1000)
    sent = 0

    async def body():
        nonlocal sent
        yield (
            b'--x\r\nContent-Disposition: form-data; name="fastq_r1"; '
            b'filename="HARD_R1.fastq.gz"\r\n\r\n'
        )
        for _ in range(200):
            sent += 1
            yield b"A" * 65536

    resp = await client.post(
        "/api/v1/ingest/upload",
        content=body(),
        headers={"content-type": "multipart/form-data; boundary=x"},
    )
    await _assert_refused(resp, local_storage, "Request body is larger", status=413)
    assert sent < 40  # about 1 MiB of allowance, not all 200 chunks


@pytest.mark.asyncio
async def test_upload_refuses_a_line_too_long_to_hold(client, local_storage):
    resp = await _upload(
        client, _meta("HARD-LONG"), "HARD-LONG_R1.fastq", body=b"@" + b"A" * (34 << 20)
    )
    await _assert_refused(resp, local_storage, "record 1 is longer than")


@pytest.mark.parametrize(
    "content",
    [_reads(6), _reads(6).rstrip(b"\n"), _reads(30_000)],
    ids=["one-chunk", "no-final-newline", "many-chunks"],
)
@pytest.mark.asyncio
async def test_upload_refuses_more_reads_than_the_limit(client, local_storage, limits, content):
    limits(max_upload_reads=5)
    resp = await _upload(
        client, _meta("HARD-MANY"), "HARD-MANY_R1.fastq.gz", body=gzip.compress(content)
    )
    await _assert_refused(resp, local_storage, "more than 5 reads", status=413)


@pytest.mark.asyncio
async def test_upload_accepts_exactly_the_read_limit(client, local_storage, limits):
    limits(max_upload_reads=5)
    resp = await _upload(
        client, _meta("HARD-FIVE"), "HARD-FIVE_R1.fastq.gz", body=gzip.compress(_reads(5))
    )
    assert resp.status_code == 201, resp.text


@pytest.fixture
def ticking_clock(monkeypatch, limits):
    """Each look at the clock costs one second; the check is allowed three."""
    limits(upload_check_timeout_seconds=3)
    ticks = itertools.count()
    monkeypatch.setattr("backend.sequence_content.monotonic", lambda: next(ticks))


# About 215 bytes a read, and the file is checked in 1 MiB chunks.
TWO_CHUNKS = gzip.compress(_reads(7_000))
FIVE_CHUNKS = gzip.compress(_reads(20_000))


@pytest.mark.parametrize("name", ["HARD-SLOW_R1.fastq.gz", "HARD-SLOW.fasta.gz"])
@pytest.mark.asyncio
async def test_upload_gives_up_partway_when_the_check_takes_too_long(
    client, local_storage, ticking_clock, name
):
    fasta = gzip.compress(b">s\n" + _reads(20_000).replace(b"@", b"A"), compresslevel=1)
    body = FIVE_CHUNKS if "fastq" in name else fasta
    resp = await _upload(client, _meta("HARD-SLOW"), name, body=body)
    await _assert_refused(resp, local_storage, name, "time limit", status=413)


@pytest.mark.asyncio
async def test_upload_accepts_a_file_checked_within_the_time_limit(
    client, local_storage, ticking_clock
):
    resp = await _upload(client, _meta("HARD-FAST"), "HARD-FAST_R1.fastq.gz", body=TWO_CHUNKS)
    assert resp.status_code == 201, resp.text


@pytest.mark.asyncio
async def test_upload_time_limit_covers_both_files_together(client, local_storage, ticking_clock):
    resp = await _upload_pair(client, "HARD-BOTH", TWO_CHUNKS, TWO_CHUNKS)
    await _assert_refused(resp, local_storage, "HARD-BOTH_R2.fastq.gz", "time limit", status=413)


_LONG_READ = b"@long\n" + b"A" * (5 << 20) + b"\n+\n" + b"I" * (5 << 20) + b"\n"
# The first CRLF straddles the 1 MiB chunk boundary.
_SPLIT_CRLF = b"@" + b"h" * ((1 << 20) - 2) + b"\r\nACGT\r\n+\r\nIIII\r\n"


@pytest.mark.parametrize(
    "content", [_reads(3) + _LONG_READ + _reads(3), _SPLIT_CRLF], ids=["long-read", "split-crlf"]
)
@pytest.mark.asyncio
async def test_upload_accepts_a_record_spread_over_chunks(client, local_storage, content):
    resp = await _upload(client, _meta("HARD-SPAN"), "HARD-SPAN_R1.fastq", body=content)
    assert resp.status_code == 201, resp.text


@pytest.mark.asyncio
async def test_upload_numbers_records_after_one_spread_over_chunks(client, local_storage):
    resp = await _upload(
        client, _meta("HARD-NUM"), "HARD-NUM_R1.fastq", body=_LONG_READ + _reads(2) + b"@cut\n"
    )
    await _assert_refused(resp, local_storage, "record 4")
