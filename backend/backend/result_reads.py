"""Every read of a run's results goes through this module (spec #451, story 54).

A future policy gateway wraps these functions; routes and pages do not query
the result tables or open output files themselves. Access to the run is the
caller's check.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.encoders import jsonable_encoder

from backend.database import execute_query
from backend.pipeline_schemas import RESULT_SCHEMAS

MULTIQC_REPORT = "multiqc/multiqc_report.html"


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


def run_results(run: dict, db) -> dict:
    """What was loaded for this run."""
    params = {"run_id": run["run_id"]}

    def rows(sql: str) -> list[dict]:
        return jsonable_encoder(execute_query(sql, params, conn=db))

    typed = {
        table: rows(f"SELECT * FROM {table} WHERE run_id = :run_id ORDER BY id")  # noqa: S608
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
        "samples": rows(
            "SELECT sample_id, metrics, results_json FROM pipeline_results "
            "WHERE run_id = :run_id ORDER BY sample_id"
        ),
        "typed": {table: found for table, found in typed.items() if found},
        "files": [
            {
                "path": f["file_uri"].removeprefix(prefix),
                "file_type": f["file_type"],
                "sample_id": f["sample_id"],
            }
            for f in files
        ],
        "has_multiqc": output_file(run, MULTIQC_REPORT) is not None,
    }
