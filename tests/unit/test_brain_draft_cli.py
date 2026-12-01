"""`fh brain draft`, `fh brain preview`, `fh brain bad-drafts` and `fh fixtures record --draft`.

The made-up paths ask first, show a checked draft or the engine-only report, and never open the
database; the recording writes only a redacted, verified reply body. Preview refuses without a
database and says it saved nothing (the database side is in tests/integration)."""

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from fantasy_helper.brain.bad_drafts import GOOD_DAILY
from fantasy_helper.brain.draft import made_up_request
from fantasy_helper.brain.gateway import Gateway
from fantasy_helper.cli import _common
from fantasy_helper.cli import brain as brain_cli
from fantasy_helper.cli.fixtures import DRAFT_FIXTURE
from fantasy_helper.cli.main import app
from fantasy_helper.config import Settings
from fantasy_helper.domain.drafts import ReportDraft
from tests.fake_brain import FakeExecutor, ok
from tests.fake_servers import FakeClaude, FakeLangSmith, claude_body
from tests.unit.test_brain_cli import KEY, gateway
from tests.unit.test_brain_trace import post_parts

runner = CliRunner()
ANSWER = {
    "summary": "Add Dee Imaginary today.",
    "items": [
        {"candidate_id": "m1", "text": "Dee plays twice.", "challenge": None, "confidence": "high"},
        {
            "candidate_id": "m9",
            "text": "Not on the sheet.",
            "challenge": "n/a",
            "confidence": "low",
        },
    ],
}


