"""Ticket #471: a site's series carries a score per sample, fit from approvals only.

Seam: the HTTP API, ``GET /api/v1/pipelines/site-series``. No new route and no new
capability — the scoring rides the read #467 already shipped, so these tests drive
the same URL #467's do and assert what it gained.

Named ``test_site_anomaly_scores`` and not ``test_site_anomaly``: pytest's default
import mode makes a test module's basename its module name across the whole run, and
``analysis/tests/test_site_anomaly.py`` already owns that name. Both are collected by
the canonical run (``testpaths`` lists ``tests`` and ``analysis/tests``), so the
duplicate basename fails collection outright rather than one test.

The approvals are made through the real route of #470 and the features through the
real parser-registration route, both by way of ``test_site_baseline``'s ``approvable``.
What a sample is scored against is therefore what an approver actually approved.
"""

# ruff: noqa: F811 - the fixtures imported below are used as arguments
from __future__ import annotations

import sys

from jackpot_analysis import site_anomaly
from test_detection_provenance import seeded  # noqa: F401 - fixture, used by name
from test_local_pipeline_runner import (  # noqa: F401 - fixtures, used by name
    _clean_local_runs,
    local_dirs,
)
from test_metagenomics_pipeline import reference_data  # noqa: F401 - fixture, used by name
from test_run_results import _as_reader_of, _grant, _pk
from test_site_baseline import (  # noqa: F401 - fixtures, used by name
    PROFILE,
    _approve,
    approvable,
    other_lab,
)
from test_site_series import scrubber, stub_nextflow  # noqa: F401 - fixtures, used by name
from test_streamlit_pages import (  # noqa: F401 - fixtures, used by name
    _reload_page,
    fake_client,
    stubbed_streamlit,
)

from backend.authz.principal import sample_resource
from backend.database import execute_query, execute_write
from backend.result_reads import WITHHELD

SERIES = "/api/v1/pipelines/site-series"
# One signal's bound and value, named once: the composition signal is the one these
# tests move, because every ``approvable`` sample carries the same k-mer vector and
# the same unclassified fraction and so fits a bound of 0.0 on the other four.
NOVEL = site_anomaly.NOVEL_TAXON


async def _series(client, site: str) -> dict:
    response = await client.get(SERIES, params={"site": site})
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _baseline_of(series: dict, lab_id: int) -> dict:
    [found] = [b for b in series["anomaly"]["baselines"] if b["lab_id"] == lab_id]
    return found


def _sample_of(series: dict, sample_id: str) -> dict:
    [found] = [s for s in series["samples"] if s["sample_id"] == sample_id]
    return found


def _signal(sample: dict, name: str) -> dict:
    [found] = [s for s in sample["evidence"]["novelty"] if s["name"] == name]
    return found


def _dated(sample_id: str, day: int) -> None:
    """Set a sample's collection date, which is what the series orders by.

    Every ``approvable`` sample is collected on one hardcoded day, and a series of
    samples that share a date has no trajectory and no stable order. Called before
    the approval, never after: changing the date is one of the edits migration
    ``b7d40e1f9a25``'s triggers end an approval on.
    """
    execute_write(
        "UPDATE samples SET date_collected = :d WHERE sample_id = :s",
        {"d": f"2026-02-{day:02d}", "s": sample_id},
    )


async def _approved_series(client, approvable, site: str, count: int, **kwargs) -> list[str]:
    """``count`` samples at ``site``, each a day apart, each approved into the baseline."""
    ids = []
    for day in range(1, count + 1):
        _, run_id, sample_id = await approvable(site, **kwargs)
        _dated(sample_id, day)
        assert (await _approve(client, sample_id, run_id)).status_code == 201
        ids.append(sample_id)
    return ids


# ── Criterion 4: only approved samples influence a score ─────────────────────


