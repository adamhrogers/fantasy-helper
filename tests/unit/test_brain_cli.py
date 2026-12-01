"""`fh brain check`: what it asks, what it shows, what it never prints."""

import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from typer.testing import CliRunner

from fantasy_helper.brain.budget import Budget
from fantasy_helper.brain.check import check_request
from fantasy_helper.brain.gateway import Gateway
from fantasy_helper.brain.live import LiveExecutor
from fantasy_helper.cli import brain as brain_cli
from fantasy_helper.cli.main import app
from fantasy_helper.config import Settings
from fantasy_helper.observability.tracing import LangSmithTracer
from tests.fake_brain import FakeExecutor, FakeTracer, ok
from tests.fake_servers import FakeClaude, FakeLangSmith

runner = CliRunner()
KEY = "sk-ant-test-KEY-123456"
PROVIDER_TEXT = "PROVIDER-ERROR-WORDS"


def gateway(executor: FakeExecutor | None, tracer: FakeTracer | None = None) -> Gateway:
    return Gateway(
        executor=executor,
        tracer=tracer or FakeTracer(),
        budget=Budget(Decimal("1.00")),
        model="claude-sonnet-5-5",
        effort="medium",
        clock=iter(float(n) for n in range(0, 1000, 2)).__next__,
        sleep=lambda _seconds: None,
        wall_clock=lambda: datetime(2026, 11, 29, 12, 0, 0, tzinfo=UTC),
    )


@pytest.fixture
def configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FH_ANTHROPIC_API_KEY", KEY)
    monkeypatch.setenv("LANGSMITH_API_KEY", "ls-test-KEY")
    monkeypatch.setenv("LANGSMITH_TRACING", "true")


def use(monkeypatch: pytest.MonkeyPatch, built: Gateway) -> list[Settings]:
    made: list[Settings] = []

    def make(settings: Settings, effort: str, role: str) -> Gateway:
        assert role == "check"
        made.append(settings)
        return built

    monkeypatch.setattr(brain_cli, "make_gateway", make)
    return made


def test_saying_no_sends_nothing(monkeypatch: pytest.MonkeyPatch, configured: None) -> None:
    made = use(monkeypatch, gateway(FakeExecutor(ok())))
    result = runner.invoke(app, ["brain", "check"], input="n\n")
    assert result.exit_code == 1
    assert "Nothing was sent" in result.output
    assert made == []


def test_pressing_enter_means_no(monkeypatch: pytest.MonkeyPatch, configured: None) -> None:
    made = use(monkeypatch, gateway(FakeExecutor(ok())))
    result = runner.invoke(app, ["brain", "check"], input="\n")
    assert result.exit_code == 1
    assert made == []


def test_it_shows_the_cost_and_the_made_up_warning_before_asking(
    monkeypatch: pytest.MonkeyPatch, configured: None
) -> None:
    use(monkeypatch, gateway(FakeExecutor(ok())))
    result = runner.invoke(app, ["brain", "check"], input="n\n")
    assert "most it can cost" in result.output
    assert "made-up data" in result.output
    assert "setup: brain-check   prompt: check-1" in result.output
    assert KEY not in result.output


def test_a_yes_runs_the_check_and_shows_the_answer(
    monkeypatch: pytest.MonkeyPatch, configured: None
) -> None:
    made = use(monkeypatch, gateway(FakeExecutor(ok())))
    result = runner.invoke(app, ["brain", "check"], input="y\n")
    assert result.exit_code == 0, result.output
    assert "outcome: " in result.output
    assert "total cost" in result.output
    assert "Ada Example" in result.output
    assert len(made) == 1


def test_a_failed_check_exits_non_zero_and_hides_the_provider_text(
    monkeypatch: pytest.MonkeyPatch, configured: None
) -> None:
    # The provider's words and the key are in the error the executor raised.
    executor = FakeExecutor(RuntimeError(f"{PROVIDER_TEXT} {KEY}"))
    use(monkeypatch, gateway(executor))
    result = runner.invoke(app, ["brain", "check"], input="y\n")
    assert result.exit_code == 1
    assert len(executor.calls) == 1  # the error really was raised
    assert PROVIDER_TEXT not in result.output
    assert KEY not in result.output
    assert "Ada Example" not in result.output


