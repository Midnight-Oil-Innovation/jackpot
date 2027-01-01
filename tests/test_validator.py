import inspect
import re
from datetime import date, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from backend import validator
from backend.validator import (
    FieldRef,
    ProcessingIssue,
    ValidationResult,
    compute_quality_status,
    validate_sample,
)


def test_valid_human_sample_passes(valid_human_sample):
    result = validate_sample(valid_human_sample)
    assert result.valid, f"Expected valid but got errors: {result.errors}"


@pytest.mark.parametrize(
    "missing_field",
    [
        "sample_id",
        "organism_name",
        "source_type",
        "date_collected",
        "collection_location_country",
        "sequencing_platform",
        "external_case_id",
    ],
)
def test_missing_required_field_fails(valid_human_sample, missing_field):
    data = {k: v for k, v in valid_human_sample.items() if k != missing_field}
    result = validate_sample(data)
    assert not result.valid
    assert any(missing_field in e for e in result.errors)


@pytest.mark.parametrize("bad_source", ["human", "HUMAN", "clinical", ""])
def test_invalid_source_type_fails(valid_human_sample, bad_source):
    result = validate_sample({**valid_human_sample, "source_type": bad_source})
    assert not result.valid


@pytest.mark.parametrize(
    "platform",
    [
        "Illumina",
        "Oxford_Nanopore",
        "PacBio",
        "Ion_Torrent",
        "Other",
    ],
)
def test_all_valid_platforms_pass(valid_human_sample, platform):
    result = validate_sample({**valid_human_sample, "sequencing_platform": platform})
    assert result.valid


@pytest.mark.parametrize("bad_sharing", ["private", "open", "shared", ""])
def test_invalid_sharing_level_fails(valid_human_sample, bad_sharing):
    result = validate_sample({**valid_human_sample, "sharing_level": bad_sharing})
    assert not result.valid


@pytest.mark.parametrize("good_sharing", ["PRIVATE", "LAB", "DISCOVERABLE", "PUBLIC"])
def test_all_sharing_levels_pass(valid_human_sample, good_sharing):
    result = validate_sample({**valid_human_sample, "sharing_level": good_sharing})
    assert result.valid


def test_future_date_fails(valid_human_sample):
    future = (date.today() + timedelta(days=10)).isoformat()
    result = validate_sample({**valid_human_sample, "date_collected": future})
    assert not result.valid
    assert any("future" in e for e in result.errors)


def test_old_date_warns(valid_human_sample):
    old = "2015-01-01"
    result = validate_sample({**valid_human_sample, "date_collected": old})
    assert result.valid
    assert any("5 years" in w for w in result.warnings)


def test_invalid_vadr_status_fails(valid_human_sample):
    result = validate_sample({**valid_human_sample, "vadr_status": "UNKNOWN"})
    assert not result.valid


@pytest.mark.parametrize("vadr", ["PASS", "FAIL", "SKIP", "PENDING"])
def test_valid_vadr_statuses_pass(valid_human_sample, vadr):
    result = validate_sample({**valid_human_sample, "vadr_status": vadr})
    assert result.valid


def test_host_age_out_of_range_errors(valid_human_sample):
    result = validate_sample({**valid_human_sample, "host_age": 200})
    assert not result.valid


@given(st.text(min_size=0, max_size=200))
def test_any_organism_name_never_crashes(organism_name):
    result = validate_sample({"organism_name": organism_name, "source_type": "Human"})
    assert isinstance(result.valid, bool)
    assert isinstance(result.errors, list)


"""
ADDITIONAL test cases for compute_quality_status() tier logic.

Add these tests to the EXISTING tests/test_validator.py file.
Paste at the bottom of the file, after the existing test functions.

These tests verify:
1. Year-only dates can reach SUBMITTABLE (NCBI/GISAID accept year-only)
2. SUBMITTABLE checks field presence, not date precision
3. ANALYZABLE still requires month-or-better date precision
4. host_age/host_sex only required for HumanSample at SUBMITTABLE
"""


# ── Helper ────────────────────────────────────────────────────────────────


def _run(data: dict) -> str:
    """Run validate_sample on data and return the quality status string."""
    return compute_quality_status(validate_sample(data))


