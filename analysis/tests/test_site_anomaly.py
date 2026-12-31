# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2024-present Glen Otero
"""Scoring a sample against its site's baseline.

The arithmetic is tested directly on feature rows: no database, no app, no
fixtures beyond the two builders below. That is acceptance criterion three, and
it is the reason ADR-0019 puts this package outside `backend`.

Every vector here is built, not drawn: `_vector` moves a named amount of mass
between two bins of a uniform distribution, and `_offset_at` bisects for the
amount that lands a target distance away. Nothing depends on a random seed, and
the distances the spike test asserts are the ones #467 measured.
"""

from __future__ import annotations

import dataclasses
import math
from datetime import date, timedelta

import pytest
from jackpot_analysis.site_anomaly import (
    KMER_DISTANCE,
    KMER_TREND,
    MIN_MEMBERS,
    NOVEL_TAXON,
    SIGNAL_ORDER,
    UNCLASSIFIED,
    UNCLASSIFIED_TREND,
    FeatureRow,
    SampleEvidence,
    evidence,
    fit,
    hellinger,
)

SITE = "copenhagen-lynetten"
BINS = 64
SHARE = 1.0 / BINS

# Two species every baseline sample lists, from the fixture's measured top taxa.
CORE = {"Pseudolactococcus raffinolactis": 7.2, "Acidovorax temperans": 6.3}


def _vector(offset: float) -> tuple[float, ...]:
    """Uniform over `BINS`, with `offset` of mass moved from bin 1 into bin 0.

    One knob, monotone in distance from any reference below it, which is what
    makes `_offset_at` a bisection rather than a search.
    """
    vector = [SHARE] * BINS
    vector[0] = SHARE + offset
    vector[1] = SHARE - offset
    return tuple(vector)


def _offset_at(target: float, reference: tuple[float, ...], *, above: float) -> float:
    """The offset whose vector sits `target` away from `reference`.

    `above` is the reference's own offset: distance is V-shaped around it, and
    bisection needs the increasing half.
    """
    low, high = above, SHARE
    assert hellinger(_vector(high), reference) >= target, "target is outside this family"
    for _ in range(200):
        middle = (low + high) / 2.0
        if hellinger(_vector(middle), reference) < target:
            low = middle
        else:
            high = middle
    return high


def _spread(seed: int, bins: int = 16) -> tuple[float, ...]:
    """A deterministic frequency vector; `seed` picks a different shape."""
    weights = [1 + (seed * (index + 1) * 7919) % 23 for index in range(bins)]
    total = sum(weights)
    return tuple(weight / total for weight in weights)


def _row(
    sample_id: str,
    *,
    day: int = 0,
    unclassified: float | None = 0.62,
    offset: float | None = 0.0,
    species: dict[str, float] | None = None,
    screening: str | None = "NO_FLAGS",
) -> FeatureRow:
    return FeatureRow(
        sample_id=sample_id,
        collection_date=date(2015, 11, 20) + timedelta(days=day),
        unclassified_fraction=unclassified,
        kmer_vector=None if offset is None else _vector(offset),
        species_percent=dict(CORE) | (species or {}),
        screening_outcome=screening,
    )


def _baseline(**overrides):
    """Eight ordinary members: a small spread of vectors, drifting unclassified.

    `MIN_MEMBERS` of them exactly, so the mature path is exercised at the number
    the module actually ships with rather than at a comfortable one.
    """
    rows = [
        _row(
            f"ERR356286{index + 1}",
            day=index * 5,
            unclassified=0.59 + 0.005 * index,
            offset=0.0005 * (index - 4),
        )
        for index in range(MIN_MEMBERS)
    ]
    return fit(rows, SITE, **overrides), rows


def _signals(sample: FeatureRow, baseline, *, previous: FeatureRow | None = None):
    return {signal.name: signal for signal in evidence(sample, baseline, previous=previous).novelty}


# --------------------------------------------------------------------------
# hellinger
# --------------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(1, 6))
def test_hellinger_is_zero_against_itself(seed: int) -> None:
    assert hellinger(_spread(seed), _spread(seed)) == pytest.approx(0.0, abs=1e-12)


def test_hellinger_is_one_on_disjoint_support() -> None:
    assert hellinger((1.0, 0.0, 0.0), (0.0, 0.5, 0.5)) == pytest.approx(1.0)


