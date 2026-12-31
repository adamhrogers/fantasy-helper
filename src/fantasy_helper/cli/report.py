"""`fh report open`: read a saved report back and show it as a local page, drawn the way the phone
app shows it (the day's first game at the top of a daily report, each card's bullets). Works
against whichever database DATABASE_URL names, so `scripts/fh-prod.sh report open` shows what the
scheduled jobs built in the cloud (ADR 0026)."""

import webbrowser
from datetime import date
from enum import StrEnum
from typing import Annotated
from uuid import UUID

import typer
from sqlalchemy import text

from fantasy_helper.adapters._http import make_client
from fantasy_helper.cli import scoreboard_text
from fantasy_helper.cli._common import fail, transaction, write_report_page
from fantasy_helper.config import get_settings
from fantasy_helper.domain.ports import SystemClock
from fantasy_helper.domain.recommendations import MIN_GRADED_CALLS
from fantasy_helper.domain.reports import ReportKind
from fantasy_helper.evaluation import grader, metrics, scoreboard_data
from fantasy_helper.pipeline.app_check import check_app
from fantasy_helper.storage.repositories import leagues, reports, users

app = typer.Typer(help="Show reports saved in the database.", no_args_is_help=True)


class OpenKind(StrEnum):
    DAILY = "daily"
    WEEKLY = "weekly"


@app.command("open")
def open_saved(
    kind: Annotated[OpenKind, typer.Argument(help="daily or weekly")] = OpenKind.DAILY,
    for_date: Annotated[
        str | None, typer.Option("--date", help="YYYY-MM-DD. Default: the latest saved.")
    ] = None,
    print_only: Annotated[
        bool, typer.Option("--print-only", help="Write the page and print its path; no browser.")
    ] = False,
) -> None:
    """Open the latest saved daily or weekly report in your browser."""
    settings = get_settings()
    if settings.database_url is None:
        raise fail("DATABASE_URL is not set (see .env.example)")
    try:
        day = date.fromisoformat(for_date) if for_date else None
    except ValueError as exc:
        raise fail(f"--date must look like 2026-11-15, not {for_date!r}") from exc
    with transaction(settings.database_url.get_secret_value()) as session:
        owner = users.get_owner(session)
        if owner is None:
            raise fail("no user yet: run `fh league add` first")
        saved = reports.for_phone(session, owner.id, ReportKind(kind.value), day)
        found, games = saved.reports, saved.games
        names = {str(lg.id): lg.name for lg in leagues.list_for_user(session, owner.id)}
    if not found:
        when = f"for {day}" if day else "yet"
        raise fail(f"no saved {kind.value} reports {when}. The scheduled run builds them.")
    # The local file name says it came from the database, so it never overwrites a page
    # `fh run daily --open` built on this laptop.
    path = write_report_page(
        found,
        names,
        settings.data_dir,
        f"{kind.value}-saved",
        f"{kind.value.title()} report",
        for_date=found[0].for_date,
        games=games,
        time_zone=owner.timezone,
    )
    assert path is not None  # noqa: S101 (found is not empty)
    cards = sum(len(r.cards) for r in found)
    typer.echo(f"{len(found)} reports, {cards} cards, for {found[0].for_date}: {path}")
    if not print_only:
        webbrowser.open(path.resolve().as_uri())


@app.command("check")
def check(
    for_date: Annotated[
        str | None, typer.Option("--date", help="YYYY-MM-DD. Default: the latest saved.")
    ] = None,
) -> None:
    """Check the saved daily reports as the app gets them: does everyone who played have a usual
    range, and is every photo there? Free and read-only. Exits 1 when something is missing."""
    settings = get_settings()
    if settings.database_url is None:
        raise fail("DATABASE_URL is not set (see .env.example)")
    url = settings.database_url.get_secret_value()
    try:
        day = date.fromisoformat(for_date) if for_date else None
    except ValueError as exc:
        raise fail(f"--date must look like 2026-11-15, not {for_date!r}") from exc
    with transaction(url) as session:
        owner = users.get_owner(session)
        if owner is None:
            raise fail("no user yet: run `fh league add` first")
        user_id = owner.id
    found = check_app(lambda: transaction(url), make_client, user_id=user_id, for_date=day)
    if found.broke is None and found.leagues == 0:
        raise fail("no saved daily report to check")
    typer.echo(found.detail())
    for title, names in (("No usual range", found.no_range), ("No photo", found.no_photo)):
        if names:
            typer.echo(f"{title}: {', '.join(names)}")
    if found.problems() or found.no_photo:
        raise typer.Exit(code=1)


LIMITS = (
    "Limits (ADR 0041):",
    "- These are not official grades: results can change when box scores are corrected.",
    '- Lock or pass uses the forecasts from when the call was made. After you tap "I locked", '
    "that player gets no more calls that week, so your taps affect which calls exist. Each score "
    "is for one decision, not a season.",
    "- Streaming assumes you made the earlier moves and lineups stayed as projected. Moves can "
    "overlap, so don't add up their lifts as points gained.",
    "- It's a small sample from one user's leagues. It can't show the app works for anyone else.",
    "- Players merged later: saved calls keep the old ID, so a result that needs that player's "
    "box scores can't be graded. If a merge falls between two saved streaming calls for the same "
    "add, the old and new IDs count as separate headline calls, because IDs are never guessed to "
    "be the same player.",
    "- If your saved team ID changes later, odds could be scored for the wrong team, because the "
    "call doesn't save the team ID.",
)