async def test_only_an_approval_moves_the_bounds_and_undoing_it_moves_them_back(client, approvable):
    """The whole of criterion 4, on one baseline, in the order it is lived.

    The ninth sample lists a species the first eight do not, so the composition bound
    is the one that moves: with eight members no member names a taxon the others miss,
    and holding the ninth out of nine does. The other four bounds are 0.0 throughout,
    because ``approvable`` gives every sample the same vector and the same unclassified
    fraction — which is the point, a bound is the site's own spread and this site has
    none on those four.
    """
    site = "anomaly-criterion-4"
    await _approved_series(client, approvable, site, 8)
    _, ninth_run, ninth = await approvable(site, profile=PROFILE | {"Vibrio cholerae": 6.9})
    _dated(ninth, 9)

    unapproved = _baseline_of(await _series(client, site), 1)

    assert (unapproved["members"], unapproved["mature"]) == (8, True)
    assert unapproved["bounds"][NOVEL] == 0.0
    assert unapproved["false_alarm_per_signal"] == 1 / 9

    assert (await _approve(client, ninth, ninth_run)).status_code == 201
    approved = _baseline_of(await _series(client, site), 1)

    assert (approved["members"], approved["bounds"][NOVEL]) == (9, 6.9)
    assert approved["false_alarm_per_signal"] == 1 / 10

    # A `sample:update` the approver never saw: the trigger ends the approval, so the
    # bounds are the eight-member bounds again and no edit of ours put them back.
    response = await client.patch(
        f"/api/v1/samples/{_pk(ninth)}", json={"date_collected": "2026-03-01"}
    )
    assert response.status_code == 200, response.text

    assert _baseline_of(await _series(client, site), 1) == unapproved


# ── Criterion 4, the other half: one lab's approvals are not another's ───────


async def test_two_labs_at_one_site_do_not_score_each_others_samples(client, approvable, other_lab):
    """``wwtp_name`` is free text, so two labs write the same site name.

    The second lab has approved nothing, and its sample must come back immature rather
    than scored against the first lab's eight — the failure that would show as a
    confident score drawn from another tenant's history.
    """
    site = "anomaly-two-labs"
    await _approved_series(client, approvable, site, 8)
    _, _, theirs = await approvable(site)
    _dated(theirs, 9)
    execute_write(
        "UPDATE samples SET lab_id = :lab WHERE sample_id = :s", {"lab": other_lab, "s": theirs}
    )

    series = await _series(client, site)

    mine, other = _baseline_of(series, 1), _baseline_of(series, other_lab)
    assert (mine["members"], mine["mature"]) == (8, True)
    assert (other["members"], other["mature"]) == (0, False)
    assert other["reason"] == "0 approved samples; 8 needed"
    assert all(not s["evaluated"] for s in _sample_of(series, theirs)["evidence"]["novelty"])
    # Not borrowed from the mature baseline next to it.
    assert all(s["bound"] is None for s in _sample_of(series, theirs)["evidence"]["novelty"])


# ── An immature baseline shows immature, never a score ───────────────────────


async def test_below_eight_approvals_nothing_is_evaluated(client, approvable):
    site = "anomaly-immature"
    await _approved_series(client, approvable, site, 3)

    series = await _series(client, site)

    baseline = _baseline_of(series, 1)
    assert (baseline["mature"], baseline["members"]) == (False, 3)
    assert baseline["reason"] == "3 approved samples; 8 needed"
    assert baseline["false_alarm_per_signal"] is None
    assert set(baseline["bounds"]) == set(site_anomaly.SIGNAL_ORDER)
    assert all(bound is None for bound in baseline["bounds"].values())
    for sample in series["samples"]:
        for signal in sample["evidence"]["novelty"]:
            assert (signal["value"], signal["bound"]) == (None, None), signal
            assert (signal["evaluated"], signal["exceeds"]) == (False, False), signal


# ── The spike stands out and the series does not ─────────────────────────────


async def test_a_sample_carrying_a_taxon_the_site_has_never_shown_exceeds(client, approvable):
    """Criterion 5's shape, on synthetic input: the series is quiet, the spike is not.

    Not the real spiked fixture — that needs the Copenhagen reads and hours of
    Nextflow, and ``test_site_series`` holds it behind ``-m real_nextflow``. What this
    pins is that the composition signal fires on a spike-shaped profile at all, and
    that a sample whose profile the baseline already covers does not.

    The second half is also this file's canary for the ``taxon_name IS NOT NULL``
    filter on the series' profile read. ``_store_profile`` writes one nameless
    species row per sample, which the baseline snapshot cannot carry (it would be a
    null JSON key) — so drop that filter and every quiet sample here exceeds, because
    each carries a taxon its own baseline provably does not list.
    """
    site = "anomaly-spike"
    quiet = await _approved_series(client, approvable, site, 8)
    _, _, spiked = await approvable(site, profile=PROFILE | {"Vibrio cholerae": 6.9})
    _dated(spiked, 9)

    series = await _series(client, site)

    flagged = _signal(_sample_of(series, spiked), NOVEL)
    assert (flagged["value"], flagged["bound"]) == (6.9, 0.0)
    assert (flagged["exceeds"], flagged["evaluated"]) == (True, True)
    assert flagged["detail"] == "Vibrio cholerae"
    for sample_id in quiet:
        ordinary = _signal(_sample_of(series, sample_id), NOVEL)
        assert ordinary["exceeds"] is False, sample_id
        assert ordinary["evaluated"] is True, sample_id


