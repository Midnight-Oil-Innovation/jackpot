"""Tests for `jackpot.init.writers` — the file-emitter library."""

from __future__ import annotations

from pathlib import Path

import pytest
import toml
import yaml
from jackpot_scenarios import get_scenario
from jackpot_scenarios.scenarios import CURRENT_SCHEMA_VERSION, ScenarioDefaults

from jackpot.init.writers import (
    DEFAULT_LOCAL_STORAGE_ROOT,
    is_secret_path,
    render_env_local,
    render_jackpot_toml,
    render_readme_md,
    render_seed_sql,
    render_values_local_yaml,
    write_instance,
    write_with_idempotency_check,
)

# ── is_secret_path ──────────────────────────────────────────────────────


class TestIsSecretPath:
    def test_anything_under_secrets_dir(self):
        assert is_secret_path(Path("instances/foo/secrets/anything.txt"))

    def test_known_filename_at_any_depth(self):
        assert is_secret_path(Path("anywhere/jwt_signing_key.txt"))
        assert is_secret_path(Path("federation_private_key.pem"))
        assert is_secret_path(Path("oauth_client_secret.txt"))

    def test_non_secret_files(self):
        assert not is_secret_path(Path("instances/foo/jackpot.toml"))
        assert not is_secret_path(Path("instances/foo/.env.local"))
        assert not is_secret_path(Path("instances/foo/values.local.yaml"))


# ── write_with_idempotency_check ────────────────────────────────────────


class TestIdempotencyCheck:
    def test_writes_new_file(self, tmp_path: Path):
        target = tmp_path / "new.txt"
        assert write_with_idempotency_check(target, "hello") is True
        assert target.read_text() == "hello"

    def test_overwrites_existing_non_secret_by_default(self, tmp_path: Path):
        target = tmp_path / "x.txt"
        target.write_text("old")
        assert write_with_idempotency_check(target, "new") is True
        assert target.read_text() == "new"

    def test_preserves_existing_non_secret_with_flag(self, tmp_path: Path):
        target = tmp_path / "x.txt"
        target.write_text("old")
        assert write_with_idempotency_check(target, "new", overwrite_non_secrets=False) is False
        assert target.read_text() == "old"

    def test_preserves_existing_secret_by_default(self, tmp_path: Path):
        target = tmp_path / "secrets" / "jwt_signing_key.txt"
        target.parent.mkdir(parents=True)
        target.write_text("ORIGINAL_SECRET")
        assert write_with_idempotency_check(target, "NEW_SECRET") is False
        assert target.read_text() == "ORIGINAL_SECRET"

    def test_overwrites_secret_with_regenerate_flag(self, tmp_path: Path):
        target = tmp_path / "secrets" / "jwt_signing_key.txt"
        target.parent.mkdir(parents=True)
        target.write_text("ORIGINAL")
        assert write_with_idempotency_check(target, "NEW", regenerate_secrets=True) is True
        assert target.read_text() == "NEW"

    def test_secret_files_get_0600_perms(self, tmp_path: Path):
        target = tmp_path / "secrets" / "jwt_signing_key.txt"
        write_with_idempotency_check(target, "x")
        mode = target.stat().st_mode & 0o777
        assert mode == 0o600


# ── render_jackpot_toml ─────────────────────────────────────────────────


class TestJackpotToml:
    def test_round_trip_via_toml_loader(self):
        scenario = get_scenario("A")
        rendered = render_jackpot_toml(
            scenario=scenario,
            operator_overrides={
                "host_organization_name": "Example Tribal HD",
                "host_organization_email": "admin@tribal.example.org",
                "deployment_url": "https://api.example.org",
                "cors_origins": ["https://api.example.org"],
            },
            instance_name="tribal-hd",
        )
        parsed = toml.loads(rendered)
        assert parsed["meta"]["schema_version"] == CURRENT_SCHEMA_VERSION
        assert parsed["meta"]["instance_name"] == "tribal-hd"
        assert parsed["scenario"]["code"] == "A"
        assert parsed["operator"]["host_organization_name"] == "Example Tribal HD"
        assert parsed["defaults"]["storage_backend"] == "minio"

    def test_secrets_excluded_from_operator_block(self):
        scenario = get_scenario("B")
        rendered = render_jackpot_toml(
            scenario=scenario,
            operator_overrides={
                "host_organization_name": "Example Org",
                "ncbi_api_key": "shouldnotappear",  # secret — filtered
                "secret_key": "alsoshouldnotappear",
            },
            instance_name="staging",
        )
        parsed = toml.loads(rendered)
        assert "ncbi_api_key" not in parsed["operator"]
        assert "secret_key" not in parsed["operator"]
        assert "shouldnotappear" not in rendered

    def test_empty_overrides_omitted(self):
        scenario = get_scenario("A")
        rendered = render_jackpot_toml(
            scenario=scenario,
            operator_overrides={
                "host_organization_name": "",
                "deployment_url": None,
                "cors_origins": [],
            },
            instance_name="local",
        )
        parsed = toml.loads(rendered)
        assert parsed["operator"] == {}


