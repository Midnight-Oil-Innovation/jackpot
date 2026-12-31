"""
One wastewater collection site over time (spec #451, ticket #467).

Reads ``GET /api/v1/pipelines/site-series`` and draws, across the site's samples,
the species composition Bracken reported and the share of read pairs Kraken2 left
unclassified. A jump in the second without a change in the first is a library or
instrument change more often than biology, so the batch and platform are listed
under the charts.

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
    with st.expander("Samples"):
        st.dataframe(
            pd.DataFrame(series["samples"]).drop(columns=["abundance"]),
            use_container_width=True,
            hide_index=True,
        )


render()
