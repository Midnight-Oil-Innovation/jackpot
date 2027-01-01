"""Every read of a run's results goes through this module (spec #451, story 54).

A future policy gateway wraps these functions; routes and pages do not query
the result tables or open output files themselves. The route decides who the
caller is allowed to see and passes that in as a ``SampleAccess``.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from fastapi.encoders import jsonable_encoder
from jackpot_analysis import site_anomaly

from backend import detection_provenance
from backend.database import execute_query
from backend.pipeline_schemas import RESULT_SCHEMAS

MULTIQC_REPORT = "multiqc/multiqc_report.html"


_READ_OUTPUTS = (
    "fastp/{0}.fastp.json",
    "fastp/{0}_R1.trimmed.fastq.gz",
    "fastp/{0}_R2.trimmed.fastq.gz",
)
_ASSEMBLY_OUTPUTS = (
    "assembly/{0}/shovill/{0}.contigs.fa",
    "assembly/{0}/quast/report.tsv",
    "mlst/{0}.tsv",
    "mlst/{0}.versions.json",
    "amrfinderplus/{0}.tsv",
    "amrfinderplus/{0}.versions.json",
)
_SPECIES_OUTPUTS = ("kraken2/{0}_report.txt", "bracken/{0}_report.txt")
# The Kraken2 database the metagenomics pipeline classifies against, which is
# part of the file names. No underscore: the taxprofiler parsers cut at the last.
KRAKEN2_DATABASE = "kraken2-standard-8gb"
_COMPOSITION_OUTPUTS = (
    f"kraken2/{{0}}_{KRAKEN2_DATABASE}.kraken2.report.txt",
    "kraken2/{0}.kraken2.version",
    f"bracken/{{0}}_{KRAKEN2_DATABASE}.bracken.tsv",
    "bracken/{0}.bracken.version",
)
# What the metagenomics pipeline writes only for some samples or some launches: a
# k-mer vector for a scrubbed sample, MEGAHIT's contigs and figures when the launch
# asked for assembly. They are the sample's, and erased with it, but a run that
# lacks them is not missing anything.
_OPTIONAL_COMPOSITION_OUTPUTS = (
    "kmer/{0}.kmer.json",
    "megahit/{0}.contigs.fa.gz",
    "megahit/{0}.assembly.json",
)
# Not in _PUBLISHED: the screen may legitimately write nothing (its process is allowed to
# fail), and a file that was never written is no reason to doubt an erasure. The row
# stored in its place says the sample was not cleared.
_SCREENING_OUTPUTS = ("screening/{0}/{0}.commec.json",)
_SCRUB_OUTPUTS = (
    "scrub/{0}.scrub.json",
    "scrub/{0}_R1.clean.fastq.gz",
    "scrub/{0}_R2.clean.fastq.gz",
    "scrub/{0}.single.clean.fastq.gz",  # a single-file sample, in place of the pair
)
# What an in-repo pipeline, by directory name, publishes for each sample, if not
# just the reads.
_PUBLISHED = {
    "isolate": _READ_OUTPUTS + _ASSEMBLY_OUTPUTS + _SPECIES_OUTPUTS,
    "metagenomics": _READ_OUTPUTS + _COMPOSITION_OUTPUTS,
    "scrubber": _SCRUB_OUTPUTS,
}


def output_owners(samples, pipeline: str | None = None) -> dict[str, str]:
    """``{relative path: sample}`` for the files that belong to one sample.

    Exact names from the pipelines' publish rules: a prefix match would give
    sample "A"'s ``A_R1.trimmed.fastq.gz`` to a sample named "A_R1". Without
    ``pipeline`` these are all the names any pipeline gives a sample; with it,
    only the files that pipeline always writes.
    """
    names = (
        _READ_OUTPUTS
        + _ASSEMBLY_OUTPUTS
        + _SPECIES_OUTPUTS
        + _COMPOSITION_OUTPUTS
        + _OPTIONAL_COMPOSITION_OUTPUTS
        + _SCRUB_OUTPUTS
        + _SCREENING_OUTPUTS
        if pipeline is None
        else _PUBLISHED.get(pipeline, _READ_OUTPUTS)
    )
    return {name.format(sample): sample for sample in samples for name in names}


def outputs_missing(root: Path, sample: str, pipeline: str) -> bool:
    """Whether a file a finished run of ``pipeline`` published for ``sample`` is not in ``root``."""
    written = set(output_owners([sample], pipeline))
    # A scrubber run writes a pair of cleaned files or, for a single-file sample, one.
    if pipeline == "scrubber":
        single = f"scrub/{sample}.single.clean.fastq.gz"
        if (root / single).is_file():
            written -= {f"scrub/{sample}_R{mate}.clean.fastq.gz" for mate in (1, 2)}
        else:
            written.discard(single)
    return not all((root / name).is_file() for name in written)


@dataclass(frozen=True)
class SampleAccess:
    """Which of a run's samples the caller may see. The route fills it in.

    A file owned by no listed sample, a sample the caller cannot read included,
    counts as covering the whole run. Anything not known to be statistics is
    taken to hold reads.
    """

    readable: frozenset[str]  # sample ids the caller may read
    reads: frozenset[str]  # of those, the ones whose sequence files they may have
    every_sample: bool  # all of the run's samples are readable

    def allows(self, relative: str) -> bool:
        """May the caller have the output file at ``relative``?"""
        owner = output_owners(self.readable).get(relative)
        statistics = relative.startswith("multiqc/") or relative in (
            f"fastp/{owner}.fastp.json",
            f"scrub/{owner}.scrub.json",
        )
        if owner:
            return statistics or owner in self.reads
        return self.every_sample and (statistics or self.reads == self.readable)


def output_dir(run: dict) -> Path | None:
    """The run's output directory on this machine; only local runs have one.

    Another executor's ``result_uri`` is a bucket URI, which as a path would
    resolve against the API's working directory.
    """
    if run.get("launcher_type") != "local" or not run.get("result_uri"):
        return None
    return Path(run["result_uri"])


def output_file(run: dict, relative: str) -> Path | None:
    """The file ``relative`` names inside the run's output directory, else None.

    ``..``, absolute paths and symlinks are resolved before the containment
    check.
    """
    root = output_dir(run)
    if root is None:
        return None
    try:
        root = root.resolve()
        path = (root / relative).resolve()
        if path.is_relative_to(root) and path.is_file():
            return path
    except (OSError, ValueError):  # over-long name, NUL byte
        pass
    return None


def relative_output(run: dict, file: Path) -> str:
    """The name, within the output directory, of a file ``output_file`` returned."""
    return file.relative_to(Path(run["result_uri"]).resolve()).as_posix()


def output_files(run: dict) -> list[str]:
    """Relative paths of the files in the run's output directory."""
    root = output_dir(run)
    if root is None:
        return []
    relative = (path.relative_to(root).as_posix() for path in root.rglob("*"))
    return sorted(name for name in relative if output_file(run, name))