TITLES = {
    "lock_or_pass": "Lock or pass",
    "stream": "Streaming",
    "matchup_odds": "Matchup odds",
}


def incomplete_rule() -> str:
    """What "Incomplete" means (ADR 0041, The summary)."""
    return (
        f"Incomplete means too few headline calls have a scored lift in the main result. Lock or "
        f"pass and streaming need {MIN_GRADED_CALLS} whose choices differ, from at least "
        f"{metrics.MIN_LEAGUE_WEEKS} league-weeks. Odds need {MIN_GRADED_CALLS} with a scored lift "
        f"(each is its own league-week)."
    )


def _incomplete_flag(s: metrics.TypeSummary) -> str:
    if s.call_type.value == "matchup_odds":
        have = f"has {s.main.average_all.n} calls with a scored lift"
        need = f"needs {MIN_GRADED_CALLS}"
    else:
        d = s.main.average_differ
        n, weeks = (d.n, d.league_weeks) if d else (0, 0)
        have = f"has {n} differing calls with a scored lift, from {weeks} league-weeks"
        need = f"needs {MIN_GRADED_CALLS}, from at least {metrics.MIN_LEAGUE_WEEKS} league-weeks"
    return f"  INCOMPLETE ({need}; {have}). The numbers are shown anyway."


def _num(value: float | None, digits: int = 2) -> str:
    return "none" if value is None else f"{value:+.{digits}f}"


def _plain(value: float | None, digits: int = 3) -> str:
    return "none" if value is None else f"{value:.{digits}f}"


def _counts(label: str, counts: metrics.Counts) -> str:
    cant = sum(counts.cant.values())
    why = ", ".join(f"{reason} {n}" for reason, n in counts.cant.items())
    return (
        f"  {label}: scored {counts.scored} ({counts.league_weeks} league-weeks), "
        f"waiting {counts.waiting}, can't be graded {cant}" + (f" ({why})" if why else "")
    )


def _average(label: str, avg: metrics.Average, *, interval: bool = True) -> str:
    if avg.value is None:
        return f"  {label}: none"
    text_ = f"  {label}: {_num(avg.value)} over {avg.n} calls, {avg.league_weeks} league-weeks"
    if not interval:
        return text_
    if avg.interval:
        low, high = avg.interval
        return f"{text_}, 95% interval {low:+.2f} to {high:+.2f} (a rough guide)"
    return f"{text_}, no interval (needs {metrics.MIN_LEAGUE_WEEKS} league-weeks)"


def _brier(side: metrics.Side) -> list[str]:
    b = side.brier
    lines = [f"  Brier score: {_plain(b.value)} over {b.n} scored confidence results"]
    if b.buckets:
        for bucket in b.buckets:
            what = (
                f"average confidence {bucket.mean_confidence:.3f}, average y {bucket.mean_y:.3f}"
                if bucket.mean_confidence is not None and bucket.mean_y is not None
                else ""
            )
            lines.append(f"    {bucket.low:.1f} to {bucket.high:.1f}: {bucket.n} {what}".rstrip())
    return lines


def _summary_lines(s: metrics.TypeSummary) -> list[str]:
    odds = s.call_type.value == "matchup_odds"
    lines = [
        f"{TITLES[s.call_type.value].upper()}",
        f"  headline calls {s.headline}, repeats {s.repeats}",
    ]
    lines += [_counts("lift", s.main.lift), _counts("confidence", s.main.confidence)]
    if not odds:
        share = f"{s.differ_count / s.differ_known:.0%}" if s.differ_known else "none"
        lines.append(
            f"  choices differ: {s.differ_count} of {s.differ_known} closed calls with both "
            f"choices known ({share})"
        )
        if s.main.average_differ is not None:
            lines.append(_average("average lift when the choices differ", s.main.average_differ))
        lines.append(_average("average lift over every call with scored lift", s.main.average_all))
        lines.append(f"    differing calls whose lift isn't scored: {s.main.differ_ungraded}")
    else:
        lines.append(_average("average lift", s.main.average_all))
    lines += _brier(s.main)
    if s.incomplete:
        lines.append(_incomplete_flag(s))
    if s.second is not None:
        lines.append(
            "  with each missing box score counted as a sat-out game (48 hours after close):"
        )
        lines += [_counts("lift", s.second.lift), _counts("confidence", s.second.confidence)]
        mark = "  INCONCLUSIVE (sign differs from the main result)"
        if s.second.average_differ is not None:
            line = _average(
                "average lift when the choices differ", s.second.average_differ, interval=False
            )
            lines.append(line + (mark if s.inconclusive_differ else ""))
        line = _average(
            "average lift over every call with scored lift", s.second.average_all, interval=False
        )
        lines.append(line + (mark if s.inconclusive_all else ""))
        lines.append(f"    differing calls whose lift isn't scored: {s.second.differ_ungraded}")
        lines.append(
            f"  Brier score, second result: {_plain(s.second.brier.value)} over {s.second.brier.n}"
        )
    if s.replay_mismatches:
        lines.append(
            f"  WARNING: {s.replay_mismatches} calls where the replayed value of waiting is more "
            "than 0.05 from the saved one; those can't be trusted to match the engine's rule"
        )
    if s.wrong_periods:
        lines.append(
            f"  WARNING: {s.wrong_periods} odds calls whose matchup has wrong scoring periods; "
            "the forecast may have used the wrong matchup too"
        )
    return lines


