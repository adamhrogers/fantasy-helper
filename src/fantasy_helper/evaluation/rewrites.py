"""How often Claude's drafts for the daily report are rejected (ADR 0055). Pure functions over the
attempt log: no database, no clock.

A **drafted report** is one league in one run where Claude was called. It was **rewritten** when
the first draft that got checked failed the guardrails, and it **fell back** when no draft was
accepted, so the engine's report stood. Both rates are counted over the newest `WINDOW` drafted
reports since the guardrails, setup, prompt, model or effort last changed: a rate that mixes two
versions describes neither.

A league Claude was never called for saves no attempt, so it isn't counted here: no key, the
spending limit, or a trace or a save that failed for the league before it, which stops the calls
for the rest. Neither is a draft that passed but couldn't be used, such as after tip-off. The run
warns about each of those itself.
"""

from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from uuid import UUID

from fantasy_helper.domain.brain_attempts import ACCEPTED_OUTCOME, AttemptResult

WINDOW = 21  # about a week of three leagues
REWRITE_LIMIT = 11
FALLBACK_LIMIT = 3
QUIET_RUNS = 7  # a rate hovering at its limit warns again only after this many runs under it


@dataclass(frozen=True)
class Version:
    """What wrote and judged a draft."""

    setup: str
    model: str
    effort: str
    prompt: str
    rules: str | None  # None: saved before the rules were recorded


@dataclass(frozen=True)
class DraftedReport:
    run_id: UUID
    league_id: UUID
    day: date  # the report's date
    version: Version
    rewritten: bool
    fell_back: bool
    reasons: frozenset[str]  # every kind of problem its drafts had


@dataclass(frozen=True)
class Rates:
    reports: int
    rewritten: int
    fell_back: int


def drafted_reports(results: Iterable[AttemptResult]) -> list[DraftedReport]:
    """The attempts, oldest first, as one entry per league and run, oldest first."""
    grouped: dict[tuple[UUID, UUID], list[AttemptResult]] = {}
    for one in results:
        grouped.setdefault((one.app_run_id, one.league_id), []).append(one)
    out = []
    for (run_id, league_id), attempts in grouped.items():
        first = attempts[0]
        checked = [a for a in attempts if a.outcome == ACCEPTED_OUTCOME]
        out.append(
            DraftedReport(
                run_id=run_id,
                league_id=league_id,
                day=first.report_date,
                version=Version(
                    first.setup, first.model, first.effort, first.prompt_version,
                    first.rules_version,
                ),
                rewritten=bool(checked) and not checked[0].accepted,
                fell_back=not any(a.accepted for a in attempts),
                reasons=frozenset(kind for a in checked for kind in a.rejections or {}),
            )
        )  # fmt: skip
    return out


def rates(reports: Sequence[DraftedReport]) -> Rates:
    return Rates(
        reports=len(reports),
        rewritten=sum(r.rewritten for r in reports),
        fell_back=sum(r.fell_back for r in reports),
    )


def reason_counts(reports: Iterable[DraftedReport]) -> list[tuple[str, int]]:
    """How many reports had each kind of problem, most common first."""
    counted = Counter(kind for r in reports for kind in r.reasons)
    return sorted(counted.items(), key=lambda pair: (-pair[1], pair[0]))


def since_last_change(reports: Sequence[DraftedReport]) -> Sequence[DraftedReport]:
    start = len(reports)
    while start and reports[start - 1].version == reports[-1].version:
        start -= 1
    return reports[start:]


def current_window(reports: Sequence[DraftedReport]) -> Sequence[DraftedReport]:
    return since_last_change(reports)[-WINDOW:]


def alerts(reports: Sequence[DraftedReport], run_id: UUID, *, remind: bool = False) -> list[str]:
    """The warnings for the run `run_id`: one for each rate that has just reached its limit, or
    that is still there when `remind` is set. Nothing records that a warning was sent, so the
    weekly reminder is what catches one that got lost. None when the run drafted nothing, so a
    rerun that reused its drafts can't repeat one."""
    if not reports or reports[-1].run_id != run_id:
        return []
    current = since_last_change(reports)
    window = current[-WINDOW:]
    now = rates(window)
    out = []
    if now.rewritten >= REWRITE_LIMIT and (
        remind or _just_reached(current, lambda r: r.rewritten >= REWRITE_LIMIT)
    ):
        why = ", ".join(f"{kind} {n}" for kind, n in reason_counts(window)[:3])
        out.append(
            f"Claude's first draft was rejected in {now.rewritten} of its last {now.reports} "
            f"reports (the limit is {REWRITE_LIMIT})"
            + (f". Most common reasons: {why}" if why else "")
        )
    if now.fell_back >= FALLBACK_LIMIT and (
        remind or _just_reached(current, lambda r: r.fell_back >= FALLBACK_LIMIT)
    ):
        out.append(
            f"Claude's words weren't used in {now.fell_back} of its last {now.reports} reports "
            f"(the limit is {FALLBACK_LIMIT})"
        )
    return out


def _just_reached(current: Sequence[DraftedReport], over: Callable[[Rates], bool]) -> bool:
    """Over the limit after the newest run, and not after any of the `QUIET_RUNS` before it."""
    ends = [
        n for n in range(1, len(current) + 1)
        if n == len(current) or current[n].run_id != current[n - 1].run_id
    ]  # fmt: skip
    *before, now = [over(rates(current[max(0, n - WINDOW) : n])) for n in ends[-QUIET_RUNS - 1 :]]
    return now and not any(before)


def week_line(reports: Sequence[DraftedReport], today: date) -> str:
    """The seven report dates ending today, in one line, whatever versions they had."""
    week = rates([r for r in reports if today - timedelta(days=7) < r.day <= today])
    if not week.reports:
        return "Last 7 days: Claude drafted no reports."
    return (
        f"Last 7 days: {week.rewritten} of {week.reports} reports rewritten, "
        f"{week.fell_back} fell back."
    )