# The report is served sandboxed, as an origin of its own, where touching
# localStorage or cookies throws and stops MultiQC before it draws a plot.
_STAND_IN_STORAGE = (
    "<script>(()=>{const m=new Map(),s={getItem:k=>m.has(k)?m.get(k):null,"
    "setItem:(k,v)=>{m.set(k,String(v))},removeItem:k=>{m.delete(k)},clear:()=>m.clear()};"
    "for(const n of ['localStorage','sessionStorage'])"
    "Object.defineProperty(window,n,{value:s});"
    "Object.defineProperty(document,'cookie',{get:()=>'',set(){}})})()</script>"
)


def inline_report(report: Path) -> str:
    """The report's HTML, able to run in a sandbox."""
    html = report.read_text(errors="replace")
    return html.replace("<head>", "<head>" + _STAND_IN_STORAGE, 1)


def run_results(run: dict, access: SampleAccess, db) -> dict:
    """What was loaded for this run, as far as the caller may see it."""
    params = {"run_id": run["run_id"]}

    def rows(sql: str) -> list[dict]:
        return jsonable_encoder(execute_query(sql, params, conn=db))

    def sample_rows(sql: str) -> list[dict]:
        return [row for row in rows(sql) if row["sample_id"] in access.readable]

    typed = {
        table: sample_rows(f"SELECT * FROM {table} WHERE run_id = :run_id ORDER BY id")  # noqa: S608
        for table in RESULT_SCHEMAS
    }
    prefix = f"{run.get('result_uri')}/"
    files = rows(
        "SELECT file_uri, file_type, sample_id FROM pipeline_files "
        "WHERE run_id = :run_id ORDER BY file_uri"
    )
    return {
        "run_id": run["run_id"],
        "status": run["status"],
        "samples": sample_rows(
            "SELECT sample_id, metrics, results_json FROM pipeline_results "
            "WHERE run_id = :run_id AND NOT tombstoned ORDER BY sample_id"
        ),
        "typed": {table: found for table, found in typed.items() if found},
        "files": [
            {"path": path, "file_type": f["file_type"], "sample_id": f["sample_id"]}
            for f in files
            if access.allows(path := f["file_uri"].removeprefix(prefix))
        ],
        "has_multiqc": access.every_sample and output_file(run, MULTIQC_REPORT) is not None,
    }


