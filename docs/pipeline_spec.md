> **Status:** Canonical — working spec for running pipelines on uploaded FASTQ, screening and anomaly detection.
<!-- last_verified: 2026-12-31 -->
<!-- verified_by: manual -->
<!-- verified_against: 0e04bf0 -->

# Pipeline, screening and detection spec

## 1. Purpose

Something to open in a browser and work on, running on one laptop: upload
paired FASTQ, launch a Nextflow pipeline by name, watch it run, read the
results and the MultiQC report. Then screen and score what came out.

There is no deadline and no staged demo. The audience, when it is ready, is
two academic collaborators on the wastewater privacy work. Work is done by
one maintainer plus coding agents.

This file is the decision record. Issue #451 carries the same spec as user
stories and testing decisions, and its sub-issues are the tickets, one per
vertical slice. Where the two disagree, this file wins. Nothing from this spec is tracked in
`active_backlog.yaml` or `todo.md`.

## 2. What is true today

Measured on 2026-12-29 by reading the code, not the docs.

- Nothing launches a pipeline. The launch route records a run and calls a
  submitter that returns a fake id. The launcher classes have no callers.
- `pipeline_catalog` has no rows outside tests.
- The upload page always fails: it never sends `type_of_experiment`, and its
  source-type list does not match the validator.
- Parsers exist for QUAST, MLST, AMRFinderPlus, Kraken2, Bracken and others.
  Typed result tables exist. No endpoint reads them.
- The completion path (weblog receiver, log poller, result loader) expects
  event names, log lines and `gs://` URIs that a local Nextflow run does not
  produce.
- There is no detection or screening code.
- Postgres 16 runs on the host, the schema is at Alembic head, and
  `backend.main` imports under Python 3.12 without Docker.

## 3. Decisions

### 3.1 Scope

In scope: Part 1 (pipelines) and Part 2 (screening and detection). Part 2's
inputs are captured from the first real run; its code is built after
pipelines run.

Frozen until this spec is delivered: homomorphic encryption, differential
privacy, federated learning, private search, the learning curriculum, FHIR,
bring-your-own-pipeline, the stub routers, and any new guard, hook, rule or
doc-governance work. Authorization serialization, Alembic single-flight and
the dependency gates stay in force.

Parked with decisions kept: the cryptWWDB and PARAPET directions. Section 8
says what this spec does so that work slots in later.

### 3.2 Environment

- Apple Silicon laptop, 36 GB RAM, 12 cores. Nextflow 24.10 on the host.
- Containers through Colima, resized to 10 CPU and 24 GiB with Rosetta so
  x86-only tool images run.
- API and UI run on the host with `uv run`. Storage is the local filesystem
  backend. No MinIO, no API container.
- One pipeline run at a time. Further launches queue.

### 3.3 How a run works

A simple in-process runner, not the weblog and poller path.

1. Launch writes a `QUEUED` run for a catalog pipeline and a set of samples.
2. A scheduler job claims the oldest queued run when none is running, writes
   a samplesheet from `sample_files`, renders the per-run config, and starts
   `nextflow run` as a non-blocking child process with its own working
   directory and log file.
3. The job watches the process. A nonzero exit is `FAILED` with the log tail
   kept. A run whose process is gone after an API restart is marked `FAILED`,
   never left `RUNNING`.
4. On exit 0 the output directory is parsed with the existing parsers and
   written to the typed result tables in one transaction. Only then is the
   run `COMPLETED`. If loading fails or is interrupted the run is `FAILED`
   with a reason that says loading, not Nextflow, failed. Loading is
   idempotent, so it can be retried on the kept output directory without
   re-running the pipeline.

The weblog receiver and log poller stay in the tree for cluster executors and
are not on this path.

### 3.4 Pipelines

Small pipelines that live in `pipelines/` first, so outputs match the parsers
already written. Community pipelines (nf-core, Bactopia) come second.