@pytest.mark.parametrize("seed", range(1, 6))
def test_hellinger_is_symmetric(seed: int) -> None:
    left, right = _spread(seed), _spread(seed + 1)
    assert hellinger(left, right) == pytest.approx(hellinger(right, left))


@pytest.mark.parametrize("seed", range(1, 8))
def test_hellinger_stays_in_the_unit_interval(seed: int) -> None:
    distance = hellinger(_spread(seed), _spread(seed * 3 + 1))
    assert 0.0 <= distance <= 1.0


def test_hellinger_refuses_vectors_of_different_length() -> None:
    with pytest.raises(ValueError, match="different length"):
        hellinger((0.5, 0.5), (1.0,))


# --------------------------------------------------------------------------
# fit
# --------------------------------------------------------------------------


def test_a_thin_baseline_is_immature_and_says_how_thin() -> None:
    baseline, _ = _baseline()
    thin = fit(baseline.members[:-1], SITE)

    assert thin.mature is False
    assert "7" in thin.reason and str(MIN_MEMBERS) in thin.reason
    assert thin.false_alarm_per_signal is None
    assert thin.mean_kmer is None
    assert thin.median_unclassified is None
    assert set(thin.bounds) == set(SIGNAL_ORDER)
    assert all(bound is None for bound in thin.bounds.values())


def test_an_immature_baseline_scores_nothing() -> None:
    """ADR-0020: show "immature", never a number the baseline cannot support."""
    thin = fit([_row("ERR3562861"), _row("ERR3562862", day=5)], SITE)
    sample = _row("COPENHAGEN-SPIKE", day=60, species={"Vibrio cholerae": 6.9})

    for signal in evidence(sample, thin, previous=None).novelty:
        assert signal.value is None, signal
        assert signal.bound is None, signal
        assert signal.exceeds is False, signal
        assert signal.detail is None, signal


def test_the_implied_false_alarm_rate_is_one_over_n_plus_one() -> None:
    """Exposed rather than inferred: at `MIN_MEMBERS` it is 11%, not the 5% that
    ADR-0020's stated specificity would need 19 members for."""
    baseline, _ = _baseline()
    assert baseline.false_alarm_per_signal == pytest.approx(1.0 / (MIN_MEMBERS + 1))
    assert baseline.false_alarm_per_signal > 0.05


def test_fit_does_not_depend_on_the_order_members_arrive_in() -> None:
    baseline, rows = _baseline()
    shuffled = rows[5:] + rows[:2] + rows[2:5][::-1]

    assert shuffled != rows
    assert fit(shuffled, SITE) == baseline


def test_fit_refuses_members_that_disagree_on_vector_length() -> None:
    _, rows = _baseline()
    odd = dataclasses.replace(rows[3], kmer_vector=_spread(1))
    with pytest.raises(ValueError, match="k-mer vector length"):
        fit([*rows[:3], odd, *rows[4:]], SITE)


# --------------------------------------------------------------------------
# The measurement that decided the design (#467)
# --------------------------------------------------------------------------


def test_the_kmer_arm_does_not_fire_on_spike_shaped_input() -> None:
    """#467, made a standing fact.

    The spiked fixture sample sits 0.015 from the baseline mean 6-mer vector while
    the baseline's own leave-one-out distances reach 0.055. Those two numbers are
    reproduced here by construction, not approximated: the outlier's offset is
    bisected so its leave-one-out distance is exactly 0.055, and the spike's so its
    distance to the fitted mean is exactly 0.015.

    The assertion is that `exceeds` is False. If someone later adds a hand-set
    k-mer threshold, or swaps the leave-one-out maximum for something tighter, this
    goes red and the conversation starts at the measurement instead of at an
    opinion.
    """
    ordinary = [
        _row(f"ERR356286{index + 1}", day=index * 5, offset=0.0005 * (index - 3))
        for index in range(MIN_MEMBERS - 1)
    ]
    outlier_offset = _offset_at(
        0.055,
        tuple(
            sum(column) / len(ordinary)
            for column in zip(*(r.kmer_vector for r in ordinary), strict=True)
        ),
        above=0.0,
    )
    members = [*ordinary, _row("ERR3562865", day=99, offset=outlier_offset)]
    baseline = fit(members, SITE)

    assert baseline.bounds[KMER_DISTANCE] == pytest.approx(0.055, abs=5e-4)

    mean_offset = sum(0.0005 * (i - 3) for i in range(MIN_MEMBERS - 1))
    mean_offset = (mean_offset + outlier_offset) / MIN_MEMBERS
    spike = _row(
        "COPENHAGEN-SPIKE",
        day=120,
        unclassified=0.667,
        offset=_offset_at(0.015, baseline.mean_kmer, above=mean_offset),
        species={"Vibrio cholerae": 6.9},
    )
    signals = _signals(spike, baseline, previous=members[-1])

    assert signals[KMER_DISTANCE].value == pytest.approx(0.015, abs=5e-4)
    assert signals[KMER_DISTANCE].exceeds is False, (
        "the 6-mer vector separated a 2.0% spike, which #467 measured that it does "
        "not. Check the construction above before believing the detector."
    )
    # And the signal that does the work, which is why composition is scored at all.
    assert signals[NOVEL_TAXON].exceeds is True
    assert signals[NOVEL_TAXON].detail == "Vibrio cholerae"


