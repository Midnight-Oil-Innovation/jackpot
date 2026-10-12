# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2024-present Glen Otero
"""I-3c: ``jackpot init`` backend-submission prompt logic."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from jackpot_scenarios.scenarios import SCENARIO_REGISTRY

from jackpot.init.backend_submission import prompt_for_backend_submission


def _scenario(code: str):
    return SCENARIO_REGISTRY[code]  # type: ignore[index]


# ── No-prompt scenario (D CI) ─────────────────────────────────────────


def test_scenario_d_returns_disabled_without_prompt():
    with patch("click.confirm") as confirm:
        result = prompt_for_backend_submission(_scenario("D"))
    confirm.assert_not_called()
    assert result == {
        "allow_backend_submission": False,
        "backend_submission_repos": [],
    }


def test_scenario_a_is_now_prompted():
    """A was in the no-prompt set when it meant one bioinformatician on
    a laptop. B-SCENARIO-TAXONOMY-SPLIT widened it to every self-hosted
    commodity install up to an agency datacenter (ADR-0017) — a
    population that was always prompted, under what used to be
    registry C. Silence here would drop the prompt for them without
    anybody deciding to."""
    with patch("click.confirm", side_effect=[False]) as confirm:
        result = prompt_for_backend_submission(_scenario("A"))
    confirm.assert_called_once()
    assert result["allow_backend_submission"] is False


def test_ci_is_the_only_silent_scenario():
    """Anti-rot: the no-prompt set is keyed to scenario letters, which
    the split re-pointed. A letter retired out of the registry would
    leave a frozenset entry that silences nothing (Critical Rule 74)."""
    from jackpot.init.backend_submission import _NO_PROMPT_SCENARIOS

    assert _NO_PROMPT_SCENARIOS <= set(SCENARIO_REGISTRY)
    assert _NO_PROMPT_SCENARIOS == {"D"}


def test_non_interactive_short_circuits_for_any_scenario():
    with patch("click.confirm") as confirm:
        result = prompt_for_backend_submission(_scenario("B"), non_interactive=True)
    confirm.assert_not_called()
    assert result["allow_backend_submission"] is False


# ── Prompted scenarios ────────────────────────────────────────────────


@pytest.mark.parametrize("code", ["A", "B", "C"])
def test_decline_main_toggle_returns_disabled(code):
    """If the operator declines the toggle, the function returns disabled
    and never asks about repos."""
    with patch("click.confirm", side_effect=[False]):
        result = prompt_for_backend_submission(_scenario(code))
    assert result == {
        "allow_backend_submission": False,
        "backend_submission_repos": [],
    }


@pytest.mark.parametrize("code", ["A", "B", "C"])
def test_accept_with_ncbi_only(code):
    """Operator says yes to the toggle, yes to NCBI, no to ENA."""
    with patch("click.confirm", side_effect=[True, True, False]):
        result = prompt_for_backend_submission(_scenario(code))
    assert result == {
        "allow_backend_submission": True,
        "backend_submission_repos": ["ncbi"],
    }


def test_accept_with_both_repos():
    with patch("click.confirm", side_effect=[True, True, True]):
        result = prompt_for_backend_submission(_scenario("B"))
    assert result == {
        "allow_backend_submission": True,
        "backend_submission_repos": ["ncbi", "ena"],
    }


def test_accept_with_ena_only():
    with patch("click.confirm", side_effect=[True, False, True]):
        result = prompt_for_backend_submission(_scenario("B"))
    assert result == {
        "allow_backend_submission": True,
        "backend_submission_repos": ["ena"],
    }


def test_accept_main_but_decline_all_repos_falls_back_to_disabled():
    """The wizard should not produce ``allow=True`` with empty repos —
    that's an unusable state. Falls back to disabled and emits a stderr
    note."""
    with patch("click.confirm", side_effect=[True, False, False]):
        result = prompt_for_backend_submission(_scenario("B"))
    assert result == {
        "allow_backend_submission": False,
        "backend_submission_repos": [],
    }


# ── Closing reminder ─────────────────────────────────────────────────


def test_credential_reminder_lists_ncbi_keys(capsys):
    with patch("click.confirm", side_effect=[True, True, False]):
        prompt_for_backend_submission(_scenario("B"))
    captured = capsys.readouterr()
    assert "JACKPOT_CRED_NCBI_SUBMISSION_USERNAME" in captured.out
    assert "JACKPOT_CRED_NCBI_SUBMISSION_PASSWORD" in captured.out
    # ENA wasn't enabled — its keys should not be mentioned in the reminder.
    assert "JACKPOT_CRED_ENA_WEBIN_USERNAME" not in captured.out


def test_credential_reminder_lists_ena_keys_when_enabled(capsys):
    with patch("click.confirm", side_effect=[True, False, True]):
        prompt_for_backend_submission(_scenario("B"))
    captured = capsys.readouterr()
    assert "JACKPOT_CRED_ENA_WEBIN_USERNAME" in captured.out
    assert "JACKPOT_CRED_ENA_WEBIN_PASSWORD" in captured.out
    assert "JACKPOT_CRED_NCBI" not in captured.out
