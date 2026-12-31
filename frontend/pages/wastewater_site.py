"""
One wastewater collection site over time (spec #451, tickets #467 and #471).

Reads ``GET /api/v1/pipelines/site-series`` and draws, across the site's samples,
the species composition Bracken reported and the share of read pairs Kraken2 left
unclassified. A jump in the second without a change in the first is a library or
instrument change more often than biology, so the batch and platform are listed
under the charts.

Under those, one row per sample of how unusual it is for this site: a column per
signal, each the sample's value against the bound this site's own approved samples
reached. Nothing here decides anything. Which signals exist, what bounds them,
whether one was evaluated at all, and what a score claims are every one of them the
API's answer, computed in ``jackpot_analysis.site_anomaly``; this module formats
them and nothing else. No signal is combined with another, here or anywhere
(ADR-0020).

The view only shows samples whose results the signed-in user may read.
"""

from __future__ import annotations

import altair as alt
import pandas as pd
import streamlit as st

from frontend.lib.api import ApiError, get_client
from frontend.lib.session import current_user

PAGE_TITLE = "Wastewater site over time"
SS_SITE = "wws.site"


def _safe_call(label: str, fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except ApiError as exc:
        st.error(f"{label}: {exc.message}")
        return None


def _composition_frame(series: dict) -> pd.DataFrame:
    """One row per (sample, species), the species outside the shown ones as "other"."""
    rows = []
    for sample in series["samples"]:
        for name, percent in {**sample["abundance"], "other": sample["other_percent"]}.items():
            rows.append(
                {
                    "sample_id": sample["sample_id"],
                    "collection_date": sample["collection_date"],
                    "species": name,
                    "percent": percent,
                }
            )
    return pd.DataFrame(rows).assign(
        collection_date=lambda df: pd.to_datetime(df["collection_date"])
    )


def _render_composition(series: dict) -> None:
    chart = (
        alt.Chart(_composition_frame(series))
        .mark_bar()
        .encode(
            x=alt.X("collection_date:T", title="Collection date"),
            y=alt.Y(
                "sum(percent):Q",
                stack="normalize",
                axis=alt.Axis(format="%"),
                title="Share of classified reads",
            ),
            color=alt.Color("species:N", title="Species"),
            tooltip=[
                alt.Tooltip("sample_id:N", title="Sample"),
                alt.Tooltip("species:N", title="Species"),
                alt.Tooltip("percent:Q", format=".2f", title="Percent"),
            ],
        )
        .properties(title="Composition (Bracken, species)", height=380)
    )
    st.altair_chart(chart, use_container_width=True)


def _render_unclassified(series: dict) -> None:
    frame = pd.DataFrame(series["samples"]).assign(
        collection_date=lambda df: pd.to_datetime(df["collection_date"])
    )
    chart = (
        alt.Chart(frame)
        .mark_line(point=True)
        .encode(
            x=alt.X("collection_date:T", title="Collection date"),
            y=alt.Y(
                "unclassified_fraction:Q",
                axis=alt.Axis(format="%"),
                scale=alt.Scale(domain=[0, 1]),
                title="Read pairs unclassified",
            ),
            tooltip=[
                alt.Tooltip("sample_id:N", title="Sample"),
                alt.Tooltip("unclassified_fraction:Q", format=".1%", title="Unclassified"),
                alt.Tooltip("platform:N", title="Platform"),
                alt.Tooltip("batch:N", title="Batch"),
            ],
        )
        .properties(title="Unclassified fraction (Kraken2)", height=240)
    )
    st.altair_chart(chart, use_container_width=True)


#: What a cell says when the API reports a signal it could not compute. Never blank
#: and never a dash: a signal that was not evaluated and one that was evaluated and
#: stayed inside its bound both carry ``exceeds: false``, and a cell that renders them
#: alike shows a sample nobody measured as a sample that looked fine.
NOT_EVALUATED = "not evaluated"
#: Marks a value past its bound. A word, so it survives a copy-paste out of the table
#: and reads the same to a screen reader.
EXCEEDS = "EXCEEDS"


def _cell(signal: dict) -> str:
    """One signal as a reader reads it: the value against the bound, or why neither."""
    if not signal["evaluated"]:
        return NOT_EVALUATED
    past = f" {EXCEEDS}" if signal["exceeds"] else ""
    return f"{signal['value']:.4g} vs {signal['bound']:.4g}{past}"


def _score_frame(series: dict) -> pd.DataFrame:
    """One row per sample, one column per signal, in the order the API sent them.

    ``Detail`` carries whatever a signal names — for the composition signal that is a
    taxon name Bracken reported. It is table data, not markdown, like every other
    tool-reported string on this page: a species name is whatever a classifier's
    database says it is, and ``st.markdown`` on one is an injection point a previous
    ticket had to close.
    """
    rows = []
    for sample in series["samples"]:
        evidence = sample["evidence"]
        row = {
            "Sample": sample["sample_id"],
            "Collected": sample["collection_date"],
            "Screening": evidence["screening"] or NOT_EVALUATED,
        }
        row |= {signal["name"]: _cell(signal) for signal in evidence["novelty"]}
        row["Detail"] = ", ".join(
            signal["detail"] for signal in evidence["novelty"] if signal["detail"]
        )
        rows.append(row)
    return pd.DataFrame(rows)


def _render_scores(series: dict) -> None:
    """The scores table, or the reason there is none."""
    anomaly = series.get("anomaly")
    if not anomaly:
        return
    st.subheader("How unusual each sample is for this site")
    # The one sentence saying what a score claims, as the scoring module wrote it.
    # Echoed, never restated here: a second copy is a claim limit that can drift from
    # the thing computing the scores.
    st.caption(anomaly["limits"])
    for baseline in anomaly["baselines"]:
        if baseline["mature"]:
            st.text(
                f"Lab {baseline['lab_id']}: fit from {baseline['members']} approved samples. "
                f"Nominally, a sample from this site's own distribution exceeds any one "
                f"signal {baseline['false_alarm_per_signal']:.1%} of the time; "
                f"that rate is not measured."
            )
        else:
            # One branch for every reason there is no score, because ``reason`` is the
            # only thing that tells them apart and it is the API's sentence: a thin
            # baseline says how thin and what it needs, a withheld one says the caller
            # cannot read all of its members. The page holds neither the readiness
            # floor nor the visibility rule, so it cannot disagree with the fit about
            # either, and a reason it has never seen still renders.
            st.warning(
                f"Lab {baseline['lab_id']}: not scored — {baseline['reason']}. "
                "Every signal for its samples reads as not evaluated."
            )
    if not any(baseline["mature"] for baseline in anomaly["baselines"]):
        return
    st.dataframe(_score_frame(series), use_container_width=True, hide_index=True)


def render() -> None:
    st.title(PAGE_TITLE)
    if not current_user():
        st.warning("Unable to reach the JACKPOT API. Start the backend, then refresh.")
        return

    client = get_client()
    sites = [s for s in (_safe_call("Sites", client.get, "/api/v1/wastewater/sites") or []) if s]
    if sites:
        site = st.sidebar.selectbox("Collection site", options=sites, key=SS_SITE)
    else:
        site = st.sidebar.text_input("Collection site", key=SS_SITE)
    if not site:
        st.info("Pick a collection site.")
        return

    series = _safe_call(
        "Site series", client.get, "/api/v1/pipelines/site-series", params={"site": site}
    )
    if not series or not series["samples"]:
        st.info(
            f"No finished metagenomics runs of {site} are visible to your account. "
            "Run the metagenomics pipeline on the site's samples first."
        )
        return

    cols = st.columns(3)
    cols[0].metric("Samples", len(series["samples"]))
    cols[1].metric("First", series["samples"][0]["collection_date"])
    cols[2].metric("Last", series["samples"][-1]["collection_date"])
    _render_composition(series)
    _render_unclassified(series)
    _render_scores(series)
    with st.expander("Samples"):
        st.dataframe(
            # ``evidence`` is nested and has its own table above; a column of dicts
            # here would be unreadable rather than extra.
            pd.DataFrame(series["samples"]).drop(
                columns=["abundance", "evidence"], errors="ignore"
            ),
            use_container_width=True,
            hide_index=True,
        )


render()