# ── render_env_local ────────────────────────────────────────────────────


class TestEnvLocal:
    @pytest.mark.parametrize(("code", "profile"), [("A", "laptop"), ("D", "ci")])
    def test_compose_profiles_set(self, code: str, profile: str):
        text = render_env_local(
            scenario=get_scenario(code),
            operator_overrides={},
            instance_dir=Path(f"instances/{code.lower()}-local"),
        )
        assert f"COMPOSE_PROFILES={profile}" in text

    @pytest.mark.parametrize("code", ["B", "C"])
    def test_non_compose_scenarios_emit_no_profile_at_all(self, code: str):
        """B installs systemd units and C deploys through Helm/Terraform;
        neither reads COMPOSE_PROFILES, so `compose_profile` is None
        (ADR-0017 "Why two profiles").

        The assertion is on the variable name, not on a value: the
        f-string rendering this line was unconditional, so a None profile
        wrote the literal `COMPOSE_PROFILES=None`. Docker reads that as a
        profile named "None" and starts nothing the install expects, which
        is the failure a `not in` on the value alone would have missed.
        """
        text = render_env_local(
            scenario=get_scenario(code),
            operator_overrides={},
            instance_dir=Path(f"instances/{code.lower()}-local"),
        )
        assert "COMPOSE_PROFILES" not in text

    def test_dlp_off_for_ci(self):
        scenario = get_scenario("D")
        text = render_env_local(
            scenario=scenario,
            operator_overrides={},
            instance_dir=Path("instances/ci-local"),
        )
        assert "DLP_ENABLED=false" in text
        assert "SCHEDULER_ENABLED=false" in text

    def test_local_backend_names_itself_and_its_root(self):
        """`storage_backend = "local"` has to reach `.env.local`.

        Before B-STORAGE-CI-LOCAL only the Helm values payload carried
        STORAGE_BACKEND, so a Compose install left it unset and
        config.py fell back to inferring the backend from an empty
        STORAGE_ENDPOINT — which resolves to GCS. The assertion on
        LOCAL_STORAGE_ROOT is the second half: `storage/factory.py`
        raises StorageError when the backend is local and the root is
        blank, so emitting the name without the root just moves the
        failure.
        """
        text = render_env_local(
            scenario=get_scenario("D"),
            operator_overrides={},
            instance_dir=Path("instances/ci-local"),
        )
        assert "STORAGE_BACKEND=local" in text
        assert f"LOCAL_STORAGE_ROOT={DEFAULT_LOCAL_STORAGE_ROOT}" in text
        # The presign secret is named but deliberately not assigned — see
        # _local_storage_env_lines. Assert on the commented form so the
        # test fails if someone turns it into an empty assignment, which
        # would shadow the operator's secret loader under env_file.
        assert "# JACKPOT_CRED_LOCAL_STORAGE_PRESIGN_SECRET: required when" in text
        assert "\nJACKPOT_CRED_LOCAL_STORAGE_PRESIGN_SECRET=" not in text

    def test_minio_backend_emits_no_local_storage_keys(self):
        """Scenario A is MinIO-backed: it names minio and nothing else.

        The local-only keys are inert for an S3 backend, but a
        LOCAL_STORAGE_ROOT in a MinIO `.env.local` reads as a second,
        contradictory answer to where the bytes go.
        """
        text = render_env_local(
            scenario=get_scenario("A"),
            operator_overrides={},
            instance_dir=Path("instances/a-local"),
        )
        assert "STORAGE_BACKEND=minio" in text
        assert "STORAGE_ENDPOINT=http://minio:9000" in text
        assert "LOCAL_STORAGE_ROOT" not in text
        assert "LOCAL_STORAGE_PRESIGN_SECRET" not in text

    def test_unknown_backend_is_rejected_by_the_scenario_model(self):
        """The writer does not validate the backend name either — it
        interpolates `defaults.storage_backend` verbatim. It can afford to
        because ScenarioDefaults types the field as a Literal, so an
        unknown value cannot reach the writer at all. Asserted here rather
        than assumed: a widening of that field to `str` would silently
        produce an `.env.local` naming a backend the factory cannot build.
        """
        with pytest.raises(ValueError, match="storage_backend"):
            # Pyright rejects this literal, which is the static half of the
            # same guarantee; the ignore is what lets the runtime half be
            # asserted at all.
            ScenarioDefaults(storage_backend="ftp")  # type: ignore[arg-type]

    def test_operator_overrides_applied(self):
        scenario = get_scenario("B")
        text = render_env_local(
            scenario=scenario,
            operator_overrides={
                "host_organization_name": "Example Org",
                "deployment_url": "https://api.example.org",
                "cors_origins": ["https://app.example.org"],
            },
            instance_dir=Path("instances/staging"),
        )
        assert "HOST_ORGANIZATION_NAME=Example Org" in text
        assert "JACKPOT_API_URL=https://api.example.org" in text
        assert "CORS_ORIGINS=https://app.example.org" in text

    def test_secret_placeholders_documented(self):
        scenario = get_scenario("B")
        text = render_env_local(
            scenario=scenario,
            operator_overrides={},
            instance_dir=Path("instances/staging"),
        )
        # Secrets are referenced as placeholders (not as values) so
        # operators see what they need to provide separately.
        assert "SECRET_KEY" in text
        assert "secrets/jwt_signing_key.txt" in text


