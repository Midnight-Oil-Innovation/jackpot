"""Contig screening for sequences of concern — one row per (run, sample).

``outcome`` is FLAGGED (a window raised a flag or warning), NO_FLAGS (every
stage ran over every contig and none did) or INCOMPLETE (not every stage ran
over every contig, so nothing can be said). ``complete`` is the second half of
that: NO_FLAGS is only ever stored with ``complete`` true.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ScreeningResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sample_id: str = Field(..., description="JACKPOT sample identifier.")
    outcome: Literal["FLAGGED", "NO_FLAGS", "INCOMPLETE"]
    complete: bool = Field(..., description="Every stage ran over every base of every contig.")
    reason: str | None = Field(None, description="Why the screen is incomplete.")
    windows_screened: int = Field(0, ge=0, description="Windows commec reported on.")
    windows_flagged: int = Field(0, ge=0, description="Windows with a flag or warning.")
    stages: dict[str, dict[str, int]] = Field(
        default_factory=dict,
        description="Per stage, how many windows ended in each status.",
    )
    flags: list[dict[str, Any]] = Field(
        default_factory=list,
        description="Every window that did not simply pass, with its hits.",
    )
    database_revisions: dict[str, str] | None = None
    tool_name: str = Field(..., description="Screening tool (commec).")
    tool_version: str | None = None

    @model_validator(mode="after")
    def _a_clear_screen_is_a_complete_one(self) -> ScreeningResult:
        if self.outcome == "NO_FLAGS" and not self.complete:
            raise ValueError("NO_FLAGS requires a complete screen")
        if self.outcome == "INCOMPLETE" and not self.reason:
            raise ValueError("INCOMPLETE requires a reason")
        return self
