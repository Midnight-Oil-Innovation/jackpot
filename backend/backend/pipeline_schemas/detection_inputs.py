"""Measurements a sample is screened and scored on — one row per (run, sample).

What the metagenomics pipeline measures is filled in when it loads; the columns
a later pipeline owns (assembly, host depletion, k-mer vector) stay empty until
that pipeline runs.
"""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, ConfigDict, Field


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
    kmer_vector: list[float] | None = Field(None, description="Fixed-length k-mer frequencies.")
