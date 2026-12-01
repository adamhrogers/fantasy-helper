"""`fh brain`: the Claude gateway and the guarded writer (ADR 0038, M4 A2 and A3).

`check`, `draft` and `preview` make traced, cost-limited calls to Claude. They ask before they
send anything, and the answer to that question defaults to no. Run them in your own Terminal: they
cost real money. `check` and `draft` use made-up data; `preview` reads a saved weekly sheet in a
read-only transaction. None of them writes to the database or sends anything to your phone.

`bad-drafts` is free: it runs the guardrails on hand-written drafts, with no model and no database.
"""

import uuid
from collections.abc import Callable
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

import typer

from fantasy_helper.brain.bad_drafts import run_examples
from fantasy_helper.brain.briefing import brief, number
from fantasy_helper.brain.budget import Budget
from fantasy_helper.brain.check import check_request
from fantasy_helper.brain.draft import first_request, made_up_sheet
from fantasy_helper.brain.gateway import (
    LEAGUE_TAG_SYNTHETIC,
    MAX_ATTEMPTS,
    BrainRequest,
    Gateway,
    GatewayResult,
    Outcome,
    estimate_input_tokens,
)
from fantasy_helper.brain.graph import MAX_TOTAL_ATTEMPTS, RunsRequests, WriterResult, run_writer
from fantasy_helper.brain.pricing import PRICES_CHECKED_ON, worst_case_cost
from fantasy_helper.cli._common import fail, transaction
from fantasy_helper.config import Settings, get_settings
from fantasy_helper.domain.facts import FactLockChoice
from fantasy_helper.observability.tracing import LangSmithTracer, tracing_ready
from fantasy_helper.pipeline.brain_preview import PreviewError, load_preview

app = typer.Typer(
    help="The Claude gateway and the guarded writer: check, draft, preview, bad drafts.",
    no_args_is_help=True,
)

Effort = Literal["low", "medium"]


def make_gateway(
    settings: Settings,
    effort: Effort,
    *,
    claude_url: str | None = None,
    on_reply: Callable[[bytes], None] | None = None,
) -> Gateway:
    """The real gateway for these settings. `claude_url` is only for tests, which point it at a
    fake server on this computer; the command never sets it. `on_reply` sees each 200 reply's
    body (for `fh fixtures record --draft`)."""
    from fantasy_helper.brain.live import LiveExecutor  # slow to import, so only when needed

    executor = None
    if settings.anthropic_api_key is not None:
        executor = (
            LiveExecutor(settings.anthropic_api_key, base_url=claude_url, on_reply=on_reply)
            if claude_url is not None
            else LiveExecutor(settings.anthropic_api_key, on_reply=on_reply)
        )
    tracer = LangSmithTracer(settings) if tracing_ready(settings) else None
    return Gateway(
        executor=executor,
        tracer=tracer,
        budget=Budget(settings.brain_run_limit_usd),
        model=settings.brain_model,
        effort=effort,
    )


def _money(amount: Decimal) -> str:
    return f"${amount:.6f}"


def _print_result(result: GatewayResult) -> None:
    for n, attempt in enumerate(result.attempts, start=1):
        usage = attempt.usage
        tokens = (
            f"input {usage.total_input_tokens} (estimate {attempt.estimated_input_tokens}), "
            f"output {usage.output_tokens}"
            if usage is not None
            else "tokens unknown"
        )
        cost = _money(attempt.cost) + (
            " (worst case, not real spending)" if attempt.cost_is_estimate else ""
        )
        sent = "sent" if attempt.trace_sent else f"NOT sent ({attempt.trace_problem})"
        typer.echo(
            f"attempt {n}: {attempt.outcome}, trace {attempt.run_id} {sent}, {tokens}, "
            f"{attempt.seconds:.1f}s, cost {cost}"
        )
    typer.echo(f"total cost: {_money(result.total_cost)}")


