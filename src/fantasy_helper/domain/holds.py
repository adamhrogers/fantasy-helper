"""Why a league's calls were held for the day (ADR 0057).

A logged call can never be edited (ADR 0005), so a call built on data that failed a check isn't
made at all. The wording is shared by the app, the reports and the phone's notification, and names
no player or league (ADR 0011).
"""

from collections.abc import Sequence
from enum import StrEnum


class Hold(StrEnum):
    PLAYERS_UNMATCHED = "players_unmatched"
    SCORING_UNKNOWN = "scoring_unknown"
    GAMES_MISSING = "games_missing"
    PROJECTIONS_MISSING = "projections_missing"
    CHECK_FAILED = "check_failed"

    @property
    def why(self) -> str:
        return _WHY[self]


_WHY = {
    Hold.PLAYERS_UNMATCHED: "a player in this matchup couldn't be matched to a known player",
    Hold.SCORING_UNKNOWN: "this league scores something the app can't count yet",
    Hold.GAMES_MISSING: "this week's games aren't loaded",
    Hold.PROJECTIONS_MISSING: "too many players in this matchup have no projection",
    Hold.CHECK_FAILED: "the check of this league's data didn't finish",
}


def held_line(held: Sequence[Hold]) -> str:
    """One sentence for the app: "Today's calls are on hold: ..."."""
    return f"Today's calls are on hold: {'; '.join(h.why for h in held)}."