# ── render_values_local_yaml ────────────────────────────────────────────


class TestValuesLocalYaml:
    def test_parses_as_yaml(self):
        scenario = get_scenario("C")
        text = render_values_local_yaml(
            scenario=scenario,
            operator_overrides={
                "deployment_url": "https://api.example.org",
                "cors_origins": ["https://app.example.org"],
            },
        )
        # Strip header comment block so yaml.safe_load gets clean yaml.
        body = "\n".join(line for line in text.splitlines() if not line.startswith("#"))
        parsed = yaml.safe_load(body)
        assert parsed["replicaCount"] == 2
        assert parsed["env"]["JACKPOT_API_URL"] == "https://api.example.org"
        assert parsed["env"]["DLP_ENABLED"] == "true"
        assert parsed["buckets"]["STORAGE_BUCKET_SEQUENCES"] == "jackpot-sequences"

    def test_replica_count_matches_scenario(self):
        # C is the only scenario above one replica. Scaling a self-hosted
        # install is this setting, not a different scenario — which is why
        # registry B and C collapsed into one entry (ADR-0017 "Letters").
        for code, expected_replicas in (
            ("A", 1),
            ("B", 1),
            ("C", 2),
            ("D", 1),
        ):
            scenario = get_scenario(code)
            text = render_values_local_yaml(scenario=scenario, operator_overrides={})
            body = "\n".join(line for line in text.splitlines() if not line.startswith("#"))
            parsed = yaml.safe_load(body)
            assert parsed["replicaCount"] == expected_replicas, code


# ── render_seed_sql ─────────────────────────────────────────────────────


class TestSeedSql:
    def test_idempotent_org_rename(self):
        scenario = get_scenario("B")
        sql = render_seed_sql(
            scenario=scenario,
            operator_overrides={
                "host_organization_name": "Example Hospital",
            },
            instance_dir=Path("instances/staging"),
        )
        # WHERE matches OLD or NEW — re-running on already-renamed DB
        # is a no-op.
        assert "WHERE display_name = 'Example Org' OR display_name = 'Example Hospital'" in sql

    def test_user_email_rename(self):
        scenario = get_scenario("B")
        sql = render_seed_sql(
            scenario=scenario,
            operator_overrides={
                "host_organization_email": "admin@hospital.example.org",
            },
            instance_dir=Path("instances/staging"),
        )
        assert "WHERE email = 'admin@example.org' OR email = 'admin@hospital.example.org'" in sql

    def test_sql_quote_escaped(self):
        # Operator name with a literal apostrophe — must be doubled.
        scenario = get_scenario("B")
        sql = render_seed_sql(
            scenario=scenario,
            operator_overrides={
                "host_organization_name": "St. Mary's Hospital",
            },
            instance_dir=Path("instances/staging"),
        )
        assert "'St. Mary''s Hospital'" in sql

    def test_no_overrides_emits_explanatory_no_op(self):
        scenario = get_scenario("A")
        sql = render_seed_sql(
            scenario=scenario,
            operator_overrides={},
            instance_dir=Path("instances/local"),
        )
        assert "No operator-specific identity values provided" in sql
        # Header comment mentions "UPDATE" but no actual UPDATE statement
        # should be emitted when overrides are empty.
        assert "UPDATE organizations" not in sql
        assert "UPDATE users" not in sql


