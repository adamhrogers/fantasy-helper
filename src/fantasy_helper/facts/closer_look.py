"""A closer look at a few players for the chat (ADR 0068): the reasons behind a number, which a
card of numbers leaves out. His next games, what he has done and is worth from here on, the
regulars on his team who may not play, and the news about him.

It never reads the user's takes: the chat makes its own call before it hears his.
"""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from uuid import UUID

from sqlalchemy.orm import Session

from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.league import ScoringRules
from fantasy_helper.domain.projections import InjuryStatus
from fantasy_helper.facts import player_numbers
from fantasy_helper.facts.player_numbers import PlayerNumbers
from fantasy_helper.facts.teammates import MissingTeammate, may_not_play
from fantasy_helper.storage.repositories import nba, news, players
from fantasy_helper.storage.tables import PlayerGameStatRow

DAYS = 7  # how far ahead his games are listed, today included
NOTES, NOTE_CHARS = 3, 600


@dataclass(frozen=True)
class NewsNote:
    day: date  # published, in the NBA's time zone
    headline: str
    text: str  # the provider's words, on one line and cut to `NOTE_CHARS`


@dataclass(frozen=True)
class CloserLook:
    player_id: UUID
    name: str
    team: str | None
    status: str
    status_note: str | None
    next_games: tuple[tuple[date, str], ...]  # the day, and "vs LAL" or "at LAL"
    numbers: PlayerNumbers
    teammates: tuple[MissingTeammate, ...]
    news: tuple[NewsNote, ...]  # this season's, newest first


def load_closer_look(
    session: Session,
    player_ids: Sequence[UUID],
    *,
    now: datetime,
    scoring: ScoringRules | None = None,
) -> list[CloserLook] | None:
    """In the order asked for, leaving out ids that aren't players. None between seasons."""
    season = nba.season_under_way(session, now)
    if season is None:
        return None
    today = now.astimezone(NBA_TIMEZONE).date()
    asked = players.profiles(session, list(player_ids))
    teams = {team for _, team, _ in asked.values() if team}
    everyone = asked | players.on_teams(session, teams)

    past: dict[UUID, list[PlayerGameStatRow]] = defaultdict(list)  # oldest first
    for row in nba.box_scores(session, season, sorted(everyone)):
        if row.game_date < today:
            past[row.player_id].append(row)
    health = nba.latest_injuries(session, sorted(everyone), as_of=now)
    ahead: dict[str, list[tuple[date, str]]] = defaultdict(list)
    for _, tip, day, home, away in nba.games_between(
        session, season, today, today + timedelta(days=DAYS - 1)
    ):
        if tip > now:
            ahead[home].append((day, f"vs {away}"))
            ahead[away].append((day, f"at {home}"))
    notes = news.newest(session, list(asked), as_of=now, season=season, limit=NOTES)

    looks = []
    for pid in player_ids:
        if pid not in asked:
            continue
        name, team, _ = asked[pid]
        status, status_note = health.get(pid, (InjuryStatus.ACTIVE.value, None))
        looks.append(
            CloserLook(
                player_id=pid,
                name=name,
                team=team,
                status=status,
                status_note=status_note,
                next_games=tuple(ahead.get(team or "", ())),
                numbers=player_numbers.load(session, pid, now=now, scoring=scoring),
                teammates=tuple(
                    may_not_play(pid, team, past=past, profiles=everyone, health=health)
                ),
                news=tuple(
                    NewsNote(
                        day=n.published_at.astimezone(NBA_TIMEZONE).date(),
                        headline=_one_line(n.headline),
                        text=_cut(_one_line(n.body or "")),
                    )
                    for n in notes.get(pid, ())
                ),
            )
        )
    return looks


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _cut(text: str) -> str:
    return text if len(text) <= NOTE_CHARS else text[: NOTE_CHARS - 1] + "…"
