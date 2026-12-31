"""How `fh brain chat` and the app's API both reach Carter (ADRs 0071 and 0073)."""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from uuid import UUID

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from fantasy_helper.brain.chat import ROLE
from fantasy_helper.brain.gateway import Gateway
from fantasy_helper.cli.brain import make_gateway
from fantasy_helper.config import Settings
from fantasy_helper.config.settings import role_model
from fantasy_helper.domain.chat import ChatTurn
from fantasy_helper.mcp_server.lookups import lookups
from fantasy_helper.mcp_server.scope import load_scope
from fantasy_helper.mcp_server.server import ToolServer
from fantasy_helper.pipeline.chat import TURN_SECONDS, Carter, ChatLimits, ask


def make_carter(settings: Settings) -> Carter:
    role = role_model(settings, ROLE)

    def gateway(room: Decimal) -> Gateway:
        return make_gateway(
            settings, role.effort, role=ROLE, limit=room, deadline=time.monotonic() + TURN_SECONDS
        )

    limits = ChatLimits(settings.chat_day_limit_usd, settings.chat_month_limit_usd)
    return Carter(role.model, role.effort, limits, gateway)


def answer(
    carter: Carter, engine: Engine, *, message: str, turn_id: UUID, user_id: UUID, league_id: UUID
) -> ChatTurn:
    """One message, answered on this engine's connections. Each step takes one only while it
    reads or saves, never while Claude is thinking. PAID."""

    @contextmanager
    def transaction() -> Iterator[Session]:
        with Session(engine) as session, session.begin():
            yield session

    with transaction() as session:
        scope = load_scope(session, user_id)
    return ask(
        message, turn_id=turn_id, user_id=user_id, league_id=league_id, carter_=carter,
        look=lookups(ToolServer(engine, scope)), transaction=transaction,
    )  # fmt: skip