@pytest.fixture(autouse=True)
def no_database(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the draft path must not open the database")

    monkeypatch.setattr(_common, "transaction", refuse)
    monkeypatch.setattr(_common, "require_db_and_key", refuse)
    monkeypatch.setattr(brain_cli, "transaction", refuse)
    from fantasy_helper.cli import fixtures as fixtures_cli

    monkeypatch.setattr(fixtures_cli, "transaction", refuse)
    monkeypatch.setattr(fixtures_cli, "require_db_and_key", refuse)


@pytest.fixture
def configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FH_ANTHROPIC_API_KEY", KEY)
    monkeypatch.setenv("LANGSMITH_API_KEY", "ls-test-KEY")
    monkeypatch.setenv("LANGSMITH_TRACING", "true")


def use(monkeypatch: pytest.MonkeyPatch, built: Gateway) -> list[Settings]:
    made: list[Settings] = []

    def make(settings: Settings, effort: str, **_kwargs: Any) -> Gateway:
        made.append(settings)
        return built

    monkeypatch.setattr(brain_cli, "make_gateway", make)
    return made


# --- fh brain draft -------------------------------------------------------------------------


def test_saying_no_sends_nothing(monkeypatch: pytest.MonkeyPatch, configured: None) -> None:
    made = use(monkeypatch, gateway(FakeExecutor(ok(ANSWER))))
    result = runner.invoke(app, ["brain", "draft"], input="\n")
    assert result.exit_code == 1
    assert "Nothing was sent" in result.output
    assert "most it can cost" in result.output
    assert made == []


def test_a_yes_shows_the_checked_draft_with_every_number_filled(
    monkeypatch: pytest.MonkeyPatch, configured: None
) -> None:
    executor = FakeExecutor(ok(GOOD_DAILY))
    use(monkeypatch, gateway(executor))
    result = runner.invoke(app, ["brain", "draft"], input="y\n")
    assert result.exit_code == 0, result.output
    assert "CHECKED DRAFT: passed the guardrails." in result.output
    assert "summary: A single move today, worth 9.5." in result.output
    assert "[m1] (high) Add Dee Imaginary for Ben Placeholder" in result.output
    shown = result.output.split("CHECKED DRAFT")[1].split("rejections by reason")[0]
    assert "{" not in shown  # every placeholder was filled
    assert "rejections by reason: none" in result.output
    assert "attempts: 1 of at most 3, rewrites: 0" in result.output
    assert KEY not in result.output
    assert len(executor.calls) == 1
    assert executor.calls[0].schema is ReportDraft
    assert executor.calls[0].prompt == made_up_request("x").prompt


def test_a_bad_draft_twice_shows_the_engine_only_report(
    monkeypatch: pytest.MonkeyPatch, configured: None
) -> None:
    executor = FakeExecutor(ok(ANSWER), ok(ANSWER))
    use(monkeypatch, gateway(executor))
    result = runner.invoke(app, ["brain", "draft"], input="y\n")
    assert result.exit_code == 0, result.output
    assert "ENGINE-ONLY REPORT: the draft was not used." in result.output
    assert "CHECKED DRAFT" not in result.output
    assert "Dee plays twice" not in result.output  # the rejected words are never shown
    assert "the engine's moves: 2" in result.output
    assert "add Dee Imaginary, drop Ben Placeholder: gains 9.5" in result.output
    assert "unknown_candidate" in result.output
    assert "attempts: 2 of at most 3, rewrites: 1" in result.output
    assert len(executor.calls) == 2
    assert "Dee plays twice" not in executor.calls[1].prompt  # the rewrite starts fresh


def test_a_failed_call_shows_the_engine_only_report(
    monkeypatch: pytest.MonkeyPatch, configured: None
) -> None:
    use(monkeypatch, gateway(FakeExecutor(RuntimeError(f"PROVIDER {KEY}"))))
    result = runner.invoke(app, ["brain", "draft"], input="y\n")
    assert result.exit_code == 0, result.output
    assert "ENGINE-ONLY REPORT" in result.output
    assert "CHECKED DRAFT" not in result.output
    assert KEY not in result.output


def test_no_key_fails_before_asking(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGSMITH_API_KEY", "ls-test-KEY")
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    made = use(monkeypatch, gateway(FakeExecutor(ok(ANSWER))))
    result = runner.invoke(app, ["brain", "draft"], input="y\n")
    assert result.exit_code == 1
    assert "Continue?" not in result.output
    assert made == []


# --- the real wiring, against fake servers on 127.0.0.1 --------------------------------------


def _fake_servers(
    monkeypatch: pytest.MonkeyPatch, answer: Any
) -> Iterator[tuple[FakeClaude, FakeLangSmith]]:
    body = claude_body(
        blocks=[
            {"type": "thinking", "thinking": "PRIVATE-THOUGHT", "signature": "SIG-xyz"},
            {"type": "text", "text": json.dumps(answer)},
        ]
    )
    body["id"] = "msg_01REALLOOKINGID"
    claude, ls = FakeClaude(body=body), FakeLangSmith("ok")
    monkeypatch.setenv("FH_ANTHROPIC_API_KEY", KEY)
    monkeypatch.setenv("LANGSMITH_API_KEY", "ls-test-KEY")
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_ENDPOINT", ls.url)
    real: Callable[..., Gateway] = brain_cli.make_gateway
    monkeypatch.setattr(
        brain_cli,
        "make_gateway",
        lambda settings, chosen, **kw: real(settings, chosen, claude_url=claude.url, **kw),
    )
    yield claude, ls
    claude.close()
    ls.close()


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[FakeClaude, FakeLangSmith]]:
    """Claude answers with a draft the guardrails accept."""
    yield from _fake_servers(monkeypatch, GOOD_DAILY)


@pytest.fixture
def bad_fakes(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[FakeClaude, FakeLangSmith]]:
    """Claude answers with a draft the guardrails reject."""
    yield from _fake_servers(monkeypatch, ANSWER)


def test_the_real_draft_is_traced_and_tagged_synthetic(
    fakes: tuple[FakeClaude, FakeLangSmith],
) -> None:
    claude, ls = fakes
    result = runner.invoke(app, ["brain", "draft"], input="y\n")
    assert result.exit_code == 0, result.output
    assert "CHECKED DRAFT" in result.output
    assert "PRIVATE-THOUGHT" not in result.output
    assert "setup: baseline   prompt: writer-draft-2" in result.output  # before it asks
    assert "setup: baseline   prompts: writer-draft-2\n" in result.output  # what was sent
    sent = claude.json_bodies()
    assert len(sent) == 1
    assert sent[0]["output_config"]["format"]["type"] == "json_schema"
    posts = post_parts(ls)
    assert posts  # the attempt was traced
    tags = {tag for p in posts for tag in p.get("tags") or []}
    for tag in ("league:synthetic", "setup:baseline", "prompt:writer-draft-2"):
        assert tag in tags, tag
    assert any(t.startswith("run:") for t in tags)
    # Only the gateway's attempt is traced: no untagged LangGraph runs.
    names = {p.get("name") for p in posts}
    assert not names & {"LangGraph", "write", "check", "rewrite", "measure"}, names


def test_the_real_rewrite_is_traced_with_its_own_prompt_version(
    bad_fakes: tuple[FakeClaude, FakeLangSmith],
) -> None:
    claude, ls = bad_fakes
    result = runner.invoke(app, ["brain", "draft"], input="y\n")
    assert result.exit_code == 0, result.output
    assert "ENGINE-ONLY REPORT" in result.output
    assert len(claude.json_bodies()) == 2  # one write, one rewrite, never more
    tags = {tag for p in post_parts(ls) for tag in p.get("tags") or []}
    assert {"prompt:writer-draft-2", "prompt:writer-rewrite-2"} <= tags
    assert "setup: baseline   prompts: writer-draft-2, writer-rewrite-2" in result.output


def test_recording_writes_only_the_redacted_body(
    bad_fakes: tuple[FakeClaude, FakeLangSmith], tmp_path: Path
) -> None:
    result = runner.invoke(
        app, ["fixtures", "record", "--draft", "--root", str(tmp_path)], input="y\n"
    )
    assert result.exit_code == 0, result.output
    written = (tmp_path / DRAFT_FIXTURE).read_text(encoding="utf-8")
    for leaked in ("msg_01", "PRIVATE-THOUGHT", "SIG-xyz", "thinking", '"id"', KEY):
        assert leaked not in written
    body = json.loads(written)
    assert [b["type"] for b in body["content"]] == ["text"]
    assert json.loads(body["content"][0]["text"]) == ANSWER
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert DRAFT_FIXTURE in manifest["files"]
    # m9 is reported, but the reply is still recorded: the fixture is a real reply, good or bad.
    assert "guardrail rejections (recorded anyway): unknown_candidate" in result.output
    assert len(bad_fakes[0].requests) == 1  # recording makes one call: no rewrite


def test_recording_writes_nothing_when_told_no(
    fakes: tuple[FakeClaude, FakeLangSmith], tmp_path: Path
) -> None:
    claude, _ls = fakes
    result = runner.invoke(
        app, ["fixtures", "record", "--draft", "--root", str(tmp_path)], input="n\n"
    )
    assert result.exit_code == 1
    assert not list(tmp_path.iterdir())
    assert claude.requests == []


def test_recording_writes_nothing_when_the_call_fails(
    fakes: tuple[FakeClaude, FakeLangSmith], tmp_path: Path
) -> None:
    claude, _ls = fakes
    claude.mode = "status:400"
    result = runner.invoke(
        app, ["fixtures", "record", "--draft", "--root", str(tmp_path)], input="y\n"
    )
    assert result.exit_code == 1
    assert "nothing written" in result.output
    assert not list(tmp_path.iterdir())


def test_recording_writes_nothing_when_the_redactor_slips(
    fakes: tuple[FakeClaude, FakeLangSmith], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fantasy_helper.brain import recording

    monkeypatch.setattr(recording, "redact_reply", lambda raw: json.loads(raw))
    result = runner.invoke(
        app, ["fixtures", "record", "--draft", "--root", str(tmp_path)], input="y\n"
    )
    assert result.exit_code == 1
    assert "nothing written" in result.output
    assert "msg_01REALLOOKINGID" not in result.output
    assert not list(tmp_path.iterdir())


def test_draft_and_only_cannot_be_combined(tmp_path: Path) -> None:
    result = runner.invoke(
        app, ["fixtures", "record", "--draft", "--only", "x.json", "--root", str(tmp_path)]
    )
    assert result.exit_code == 1
    assert "--only" in result.output


# --- fh brain preview and fh brain bad-drafts -------------------------------------------------


def test_preview_refuses_without_a_database(
    monkeypatch: pytest.MonkeyPatch, configured: None
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    made = use(monkeypatch, gateway(FakeExecutor(ok(GOOD_DAILY))))
    result = runner.invoke(app, ["brain", "preview"], input="y\n")
    assert result.exit_code == 1
    assert "DATABASE_URL is not set" in result.output
    assert made == []


def test_bad_drafts_judges_every_example_as_expected() -> None:
    result = runner.invoke(app, ["brain", "bad-drafts"])
    assert result.exit_code == 0, result.output
    assert "WRONG" not in result.output
    assert "33 of 33 judged as expected" in result.output