def _invalid_result() -> ValidationResult:
    """A failing validation result (errors present)."""
    return ValidationResult(valid=False, errors=["missing required field"], warnings=[])


def _full_human_data(**overrides) -> dict:
    """A sample dict with all Tier 1 + Tier 2 + Tier 3 fields for HumanSample."""
    data = {
        # Tier 1 — BASE_REQUIRED
        "sample_id": "EXAMPLE-TEST-001",
        "organism_name": "Salmonella enterica",
        "source_type": "Human",
        "date_collected": "2024-06-15",
        "collection_location_country": "United States",
        "sequencing_platform": "Illumina",
        "type_of_experiment": "WGS",
        # Tier 1 — SOURCE_REQUIRED (Human)
        "external_case_id": "CASE-12345",
        "biospecimen_type": "blood",
        "reason_for_collection": ["clinical"],
        "host_disease": ["salmonellosis"],
        # Tier 2 — TIER2_REQUIRED
        "sequencing_lab": "Example Sequencing Lab",
        "collection_facility": "Example Medical Center",
        "library_preparation_method": "Nextera XT",
        "nucleic_acid_extraction_method": ["QIAamp"],
        "date_sequenced": "2024-06-20",
        "collection_location_state": "California",
        # Tier 3 — TIER3_REQUIRED
        "originating_lab": "Example Clinical Lab",
        "submitting_lab": "Example Sequencing Lab",
        "collection_location_county": "San Diego",
        "purpose_for_collection": ["clinical"],
        "sequencing_protocol": "https://www.protocols.io/view/nextera-xt",
        # Tier 3 — TIER3_REQUIRED_HUMAN
        "host_age": 45,
        "host_sex": "Male",
        "date_collected_precision": "day",
    }
    data.update(overrides)
    return data


def _full_wastewater_data(**overrides) -> dict:
    """A sample dict with all Tier 1 + Tier 2 + Tier 3 fields for WastewaterSample."""
    data = {
        # Tier 1 — BASE_REQUIRED
        "sample_id": "EXAMPLE-WW-001",
        "organism_name": "metagenome",
        "source_type": "Wastewater",
        "date_collected": "2024-06-15",
        "collection_location_country": "United States",
        "sequencing_platform": "Illumina",
        "type_of_experiment": "shotgun_DNA_sequencing",
        # Tier 1 — SOURCE_REQUIRED (Wastewater)
        "population_served": 250000,
        "sample_type": "grab",
        "sample_matrix": "raw_wastewater",
        "pretreatment": ["none"],
        "concentration_method": "ultracentrifugation",
        "flow_rate_mgd": 42.5,
        # Tier 2 — TIER2_REQUIRED
        "sequencing_lab": "Example Sequencing Lab",
        "collection_facility": "Example Water Reclamation Facility",
        "library_preparation_method": "Nextera XT",
        "nucleic_acid_extraction_method": ["QIAamp PowerWater"],
        "date_sequenced": "2024-06-20",
        "collection_location_state": "California",
        # Tier 3 — TIER3_REQUIRED
        "originating_lab": "Example WWTP Lab",
        "submitting_lab": "Example Sequencing Lab",
        "collection_location_county": "San Diego",
        "purpose_for_collection": ["surveillance"],
        "sequencing_protocol": "https://www.protocols.io/view/nwss-ww",
        "date_collected_precision": "day",
    }
    data.update(overrides)
    return data


# ── SUBMITTABLE tier tests ────────────────────────────────────────────────