def confirm_paid_call(
    settings: Settings,
    request: BrainRequest,
    effort: Effort,
    what: str,
    *,
    attempts: int = MAX_ATTEMPTS,
    sends: str = "made-up data",
) -> None:
    """Fails without a key, tracing or a known price; prints the worst-case cost; asks, with no
    as the default. Returns only if the answer was yes."""
    estimate = estimate_input_tokens(request.prompt, request.schema)
    one = worst_case_cost(settings.brain_model, estimate, request.max_tokens)

    if settings.anthropic_api_key is None:
        raise fail("FH_ANTHROPIC_API_KEY is not set (see .env.example)")
    if not tracing_ready(settings):
        raise fail(
            "LangSmith tracing is not set up: set LANGSMITH_API_KEY and LANGSMITH_TRACING=true"
        )
    if one is None:
        raise fail(f"{settings.brain_model} has no known price, so it won't be called")

    retries = (
        "one retry is possible"
        if attempts == MAX_ATTEMPTS
        else f"up to {attempts} attempts: the first, one retry and one rewrite, whose prompt "
        "also lists the problems, so it can cost a little more"
    )
    about = "about " if attempts > MAX_ATTEMPTS else ""  # a rewrite's prompt is a little longer
    typer.echo(f"model: {settings.brain_model}   effort: {effort}")
    typer.echo(
        f"most it can cost: {_money(one)} for one attempt, {about}{_money(one * attempts)} for "
        f"the whole {what} ({retries}). The run limit, {_money(settings.brain_run_limit_usd)}, "
        f"is never passed. Prices as of {PRICES_CHECKED_ON}."
    )
    typer.echo(
        f"This sends {sends} to Anthropic and LangSmith. It uses your key and costs real money."
    )
    if not typer.confirm("Continue?", default=False):
        typer.echo("Nothing was sent.")
        raise typer.Exit(code=1)


def _fail_unless_ok(result: GatewayResult, what: str) -> None:
    typer.echo(f"outcome: {result.outcome}")
    _print_result(result)
    if result.detail:
        typer.echo(result.detail)
    if result.ok and result.answer is not None:
        return
    if result.outcome is Outcome.TRACE_FAILED:
        typer.echo("The answer was thrown away because its trace was not sent.", err=True)
    raise fail(f"the {what} did not succeed: {result.outcome}")


@app.command("check")
def check(
    effort: Annotated[
        Effort | None, typer.Option(help="How hard the model thinks. Default: your setting.")
    ] = None,
) -> None:
    """Send one made-up request to Claude, trace it, and show what it cost."""
    settings = get_settings()
    chosen: Effort = effort if effort is not None else settings.brain_effort
    request = check_request(run_id=str(uuid.uuid4()))
    confirm_paid_call(settings, request, chosen, "check")
    result = make_gateway(settings, chosen).run(request)
    _fail_unless_ok(result, "check")
    assert result.answer is not None  # noqa: S101 (checked above)
    typer.echo("checked answer:")
    typer.echo(result.answer.model_dump_json(indent=2))


def run_made_up_draft(gateway: RunsRequests) -> WriterResult:
    """The guarded writer on the made-up daily sheet. Reads no database: nothing real can reach
    the prompt."""
    return run_writer(gateway, brief(made_up_sheet()), str(uuid.uuid4()), LEAGUE_TAG_SYNTHETIC)


def _print_move(add: str, drop: str, gain: float, games_added: int) -> None:
    typer.echo(f"  - add {add}, drop {drop}: gains {number(gain)} ({games_added} games added)")


def _print_locks(calls: tuple[FactLockChoice, ...]) -> None:
    if calls:
        typer.echo("lock-or-pass calls (the engine's, always shown as made):")
    for call in calls:
        typer.echo(f"  - {call.player}: {call.action.value}")


