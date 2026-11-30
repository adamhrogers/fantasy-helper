"""`fh brain check` and `fh brain draft`: one traced, cost-limited call to Claude with made-up
data (ADR 0038, M4 A2).

They ask before they send anything, and the answer to that question defaults to no. Run them in
your own Terminal: they cost real money. They write nothing to the database and send nothing to
your phone.
"""

import uuid
from collections.abc import Callable
from decimal import Decimal
from typing import Annotated, Literal

import typer

from fantasy_helper.brain.budget import Budget
from fantasy_helper.brain.check import check_request
from fantasy_helper.brain.draft import candidate_ids, made_up_request, made_up_sheet
from fantasy_helper.brain.gateway import (
    MAX_ATTEMPTS,
    BrainRequest,
    Gateway,
    GatewayResult,
    Outcome,
    estimate_input_tokens,
)
from fantasy_helper.brain.graph import DraftOutcome, RunsRequests, run_baseline
from fantasy_helper.brain.pricing import PRICES_CHECKED_ON, worst_case_cost
from fantasy_helper.cli._common import fail
from fantasy_helper.config import Settings, get_settings
from fantasy_helper.observability.tracing import LangSmithTracer, tracing_ready

app = typer.Typer(
    help="The Claude gateway: check that it works, and see a draft.", no_args_is_help=True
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
    for number, attempt in enumerate(result.attempts, start=1):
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
            f"attempt {number}: {attempt.outcome}, trace {attempt.run_id} {sent}, {tokens}, "
            f"{attempt.seconds:.1f}s, cost {cost}"
        )
    typer.echo(f"total cost: {_money(result.total_cost)}")


def confirm_paid_call(settings: Settings, request: BrainRequest, effort: Effort, what: str) -> None:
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

    typer.echo(f"model: {settings.brain_model}   effort: {effort}")
    typer.echo(
        f"most it can cost: {_money(one)} for one attempt, {_money(one * MAX_ATTEMPTS)} for the "
        f"whole {what} (one retry is possible). Run limit: "
        f"{_money(settings.brain_run_limit_usd)}. Prices as of {PRICES_CHECKED_ON}."
    )
    typer.echo(
        "This sends made-up data to Anthropic and LangSmith. It uses your key and costs real money."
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


def run_made_up_draft(gateway: RunsRequests) -> DraftOutcome:
    """The baseline graph on the made-up sheet. Reads no database: nothing real can reach the
    prompt."""
    sheet = made_up_sheet()
    request = made_up_request(run_id=str(uuid.uuid4()))
    return run_baseline(gateway, request, candidate_ids(sheet))


def print_draft(outcome: DraftOutcome) -> None:
    draft = outcome.draft
    if draft is None:
        typer.echo("no draft")
        return
    typer.echo("")
    typer.echo("DRAFT: NOT CHECKED. Made-up sheet; the guardrails have not read it.")
    typer.echo(f"summary: {draft.summary}")
    for item in draft.items:
        typer.echo(f"- [{item.candidate_id}] ({item.confidence}) {item.text}")
        if item.challenge:
            typer.echo(f"    against: {item.challenge}")
    if outcome.problems:
        typer.echo("shape problems:")
        for problem in outcome.problems:
            typer.echo(f"  ! {problem}")


@app.command("draft")
def draft(
    effort: Annotated[
        Effort | None, typer.Option(help="How hard the model thinks. Default: your setting.")
    ] = None,
) -> None:
    """Write one baseline draft for a made-up sheet and show it, NOT CHECKED. Saves nothing."""
    settings = get_settings()
    chosen: Effort = effort if effort is not None else settings.brain_effort
    confirm_paid_call(settings, made_up_request(run_id="preview"), chosen, "draft")
    outcome = run_made_up_draft(make_gateway(settings, chosen))
    _fail_unless_ok(outcome.result, "draft")
    print_draft(outcome)
