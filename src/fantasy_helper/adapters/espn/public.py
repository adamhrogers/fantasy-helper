"""ESPN Fantasy Basketball endpoints that need no login.

Endpoint and view names follow the community `espn-api` library. Findings from the M1 spike
(docs/spikes/m1-data-sources.md): the public player view carries per-stat **season**
projections (totals and per-game averages) and injury status, but no per-day projections.
"""

import json
from datetime import date
from typing import Any

import httpx

from fantasy_helper.adapters._http import RawResponse, get_limited, get_raw

SOURCE = "espn"
BASE = "https://lm-api-reads.fantasy.espn.com/apis/v3/games/fba/seasons/{season}"

MIN_PLAYERS = 300  # fewer than this in a full pull means the API changed or failed quietly
# ESPN's whole player pool was 1,100 on 2026-11-06. A pull that fills the limit may be cut off,
# and box scores are the single source of truth for every league (ADR 0022).
PLAYER_LIMIT = 1200
# ESPN projects only fantasy-relevant players: about 350 of 1,100 active on 2026-11-06.
# Deep-bench players still matter for their injury status and ownership.
MIN_PROJECTED = 250


# Not the Fantasy API, and undocumented (tested 2026-12-25): one player's news, newest first. It
# answers only for one player at a time.
NEWS = "https://site.api.espn.com/apis/fantasy/v2/games/fba/news/players"
NEWS_LIMIT = 50  # the most it returns; two weeks of a star's news, or a season of a bench player's


def season_info(client: httpx.Client, season: int) -> RawResponse:
    """Season metadata, including the current scoring period (ESPN counts days)."""
    return get_raw(client, source=SOURCE, dataset="season", url=BASE.format(season=season))


def players_projections(
    client: httpx.Client, season: int, *, limit: int = PLAYER_LIMIT
) -> RawResponse:
    """Players by ownership with season projections, current-season totals and injury status.

    The stats filter keeps only this season's actual and projected totals plus the latest
    game, which cuts the payload about tenfold. Game logs are fetched separately when needed:
    they never change, so they don't need daily snapshots.
    """
    player_filter = {
        "players": {
            "limit": limit,
            "sortPercOwned": {"sortPriority": 1, "sortAsc": False},
            "filterStatsForTopScoringPeriodIds": {
                "value": 1,
                "additionalValue": [f"00{season}", f"10{season}"],
            },
        }
    }
    return get_raw(
        client,
        source=SOURCE,
        dataset="players_projections",
        url=BASE.format(season=season) + "/segments/0/leaguedefaults/3",
        params={"view": "kona_player_info"},
        headers={"x-fantasy-filter": json.dumps(player_filter, separators=(",", ":"))},
    )


STATUS_PLAYERS = 500  # by ownership; the leagues roster about 150 between them


def player_statuses(client: httpx.Client, season: int) -> RawResponse:
    """`players_projections` cut down to what the check every 15 minutes needs (ADR 0073): who is
    hurt, among the players anyone would own. `mapper.map_injuries` reads both the same way."""
    player_filter = {
        "players": {
            "limit": STATUS_PLAYERS,
            "sortPercOwned": {"sortPriority": 1, "sortAsc": False},
            "filterStatsForTopScoringPeriodIds": {"value": 1, "additionalValue": []},
        }
    }
    return get_raw(
        client,
        source=SOURCE,
        dataset="player_statuses",
        url=BASE.format(season=season) + "/segments/0/leaguedefaults/3",
        params={"view": "kona_player_info"},
        headers={"x-fantasy-filter": json.dumps(player_filter, separators=(",", ":"))},
    )


GAME_LOG_DEPTH = 5  # each player's last 5 team games: last night, plus a cushion for missed runs
GAME_LOG_BACKFILL_DEPTH = 30  # enough for every game since opening night until about mid-November
MIN_GAME_LOG_PLAYERS = 300


def game_logs(
    client: httpx.Client, season: int, *, games: int = GAME_LOG_DEPTH, limit: int = PLAYER_LIMIT
) -> RawResponse:
    """Box scores: each player's last `games` team games, one stats entry per game.

    Entries are `statSourceId 0, statSplitTypeId 5`, keyed by the ESPN game ID (`externalId`),
    with the player's team for that game (`proTeamId`). A game the player sat out is still an
    entry, with no games-played stat and empty stats (M2 exploration, 2026-11-06). The depth
    counts the player's most recent entries, across seasons, not scoring days.
    """
    player_filter = {
        "players": {
            "limit": limit,
            "sortPercOwned": {"sortPriority": 1, "sortAsc": False},
            "filterStatsForTopScoringPeriodIds": {
                "value": games,
                "additionalValue": [f"00{season}", f"10{season}"],
            },
        }
    }
    return get_raw(
        client,
        source=SOURCE,
        dataset="game_logs",
        url=BASE.format(season=season) + "/segments/0/leaguedefaults/3",
        params={"view": "kona_player_info"},
        headers={"x-fantasy-filter": json.dumps(player_filter, separators=(",", ":"))},
    )


def player_news(client: httpx.Client, espn_id: str, *, timeout: float | None = None) -> RawResponse:
    """One player's news feed: RotoWire's notes, mixed with video clips and general columns. One
    try only: whatever is missed is fetched on the next run (`pipeline.news`)."""
    return get_raw(
        client,
        source=SOURCE,
        dataset="player_news",
        url=NEWS,
        params={"playerId": espn_id, "limit": str(NEWS_LIMIT)},
        attempts=1,
        timeout=timeout,
    )


