"""Measurements a sample is screened and scored on — one row per (run, sample).

What the metagenomics pipeline measures is filled in when it loads; the columns
a later pipeline owns (assembly, host depletion, k-mer vector) stay empty until
that pipeline runs.
"""

from __future__ import annotations

import math
from datetime import date

from pydantic import BaseModel, ConfigDict, Field, field_validator

# The k-mer vector: frequencies of the canonical six-mers, (4**6 + 4**3) / 2 of them.
# pipelines/nextflow/metagenomics/bin/kmer_vector.py writes it; the backend may not
# import that, so tests/test_kmer_vector.py and test_site_series.py hold the two to
# the same number.
KMER_K = 6
KMER_DIMENSIONS = (4**KMER_K + 4 ** (KMER_K // 2)) // 2


class DetectionInputs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sample_id: str = Field(..., description="JACKPOT sample identifier.")
    collection_site_key: str | None = Field(
        None, description="The collection site the sample belongs to (samples.wwtp_name)."
    )
    collection_date: date | None = None
    total_reads: int | None = Field(
        None, ge=0, description="Read pairs the classifier saw: classified plus unclassified."
    )
    unclassified_fraction: float | None = Field(
        None, ge=0, le=1, description="Share of those pairs Kraken2 left unclassified."
    )
    contig_n50: int | None = Field(None, ge=0, description="N50 of the assembly, if assembled.")
    fraction_assembled: float | None = Field(
        None, ge=0, le=1, description="Share of reads that went into contigs, if assembled."
    )
    platform: str | None = Field(None, description="Sequencing instrument the sample records.")
    batch: str | None = Field(
        None, description="instrument:run:flowcell from the first read name, if it has one."
    )
    library_index: str | None = Field(
        None, description="Library index (barcode) from the first read name, if it has one."
    )
    tool_versions: dict[str, str] | None = None
    database_versions: dict[str, str] | None = None
    host_reads_removed: int | None = Field(None, ge=0)
    host_depleted_reads: int | None = Field(None, ge=0)
    kmer_vector: list[float] | None = Field(
        None,
        description=(
            f"Frequencies of the {KMER_DIMENSIONS} canonical {KMER_K}-mers of the sample's "
            "host-depleted reads, in lexicographic order; they sum to 1."
        ),
    )

    @field_validator("kmer_vector")
    @classmethod
    def _one_fixed_length(cls, vector: list[float] | None) -> list[float] | None:
        """Distances between samples mean nothing unless every vector has the same axes."""
        if vector is None:
            return None
        if len(vector) != KMER_DIMENSIONS:
            raise ValueError(f"a k-mer vector has {KMER_DIMENSIONS} entries, not {len(vector)}")
        if not all(math.isfinite(v) and v >= 0 for v in vector) or not math.isclose(
            sum(vector), 1.0, abs_tol=1e-6
        ):
            raise ValueError("a k-mer vector is non-negative frequencies that sum to 1")
        return vector
