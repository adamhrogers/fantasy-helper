"""`fh brain draft` and `fh fixtures record --draft`: they ask first, show the draft as NOT
CHECKED, never open the database, and write only a redacted, verified reply body."""

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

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


def test_a_yes_shows_the_draft_marked_not_checked(
    monkeypatch: pytest.MonkeyPatch, configured: None
) -> None:
    executor = FakeExecutor(ok(ANSWER))
    use(monkeypatch, gateway(executor))
    result = runner.invoke(app, ["brain", "draft"], input="y\n")
    assert result.exit_code == 0, result.output
    assert "NOT CHECKED" in result.output
    assert "[m1] (high) Dee plays twice." in result.output
    assert "against: n/a" in result.output
    assert "'m9', which isn't on the sheet" in result.output
    assert KEY not in result.output
    assert executor.calls[0].schema is ReportDraft
    assert executor.calls[0].prompt == made_up_request("x").prompt


def test_a_failed_draft_exits_non_zero_and_shows_no_draft(
    monkeypatch: pytest.MonkeyPatch, configured: None
) -> None:
    use(monkeypatch, gateway(FakeExecutor(RuntimeError(f"PROVIDER {KEY}"))))
    result = runner.invoke(app, ["brain", "draft"], input="y\n")
    assert result.exit_code == 1
    assert "NOT CHECKED" not in result.output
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


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[FakeClaude, FakeLangSmith]]:
    body = claude_body(
        blocks=[
            {"type": "thinking", "thinking": "PRIVATE-THOUGHT", "signature": "SIG-xyz"},
            {"type": "text", "text": json.dumps(ANSWER)},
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


def test_the_real_draft_is_traced_and_tagged_synthetic(
    fakes: tuple[FakeClaude, FakeLangSmith],
) -> None:
    claude, ls = fakes
    result = runner.invoke(app, ["brain", "draft"], input="y\n")
    assert result.exit_code == 0, result.output
    assert "NOT CHECKED" in result.output
    assert "PRIVATE-THOUGHT" not in result.output
    sent = claude.json_bodies()
    assert len(sent) == 1
    assert sent[0]["output_config"]["format"]["type"] == "json_schema"
    posts = post_parts(ls)
    assert posts  # the attempt was traced
    tags = {tag for p in posts for tag in p.get("tags") or []}
    for tag in ("league:synthetic", "setup:baseline", "prompt:baseline-draft-1"):
        assert tag in tags, tag
    assert any(t.startswith("run:") for t in tags)
    # Only the gateway's attempt is traced: no untagged LangGraph runs.
    names = {p.get("name") for p in posts}
    assert not names & {"LangGraph", "write", "measure"}, names


def test_recording_writes_only_the_redacted_body(
    fakes: tuple[FakeClaude, FakeLangSmith], tmp_path: Path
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
    assert "shape problem" in result.output  # m9 is reported, but the reply is still recorded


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