def validate_game_logs(data: Any) -> str | None:
    players = data.get("players") if isinstance(data, dict) else None
    if not isinstance(players, list):
        return "no players list"
    with_games = sum(
        1
        for entry in players
        if any(s.get("statSplitTypeId") == 5 for s in entry.get("player", {}).get("stats", []))
    )
    if with_games < MIN_GAME_LOG_PLAYERS:
        return f"only {with_games} players have game entries (expected {MIN_GAME_LOG_PLAYERS}+)"
    return _truncated(players)


def _truncated(players: list[Any]) -> str | None:
    if len(players) >= PLAYER_LIMIT:
        return f"{len(players)} players fills the limit: the pull may be cut off (raise it)"
    return None


def pro_schedule(client: httpx.Client, season: int) -> RawResponse:
    """Every NBA team's schedule (game dates and IDs), for games per week."""
    return get_raw(
        client,
        source=SOURCE,
        dataset="pro_schedule",
        url=BASE.format(season=season),
        params={"view": "proTeamSchedules_wl"},
    )


ATHLETES = "https://sports.core.api.espn.com/v3/sports/basketball/nba/athletes"
MIN_ATHLETES = 400


def athletes(client: httpx.Client) -> RawResponse:
    """ESPN's public sports API (not Fantasy): every NBA athlete with a date of birth, under the
    same IDs ESPN Fantasy uses. Birth dates make identity matching trade-proof (ADR 0018)."""
    return get_raw(
        client,
        source=SOURCE,
        dataset="athletes",
        url=ATHLETES,
        params={"limit": "20000", "active": "true"},
    )


def validate_athletes(data: Any) -> str | None:
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list) or len(items) < MIN_ATHLETES:
        return f"only {len(items) if isinstance(items, list) else 0} athletes"
    if sum(1 for i in items if i.get("dateOfBirth")) < len(items) // 2:
        return "most athletes have no date of birth"
    return None


def validate_season(data: Any) -> str | None:
    if not isinstance(data, dict) or "currentScoringPeriod" not in data:
        return "season info is missing currentScoringPeriod"
    return None


def validate_players(data: Any) -> str | None:
    players = data.get("players") if isinstance(data, dict) else None
    if not isinstance(players, list):
        return "no players list"
    if len(players) < MIN_PLAYERS:
        return f"only {len(players)} players (expected at least {MIN_PLAYERS})"
    projected = sum(
        1
        for entry in players
        if any(s.get("statSourceId") == 1 for s in entry.get("player", {}).get("stats", []))
    )
    if projected < MIN_PROJECTED:
        return f"only {projected} players have projections (expected at least {MIN_PROJECTED})"
    return _truncated(players)


def validate_schedule(data: Any) -> str | None:
    teams = data.get("settings", {}).get("proTeams") if isinstance(data, dict) else None
    if not isinstance(teams, list) or len(teams) < 30:
        return "pro team schedule has fewer than 30 teams"
    return None


def item_count(data: Any) -> int:
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        return len(data["items"])
    if isinstance(data, dict) and isinstance(data.get("players"), list):
        return len(data["players"])
    if isinstance(data, dict) and isinstance(data.get("settings", {}).get("proTeams"), list):
        return len(data["settings"]["proTeams"])
    return 1


# Undocumented, no login (first read 2026-12-31): every listed player with his body part, a comment
# and the date ESPN expects him back.
INJURIES = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries"
INJURIES_MAX_BYTES = 20_000_000  # it was 1.3 MB
# Fewer than this in the regular season can't be the whole list: there were 116 on 2026-12-31.
MIN_LISTED = 30
REGULAR_SEASON = ((10, 25), (4, 10))  # month and day, a little inside the real one


def injuries(client: httpx.Client) -> RawResponse:
    return get_limited(
        client, source=SOURCE, dataset="injuries", url=INJURIES, max_bytes=INJURIES_MAX_BYTES
    )


def listed_injuries(data: Any) -> list[Any]:
    """Every team's listed players in one list. Empty when the answer has another shape."""
    teams = data.get("injuries") if isinstance(data, dict) else None
    if not isinstance(teams, list):
        return []
    found = (team.get("injuries") for team in teams if isinstance(team, dict))
    return [entry for listed in found if isinstance(listed, list) for entry in listed]


def validate_injuries(data: Any, today: date) -> str | None:
    """Outside the regular season a day can list nobody, so a short list is only wrong during it.
    One in which most players have no return date is always wrong: the date is what this is saved
    for. `today` is the NBA's Eastern day."""
    if not isinstance(data, dict) or not isinstance(data.get("injuries"), list):
        return "no injuries list"
    listed = listed_injuries(data)
    if data["injuries"] and not listed:
        return "teams without any listed player"
    starts, ends = REGULAR_SEASON
    in_season = (today.month, today.day) >= starts or (today.month, today.day) <= ends
    if in_season and len(listed) < MIN_LISTED:
        return f"only {len(listed)} listed players (expected at least {MIN_LISTED})"
    dated = sum(1 for e in listed if isinstance(e, dict) and _return_date(e))
    if dated * 2 < len(listed):
        return f"only {dated} of {len(listed)} listed players have a return date"
    return None


def _return_date(entry: dict[str, Any]) -> Any:
    details = entry.get("details")
    return details.get("returnDate") if isinstance(details, dict) else None