# The species a site's series shows by name; the rest are summed.
SITE_SERIES_TAXA = 10

# Columns the scoring reads off a candidate row and the response never carries.
# The vector is 2080 floats a reader has no use for (the series docstring has
# always said so); ``lab_id`` is which baseline the row was scored against, and
# that is named once per baseline instead of once per sample.
_SCORING_ONLY = ("kmer_vector", "lab_id")


def _feature_row(
    row: dict, species: dict[str, float], screening: str | None
) -> site_anomaly.FeatureRow:
    """A database row as the pure scoring takes it (ADR-0019).

    The one place the two shapes meet. ``collection_date`` is the sample's, never a
    result row's, for the same reason the series itself takes it from ``samples``.
    """
    vector = row.get("kmer_vector")
    return site_anomaly.FeatureRow(
        sample_id=row["sample_id"],
        collection_date=row["collection_date"],
        unclassified_fraction=row["unclassified_fraction"],
        kmer_vector=None if vector is None else tuple(vector),
        species_percent=species,
        screening_outcome=screening,
    )


def _as_signal(signal: site_anomaly.Signal) -> dict:
    """One signal, in the key order a reader reads it in: what, how much, against what."""
    return {
        "name": signal.name,
        "value": signal.value,
        "bound": signal.bound,
        "exceeds": signal.exceeds,
        # Never dropped, however ordinary the row looks. A signal that was not
        # computed and one that was computed and stayed inside its bound both read
        # ``exceeds: false``, and a reader that cannot tell them apart shows a
        # silence as calm. ``Signal``'s own docstring is the long form.
        "evaluated": signal.evaluated,
        "detail": signal.detail,
    }


#: Why a baseline is withheld, in the words the caller is shown. It names the
#: condition and not the members: saying how many were unreadable would be the
#: disclosure it exists to prevent.
WITHHELD = "the baseline includes approved samples this caller cannot read"


def _as_baseline(baseline: site_anomaly.Baseline, lab_id: int | None) -> dict:
    """One fitted baseline, as a caller sees it: how it was fit, not what from.

    ``members`` is a count. The members' own features shaped every bound and none of
    them is returned here or anywhere else in this response — a baseline is other
    samples' measurements, and a caller reading this site's series has not asked to
    read them, nor necessarily been granted them. ``bounds`` is keyed in
    ``SIGNAL_ORDER``, so it lines up with each sample's ``novelty`` list.

    Reached only for a baseline every one of whose members this caller may read.
    Otherwise the count, the bounds and the rate are themselves the leak — each is a
    statistic *of* those members — and ``_withheld`` answers in place of this.
    """
    return {
        "lab_id": lab_id,
        "site": baseline.site,
        "members": len(baseline.members),
        "mature": baseline.mature,
        "reason": baseline.reason,
        "false_alarm_per_signal": baseline.false_alarm_per_signal,
        "bounds": dict(baseline.bounds),
    }


def _withheld(site: str, lab_id: int | None) -> dict:
    """A baseline this caller may not have the shape of, and nothing about its members.

    Deliberately not ``_as_baseline`` minus some keys: the point is that this dict is
    built from the site and the lab alone and has no access to a fit, so no later edit
    can let a count or a bound through it. ``mature`` is false because that is the one
    word every reader already knows means "no score here", and the reason says which
    kind of "no".
    """
    return {"lab_id": lab_id, "site": site, "mature": False, "reason": WITHHELD}


