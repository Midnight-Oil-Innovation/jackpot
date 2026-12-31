"""Refuse a launch whose pipeline needs a reference database that is not installed.

A catalog row names what it needs in
``compatibility_rules.required_databases``. This only looks on disk; fetching is
``jackpot refdata``'s job, so nothing downloads during a run.
"""

from __future__ import annotations

import shlex
from pathlib import Path

import jackpot_refdata
from fastapi.responses import JSONResponse

from backend import screening
from backend.config import get_settings
from backend.pipeline_config.compatibility import _parse_compatibility_rules
from backend.responses import error


def reference_root() -> Path:
    """The directory ``jackpot refdata`` installs into."""
    return Path(get_settings().reference_data_dir).expanduser().resolve()


def refuse_missing_reference_data(
    catalog: dict, parameters: dict | None = None
) -> JSONResponse | None:
    """The error response for a launch of ``catalog``, or None if it may queue.

    A launch that switched screening off does not need commec's databases.
    """
    required = _parse_compatibility_rules(catalog).get("required_databases") or []
    if not screening.enabled(parameters):
        required = [n for n in required if n != "commec"]
    root = reference_root()
    missing = [n for n in required if not jackpot_refdata.is_installed(n, root)]
    if not missing:
        return None
    command = shlex.join(["jackpot", "refdata", "--dir", str(root), "fetch", *missing])
    return error(
        "REFERENCE_DATA_MISSING",
        f"Reference database not installed: {', '.join(missing)}. Fetch with: {command}",
        detail={"missing": missing, "command": command},
        status_code=400,
    )