# --------------------------------------------------------------------------
# novel_taxon
# --------------------------------------------------------------------------


def test_a_novel_taxon_above_its_bound_fires() -> None:
    baseline, _ = _baseline()
    sample = _row("COPENHAGEN-SPIKE", day=60, species={"Vibrio cholerae": 6.9})
    signal = _signals(sample, baseline)[NOVEL_TAXON]

    assert signal.value == pytest.approx(6.9)
    assert signal.detail == "Vibrio cholerae"
    assert signal.exceeds is True


def test_a_novel_taxon_below_its_bound_does_not_fire() -> None:
    """The bound is the baseline's own novelty, so a site that already shows a
    private taxon at 0.5% does not flag a new one at 0.2%."""
    _, rows = _baseline()
    rows[2] = dataclasses.replace(rows[2], species_percent=dict(CORE) | {"Aeromonas caviae": 0.5})
    baseline = fit(rows, SITE)
    assert baseline.bounds[NOVEL_TAXON] == pytest.approx(0.5)

    signal = _signals(_row("S", day=60, species={"Vibrio cholerae": 0.2}), baseline)[NOVEL_TAXON]
    assert signal.value == pytest.approx(0.2)
    assert signal.exceeds is False


def test_a_taxon_one_member_lists_is_not_novel_at_any_abundance() -> None:
    """ "Absent from the baseline" means listed in no approved member's profile at
    all. No floor — see `_novel_to`'s docstring for the risk that leaves and the
    measurement that would set one."""
    _, rows = _baseline()
    rows[4] = dataclasses.replace(rows[4], species_percent=dict(CORE) | {"Vibrio cholerae": 0.001})
    baseline = fit(rows, SITE)

    sample = _row("COPENHAGEN-SPIKE", day=60, species={"Vibrio cholerae": 6.9})
    signal = _signals(sample, baseline)[NOVEL_TAXON]

    assert signal.value == 0.0
    assert signal.detail is None
    assert signal.exceeds is False


def test_novel_taxa_are_maximised_and_never_summed() -> None:
    """Fifty tail taxa at 0.1% must not reach a bound one taxon at 6.9% clears.

    Summing would give 5.0 and flag Bracken's long tail of one-sample species on
    every sample, which is the failure this is a maximum to avoid.
    """
    _, rows = _baseline()
    rows[2] = dataclasses.replace(rows[2], species_percent=dict(CORE) | {"Aeromonas caviae": 0.5})
    baseline = fit(rows, SITE)

    tail = {f"Unnamed sp. {index}": 0.1 for index in range(50)}
    assert sum(tail.values()) == pytest.approx(5.0)

    quiet = _signals(_row("TAIL", day=60, species=tail), baseline)[NOVEL_TAXON]
    loud = _signals(_row("SPIKE", day=60, species={"Vibrio cholerae": 6.9}), baseline)[NOVEL_TAXON]

    assert quiet.value == pytest.approx(0.1)
    assert quiet.exceeds is False
    assert loud.exceeds is True


# --------------------------------------------------------------------------
# The other three signals
# --------------------------------------------------------------------------


def test_the_unclassified_signal_measures_deviation_from_the_median() -> None:
    baseline, _ = _baseline()
    assert baseline.median_unclassified == pytest.approx(0.6075)

    signal = _signals(_row("S", day=60, unclassified=0.90), baseline)[UNCLASSIFIED]
    assert signal.value == pytest.approx(0.90 - 0.6075)
    assert signal.exceeds is True


