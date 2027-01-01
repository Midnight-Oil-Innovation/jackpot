"""
Pipeline launcher + 4-tab monitor + resume + MultiQC iframe.

Launch
------

Project, pipeline (by name, from ``GET /api/v1/pipelines/catalog``) and
samples are picked from lists the API scopes to the caller.

Monitor view
------------

The newest runs are listed, and one can be opened in four tabs:

- Overview — status, loaded results, MultiQC report, output downloads
- Tasks — first page of pipeline_tasks
- Events — first page of pipeline_events
- Files — raw list of result URIs (stored on the run row)

The run list reruns itself every ``REFRESH_SECONDS``, and a failed run shows
its log tail.

Resume button is shown only for a failed run the local runner does not own,
and posts to
``POST /api/v1/pipelines/{run_id}/resume``.
"""

from __future__ import annotations

import json
from html import escape
from urllib.parse import quote

import streamlit as st

from frontend.components.badges import render_badge, run_status_badge
from frontend.lib.api import ApiError, get_client

PAGE_TITLE = "Pipelines"
REFRESH_SECONDS = 5


def _fetch_run(client, run_id: str) -> dict | None:
    try:
        return client.get(f"/api/v1/pipelines/{run_id}")
    except ApiError as exc:
        st.error(f"Run {run_id}: {exc.message}")
        return None


def _fetch_list(client, what: str, path: str, **params) -> list[dict]:
    try:
        return client.get(path, params=params) or []
    except ApiError as exc:
        st.error(f"{what}: {exc.message}")
        return []


def _render_launch(client) -> None:
    st.subheader("Launch a run")
    projects = _fetch_list(client, "Projects", "/api/v1/projects/", per_page=200)
    if not projects:
        st.info("No project to launch in.")
        return
    names = {p["id"]: p["display_name"] for p in projects}
    # Not an st.form: choosing a project has to reload the two lists below it.
    project_id = st.selectbox(
        "Project", list(names), format_func=lambda i: names[i], key="pl.project"
    )

    pipelines = {
        p["id"]: f"{p['pipeline_name']} {p['pipeline_version']}"
        for p in _fetch_list(
            client,
            "Pipelines",
            "/api/v1/pipelines/catalog",
            project_id=project_id,
            per_page=200,
        )
    }
    pipeline_id = st.selectbox(
        "Pipeline", list(pipelines), format_func=lambda i: pipelines[i], key="pl.pipeline"
    )
    samples = _fetch_list(
        client, "Samples", "/api/v1/samples/", project_id=project_id, per_page=500
    )
    sample_ids = st.multiselect("Samples", [s["sample_id"] for s in samples], key="pl.samples")
    if len(samples) == 500:
        st.caption("Only the 500 newest samples of this project are listed.")

    params_raw = st.text_area("Parameters (JSON, optional)", key="pl.params", height=90, value="{}")
    override = st.checkbox("Override soft warnings", key="pl.override")
    if not st.button("Launch", type="primary", key="pl.launch"):
        return
    if pipeline_id is None or not sample_ids:
        st.error("Pick a pipeline and at least one sample.")
        return

    try:
        parameters = json.loads(params_raw or "{}")
    except json.JSONDecodeError as exc:
        st.error(f"parameters must be JSON: {exc}")
        return

    body = {
        "pipeline_id": pipeline_id,
        "sample_ids": sample_ids,
        "project_id": project_id,
        "parameters": parameters,
        "override_soft_warnings": bool(override),
    }
    try:
        with st.spinner("Launching…"):
            result = client.post("/api/v1/pipelines/launch", json_body=body)
    except ApiError as exc:
        if exc.code == "SOFT_WARNINGS":
            st.warning("Soft warnings — tick **Override soft warnings** and resubmit to proceed.")
            st.caption(exc.message)
        else:
            st.error(f"Launch failed: {exc.message}")
        return
    st.success(f"Run launched: `{result.get('run_id')}`")


def _resumable(run: dict) -> bool:
    # The API refuses to resume a run the local runner owns.
    return run.get("status") == "FAILED" and run.get("launcher_type") != "local"