# ── render_readme_md ────────────────────────────────────────────────────


class TestReadmeMd:
    def test_includes_scenario_metadata(self):
        scenario = get_scenario("A")
        readme = render_readme_md(scenario=scenario, instance_name="tribal-hd")
        assert "Self-hosted commodity" in readme
        assert "tribal-hd" in readme
        assert "jackpot init bootstrap --instance tribal-hd" in readme


# ── write_instance (orchestration) ──────────────────────────────────────


class TestWriteInstance:
    def test_writes_all_five_files(self, tmp_path: Path):
        scenario = get_scenario("B")
        instance_dir = tmp_path / "staging"
        written = write_instance(
            scenario=scenario,
            operator_overrides={
                "host_organization_name": "Example Org",
                "host_organization_email": "admin@example.org",
                "deployment_url": "https://api.example.org",
            },
            instance_dir=instance_dir,
        )
        assert all(written.values()), written
        assert (instance_dir / "jackpot.toml").exists()
        assert (instance_dir / ".env.local").exists()
        assert (instance_dir / "values.local.yaml").exists()
        assert (instance_dir / "seed.sql").exists()
        assert (instance_dir / "README.md").exists()
        # Secrets dir is created (empty until B.2.4 runs).
        assert (instance_dir / "secrets").is_dir()

    def test_secrets_dir_has_0700_perms(self, tmp_path: Path):
        scenario = get_scenario("B")
        instance_dir = tmp_path / "staging"
        write_instance(
            scenario=scenario,
            operator_overrides={"host_organization_name": "X"},
            instance_dir=instance_dir,
        )
        secrets_dir = instance_dir / "secrets"
        mode = secrets_dir.stat().st_mode & 0o777
        assert mode == 0o700

    def test_rerun_preserves_secrets_overwrites_non_secrets(self, tmp_path: Path):
        scenario = get_scenario("B")
        instance_dir = tmp_path / "staging"
        write_instance(
            scenario=scenario,
            operator_overrides={"host_organization_name": "First Run"},
            instance_dir=instance_dir,
        )
        # Plant a fake secret file before re-running.
        secret_file = instance_dir / "secrets" / "jwt_signing_key.txt"
        secret_file.write_text("ORIGINAL_KEY")

        written = write_instance(
            scenario=scenario,
            operator_overrides={"host_organization_name": "Second Run"},
            instance_dir=instance_dir,
        )
        # All non-secret files were rewritten.
        assert all(written.values())
        # Secret file is intact.
        assert secret_file.read_text() == "ORIGINAL_KEY"
        # New operator value reached the new TOML.
        assert "Second Run" in (instance_dir / "jackpot.toml").read_text()

    def test_rerun_with_no_overwrite_preserves_non_secrets(self, tmp_path: Path):
        scenario = get_scenario("B")
        instance_dir = tmp_path / "staging"
        write_instance(
            scenario=scenario,
            operator_overrides={"host_organization_name": "First"},
            instance_dir=instance_dir,
        )
        # Operator hand-edited the TOML.
        toml_file = instance_dir / "jackpot.toml"
        original_text = toml_file.read_text()
        toml_file.write_text(original_text + "\n# operator hand-edit\n")

        written = write_instance(
            scenario=scenario,
            operator_overrides={"host_organization_name": "Second"},
            instance_dir=instance_dir,
            overwrite_non_secrets=False,
        )
        # All files report "preserved" (False).
        assert all(v is False for v in written.values())
        # Hand-edit survived.
        assert "# operator hand-edit" in toml_file.read_text()


