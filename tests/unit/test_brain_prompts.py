"""The packaged prompts, their manifest and the setups (M4 A4, ADR 0045). A prompt's text can't
change without a new version, every request the brain sends is a manifest prompt named by its
setup and version, and the sheet goes last. No model call."""

import re
import shutil
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel
from typer.testing import CliRunner

from fantasy_helper.brain import prompts
from fantasy_helper.brain.bad_drafts import GOOD_DAILY
from fantasy_helper.brain.briefing import brief
from fantasy_helper.brain.check import check_request
from fantasy_helper.brain.draft import draft_prompt, made_up_sheet, rewrite_prompt
from fantasy_helper.brain.gateway import AttemptHook, BrainRequest, GatewayResult, Outcome
from fantasy_helper.brain.graph import run_writer
from fantasy_helper.brain.prompts import (
    PromptCatalogError,
    RenderedPrompt,
    catalog,
    load,
    render,
    sha256,
)
from fantasy_helper.cli.main import app
from fantasy_helper.config.settings import BRAIN_ROLES, Settings, role_model
from fantasy_helper.domain.drafts import ReportDraft

PACKAGE = Path(prompts.__file__).parent
SHEET_MARKER = "The briefing (JSON):"


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """A copy of the packaged prompts to break."""
    copy = tmp_path / "prompts"
    shutil.copytree(PACKAGE, copy, ignore=shutil.ignore_patterns("*.py", "__pycache__"))
    return copy


# --- the manifest -------------------------------------------------------------------------------


def test_the_packaged_catalog_loads_and_every_file_matches_its_latest_version() -> None:
    found = catalog()
    assert set(found.setups) == {"baseline", "brain-check", "chat", "pick"}
    for name, prompt in found.prompts.items():
        assert sha256((PACKAGE / f"{name}.txt").read_bytes()) == prompt.sha256, name
        assert [v.version for v in prompt.versions] == list(range(1, prompt.version + 1))


def test_a_changed_prompt_without_a_new_version_is_refused_with_the_entry_to_add(
    folder: Path,
) -> None:
    path = folder / "writer-draft.txt"
    path.write_bytes(path.read_bytes() + b"One more rule.\n")
    with pytest.raises(PromptCatalogError) as caught:
        load(folder)
    message = str(caught.value)
    latest = catalog().prompts["writer-draft"].version
    assert "writer-draft.txt changed" in message
    assert f"[[writer-draft]]\nversion = {latest + 1}\n" in message
    assert f'sha256 = "{sha256(path.read_bytes())}"' in message


def test_the_entry_it_asks_for_is_enough(folder: Path) -> None:
    path = folder / "writer-draft.txt"
    path.write_bytes(path.read_bytes() + b"One more rule.\n")
    with pytest.raises(PromptCatalogError) as caught:
        load(folder)
    entry = re.search(r"\[\[writer-draft\]\]\n.*?why = \"[^\"]*\"\n", str(caught.value), re.S)
    assert entry is not None
    manifest = folder / "manifest.toml"
    text = manifest.read_text(encoding="utf-8")
    last = text.index("[[writer-rewrite]]")  # writer-draft's entries end before it
    manifest.write_text(text[:last] + entry.group(0) + "\n" + text[last:], encoding="utf-8")
    assert (
        load(folder).prompts["writer-draft"].version
        == catalog().prompts["writer-draft"].version + 1
    )


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda f: (f / "extra.txt").write_text("hi\n"), "files without entries"),
        (lambda f: (f / "check.txt").unlink(), "entries without files"),
        (lambda f: _edit(f / "manifest.toml", "version = 2", "version = 3"), "run 1, 2, 3"),
        (lambda f: _edit(f / "setups/baseline.toml", '"writer-draft"', '"nope"'), "names no"),
        (lambda f: _edit(f / "setups/baseline.toml", "roles.writer", "roles.editor"), "not a role"),
        (lambda f: (f / "setups/brain-check.toml").unlink(), "no setup uses"),
    ],
)
def test_a_catalog_that_does_not_agree_is_refused(folder: Path, change: Any, message: str) -> None:
    change(folder)
    with pytest.raises(PromptCatalogError, match=message):
        load(folder)


def _edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


# --- rendering ----------------------------------------------------------------------------------


def test_only_render_makes_a_rendered_prompt() -> None:
    with pytest.raises(TypeError, match="only by render"):
        RenderedPrompt(text="anything", setup="baseline", role="writer", name="x", version=1)


