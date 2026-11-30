"""`fh brain check`: one traced, cost-limited call with made-up data (ADR 0038).

Nothing here is real: no player, team or league. It exists to prove the whole route (key,
request, answer check, cost, trace) before any real sheet goes through it. It is not the daily
report's draft.
"""

from pydantic import BaseModel, ConfigDict

from fantasy_helper.brain.gateway import LEAGUE_TAG_SYNTHETIC, BrainRequest

SETUP = "brain-check"
PROMPT_VERSION = "check-1"

# Made up: the names below are not real players or teams.
_SHEET = """\
Team: Example Owls. Week 3 of a made-up league.
Roster (made up):
- Ada Example: 24.5 points per game, available, 71 percent owned
- Ben Placeholder: 12.0 points per game, available, 40 percent owned
- Cy Sample: 18.2 points per game, on the bench, 88 percent owned
"""

PROMPT = (
    "You are checking a plumbing test with made-up data. Read the sheet and answer in the schema.\n"
    "Pick the player with the highest points per game, copy the name exactly, and give a one-"
    "sentence reason that uses only numbers from the sheet.\n\n" + _SHEET
)


class CheckAnswer(BaseModel):
    """The small answer the check asks for."""

    model_config = ConfigDict(extra="forbid")

    player: str
    reason: str


def check_request(run_id: str) -> BrainRequest:
    return BrainRequest(
        prompt=PROMPT,
        schema=CheckAnswer,
        run_id=run_id,
        setup=SETUP,
        prompt_version=PROMPT_VERSION,
        league=LEAGUE_TAG_SYNTHETIC,
    )
