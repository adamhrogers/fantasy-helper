"""`fh brain`: the Claude gateway and the writer (ADR 0038, 0045; M4 A2 to A4).

`check`, `draft` and `preview` make traced, cost-limited calls to Claude. They ask before they
send anything, and the answer to that question defaults to no. Run them in your own Terminal: they
cost real money. `check` and `draft` use made-up data and write nothing. `preview` reads a saved
weekly or daily sheet in a read-only transaction; its only writes are the attempt log's (ADR 0047),
so a rerun with the same inputs reuses the saved draft for free and earlier previews of the same
date count against the run limit. None of them saves a report or a call in the registry, or sends
anything to your phone.

`bad-drafts` is free: it runs the guardrails on hand-written drafts, with no model and no database.
`setup` is free too: it shows each setup's roles, their model and effort, and the prompt versions.
"""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

import typer

from fantasy_helper.brain.bad_drafts import run_examples
from fantasy_helper.brain.briefing import brief, number
from fantasy_helper.brain.budget import Budget
from fantasy_helper.brain.check import check_request
from fantasy_helper.brain.draft import ROLE as WRITER
from fantasy_helper.brain.draft import first_request, made_up_sheet
from fantasy_helper.brain.gateway import (
    ATTEMPT_NOT_SAVED,
    LEAGUE_TAG_SYNTHETIC,
    MAX_ATTEMPTS,
    BrainRequest,
    Gateway,
    GatewayResult,
    Outcome,
    estimate_input_tokens,
)
from fantasy_helper.brain.graph import (
    MAX_TOTAL_ATTEMPTS,
    RunsRequests,
    WriterAttempt,
    WriterResult,
    reuse,
    run_writer,
)
from fantasy_helper.brain.pricing import PRICES_CHECKED_ON, worst_case_cost
from fantasy_helper.brain.prompts import catalog
from fantasy_helper.cli._common import fail, transaction
from fantasy_helper.config import Settings, get_settings
from fantasy_helper.config.settings import role_model
from fantasy_helper.domain.brain_attempts import AttemptPurpose
from fantasy_helper.domain.facts import FactLockChoice, SheetKind
from fantasy_helper.observability.tracing import LangSmithTracer, tracing_ready
from fantasy_helper.pipeline.brain_preview import (
    PreviewError,
    earlier_previews,
    load_preview,
)
from fantasy_helper.pipeline.writer_runs import attempt_record
from fantasy_helper.storage.repositories import brain_attempts

app = typer.Typer(
    help="The Claude gateway and the writer: check, draft, preview, bad drafts, setup.",
    no_args_is_help=True,
)

Effort = Literal["low", "medium"]


def make_gateway(
    settings: Settings,
    effort: Effort,
    *,
    role: str = WRITER,
    claude_url: str | None = None,
    on_reply: Callable[[bytes], None] | None = None,
    already_spent: Decimal = Decimal(0),
    deadline: float | None = None,
    limit: Decimal | None = None,
) -> Gateway:
    """The real gateway for these settings. `claude_url` is only for tests, which point it at a
    fake server on this computer; the command never sets it. `on_reply` sees each 200 reply's
    body (for `fh fixtures record --draft`). The model is the role's (`config.role_model`).
    `already_spent` is what earlier runs of the same report date cost: the limit covers them too.
    `deadline` is a `time.monotonic()` reading no attempt may run past (the scheduled run's,
    a chat turn's). `limit` replaces the run limit: the chat has its own (ADR 0071)."""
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
        budget=Budget(
            settings.brain_run_limit_usd if limit is None else limit, already_spent=already_spent
        ),
        model=role_model(settings, role).model,
        effort=effort,
        deadline=deadline,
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
    already_spent: Decimal = Decimal(0),
) -> None:
    """Fails without a key, tracing or a known price, or when earlier runs leave too little of
    the run limit for one attempt; prints the worst-case cost; asks, with no as the default.
    Returns only if the answer was yes."""
    model = role_model(settings, request.rendered.role).model
    estimate = estimate_input_tokens(request.prompt, request.schema)
    one = worst_case_cost(model, estimate, request.max_tokens)

    if settings.anthropic_api_key is None:
        raise fail("FH_ANTHROPIC_API_KEY is not set (see .env.example)")
    if not tracing_ready(settings):
        raise fail(
            "LangSmith tracing is not set up: set LANGSMITH_API_KEY and LANGSMITH_TRACING=true"
        )
    if one is None:
        raise fail(f"{model} has no known price, so it won't be called")
    limit = settings.brain_run_limit_usd
    if already_spent:
        typer.echo(f"earlier runs of this report date already cost {_money(already_spent)}")
    if already_spent + one > limit:
        raise fail(
            f"the run limit, {_money(limit)}, has {_money(max(limit - already_spent, Decimal(0)))} "
            f"left after earlier runs, less than one attempt's worst case ({_money(one)}), so "
            "nothing was sent"
        )

    retries = (
        "one retry is possible"
        if attempts == MAX_ATTEMPTS
        else f"up to {attempts} attempts: the first, one retry and one rewrite, whose prompt "
        "also lists the problems, so it can cost a little more"
    )
    about = "about " if attempts > MAX_ATTEMPTS else ""  # a rewrite's prompt is a little longer
    typer.echo(f"setup: {request.setup}   prompt: {request.prompt_version}")
    typer.echo(f"model: {model}   effort: {effort}")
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
    request = check_request(run_id=str(uuid.uuid4()))
    role = request.rendered.role
    chosen: Effort = effort if effort is not None else role_model(settings, role).effort
    confirm_paid_call(settings, request, chosen, "check")
    result = make_gateway(settings, chosen, role=role).run(request)
    _fail_unless_ok(result, "check")
    assert result.answer is not None  # noqa: S101 (checked above)
    typer.echo("checked answer:")
    typer.echo(result.answer.model_dump_json(indent=2))


