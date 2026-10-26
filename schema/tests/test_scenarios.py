"""Unit tests for jackpot_scenarios.scenarios — the four-scenario registry.

`test_seven_scenarios_present` was **replaced, not amended**
(B-SCENARIO-TAXONOMY-SPLIT, ADR-0017 "Consequences"). Amending it to `== 4`
would have kept a test whose name is the claim it no longer makes, and the
count assertion is not the interesting one anyway: `ScenarioCode` and
`SCENARIO_REGISTRY` agreeing with ADR-0002 is, and that lives in
`tests/test_scenario_taxonomy_guards.py` where it is checked against the
type rather than against a number retyped here.

Three former classes are gone with the letters they described:
`TestScenarioCare` (Scenario T — CARE enforcement is runtime policy, and
the four fields it asserted had no reader; ADR-0017), `TestScenarioFederation`
(Scenario E), and the cloud-posture class's database assertions
(`database_engine`, `database_pitr_enabled`, `database_backup_retention_days`
are Terraform's, not this registry's).
"""

import pytest
from jackpot_scenarios import (
    ALL_SCENARIOS,
    SCENARIO_REGISTRY,
    ScenarioDefaults,
    get_scenario,
)
from jackpot_scenarios.scenarios import (
    CURRENT_SCHEMA_VERSION,
    RETIRED_SCENARIO_CODES,
    SECRET_FIELD_NAMES,
    PipelineExecutor,
    retired_code_hint,
)
from pydantic import ValidationError


class TestRegistryShape:
    def test_registry_and_all_scenarios_are_the_same_set(self):
        """Two exported views of one registry. They can drift — a scenario
        added to `ALL_SCENARIOS` and not to the dict, or the reverse — and
        nothing else would notice until a lookup missed."""
        assert {s.code for s in ALL_SCENARIOS} == set(SCENARIO_REGISTRY)
        assert len(ALL_SCENARIOS) == len(SCENARIO_REGISTRY)

    def test_registry_keyed_by_code(self):
        for code, scenario in SCENARIO_REGISTRY.items():
            assert scenario.code == code

    def test_get_scenario_by_uppercase_code(self):
        assert get_scenario("A").code == "A"
        assert get_scenario("D").code == "D"

    def test_get_scenario_normalises_case_and_whitespace(self):
        # Operators may type "d" or "  D  " — accept and normalise.
        assert get_scenario("d").code == "D"
        assert get_scenario("  a  ").code == "A"

    def test_get_scenario_unknown_raises_with_valid_codes_listed(self):
        with pytest.raises(KeyError, match="Valid codes:"):
            get_scenario("Z")


class TestRetiredCodes:
    """The split's entire migration surface is error messages. There is no
    alias shim (access_model.md §10: no installed base), so a retired letter
    must produce an answer rather than a bare "unknown scenario" — the stale
    letters are still in committed docs and in anyone's shell history."""

    @pytest.mark.parametrize("code", ["E", "F", "T"])
    def test_retired_letter_explains_itself(self, code):
        hint = retired_code_hint(code)
        assert hint is not None
        assert code in hint

    def test_f_names_its_successor(self):
        assert "D" in retired_code_hint("F")

    @pytest.mark.parametrize("code", ["E", "T"])
    def test_runtime_policy_letters_do_not_name_a_successor_scenario(self, code):
        """E and T did not become another letter — they became runtime
        configuration. A hint that said "E is now C" would be wrong in the
        case that matters: a federating HPC install."""
        hint = retired_code_hint(code)
        assert "not a scenario" in hint

    def test_hint_normalises_like_get_scenario(self):
        assert retired_code_hint("  t  ") == retired_code_hint("T")

    def test_surviving_codes_are_not_retired(self):
        for code in SCENARIO_REGISTRY:
            assert retired_code_hint(code) is None
        assert not set(RETIRED_SCENARIO_CODES) & set(SCENARIO_REGISTRY)

    def test_get_scenario_folds_the_hint_into_its_error(self):
        with pytest.raises(KeyError, match="now D"):
            get_scenario("F")


class TestScenarioCi:
    """Scenario D (CI) must be runnable headless with no external deps."""

    def test_scheduler_off(self):
        assert get_scenario("D").defaults.scheduler_enabled is False

    def test_dlp_off(self):
        assert get_scenario("D").defaults.dlp_enabled is False

    def test_mock_auth(self):
        assert get_scenario("D").defaults.auth_method == "mock"

    def test_local_storage(self):
        # No MinIO or GCS dependency in CI.
        assert get_scenario("D").defaults.storage_backend == "local"

    def test_local_pipeline_executor(self):
        assert get_scenario("D").defaults.pipeline_executor == "local"

    def test_synthetic_identity_baked_in(self):
        # CI's identity is synthetic and committed (Critical Rule 56);
        # no real-operator identity should ever land in instances/ci/.
        defaults = get_scenario("D").defaults
        assert defaults.host_organization_name == "CI Test Organization"
        assert defaults.host_organization_email == "ci@example.org"


