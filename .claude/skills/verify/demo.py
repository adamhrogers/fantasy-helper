"""Made-up reports to look at, and the real API serving them to the web app with a pretend sign-in.

Run from the repo root (see SKILL.md):
    PYTHONPATH=. uv run python .claude/skills/verify/demo.py report <folder>
    PYTHONPATH=. uv run python .claude/skills/verify/demo.py serve
"""
# ruff: noqa: S101

import os
import time
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import demo_chat
import jwt
import typer
import uvicorn
from cryptography.hazmat.primitives.asymmetric import ec
from demo_formats import format_reports, lock_board, told
from demo_points import held_report, points_reports
from demo_week import lock_week, points_week, with_week
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import make_url, select, text
from sqlalchemy.orm import Session
from tests.contract.conftest import recorded
from tests.unit import test_daily_report as daily
from tests.unit import test_weekly_report as weekly

from fantasy_helper.adapters.espn import mapper as espn
from fantasy_helper.adapters.sleeper import mapper as sleeper
from fantasy_helper.api.app import create_app
from fantasy_helper.api.auth import TokenVerifier
from fantasy_helper.api.chat import ChatService
from fantasy_helper.config import Settings
from fantasy_helper.domain._base import utc_now
from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.league import League, Platform
from fantasy_helper.domain.reports import ReportDocument
from fantasy_helper.domain.users import Role, User
from fantasy_helper.engine.lock_in import decide
from fantasy_helper.pipeline.daily_sheet import LoggedLockCall
from fantasy_helper.pipeline.league_screen import ScreenParts, build_screen
from fantasy_helper.pipeline.lock_calls import dedupe_key, lock_or_pass_call
from fantasy_helper.reports.daily import lock_in_report
from fantasy_helper.reports.html import render
from fantasy_helper.reports.weekly import weekly_report
from fantasy_helper.storage import migrate
from fantasy_helper.storage.db import make_engine, normalize_url
from fantasy_helper.storage.repositories import game_locks, league_data, leagues, users
from fantasy_helper.storage.repositories import reports as saved_reports
from fantasy_helper.storage.tables import (
    NbaGameRow,
    PlayerExternalIdRow,
    PlayerGameStatRow,
    PlayerRow,
    ProjectionSnapshotRow,
    ProjectionValueRow,
    ReportRow,
)

API = "http://localhost:8010"
WEB = "http://localhost:5183"
EMAIL = "demo@example.com"
NO_PHOTO = {"Ayo Dosanto"}  # ESPN has no number for this one, so the app shows initials

cli = typer.Typer()


def build(
    league: League, user_id: UUID
) -> tuple[list[ReportDocument], dict[UUID, tuple[str, UUID]]]:
    """A daily and a weekly report from the real report code, on the unit tests' hand-built
    numbers, and each lock card's player: id -> (name, game id). Dated today, so the app doesn't
    call them old; the days named inside the cards stay in November 2026."""
    today = utc_now().astimezone(NBA_TIMEZONE).date()
    starters = (
        daily.starter("Lock Him", daily.game(4, 52.0), games=(daily.upcoming(daily.SUNDAY, 28),)),
        daily.starter("Pass Him", daily.game(4, 18.0), games=(daily.upcoming(daily.SUNDAY, 34),)),
        daily.starter("No Games Left", daily.game(5, 33.0)),
    )
    lock_sheet = replace(daily.sheet(*starters), league=league, for_date=today)
    calls, players = [], {}
    for s in starters[:2]:
        assert s.latest is not None
        decision = decide(s.latest.points, [g.distribution for g in s.upcoming])
        assert decision is not None
        calls.append(
            (s, lock_or_pass_call(lock_sheet, s, decision, user_id=user_id, now=daily.NOW))
        )
        players[s.player_id] = (s.name, s.latest.game_id)
    week_sheet = weekly.sheet(weekly.NOW.date(), 0.74).model_copy(
        update={"league_id": league.id, "running_totals": weekly.totals()}
    )
    # What the main screen draws (ADR 0054). Today's app ignores it.
    logged = [LoggedLockCall(dedupe_key=dedupe_key(s), call=call) for s, call in calls]
    screen = build_screen(ScreenParts(locks=lock_sheet, lock_calls=logged))
    daily_doc = lock_in_report(lock_sheet, calls, user_id=user_id, generated_at=utc_now())
    reports = [
        daily_doc.model_copy(update={"screen": screen}),
        weekly_report(week_sheet, [], user_id=user_id, generated_at=utc_now()),
    ]
    return [r.model_copy(update={"for_date": today}) for r in reports], players


