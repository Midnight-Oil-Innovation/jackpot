"""Ticket #467, security review: where a stored vector and a site key come from.

Two things must not depend on who wrote the row:

* A k-mer vector exists only for reads the scrubber had cleaned. Two things write
  ``detection_inputs``: the loader of a local run, and the parser-registration route.
  Both go through ``backend.detection_provenance``, and a record of what the run read
  that is missing counts as "not scrubbed".
* A sample's site and date are the sample's own. A row, or the pipeline that wrote it,
  cannot put a sample into another site's series, because the series is read from
  ``samples`` and the registration route overwrites what the body says.

Seam: the HTTP API (registration route, site view), with the stub ``nextflow`` of
``test_site_series`` for the loader. One test reads the source for writers.
"""

# ruff: noqa: F811 - the fixtures imported below are used as arguments
from __future__ import annotations

import json
import re
import uuid
from pathlib import Path

import pytest
from test_local_pipeline_runner import _drive, _launch  # noqa: F401
from test_metagenomics_pipeline import _metagenomics
from test_site_series import (  # noqa: F401
    SERIES,
    _clean_local_runs,
    _series,
    _site_samples,
    local_dirs,
    reference_data,
    stub_nextflow,
)

from backend import detection_provenance
from backend.database import execute_query, execute_write

BACKEND = Path(__file__).resolve().parents[1] / "backend" / "backend"
DIMENSIONS = 2080
VECTOR = [1 / DIMENSIONS] * DIMENSIONS


def _seed(scrub_status, *, site: str = "plant-a") -> tuple[str, str, int, str]:
    """A run still in progress over one sample of ``site``, with the run's record of
    what it read. ``scrub_status`` is a value, or the string ``"unrecorded"`` for none.
    Returns ``(run_id, token, sample pk, sample_id)``."""
    sample_id = f"PROV-{uuid.uuid4().hex[:8]}"
    pk = execute_write(
        """
        INSERT INTO samples
            (sample_id, lab_id, project_id, owner_id, source_type, organism_name,
             type_of_experiment, library_preparation_method, sequencing_protocol,
             sequencing_platform, sequencing_lab, date_collected, date_sequenced,
             collection_facility, collection_location_country, wwtp_name)
        VALUES
            (:s, 1, 1, 1, 'Human', 'metagenome', 'WGS', 'x', 'x', 'Illumina',
             'Example Sequencing Lab', '2026-01-15', '2026-01-17', 'Example Hospital',
             'United States', :site)
        RETURNING id
        """,
        {"s": sample_id, "site": site},
    )[0]["id"]
    run_id, token = f"prov-run-{uuid.uuid4().hex[:8]}", "tok-" + uuid.uuid4().hex
    recorded = None if scrub_status == "unrecorded" else json.dumps({str(pk): scrub_status})
    execute_write(
        """
        INSERT INTO pipeline_runs
            (lab_id, project_id, launched_by_id, pipeline_name, pipeline_version, run_id,
             pipeline_token, status, sample_ids, input_scrub_status)
        VALUES (1, 1, 1, 'jackpot-metagenomics', '1.0.0', :run, :tok, 'RUNNING', :ids,
                CAST(:recorded AS JSONB))
        """,
        {"run": run_id, "tok": token, "ids": [pk], "recorded": recorded},
    )
    return run_id, token, pk, sample_id


@pytest.fixture
def seeded():
    made: list[tuple[str, int]] = []

    def make(scrub_status, **kwargs):
        run_id, token, pk, sample_id = _seed(scrub_status, **kwargs)
        made.append((run_id, pk))
        return run_id, token, sample_id

    yield make
    for run_id, pk in made:
        for table in ("detection_inputs", "pipeline_results"):
            execute_write(f"DELETE FROM {table} WHERE run_id = :r", {"r": run_id})  # noqa: S608
        execute_write("DELETE FROM pipeline_runs WHERE run_id = :r", {"r": run_id})
        execute_write("DELETE FROM samples WHERE id = :pk", {"pk": pk})


async def _register(client, run_id, token, sample_id, **fields):
    return await client.post(
        f"/api/v1/pipelines/{run_id}/results/detection_inputs",
        json={"sample_id": sample_id, **fields},
        headers={"X-Pipeline-Token": token},
    )


def _stored(run_id: str) -> list[dict]:
    return execute_query("SELECT * FROM detection_inputs WHERE run_id = :r", {"r": run_id})


async def test_registering_a_vector_for_scrubbed_reads_stores_it(client, seeded):
    run_id, token, sample_id = seeded("COMPLETE")

    response = await _register(client, run_id, token, sample_id, kmer_vector=VECTOR)

    assert response.status_code == 201, response.text
    assert len(_stored(run_id)[0]["kmer_vector"]) == DIMENSIONS