def _render_overview(run: dict) -> None:
    cols = st.columns([1, 3])
    with cols[0]:
        render_badge(run_status_badge(run.get("status")))
    cols[1].markdown(
        f"**{run.get('pipeline_name')}** v{run.get('pipeline_version')} · "
        f"launched {run.get('launched_at')} · completed {run.get('completed_at') or '—'}"
    )
    st.markdown(
        f"- **Samples**: {len(run.get('sample_ids') or [])}\n"
        f"- **Batch job**: `{run.get('gcp_batch_job_id') or '—'}`\n"
        f"- **Work dir**: `{run.get('work_dir') or '—'}`\n"
        f"- **Result URI**: `{run.get('result_uri') or '—'}`"
    )
    if _resumable(run):
        st.warning("Run failed — use the **Resume** button to retry from last checkpoint.")


TOP_TAXA = 10


def _render_composition(typed: dict) -> None:
    """Each sample's most abundant taxa and its unclassified fraction."""
    profile = typed.get("taxonomic_profile")
    if not profile:
        return
    unclassified = {
        i["sample_id"]: i["unclassified_fraction"] for i in typed.get("detection_inputs", [])
    }
    st.subheader("Composition")
    for sample_id in sorted({r["sample_id"] for r in profile}):
        top = sorted(
            (r for r in profile if r["sample_id"] == sample_id),
            key=lambda r: r["abundance_percent"] or 0,
            reverse=True,
        )[:TOP_TAXA]
        rows = [
            {
                "Taxon": t["taxon_name"],
                "Reads": t["read_count"],
                "Abundance (%)": t["abundance_percent"],
            }
            for t in top
        ]
        if unclassified.get(sample_id) is not None:
            st.metric(f"Unclassified reads, {sample_id}", f"{unclassified[sample_id]:.1%}")
        st.bar_chart(rows, x="Taxon", y="Abundance (%)")
        st.dataframe(rows, hide_index=True)
    st.caption(
        "Bracken species estimates. Abundance is a share of the reads Bracken placed, "
        "so the unclassified reads are not in it."
    )


_SCREENING_STAGES = {
    "biorisk": "Biorisk search",
    "protein_taxonomy": "Protein taxonomy search",
    "nucleotide_taxonomy": "Nucleotide taxonomy search",
    "low_concern": "Low-concern search (clears earlier flags)",
}


def _render_screening(results: dict, run: dict) -> None:
    """What commec made of the contigs, and which of its stages ran.

    Only a screen that ran every stage over every contig is shown as clear. Anything
    less says so, and says it is not cleared: a missing result must not read as a pass.
    """
    if run.get("pipeline_name") != "jackpot-isolate":
        return
    rows = (results.get("typed") or {}).get("screening_results") or []
    if not rows:
        if run.get("status") == "COMPLETED":
            st.info("This run has not been screened: no screening result was recorded for it.")
        elif run.get("status") in ("QUEUED", "RUNNING"):
            st.caption(
                "Screening results appear when the run completes. "
                "A flag is not final until then: the last stage can clear earlier ones."
            )
        return
    st.subheader("Screening for sequences of concern")
    for row in rows:
        sample, total = row["sample_id"], row["windows_screened"]
        if row["outcome"] == "FLAGGED":
            st.warning(f"{sample}: {row['windows_flagged']} of {total} windows were flagged.")
            if not row["complete"]:
                # st.text: the reason quotes commec's own stage statuses, never markdown.
                st.text(f"The screen is also incomplete: {row['reason']}")
        elif row["outcome"] == "NO_FLAGS":
            st.success(f"{sample}: No flags. Every stage ran over every contig.")
        else:
            st.error(f"{sample}: Not cleared.")
            st.text(row["reason"])
        st.dataframe(
            [
                {
                    "Stage": label,
                    "Windows by result": ", ".join(
                        f"{status} {count}" for status, count in row["stages"].get(key, {}).items()
                    )
                    or "did not run",
                }
                for key, label in _SCREENING_STAGES.items()
            ],
            hide_index=True,
        )
        if row["flags"]:
            st.dataframe(
                [
                    {
                        "Contig": f["contig"],
                        "From (bp)": f["start"],
                        "To (bp)": f["end"],
                        "Result": f["status"],
                        "Detail": f["rationale"],
                    }
                    for f in row["flags"]
                ],
                hide_index=True,
            )
        versions = ", ".join(f"{k} {v}" for k, v in (row.get("database_revisions") or {}).items())
        st.text(f"{row['tool_name']} {row.get('tool_version') or ''}; databases: {versions}")
    st.caption(
        "Screening informs and never blocks a run or hides data. A flag is a reason to look, "
        "not a finding, and a screen that is not complete clears nothing."
    )


