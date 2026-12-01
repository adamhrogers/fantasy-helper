"""`fh brain check`: one traced, cost-limited call with made-up data (ADR 0038).

Nothing here is real: no player, team or league. It exists to prove the whole route (key,
request, answer check, cost, trace) before any real sheet goes through it. It is not the daily
report's draft.
"""

from pydantic import BaseModel, ConfigDict

from fantasy_helper.brain.gateway import LEAGUE_TAG_SYNTHETIC, BrainRequest
from fantasy_helper.brain.prompts import render

SETUP = "brain-check"

# The prompt is brain/prompts/check.txt (made up: no real player, team or league), versioned in
# the manifest like every other prompt (ADR 0045).


class CheckAnswer(BaseModel):
    """The small answer the check asks for."""

    model_config = ConfigDict(extra="forbid")

    player: str
    reason: str


def check_request(run_id: str) -> BrainRequest:
    return BrainRequest(
        rendered=render(SETUP, "check", "ask"),
        schema=CheckAnswer,
        run_id=run_id,
        league=LEAGUE_TAG_SYNTHETIC,
    )
