"""A lock the user tells the app about (ADR 0034).

In a lock-in league each starter counts one game a week, the one locked. The platform doesn't
show locks, so the user taps "I locked" on a lock-or-pass card. Not tapping is the pass: it
means "still thinking", and the card keeps asking until his next game tips off.
"""

from collections.abc import Collection, Iterable
from uuid import UUID

from fantasy_helper.domain._base import DomainModel, UtcDatetime


class GameLock(DomainModel):
    """One player's game, locked, in one league."""

    league_id: UUID
    player_id: UUID
    game_id: UUID
    locked_at: UtcDatetime


def first_locked_game(taps: Iterable[UUID], qualifying: Collection[UUID]) -> UUID | None:
    """The game a player's week counts: the first one tapped (`taps` in tap order) among the
    games that qualify. Both the daily and the weekly reports use this, so they never disagree
    (ADR 0034: with two taps in one week, the first wins).

    The caller decides what qualifies: a game of the player's own this week, finished before
    today, that he played, with its box score in."""
    return next((game_id for game_id in taps if game_id in qualifying), None)
