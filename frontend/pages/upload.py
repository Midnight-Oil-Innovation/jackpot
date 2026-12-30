"""
Sample ingest page — drag-and-drop FASTQ upload + metadata form.

Posts to ``POST /api/v1/ingest/upload`` which expects multipart with two
keys: ``metadata`` (JSON string) and ``fastq_r1`` (+ optional
``fastq_r2``). The backend runs the full validator + DLP scanner + file
detector chain, so this page only has to gather fields and relay the
files — business logic belongs server-side.

Live tier indicator
-------------------

Tier is computed by the backend validator (SUBMITTABLE / ANALYZABLE /
PRELIMINARY) and returned on the upload response. This page shows a
"best guess" pre-submission badge by looking at whether the most
commonly required fields are present; the authoritative tier lands on
the response screen after the validator runs.
"""

from __future__ import annotations

import json

import streamlit as st

from frontend.components.badges import (
    SHARING_LEVELS,
    render_badge,
    scrub_badge,
    sharing_badge,
    tier_badge,
)
from frontend.lib.api import ApiError, get_client

PAGE_TITLE = "Upload samples"
SS_DRAFT = "upload.draft_metadata"
SS_LAST_RESULT = "upload.last_result"

# The choices and required fields below repeat backend/backend/validator.py and
# the NOT NULL columns of ``samples``, because the UI image ships without the
# backend package. tests/test_upload_page.py fails when they drift apart.
SOURCE_FIELDS: dict[str, tuple[str, ...]] = {
    "Human": ("external_case_id", "biospecimen_type", "reason_for_collection", "host_disease"),
    "Wildlife": ("host_species", "biospecimen_type", "host_disease"),
    "CompanionAnimal": ("host_species", "biospecimen_type", "host_disease"),
    "Livestock": ("host_species", "biospecimen_type", "livestock_products", "host_disease"),
    "Vector": ("vector_species", "biospecimen_type"),
    "Wastewater": (
        "population_served",
        "sample_type",
        "sample_matrix",
        "pretreatment",
        "concentration_method",
        "flow_rate_mgd",
    ),
    "Water": ("water_temperature_c", "turbidity_ntu", "ph", "salinity_ppm"),
    "Air": ("air_source", "airflow_rate_m3_s", "pm25_ug_m3", "pm10_ug_m3"),
    "Soil": ("soil_site_type", "sample_depth_cm"),
    "Surface": ("indoor_space", "indoor_surface", "surface_material"),
    "Food": ("food_location_type", "food_product_type"),
    "ProduceAg": ("plant_species", "produce_water_source", "near_animal_agriculture"),
    "Isolate": (),
}
LIST_FIELDS = {
    "reason_for_collection",
    "host_disease",
    "livestock_products",
    "pretreatment",
    "surface_material",
    "produce_water_source",
}
FLOAT_FIELDS = {
    "flow_rate_mgd",
    "water_temperature_c",
    "turbidity_ntu",
    "ph",
    "salinity_ppm",
    "airflow_rate_m3_s",
    "pm25_ug_m3",
    "pm10_ug_m3",
}
WASTEWATER_SAMPLE_TYPES = (
    "grab",
    "composite_24hr_flow_weighted",
    "composite_24hr_time_weighted",
    "other",
)
PLATFORMS = ("Illumina", "Oxford_Nanopore", "PacBio", "Ion_Torrent", "Other")
EXPERIMENT_TYPES = (
    "WGS",
    "WES",
    "RNAseq",
    "shotgun_DNA_sequencing",
    "amplicon_sequencing",
    "targeted_sequencing",
)
SECTORS = (
    "",
    "clinical",
    "veterinary",
    "agricultural",
    "environmental",
    "wastewater",
    "wildlife",
    "vector",
    "research",
)
# Required for every source type, on top of the two file-independent selectboxes
# that always hold a value (platform and experiment type).
REQUIRED_FIELDS = (
    "sample_id",
    "organism_name",
    "date_collected",
    "date_sequenced",
    "collection_location_country",
    "sequencing_lab",
    "collection_facility",
    "library_preparation_method",
    "sequencing_protocol",
    "lab_id",
    "project_id",
)