class TestComputeQualityStatusSubmittable:
    def test_full_human_data_is_submittable(self):
        result = _run(_full_human_data())
        assert result == "SUBMITTABLE"

    def test_year_only_human_still_submittable(self):
        """NCBI and GISAID accept year-only collection dates."""
        data = _full_human_data(date_collected_precision="year")
        result = _run(data)
        assert result == "SUBMITTABLE"

    def test_month_only_human_still_submittable(self):
        data = _full_human_data(date_collected_precision="month")
        result = _run(data)
        assert result == "SUBMITTABLE"

    def test_wastewater_submittable_without_host_age_sex(self):
        """Non-human source types don't need host_age or host_sex."""
        result = _run(_full_wastewater_data())
        assert result == "SUBMITTABLE"

    def test_wastewater_year_only_still_submittable(self):
        data = _full_wastewater_data(date_collected_precision="year")
        result = _run(data)
        assert result == "SUBMITTABLE"

    def test_missing_originating_lab_not_submittable(self):
        data = _full_human_data()
        del data["originating_lab"]
        result = _run(data)
        assert result != "SUBMITTABLE"

    def test_missing_county_not_submittable(self):
        data = _full_human_data()
        del data["collection_location_county"]
        result = _run(data)
        assert result != "SUBMITTABLE"

    def test_human_missing_host_age_not_submittable(self):
        data = _full_human_data()
        del data["host_age"]
        result = _run(data)
        assert result != "SUBMITTABLE"

    def test_human_missing_host_sex_not_submittable(self):
        data = _full_human_data()
        del data["host_sex"]
        result = _run(data)
        assert result != "SUBMITTABLE"


# ── ANALYZABLE tier tests ─────────────────────────────────────────────────


class TestComputeQualityStatusAnalyzable:
    def _tier2_human(self, **overrides) -> dict:
        """Full Tier 1 + Tier 2 human sample — missing Tier 3 fields."""
        data = _full_human_data()
        # Remove Tier 3 fields so we land at ANALYZABLE not SUBMITTABLE
        for f in [
            "originating_lab",
            "submitting_lab",
            "collection_location_county",
            "purpose_for_collection",
            "sequencing_protocol",
            "host_age",
            "host_sex",
        ]:
            data.pop(f, None)
        data.update(overrides)
        return data

    def test_state_plus_month_is_analyzable(self):
        result = _run(self._tier2_human(date_collected_precision="month"))
        assert result == "ANALYZABLE"

    def test_state_plus_day_is_analyzable(self):
        result = _run(self._tier2_human(date_collected_precision="day"))
        assert result == "ANALYZABLE"

    def test_state_plus_year_is_preliminary_not_analyzable(self):
        """Year-only precision blocks ANALYZABLE — time-series needs month+."""
        result = _run(self._tier2_human(date_collected_precision="year"))
        assert result == "PRELIMINARY"

    def test_no_state_is_preliminary(self):
        data = self._tier2_human()
        data.pop("collection_location_state", None)
        result = _run(data)
        assert result == "PRELIMINARY"


# ── PRELIMINARY tier tests ────────────────────────────────────────────────


class TestComputeQualityStatusPreliminary:
    def test_invalid_validation_is_always_preliminary(self):
        result = compute_quality_status(_invalid_result())
        assert result == "PRELIMINARY"

    def test_empty_data_is_preliminary(self):
        result = _run({})
        assert result == "PRELIMINARY"

    def test_year_only_no_state_is_preliminary(self):
        data = {"date_collected_precision": "year"}
        result = _run(data)
        assert result == "PRELIMINARY"


# ── B-LOC-4: the message strings are pinned ───────────────────────────────
#
# errors / warnings stay list[str] with exactly this text: imports,
# submissions, the routers and the CLI read them. These pins were written
# against the validator before ValidationResult grew its issue lists, and
# must pass unchanged both before and after.

_RECOMMENDED_WARNINGS = [
    "Recommended field 'strain' is missing. Consider providing it for better data quality.",
    "Recommended field 'sequencing_instrument' is missing. "
    "Consider providing it for better data quality.",
    "Recommended field 'coverage_depth' is missing. Consider providing it for better data quality.",
    "Recommended field 'genome_completeness' is missing. "
    "Consider providing it for better data quality.",
]

_OLD_DATE_WARNING = (
    "date_collected is more than 5 years in the past — please verify this is correct."
)