| Order | Pipeline | Steps | Fixture |
|---|---|---|---|
| 1 | Plumbing | fastp, MultiQC | tiny paired reads, under 2 minutes; permanent smoke test |
| 2 | Bacterial isolate assembly | fastp, Shovill, QUAST, Kraken2 for species and contamination, MLST, AMRFinderPlus with `--plus` | one small public isolate, full size |
| 3 | Wastewater metagenomics | fastp, Kraken2 and Bracken, MEGAHIT (switchable) | mock community; 8 to 10 samples from one site, 1 to 2 million pairs each, plus one spiked in silico |
| 4 | Human-read scrubber | host read removal, sets `scrub_status` | reads with human spike |

Paired-end Illumina only. No consensus calling. No plasmid typing yet. No
catalog row sets `required_scrub` until pipeline 4 exists; after that the
scrubber is a real run, not a bypass.

### 3.5 Reference databases

`jackpot refdata` lists, fetches and verifies databases into one directory
outside the repo, path from config. `jackpot init` gains a step that shows
the catalog with sizes and lets the operator choose what to fetch; the same
command works any time later, and can point at a pre-staged directory on a
closed network. Launching a pipeline whose database is missing fails before
queueing, with the exact fetch command in the message. Nothing downloads
during a run.

First catalog: Kraken2 and Bracken 8 GB class, MLST schemes, AMRFinderPlus,
a human reference for the scrubber, commec databases (milestone 5).

### 3.6 User interface

Streamlit first, CLI later.

- Upload: the existing page, repaired. It sends every field the validator
  requires and offers the source types the validator accepts. Large files
  stream rather than load into memory.
- Launch: pick samples, pick a pipeline by name.
- Runs: list with live status and the log tail on failure.
- Results, assembly: size, contigs, N50, GC, species, contamination, MLST,
  AMR and virulence genes.
- Results, metagenomics: composition chart, top taxa, unclassified fraction.
- MultiQC: embedded inline and downloadable, served by an API endpoint that
  applies the run's access check. Raw outputs are downloadable the same way.

Pages call the API. No page queries Postgres.

### 3.7 Input and trust fixes

Fixed inside milestones 1 and 2:

1. Uploaded filenames and sample ids are sanitized before any path is built.
2. Upload and register stop accepting client-supplied `scrub_status` and
   `pii_scan_status`.
3. Posting typed results checks the sample belongs to the run.
4. Launch checks the samples belong to the project.
5. FASTQ content validation is extended from the current first-byte check to
   whole records, read-count agreement between R1 and R2, and size and
   decompression limits.
6. A file is not linked to an existing file reference until the full content
   hash matches; the cheap fingerprint only nominates candidates.

### 3.8 Screening and detection

Screening: commec on assembled contigs. It flags and never blocks. SeqScreen
is second.

Detection, first version, CPU only, per collection site, four things:
unclassified fraction, a k-mer outlier score against the site's baseline, the
composition — a taxon absent from the site's approved baseline, at an
abundance above the baseline's own leave-one-out maximum — and the trajectory
of the first two over time. The written limit on its claim: it flags samples
unusual for their site; it does not detect unknown pathogens.

Composition is a signal because the k-mer arm measurably is not one: on the
fixture the 2% *Vibrio cholerae* spike sits at Hellinger distance 0.015 from
the baseline mean 6-mer vector, against a baseline leave-one-out median of
0.015 and maximum of 0.055, so the spike is inside ordinary baseline variation
while Bracken puts *V. cholerae* top of the spiked sample at 6.9% of
classified reads and in no baseline sample at all. Measurements in
`pipelines/nextflow/metagenomics/fixture/README.md`.

Every bound is the baseline's own leave-one-out maximum, not a constant, and a
baseline is fit from at least 8 approved samples. Eight is knowingly
uncalibrated and carries a stated cost: a fresh draw from the site's own
distribution is the largest of `n + 1` values with probability `1 / (n + 1)`,
a nominal 11% per signal at eight (the rank argument assumes exchangeable,
tie-free statistics, which is not established here), against the 95% specificity ADR-0020 names,
which needs 19. The rate is published beside every score rather than inferred.
Below the floor the site shows "immature" and no score, per ADR-0020.