def _fit_per_lab(
    site: str, labs: list[int | None], readable_in: Callable[[str], frozenset[str]], db
) -> dict[int | None, tuple[site_anomaly.Baseline, bool]]:
    """Per lab, the baseline its samples are scored against and whether it is withheld.

    One fit per lab, because ``wwtp_name`` is free text and two labs may write the
    same one; a sample is scored against the approvals of the lab that holds it and no
    other (``site_baseline.members``' contract).

    **A score is withheld whole, or given whole.** A baseline's bounds are leave-one-out
    maxima over its members, its count is a count of them, and ``novel_taxon`` answers
    which species they do not list — every figure the fit produces is a statistic of
    the members, so a caller who cannot read one member cannot be shown any of them.
    The alternative, fitting from the readable subset, is worse than refusing: it
    makes a sample's score a function of who is looking, so two analysts comparing
    notes on the same sample disagree about whether it was unusual and neither is
    wrong. ``GET /site-baseline`` filters membership by the same ``readable_in`` and
    can do so row by row because it returns the rows; a fit is not row-wise.

    The withheld lab still gets a ``Baseline``, fit from nothing, so that every signal
    of its samples comes back unevaluated through the ordinary immature path. No
    second code path decides what a withheld sample's evidence looks like, and the
    pure package needs no new parameter to express it.
    """
    # Imported here and not at module level: ``site_baseline`` reaches ``deletion``,
    # which imports this module's output helpers, so a module-level edge would be an
    # import cycle that breaks whichever of the two is imported first.
    from backend import site_baseline

    fitted: dict[int | None, tuple[site_anomaly.Baseline, bool]] = {}
    for lab_id in labs:
        members = site_baseline.members(site, db, lab_id=lab_id)
        if any(member["sample_id"] not in readable_in(member["run_id"]) for member in members):
            fitted[lab_id] = (site_anomaly.fit([], site), True)
            continue
        fitted[lab_id] = (
            site_anomaly.fit(
                [_feature_row(member, member["species_percent"] or {}, None) for member in members],
                site,
            ),
            False,
        )
    return fitted


def _anomaly(
    site: str,
    rows: list[dict],
    species: dict[str, dict[str, float]],
    readable_in: Callable[[str], frozenset[str]],
    db,
) -> dict:
    """Score the site's visible samples, each against its own lab's baseline.

    ``rows`` arrive in the order the series shows them, and ``previous`` is the row
    before this one in that order — the site's series as a reader sees it, across
    labs, because a trajectory is a property of the site's timeline and not of a
    tenancy.

    A sample that is itself an approved member of the baseline it is scored against
    is compared with a mean and a species set that include it, so it scores low by
    construction. The bounds stay leave-one-out either way, and the honest reading is
    that scoring a baseline member says little; nothing here pretends otherwise.
    """
    screening = {
        (row["run_id"], row["sample_id"]): row["outcome"]
        for row in execute_query(
            "SELECT run_id, sample_id, outcome FROM screening_results "
            "WHERE sample_id = ANY(:samples)",
            {"samples": [row["sample_id"] for row in rows]},
            conn=db,
        )
    }
    fitted = _fit_per_lab(
        site,
        # Sorted for a stable response; a lab-less sample sorts last and fits nothing,
        # which `members` already answers with no rows rather than with every lab's.
        sorted({row["lab_id"] for row in rows}, key=lambda lab: (lab is None, lab)),
        readable_in,
        db,
    )

    previous: site_anomaly.FeatureRow | None = None
    for row in rows:
        feature = _feature_row(
            row, species[row["sample_id"]], screening.get((row["run_id"], row["sample_id"]))
        )
        found = site_anomaly.evidence(feature, fitted[row["lab_id"]][0], previous=previous)
        # Gate order, ADR-0020: screening gates novelty, then tolerance, then budget.
        # `SampleEvidence`'s field order is that order and this mirrors it.
        row["evidence"] = {
            "screening": found.screening,
            "novelty": [_as_signal(signal) for signal in found.novelty],
            "tolerance": found.tolerance,
            "budget": found.budget,
        }
        previous = feature

    return {
        "baselines": [
            _withheld(site, lab_id) if withheld else _as_baseline(base, lab_id)
            for lab_id, (base, withheld) in fitted.items()
        ],
        "limits": site_anomaly.CLAIM_LIMIT,
    }