def _label(field: str) -> str:
    return field.replace("_", " ").capitalize()


def _source_field(field: str):
    """Draw the widget for one source-type-specific field and return its value."""
    label, key = f"{_label(field)} *", f"upload.{field}"
    if field in LIST_FIELDS:
        raw = st.text_input(f"{label} (separate several with ;)", key=key)
        return [part.strip() for part in raw.split(";") if part.strip()]
    if field == "sample_type":
        return st.selectbox(label, ("", *WASTEWATER_SAMPLE_TYPES), key=key)
    if field == "population_served":
        return st.number_input(label, min_value=0, step=1, value=None, key=key)
    if field in FLOAT_FIELDS:
        return st.number_input(label, value=None, key=key)
    if field == "near_animal_agriculture":
        return {"Yes": True, "No": False}.get(st.selectbox(label, ("", "Yes", "No"), key=key))
    return st.text_input(label, key=key)


def _guess_tier(meta: dict) -> str:
    """Cheap pre-submission estimate — not authoritative."""
    need_any = ("sample_id", "organism_name", "source_type", "date_collected")
    need_submittable = (
        "sequencing_platform",
        "sequencing_lab",
        "collection_location_country",
        "fastq_r1_uri",
    )
    if not all(meta.get(k) for k in need_any):
        return "PRELIMINARY"
    if all(meta.get(k) for k in need_submittable):
        return "SUBMITTABLE"
    return "ANALYZABLE"


def _init_state() -> None:
    st.session_state.setdefault(SS_DRAFT, {})


def _render_scrub_skip_section(meta: dict) -> None:
    with st.expander("Request scrubber skip"):
        st.caption(
            "Skip the PII scrubber only for FASTA-only submissions or when "
            "your Lab Director has pre-approved an exemption. This queues "
            "the request — Lab Director review required before scrub_status "
            "flips to SKIPPED."
        )
        reason = st.text_area("Justification (≥ 20 chars)", key="upload.skip_reason", height=90)
        if st.button("Submit skip request", disabled=len(reason.strip()) < 20):
            meta["_scrub_skip_request"] = reason.strip()
            st.success("Skip request attached — submit the upload to send it.")


def _render_response(result: dict) -> None:
    st.success(f"Sample **{result.get('sample_id')}** accepted (id={result.get('id')}).")
    cols = st.columns(3)
    with cols[0]:
        render_badge(tier_badge(result.get("quality_status")))
    with cols[1]:
        render_badge(sharing_badge(result.get("sharing_level")))
    with cols[2]:
        render_badge(scrub_badge(result.get("scrub_status")))
    with st.expander("Full validator response"):
        st.json(result)