A baseline is statistics of other samples, so it is shown whole or not at all:
a caller who cannot read every member of a lab's baseline is shown no member
count, no bounds, no false-alarm rate and no scores for that lab's samples,
rather than a score fit from the subset they can read. ADR-0033.

Order of evidence follows the gate model: screening gates novelty scoring,
then tolerance, then budget. This supersedes the score-fusion section of
`docs/immune_detection_core_redesign.md`.

A sample enters a site baseline only by an approved, audited action. That is
the defense against a poisoned baseline.

Captured from the first real run, in one migration: total reads,
unclassified fraction, contig N50 and fraction of reads assembled, platform,
batch and index metadata, tool and database versions, and host-depleted read
counts.

The k-mer outlier score needs a k-mer representation, so the metagenomics
pipeline also writes one fixed-length k-mer frequency vector per sample,
computed from the host-depleted reads, stored as a feature alongside the
fields above. A site baseline is the set of those vectors for its approved
samples.

The pipeline also writes one FracMinHash sketch per sample at k of 21, from
the same host-depleted reads (ADR-0032). The sketch is stored and is not
scored in the first version of detection. It feeds the k-mer control arm and
later novelty search. The k of the frequency vector and the sketch's sampling
rate are pinned before the first real run and recorded with each feature.

## 4. Milestones

1. **Plumbing.** Upload, launch, watch, MultiQC, for the plumbing pipeline.
   Done when one opt-in test runs real Nextflow from upload to parsed result.
2. **Assembly.** Reference data command, isolate pipeline, result loading,
   results page.
3. **Metagenomics.** Profiling pipeline, composition view, fixtures.
4. **Scrubber.** Real host-read removal run that sets `scrub_status`.
5. **Screening.** commec on contigs, flags stored and shown.
6. **Anomaly.** Site baseline with approval, scores, gate model, shown on the
   wastewater time series with the spiked sample.

## 5. Merge autonomy for this work

Agents merge on their own judgment once tests and review pass, including
migrations, API contract changes and new endpoints that reuse an existing
permission check unchanged.

Agents stop and bring the change to the maintainer when it:

- changes who can see or do what: `backend/backend/authz/**`,
  `auth/guards.py`, a route that adds, removes or moves a permission check,
  or a migration that creates or populates `authz_capability_grants` or
  `authz_policies`
- touches credentials, secrets, IAM, or what a deployment exposes
- carries a review finding rated important or higher that the agent believes
  is wrong (Critical Rule 76)

Items 3 and 4 of section 3.7 add permission checks and are stop items.

## 6. Non-goals

Cluster and cloud executors, resume, per-task progress, concurrent runs,
long reads, the weblog path, React, and a CLI for these flows.

## 7. Open items, defaulted

- Who approves a baseline entry: the lab's director capability, unless
  decided otherwise when milestone 6 starts.
- Fixture accessions are chosen and verified by the implementing agent and
  recorded in the fixture's README.

## 8. Seams for cryptWWDB and PARAPET

That work is a separate package with JACKPOT as its first consumer: a
policy-aware query gateway first, multi-site analytics second, synthetic data
first. None of it is built here. These rules keep the door open and cost
nothing now.

1. **One read path.** Every read of results and features goes through one
   backend module behind the API. The gateway later wraps that module; no
   page or script needs to change. The existing wastewater page that reads
   Postgres directly is not a pattern to copy.
2. **Site is a key from the first row.** Every wastewater sample carries a
   stable collection-site key, and every feature row copies it. Per-site
   baselines need it now; the site adapter needs it later. The full
   sewershed model stays parked.
3. **Detection reads features, not reads.** Anomaly scoring consumes only the
   per-sample feature table in section 3.8. A site can then compute features
   locally and share only those, or only a protected aggregate of them.
4. **Detection is plain functions.** Scoring code takes feature rows and
   returns scores, with no database or FastAPI imports, so it can move into
   the package or run inside a site adapter unchanged.
5. **Dependency points one way.** The future package imports nothing from
   `backend`. JACKPOT depends on it.
6. **Aggregates are tidy.** Abundance and feature tables are one row per
   sample per measure, numeric, with site and date. That is the shape a
   noisy release or an encrypted query operates on.
