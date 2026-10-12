"""
Scenario detector — pure inference from operator-answer dicts to a Scenario.

This module is the policy ("what answer set maps to what scenario") and is
deliberately UI-free. The CLI wraps it with Click prompts in
`cli/jackpot/init/detector.py`; tests exercise it directly with answer
dicts. Per design Decision 8 (B-STLT-4 in todo.md).

Question keys (canonical strings — operators answer with single-letter
codes):

    operator_type        a / b / c / d / e / f / t   (see Question 1 in
                         docs/architecture/jackpot-init-cli.md §2)
    deployment_target    s / h / c                    (self-hosted / hpc / cloud)
    federation           n / m / h                    (off / member / hub)
    pii_handling         d / s / o                    (dlp / scrub / off)
    auth_method          g / s / m                    (google-oauth / sso / mock)

**Only deployment_target decides the scenario** (plus operator_type=f,
which selects the CI harness). That is the whole content of ADR-0002: a
scenario is an install-time infrastructure shape, and the other four
questions ask about runtime policy — who you are, whether you federate,
how you handle PII, which IdP you use. They produce diagnostics and
pointers, never a different install. `deployment_target` used to be
`1 / 2 / 3` (laptop / cloud-single / cloud-multi); the digits were
retired rather than reinterpreted, so a stale answer set fails
validation instead of silently installing something else.

The detector is deterministic: same answer dict → same scenario. Set
`strict=True` to raise instead of inferring under conflict.
"""

from __future__ import annotations

from dataclasses import dataclass

from jackpot_scenarios.scenarios import (
    SCENARIO_REGISTRY,
    Scenario,
    ScenarioCode,
)


@dataclass(frozen=True)
class DetectorAnswers:
    """The 5-question answer set the detector consumes."""

    operator_type: str
    deployment_target: str
    federation: str
    pii_handling: str
    auth_method: str

    def normalised(self) -> DetectorAnswers:
        """Return a copy with all values lowercased and stripped."""
        return DetectorAnswers(
            operator_type=self.operator_type.strip().lower(),
            deployment_target=self.deployment_target.strip().lower(),
            federation=self.federation.strip().lower(),
            pii_handling=self.pii_handling.strip().lower(),
            auth_method=self.auth_method.strip().lower(),
        )


@dataclass(frozen=True)
class DetectionResult:
    """Output of `infer_scenario` — the proposed scenario plus the
    chain-of-reasoning the detector followed (for the rationale string
    in the CLI's confirm prompt)."""

    scenario: Scenario
    rationale: str
    conflicts: tuple[str, ...] = ()


_OPERATOR_VALID = {"a", "b", "c", "d", "e", "f", "t"}
_TARGET_VALID = {"s", "h", "c"}
_FEDERATION_VALID = {"n", "m", "h"}
_PII_VALID = {"d", "s", "o"}
_AUTH_VALID = {"g", "s", "m"}


def _validate(answers: DetectorAnswers) -> None:
    """Raise ValueError on out-of-range answer values. Pure validation —
    no scenario inference yet."""
    failures: list[str] = []
    if answers.operator_type not in _OPERATOR_VALID:
        failures.append(f"operator_type={answers.operator_type!r} not in {sorted(_OPERATOR_VALID)}")
    if answers.deployment_target not in _TARGET_VALID:
        failures.append(
            f"deployment_target={answers.deployment_target!r} not in {sorted(_TARGET_VALID)}"
        )
    if answers.federation not in _FEDERATION_VALID:
        failures.append(f"federation={answers.federation!r} not in {sorted(_FEDERATION_VALID)}")
    if answers.pii_handling not in _PII_VALID:
        failures.append(f"pii_handling={answers.pii_handling!r} not in {sorted(_PII_VALID)}")
    if answers.auth_method not in _AUTH_VALID:
        failures.append(f"auth_method={answers.auth_method!r} not in {sorted(_AUTH_VALID)}")
    if failures:
        raise ValueError("Invalid detector answers: " + "; ".join(failures))


