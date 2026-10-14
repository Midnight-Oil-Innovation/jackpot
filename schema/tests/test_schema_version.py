"""`jackpot_schema.schema_version()` against the real parser.

The function scans for the top-level `version:` line instead of loading the
document, because it is called from `/health` and the schema is ~3000 lines.
That shortcut is only safe while it agrees with a full parse, which is what
the first test checks. The second is the guard on the guard (Critical Rule
74): the scan returns `None` on a schema with no version, and a function that
returns `None` into a JSON body is a field that reads as `null` to every
client. It has to raise.
"""

import jackpot_schema
import pytest
import yaml
from jackpot_schema import SCHEMA_YAML_PATH, schema_version


def test_schema_version_agrees_with_a_full_yaml_parse():
    parsed = yaml.safe_load(SCHEMA_YAML_PATH.read_text(encoding="utf-8"))
    assert schema_version() == str(parsed["version"])


def test_schema_version_raises_when_the_key_is_gone(tmp_path, monkeypatch):
    versionless = tmp_path / "jackpot_schema.yaml"
    versionless.write_text("id: https://w3id.org/jackpot/schema\nname: jackpot_schema\n")
    monkeypatch.setattr(jackpot_schema, "SCHEMA_YAML_PATH", versionless)
    schema_version.cache_clear()
    try:
        with pytest.raises(RuntimeError, match="no top-level"):
            schema_version()
    finally:
        schema_version.cache_clear()
