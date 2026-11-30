"""Contract test: a real Claude reply to the made-up sheet, recorded by
`uv run fh fixtures record --draft`, parses through the real executor into a `ReportDraft`.

The recording is the body only: no message id, no thinking, no headers. The SDK expects an id, so
the test serves the recording with a placeholder one; the placeholder never reaches the file.
"""

import json
import uuid
from typing import Any

import pytest
from pydantic import SecretStr

from fantasy_helper.brain.draft import candidate_ids, made_up_request, made_up_sheet
from fantasy_helper.brain.gateway import ModelCall
from fantasy_helper.brain.live import LiveExecutor
from fantasy_helper.brain.recording import redact_reply, verify_clean
from fantasy_helper.cli.fixtures import DRAFT_FIXTURE
from fantasy_helper.domain.drafts import ReportDraft
from tests.contract.conftest import RECORDED
from tests.fake_servers import FakeClaude, claude_body, serving

NOT_RECORDED = (
    f"no recorded reply at tests/fixtures/recorded/{DRAFT_FIXTURE}: run "
    "`uv run fh fixtures record --draft` in your own Terminal (one paid call)"
)
# A STAND-IN, written by hand, not a real reply. It checks the path below until a real one exists.
STAND_IN_ANSWER = {
    "summary": "STAND-IN, not a real reply.",
    "items": [{"candidate_id": "m1", "text": "STAND-IN", "challenge": None, "confidence": "low"}],
}


def parse_through_the_executor(body: dict[str, Any]) -> ReportDraft:
    served = body | {"id": "msg_placeholder_for_the_sdk"}
    request = made_up_request("contract")
    with serving(FakeClaude(body=served)) as claude:
        result = LiveExecutor(SecretStr("sk-fake"), base_url=claude.url).execute(
            ModelCall(
                "claude-sonnet-5-5",
                "medium",
                request.max_tokens,
                60.0,
                request.prompt,
                ReportDraft,
                uuid.uuid4(),
            )
        )
    assert result.parsed is not None, "the reply did not parse as a ReportDraft"
    return ReportDraft.model_validate(result.parsed)


def test_the_recorded_reply_is_clean_and_parses_into_a_report_draft() -> None:
    path = RECORDED / DRAFT_FIXTURE
    if not path.exists():
        pytest.skip(NOT_RECORDED)
    body = json.loads(path.read_text(encoding="utf-8"))
    verify_clean(body)  # nothing that must not be saved slipped in
    draft = parse_through_the_executor(body)
    assert draft.items
    # It names only cards on the made-up sheet. (Shape problems are reported, not failures here:
    # a model may write long text, and the graph's measure step is what catches that.)
    assert set(draft.unknown_candidates(candidate_ids(made_up_sheet()))) == set()


def test_the_stand_in_takes_the_same_path() -> None:
    """STAND-IN: a hand-written reply, redacted like a real one, then parsed the same way."""
    raw = claude_body(text=json.dumps(STAND_IN_ANSWER))
    body = redact_reply(json.dumps(raw).encode())
    verify_clean(body)
    assert "id" not in body
    assert parse_through_the_executor(body) == ReportDraft.model_validate(STAND_IN_ANSWER)