def site_series(
    site: str, readable_in: Callable[[str], frozenset[str]], db, top: int = SITE_SERIES_TAXA
) -> dict:
    """One collection site's samples over time: composition, unclassified fraction, scores.

    A sample appears once, from the newest completed run that read it. ``readable_in``
    says which of a run's samples the caller may see; it is the caller's own check
    for that run (``/results`` asks the same), so this view shows no sample, and no
    column of one, that the run's own results would not. It adds no access of its own.
    The k-mer vector is left out: it is for the scoring, not for reading.

    **The scoring reads more than it shows, so it asks the same question again.** A
    baseline is other samples' measurements, and a lab's standing approvals are not
    all readable by every caller who can read one sample at the site. Every figure a
    fit produces — the member count, each bound, the false-alarm rate, and which
    species ``novel_taxon`` found missing — is a statistic *of* those members, so a
    baseline with any member this caller cannot read is withheld whole:
    ``_fit_per_lab`` has the argument, including why the readable subset is not fit
    from instead.

    The site and date are the sample's (``samples``), never what a result row says: a
    run reporting another site's key cannot put its sample into that site's series.

    ``taxa`` are the ``top`` species with the highest mean abundance across the
    samples shown, and each sample's ``abundance`` has all of them (0.0 where Bracken
    did not list one). ``other_percent`` is every other species Bracken listed. Each
    sample's ``evidence`` is scored against the *whole* profile Bracken reported, not
    the ``top`` of it, so a novel taxon outside the shown ten still counts.

    ``anomaly`` carries one fitted baseline per lab holding a visible sample and the
    one sentence that says what a score claims; ``jackpot_analysis.site_anomaly`` owns
    both the fit and that sentence (ADR-0019).
    """
    candidates = execute_query(
        """
        SELECT d.run_id, d.sample_id, s.date_collected AS collection_date, d.total_reads,
               d.unclassified_fraction, d.platform, d.batch,
               d.host_reads_removed, d.host_depleted_reads, d.kmer_vector, s.lab_id
        FROM detection_inputs d
        JOIN pipeline_runs r ON r.run_id = d.run_id
        JOIN samples s ON s.sample_id = d.sample_id
        WHERE s.wwtp_name = :site AND r.status = 'COMPLETED' AND r.pipeline_name = :pipeline
        ORDER BY r.completed_at DESC, d.id DESC
        """,
        {"site": site, "pipeline": detection_provenance.METAGENOMICS_PIPELINE},
        conn=db,
    )
    newest: dict[str, dict] = {}
    for row in candidates:
        if row["sample_id"] not in newest and row["sample_id"] in readable_in(row["run_id"]):
            newest[row["sample_id"]] = row
    if not newest:
        return {"site": site, "taxa": [], "samples": []}

    species: dict[tuple[str, str], dict[str, float]] = defaultdict(dict)
    for row in execute_query(
        # ``taxon_name IS NOT NULL`` because the column is nullable
        # (``pipeline_schemas/taxonomic_profile.py``) and the baseline snapshot
        # drops nameless rows for its own reason — a taxon with no name cannot be a
        # JSON key (``site_baseline._SPECIES_OF``). Two readers of one table have to
        # agree on what a taxon is: without this the scored sample carries a nameless
        # species the snapshot never could, so ``novel_taxon`` fires on it for every
        # sample of every site, forever. It also kept a nameless taxon out of nothing
        # on the chart, where it could take one of the ten named places.
        "SELECT run_id, sample_id, taxon_name, abundance_percent FROM taxonomic_profile "
        "WHERE tool_name = 'bracken' AND rank = 'species' AND taxon_name IS NOT NULL "
        "AND sample_id = ANY(:samples)",
        {"samples": list(newest)},
        conn=db,
    ):
        species[(row["run_id"], row["sample_id"])][row["taxon_name"]] = row["abundance_percent"]

    shown = {sid: species[(row["run_id"], sid)] for sid, row in newest.items()}
    mean = defaultdict(float)
    for found in shown.values():
        for name, percent in found.items():
            mean[name] += percent / len(shown)
    taxa = sorted(mean, key=lambda name: (-mean[name], name))[:top]

    samples = [
        {
            **row,
            "abundance": {name: shown[sid].get(name, 0.0) for name in taxa},
            "other_percent": round(sum(p for n, p in shown[sid].items() if n not in taxa), 4),
        }
        for sid, row in newest.items()
    ]
    samples.sort(key=lambda s: (s["collection_date"] is None, s["collection_date"], s["sample_id"]))
    # Scored in the order the series shows, because `previous` is the row before this
    # one in that order; and before the scoring-only columns are dropped, because the
    # vector is what the k-mer signals are computed from.
    anomaly = _anomaly(site, samples, shown, readable_in, db)
    for row in samples:
        for column in _SCORING_ONLY:
            del row[column]
    return jsonable_encoder({"site": site, "taxa": taxa, "samples": samples, "anomaly": anomaly})