class TestComposeProfileAxis:
    """ADR-0017: `compose_profile` answers "which docker-compose services
    start", so a scenario whose deploy path is not compose carries None.
    Naming a profile nobody activates is the defect the ADR removed."""

    @pytest.mark.parametrize(("code", "profile"), [("A", "laptop"), ("D", "ci")])
    def test_compose_installs_name_their_profile(self, code, profile):
        assert get_scenario(code).defaults.compose_profile == profile

    @pytest.mark.parametrize("code", ["B", "C"])
    def test_non_compose_installs_carry_none(self, code):
        """B installs systemd units on a cluster that forces Apptainer;
        C deploys through Helm and Terraform. Neither reads
        COMPOSE_PROFILES."""
        assert get_scenario(code).defaults.compose_profile is None


class TestScenarioInfrastructurePosture:
    """Each scenario's defaults must match the infrastructure its name
    claims — that is the only thing a scenario now encodes."""

    def test_a_is_self_hosted_commodity(self):
        defaults = get_scenario("A").defaults
        assert defaults.storage_backend == "minio"
        assert defaults.pipeline_executor == "local"
        assert defaults.auth_method == "mock"
        assert defaults.replica_count == 1

    def test_b_is_institutional_filesystem_not_object_storage(self):
        # An HPC operator has Lustre or GPFS and no S3 endpoint.
        defaults = get_scenario("B").defaults
        assert defaults.storage_backend == "local"
        assert defaults.auth_method == "oauth"

    def test_c_is_cloud_native(self):
        defaults = get_scenario("C").defaults
        assert defaults.storage_backend == "gcs"
        assert defaults.pipeline_executor == "gcp_batch"
        assert defaults.auth_method == "oauth"
        assert defaults.dlp_enabled is True

    def test_agency_scale_is_replica_count_not_a_scenario(self):
        """Registry B and C differed in two fields — replica_count and
        backup retention — and were collapsed into one cloud scenario
        (ADR-0017 "Letters"). The surviving C carries the replica setting
        an agency would raise; nothing else distinguished them."""
        assert get_scenario("C").defaults.replica_count > 1

    @pytest.mark.parametrize("code", ["A", "B", "D"])
    def test_non_cloud_scenarios_leave_dlp_off(self, code):
        # Cloud DLP is a GCP API call; it cannot work on a laptop, an
        # air-gapped cluster, or in CI.
        assert get_scenario(code).defaults.dlp_enabled is False


class TestScenarioImmutability:
    def test_scenario_defaults_frozen(self):
        defaults = get_scenario("A").defaults
        with pytest.raises(ValidationError):
            defaults.dlp_enabled = True  # type: ignore[misc]

    def test_scenario_frozen(self):
        scenario = get_scenario("A")
        with pytest.raises(ValidationError):
            scenario.code = "B"  # type: ignore[misc]


class TestSecretFieldClassification:
    def test_known_secret_fields(self):
        # Decision 5+7: these MUST flow through instances/<name>/secrets/.
        expected = {
            "secret_key",
            "google_oauth_client_secret",
            "ncbi_api_key",
            "jackpot_api_token",
            "federation_private_key",
        }
        assert expected == SECRET_FIELD_NAMES

    def test_secret_field_names_accessible_from_instance(self):
        defaults = get_scenario("B").defaults
        assert "secret_key" in defaults.secret_field_names
        assert "ncbi_api_key" in defaults.secret_field_names

    def test_secret_fields_are_not_scenario_defaults_fields(self):
        """The two namespaces are deliberately disjoint: a secret never has
        a committed default value. `extra="forbid"` means a secret name
        leaking into ScenarioDefaults would be caught here rather than at
        the first install that writes it into .env.local."""
        assert not SECRET_FIELD_NAMES & set(ScenarioDefaults.model_fields)


class TestScenarioCodeStability:
    """Operators type these codes and CI uses them, so a code's meaning is
    part of the contract. The split changed three of the four meanings at
    once — exactly the breaking change this test exists to make loud."""

    def test_code_to_name_mapping(self):
        names = {s.code: s.name for s in ALL_SCENARIOS}
        assert names["A"] == "Self-hosted commodity infrastructure"
        assert names["B"] == "HPC cluster"
        assert names["C"] == "Single-organisation cloud"
        assert names["D"] == "CI / e2e test harness"

    def test_every_scenario_has_a_description(self):
        for scenario in ALL_SCENARIOS:
            assert len(scenario.description) > 40, scenario.code


class TestSchemaVersion:
    def test_current_schema_version_is_string(self):
        # Decision 9: the version is a semver-like string for
        # `jackpot init reconfigure`'s migration plan.
        assert isinstance(CURRENT_SCHEMA_VERSION, str)
        assert "." in CURRENT_SCHEMA_VERSION

    def test_scenario_defaults_classvar_matches_module_constant(self):
        assert ScenarioDefaults.schema_version == CURRENT_SCHEMA_VERSION