_PINNED_CASES = {
    "empty": (
        {},
        [
            "Missing required field: sample_id",
            "Missing required field: organism_name",
            "Missing required field: source_type",
            "Missing required field: date_collected",
            "Missing required field: collection_location_country",
            "Missing required field: sequencing_platform",
            "Missing required field: type_of_experiment",
        ],
        _RECOMMENDED_WARNINGS,
    ),
    "bad_enums": (
        {
            "sample_id": "a",
            "organism_name": "x",
            "source_type": "Bogus",
            "date_collected": "2020-01-01",
            "collection_location_country": "US",
            "sequencing_platform": "Nope",
            "type_of_experiment": "Nah",
            "sharing_level": "x",
            "vadr_status": "y",
            "sector": "zz",
        },
        [
            "Invalid sector 'zz'. Must be one of: ['agricultural', 'clinical', "
            "'environmental', 'research', 'vector', 'veterinary', 'wastewater', 'wildlife']",
            "Invalid source_type 'Bogus'. Must be one of: ['Air', 'CompanionAnimal', 'Food', "
            "'Human', 'Isolate', 'Livestock', 'ProduceAg', 'Soil', 'Surface', 'Vector', "
            "'Wastewater', 'Water', 'Wildlife']",
            "Invalid sequencing_platform 'Nope'. Must be one of: ['Illumina', 'Ion_Torrent', "
            "'Other', 'Oxford_Nanopore', 'PacBio']",
            "Invalid type_of_experiment 'Nah'. Must be one of: ['RNAseq', 'WES', 'WGS', "
            "'amplicon_sequencing', 'shotgun_DNA_sequencing', 'targeted_sequencing']",
            "Invalid sharing_level 'x'. Must be one of: ['DISCOVERABLE', 'LAB', 'PRIVATE', "
            "'PUBLIC']",
            "Invalid vadr_status 'y'. Must be one of: ['FAIL', 'PASS', 'PENDING', 'SKIP']",
        ],
        [_OLD_DATE_WARNING, *_RECOMMENDED_WARNINGS],
    ),
    "dates_numbers_uris": (
        {
            "sample_id": "a",
            "organism_name": "x",
            "source_type": "Isolate",
            "date_collected": "2015-01-01",
            "date_sequenced": "2014-01-01",
            "collection_location_country": "US",
            "sequencing_platform": "Illumina",
            "type_of_experiment": "WGS",
            "fastq_r1_uri": "http://x/y",
            "host_age": "abc",
            "ph": 15,
            "turbidity_ntu": 5000,
        },
        [
            "date_sequenced cannot be before date_collected.",
            "host_age must be numeric, got 'abc'.",
            "ph=15.0 is outside expected range [0, 14].",
        ],
        [
            _OLD_DATE_WARNING,
            "turbidity_ntu=5000.0 is above 4000 NTU — please confirm (possible decimal error).",
            "fastq_r1_uri 'http://x/y' does not use a recognised URI scheme "
            "(expected gs://, s3://).",
            *_RECOMMENDED_WARNINGS,
        ],
    ),
    "wildlife_missing_source_fields": (
        {
            "sample_id": "a",
            "organism_name": "x",
            "source_type": "Wildlife",
            "date_collected": "2024-06-15",
            "collection_location_country": "US",
            "sequencing_platform": "Illumina",
            "type_of_experiment": "WGS",
            "biospecimen_type": "blood",
        },
        [
            "Missing required field for Wildlife samples: host_species",
            "Missing required field for Wildlife samples: host_disease",
        ],
        _RECOMMENDED_WARNINGS,
    ),
}


@pytest.mark.parametrize("case", sorted(_PINNED_CASES))
def test_message_strings_are_pinned(case):
    data, expected_errors, expected_warnings = _PINNED_CASES[case]
    result = validate_sample(data)
    assert result.errors == expected_errors
    assert result.warnings == expected_warnings


# ── B-LOC-4: structured issues beside the strings ─────────────────────────


def test_field_ref_accepts_both_types():
    assert FieldRef(type="Metadata", name="collection_date").type == "Metadata"
    assert FieldRef(type="NucleotideSequence", name="main").type == "NucleotideSequence"


def test_field_ref_rejects_unknown_type():
    with pytest.raises(ValidationError):
        FieldRef(type="Invalid", name="x")  # pyright: ignore[reportArgumentType] -- the point


def test_processing_issue_defaults_to_empty_field_lists():
    issue = ProcessingIssue(message="bad")
    assert issue.unprocessed_fields == []
    assert issue.processed_fields == []
    assert issue.message == "bad"


