"""Who the tool server answers for (ADR 0049). Code sets it, once, before any tool runs: the user
and the leagues they own, with each league's current rules. No tool takes a user id, and a league
id a model passes is only accepted when it is one of these."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy.orm import Session

from fantasy_helper.domain.league import LeagueRules
from fantasy_helper.storage.repositories import league_data, leagues


@dataclass(frozen=True)
class LeagueScope:
    id: UUID
    name: str
    platform: str
    my_team_external_id: str | None
    settings_version: int | None = None  # None: no rules saved yet (ingest hasn't run)
    rules: LeagueRules | None = None


@dataclass(frozen=True)
class ToolScope:
    user_id: UUID
    leagues: Mapping[UUID, LeagueScope] = field(default_factory=dict)


def load_scope(session: Session, user_id: UUID) -> ToolScope:
    """The user's leagues and their latest rules. Run once when the server is built, not per
    tool call, so each call still makes one query."""
    found: dict[UUID, LeagueScope] = {}
    for league in leagues.list_for_user(session, user_id):
        latest = league_data.latest_rules(session, league.id)
        found[league.id] = LeagueScope(
            id=league.id,
            name=league.name,
            platform=league.platform.value,
            my_team_external_id=league.my_team_external_id,
            settings_version=None if latest is None else latest[0],
            rules=None if latest is None else latest[1],
        )
    return ToolScope(user_id=user_id, leagues=found)