def render() -> None:
    _init_state()
    st.title(PAGE_TITLE)
    st.caption(
        "Drop FASTQ files and fill in metadata — the server validator "
        "produces the tier, runs the DLP scan, and queues scrubber work."
    )
    client = get_client()

    # Outside the form: widgets inside one do not rerun the page, and the fields
    # below depend on this choice.
    source_type = st.selectbox("Source type *", tuple(SOURCE_FIELDS), key="upload.source_type")

    with st.form("upload_form", clear_on_submit=False):
        cols = st.columns(2)
        sample_id = cols[0].text_input("Sample ID *", key="upload.sample_id")
        organism = cols[1].text_input("Organism name *", key="upload.organism_name")

        cols = st.columns(2)
        sharing = cols[0].selectbox("Sharing level", SHARING_LEVELS, key="upload.sharing")
        sector = cols[1].selectbox(
            "Sector (blank: derived from source type)", SECTORS, key="upload.sector"
        )

        cols = st.columns(3)
        date_collected = cols[0].date_input(
            "Date collected *", value=None, key="upload.date_collected"
        )
        date_sequenced = cols[1].date_input(
            "Date sequenced *", value=None, key="upload.date_sequenced"
        )
        country = cols[2].text_input(
            "Collection country *", key="upload.collection_location_country"
        )

        cols = st.columns(3)
        experiment = cols[0].selectbox(
            "Type of experiment *", EXPERIMENT_TYPES, key="upload.type_of_experiment"
        )
        platform = cols[1].selectbox(
            "Sequencing platform *", PLATFORMS, key="upload.sequencing_platform"
        )
        seq_lab = cols[2].text_input("Sequencing lab *", key="upload.sequencing_lab")

        cols = st.columns(3)
        coll_facility = cols[0].text_input(
            "Collection facility *", key="upload.collection_facility"
        )
        library_prep = cols[1].text_input(
            "Library preparation method *", key="upload.library_preparation_method"
        )
        protocol = cols[2].text_input("Sequencing protocol *", key="upload.sequencing_protocol")

        cols = st.columns(2)
        lab_id = cols[0].number_input("Lab ID *", min_value=0, step=1, key="upload.lab_id")
        project_id = cols[1].number_input(
            "Project ID *", min_value=0, step=1, key="upload.project_id"
        )

        source_values = {field: _source_field(field) for field in SOURCE_FIELDS[source_type]}

        st.markdown("### Files")
        fastq_r1 = st.file_uploader("FASTQ R1 *", type=["fastq", "fq", "gz"], key="upload.fastq_r1")
        fastq_r2 = st.file_uploader(
            "FASTQ R2 (optional)", type=["fastq", "fq", "gz"], key="upload.fastq_r2"
        )

        if fastq_r1 and fastq_r2:
            st.caption(f"Paired run detected: `{fastq_r1.name}` + `{fastq_r2.name}`.")
        elif fastq_r1:
            st.caption(f"Single-end run: `{fastq_r1.name}`.")

        meta_preview = {
            "sample_id": sample_id,
            "organism_name": organism,
            "source_type": source_type,
            "sharing_level": sharing,
            "sector": sector or None,
            "date_collected": str(date_collected) if date_collected else None,
            "date_sequenced": str(date_sequenced) if date_sequenced else None,
            "collection_location_country": country,
            "sequencing_platform": platform,
            "type_of_experiment": experiment,
            "sequencing_lab": seq_lab,
            "collection_facility": coll_facility,
            "library_preparation_method": library_prep,
            "sequencing_protocol": protocol,
            **source_values,
            "lab_id": int(lab_id) if lab_id else None,
            "project_id": int(project_id) if project_id else None,
            "fastq_r1_uri": fastq_r1.name if fastq_r1 else None,
        }

        st.markdown("**Estimated tier** (server re-computes on submit):")
        render_badge(tier_badge(_guess_tier(meta_preview)))

        submitted = st.form_submit_button("Upload sample", type="primary")

    _render_scrub_skip_section(meta_preview)

    if submitted:
        meta = {k: v for k, v in meta_preview.items() if v not in (None, "", [])}
        required = (*REQUIRED_FIELDS, *SOURCE_FIELDS[source_type])
        missing = [_label(field) for field in required if field not in meta]
        if not fastq_r1:
            missing.append("FASTQ R1")
        if missing or not fastq_r1:
            st.error(f"Required: {', '.join(missing)}.")
            return
        # The uploader objects are passed as they are; httpx reads them in chunks.
        files = {"fastq_r1": (fastq_r1.name, fastq_r1, "application/gzip")}
        if fastq_r2 is not None:
            files["fastq_r2"] = (fastq_r2.name, fastq_r2, "application/gzip")
        data = {"metadata": json.dumps(meta)}
        try:
            with st.spinner("Uploading — staging, validating, scanning…"):
                result = client.post("/api/v1/ingest/upload", files=files, data=data)
        except ApiError as exc:
            st.error(f"Upload failed: {exc.message}")
            return
        st.session_state[SS_LAST_RESULT] = result
        _render_response(result)
        return

    last = st.session_state.get(SS_LAST_RESULT)
    if last:
        with st.expander("Last upload result"):
            _render_response(last)


render()