def test_processing_issue_default_lists_are_not_shared():
    first, second = ProcessingIssue(message="a"), ProcessingIssue(message="b")
    first.unprocessed_fields.append(FieldRef(type="Metadata", name="x"))
    assert second.unprocessed_fields == []


def test_validation_result_new_field_defaults():
    result = ValidationResult(valid=True)
    assert result.error_issues == []
    assert result.warning_issues == []
    assert result.validator_version == 1
    assert ValidationResult(valid=True).error_issues is not result.error_issues


def _issues_match_strings(result: ValidationResult) -> bool:
    """The B-LOC-4 invariant: each issue list is its string list, message for message."""
    return [i.message for i in result.error_issues] == result.errors and [
        i.message for i in result.warning_issues
    ] == result.warnings


_BASE = {
    "sample_id": "EXAMPLE-ISO-001",
    "organism_name": "Salmonella enterica",
    "source_type": "Isolate",
    "date_collected": "2024-06-15",
    "collection_location_country": "United States",
    "sequencing_platform": "Illumina",
    "type_of_experiment": "WGS",
}

_FUTURE = (date.today() + timedelta(days=10)).isoformat()

# One row per errors.append / warnings.append in validator.py:
# (site id, "error" | "warning", input, regex identifying that site's message, the
# input fields the issue must name). The fields are written out here, not read
# back from the message, so a site that names the wrong column fails.
_SITE_CASES = [
    (
        "base_required",
        "error",
        {k: v for k, v in _BASE.items() if k != "sample_id"},
        r"^Missing required field: sample_id$",
        ["sample_id"],
    ),
    ("sector_invalid", "error", {**_BASE, "sector": "zz"}, r"^Invalid sector ", ["sector"]),
    (
        "source_type_invalid",
        "error",
        {**_BASE, "source_type": "Bogus"},
        r"^Invalid source_type ",
        ["source_type"],
    ),
    (
        "platform_invalid",
        "error",
        {**_BASE, "sequencing_platform": "Nope"},
        r"^Invalid sequencing_platform ",
        ["sequencing_platform"],
    ),
    (
        "experiment_invalid",
        "error",
        {**_BASE, "type_of_experiment": "Nah"},
        r"^Invalid type_of_experiment ",
        ["type_of_experiment"],
    ),
    (
        "sharing_invalid",
        "error",
        {**_BASE, "sharing_level": "x"},
        r"^Invalid sharing_level ",
        ["sharing_level"],
    ),
    (
        "vadr_invalid",
        "error",
        {**_BASE, "vadr_status": "y"},
        r"^Invalid vadr_status ",
        ["vadr_status"],
    ),
    (
        "sample_type_invalid",
        "error",
        {**_BASE, "sample_type": "y"},
        r"^Invalid sample_type\. ",
        ["sample_type"],
    ),
    (
        "date_collected_future",
        "error",
        {**_BASE, "date_collected": _FUTURE},
        r"^date_collected cannot be in the future\.$",
        ["date_collected"],
    ),
    (
        "date_collected_old",
        "warning",
        {**_BASE, "date_collected": "2015-01-01"},
        r"^date_collected is more than 5 years in the past",
        ["date_collected"],
    ),
    (
        "date_collected_unparseable",
        "error",
        {**_BASE, "date_collected": "not-a-date"},
        r"^date_collected 'not-a-date' is not a valid ISO 8601 date",
        ["date_collected"],
    ),
    (
        "date_sequenced_future",
        "error",
        {**_BASE, "date_sequenced": _FUTURE},
        r"^date_sequenced cannot be in the future\.$",
        ["date_sequenced"],
    ),
    (
        "date_sequenced_before_collected",
        "error",
        {**_BASE, "date_sequenced": "2024-01-01"},
        r"^date_sequenced cannot be before date_collected\.$",
        ["date_sequenced", "date_collected"],
    ),
    (
        "date_sequenced_unparseable",
        "error",
        {**_BASE, "date_sequenced": "garbage"},
        r"^date_sequenced 'garbage' is not a valid ISO 8601 date",
        ["date_sequenced"],
    ),
    (
        "source_specific_required",
        "error",
        {**_BASE, "source_type": "Wildlife"},
        r"^Missing required field for Wildlife samples: host_species$",
        ["host_species"],
    ),
    (
        "turbidity_high",
        "warning",
        {**_BASE, "turbidity_ntu": 5000},
        r"^turbidity_ntu=5000\.0 is above 4000 NTU",
        ["turbidity_ntu"],
    ),
    (
        "numeric_out_of_range",
        "error",
        {**_BASE, "ph": 15},
        r"^ph=15\.0 is outside expected range",
        ["ph"],
    ),
    (
        "numeric_not_a_number",
        "error",
        {**_BASE, "host_age": "abc"},
        r"^host_age must be numeric, got 'abc'\.$",
        ["host_age"],
    ),
    (
        "uri_scheme",
        "warning",
        {**_BASE, "fastq_r2_uri": "http://x/y"},
        r"^fastq_r2_uri 'http://x/y' does not use a recognised URI scheme",
        ["fastq_r2_uri"],
    ),
    (
        "recommended_missing",
        "warning",
        _BASE,
        r"^Recommended field 'strain' is missing\.",
        ["strain"],
    ),
]

