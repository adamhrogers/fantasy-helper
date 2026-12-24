"""What `fh brain preview` loads (M4 A3, B2): the latest saved weekly or daily sheet of one
league, briefed with every name the database knows, so the guardrails can catch a player who
isn't on the sheet.

It reads in a read-only transaction and returns plain data, with what earlier previews of the
same report date cost and any draft one of them saved for exactly these inputs (ADR 0047). The
paid call happens after that transaction is closed. The only writes are the attempt log's: each
attempt is saved in a short transaction of its own. A preview never saves a report, a call in the
registry or a grade.
"""

from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from fantasy_helper.domain.brain_attempts import AttemptPurpose
from fantasy_helper.domain.facts import SheetKind
from fantasy_helper.pipeline.writer_runs import SavedDraft, WriterInput, saved_draft, writer_input
from fantasy_helper.storage.repositories import brain_attempts, leagues, players, read_models, users


class PreviewError(Exception):
    """Nothing to preview; the message says why, with no league data beyond ids."""


def load_preview(
    session: Session, league_id: UUID | None, kind: SheetKind = SheetKind.WEEKLY
) -> WriterInput:
    """The owner's league (`league_id`, or the only one) and its latest saved sheet of this kind,
    briefed. Run it first in its transaction: it makes the transaction read-only."""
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
        ids = "".join(f"\n  {league.id}  {league.name}" for league in owned) or " (none)"
        raise PreviewError(f"{len(owned)} leagues; pass --league with one of:{ids}")
    league = owned[0]
    sheet = read_models.latest_fact_sheet(session, league.id, kind.value)
    if sheet is None:
        raise PreviewError(
            f"no saved {kind.value} sheet for league {league.id} ({league.name}) in this "
            f"database. `fh run {kind.value}` saves one for each league it prints with a check "
            "mark; a league marked with a cross saved none, and a run that stopped saved nothing."
        )
    return writer_input(sheet, players.known_names(session))


@dataclass(frozen=True)
class Earlier:
    draft: SavedDraft | None  # a draft saved for exactly these inputs, used for free
    spent: Decimal  # what every earlier preview of this league, kind and report date cost


def earlier_previews(
    session: Session, loaded: WriterInput, *, run_id: str, model: str, effort: str
) -> Earlier:
    """Read in the loader's read-only transaction, before anything is sent."""
    spent = brain_attempts.spent_on(
        session,
        purpose=AttemptPurpose.PREVIEW,
        report_kind=loaded.kind,
        report_date=loaded.report_date,
        league_ids=[loaded.league_id],
    )
    return Earlier(saved_draft(session, loaded, run_id=run_id, model=model, effort=effort), spent)
