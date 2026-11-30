"""`fh brain check`: one traced, cost-limited call to Claude with made-up data (ADR 0038).

It is the first time your key and LangSmith are used together, so it asks before it sends
anything, and the answer to that question defaults to no. Run it in your own Terminal: it costs
real money. It writes nothing to the database and sends nothing to your phone.
"""

import uuid
from decimal import Decimal
from typing import Annotated, Literal

import typer

from fantasy_helper.brain.budget import Budget
from fantasy_helper.brain.check import check_request
from fantasy_helper.brain.gateway import (
    MAX_ATTEMPTS,
    Gateway,
    GatewayResult,
    Outcome,
    estimate_input_tokens,
)
from fantasy_helper.brain.pricing import PRICES_CHECKED_ON, worst_case_cost
from fantasy_helper.cli._common import fail
from fantasy_helper.config import Settings, get_settings
from fantasy_helper.observability.tracing import LangSmithTracer, tracing_ready

app = typer.Typer(help="The Claude gateway: check that it works.", no_args_is_help=True)

Effort = Literal["low", "medium"]


def make_gateway(settings: Settings, effort: Effort, *, claude_url: str | None = None) -> Gateway:
    """The real gateway for these settings. `claude_url` is only for tests, which point it at a
    fake server on this computer; the command never sets it."""
    from fantasy_helper.brain.live import LiveExecutor  # slow to import, so only when needed

    executor = None
    if settings.anthropic_api_key is not None:
        executor = (
            LiveExecutor(settings.anthropic_api_key, base_url=claude_url)
            if claude_url is not None
            else LiveExecutor(settings.anthropic_api_key)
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

    typer.echo(f"model: {settings.brain_model}   effort: {chosen}")
    typer.echo(
        f"most it can cost: {_money(one)} for one attempt, {_money(one * MAX_ATTEMPTS)} for the "
        f"whole check (one retry is possible). Run limit: {_money(settings.brain_run_limit_usd)}. "
        f"Prices as of {PRICES_CHECKED_ON}."
    )
    typer.echo(
        "This sends made-up data to Anthropic and LangSmith. It uses your key and costs real money."
    )
    if not typer.confirm("Continue?", default=False):
        typer.echo("Nothing was sent.")
        raise typer.Exit(code=1)

    result = make_gateway(settings, chosen).run(request)
    typer.echo(f"outcome: {result.outcome}")
    _print_result(result)
    if result.detail:
        typer.echo(result.detail)
    if result.ok and result.answer is not None:
        typer.echo("checked answer:")
        typer.echo(result.answer.model_dump_json(indent=2))
        return
    if result.outcome is Outcome.TRACE_FAILED:
        typer.echo("The answer was thrown away because its trace was not sent.", err=True)
    raise fail(f"the check did not succeed: {result.outcome}")
