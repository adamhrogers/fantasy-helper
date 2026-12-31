"""What Carter is told about a week, a matchup and a refused lookup (ADR 0071), with made-up
lookups. The real ones are covered against Postgres in tests/integration/test_chat.py."""

from collections.abc import Mapping
from typing import Any
from uuid import UUID

import pytest

from fantasy_helper.domain.chat import ChatKind, ChatReading, LookupRefusedError
from fantasy_helper.pipeline.chat_facts import WhoIsThatError, gather

CONTEXT: dict[str, Any] = {
    "scoring": {
        "type": "points",
        "points_per_stat": {"pts": 1.0, "to": -0.5},
        "bonuses": [{"stat": "pts", "at_least": 40, "points": 2.0}],
    },
    "rules": {"lineup": "lock_in"},
    "week": {
        "week": 9,
        "as_of": "2026-12-21T11:20:00+00:00",
        "my_games_left": 30,
        "my_startable_left": 24,
        "adds": {"allowed": 4, "left": 3},
        "matchup": {
            "opponent": "The Others",
            "my_expected": 900.5,
            "their_expected": 880.0,
            "my_banked": 100.0,
            "their_banked": 90.0,
            "win_probability": 0.62,
        },
    },
}


def person(n: int, name: str, team: str | None = "BOS") -> dict[str, Any]:
    return {"id": str(UUID(int=n)), "name": name, "team": team, "pos": ["PG"]}


PEOPLE = {
    "Fiction": [person(1, "Al Fiction"), person(2, "Bo Fiction")],
    "Al Fiction": [person(1, "Al Fiction"), person(3, "Al Fictional")],
    "Old Name": [person(4, "Old Name", None), person(5, "Old Name")],
}


def look(tool: str, args: Mapping[str, Any]) -> dict[str, Any]:
    if tool == "get_league_context":
        return CONTEXT
    if tool == "get_rest_of_season":
        raise LookupRefusedError("the season is too young to judge")
    if tool == "search_players":
        return {"results": [{"query": n, "matches": PEOPLE.get(n, [])} for n in args["names"]]}
    if tool in {"get_player_cards", "get_player_outlook"}:
        return {"players": []}
    raise AssertionError(tool)


def reading(kind: ChatKind, *players: str) -> ChatReading:
    return ChatReading(kind=kind, same_subject=False, players=players, giving_up=())


def test_the_league_the_week_and_the_matchup_in_plain_lines() -> None:
    question = gather(reading(ChatKind.LEAGUE), look, league_id="l")
    assert [f.text for f in question.facts] == [
        "A points league. Scoring: pts 1, to -0.5. Bonus: 2 for 40 points."
        " Each player's one locked game counts each week.",
        "Week 9, as saved Mon Dec 21, 6:20 AM Eastern: your players have 30 games left, "
        "24 of them in a starting spot. Adds left: 3 of 4.",
        "Your matchup against The Others, projected to finish: you 900.5, them 880."
        " Of that, already banked: you 100, them 90. Your chance to win: 62%.",
    ]
    assert question.missing == (
        "what everyone is worth from here on (the season is too young to judge)",
    )


def test_it_asks_back_instead_of_guessing() -> None:
    with pytest.raises(WhoIsThatError, match="can't find Zed"):
        gather(reading(ChatKind.PLAYER, "Zed"), look, league_id="l")
    with pytest.raises(WhoIsThatError, match="Which player"):
        gather(reading(ChatKind.PLAYER), look, league_id="l")
    with pytest.raises(WhoIsThatError, match=r"Al Fiction \(BOS\) or Bo Fiction \(BOS\)"):
        gather(reading(ChatKind.PLAYER, "Fiction"), look, league_id="l")
    with pytest.raises(WhoIsThatError, match="4 players at a time"):
        gather(reading(ChatKind.START, "A", "B", "C", "D", "E"), look, league_id="l")
    with pytest.raises(WhoIsThatError, match="Who would you give up"):
        gather(reading(ChatKind.TRADE), look, league_id="l")


def test_an_exact_name_or_the_one_with_a_team_is_not_unclear() -> None:
    question = gather(reading(ChatKind.PLAYER, "Al Fiction", "Old Name"), look, league_id="l")
    assert [p.player_id.int for p in question.players] == [1, 5]


def test_talk_goes_on_without_a_player_the_app_does_not_know() -> None:
    names = ("Zed", "Fiction", "Al Fiction", "Old Name", "One Too Many")
    question = gather(reading(ChatKind.TALK, *names), look, league_id="l")
    assert [p.name for p in question.players] == ["Al Fiction", "Old Name"]
    assert question.missing[:3] == (
        "facts about Zed (the app has no such player)",
        "facts about Fiction (it could be Al Fiction (BOS) or Bo Fiction (BOS))",
        "facts about One Too Many (too many players for one message)",
    )
