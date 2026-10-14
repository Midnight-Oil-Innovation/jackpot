"""
jackpot_scenarios — install-scenario defaults registry for JACKPOT.

The 4 install scenarios (A self-hosted commodity / B HPC cluster / C
single-org cloud / D CI test) each have a canonical `ScenarioDefaults`
model exposing the install-time config knobs (storage_backend,
pipeline_executor, dlp_enabled, etc.). A scenario is an infrastructure
shape; federation, multi-org tenancy and sovereignty policy are runtime
configuration of one of these, not scenarios of their own — ADR-0002,
and ADR-0017 for the retirement mapping off the old seven letters.

Consumers:
- `jackpot init` (cli/jackpot/init/) — reads scenarios + runs detector
- backend/backend/config.py — may import scenario names for runtime checks
- CI — `jackpot init scenario-info D --json` for non-Python consumers

This package is part of the `jackpot-schema` workspace member (Decision 8
in docs/architecture/jackpot-init-cli.md).
"""

from jackpot_scenarios.scenarios import (
    ALL_SCENARIOS,
    SCENARIO_REGISTRY,
    Scenario,
    ScenarioCode,
    ScenarioDefaults,
    get_scenario,
)

__all__ = [
    "ALL_SCENARIOS",
    "SCENARIO_REGISTRY",
    "Scenario",
    "ScenarioCode",
    "ScenarioDefaults",
    "get_scenario",
]
