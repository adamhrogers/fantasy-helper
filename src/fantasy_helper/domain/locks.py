"""A lock the user tells the app about (ADR 0034).

In a lock-in league each starter counts one game a week, the one locked. The platform doesn't
show locks, so the user taps "I locked" on a lock-or-pass card. Not tapping is the pass: it
means "still thinking", and the card keeps asking until his next game tips off.
"""

from uuid import UUID

from fantasy_helper.domain._base import DomainModel, UtcDatetime


class GameLock(DomainModel):
    """One player's game, locked, in one league."""

    league_id: UUID
    player_id: UUID
    game_id: UUID
    locked_at: UtcDatetime