def _infer_code(answers: DetectorAnswers) -> tuple[ScenarioCode, list[str]]:
    """Map the answer set to a scenario code; collect any conflicts as
    diagnostic strings.

    Two signals, in order: operator_type=f selects the CI harness (D),
    because a test harness is not an infrastructure choice; otherwise
    deployment_target names the infrastructure directly. Nothing else
    moves the answer — see the module docstring."""

    conflicts: list[str] = []

    # 1. CI test harness. Not operator-facing (architecture.md §3.5):
    #    the harness generates its own config, so its answers to the
    #    policy questions should be the synthetic ones.
    if answers.operator_type == "f":
        if answers.auth_method != "m":
            conflicts.append(
                f"operator=ci + auth={answers.auth_method!r}: CI "
                "scenarios use mock auth by default; non-mock auth "
                "requires real credentials in CI runners."
            )
        if answers.pii_handling != "o":
            conflicts.append(
                f"operator=ci + pii={answers.pii_handling!r}: CI "
                "scenarios opt out of PII handling; the test data is "
                "synthetic."
            )
        return "D", conflicts

    # 2. Infrastructure. Scale is not a scenario — one self-hosted
    #    server and an agency datacenter running several are both A,
    #    separated by `replica_count` (architecture.md §3.2).
    if answers.deployment_target == "h":
        return "B", conflicts

    if answers.deployment_target == "c":
        if answers.auth_method == "m":
            conflicts.append(
                "target=cloud + auth=mock: mock auth has a single hardcoded "
                "user and no identity provider. Fine on a laptop, not on a "
                "cloud deployment anyone else can reach."
            )
        return "C", conflicts

    return "A", conflicts


#: Answers that used to select their own scenario and are now runtime
#: configuration of whichever one the infrastructure picked. Each maps to
#: what the operator should do instead; the text lands in the rationale
#: the CLI shows at the confirm prompt. Retired as scenarios D, E and T —
#: see ADR-0017.
_RUNTIME_CONFIG_NOTES: dict[str, str] = {
    "operator=d": (
        "serving multiple organisations is multi-org tenancy, a runtime "
        "configuration of this scenario rather than a separate install "
        "(architecture.md §3.6)"
    ),
    "operator=e": (
        "federation services ship in every install; a peer goes live when its "
        "`federated_instances` row sets `federation_enabled` — written "
        "directly today, since the `jackpot peers add` CLI is not built "
        "(B-FEDERATION-PEERS-CLI)"
    ),
    "operator=t": (
        "Indigenous data sovereignty is runtime policy on any scenario "
        "(architecture.md §22); see docs/deploy/stlt/ for the operator guide"
    ),
    "federation=on": (
        "federation is off on any scenario until a `federated_instances` row "
        "sets `federation_enabled` for a peer; that row is written directly "
        "today, since the `jackpot peers add` CLI is not built "
        "(B-FEDERATION-PEERS-CLI)"
    ),
}


def _runtime_config_notes(answers: DetectorAnswers) -> list[str]:
    """Pointers for answers that name a runtime configuration rather than
    an install scenario. Diagnostics, not conflicts: these answer sets are
    correct, so they must not raise under `strict=True`."""
    notes: list[str] = []
    # The dict keys are the list of retired operator answers; a loop over a
    # second copy of that list could disagree with it.
    operator_key = f"operator={answers.operator_type}"
    if operator_key in _RUNTIME_CONFIG_NOTES:
        notes.append(f"{operator_key}: {_RUNTIME_CONFIG_NOTES[operator_key]}")
    if answers.federation in {"m", "h"}:
        notes.append(f"federation={answers.federation}: {_RUNTIME_CONFIG_NOTES['federation=on']}")
    return notes


def infer_scenario(
    answers: DetectorAnswers,
    *,
    strict: bool = False,
) -> DetectionResult:
    """Run the deterministic answer-to-scenario mapping.

    `strict=False` (default): inconsistencies become diagnostic strings
    in `DetectionResult.conflicts`; the detector still returns a best-fit
    scenario.

    `strict=True`: any conflict raises ValueError. Useful in CI / tests
    where ambiguity should fail loudly.
    """
    normalised = answers.normalised()
    _validate(normalised)

    code, conflicts = _infer_code(normalised)
    scenario = SCENARIO_REGISTRY[code]
    notes = _runtime_config_notes(normalised)

    rationale_parts = [
        f"operator_type={normalised.operator_type!r}",
        f"deployment_target={normalised.deployment_target!r}",
        f"federation={normalised.federation!r}",
        f"pii_handling={normalised.pii_handling!r}",
        f"auth_method={normalised.auth_method!r}",
    ]
    rationale = f"Inferred scenario {code} ({scenario.name}) from: " + ", ".join(rationale_parts)
    if notes:
        rationale += " — runtime configuration, not a scenario: " + "; ".join(notes)
    if conflicts:
        rationale += " — flagged conflicts: " + "; ".join(conflicts)

    if strict and conflicts:
        raise ValueError("Detector conflicts in strict mode: " + "; ".join(conflicts))

    return DetectionResult(
        scenario=scenario,
        rationale=rationale,
        conflicts=tuple(conflicts),
    )
