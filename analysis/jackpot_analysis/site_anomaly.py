# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2024-present Glen Otero
"""How unusual one sample is for its wastewater collection site.

Plain functions over feature rows. No database, no web framework, no `backend`
import — ADR-0019, enforced by `analysis/tests/test_analysis_imports_nothing.py`.
The platform-side adapter that reads `site_baseline_entries` and `detection_inputs`
and writes the result lives in `backend` and calls this; it is a later slice.

**What this claims.** It flags a sample as unusual for its own site's approved
baseline. It does not detect unknown pathogens, and it does not say a flagged
sample is a threat. ADR-0020 §"The claim is limited".

## Signals are never fused

ADR-0020: evidence is ordered screening → novelty → tolerance → budget, and no
signal is combined with another into one number. `SampleEvidence`'s field order
*is* that gate order, and `evidence()` returns the five novelty signals each with
its own value, its own bound and its own `exceeds`. A caller that wants a single
verdict composes one itself and owns the composition; nothing here hides which
signal fired. `tolerance` and `budget` are `None` because ADR-0020 leaves their
definitions an open item for the detection spec.

## Every bound is the baseline's own leave-one-out maximum

There is exactly one hand-set number in this module, `MIN_MEMBERS`. Each signal's
bound is the largest value that same statistic takes *within* the baseline, with
the member being measured left out of what it is measured against. So a bound is
a property of the site, fit from the site's own approved history, and a new
sample exceeding it is a sample outside everything the site has shown.

Under exchangeability that construction has a known error rate: a fresh draw from
the same distribution is the largest of `n + 1` values with probability
`1 / (n + 1)`, so `Baseline.false_alarm_per_signal` is that figure. It is
**nominal**: the rank argument needs exchangeable, tie-free statistics, and a
member's leave-one-out score (against n - 1 others) is not exchangeable with a
new sample's score (against all n). Nothing here has measured the real rate. It is a
stored field rather than a comment because it is the honest reading of a thin
baseline, and the alternative is a reader inferring a specificity the fit does
not have.

## MIN_MEMBERS is 8, knowingly below what ADR-0020 implies

ADR-0020 states a 95% specificity operating point, which is one false alarm in
twenty samples. Inverting `1 / (n + 1) <= 0.05` gives `n >= 19`. Eight is less
than half of that: at eight members `false_alarm_per_signal` is `1/9`, about 11%
per signal, and five signals are reported per sample.

Eight is the number anyway because the only real wastewater series available is
ten samples (`pipelines/nextflow/metagenomics/fixture/README.md`, PRJEB34633),
and the spiked fixture is built from the tenth, so scoring it honestly leaves
nine at most. A `MIN_MEMBERS` of 19 would make every baseline in the repository
immature and the scoring path unexercised by anything but synthetic input.

ADR-0020 also says the sample count at which a baseline-readiness check passes is
not calibrated on real embeddings. This is that uncalibrated number, named, with
its implied rate exposed next to every score it produces. Raising it is a
one-constant change once a calibration exists.

## Composition is a signal because the k-mer arm measurably is not one

Issue #467 measured it on the fixture. The spiked sample — 2.0% of its pairs
swapped for simulated *Vibrio cholerae* — sits at Hellinger distance 0.015 from
the baseline mean 6-mer vector, while the baseline's own leave-one-out distances
run to 0.055. Mixing *V. cholerae* 6-mer frequencies in at 20% of reads still
only reached 0.040. At k = 6 the spike is inside ordinary baseline variation, and
a detector built from the vector, the unclassified fraction and their trends
flags nothing — which is the failure mode worth naming: a detector reads as built
and detects nothing.

Bracken separates it cleanly: *V. cholerae* is 6.9% of classified reads and the
top species in the spiked sample, and is listed in no baseline sample. So
`novel_taxon` is the fourth signal. `analysis/tests/test_site_anomaly.py` pins the
k-mer arm's silence on spike-shaped input so that measurement stays a standing
fact rather than a note in a README.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date

#: The fewest approved members a baseline is fit from. See the module docstring:
#: this is the only hand-set number here, and it is below what ADR-0020's stated
#: specificity implies.
MIN_MEMBERS = 8

#: What a score claims, in the words a reader is shown. Here rather than in the
#: API or the page because those two would otherwise each hold a copy, and a claim
#: limit that drifts between the thing that computes the score and the thing that
#: displays it is worse than none: whichever copy is read is not the one the code
#: was written against. Every surface echoes this string. ADR-0020 §"The claim is
#: limited" is what it summarises.
CLAIM_LIMIT = "Flags samples unusual for their site. Does not detect unknown pathogens."

UNCLASSIFIED = "unclassified"
KMER_DISTANCE = "kmer_distance"
NOVEL_TAXON = "novel_taxon"
UNCLASSIFIED_TREND = "unclassified_trend"
KMER_TREND = "kmer_trend"

#: The order `evidence()` reports novelty signals in, and the keys of
#: `Baseline.bounds`. Composition (`NOVEL_TAXON`) is third because it is the
#: signal that actually separates the fixture; see the module docstring.
SIGNAL_ORDER = (UNCLASSIFIED, KMER_DISTANCE, NOVEL_TAXON, UNCLASSIFIED_TREND, KMER_TREND)


@dataclass(frozen=True, slots=True)
class FeatureRow:
    """One sample's measurements, as a pipeline run read them.

    `species_percent` is Bracken's species-rank estimate, name to percent of
    classified reads. `screening_outcome` is commec's — FLAGGED, NO_FLAGS or
    INCOMPLETE — or None when no screen ran.
    """

    sample_id: str
    collection_date: date | None
    unclassified_fraction: float | None
    kmer_vector: tuple[float, ...] | None
    species_percent: Mapping[str, float]
    screening_outcome: str | None


@dataclass(frozen=True, slots=True)
class Signal:
    """One statistic, its baseline bound, and whether it went past it.

    `value` and `bound` are None where the input does not support the statistic —
    an immature baseline, a missing vector, no previous sample. `exceeds` is then
    False: no evidence is not weak evidence.

    Which is why `evaluated` exists and every reader must carry it. A signal that
    could not be computed and a signal that was computed and stayed inside its
    bound both read `exceeds=False`, and they mean opposite things: the second is
    a sample this site has seen the likes of, the first is a sample nobody looked
    at. Eight approved members of which one carries a k-mer vector fits no k-mer
    bound, and without this field the page would show that silence as calm.
    """

    name: str
    value: float | None
    bound: float | None
    exceeds: bool
    detail: str | None
    evaluated: bool


@dataclass(frozen=True, slots=True)
class Baseline:
    """What one site's approved samples say is ordinary for that site.

    `members` is sorted, so a `Baseline` does not depend on the order `fit` was
    handed its rows in. `bounds` is keyed by `SIGNAL_ORDER`, every value either a
    leave-one-out maximum or None.
    """

    site: str
    members: tuple[FeatureRow, ...]
    mature: bool
    reason: str | None
    false_alarm_per_signal: float | None
    bounds: Mapping[str, float | None]
    mean_kmer: tuple[float, ...] | None
    median_unclassified: float | None
    species: frozenset[str]


@dataclass(frozen=True, slots=True)
class SampleEvidence:
    """One sample's evidence, in gate order.

    Field order is ADR-0020's gate order: screening gates novelty, then tolerance,
    then budget. `tolerance` and `budget` are None because ADR-0020 names those
    stages without defining them.
    """

    sample_id: str
    screening: str | None
    novelty: tuple[Signal, ...]
    tolerance: None
    budget: None


def hellinger(p: Sequence[float], q: Sequence[float]) -> float:
    """Hellinger distance between two frequency vectors, in [0, 1].

    0 for identical vectors, 1 for vectors with no support in common. Symmetric.
    The k-mer vectors it is used on are non-negative and sum to 1
    (`backend/backend/pipeline_schemas/detection_inputs.py` enforces that), which
    is what makes the upper bound 1 rather than merely finite.
    """
    if len(p) != len(q):
        raise ValueError(f"vectors of different length: {len(p)} and {len(q)}")
    total = sum((math.sqrt(a) - math.sqrt(b)) ** 2 for a, b in zip(p, q, strict=True))
    # Clamped because the square root of a float sum can land a hair over 1.
    return min(1.0, math.sqrt(total / 2.0))


def _mean(vectors: Sequence[Sequence[float]]) -> tuple[float, ...]:
    return tuple(sum(column) / len(vectors) for column in zip(*vectors, strict=True))


def _novel_to(profile: Mapping[str, float], known: Iterable[str]) -> tuple[float, str | None]:
    """The largest abundance in `profile` among taxa `known` does not list.

    A **maximum**, never a sum. Bracken's species list has a long tail of taxa
    that appear in one sample and nowhere else; summing over novel taxa lets that
    tail accumulate past any bound while no single taxon is remarkable, which
    scores sequencing noise and buries the one real step. The fixture is the
    worked case: *V. cholerae* at 6.9% is one taxon, and fifty tail taxa at 0.1%
    each must not reach it.

    **No abundance floor, deliberately.** "Absent from the baseline" means listed
    in no approved member's profile at all, at any abundance. A floor is not set
    here because no measurement sets one; inventing a cutoff would be the
    hand-tuned threshold the rest of this module exists to avoid. The risk that
    leaves is real and worth stating: one member listing the taxon at a trace
    level silences the signal for every later sample, so a single Bracken
    false-positive read of *V. cholerae* in one baseline sample would hide the
    spike. The measurement that settles it is the abundance distribution of taxa
    appearing in exactly one of the ten PRJEB34633 baseline samples — if that
    tail sits below some percentile cleanly, that percentile is the floor, and it
    is fit from the site's own data like every bound here.
    """
    known = frozenset(known)
    novel = {name: pct for name, pct in profile.items() if name not in known}
    if not novel:
        return 0.0, None
    top = max(novel, key=lambda name: (novel[name], name))
    return novel[top], top


def _leave_one_out_unclassified(values: Sequence[float]) -> float | None:
    """Largest distance from a member's unclassified fraction to the others' median."""
    if len(values) < 2:
        return None
    # Listed because holding one out is slice-and-join, and ``Sequence`` has no ``+``.
    values = list(values)
    return max(
        abs(value - statistics.median(values[:i] + values[i + 1 :]))
        for i, value in enumerate(values)
    )


def _leave_one_out_kmer(vectors: Sequence[tuple[float, ...]]) -> float | None:
    """Largest distance from a member's vector to the mean of the other members'."""
    if len(vectors) < 2:
        return None
    vectors = list(vectors)
    return max(
        hellinger(vector, _mean(vectors[:i] + vectors[i + 1 :])) for i, vector in enumerate(vectors)
    )


def _leave_one_out_novel(rows: Sequence[FeatureRow]) -> float | None:
    """Largest novel-taxon score a member scores against the other members.

    This is what makes the bound answer "how much novelty does this site show on
    its own?" — on a site whose members each list a few taxa the others do not,
    the bound rises and a new sample has to clear that, with no cutoff typed in.
    """
    if len(rows) < 2:
        return None
    rows = list(rows)
    return max(
        _novel_to(
            row.species_percent,
            (name for other in rows[:i] + rows[i + 1 :] for name in other.species_percent),
        )[0]
        for i, row in enumerate(rows)
    )


def _largest_step(values: Sequence[float]) -> float | None:
    """Largest step between consecutive members, in the order `fit` sorted them.

    The two trend bounds are the one place "leave-one-out" is loose: a step is a
    statistic of a *pair*, so the bound is the largest value the statistic takes
    over the baseline's own consecutive pairs rather than over single members held
    out. It is still the baseline's own maximum and still nothing hand-set, but
    the error rate the module docstring derives is the leave-one-out argument's
    and does not transfer to these two unexamined. `false_alarm_per_signal` is
    reported once per baseline and so overstates its own applicability here; what
    settles it is the step distribution across the PRJEB34633 series, the same
    measurement the novel-taxon floor waits on.
    """
    if len(values) < 2:
        return None
    return max(abs(b - a) for a, b in zip(values, values[1:], strict=False))


def _largest_kmer_step(vectors: Sequence[tuple[float, ...]]) -> float | None:
    """Largest distance between consecutive members. See `_largest_step`."""
    if len(vectors) < 2:
        return None
    return max(hellinger(a, b) for a, b in zip(vectors, vectors[1:], strict=False))


def fit(members: Iterable[FeatureRow], site: str, *, minimum: int = MIN_MEMBERS) -> Baseline:
    """Fit a site's baseline from its approved samples.

    `members` are the approved rows and only those: an unapproved sample reaches
    this function only if a caller put it in the list, and the platform's one
    writer of baseline membership is `backend/backend/site_baseline.py`, which
    requires `anomaly:approve_baseline` (#470).

    Sorts `members` itself, by collection date then sample id, so the fit does not
    depend on the order the rows arrive in. The trend bounds read that order, so
    leaving it to the caller would make a query's `ORDER BY` load-bearing.

    Below `minimum` members the result is immature: every derived field None and
    `reason` naming the count. ADR-0020 requires showing "immature" rather than a
    score a thin baseline cannot support.

    `minimum` may only be raised. A caller who could lower it could buy a mature
    baseline, and so a score, from any number of samples — the floor is the whole
    of what stops a score nothing supports, so it is not a caller's to soften.
    """
    if minimum < MIN_MEMBERS:
        raise ValueError(f"minimum may not go below MIN_MEMBERS ({MIN_MEMBERS}), got {minimum}")
    # Undated members last, as the series orders them, so the consecutive pairs the
    # trend bounds are fit from are the pairs the series scores.
    rows = tuple(
        sorted(
            members,
            key=lambda row: (
                row.collection_date is None,
                row.collection_date or date.min,
                row.sample_id,
            ),
        )
    )
    if len(rows) < minimum:
        return Baseline(
            site=site,
            members=rows,
            mature=False,
            reason=f"{len(rows)} approved samples; {minimum} needed",
            false_alarm_per_signal=None,
            bounds=dict.fromkeys(SIGNAL_ORDER),
            mean_kmer=None,
            median_unclassified=None,
            species=frozenset(),
        )

    vectors = [row.kmer_vector for row in rows if row.kmer_vector is not None]
    if vectors and len({len(vector) for vector in vectors}) > 1:
        raise ValueError("baseline members disagree on k-mer vector length")
    unclassified = [
        row.unclassified_fraction for row in rows if row.unclassified_fraction is not None
    ]

    bounds = {
        UNCLASSIFIED: _leave_one_out_unclassified(unclassified),
        KMER_DISTANCE: _leave_one_out_kmer(vectors),
        # A member with no species listed has no composition, not an empty one (an
        # approval that predates the snapshot, or one whose profile was erased). It
        # is left out, as a member with no vector is left out of the k-mer bounds.
        NOVEL_TAXON: _leave_one_out_novel([row for row in rows if row.species_percent]),
        UNCLASSIFIED_TREND: _largest_step(unclassified),
        KMER_TREND: _largest_kmer_step(vectors),
    }
    # Enough members, and not one usable feature between them: the count says
    # mature and nothing was fit. Reporting that as a mature baseline would make
    # every signal read "did not exceed" when none of them was ever computed.
    if all(bound is None for bound in bounds.values()):
        return Baseline(
            site=site,
            members=rows,
            mature=False,
            reason=f"{len(rows)} approved samples carry no feature a bound can be fit from",
            false_alarm_per_signal=None,
            bounds=bounds,
            mean_kmer=None,
            median_unclassified=None,
            species=frozenset(),
        )

    return Baseline(
        site=site,
        members=rows,
        mature=True,
        reason=None,
        # The largest of n + 1 exchangeable values is the new one with this
        # probability. Nominal, not measured (module docstring). Reported per
        # signal, not per sample: five signals are returned and this is the rate
        # of each one alone.
        false_alarm_per_signal=1.0 / (len(rows) + 1),
        bounds=bounds,
        mean_kmer=_mean(vectors) if vectors else None,
        median_unclassified=statistics.median(unclassified) if unclassified else None,
        species=frozenset(name for row in rows for name in row.species_percent),
    )


def _signal(name: str, value: float | None, detail: str | None, baseline: Baseline) -> Signal:
    bound = baseline.bounds.get(name)
    if not baseline.mature:
        return Signal(
            name=name, value=None, bound=None, exceeds=False, detail=None, evaluated=False
        )
    return Signal(
        name=name,
        value=value,
        bound=bound,
        # Strict: a bound is a value the baseline itself reached, so matching it
        # is ordinary. None on either side is no evidence, not weak evidence.
        exceeds=value is not None and bound is not None and value > bound,
        detail=detail,
        evaluated=value is not None and bound is not None,
    )


def evidence(
    sample: FeatureRow, baseline: Baseline, *, previous: FeatureRow | None
) -> SampleEvidence:
    """Score one sample against its site's baseline, in gate order.

    `previous` is the sample before this one in the site's series, or None when
    there is none; the two trend signals are None without it. Nothing is fused:
    the caller reads the five signals.
    """
    deviation = (
        abs(sample.unclassified_fraction - baseline.median_unclassified)
        if sample.unclassified_fraction is not None and baseline.median_unclassified is not None
        else None
    )
    distance = (
        hellinger(sample.kmer_vector, baseline.mean_kmer)
        if sample.kmer_vector is not None and baseline.mean_kmer is not None
        else None
    )
    novel, novel_taxon = _novel_to(sample.species_percent, baseline.species)
    unclassified_step = (
        abs(sample.unclassified_fraction - previous.unclassified_fraction)
        if previous is not None
        and sample.unclassified_fraction is not None
        and previous.unclassified_fraction is not None
        else None
    )
    kmer_step = (
        hellinger(sample.kmer_vector, previous.kmer_vector)
        if previous is not None
        and sample.kmer_vector is not None
        and previous.kmer_vector is not None
        else None
    )

    return SampleEvidence(
        sample_id=sample.sample_id,
        screening=sample.screening_outcome,
        novelty=(
            _signal(UNCLASSIFIED, deviation, None, baseline),
            _signal(KMER_DISTANCE, distance, None, baseline),
            _signal(NOVEL_TAXON, novel, novel_taxon, baseline),
            _signal(UNCLASSIFIED_TREND, unclassified_step, None, baseline),
            _signal(KMER_TREND, kmer_step, None, baseline),
        ),
        tolerance=None,
        budget=None,
    )
