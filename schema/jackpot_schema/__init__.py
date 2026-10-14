"""jackpot_schema — paths to the canonical LinkML schema artefacts.

The LinkML metadata schema and its generated JSON form ship as data
inside this package. Importers should reference the paths exposed here
rather than hard-coding `schema/schema/*.yaml` (the doubled-path
convention is preserved on disk for historical reasons but the import
contract is single-name).

Usage:
    from jackpot_schema import SCHEMA_YAML_PATH, SCHEMA_JSON_PATH
    yaml.safe_load(SCHEMA_YAML_PATH.read_text())
"""

from functools import cache
from importlib.resources import files
from pathlib import Path

_SCHEMA_DIR: Path = Path(str(files("jackpot_schema").joinpath(""))).parent / "schema"

SCHEMA_YAML_PATH: Path = _SCHEMA_DIR / "jackpot_schema.yaml"
SCHEMA_JSON_PATH: Path = _SCHEMA_DIR / "jackpot_schema.json"
MAPPING_CONFIGS_DIR: Path = _SCHEMA_DIR / "mapping_configs"


@cache
def schema_version() -> str:
    """The LinkML schema's own `version:`, e.g. "4.4".

    This is the version of the data model, which moves when a class, slot or
    enum changes. It is not the application version in
    `backend/backend/version.py`, which moves when the service changes. They
    were one number until the v5.1.0 split; `/health` now reports both.

    Read by scanning for the top-level key rather than by parsing the whole
    document: the schema is ~3000 lines, this is called from a liveness probe,
    and `version:` is a LinkML metamodel slot that can only appear at column
    zero. Cached because the file cannot change inside a running process.
    """
    for line in SCHEMA_YAML_PATH.read_text(encoding="utf-8").splitlines():
        if line.startswith("version:"):
            return line.split(":", 1)[1].strip().strip("\"'")
    raise RuntimeError(f"no top-level `version:` key in {SCHEMA_YAML_PATH}")


__all__ = ["SCHEMA_YAML_PATH", "SCHEMA_JSON_PATH", "MAPPING_CONFIGS_DIR", "schema_version"]