def _render_results(client, run: dict) -> None:
    """Loaded results, MultiQC report and output downloads, all via the API.

    The monitor reruns every few seconds, so files fetched once are kept in the
    session; whether they are still shown follows what ``/results`` answers now.
    """
    base = f"/api/v1/pipelines/{run.get('run_id')}"
    reason = run.get("log_tail") or ""
    if run.get("status") == "FAILED" and reason.startswith("Loading results failed"):
        st.text(reason)  # may quote the pipeline: never markdown
        if st.button("Retry loading results", key="pl.reload"):
            try:
                client.post(f"{base}/load")
                st.rerun()  # the status shown above is from before the retry
            except ApiError as exc:
                st.error(f"Retry failed: {exc.message}")

    try:
        results = client.get(f"{base}/results") or {}
        if results.get("samples"):
            st.dataframe(
                [
                    {
                        "sample_id": s["sample_id"],
                        **(s["metrics"].get("multiqc") or {}),
                        **(s["metrics"].get("scrub") or {}),  # host read pairs removed
                    }
                    for s in results["samples"]
                ],
                hide_index=True,
            )
        typed = results.get("typed") or {}
        classified = [
            s for s in results.get("samples") or [] if "contamination_percent" in s["metrics"]
        ]
        if classified:
            species = {
                t["sample_id"]: t["taxon_name"]
                for t in typed.get("taxonomic_profile", [])
                if t["rank"] == "S"
            }
            st.subheader("Species and contamination")
            st.dataframe(
                [
                    {
                        "sample_id": s["sample_id"],
                        "Species": species.get(s["sample_id"]),
                        "Contamination (%)": s["metrics"]["contamination_percent"],
                        "Unclassified (%)": s["metrics"]["unclassified_percent"],
                    }
                    for s in classified
                ],
                hide_index=True,
            )
            st.caption(
                "Contamination: classified reads outside the top genus, estimated by Bracken. "
                "Unclassified: all reads Kraken2 could not place."
            )
        assembly = typed.get("assembly_qc")
        if assembly:
            st.subheader("Assembly")
            st.dataframe(
                [
                    {
                        "sample_id": a["sample_id"],
                        "Genome size (bp)": a["total_length"],
                        "Contigs": a["num_contigs"],
                        "N50 (bp)": a["n50"],
                        "GC (%)": a["gc_percent"],
                    }
                    for a in assembly
                ],
                hide_index=True,
            )
            st.caption("QUAST figures, over contigs of 500 bp or more.")
        typing = typed.get("typing_results")
        if typing:
            st.subheader("Sequence type")
            st.dataframe(
                [
                    {
                        "sample_id": t["sample_id"],
                        "Scheme": t["scheme"],
                        "Sequence type": t["sequence_type"],
                    }
                    for t in typing
                ],
                hide_index=True,
            )
            # st.text: the versions are the tool's own output, never markdown.
            st.text(
                f"mlst {typing[0]['tool_version']}, scheme database {typing[0]['scheme_version']}."
            )
        genes = typed.get("amr_results")
        if genes:
            st.subheader("Resistance, virulence and stress genes")
            st.dataframe(
                [
                    {
                        "sample_id": g["sample_id"],
                        "Type": g["element_type"],
                        "Gene": g["gene_symbol"],
                        "Name": g["gene_name"],
                        "Class": g["drug_class"],
                        "Subclass": g["drug"],
                        "Identity (%)": g["identity_percent"],
                        "Coverage (%)": g["coverage_percent"],
                        "Method": g["method"],
                    }
                    for g in sorted(
                        genes,
                        key=lambda g: (g["sample_id"], g["element_type"] or "", g["gene_symbol"]),
                    )
                ],
                hide_index=True,
            )
            database = (genes[0]["reference_database"] or "").removeprefix("AMRFinderPlus ")
            st.text(f"AMRFinderPlus {genes[0]['tool_version']}, database {database}.")
        if not classified:  # an isolate run has its species table above
            _render_composition(typed)
        _render_screening(results, run)
        if results.get("has_multiqc"):
            st.subheader("MultiQC report")
            key = (base, run.get("completed_at"))
            cached = st.session_state.get("pl.report")
            if not cached or cached[0] != key:
                cached = st.session_state["pl.report"] = (
                    key,
                    client.get(f"{base}/multiqc"),
                    client.get(f"{base}/multiqc", params={"download": True}),
                )
            report = cached[1].decode(errors="replace")
            # Streamlit's own frame shares the app's origin, so the report goes in
            # a second one that does not.
            frame = (
                '<iframe sandbox="allow-scripts allow-downloads" '
                f'srcdoc="{escape(report)}" style="width:100%;height:700px;border:0"></iframe>'
            )
            # Streamlit's import exposes components.v1; its stubs do not say so.
            st.components.v1.html(frame, height=720)  # pyright: ignore[reportAttributeAccessIssue]
            st.download_button(
                "Download MultiQC report", cached[2], file_name="multiqc_report.html"
            )
        if results.get("files"):
            path = st.selectbox(
                "Output file", [f["path"] for f in results["files"]], key="pl.output"
            )
            # Outputs can be large, so one is fetched only when asked for.
            if st.button("Prepare download", key="pl.fetch") and path:
                st.session_state["pl.prepared"] = (
                    (base, path),
                    client.get(f"{base}/outputs/{quote(path)}"),
                )
            prepared = st.session_state.get("pl.prepared")
            if path and prepared and prepared[0] == (base, path):
                st.download_button("Download file", prepared[1], file_name=path.rsplit("/", 1)[-1])
    except ApiError as exc:
        st.error(f"Results: {exc.message}")