def test_the_trend_signals_are_silent_with_no_previous_sample() -> None:
    baseline, rows = _baseline()
    sample = _row("S", day=60, unclassified=0.90, offset=0.01)

    alone = _signals(sample, baseline, previous=None)
    for name in (UNCLASSIFIED_TREND, KMER_TREND):
        assert alone[name].value is None, name
        assert alone[name].exceeds is False, name

    following = _signals(sample, baseline, previous=rows[-1])
    assert following[UNCLASSIFIED_TREND].value == pytest.approx(0.90 - 0.625)
    assert following[KMER_TREND].value is not None
    assert following[UNCLASSIFIED_TREND].exceeds is True


def test_a_missing_vector_is_no_evidence_rather_than_weak_evidence() -> None:
    baseline, rows = _baseline()
    sample = _row("S", day=60, offset=None)

    signals = _signals(sample, baseline, previous=rows[-1])
    assert signals[KMER_DISTANCE].value is None
    assert signals[KMER_DISTANCE].exceeds is False
    assert signals[KMER_TREND].value is None
    assert signals[KMER_TREND].exceeds is False
    # The signals that do not need a vector still answer.
    assert signals[UNCLASSIFIED].value is not None


def test_a_signal_exactly_at_its_bound_does_not_exceed_it() -> None:
    """A bound is a value the baseline itself reached, so matching it is ordinary."""
    baseline, _ = _baseline()
    at_bound = baseline.median_unclassified + baseline.bounds[UNCLASSIFIED]

    assert _signals(_row("S", day=60, unclassified=at_bound), baseline)[UNCLASSIFIED].exceeds is (
        False
    )
    just_over = math.nextafter(at_bound, 1.0)
    assert _signals(_row("S", day=60, unclassified=just_over), baseline)[UNCLASSIFIED].exceeds is (
        True
    )


# --------------------------------------------------------------------------
# The gate order, and the refusal to fuse
# --------------------------------------------------------------------------


def test_evidence_fields_are_the_gate_order() -> None:
    """ADR-0020: screening gates novelty, then tolerance, then budget. The field
    order is the record of that, so reordering the dataclass fails here."""
    assert [field.name for field in dataclasses.fields(SampleEvidence)] == [
        "sample_id",
        "screening",
        "novelty",
        "tolerance",
        "budget",
    ]


def test_tolerance_and_budget_are_undefined_not_passing() -> None:
    """ADR-0020 names those stages without defining them."""
    baseline, _ = _baseline()
    scored = evidence(_row("S", day=60), baseline, previous=None)
    assert scored.tolerance is None
    assert scored.budget is None
    assert scored.screening == "NO_FLAGS"


def test_every_signal_is_reported_separately_and_in_order() -> None:
    """No fused number: five signals, each with its own value, bound and verdict."""
    baseline, _ = _baseline()
    scored = evidence(
        _row("S", day=60, unclassified=0.95, species={"Vibrio cholerae": 6.9}),
        baseline,
        previous=None,
    )

    assert tuple(signal.name for signal in scored.novelty) == SIGNAL_ORDER
    assert len(SIGNAL_ORDER) == 5
    assert not hasattr(scored, "score")
    # Two signals fired here and they stay two, with the names attached.
    assert {signal.name for signal in scored.novelty if signal.exceeds} == {
        UNCLASSIFIED,
        NOVEL_TAXON,
    }


def test_members_with_no_species_listed_leave_composition_unevaluated():
    """An empty snapshot is a missing composition, never a measured empty one.

    Read as measured, eight empty members fit a bound of 0.0 over no known species,
    and every later sample exceeds it on whatever it lists first.
    """
    _, rows = _baseline()
    baseline = fit([dataclasses.replace(row, species_percent={}) for row in rows], SITE)

    assert baseline.mature is True
    assert baseline.bounds[NOVEL_TAXON] is None
    signal = _signals(_row("S", day=60, species={"Vibrio cholerae": 6.9}), baseline)[NOVEL_TAXON]
    assert (signal.evaluated, signal.exceeds) == (False, False)


def test_an_undated_member_sorts_last_as_the_series_shows_it():
    _, rows = _baseline()
    undated = dataclasses.replace(rows[0], collection_date=None)

    assert fit([undated, *rows[1:]], SITE).members[-1] == undated
