"""The AI's attempt log (M4 A6, ADR 0047): one record per model attempt, saved right after it
ends and never edited. It is where spending across reruns is counted and where an accepted
draft is kept, so a rerun of the same inputs reuses it instead of paying again.

It lives in `domain` because `brain` produces attempts, `storage` saves them and `cli` totals
them, and `brain` can't import `storage`.
"""

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Self
from uuid import UUID

from pydantic import Field, model_validator

from fantasy_helper.domain._base import DomainModel, UtcDatetime, new_id
from fantasy_helper.domain.drafts import Confidence, ReportDraft
from fantasy_helper.domain.facts import SheetKind

ACCEPTED_OUTCOME = "ok"
"""The gateway outcome of an attempt whose answer was used. Only such an attempt keeps a draft."""

CONFIDENCE_VALUES: dict[Confidence, float] = {
    Confidence.LOW: 0.55,
    Confidence.MEDIUM: 0.70,
    Confidence.HIGH: 0.85,
}
"""The number saved in the registry for each confidence word (ADR 0046). The writer only ever
picks a word; code turns it into the number the grader checks."""


class AttemptPurpose(StrEnum):
    REPORT = "report"  # a scheduled report run
    PREVIEW = "preview"  # `fh brain preview`, run by hand: never saves a report or a call
    PICK = "pick"  # the scheduled run's own add of the day (ADR 0067)
    CHAT = "chat"  # a message in the chat, with a limit of its own (ADR 0071)


class BrainAttemptRecord(DomainModel):
    id: UUID = Field(default_factory=new_id)
    created_at: UtcDatetime
    app_run_id: UUID  # the app run (`runs.id` for a report; a preview's own id; a chat turn's)
    league_id: UUID
    purpose: AttemptPurpose
    report_kind: SheetKind | None  # None: a chat, which has no report and no sheet
    report_date: date  # the report's date (Eastern), which reruns share; a chat's day
    fact_sheet_id: UUID | None
    sheet_hash: str = Field(min_length=1)
    attempt_number: int = Field(ge=1)  # within its app run and league
    setup: str = Field(min_length=1)
    model: str = Field(min_length=1)
    effort: str = Field(min_length=1)
    prompt_version: str = Field(min_length=1)
    trace_id: UUID
    request_id: str | None = None
    outcome: str = Field(min_length=1)  # the gateway's outcome, as its value
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    cache_read_tokens: int | None = Field(default=None, ge=0)
    cache_write_5m_tokens: int | None = Field(default=None, ge=0)
    cache_write_1h_tokens: int | None = Field(default=None, ge=0)
    cost_usd: Decimal = Field(ge=0)
    cost_is_estimate: bool
    draft: ReportDraft | None = None  # only an accepted draft
    # Both None on attempts saved before migration 0012 (ADR 0055).
    rules_version: str | None = Field(default=None, min_length=1)  # the guardrails in force
    # Guardrail problems by kind, never their text: {} passed, None means nothing was checked.
    rejections: dict[str, int] | None = None

    @model_validator(mode="after")
    def _only_a_chat_has_no_sheet(self) -> Self:
        chat = self.purpose is AttemptPurpose.CHAT
        if (self.report_kind is None, self.fact_sheet_id is None) != (chat, chat):
            raise ValueError("every attempt but a chat's names its report and its sheet")
        return self

    @model_validator(mode="after")
    def _draft_only_when_accepted(self) -> Self:
        if self.draft is not None and self.outcome != ACCEPTED_OUTCOME:
            raise ValueError("only an accepted attempt keeps its draft")
        if self.rejections is not None and self.outcome != ACCEPTED_OUTCOME:
            raise ValueError("only an answer that was checked has rejections")
        if self.draft is not None and self.rejections:
            raise ValueError("a rejected draft is never kept")
        return self


class AttemptResult(DomainModel):
    """How one attempt ended, without its draft or cost: what the rewrite rates count
    (ADR 0055)."""

    created_at: UtcDatetime
    app_run_id: UUID
    league_id: UUID
    report_date: date
    setup: str
    model: str
    effort: str
    prompt_version: str
    rules_version: str | None
    outcome: str
    accepted: bool  # its draft passed the guardrails and was kept
    rejections: dict[str, int] | None


class AttemptMatch(DomainModel):
    """Everything a saved draft must share with a new run for that run to reuse it for free
    (ADR 0047). Anything left out here would let a rerun reuse a draft written for something
    else."""

    league_id: UUID
    report_kind: SheetKind
    report_date: date
    fact_sheet_id: UUID
    sheet_hash: str = Field(min_length=1)
    setup: str = Field(min_length=1)
    model: str = Field(min_length=1)
    effort: str = Field(min_length=1)
    prompt_version: str = Field(min_length=1)
