"""What `fh brain preview` loads (M4 A3): the latest saved weekly sheet of one league, briefed with
every name the database knows, so the guardrails can catch a player who isn't on the sheet.

It reads in a read-only transaction and returns plain data; the paid call happens after the
transaction is closed. Nothing on this path writes to the database.
"""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from fantasy_helper.brain.briefing import Briefing, brief
from fantasy_helper.domain.facts import FactSheet, SheetKind
from fantasy_helper.storage.repositories import leagues, players, read_models, users


class PreviewError(Exception):
    """Nothing to preview; the message says why, with no league data beyond ids."""


@dataclass(frozen=True)
class PreviewInput:
    league_id: UUID
    sheet_id: UUID
    as_of: datetime
    briefing: Briefing


def load_preview(session: Session, league_id: UUID | None) -> PreviewInput:
    """The owner's league (`league_id`, or the only one) and its latest weekly sheet, briefed.
    Run it first in its transaction: it makes the transaction read-only."""
    # Must be the transaction's first statement: Postgres then refuses any write in it.
    session.execute(text("SET TRANSACTION READ ONLY"))
    owner = users.get_owner(session)
    if owner is None:
        raise PreviewError("no user yet: run `fh league add` first")
    owned = leagues.list_for_user(session, owner.id)
    if league_id is not None:
        owned = [league for league in owned if league.id == league_id]
        if not owned:
            raise PreviewError(f"no league {league_id} for the owner")
    if len(owned) != 1:
        ids = ", ".join(str(league.id) for league in owned) or "(none)"
        raise PreviewError(f"{len(owned)} leagues; pass --league with one of: {ids}")
    league = owned[0]
    sheet = read_models.latest_fact_sheet(session, league.id, SheetKind.WEEKLY.value)
    if not isinstance(sheet, FactSheet):
        raise PreviewError(f"no saved weekly sheet for league {league.id}: run `fh run weekly`")
    names = players.known_names(session)
    briefing = brief(
        sheet, player_names=names.players, team_names=names.teams, team_codes=names.codes
    )
    return PreviewInput(league.id, sheet.id, sheet.as_of, briefing)