# ── The shape a reader reads ─────────────────────────────────────────────────


async def test_evidence_is_in_gate_order_and_the_claim_limit_is_the_modules(client, approvable):
    site = "anomaly-shape"
    [only] = await _approved_series(client, approvable, site, 1)

    series = await _series(client, site)

    sample = _sample_of(series, only)
    assert list(sample["evidence"]) == ["screening", "novelty", "tolerance", "budget"]
    assert (sample["evidence"]["tolerance"], sample["evidence"]["budget"]) == (None, None)
    assert [s["name"] for s in sample["evidence"]["novelty"]] == list(site_anomaly.SIGNAL_ORDER)
    assert list(sample["evidence"]["novelty"][0]) == [
        "name",
        "value",
        "bound",
        "exceeds",
        "evaluated",
        "detail",
    ]
    assert series["anomaly"]["limits"] == site_anomaly.CLAIM_LIMIT
    assert list(_baseline_of(series, 1)) == [
        "lab_id",
        "site",
        "members",
        "mature",
        "reason",
        "false_alarm_per_signal",
        "bounds",
    ]


async def test_the_screening_outcome_is_the_first_gate_and_the_series_carries_it(
    client, approvable
):
    site = "anomaly-screening"
    _, run_id, sample_id = await approvable(site)
    execute_write(
        "INSERT INTO screening_results (run_id, sample_id, outcome, complete, "
        "windows_screened, windows_flagged, tool_name) "
        "VALUES (:r, :s, 'FLAGGED', TRUE, 12, 1, 'commec')",
        {"r": run_id, "s": sample_id},
    )

    assert _sample_of(await _series(client, site), sample_id)["evidence"]["screening"] == "FLAGGED"

    execute_write("DELETE FROM screening_results WHERE run_id = :r", {"r": run_id})


async def test_no_measurement_of_a_baseline_member_is_returned(client, approvable):
    """A baseline is other samples' features. They shape the bounds and go no further.

    The vector in particular: 2080 floats per member, and the series docstring has
    promised since #467 that it is for the scoring and not for reading.
    """
    site = "anomaly-no-leak"
    await _approved_series(client, approvable, site, 8)

    series = await _series(client, site)

    assert all("kmer_vector" not in sample for sample in series["samples"])
    assert all("lab_id" not in sample for sample in series["samples"])
    assert all("species_percent" not in sample for sample in series["samples"])
    assert set(_baseline_of(series, 1)) & {"members_detail", "kmer_vector", "mean_kmer"} == set()
    assert isinstance(_baseline_of(series, 1)["members"], int)


# ── A score never differs by who is looking ──────────────────────────────────


async def test_a_baseline_with_a_member_the_caller_cannot_read_is_withheld_whole(
    client, approvable, monkeypatch
):
    """Every figure a fit produces is a statistic of its members.

    So a caller who may read the scored sample but not the baseline it is scored
    against gets no member count, no bounds, no false-alarm rate, no values and no
    novel-taxon name — not a score fit from the subset they can read, which would make
    "is this sample unusual" a question with a different answer per viewer.

    Both answers are read from the same site in one test, because all-or-nothing is a
    claim about the pair and not about either alone.
    """
    site = "anomaly-withheld"
    await _approved_series(client, approvable, site, 8)
    _, _, mine = await approvable(site, profile=PROFILE | {"Vibrio cholerae": 6.9})
    _dated(mine, 9)

    full = _baseline_of(await _series(client, site), 1)
    flagged = _signal(_sample_of(await _series(client, site), mine), NOVEL)

    assert (full["members"], full["mature"]) == (8, True)
    assert (flagged["exceeds"], flagged["detail"]) == (True, "Vibrio cholerae")

    # A caller granted this one sample. Each approvable sample has a run of its own,
    # so every baseline member sits behind a run this caller reads nothing from.
    _as_reader_of(client, monkeypatch, mine)
    series = await _series(client, site)

    assert [s["sample_id"] for s in series["samples"]] == [mine]
    withheld = _baseline_of(series, 1)
    assert withheld == {"lab_id": 1, "site": site, "mature": False, "reason": WITHHELD}
    # Named one by one: each is a statistic of members this caller may not read, and a
    # regression would most likely restore them one key at a time.
    assert not {"members", "bounds", "false_alarm_per_signal"} & set(withheld)
    for signal in _sample_of(series, mine)["evidence"]["novelty"]:
        assert (signal["value"], signal["bound"], signal["detail"]) == (None, None, None), signal
        assert (signal["evaluated"], signal["exceeds"]) == (False, False), signal
    # The claim limit is not a member's measurement and is still said.
    assert series["anomaly"]["limits"] == site_anomaly.CLAIM_LIMIT


