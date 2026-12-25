"""How often Claude's drafts are rejected, and when that is worth a warning (ADR 0055)."""

import hashlib
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from fantasy_helper.brain import guardrails
from fantasy_helper.cli.report_rewrites import rewrite_lines
from fantasy_helper.domain.brain_attempts import AttemptResult, BrainAttemptRecord
from fantasy_helper.evaluation.rewrites import (
    DraftedReport,
    Version,
    alerts,
    current_window,
    drafted_reports,
    rates,
    reason_counts,
    week_line,
)

MONDAY = date(2027, 1, 4)
V1 = Version("baseline", "model-x", "medium", "writer-draft-2", "guardrails-1")
V2 = Version("baseline", "model-x", "medium", "writer-draft-2", "guardrails-2")
LEAGUES = [UUID(int=n) for n in (1, 2, 3)]


def test_a_change_to_the_guardrails_is_a_decision_about_their_version() -> None:
    """If this fails you changed guardrails.py. Could a draft now pass or fail that didn't before?
    Then give RULES_VERSION the next number, so the rewrite rates start again (ADR 0055). Either
    way, put the new hash here."""
    source = Path(guardrails.__file__).read_bytes()
    assert (guardrails.RULES_VERSION, hashlib.sha256(source).hexdigest()) == (
        "guardrails-2",
        "f56c7836438be1709b377c1d135f5f0cde443568df77ece489c8783e12035a00",
    )


def result(run: UUID, league: UUID = LEAGUES[0], **changes: Any) -> AttemptResult:
    fields: dict[str, Any] = {
        "created_at": datetime(2027, 1, 4, 12, tzinfo=UTC), "app_run_id": run,
        "league_id": league, "report_date": MONDAY, "setup": "baseline", "model": "model-x",
        "effort": "medium", "prompt_version": "writer-draft-2", "rules_version": "guardrails-1",
        "outcome": "ok", "accepted": True, "rejections": {},
    }  # fmt: skip
    return AttemptResult.model_validate(fields | changes)


BAD: dict[str, Any] = {"accepted": False, "rejections": {"binding": 4}}
DOWN: dict[str, Any] = {"accepted": False, "rejections": None, "outcome": "server_error"}


@pytest.mark.parametrize(
    ("attempts", "rewritten", "fell_back", "reasons"),
    [
        ([{}], False, False, set()),
        ([BAD, {}], True, False, {"binding"}),
        ([BAD, BAD | {"rejections": {"lock": 1}}], True, True, {"binding", "lock"}),
        ([DOWN, {}], False, False, set()),  # a retry after an outage isn't a rewrite
        ([DOWN, BAD, {}], True, False, {"binding"}),
        ([DOWN, DOWN], False, True, set()),
        ([BAD, DOWN], True, True, {"binding"}),
        ([BAD | {"rejections": None}, {}], True, False, set()),  # before reasons were saved
    ],
)
def test_what_counts_as_rewritten_and_as_falling_back(
    attempts: list[dict[str, Any]], rewritten: bool, fell_back: bool, reasons: set[str]
) -> None:
    run = uuid4()
    (report,) = drafted_reports([result(run, **a) for a in attempts])
    assert (report.rewritten, report.fell_back) == (rewritten, fell_back)
    assert set(report.reasons) == reasons
    assert report.version == V1


def test_leagues_and_runs_are_separate_reports() -> None:
    one, two = uuid4(), uuid4()
    found = drafted_reports(
        [result(one), result(one, LEAGUES[1], **BAD), result(one, LEAGUES[1]), result(two)]
    )
    assert [(r.run_id, r.league_id) for r in found] == [
        (one, LEAGUES[0]), (one, LEAGUES[1]), (two, LEAGUES[0]),
    ]  # fmt: skip


def mornings(*rewritten: int, fell_back: int = 0, version: Version = V1) -> list[DraftedReport]:
    """One run of three leagues per number, with that many of them rewritten."""
    out = []
    for n, bad in enumerate(rewritten):
        run = uuid4()
        out += [
            DraftedReport(run, league, MONDAY + timedelta(days=n), version, k < bad,
                          k < fell_back, frozenset({"binding"} if k < bad else ()))
            for k, league in enumerate(LEAGUES)
        ]  # fmt: skip
    return out


def warned(reports: list[DraftedReport]) -> list[str]:
    return alerts(reports, reports[-1].run_id)


def test_the_rewrite_warning_comes_at_eleven_of_twenty_one() -> None:
    assert warned(mornings(2, 2, 2, 1, 1, 1, 1)) == []  # 10
    (text,) = warned(mornings(2, 2, 2, 1, 1, 1, 2))  # 11
    assert "rejected in 11 of its last 21 reports (the limit is 11)" in text
    assert "Most common reasons: binding 11" in text


def test_only_the_newest_twenty_one_reports_count() -> None:
    old = mornings(3, 3, 3)
    assert warned(old + mornings(0, 0, 0, 0, 0, 0, 0)) == []
    assert rates(current_window(old + mornings(0, 0, 0, 0, 0, 1))).reports == 21