def test_render_takes_every_placeholder_and_nothing_else() -> None:
    with pytest.raises(PromptCatalogError, match="takes"):
        render("brain-check", "check", "ask", extra="1")
    with pytest.raises(PromptCatalogError, match="takes"):
        render("baseline", "writer", "draft", report="daily")


@pytest.mark.parametrize(
    ("setup", "role", "step"),
    [("nope", "writer", "draft"), ("baseline", "check", "ask"), ("baseline", "writer", "nope")],
)
def test_an_unknown_setup_role_or_step_is_refused(setup: str, role: str, step: str) -> None:
    with pytest.raises(PromptCatalogError):
        render(setup, role, step)


def test_the_stable_rules_come_first_then_the_sheet_then_only_this_attempts_problems() -> None:
    b = brief(made_up_sheet())
    sheet = f"{SHEET_MARKER}\n{b.model_view_json()}\n"
    draft = draft_prompt(b).text
    assert draft.endswith(sheet)  # nothing follows the sheet
    assert draft.count(SHEET_MARKER) == draft.count(b.model_view_json()) == 1  # and only there
    rewrite = rewrite_prompt(b, ["a problem"]).text
    assert rewrite.startswith(draft)  # the same rules and sheet, word for word
    assert rewrite.removeprefix(draft).rstrip().endswith("- a problem")  # then the problems only


# --- setups and roles ---------------------------------------------------------------------------


def test_every_setup_role_has_a_model_and_the_default_is_sonnet_at_medium() -> None:
    roles = {r for s in catalog().setups.values() for r in s.roles}
    assert roles <= set(BRAIN_ROLES)
    for role in BRAIN_ROLES:
        found = role_model(Settings(), role)
        assert (found.model, found.effort) == ("claude-sonnet-5-6", "medium")
    with pytest.raises(KeyError):
        role_model(Settings(), "editor")


def test_the_check_is_the_brain_check_setup() -> None:
    rendered = check_request("r").rendered
    assert (rendered.setup, rendered.role, rendered.label) == ("brain-check", "check", "check-1")


# --- what the graph sends -----------------------------------------------------------------------


class _Model:
    """Answers with a bad draft, then a good one, so the graph sends both of its steps."""

    def __init__(self) -> None:
        self.requests: list[BrainRequest] = []

    def run(
        self, request: BrainRequest, *, max_attempts: int = 2, on_attempt: AttemptHook | None = None
    ) -> GatewayResult:
        self.requests.append(request)
        item = {"candidate_id": "m1", "text": "Add {p2}: 7 more games.", "confidence": "high"}
        bad = {**GOOD_DAILY, "items": [{**item, "challenge": None}]}  # a typed digit
        reply = bad if len(self.requests) == 1 else GOOD_DAILY
        answer: BaseModel = ReportDraft.model_validate(reply)
        return GatewayResult(Outcome.OK, answer, (), Decimal("0.01"), None)


def test_every_prompt_the_graph_sends_is_a_baseline_manifest_prompt() -> None:
    model, b = _Model(), brief(made_up_sheet())
    result = run_writer(model, b, "run-1", "synthetic")
    assert result.rewrites == 1
    assert result.setup == "baseline"
    sent = [r.rendered for r in model.requests]
    assert result.prompts == tuple(r.label for r in sent) == ("writer-draft-4", "writer-rewrite-4")
    for rendered in sent:
        assert (rendered.setup, rendered.role) == ("baseline", "writer")
        prompt = catalog().prompts[rendered.name]
        assert rendered.version == prompt.version
        assert rendered.text.startswith(prompt.template.split("$", 1)[0])  # the manifest's text
        assert f"{SHEET_MARKER}\n{b.model_view_json()}\n" in rendered.text


# --- fh brain setup -----------------------------------------------------------------------------


def test_fh_brain_setup_lists_each_setup_role_model_and_prompt() -> None:
    result = CliRunner().invoke(app, ["brain", "setup"])
    assert result.exit_code == 0, result.output
    assert "setup baseline:" in result.output
    assert "role writer: model claude-sonnet-5-6, effort medium" in result.output
    draft = catalog().prompts["writer-draft"]
    assert f"draft: writer-draft-4  sha256 {draft.sha256[:12]}" in result.output
    assert "ask: check-1" in result.output