class TestBucketDefaults:
    """Decision 4 + F4 finding: buckets are scenario-defaulted +
    operator-overridable. All 7 must be present on every scenario."""

    @pytest.mark.parametrize("code", ["A", "B", "C", "D"])
    def test_all_seven_buckets_present(self, code):
        defaults = get_scenario(code).defaults
        for bucket_field in (
            "bucket_sequences",
            "bucket_raw",
            "bucket_staging",
            "bucket_datasets",
            "bucket_submissions",
            "bucket_work",
            "bucket_results",
        ):
            assert getattr(defaults, bucket_field), f"{code}.{bucket_field} is unset"


class TestExtraFieldsForbidden:
    """ScenarioDefaults uses `extra='forbid'` so adding a new field at
    one site must be added everywhere. Catches typos like
    `delete_on_request=True` (missing the `ion`)."""

    def test_typo_field_rejected(self):
        with pytest.raises(ValidationError):
            ScenarioDefaults(dlp_enabledd=True)  # type: ignore[call-arg]

    @pytest.mark.parametrize(
        "field",
        [
            "oauth_provider",
            "federation_enabled",
            "federation_role",
            "federation_peers",
            "deletion_on_request",
            "auto_publish_to_insdc",
            "care_principles_enforced",
            "consent_workflow_enabled",
            "database_engine",
            "database_pitr_enabled",
            "database_backup_retention_days",
        ],
    )
    def test_fields_deleted_by_the_split_stay_deleted(self, field):
        """`extra="forbid"` turns re-adding one of these into a validation
        error at the call site rather than a silently-ignored kwarg. Each
        was deleted for having no reader outside a test asserting it exists
        (ADR-0017); re-adding one is a decision, and it should need a diff
        to this list to land."""
        assert field not in ScenarioDefaults.model_fields
        with pytest.raises(ValidationError):
            ScenarioDefaults(**{field: True})  # type: ignore[arg-type]

    def test_the_forbid_guard_itself_still_fires(self):
        """Canary (Critical Rule 74): the test above passes vacuously if
        ScenarioDefaults ever loses `extra="forbid"` AND the fields stay
        absent — pydantic would then ignore the kwarg instead of raising.
        A field that does exist must be accepted, so this asserts the
        model is still constructible at all."""
        assert ScenarioDefaults(dlp_enabled=True).dlp_enabled is True
        assert ScenarioDefaults.model_config["extra"] == "forbid"


class TestScenarioBHpc:
    """B-SCENARIO-B-HPC: B's install-time identity is Slurm + Apptainer +
    a mounted institutional filesystem, none of which the registry could
    express before `slurm` and `container_engine` existed."""

    def test_scenario_b_executor_is_slurm(self):
        assert get_scenario("B").defaults.pipeline_executor == "slurm"
        assert hasattr(PipelineExecutor, "slurm")
        assert PipelineExecutor("slurm").name == "slurm"

    @pytest.mark.parametrize("code", ["A", "B", "C", "D"])
    def test_executor_is_stored_as_a_plain_string(self, code):
        """`use_enum_values` keeps the enum out of every consumer: toml.dumps
        renders a str-enum member unquoted (invalid TOML) and the writers
        f-string it into .env.local. The model_dump is where it would leak."""
        defaults = get_scenario(code).defaults
        assert type(defaults.pipeline_executor) is str
        assert type(defaults.model_dump()["pipeline_executor"]) is str

    def test_scenario_b_container_engine_is_apptainer(self):
        # Exact spelling of execution_profiles.container_engine, not a
        # second vocabulary.
        assert get_scenario("B").defaults.container_engine == "APPTAINER"

    def test_scenario_b_compose_profile_is_none(self):
        assert get_scenario("B").defaults.compose_profile is None

    def test_scenario_b_storage_is_mounted_path(self):
        defaults = get_scenario("B").defaults
        # `storage_backend` is a backend kind; the local kind reads a mount,
        # and the mount is `local_storage_root`.
        assert defaults.storage_backend == "local"
        assert defaults.local_storage_root is not None
        assert defaults.local_storage_root.startswith("/")

    def test_scenario_defaults_container_engine_field_exists(self):
        assert "container_engine" in ScenarioDefaults.model_fields
        assert "local_storage_root" in ScenarioDefaults.model_fields

    def test_scenario_b_storage_not_object_store(self):
        """Failure path: B must never resolve to an object store, by kind
        or by path."""
        defaults = get_scenario("B").defaults
        root = defaults.local_storage_root
        assert root is not None
        assert defaults.storage_backend not in {"minio", "gcs", "s3"}
        assert not root.startswith(("s3://", "gs://"))

    def test_container_engine_rejects_a_spelling_outside_the_vocabulary(self):
        """Failure path: lower-case `apptainer` is a second vocabulary."""
        with pytest.raises(ValidationError):
            ScenarioDefaults(container_engine="apptainer")  # type: ignore[arg-type]

    def test_other_scenarios_do_not_fix_a_container_engine(self):
        """A takes whichever runtime the host has; C and D are not HPC. Only
        B's cluster policy forces one."""
        for code in ("A", "C", "D"):
            assert get_scenario(code).defaults.container_engine is None
