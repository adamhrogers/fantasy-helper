"""The chance to win this week's matchup as a call, as both the daily and the weekly run log it
(ADR 0054).

One `CallType.MATCHUP_ODDS` recommendation per league and morning, under
`matchup_odds:{week}:{first day counted}`. The daily run starts first, so its row is usually the
one the weekly run finds: both build the call here, so there is one per morning whichever comes
first, as for the streaming moves (`pipeline.stream_calls`, ADR 0048).

The run that comes second may have fresher facts, so it would work out a slightly different
chance. It shows the logged one (`logged_forecast`): a number on a screen or a card is always the
one that gets graded.
"""

from datetime import datetime
from typing import Any

from fantasy_helper.domain.facts import FactMatchup
from fantasy_helper.domain.recommendations import CallType, Claim, Recommendation
from fantasy_helper.domain.totals import RunningTotals
from fantasy_helper.domain.users import User
from fantasy_helper.facts.weekly import WeeklySheet
from fantasy_helper.pipeline.stream_calls import call_base


def odds_key(ws: WeeklySheet) -> str:
    return f"matchup_odds:{ws.week}:{ws.from_day.isoformat()}"


def odds_call(
    ws: WeeklySheet,
    matchup: FactMatchup | None,
    totals: RunningTotals | None,
    *,
    user: User,
    now: datetime,
) -> tuple[str, Recommendation] | None:
    """The call and its dedupe key, or None when there is no chance to win to log. Needs a game
    left this week that hasn't tipped (the caller checks)."""
    if matchup is None or matchup.win_probability is None:
        return None
    m, p_win = matchup, matchup.win_probability
    return (
        odds_key(ws),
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
                "detail": m.model_dump(mode="json")
                | {
                    "week": ws.week,
                    "totals": None if totals is None else totals.model_dump(mode="json"),
                },
            }
        ),
    )


def logged_forecast(
    call: Recommendation, totals: RunningTotals | None
) -> tuple[FactMatchup, RunningTotals | None]:
    """The matchup and the graph as they were when the call was logged. `totals` is this run's own
    graph, for a call logged before the graph was saved with it."""
    saved: dict[str, Any] = {k: v for k, v in call.detail.items() if k not in ("week", "totals")}
    if "totals" in call.detail:
        graph = call.detail["totals"]
        totals = None if graph is None else RunningTotals.model_validate(graph)
    return FactMatchup.model_validate(saved), totals