def run_made_up_draft(gateway: RunsRequests) -> WriterResult:
    """The writer on the made-up daily sheet. Reads no database: nothing real can reach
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
    typer.echo(f"setup: {result.setup}   prompts: {', '.join(result.prompts) or 'none sent'}")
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
    """Write one checked draft for a made-up sheet: checked, rewritten at most once, or the
    engine-only report. Saves nothing."""
    settings = get_settings()
    chosen: Effort = effort if effort is not None else role_model(settings, WRITER).effort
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
    daily: Annotated[
        bool, typer.Option("--daily", help="Draft the daily report instead of the weekly overview.")
    ] = False,
) -> None:
    """Draft the words for a league's latest SAVED weekly sheet (or daily one, with --daily) and
    show them. Reads the database in a read-only transaction. Each attempt is saved to the attempt
    log (ADR 0047): a rerun with the same inputs shows the saved draft for free, and earlier
    previews of the same date count against the run limit. Saves no report, no call in the registry
    and no grade. Paid: run it in your own Terminal."""
    settings = get_settings()
    if settings.database_url is None:
        raise fail("DATABASE_URL is not set (see .env.example)")
    url = settings.database_url.get_secret_value()
    chosen: Effort = effort if effort is not None else role_model(settings, WRITER).effort
    model = role_model(settings, WRITER).model
    kind = SheetKind.DAILY if daily else SheetKind.WEEKLY
    preview_id = uuid.uuid4()
    try:
        with transaction(url) as session:
            loaded = load_preview(session, league, kind)
            league_tag = str(loaded.league_id)
            request = first_request(loaded.briefing, str(preview_id), league_tag)
            earlier = earlier_previews(
                session, loaded, run_id=str(preview_id), model=model, effort=chosen
            )
    except PreviewError as exc:
        raise fail(str(exc)) from None
    typer.echo(
        f"league {loaded.league_id}: {kind.value} sheet {loaded.sheet_id}, as of {loaded.as_of}"
    )

    if earlier.draft is not None:
        found = earlier.draft.draft
        typer.echo(
            f"REUSED: attempt {found.attempt_id} (trace {found.trace_id}) drafted "
            "this for exactly these inputs. No call was made; this cost $0."
        )
        print_writer_result(reuse(loaded.briefing, found.draft))
        typer.echo("")
        typer.echo("Nothing new was saved: no attempt, no report, no registry call, no grade.")
        return

    confirm_paid_call(
        settings,
        request,
        chosen,
        "preview",
        attempts=MAX_TOTAL_ATTEMPTS,
        sends=f"this league's {kind.value} sheet (player and team names, and the engine's numbers)",
        already_spent=earlier.spent,
    )

    def save(seen: WriterAttempt) -> None:
        record = attempt_record(
            loaded,
            preview_id,
            purpose=AttemptPurpose.PREVIEW,
            model=model,
            effort=chosen,
            seen=seen,
            now=datetime.now(UTC),
        )
        with transaction(url) as session:
            brain_attempts.save(session, record)

    result = run_writer(
        make_gateway(settings, chosen, already_spent=earlier.spent),
        loaded.briefing,
        str(preview_id),
        league_tag,
        on_attempt=save,
    )
    print_writer_result(result)
    typer.echo("")
    if any(call.detail == ATTEMPT_NOT_SAVED for call in result.calls):
        typer.echo(
            "An attempt could not be saved to the attempt log, so no more calls were made.",
            err=True,
        )
    typer.echo(
        f"Each attempt was saved to the attempt log under preview {preview_id} (see "
        "`fh brain costs`). No report, no call in the registry, no grade."
    )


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


@app.command("setup")
def setup() -> None:
    """Show each setup: its roles, the model and effort each role runs on, and the prompt each
    step sends, with its version and hash. Free: no model call, no database."""
    settings = get_settings()
    found = catalog()
    for name, s in found.setups.items():
        typer.echo(f"setup {name}: {s.about}")
        for role, steps in s.roles.items():
            rm = role_model(settings, role)
            typer.echo(f"  role {role}: model {rm.model}, effort {rm.effort}")
            for step, prompt_name in steps.items():
                prompt = found.prompts[prompt_name]
                typer.echo(f"    {step}: {prompt.label}  sha256 {prompt.sha256[:12]}")
