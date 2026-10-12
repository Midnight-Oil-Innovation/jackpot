"""Unit tests for jackpot_scenarios.detector — the pure inference logic.

Rewritten by B-SCENARIO-TAXONOMY-SPLIT. The previous suite encoded a
different policy: `operator_type` and `federation` each had a dominance
rule that could select a scenario on their own (`TestTribalDominance`,
`TestFederationDominance`). ADR-0002 says only infrastructure makes a
scenario, so those two classes were deleted rather than re-pointed at
surviving letters — there is nothing left for them to assert.

What replaces them is the inverse claim, and it is the one worth testing:
an answer naming a runtime configuration produces a **note**, not a
conflict, so `strict=True` still passes. Those answer sets are correct;
a detector that refused them would be refusing the common case.
"""

import pytest
from jackpot_scenarios.detector import (
    DetectorAnswers,
    infer_scenario,
)


def _answers(
    operator_type: str = "a",
    deployment_target: str = "s",
    federation: str = "n",
    pii_handling: str = "o",
    auth_method: str = "m",
) -> DetectorAnswers:
    return DetectorAnswers(
        operator_type=operator_type,
        deployment_target=deployment_target,
        federation=federation,
        pii_handling=pii_handling,
        auth_method=auth_method,
    )


class TestHappyPathInference:
    """Each of the four scenarios reachable from a clean answer set."""

    def test_a_self_hosted_commodity(self):
        result = infer_scenario(_answers(operator_type="a", deployment_target="s"))
        assert result.scenario.code == "A"
        assert result.conflicts == ()

    def test_b_hpc(self):
        result = infer_scenario(
            _answers(
                operator_type="b",
                deployment_target="h",
                pii_handling="d",
                auth_method="g",
            ),
        )
        assert result.scenario.code == "B"
        assert result.conflicts == ()

    def test_c_single_org_cloud(self):
        result = infer_scenario(
            _answers(
                operator_type="b",
                deployment_target="c",
                pii_handling="d",
                auth_method="g",
            ),
        )
        assert result.scenario.code == "C"
        assert result.conflicts == ()

    def test_d_ci(self):
        result = infer_scenario(
            _answers(
                operator_type="f",
                deployment_target="s",
                pii_handling="o",
                auth_method="m",
            ),
        )
        assert result.scenario.code == "D"
        assert result.conflicts == ()


class TestScaleIsNotAScenario:
    """A multi-lab agency and a single bioinformatician install the same
    thing. The difference is `replica_count` (architecture.md §3.2)."""

    @pytest.mark.parametrize("operator_type", ["a", "b", "c"])
    def test_every_self_hosted_operator_gets_a(self, operator_type):
        result = infer_scenario(
            _answers(operator_type=operator_type, deployment_target="s"),
        )
        assert result.scenario.code == "A"

    @pytest.mark.parametrize("operator_type", ["a", "b", "c"])
    def test_every_cloud_operator_gets_c(self, operator_type):
        result = infer_scenario(
            _answers(
                operator_type=operator_type,
                deployment_target="c",
                auth_method="g",
            ),
        )
        assert result.scenario.code == "C"


class TestRuntimeConfigDoesNotChangeTheInstall:
    """The answers that used to be scenarios D, E and T.

    Each still produces a pointer in the rationale — the operator asked a
    real question and deserves the answer — but the scenario comes from
    `deployment_target` alone, and the note is not a conflict.
    """

    @pytest.mark.parametrize(
        ("operator_type", "expected_note"),
        [
            ("d", "multi-org tenancy"),
            ("e", "federation_enabled"),
            ("t", "Indigenous data sovereignty"),
        ],
    )
    def test_operator_type_yields_a_note_not_a_scenario(self, operator_type, expected_note):
        result = infer_scenario(
            _answers(operator_type=operator_type, deployment_target="s"),
        )
        assert result.scenario.code == "A"
        assert result.conflicts == ()
        assert expected_note in result.rationale

    @pytest.mark.parametrize("federation", ["m", "h"])
    def test_federation_yields_a_note_not_a_scenario(self, federation):
        result = infer_scenario(
            _answers(
                operator_type="b", deployment_target="c", federation=federation, auth_method="g"
            ),
        )
        assert result.scenario.code == "C"
        assert result.conflicts == ()
        assert "federation_enabled" in result.rationale

    @pytest.mark.parametrize("operator_type", ["d", "e", "t"])
    def test_runtime_config_answers_pass_strict_mode(self, operator_type):
        """The point of the note/conflict split. A sovereignty deployment
        on a laptop is a supported, ordinary install; raising on it would
        make `strict=True` unusable for the operators who most need the
        detector to be unambiguous."""
        result = infer_scenario(
            _answers(operator_type=operator_type, deployment_target="s"),
            strict=True,
        )
        assert result.scenario.code == "A"

    def test_sovereignty_on_hpc_is_hpc(self):
        """A Tribal Epidemiology Center with a Slurm cluster installs B.
        Under the old taxonomy operator_type=t dominated and returned T,
        whose defaults were self-hosted commodity — the wrong install."""
        result = infer_scenario(
            _answers(operator_type="t", deployment_target="h", auth_method="g"),
        )
        assert result.scenario.code == "B"


