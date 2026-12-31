"""Finding a player by typing part of his name."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.orm import Session

from fantasy_helper.domain.player import IdSource
from fantasy_helper.identity.names import normalize_name
from fantasy_helper.storage.repositories import players

MIN_LETTERS = 2
MOST_FOUND = 8


@dataclass(frozen=True)
class FoundPlayer:
    id: UUID
    name: str
    team: str | None
    positions: tuple[str, ...]
    espn_id: str | None


def matches(name: str, typed: str) -> bool:
    """Whether every word typed starts a word of the name: "mur boy" finds Murray-Boyles. Accents,
    periods and apostrophes don't matter."""
    words = normalize_name(name).split()
    return all(any(word.startswith(part) for word in words) for part in typed.split())


def find_players(session: Session, typed: str) -> list[FoundPlayer]:
    """The first few players that match, those on an NBA team first, then by name."""
    wanted = normalize_name(typed)
    if len(wanted.replace(" ", "")) < MIN_LETTERS:
        return []
    found = [
        row for row in players.load_players(session).values() if matches(row.full_name, wanted)
    ]
    found.sort(key=lambda row: (row.nba_team is None, row.full_name, row.id))
    found = found[:MOST_FOUND]
    espn = players.external_ids(session, [row.id for row in found], IdSource.ESPN)
    return [
        FoundPlayer(row.id, row.full_name, row.nba_team, tuple(row.positions), espn.get(row.id))
        for row in found
    ]
