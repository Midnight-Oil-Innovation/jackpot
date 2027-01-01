"""Where a detection row's site, date and k-mer vector may come from.

A pipeline, or whoever holds a run's token, reports these rows, and what they carry
is read later as if it were known: a site baseline is the vectors of one site's
samples, and a vector built from reads that still hold human sequence is human
sequence in a stored feature. So the two things a row must not simply assert are
settled here, once, for every writer of such a row (the loader of a local run and the
parser-registration route; ``tests/test_detection_provenance.py`` fails on a third):

* the site and date are the sample's own (``samples.wwtp_name``, ``date_collected``);
* a k-mer vector is kept only if the run's own record of what it read says the reads
  were scrubbed. A missing record is "not scrubbed".
"""

from __future__ import annotations

from backend.database import execute_query
from backend.pipeline_schemas import RESULT_SCHEMAS

# The in-repo pipeline that computes the vector and whose runs make a site's series.
METAGENOMICS_PIPELINE = "jackpot-metagenomics"


class VectorRefusedError(ValueError):
    """A k-mer vector was offered for a sample whose reads were not host-depleted."""


def reads_were_scrubbed(run: dict, sample_pk: int) -> bool:
    """Did the run read the scrubber's output for this sample?

    Decided on what the runner recorded when it took the sample's files in, not on the
    sample's status now. Nothing derived from reads is kept unless this is true, so a
    run with no such record, or none for this sample, has not scrubbed anything.
    """
    return (run.get("input_scrub_status") or {}).get(str(sample_pk)) == "COMPLETE"


def sample_site(sample_id: str, db) -> dict:
    """The sample's own collection site and date, as ``detection_inputs`` names them."""
    [sample] = execute_query(
        "SELECT wwtp_name, date_collected FROM samples WHERE sample_id = :sample_id",
        {"sample_id": sample_id},
        conn=db,
    )
    return {
        "collection_site_key": sample["wwtp_name"],
        "collection_date": sample["date_collected"],
    }


def vetted(result_type: str, record: dict, run: dict, sample_pk: int, sample_id: str, db) -> dict:
    """``record`` as a result row of ``result_type`` may be stored, or ``VectorRefusedError``.

    On every result table that has a site, the site and date become the sample's,
    whatever the body said. A k-mer vector is refused unless the sample's reads were
    scrubbed.
    """
    record = dict(record)
    if "collection_site_key" in RESULT_SCHEMAS[result_type].model_fields:
        record |= sample_site(sample_id, db)
    if record.get("kmer_vector") is not None:
        if run.get("pipeline_name") != METAGENOMICS_PIPELINE:
            raise VectorRefusedError(
                f"only {METAGENOMICS_PIPELINE} computes a k-mer vector, "
                f"not {run.get('pipeline_name')}"
            )
        if not reads_were_scrubbed(run, sample_pk):
            raise VectorRefusedError(
                "a k-mer vector is kept only for reads the scrubber had cleaned; "
                f"run {run['run_id']} did not record sample {sample_pk} as scrubbed"
            )
    return record