def test_a_rate_that_stays_high_or_hovers_warns_once() -> None:
    high = mornings(3, 3, 3, 3)
    assert len(warned(high)) == 1  # 12 of 12: no need to wait for the window to fill
    assert warned(high + mornings(3)) == []
    # 11, then 10, then 11 again a morning later
    hover = mornings(2, 1, 2, 2, 1, 2, 1)
    assert len(warned(hover)) == 1
    dip = hover + mornings(1)
    assert rates(current_window(dip)).rewritten == 10
    back = dip + mornings(2)
    assert rates(current_window(back)).rewritten == 11
    assert warned(back) == []


def test_the_monday_reminder_repeats_a_warning_only_while_the_rate_is_high() -> None:
    high = mornings(3, 3, 3, 3, 3)
    assert len(alerts(high, high[-1].run_id, remind=True)) == 1
    fine = mornings(1, 1, 1)
    assert alerts(fine, fine[-1].run_id, remind=True) == []


def test_it_warns_again_after_a_real_recovery() -> None:
    recovered = mornings(3, 3, 3, 3) + mornings(*[0] * 14)
    assert warned(recovered) == []
    assert len(warned(recovered + mornings(3, 3, 3, 3))) == 1


def test_three_fallbacks_warn_on_their_own() -> None:
    assert warned(mornings(0, 0) + mornings(0, 0, fell_back=1)) == []
    (text,) = warned(mornings(0, 0) + mornings(0, 0, 0, fell_back=1))
    assert "weren't used in 3 of its last 15 reports" in text


def test_a_change_of_version_starts_the_count_again() -> None:
    before = mornings(3, 3, 3)
    assert warned(before + mornings(2, version=V2)) == []
    assert rates(current_window(before + mornings(2, version=V2))).reports == 3


def test_a_run_that_drafted_nothing_never_warns() -> None:
    assert alerts(mornings(3, 3, 3, 3), uuid4()) == []
    assert alerts([], uuid4()) == []


def test_the_monday_line_covers_seven_report_dates() -> None:
    reports = mornings(3, 1, 1, 1, 1, 1, 1, 0, fell_back=1)  # Monday to the next Monday
    today = MONDAY + timedelta(days=7)
    assert week_line(reports, today) == (
        "Last 7 days: 6 of 21 reports rewritten, 7 fell back."  # the first Monday is out
    )
    assert "no reports" in week_line(reports, today + timedelta(days=30))


def test_reasons_count_reports_most_common_first() -> None:
    run = uuid4()
    both: dict[str, Any] = {"accepted": False, "rejections": {"lock": 9, "binding": 1}}
    found = drafted_reports([result(run, **both), result(run), result(uuid4(), **BAD)])
    assert reason_counts(found) == [("binding", 2), ("lock", 1)]


def test_the_command_breaks_the_weeks_down() -> None:
    reports = mornings(*[1] * 8)
    names = {LEAGUES[0]: "First", LEAGUES[1]: "Second"}
    today = MONDAY + timedelta(days=7)
    lines = rewrite_lines(reports, names, today=today, weeks=2)
    assert "  rewritten 7 of 21 (33%), alert at 11" in lines
    assert lines.index("  week of 2027-01-11: rewritten 1 of 3 (33%), fell back 0 of 3 (0%)") < (
        lines.index("  week of 2027-01-04: rewritten 7 of 21 (33%), fell back 0 of 21 (0%)")
    )
    assert "  First: rewritten 8 of 8 (100%), fell back 0 of 8 (0%)" in lines
    assert "  binding: 8" in lines
    assert not any(
        "2027-01-04: re" in x for x in rewrite_lines(reports, names, today=today, weeks=1)
    )
    assert rewrite_lines([], names, today=today, weeks=1) == [
        "Claude hasn't drafted a daily report in this database yet."
    ]


def test_only_a_checked_answer_has_rejections_and_a_kept_draft_has_none() -> None:
    fields: dict[str, Any] = {
        "created_at": datetime(2027, 1, 4, 12, tzinfo=UTC), "app_run_id": uuid4(),
        "league_id": uuid4(), "purpose": "report", "report_kind": "daily", "report_date": MONDAY,
        "fact_sheet_id": uuid4(), "sheet_hash": "h", "attempt_number": 1, "setup": "s",
        "model": "m", "effort": "low", "prompt_version": "p", "trace_id": uuid4(),
        "cost_usd": "0", "cost_is_estimate": False,
    }  # fmt: skip
    with pytest.raises(ValidationError, match="was checked"):
        BrainAttemptRecord.model_validate(fields | {"outcome": "timeout", "rejections": {}})
    kept = {"summary": "x", "items": [], "moves": []}
    with pytest.raises(ValidationError):
        BrainAttemptRecord.model_validate(
            fields | {"outcome": "ok", "rejections": {"lock": 1}, "draft": kept}
        )