def _render_tasks(rows: list[dict]) -> None:
    if not rows:
        st.caption("No tasks yet.")
        return
    for t in rows:
        cols = st.columns([3, 1, 2, 2])
        # Reported by the pipeline: plain text, never markdown.
        cols[0].text(str(t.get("task_id") or t.get("native_id") or t.get("id")))
        with cols[1]:
            render_badge(run_status_badge(t.get("status")))
        cols[2].text(t.get("task_name") or "")
        cols[3].caption(f"cpus={t.get('cpus')} mem={t.get('memory_mb')} MB")


def _render_events(rows: list[dict]) -> None:
    if not rows:
        st.caption("No events yet.")
        return
    for e in rows:
        st.text(
            f"{e.get('received_at') or ''} · {e.get('event_type') or ''} · run={e.get('run_id')}"
        )


def _render_files(run: dict) -> None:
    uris = {
        "Result root": run.get("result_uri"),
        "MultiQC report": run.get("multiqc_report_uri"),
        "Nextstrain JSON": run.get("nextstrain_json_uri"),
        "Work dir (ephemeral)": run.get("work_dir"),
    }
    for label, uri in uris.items():
        if uri:
            st.markdown(f"- **{label}** — `{uri}`")


def _render_resume(client, run: dict) -> None:
    if not _resumable(run):
        return
    with st.expander("Resume failed run"):
        if st.button("Resume from last checkpoint", type="primary", key="pl.resume"):
            try:
                client.post(f"/api/v1/pipelines/{run.get('run_id')}/resume")
                st.success("Resume requested.")
            except ApiError as exc:
                st.error(f"Resume failed: {exc.message}")


def _render_run_row(run: dict) -> None:
    cols = st.columns([1, 5])
    with cols[0]:
        render_badge(run_status_badge(run.get("status")))
    cols[1].markdown(
        f"**{run.get('pipeline_name')}** · `{run.get('run_id')}` · "
        f"launched {run.get('launched_at')}"
    )
    if run.get("status") == "FAILED" and run.get("log_tail"):
        with st.expander(f"Log tail · {run.get('run_id')}"):
            st.code(run["log_tail"], language=None)