@cli.command()
def report(folder: Path) -> None:
    """Write daily.html, weekly.html and held.html (calls on hold, ADR 0057). No database."""
    folder.mkdir(parents=True, exist_ok=True)
    user_id = uuid4()
    league = League(user_id=user_id, platform=Platform.SLEEPER, external_id="demo", season=2027,
                    name="Demo League")  # fmt: skip
    for doc in build(league, user_id)[0]:
        path = folder / f"{doc.kind.value}.html"
        path.write_text(render([doc], title=path.stem, league_names={str(league.id): league.name}))
        typer.echo(path)
    held = held_report(user_id, utc_now().astimezone(NBA_TIMEZONE).date(), league.id)
    path = folder / "held.html"
    path.write_text(render([held], title="held", league_names={str(league.id): league.name}))
    typer.echo(path)


def demo_database() -> str:
    """A fresh `<name>_demo` database beside the test one, which pytest wipes."""
    url = make_url(normalize_url(os.environ["FH_TEST_DATABASE_URL"]))
    if url.host not in ("localhost", "127.0.0.1") or "test" not in (url.database or ""):
        raise SystemExit("FH_TEST_DATABASE_URL must be a local database with 'test' in its name")
    name = f"{url.database}_demo"
    admin = make_engine(url.render_as_string(hide_password=False), isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    admin.dispose()
    return url.set(database=name).render_as_string(hide_password=False)


def seed(session: Session) -> None:
    user = users.create(
        session,
        User(email=EMAIL, display_name="Demo", timezone="America/New_York", role=Role.OWNER),
    )
    users.link_auth_id(session, auth_id(EMAIL), EMAIL)  # as if this isn't their first sign-in
    league, _ = leagues.upsert(
        session,
        League(user_id=user.id, platform=Platform.SLEEPER, external_id="demo", season=2027,
               name="Demo League"),
    )  # fmt: skip
    rules = sleeper.map_rules(recorded("sleeper_points/league.json"))
    league_data.save_rules(session, league.id, rules, utc_now())
    reports, players = build(league, user.id)
    for doc in reports:
        saved_reports.save(session, doc)
    for player_id, (name, game_id) in players.items():
        session.add(PlayerRow(id=player_id, full_name=name, nba_team="DEN", positions=["PG"]))
        session.add(nba_game(game_id, utc_now() - timedelta(days=1)))
    session.add(nba_game(uuid4(), utc_now()))  # so today has a first game
    session.add(nba_game(uuid4(), utc_now() + timedelta(days=100)))  # the season's last
    seed_points_leagues(session, user.id)
    seed_other_leagues(session, user.id)
    seed_photos(session)
    seed_numbers(session)


def seed_photos(session: Session) -> None:
    """An ESPN number for every player any saved screen names, except NO_PHOTO. The first is real
    (LeBron James's). The rest are made up: opened by hand their photos fail, so they show
    initials, and the browser check (web/e2e) answers for them with made-up pictures."""
    session.flush()
    named: dict[str, str] = {}
    for screen in session.scalars(select(ReportRow.screen).order_by(ReportRow.id)):
        named |= dict(players_in(screen))
    there = set(session.scalars(select(PlayerRow.id)))
    for i, (player_id, name) in enumerate(sorted(named.items(), key=lambda p: p[1])):
        if UUID(player_id) not in there:
            session.add(PlayerRow(id=UUID(player_id), full_name=name, nba_team="DEN",
                                  positions=["PG"]))  # fmt: skip
            session.flush()
        if name not in NO_PHOTO:
            session.add(
                PlayerExternalIdRow(
                    source="espn", external_id=str(990_000_000 + i) if i else "1966",
                    player_id=UUID(player_id), match_method="primary",
                )
            )  # fmt: skip


def seed_numbers(session: Session) -> None:
    """Past games and a season projection for the player the takes check writes about. Everyone
    else has neither, which the take form says."""
    session.flush()
    him = session.scalars(
        select(PlayerRow.id).where(PlayerRow.full_name == "Joey Embleton")
    ).first()
    if him is None:
        raise SystemExit("Joey Embleton isn't in the demo data anymore")
    snapshot = ProjectionSnapshotRow(id=uuid4(), provider="espn", scope="season", season=2027,
                                     pulled_at=utc_now(), raw_key="demo")  # fmt: skip
    session.add(snapshot)
    session.flush()
    session.add(ProjectionValueRow(snapshot_id=snapshot.id, player_id=him, minutes=31, pts=22.4,
                                   reb=9.1, ast=3.8, stl=0.9, blk=1.3, fg3m=1.2))  # fmt: skip
    for n in range(12, 0, -1):
        game = nba_game(uuid4(), utc_now() - timedelta(days=2 * n + 1))
        session.add(game)
        session.flush()
        session.add(
            PlayerGameStatRow(
                player_id=him, game_id=game.id, season=2027, scoring_period=1, played=True,
                game_date=game.tip_utc.astimezone(NBA_TIMEZONE).date(), minutes=36 - n / 2,
                pts=30 - n, reb=11 - n % 4, ast=4 + n % 3, stl=n % 2, blk=1 + n % 2, fg3m=n % 3,
            )
        )  # fmt: skip


def players_in(value: Any) -> Iterator[tuple[str, str]]:
    """(id, name) of every player anywhere in a saved screen."""
    if isinstance(value, dict):
        if "player_id" in value and "name" in value:
            yield value["player_id"], value["name"]
        value = list(value.values())
    if isinstance(value, list):
        for part in value:
            yield from players_in(part)


def seed_points_leagues(session: Session, user_id: UUID) -> None:
    """The leagues the new look's points screen is seen on (demo_points.py)."""
    made = []
    for name in ("Hardwood Regulars of the Northeast", "Quiet Monday League", "Held Calls League"):
        league, _ = leagues.upsert(
            session,
            League(user_id=user_id, platform=Platform.ESPN, external_id=name, season=2027,
                   name=name),
        )  # fmt: skip
        points = espn.map_rules(recorded("espn_points/settings.json"))
        league_data.save_rules(session, league.id, points, utc_now())
        made.append(league)
    today = utc_now().astimezone(NBA_TIMEZONE).date()
    busy, quiet = points_reports(user_id, today, made[0].id, made[1].id)
    save_with_week(session, *with_week(busy, points_week(busy, made[0], points.rules)))
    for doc in (quiet, held_report(user_id, today, made[2].id)):
        saved_reports.save(session, doc)


def save_with_week(session: Session, doc: ReportDocument, week: dict[str, Any]) -> None:
    saved_reports.save_week(session, saved_reports.save(session, doc), week)


def seed_other_leagues(session: Session, user_id: UUID) -> None:
    """The lock-in and categories leagues the new look is seen on (demo_formats.py)."""
    lock, _ = leagues.upsert(
        session,
        League(user_id=user_id, platform=Platform.SLEEPER, external_id="demo-lock", season=2027,
               name="Lock City Dynasty Association"),
    )  # fmt: skip
    cats, _ = leagues.upsert(
        session,
        League(user_id=user_id, platform=Platform.ESPN, external_id="demo-cats", season=2027,
               name="Nine Cat Night Shift"),
    )  # fmt: skip
    for league, rules in (
        (lock, sleeper.map_rules(recorded("sleeper_points/league.json"))),
        (cats, espn.map_rules(recorded("espn_categories/settings.json"))),
    ):
        league_data.save_rules(session, league.id, rules, utc_now())
    today = utc_now().astimezone(NBA_TIMEZONE).date()
    locks, categories = format_reports(user_id, today, lock.id, cats.id)
    lock_rules = sleeper.map_rules(recorded("sleeper_points/league.json")).rules
    save_with_week(session, *with_week(locks, lock_week(locks, lock, lock_rules)))
    saved_reports.save(session, categories)
    board = lock_board(today)
    for starter in (*board.mine, *board.theirs):
        session.add(PlayerRow(id=starter.player_id, full_name=starter.name, nba_team="DEN",
                              positions=["PG"]))  # fmt: skip
        for game in starter.games:
            tip = datetime(game.day.year, game.day.month, game.day.day, 20, tzinfo=NBA_TIMEZONE)
            session.add(nba_game(game.game_id, tip))
    session.flush()
    for starter, game in told(today):
        game_locks.lock(session, user_id, lock, starter.player_id, game.game_id, at=utc_now())


def nba_game(game_id: UUID, tip: datetime) -> NbaGameRow:
    return NbaGameRow(id=game_id, season=2027, espn_game_id=game_id.hex, scoring_period=10,
                      tip_utc=tip, home_team="DEN", away_team="BOS")  # fmt: skip


def auth_id(email: str) -> UUID:
    return uuid5(NAMESPACE_URL, email)


def pretend_supabase(key: ec.EllipticCurvePrivateKey) -> FastAPI:
    """The sign-in calls the web app makes to Supabase. Any password works."""
    app = FastAPI()
    app.add_middleware(
        CORSMiddleware, allow_origins=[WEB], allow_methods=["*"], allow_headers=["*"]
    )

    @app.post("/token")
    async def token(request: Request) -> dict[str, Any]:
        body = await request.json()
        email = body.get("email") or body["refresh_token"]  # the refresh token is just the email
        user = {"id": str(auth_id(email)), "aud": "authenticated", "email": email}
        claims = {"iss": f"{API}/auth/v1", "aud": "authenticated", "sub": user["id"],
                  "email": email, "exp": int(time.time()) + 3600}  # fmt: skip
        return {
            "access_token": jwt.encode(claims, key, algorithm="ES256"),
            "refresh_token": email,
            "token_type": "bearer",
            "expires_in": 3600,
            "user": user,
        }

    @app.post("/logout", status_code=204)
    def logout() -> None:
        return None

    return app


@cli.command()
def serve() -> None:
    """The real API on a fresh, seeded demo database, until stopped."""
    url = demo_database()
    migrate.upgrade(url)
    engine = make_engine(url)
    with Session(engine) as session, session.begin():
        seed(session)
    key = ec.generate_private_key(ec.SECP256R1())
    api = create_app(
        Settings(_env_file=None, FH_APP_ORIGINS=WEB),  # never the repo's .env
        verifier=TokenVerifier(issuer=f"{API}/auth/v1", key_for=lambda _: key.public_key()),
        engine_factory=lambda: engine,
        chat=ChatService(demo_chat.answer, Decimal("0.75"), Decimal(15)),
    )
    # A mounted app's own startup doesn't run, so the outer one runs it.
    root = FastAPI(lifespan=lambda _: api.router.lifespan_context(api))
    root.mount("/auth/v1", pretend_supabase(key))
    root.mount("/", api)
    typer.echo(f"API on {API}. Sign in as {EMAIL} with any made-up password.")
    uvicorn.run(root, host="localhost", port=8010, log_level="warning")


if __name__ == "__main__":
    cli()