# errors.append + warnings.append call sites in validator.py's validate_sample helpers.
EXPECTED_SITES = 20


def _site_hit(kind: str, data: dict, pattern: str, fields: list[str]) -> bool:
    """True when validate_sample(data) emits a message matching `pattern`, paired
    with an issue that names exactly `fields` as unprocessed Metadata."""
    result = validate_sample(data)
    assert _issues_match_strings(result)
    issues = result.error_issues if kind == "error" else result.warning_issues
    matches = [i for i in issues if re.search(pattern, i.message)]
    if not matches:
        return False
    issue = matches[0]
    assert [f.name for f in issue.unprocessed_fields] == fields
    assert {f.type for f in issue.unprocessed_fields} == {"Metadata"}
    assert issue.processed_fields == []
    return True


@pytest.mark.parametrize(
    ("site", "kind", "data", "pattern", "fields"),
    _SITE_CASES,
    ids=[case[0] for case in _SITE_CASES],
)
def test_issue_pairs_with_its_message_at_every_site(site, kind, data, pattern, fields):
    assert _site_hit(kind, data, pattern, fields), f"{site}: no {kind} matched {pattern!r}"


def _assert_every_site_exercised(sites_hit: set[str], expected: int) -> None:
    assert len(sites_hit) == expected, f"exercised {len(sites_hit)} of {expected} sites"


def test_every_append_site_is_exercised_canary():
    """A new errors.append that skips the issue list cannot pass by matching nothing.

    The expected count is checked three ways: the table reaches 20 distinct sites,
    validator.py still holds 20 string appends, and 20 issue appends to pair them.
    """
    sites_hit = {
        site
        for site, kind, data, pattern, fields in _SITE_CASES
        if _site_hit(kind, data, pattern, fields)
    }
    _assert_every_site_exercised(sites_hit, EXPECTED_SITES)

    source = inspect.getsource(validator)
    assert len(re.findall(r"\b(?:errors|warnings)\.append\(", source)) == EXPECTED_SITES
    assert len(re.findall(r"\b(?:error_issues|warning_issues)\.append\(", source)) == EXPECTED_SITES


def test_canary_fails_when_the_site_count_is_off_by_one():
    sites_hit = {case[0] for case in _SITE_CASES}
    with pytest.raises(AssertionError):
        _assert_every_site_exercised(sites_hit, EXPECTED_SITES - 1)
    with pytest.raises(AssertionError):
        _assert_every_site_exercised(sites_hit - {"uri_scheme"}, EXPECTED_SITES)


@pytest.mark.parametrize("case", sorted(_PINNED_CASES))
def test_pinned_inputs_keep_issues_in_step_with_strings(case):
    assert _issues_match_strings(validate_sample(_PINNED_CASES[case][0]))


def test_invariant_predicate_detects_a_mismatch():
    mismatched = ValidationResult(
        valid=False,
        errors=["Missing required field: sample_id"],
        error_issues=[ProcessingIssue(message="something else")],
    )
    assert [i.message for i in mismatched.error_issues] != mismatched.errors
    assert not _issues_match_strings(mismatched)
    # The warning side is checked too, not only the error side.
    assert not _issues_match_strings(ValidationResult(valid=True, warnings=["w"]))