# ponytail: polls while the page is open, whether or not anything is running.
@st.fragment(run_every=REFRESH_SECONDS)
def _render_monitor(client) -> None:
    st.subheader("Runs")
    runs = {
        r["run_id"]: r
        for r in _fetch_list(client, "Runs", "/api/v1/pipelines/", per_page=20)
        if r.get("run_id")
    }
    if not runs:
        st.caption("No runs yet.")
        return
    for run in runs.values():
        _render_run_row(run)

    run_id = st.selectbox(
        "Run details",
        list(runs),
        index=None,
        format_func=lambda rid: f"{runs[rid]['pipeline_name']} · {rid}",
        key="pl.monitor_rid",
    )
    if run_id is None:
        return
    run = _fetch_run(client, run_id)
    if not run:
        return

    tabs = st.tabs(["Overview", "Tasks", "Events", "Files"])
    with tabs[0]:
        _render_overview(run)
        _render_results(client, run)
        _render_resume(client, run)
    with tabs[1]:
        _render_tasks(_fetch_list(client, "Tasks", f"/api/v1/pipelines/{run_id}/tasks"))
    with tabs[2]:
        _render_events(_fetch_list(client, "Events", f"/api/v1/pipelines/{run_id}/events"))
    with tabs[3]:
        _render_files(run)


# ── BYOP Catalog tab (B-BYOP-8) ──────────────────────────────────────


def _fmt_date(iso: str | None) -> str:
    """ISO timestamp -> YYYY-MM-DD, or an em dash when absent."""
    return iso[:10] if iso else "\u2014"


def _render_byop_catalog(client) -> None:
    st.subheader("BYOP Catalog")
    try:
        pipelines = client.get("/api/v1/byop/pipelines") or []
    except ApiError as exc:
        st.error(f"Failed to load BYOP pipelines: {exc.message}")
        st.stop()

    if not pipelines:
        st.info("No BYOP pipelines registered yet.")
        return

    st.dataframe(
        [
            {
                "Name": p.get("display_name") or p.get("name"),
                "Status": p.get("pipeline_status"),
                "Last Revalidated": _fmt_date(p.get("last_validated_at")),
            }
            for p in pipelines
        ],
        use_container_width=True,
        hide_index=True,
    )

    for p in pipelines:
        with st.expander(p.get("display_name") or p.get("name")):
            st.markdown(
                f"- **Status**: {p.get('pipeline_status')}\n"
                f"- **Last revalidated**: {_fmt_date(p.get('last_validated_at'))}\n"
                f"- **Version**: {p.get('version')}\n"
                f"- **Engine**: {p.get('engine_type')} {p.get('engine_version')}\n"
                f"- **Source**: {p.get('source_url') or p.get('source_uploaded_uri') or '—'}"
                f" ({p.get('source_type')})\n"
                f"- **License**: {p.get('license_spdx')}\n"
                f"- **Registered**: {_fmt_date(p.get('registered_at'))}"
            )
            if p.get("description"):
                st.caption(p["description"])
            # Per-row: the server admits an instance grant, a lab grant at
            # owner_lab_id, or the registrant. This used to be
            # is_platform_admin(), which hid the buttons from a lab member the
            # server would have accepted.
            if p.get("can_manage"):
                col_deact, col_arch = st.columns(2)
                with col_deact:
                    if st.button("Deactivate", key=f"byop.deact.{p['id']}"):
                        try:
                            client.post(f"/api/v1/byop/pipelines/{p['id']}/deactivate")
                            st.success("Pipeline deactivated.")
                            st.rerun()
                        except ApiError as exc:
                            st.error(f"Deactivate failed: {exc.message}")
                with col_arch:
                    if st.button("Archive", key=f"byop.arch.{p['id']}"):
                        try:
                            client.post(f"/api/v1/byop/pipelines/{p['id']}/archive")
                            st.success("Pipeline archived.")
                            st.rerun()
                        except ApiError as exc:
                            st.error(f"Archive failed: {exc.message}")


def render() -> None:
    st.title(PAGE_TITLE)
    client = get_client()

    launch_tab, monitor_tab, tab_byop_catalog = st.tabs(["Launch", "Monitor", "BYOP Catalog"])
    with launch_tab:
        _render_launch(client)
    with monitor_tab:
        _render_monitor(client)
    with tab_byop_catalog:
        _render_byop_catalog(client)


render()