def _result(r: metrics.Result, labels: tuple[str, str] | None = None) -> str:
    if r.status is metrics.Status.SCORED:
        if r.engine is None or labels is None:
            return f"scored {r.value:.3f}"
        return f"scored {r.value:.3f} ({labels[0]} {r.engine:.2f} vs {labels[1]} {r.other:.2f})"
    return f"{r.status.value}: {r.reason.value}" if r.reason else r.status.value


def _moves(moves: tuple[tuple[str, UUID], ...], names: dict[UUID, str]) -> str:
    return ", ".join(f"{a} {names.get(p, str(p)[:8])}" for a, p in moves) or "none"


def _labels(
    call_type: str, engine_action: str | None = None
) -> tuple[tuple[str, str], tuple[str, str]] | None:
    """What the two points figures are, for the lift and the confidence result. Lift stores the
    engine's choice first, so a PASS call puts the replayed waiting first. Confidence always
    stores the current game, then the replayed waiting."""
    if call_type == "lock_or_pass":
        pair = ("current game", "replayed waiting")
        return (pair[::-1] if engine_action == "pass" else pair), pair
    if call_type == "stream":
        return ("engine-only days", "baseline-only days"), ("engine-only days", "no-move-only days")
    return None


def _odds_lines(g: metrics.CallGrade, matchup: metrics.Matchup | None) -> list[str]:
    if matchup is None:
        shown = "official winner: not shown (no single matchup for this week was found)"
    else:
        won = "none yet" if matchup.winner is None else matchup.winner
        shown = f"official winner: {won}, my side {matchup.my_side}"
    return [
        f"  {shown}; saved chance to win {g.call.confidence}",
        f"  lift: {_result(g.lift)} | confidence event (a win): {_result(g.confidence)}",
    ]


def _call_lines(report: grader.GradeReport) -> list[str]:
    lines = ["", "HEADLINE CALLS"]
    for g in report.grades:
        league = report.leagues[g.call.league_id].name
        lines += [
            f"{g.call.call_type} | {league} | week {g.week} | {g.call.key}",
            f"  engine: {_moves(g.engine_moves, report.names)}; baseline: "
            f"{_moves(g.baseline_moves, report.names)}; confidence {g.call.confidence}",
        ]
        labels = _labels(g.call.call_type, metrics.first_action(g.call.claim))
        if labels is None:
            lines += _odds_lines(g, report.matchups.get(g.call.id))
            continue
        lines.append(
            f"  lift: {_result(g.lift, labels[0])} | confidence event: "
            f"{_result(g.confidence, labels[1])}"
        )
        if (g.lift_all, g.confidence_all) != (g.lift, g.confidence):
            lines.append(
                f"  missing rows as 0: lift {_result(g.lift_all, labels[0])} | "
                f"confidence event {_result(g.confidence_all, labels[1])}"
            )
    return lines


@app.command("grades")
def grades(
    calls: Annotated[
        bool,
        typer.Option(
            "--calls", help="Also list every add, take and headline call, to check by hand."
        ),
    ] = False,
) -> None:
    """The scoreboard: your adds, Carter's and the numbers', and your takes (ADR 0075). Then the
    engine's saved calls against their simple baselines. Read-only, free, nothing saved."""
    settings = get_settings()
    if settings.database_url is None:
        raise fail("DATABASE_URL is not set (see .env.example)")
    now = SystemClock().now()  # read once: every call is judged against the same moment
    with transaction(settings.database_url.get_secret_value()) as session:
        # Must be the transaction's first statement: Postgres then refuses any write in it.
        session.execute(text("SET TRANSACTION READ ONLY"))
        owner = users.get_owner(session)
        if owner is None:
            raise fail("no user yet: run `fh league add` first")
        report = grader.grade_calls(session, owner.id, now)
        board = scoreboard_data.load(session, owner.id, now)
    for board_line in scoreboard_text.lines(board, now, every=calls):
        typer.echo(board_line)
    typer.echo("")
    typer.echo(f"Engine call grades as of {now:%Y-%m-%d %H:%M} UTC. Read-only: nothing is saved.")
    typer.echo(incomplete_rule())
    for summary in report.summaries:
        typer.echo("")
        for line in _summary_lines(summary):
            typer.echo(line)
    if calls:
        for line in _call_lines(report):
            typer.echo(line)
    typer.echo("")
    for line in LIMITS:
        typer.echo(line)