def test_a_thrown_away_answer_is_not_printed(
    monkeypatch: pytest.MonkeyPatch, configured: None
) -> None:
    use(monkeypatch, gateway(FakeExecutor(ok()), FakeTracer("send_error")))
    result = runner.invoke(app, ["brain", "check"], input="y\n")
    assert result.exit_code == 1
    assert "thrown away" in result.output
    assert "checked answer" not in result.output


def test_no_key_fails_before_asking(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGSMITH_API_KEY", "ls-test-KEY")
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    made = use(monkeypatch, gateway(None))
    result = runner.invoke(app, ["brain", "check"], input="y\n")
    assert result.exit_code == 1
    assert "FH_ANTHROPIC_API_KEY" in result.output
    assert "Continue?" not in result.output
    assert made == []


def test_no_tracing_fails_before_asking(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FH_ANTHROPIC_API_KEY", KEY)
    made = use(monkeypatch, gateway(FakeExecutor(ok())))
    result = runner.invoke(app, ["brain", "check"], input="y\n")
    assert result.exit_code == 1
    assert "LangSmith" in result.output
    assert "Continue?" not in result.output
    assert KEY not in result.output
    assert made == []


def test_an_unpriced_model_fails_before_asking(
    monkeypatch: pytest.MonkeyPatch, configured: None
) -> None:
    monkeypatch.setenv("FH_BRAIN_MODEL", "claude-unknown-9")
    made = use(monkeypatch, gateway(FakeExecutor(ok())))
    result = runner.invoke(app, ["brain", "check"], input="y\n")
    assert result.exit_code == 1
    assert "no known price" in result.output
    assert made == []


def test_there_is_no_way_to_skip_the_question() -> None:
    result = runner.invoke(app, ["brain", "check", "--help"])
    assert result.exit_code == 0
    # GitHub Actions turns on colors, and their codes split option names ("-" and "-effort").
    # Without this, a "--yes" option would go unnoticed there.
    output = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
    assert "--yes" not in output
    assert "--effort" in output


# --- the real wiring, against fake servers on 127.0.0.1 ------------------------------------------


@pytest.fixture
def fakes() -> Iterator[tuple[FakeClaude, FakeLangSmith]]:
    claude, ls = FakeClaude(), FakeLangSmith("ok")
    yield claude, ls
    claude.close()
    ls.close()


def fake_settings(ls: FakeLangSmith, **extra: str) -> Settings:
    return Settings.model_validate(
        {
            "FH_ANTHROPIC_API_KEY": KEY,
            "LANGSMITH_API_KEY": "ls-test-KEY",
            "LANGSMITH_TRACING": "true",
            "LANGSMITH_PROJECT": "fh-test-project",
            "LANGSMITH_ENDPOINT": ls.url,
            **extra,
        }
    )


def test_the_real_make_gateway_is_wired_from_the_settings(
    fakes: tuple[FakeClaude, FakeLangSmith],
) -> None:
    claude, ls = fakes
    settings = fake_settings(ls, FH_BRAIN_RUN_LIMIT_USD="0.75")
    built = brain_cli.make_gateway(settings, "low", claude_url=claude.url)
    assert isinstance(built.executor, LiveExecutor)
    assert isinstance(built.tracer, LangSmithTracer)
    assert built.budget.limit == Decimal("0.75")
    assert built.model == settings.brain_model
    assert built.effort == "low"
    result = built.run(check_request("run-wired"))
    assert result.ok
    assert result.attempts[0].trace_sent
    body = json.loads(claude.requests[0]["raw"])
    assert body["model"] == settings.brain_model
    assert body["output_config"]["effort"] == "low"
    assert claude.requests[0]["headers"]["authorization"] == f"Bearer {KEY}"
    assert ls.run_posts()
    assert all(r["headers"]["x-api-key"] == "ls-test-KEY" for r in ls.run_posts())


def test_without_keys_the_real_make_gateway_has_no_executor_or_tracer() -> None:
    settings = Settings.model_validate({})
    built = brain_cli.make_gateway(settings, "medium")
    assert built.executor is None
    assert built.tracer is None


@pytest.mark.parametrize("effort", ["low", "medium"])
def test_the_effort_option_reaches_the_request(
    monkeypatch: pytest.MonkeyPatch,
    fakes: tuple[FakeClaude, FakeLangSmith],
    effort: str,
) -> None:
    claude, ls = fakes
    monkeypatch.setenv("FH_ANTHROPIC_API_KEY", KEY)
    monkeypatch.setenv("LANGSMITH_API_KEY", "ls-test-KEY")
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_ENDPOINT", ls.url)
    real = brain_cli.make_gateway
    monkeypatch.setattr(
        brain_cli,
        "make_gateway",
        lambda settings, chosen, role: real(settings, chosen, role=role, claude_url=claude.url),
    )
    result = runner.invoke(app, ["brain", "check", "--effort", effort], input="y\n")
    assert result.exit_code == 0, result.output
    assert f"effort: {effort}" in result.output
    body = json.loads(claude.requests[0]["raw"])
    assert body["output_config"]["effort"] == effort
    assert "thinking" not in body
    assert KEY not in result.output


def test_a_bad_value_for_the_effort_option_is_refused() -> None:
    result = runner.invoke(app, ["brain", "check", "--effort", "high"])
    assert result.exit_code != 0


def test_the_real_make_gateway_without_a_test_address_sends_to_anthropic() -> None:
    from fantasy_helper.brain.live import ANTHROPIC_BASE_URL

    settings = Settings.model_validate({"FH_ANTHROPIC_API_KEY": KEY})
    built = brain_cli.make_gateway(settings, "low")
    assert isinstance(built.executor, LiveExecutor)
    assert built.executor._base_url == "https://api.anthropic.com" == ANTHROPIC_BASE_URL


def test_only_the_test_seam_and_the_executors_own_setup_can_change_claudes_address() -> None:
    """No app code may pass `claude_url=` or set `base_url`, except in these exact places: the
    parameter and its one use in `cli/brain.py`, and the executor's own default and settings."""
    import ast
    from pathlib import Path

    import fantasy_helper

    root = Path(fantasy_helper.__file__).parent
    allowed = {
        ("brain/live.py", "def:base_url"),  # LiveExecutor's parameter, defaulting to Anthropic
        ("brain/live.py", "dict:base_url"),  # handed to ChatAnthropic
        ("cli/brain.py", "def:claude_url"),  # make_gateway's test-only parameter
        ("cli/brain.py", "call:base_url"),  # LiveExecutor(key, base_url=claude_url)
    }
    names = {"claude_url", "base_url"}
    found: list[tuple[str, str]] = []
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root).as_posix()
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                args = node.args.args + node.args.kwonlyargs + node.args.posonlyargs
                found += [(relative, f"def:{a.arg}") for a in args if a.arg in names]
            elif isinstance(node, ast.Call):
                found += [(relative, f"call:{k.arg}") for k in node.keywords if k.arg in names]
            elif isinstance(node, ast.Dict):
                found += [
                    (relative, f"dict:{k.value}")
                    for k in node.keys
                    if isinstance(k, ast.Constant) and k.value in names
                ]
            elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                found += [
                    (relative, f"set:{t.attr}")
                    for t in targets
                    if isinstance(t, ast.Attribute) and t.attr in names
                ]
            elif (
                isinstance(node, ast.Subscript)
                and isinstance(node.slice, ast.Constant)
                and node.slice.value in names
            ):
                found.append((relative, f"item:{node.slice.value}"))
    assert set(found) <= allowed, sorted(set(found) - allowed)
    assert allowed <= set(found), "an exception that no longer exists: remove it"
