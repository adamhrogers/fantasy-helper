"""The chance to win this week's matchup as a call, as both the daily and the weekly run log it
(ADR 0053).

One `CallType.MATCHUP_ODDS` recommendation per league and morning, under
`matchup_odds:{week}:{first day counted}`. The daily run starts first, so its row is usually the
one the weekly run finds: both build the call here, so there is one per morning whichever comes
first, as for the streaming moves (`pipeline.stream_calls`, ADR 0048).
"""

from datetime import datetime

from fantasy_helper.domain.facts import FactMatchup
from fantasy_helper.domain.recommendations import CallType, Claim, Recommendation
from fantasy_helper.domain.users import User
from fantasy_helper.facts.weekly import WeeklySheet
from fantasy_helper.pipeline.stream_calls import call_base


def odds_call(
    ws: WeeklySheet, matchup: FactMatchup | None, *, user: User, now: datetime
) -> tuple[str, Recommendation] | None:
    """The call and its dedupe key, or None when there is no chance to win to log. Needs a game
    left this week that hasn't tipped (the caller checks)."""
    if matchup is None or matchup.win_probability is None:
        return None
    m, p_win = matchup, matchup.win_probability
    return (
        f"matchup_odds:{ws.week}:{ws.from_day.isoformat()}",
        Recommendation.model_validate(
            call_base(ws, user, now)
            | {
                "call_type": CallType.MATCHUP_ODDS,
                "claim": Claim(
                    text=f"{p_win:.0%} to beat {m.opponent} "
                    f"(projected {m.my_points:.0f} to {m.their_points:.0f})"
                ),
                "expected_value": round(m.my_points - m.their_points, 1),
                "confidence": p_win,
                "baseline_call": Claim(text="A coin flip: 50%"),
                "detail": m.model_dump(mode="json") | {"week": ws.week},
            }
        ),
    )