async def test_one_unreadable_member_of_eight_withholds_the_baseline(
    client, approvable, monkeypatch
):
    """The boundary of the rule: seven of eight members readable is still withheld.

    A check that asked whether *every* member was unreadable would pass the test
    above and fail this one.
    """
    site = "anomaly-one-hidden"
    members = await _approved_series(client, approvable, site, 8)
    _, _, mine = await approvable(site)
    _dated(mine, 9)

    email = _as_reader_of(client, monkeypatch, mine)
    reader = execute_query("SELECT id FROM users WHERE email = :e", {"e": email})[0]["id"]
    for member in members[:-1]:
        _grant(reader, "sample:read_detail", sample_resource(_pk(member)).scope)

    series = await _series(client, site)
    assert sorted(s["sample_id"] for s in series["samples"]) == sorted([*members[:-1], mine])
    assert _baseline_of(series, 1) == {
        "lab_id": 1,
        "site": site,
        "mature": False,
        "reason": WITHHELD,
    }
    for sample in series["samples"]:
        assert not any(signal["evaluated"] for signal in sample["evidence"]["novelty"])

    # The eighth grant is the whole difference.
    _grant(reader, "sample:read_detail", sample_resource(_pk(members[-1])).scope)
    full = _baseline_of(await _series(client, site), 1)
    assert (full["members"], full["mature"]) == (8, True)


# ── The page ─────────────────────────────────────────────────────────────────

PAGE = "frontend.pages.wastewater_site"


def _signal_payload(name: str, **fields) -> dict:
    return {
        "name": name,
        "value": None,
        "bound": None,
        "exceeds": False,
        "evaluated": False,
        "detail": None,
    } | fields


def _page_payload(*, mature: bool, signals: list[dict]) -> dict:
    """What the page is handed: one sample, one baseline, as the API shapes them."""
    return {
        "site": "plant-a",
        "taxa": ["Escherichia coli"],
        "samples": [
            {
                "sample_id": "S1",
                "run_id": "r1",
                "collection_date": "2026-01-08",
                "total_reads": 1000,
                "unclassified_fraction": 0.3,
                "platform": "NovaSeq 6000",
                "batch": None,
                "host_reads_removed": None,
                "host_depleted_reads": None,
                "abundance": {"Escherichia coli": 12.5},
                "other_percent": 3.0,
                "evidence": {
                    "screening": "NO_FLAGS",
                    "novelty": signals,
                    "tolerance": None,
                    "budget": None,
                },
            }
        ],
        "anomaly": {
            "baselines": [
                {
                    "lab_id": 1,
                    "site": "plant-a",
                    "members": 9 if mature else 3,
                    "mature": mature,
                    "reason": None if mature else "3 approved samples; 8 needed",
                    "false_alarm_per_signal": 0.1 if mature else None,
                    "bounds": dict.fromkeys(site_anomaly.SIGNAL_ORDER),
                }
            ],
            "limits": site_anomaly.CLAIM_LIMIT,
        },
    }


def _draw(stubbed_streamlit, fake_client, payload: dict) -> list[tuple]:
    """Render the page over ``payload`` and return what it drew.

    The page is imported here and never at this module's top level: a page module
    runs ``render()`` on import, so importing one for a constant would run it against
    the real ``streamlit`` and the real API before any fixture is in place.
    """
    fake_client.canned[("GET", "/api/v1/wastewater/sites")] = ["plant-a"]
    fake_client.canned[("GET", SERIES)] = payload
    _reload_page(PAGE)
    return stubbed_streamlit.calls


def _page_constant(name: str) -> str:
    return getattr(sys.modules[PAGE], name)


def _texts(calls: list[tuple], name: str) -> list[str]:
    return [str(args[0]) for called, args, _ in calls if called == name and args]


def _tables(calls: list[tuple]) -> list:
    return [args[0] for called, args, _ in calls if called == "dataframe" and args]


def test_the_page_captions_the_claim_limit_from_the_payload(stubbed_streamlit, fake_client):
    """Read off the response, not written here. A page holding its own copy of the
    sentence is a claim limit that outlives the scoring it describes."""
    calls = _draw(
        stubbed_streamlit,
        fake_client,
        _page_payload(
            mature=True,
            signals=[_signal_payload(name) for name in site_anomaly.SIGNAL_ORDER],
        ),
    )

    assert site_anomaly.CLAIM_LIMIT in _texts(calls, "caption")