# ── Lightweight cross-scenario writability sanity ──────────────────────


@pytest.mark.parametrize("code", ["A", "B", "C", "D"])
def test_every_scenario_writes_cleanly(tmp_path: Path, code: str):
    """Every scenario produces a complete instance directory
    with no exceptions and parseable TOML/YAML output."""
    scenario = get_scenario(code)
    instance_dir = tmp_path / code.lower()
    written = write_instance(
        scenario=scenario,
        operator_overrides={
            "host_organization_name": f"Test Org {code}",
            "host_organization_email": f"admin-{code}@example.org",
            "deployment_url": f"https://api.{code}.example.org",
        },
        instance_dir=instance_dir,
    )
    assert all(written.values())

    parsed = toml.loads((instance_dir / "jackpot.toml").read_text())
    assert parsed["scenario"]["code"] == code

    body = "\n".join(
        line
        for line in (instance_dir / "values.local.yaml").read_text().splitlines()
        if not line.startswith("#")
    )
    yaml.safe_load(body)  # raises if malformed


# ── Scenario B (HPC) ───────────────────────────────────────────────────


def _write_scenario_b(tmp_path: Path) -> Path:
    instance_dir = tmp_path / "hpc"
    write_instance(
        scenario=get_scenario("B"),
        operator_overrides={
            "host_organization_name": "Test Org B",
            "host_organization_email": "admin-B@example.org",
            "deployment_url": "https://api.B.example.org",
        },
        instance_dir=instance_dir,
    )
    return instance_dir


def _read_instance(instance_dir: Path) -> str:
    return "\n".join(
        (instance_dir / name).read_text()
        for name in ("jackpot.toml", ".env.local", "values.local.yaml", "seed.sql", "README.md")
    )


def test_init_writer_scenario_b_produces_slurm_executor(tmp_path: Path):
    instance_dir = _write_scenario_b(tmp_path)

    defaults = toml.loads((instance_dir / "jackpot.toml").read_text())["defaults"]
    assert defaults["pipeline_executor"] == "slurm"
    assert defaults["container_engine"] == "APPTAINER"
    assert "\nPIPELINE_EXECUTOR=slurm\n" in (instance_dir / ".env.local").read_text()
    assert "container runtime `APPTAINER`" in (instance_dir / "README.md").read_text()
    helm_env = yaml.safe_load((instance_dir / "values.local.yaml").read_text())["env"]
    assert helm_env["PIPELINE_EXECUTOR"] == "slurm"


def test_init_writer_scenario_b_storage_root_is_the_scenarios_mount(tmp_path: Path):
    """B's mount reaches `.env.local`, not the generic /data default that
    A and D take — `storage/factory.py` writes operator data wherever
    LOCAL_STORAGE_ROOT points."""
    root = get_scenario("B").defaults.local_storage_root
    env = (_write_scenario_b(tmp_path) / ".env.local").read_text()
    assert f"\nLOCAL_STORAGE_ROOT={root}\n" in env
    assert DEFAULT_LOCAL_STORAGE_ROOT not in env


def test_init_writer_scenario_b_no_compose_profile(tmp_path: Path):
    instance_dir = _write_scenario_b(tmp_path)

    defaults = toml.loads((instance_dir / "jackpot.toml").read_text())["defaults"]
    assert defaults.get("compose_profile") is None
    assert "COMPOSE_PROFILES" not in (instance_dir / ".env.local").read_text()


def test_init_writer_scenario_b_not_docker(tmp_path: Path):
    """Failure path: B's cluster forbids Docker, so nothing the writer
    emits — config, env, README, the scenario description folded into it —
    may tell the operator to use it."""
    output = _read_instance(_write_scenario_b(tmp_path))
    assert "docker" not in output.lower()


def test_init_writer_compose_scenarios_still_name_docker():
    """Guards the guard above: the wording is conditional on the scenario,
    not deleted. D is a compose install on local storage, so it keeps
    `docker compose up` in the presign-secret note and the compose README."""
    env_d = render_env_local(
        scenario=get_scenario("D"),
        operator_overrides={},
        instance_dir=Path("instances/ci-local"),
    )
    assert "before `docker compose up`" in env_d
    assert "docker-compose env vars" in render_readme_md(
        scenario=get_scenario("D"), instance_name="d"
    )