class TestCiConflicts:
    """Scenario D with non-CI answers flags but still infers D."""

    def test_ci_with_real_oauth_flags_conflict(self):
        result = infer_scenario(
            _answers(operator_type="f", auth_method="g", pii_handling="o"),
        )
        assert result.scenario.code == "D"
        assert any("auth" in c.lower() for c in result.conflicts)

    def test_ci_with_pii_dlp_flags_conflict(self):
        result = infer_scenario(
            _answers(operator_type="f", auth_method="m", pii_handling="d"),
        )
        assert result.scenario.code == "D"
        assert any("pii" in c.lower() for c in result.conflicts)

    def test_ci_ignores_deployment_target(self):
        """A test harness is not an infrastructure choice — operator=f
        wins over every target, including cloud."""
        for target in ("s", "h", "c"):
            result = infer_scenario(
                _answers(operator_type="f", deployment_target=target, auth_method="m"),
            )
            assert result.scenario.code == "D"


class TestCloudConflicts:
    def test_cloud_with_mock_auth_flags_conflict(self):
        result = infer_scenario(
            _answers(operator_type="b", deployment_target="c", auth_method="m"),
        )
        assert result.scenario.code == "C"
        assert any("mock" in c.lower() for c in result.conflicts)

    def test_hpc_with_mock_auth_is_not_flagged(self):
        """An HPC install reachable only from inside the institution's
        network is the one place mock auth is defensible, so the cloud
        conflict above is deliberately not generalised to every target."""
        result = infer_scenario(
            _answers(operator_type="b", deployment_target="h", auth_method="m"),
        )
        assert result.scenario.code == "B"
        assert result.conflicts == ()


class TestRetiredTargetDigits:
    """`deployment_target` was `1 / 2 / 3` before the split. The digits
    were retired rather than reinterpreted: `2` used to mean cloud and
    would now have to mean HPC or cloud depending on which numbering a
    stale script was written against. Failing validation is the only
    answer that cannot silently install the wrong thing."""

    @pytest.mark.parametrize("digit", ["1", "2", "3"])
    def test_old_digits_rejected(self, digit):
        with pytest.raises(ValueError, match="deployment_target"):
            infer_scenario(_answers(deployment_target=digit))


class TestNormalisation:
    """Whitespace + case insensitivity for operator-typed answers."""

    def test_uppercase_normalised(self):
        result = infer_scenario(
            DetectorAnswers(
                operator_type="T",
                deployment_target="H",
                federation="N",
                pii_handling="D",
                auth_method="G",
            ),
        )
        assert result.scenario.code == "B"

    def test_padding_stripped(self):
        result = infer_scenario(
            DetectorAnswers(
                operator_type="  a  ",
                deployment_target="  s  ",
                federation="n",
                pii_handling="o",
                auth_method="m",
            ),
        )
        assert result.scenario.code == "A"


class TestValidation:
    def test_unknown_operator_type_rejected(self):
        with pytest.raises(ValueError, match="operator_type"):
            infer_scenario(_answers(operator_type="z"))

    def test_unknown_target_rejected(self):
        with pytest.raises(ValueError, match="deployment_target"):
            infer_scenario(_answers(deployment_target="x"))

    def test_unknown_federation_rejected(self):
        with pytest.raises(ValueError, match="federation"):
            infer_scenario(_answers(federation="x"))

    def test_unknown_pii_rejected(self):
        with pytest.raises(ValueError, match="pii_handling"):
            infer_scenario(_answers(pii_handling="?"))

    def test_unknown_auth_rejected(self):
        with pytest.raises(ValueError, match="auth_method"):
            infer_scenario(_answers(auth_method="!"))


class TestStrictMode:
    """In strict mode a conflict raises; a runtime-config note does not."""

    def test_strict_raises_on_conflict(self):
        with pytest.raises(ValueError, match="strict mode"):
            infer_scenario(
                _answers(operator_type="b", deployment_target="c", auth_method="m"),
                strict=True,
            )

    def test_strict_passes_on_clean_answer_set(self):
        result = infer_scenario(
            _answers(
                operator_type="b",
                deployment_target="c",
                pii_handling="d",
                auth_method="g",
            ),
            strict=True,
        )
        assert result.scenario.code == "C"
        assert result.conflicts == ()


class TestRationaleString:
    def test_rationale_includes_all_answers(self):
        result = infer_scenario(_answers(operator_type="a", deployment_target="s"))
        for fragment in (
            "operator_type='a'",
            "deployment_target='s'",
            "federation='n'",
            "pii_handling='o'",
            "auth_method='m'",
        ):
            assert fragment in result.rationale

    def test_rationale_appends_conflicts_when_present(self):
        result = infer_scenario(
            _answers(operator_type="b", deployment_target="c", auth_method="m"),
        )
        assert "flagged conflicts:" in result.rationale

    def test_rationale_separates_notes_from_conflicts(self):
        """Both sections at once, so a reader can tell "you asked for
        something that is runtime policy" from "these answers disagree"."""
        result = infer_scenario(
            _answers(operator_type="t", deployment_target="c", auth_method="m"),
        )
        assert "runtime configuration, not a scenario:" in result.rationale
        assert "flagged conflicts:" in result.rationale