def test_an_immature_baseline_is_a_notice_with_the_count_and_no_table(
    stubbed_streamlit, fake_client
):
    calls = _draw(
        stubbed_streamlit,
        fake_client,
        _page_payload(
            mature=False,
            signals=[_signal_payload(name) for name in site_anomaly.SIGNAL_ORDER],
        ),
    )

    [notice] = [w for w in _texts(calls, "warning") if "not scored" in w]
    assert "3 approved samples; 8 needed" in notice
    # The charts' own "Samples" expander table is the only one left.
    assert not any(
        "unclassified_trend" in str(list(getattr(t, "columns", []))) for t in _tables(calls)
    )
    assert site_anomaly.CLAIM_LIMIT in _texts(calls, "caption")


def test_a_mature_baseline_gets_a_table_the_false_alarm_rate_and_marked_exceedances(
    stubbed_streamlit, fake_client
):
    calls = _draw(
        stubbed_streamlit,
        fake_client,
        _page_payload(
            mature=True,
            signals=[
                _signal_payload(
                    site_anomaly.NOVEL_TAXON,
                    value=6.9,
                    bound=0.0,
                    exceeds=True,
                    evaluated=True,
                    detail="Vibrio cholerae",
                ),
                _signal_payload(site_anomaly.UNCLASSIFIED, value=0.01, bound=0.05, evaluated=True),
                # Computed by nothing: an immature-shaped signal inside a mature
                # baseline, which is what a member carrying no k-mer vector leaves.
                _signal_payload(site_anomaly.KMER_DISTANCE),
            ],
        ),
    )

    assert any("10.0%" in text for text in _texts(calls, "text")), _texts(calls, "text")
    [scores] = [t for t in _tables(calls) if site_anomaly.NOVEL_TAXON in list(t.columns)]
    [row] = scores.to_dict("records")
    assert row[site_anomaly.NOVEL_TAXON] == "6.9 vs 0 EXCEEDS"
    assert row[site_anomaly.UNCLASSIFIED] == "0.01 vs 0.05"
    assert row[site_anomaly.KMER_DISTANCE] == "not evaluated"
    assert row["Screening"] == "NO_FLAGS"
    # The taxon name is table data; nothing on this page renders it as markdown.
    assert row["Detail"] == "Vibrio cholerae"
    assert "Vibrio cholerae" not in " ".join(_texts(calls, "markdown") + _texts(calls, "write"))


def test_the_page_renders_a_withheld_baseline_as_not_evaluated_with_its_reason(
    stubbed_streamlit, fake_client
):
    """The withheld entry carries no member count, so a page reading one would raise.

    Built from ``_withheld``'s four keys and not from ``_page_payload``, which always
    supplies a count: a page that reached for ``members`` on a baseline that is not
    mature would pass every other test in this file.
    """
    payload = _page_payload(
        mature=False, signals=[_signal_payload(name) for name in site_anomaly.SIGNAL_ORDER]
    )
    payload["anomaly"]["baselines"] = [
        {"lab_id": 1, "site": "plant-a", "mature": False, "reason": WITHHELD}
    ]

    calls = _draw(stubbed_streamlit, fake_client, payload)

    [notice] = [w for w in _texts(calls, "warning") if "not scored" in w]
    assert WITHHELD in notice
    assert _page_constant("NOT_EVALUATED") in notice
    assert not any(site_anomaly.NOVEL_TAXON in list(t.columns) for t in _tables(calls))


def test_a_not_evaluated_signal_is_never_shown_as_fine(stubbed_streamlit, fake_client):
    """The whole reason ``evaluated`` is on the wire: ``exceeds`` is false either way."""
    calls = _draw(
        stubbed_streamlit,
        fake_client,
        _page_payload(
            mature=True,
            signals=[
                _signal_payload(site_anomaly.KMER_TREND),
                _signal_payload(site_anomaly.UNCLASSIFIED, value=0.0, bound=0.2, evaluated=True),
            ],
        ),
    )

    [scores] = [t for t in _tables(calls) if site_anomaly.KMER_TREND in list(t.columns)]
    [row] = scores.to_dict("records")
    assert row[site_anomaly.KMER_TREND] == "not evaluated"
    assert row[site_anomaly.KMER_TREND] not in ("", None, row[site_anomaly.UNCLASSIFIED])