def print_writer_result(result: WriterResult) -> None:
    """The filled draft, or the engine-only report and why; then what was rejected and spent."""
    typer.echo("")
    checked = result.accepted
    if checked is not None:
        after = " after one rewrite" if result.rewrites else ""
        typer.echo(f"CHECKED DRAFT: passed the guardrails{after}. Every number was filled by code.")
        typer.echo(f"summary: {checked.summary}")
        for item in checked.items:
            typer.echo(f"- [{item.candidate_id}] ({item.confidence.value}) {item.text}")
            if item.challenge:
                typer.echo(f"    against: {item.challenge}")
        typer.echo(f"moves kept: {len(checked.moves)}")
        for move in checked.moves:
            _print_move(move.add_name, move.drop_name, move.gain, move.games_added)
    else:
        typer.echo("ENGINE-ONLY REPORT: the draft was not used.")
        for reason in result.fallback_reasons:
            typer.echo(f"  because: {reason}")
        typer.echo(f"the engine's moves: {len(result.engine_moves)}")
        for fm in result.engine_moves:
            _print_move(fm.add_name, fm.drop_name, fm.gain, fm.games_added)
    _print_locks(result.lock_calls)

    if result.rejections:
        typer.echo("")
        typer.echo("guardrail rejections:")
        for problem in result.rejections:
            typer.echo(f"  ! [{problem.kind.value}] {problem.message}")
    counted = ", ".join(f"{k} {n}" for k, n in sorted(result.rejection_counts.items()))
    typer.echo(f"rejections by reason: {counted or 'none'}")
    typer.echo("")
    for number_, call in enumerate(result.calls, start=1):
        typer.echo(f"call {number_} ({'write' if number_ == 1 else 'rewrite'}): {call.outcome}")
        _print_result(call)
    typer.echo(
        f"attempts: {result.attempts} of at most {MAX_TOTAL_ATTEMPTS}, rewrites: "
        f"{result.rewrites}, total cost: {_money(result.cost)}"
    )


@app.command("draft")
def draft(
    effort: Annotated[
        Effort | None, typer.Option(help="How hard the model thinks. Default: your setting.")
    ] = None,
) -> None:
    """Write one guarded draft for a made-up sheet: checked, rewritten at most once, or the
    engine-only report. Saves nothing."""
    settings = get_settings()
    chosen: Effort = effort if effort is not None else settings.brain_effort
    request = first_request(brief(made_up_sheet()), "preview", LEAGUE_TAG_SYNTHETIC)
    confirm_paid_call(settings, request, chosen, "draft", attempts=MAX_TOTAL_ATTEMPTS)
    print_writer_result(run_made_up_draft(make_gateway(settings, chosen)))


@app.command("preview")
def preview(
    league: Annotated[
        UUID | None, typer.Option(help="The league's id. Needed when you have more than one.")
    ] = None,
    effort: Annotated[
        Effort | None, typer.Option(help="How hard the model thinks. Default: your setting.")
    ] = None,
) -> None:
    """Draft the overview for a league's latest SAVED weekly sheet and show it. Reads the
    database in a read-only transaction and saves nothing. Paid: run it in your own Terminal."""
    settings = get_settings()
    if settings.database_url is None:
        raise fail("DATABASE_URL is not set (see .env.example)")
    chosen: Effort = effort if effort is not None else settings.brain_effort
    try:
        with transaction(settings.database_url.get_secret_value()) as session:
            loaded = load_preview(session, league)
    except PreviewError as exc:
        raise fail(str(exc)) from None
    typer.echo(f"league {loaded.league_id}: weekly sheet {loaded.sheet_id}, as of {loaded.as_of}")
    request = first_request(loaded.briefing, "preview", str(loaded.league_id))
    confirm_paid_call(
        settings,
        request,
        chosen,
        "preview",
        attempts=MAX_TOTAL_ATTEMPTS,
        sends="this league's weekly sheet (player and team names, and the engine's numbers)",
    )
    result = run_writer(
        make_gateway(settings, chosen), loaded.briefing, str(uuid.uuid4()), str(loaded.league_id)
    )
    print_writer_result(result)
    typer.echo("")
    typer.echo("Nothing was saved: no report, no call in the registry, no grade.")


@app.command("bad-drafts")
def bad_drafts() -> None:
    """Run the guardrails on hand-written bad drafts (and a few good ones) for the made-up
    sheets. Free: no model call, no database. Fails if any draft isn't judged as expected."""
    outcomes = run_examples()
    wrong = 0
    for outcome in outcomes:
        example = outcome.example
        expected = ", ".join(sorted(example.expect)) or "pass"
        found = ", ".join(sorted(outcome.found)) or "pass"
        mark = "ok  " if outcome.as_expected else "WRONG"
        wrong += not outcome.as_expected
        typer.echo(f"{mark} {example.sheet:<6} {example.name}: expected {expected}; got {found}")
        if not outcome.as_expected:
            for problem in outcome.verdict.problems:
                typer.echo(f"        ! [{problem.kind.value}] {problem.message}")
    typer.echo(f"{len(outcomes) - wrong} of {len(outcomes)} judged as expected")
    if wrong:
        raise typer.Exit(code=1)