@pytest.mark.parametrize("status", ["PENDING", "SKIPPED", "IN_PROGRESS", "unrecorded"])
async def test_registering_a_vector_for_reads_not_known_scrubbed_is_refused(client, seeded, status):
    run_id, token, sample_id = seeded(status)

    response = await _register(client, run_id, token, sample_id, kmer_vector=VECTOR)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "KMER_VECTOR_REFUSED"
    assert _stored(run_id) == []


async def test_a_row_without_a_vector_needs_no_scrub_record(client, seeded):
    run_id, token, sample_id = seeded("unrecorded")

    response = await _register(client, run_id, token, sample_id, unclassified_fraction=0.4)

    assert response.status_code == 201, response.text
    assert _stored(run_id)[0]["kmer_vector"] is None


async def test_only_the_metagenomics_pipeline_may_register_a_vector(client, seeded):
    run_id, token, sample_id = seeded("COMPLETE")
    execute_write(
        "UPDATE pipeline_runs SET pipeline_name = 'jackpot-sc2' WHERE run_id = :r", {"r": run_id}
    )

    response = await _register(client, run_id, token, sample_id, kmer_vector=VECTOR)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "KMER_VECTOR_REFUSED"
    assert _stored(run_id) == []


@pytest.mark.parametrize(
    ("run", "expected"),
    [
        ({"input_scrub_status": {"7": "COMPLETE"}}, True),
        ({"input_scrub_status": {"7": "SKIPPED"}}, False),  # excused is not cleaned
        ({"input_scrub_status": {"8": "COMPLETE"}}, False),  # another sample's
        ({"input_scrub_status": {}}, False),
        ({"input_scrub_status": None}, False),
        ({}, False),
    ],
)
def test_a_missing_record_of_what_the_run_read_is_not_scrubbed(run, expected):
    assert detection_provenance.reads_were_scrubbed(run, 7) is expected


async def test_registering_a_row_overwrites_the_site_and_date_the_body_claims(client, seeded):
    run_id, token, sample_id = seeded("COMPLETE", site="plant-a")

    response = await _register(
        client,
        run_id,
        token,
        sample_id,
        collection_site_key="plant-b",
        collection_date="1999-01-01",
    )

    assert response.status_code == 201, response.text
    [row] = _stored(run_id)
    assert (row["collection_site_key"], str(row["collection_date"])) == ("plant-a", "2026-01-15")


async def test_a_run_cannot_put_a_sample_into_another_sites_series(
    client, valid_human_sample, stub_nextflow, reference_data
):
    [sample_id] = await _site_samples(client, valid_human_sample, ["2026-01-08"], site="plant-a")
    run_id = await _launch(client, sample_id, pipeline_id=_metagenomics())
    assert (await _drive(client, run_id))["status"] == "COMPLETED"
    # Whoever wrote the row, by whatever route, says the sample belongs to plant-b.
    execute_write(
        "UPDATE detection_inputs SET collection_site_key = 'plant-b', "
        "collection_date = '1999-01-01' WHERE run_id = :r",
        {"r": run_id},
    )

    assert (await _series(client, site="plant-b"))["samples"] == []
    [shown] = (await _series(client, site="plant-a"))["samples"]
    assert (shown["sample_id"], shown["collection_date"]) == (sample_id, "2026-01-08")


async def test_a_run_that_is_not_the_metagenomics_pipeline_is_not_in_the_series(client, seeded):
    run_id, token, sample_id = seeded("COMPLETE", site="plant-a")
    assert (
        await _register(client, run_id, token, sample_id, unclassified_fraction=0.1)
    ).status_code == 201
    execute_write("UPDATE pipeline_runs SET status = 'COMPLETED' WHERE run_id = :r", {"r": run_id})
    # Control: as the metagenomics pipeline's run it is in the series.
    assert [s["sample_id"] for s in (await _series(client, site="plant-a"))["samples"]] == [
        sample_id
    ]

    execute_write(
        "UPDATE pipeline_runs SET pipeline_name = 'jackpot-sc2' WHERE run_id = :r", {"r": run_id}
    )

    assert (await _series(client, site="plant-a"))["samples"] == []


def test_every_writer_of_detection_inputs_goes_through_the_provenance_check():
    """A third writer of ``kmer_vector`` would be a third place to forget the scrub gate.

    ``INSERT INTO detection_inputs`` is the loader's; ``INSERT INTO {...}`` over a result
    type is the registration route's, and would take ``detection_inputs`` as readily as
    any other table. A new module that writes either fails this until it is named here and
    uses ``backend.detection_provenance``.
    """
    writers = {
        path.relative_to(BACKEND).as_posix()
        for path in BACKEND.rglob("*.py")
        if re.search(r"INSERT INTO (detection_inputs|\{)|UPDATE detection_inputs", path.read_text())
    }

    # The canary: the two writers that exist are found, so an empty scan cannot pass.
    assert writers == {"result_loading.py", "routers/pipelines.py"}
    for name in writers:
        used = re.findall(
            r"detection_provenance\.(vetted|reads_were_scrubbed)", (BACKEND / name).read_text()
        )
        assert used, f"{name} writes detection rows without asking detection_provenance"
