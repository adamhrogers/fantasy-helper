"""The app: routes, sign-in and one pooled database engine per process (ADR 0020, 0029)."""

import json
from collections import defaultdict
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from contextlib import asynccontextmanager
from datetime import date, datetime, time, timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from fantasy_helper import __version__
from fantasy_helper.api import chat as carter
from fantasy_helper.api import schemas
from fantasy_helper.api.auth import AuthError, TokenVerifier, supabase_verifier
from fantasy_helper.api.limits import PerUserLimit
from fantasy_helper.config import Settings
from fantasy_helper.config.settings import origins
from fantasy_helper.domain._base import utc_now
from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.chat import ABANDONED, NotYoursError
from fantasy_helper.domain.league import LineupMode, ScoringType
from fantasy_helper.domain.reports import ReportKind
from fantasy_helper.domain.stats import Stat
from fantasy_helper.domain.takes import SavedTake, Take
from fantasy_helper.domain.users import Role, User
from fantasy_helper.facts import player_numbers
from fantasy_helper.facts.weekly import TeamWeek
from fantasy_helper.identity import search
from fantasy_helper.observability.logs import get_logger
from fantasy_helper.storage.db import make_engine
from fantasy_helper.storage.repositories import (
    brain_attempts,
    game_locks,
    league_data,
    leagues,
    nba,
    players,
    push_subscriptions,
    reports,
    takes,
    users,
)
from fantasy_helper.storage.repositories import chat as turns

log = get_logger(__name__)
bearer = HTTPBearer(auto_error=False)
router = APIRouter()


def get_session(request: Request) -> Iterator[Session]:
    """One transaction per request: committed when the route returns, rolled back when it raises.
    Injected with `scope="function"`, so the commit comes before the answer is sent: a 200 means
    it's saved."""
    with Session(request.app.state.engine) as session, session.begin():
        yield session


def current_user(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    session: Annotated[Session, Depends(get_session, scope="function")],
) -> User:
    """The signed-in user, or 401 (no valid token) or 403 (a valid sign-in that isn't one of ours).
    The API never creates a user: they exist before they can sign in."""
    unauthorized = HTTPException(
        status.HTTP_401_UNAUTHORIZED, "sign in again", headers={"WWW-Authenticate": "Bearer"}
    )
    if credentials is None:
        raise unauthorized
    verifier: TokenVerifier | None = request.app.state.verifier
    if verifier is None:  # not configured: refuse everything rather than trust anything
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "sign-in isn't configured")
    try:
        claims = verifier.verify(credentials.credentials)
    except AuthError as exc:
        log.info("sign_in_refused", reason=str(exc))
        raise unauthorized from exc
    user = users.get_by_auth_id(session, claims.subject)
    if user is None and claims.email is not None:
        user = users.link_auth_id(session, claims.subject, claims.email)
        if user is None:  # a request sent at the same moment may have just linked them
            user = users.get_by_auth_id(session, claims.subject)
    if user is None:
        log.warning("sign_in_not_a_user")  # never the email: it's someone's address
        raise HTTPException(status.HTTP_403_FORBIDDEN, "this sign-in isn't set up for this app")
    return user


CurrentUser = Annotated[User, Depends(current_user)]
DbSession = Annotated[Session, Depends(get_session, scope="function")]


@router.get("/livez", response_model=schemas.Health, tags=["ops"])
def livez() -> schemas.Health:
    return schemas.Health(status="ok", version=__version__)


@router.get("/v1/me", response_model=schemas.Me, tags=["app"])
def me(request: Request, user: CurrentUser, session: DbSession) -> schemas.Me:
    mine = leagues.list_for_user(session, user.id)
    formats = league_data.latest_formats(session, [lg.id for lg in mine])
    return schemas.Me(
        name=user.display_name,
        timezone=user.timezone,
        leagues=[
            schemas.LeagueOut(
                id=lg.id, name=lg.name, platform=lg.platform.value, format=formats.get(lg.id)
            )
            for lg in mine
        ],
        chat=request.app.state.chat is not None and user.role is Role.OWNER,
    )


@router.get("/v1/reports/{kind}", response_model=schemas.ReportsOut, tags=["app"])
def get_reports(
    kind: Literal["daily", "weekly"],
    user: CurrentUser,
    session: DbSession,
    on: Annotated[date | None, Query(alias="date")] = None,
) -> schemas.ReportsOut:
    """The latest reports of this kind (or those of one date), one per league: one query. Daily
    reports come with that date's games (how many, and when the first tips), from the same query."""
    found = reports.for_phone(session, user.id, ReportKind(kind), on)
    return schemas.ReportsOut(
        for_date=found.reports[0].for_date if found.reports else None,
        reports=found.reports,
        games=found.games,
        espn_ids=found.espn_ids,
    )


@router.get("/v1/push/public-key", response_model=schemas.PushKey, tags=["push"])
def push_public_key(request: Request, user: CurrentUser) -> schemas.PushKey:
    key = request.app.state.vapid_public_key
    if key is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "notifications aren't set up yet")
    return schemas.PushKey(public_key=key)


@router.put("/v1/push/subscriptions", response_model=schemas.SubscriptionOut, tags=["push"])
def save_subscription(
    body: schemas.SubscriptionIn, request: Request, user: CurrentUser, session: DbSession
) -> schemas.SubscriptionOut:
    push_subscriptions.upsert(
        session,
        user.id,
        endpoint=body.endpoint,
        p256dh=body.keys.p256dh,
        auth=body.keys.auth,
        user_agent=(request.headers.get("user-agent") or "")[:300] or None,
    )
    return schemas.SubscriptionOut(endpoint=body.endpoint)


@router.delete("/v1/push/subscriptions", status_code=status.HTTP_204_NO_CONTENT, tags=["push"])
def remove_subscription(
    body: schemas.SubscriptionRemove, user: CurrentUser, session: DbSession
) -> None:
    push_subscriptions.delete_for_user(session, user.id, body.endpoint)


# A card's game is at most a week old; the app asks for the locks its open cards can refer to.
RECENT_LOCKS = timedelta(days=14)


@router.get("/v1/locks", response_model=schemas.LocksOut, tags=["locks"])
def recent_locks(user: CurrentUser, session: DbSession) -> schemas.LocksOut:
    """This user's locks from the last two weeks: how the app shows a card as answered."""
    found = game_locks.recent_for_user(session, user.id, utc_now() - RECENT_LOCKS)
    return schemas.LocksOut(locks=[schemas.LockOut(**lock.model_dump()) for lock in found])


@router.put("/v1/locks", response_model=schemas.LockOut, tags=["locks"])
def record_lock(body: schemas.LockIn, user: CurrentUser, session: DbSession) -> schemas.LockOut:
    """The user says they locked this player's game (ADR 0034). Idempotent. Not tapping is the
    pass, so there is no route for that."""
    league = leagues.get_for_user(session, user.id, body.league_id)
    if league is None:  # someone else's league looks the same as none
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such league")
    rules = league_data.latest_rules(session, league.id)
    if rules is None or rules[1].lineup_mode is not LineupMode.LOCK_IN:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "this league has no locks")
    try:
        lock = game_locks.lock(session, user.id, league, body.player_id, body.game_id, at=utc_now())
    except game_locks.UnknownGameOrPlayerError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such player or game") from exc
    return schemas.LockOut(**lock.model_dump())


@router.delete("/v1/locks", status_code=status.HTTP_204_NO_CONTENT, tags=["locks"])
def remove_lock(body: schemas.LockIn, user: CurrentUser, session: DbSession) -> None:
    """Undo a tap. Nothing to undo is not an error, and another user's lock is never touched."""
    game_locks.unlock(session, user.id, body.league_id, body.player_id, body.game_id)


# Far more than a person changing their mind needs, and little work for the server.
RECALCULATIONS = (20, 60.0)  # calls, seconds


@router.post("/v1/recalculate", response_model=schemas.RecalculateOut, tags=["app"])
def recalculate(
    body: schemas.RecalculateIn, request: Request, user: CurrentUser, session: DbSession
) -> schemas.RecalculateOut:
    """The matchup of one of the user's daily reports, worked out again with the locks tapped since
    and without the games they say a player will miss (ADR 0064). Saves nothing."""
    # Imported here: it brings the whole daily run with it, which opening the app must not wait
    # for (ADR 0059).
    from fantasy_helper.pipeline import what_if

    if not request.app.state.recalculations.allow(user.id):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many recalculations")
    saved = reports.saved_week(session, user.id, body.report_id)
    if saved is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such report")
    week = what_if.load_week(saved.week)
    if week is None or saved.screen is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "this report can't be recalculated")
    taps: dict[UUID, list[UUID]] = defaultdict(list)
    since = datetime.combine(week.week_start, time(0), NBA_TIMEZONE)
    for lock in game_locks.for_league_since(session, saved.league_id, since):
        taps[lock.player_id].append(lock.game_id)
    try:
        result = what_if.recalculate(
            week, saved.screen.locks, taps, {(m.player_id, m.day) for m in body.missed}
        )
    except what_if.UnknownGameError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    before, after, opponent = result.before.matchup, result.after.matchup, week.opponent
    if before is None or after is None or opponent is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "this report can't be recalculated")
    # The players as saved, so a missed game still says what it would have been worth.
    settled = {
        p.player_id
        for team in (result.week.mine, result.week.opponent)
        if team is not None
        for p in team.players
        if p.locked_points is not None
    }
    ids = [p.player_id for team in (week.mine, opponent) for p in team.players]
    espn_ids = players.external_ids(session, ids, "espn")

    def ahead(team: TeamWeek) -> list[schemas.PlayerAhead]:
        return [
            schemas.PlayerAhead(
                player_id=p.player_id,
                name=p.name,
                espn_id=espn_ids.get(p.player_id),
                games=[
                    schemas.GameAhead(
                        day=day, points=round(game.mean, 1), chance=game.play_probability
                    )
                    for day, game in p.week.games
                ],
            )
            for p in sorted(team.active, key=lambda p: (-p.per_game, p.name))
            if p.week.games and p.player_id not in settled
        ]

    ranges = result.after.ranges
    return schemas.RecalculateOut(
        before=before,
        after=after,
        totals=result.after.totals,
        my_range=ranges[0] if ranges else None,
        their_range=ranges[1] if ranges else None,
        swings=result.after.swings,
        mine=ahead(week.mine),
        theirs=ahead(opponent),
    )


def _take_out(saved: SavedTake) -> schemas.TakeOut:
    take = saved.take
    return schemas.TakeOut(
        id=take.id,
        player_id=take.player_id,
        player_name=saved.player_name,
        espn_id=saved.espn_id,
        direction=take.direction,
        horizon_days=take.horizon,
        conviction=take.conviction,
        text=take.text,
        created_at=take.created_at,
        window_end=saved.window_end,
        supersedes_id=take.supersedes_id,
        superseded_by_id=saved.superseded_by_id,
    )


@router.get("/v1/players", response_model=schemas.PlayersOut, tags=["players"])
def search_players(
    q: Annotated[str, Query(max_length=60)], _user: CurrentUser, session: DbSession
) -> schemas.PlayersOut:
    """Players whose name matches what was typed so far, for picking who a take is about."""
    return schemas.PlayersOut(
        players=[
            schemas.PlayerOut(
                id=p.id, name=p.name, team=p.team, positions=list(p.positions), espn_id=p.espn_id
            )
            for p in search.find_players(session, q)
        ]
    )


def _per_game(line: Mapping[Stat, float] | None) -> schemas.PerGameOut | None:
    if line is None:
        return None
    return schemas.PerGameOut(
        minutes=line[Stat.MINUTES],
        points=line[Stat.POINTS],
        rebounds=line[Stat.REBOUNDS],
        assists=line[Stat.ASSISTS],
        steals=line[Stat.STEALS],
        blocks=line[Stat.BLOCKS],
        threes=line[Stat.THREES_MADE],
    )


@router.get(
    "/v1/players/{player_id}/numbers", response_model=schemas.PlayerNumbersOut, tags=["players"]
)
def get_player_numbers(
    player_id: UUID, user: CurrentUser, session: DbSession, league_id: UUID | None = None
) -> schemas.PlayerNumbersOut:
    """His averages so far and what the app expects from here on, to write a take against, with
    his fantasy points when `league_id` is a points league. A player nobody knows has no numbers,
    like one who hasn't played."""
    scoring = None
    if league_id is not None:
        if leagues.get_for_user(session, user.id, league_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such league")
        rules = league_data.latest_rules(session, league_id)
        if rules is not None and rules[1].scoring.scoring_type is ScoringType.POINTS:
            scoring = rules[1].scoring
    numbers = player_numbers.load(session, player_id, now=utc_now(), scoring=scoring)
    return schemas.PlayerNumbersOut(
        games=numbers.games,
        so_far=_per_game(numbers.so_far),
        expected=_per_game(numbers.expected),
        projection=numbers.projection,
        fantasy_points=None
        if scoring is None
        else schemas.FantasyPointsOut(
            so_far=numbers.fantasy_so_far, expected=numbers.fantasy_expected
        ),
    )


@router.get("/v1/takes", response_model=schemas.TakesOut, tags=["takes"])
def list_takes(user: CurrentUser, session: DbSession) -> schemas.TakesOut:
    return schemas.TakesOut(
        takes=[_take_out(saved) for saved in takes.list_for_user(session, user.id)]
    )


@router.put("/v1/takes/{take_id}", response_model=schemas.TakeOut, tags=["takes"])
def save_take(
    take_id: UUID, body: schemas.TakeIn, user: CurrentUser, session: DbSession
) -> schemas.TakeOut:
    """Save a take, or replace an earlier one with it (ADR 0013). The app makes the id, so a
    double tap or a retry saves one take. A saved take is never edited: the same id with
    different words is a 409."""
    now = utc_now()
    season = None
    if body.horizon_days is None:
        season = takes.saved_season(session, user.id, take_id) or nba.season_under_way(session, now)
        if season is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "no games left this season")
    take = Take(
        id=take_id,
        user_id=user.id,
        player_id=body.player_id,
        created_at=now,
        direction=body.direction,
        horizon=body.horizon_days,
        season=season,
        conviction=body.conviction,
        text=body.text,
        supersedes_id=body.supersedes_id,
    )
    try:
        return _take_out(takes.save(session, take))
    except takes.UnknownPlayerError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such player") from exc
    except takes.UnknownTakeError as exc:  # someone else's take looks the same as none
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such take to replace") from exc
    except takes.DifferentPlayerError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "that take is about another player"
        ) from exc
    except takes.AlreadyReplacedError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "that take was already replaced") from exc
    except takes.TakeIdUsedError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "that id is already used") from exc


def _chat(request: Request, user: User) -> carter.ChatService:
    """The chat, if it's on and this user may use it (ADR 0073). Otherwise it looks like a route
    that isn't there."""
    service: carter.ChatService | None = request.app.state.chat
    if service is None or user.role is not Role.OWNER:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no chat")
    return service


SHOWN = 20  # messages, and the rest of the subjects they belong to


@router.get("/v1/chat", response_model=schemas.ChatOut, tags=["chat"])
def read_chat(
    league_id: UUID, request: Request, user: CurrentUser, session: DbSession
) -> schemas.ChatOut:
    """The latest talk about one league, and the month's cost. An answer still on its way shows
    what is saved of it so far, so the app asks again until it's done."""
    service = _chat(request, user)
    if leagues.get_for_user(session, user.id, league_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such league")
    now = utc_now()
    # Its server may have died, and then nothing else says it is over.
    turns.close_abandoned(session, user.id, before=now - ABANDONED, now=now)
    today, month = brain_attempts.chat_spend(
        session,
        now.astimezone(NBA_TIMEZONE).date(),
        [lg.id for lg in leagues.list_for_user(session, user.id)],
    )
    return schemas.ChatOut(
        turns=carter.turns_out(session, turns.recent(session, user.id, league_id, limit=SHOWN)),
        today_usd=float(today),
        day_limit_usd=float(service.day_limit_usd),
        month_usd=float(month),
        month_limit_usd=float(service.month_limit_usd),
    )


@router.put("/v1/chat/{turn_id}", response_model=schemas.ChatTurnOut, tags=["chat"])
def say(
    turn_id: UUID,
    body: schemas.ChatIn,
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> schemas.ChatTurnOut:
    """Send Carter a message and wait for the answer, which can take minutes. The app makes the
    id, so a retry gets the same answer and pays once. PAID, up to the chat's own limits."""
    engine: Engine = request.app.state.engine
    # Not `CurrentUser`: its connection would be held, one of three, until the answer is there.
    with Session(engine) as session, session.begin():
        user = current_user(request, credentials, session)
    service = _chat(request, user)
    try:
        turn = service.answer(
            engine, message=body.message, turn_id=turn_id, user_id=user.id,
            league_id=body.league_id,
        )  # fmt: skip
    except NotYoursError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such league or message") from exc
    except turns.BusyError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "still answering another message") from exc
    with Session(engine) as session, session.begin():
        return carter.turn_out(session, turn)


def _invalid_request(_request: Request, exc: Exception) -> Response:
    """FastAPI's own 422, without the caller's input repeated in it. Escaped to ASCII, because
    a request can hold half an emoji, which can't be written as UTF-8 (a 500 instead)."""
    assert isinstance(exc, RequestValidationError)  # noqa: S101 (what it's registered for)
    problems = [{key: error[key] for key in ("type", "loc", "msg")} for error in exc.errors()]
    return Response(
        json.dumps({"detail": problems}),
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        media_type="application/json",
    )


def create_app(
    settings: Settings,
    *,
    verifier: TokenVerifier | None = None,
    engine_factory: Callable[[], Engine] | None = None,
    chat: carter.ChatService | None = None,
) -> FastAPI:
    """The app. `verifier` and `engine_factory` are for tests; in production both come from the
    settings: the Supabase project to trust, and the database URL. `chat` reaches Claude, which
    this layer can't, so `cli` hands it in. None: the chat is off."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if engine_factory is not None:
            engine = engine_factory()
        elif settings.database_url is not None:
            # A small pool: the service runs at most 2 instances, and Supabase's pooler has a
            # connection limit shared with the jobs.
            engine = make_engine(
                settings.database_url.get_secret_value(),
                pool_size=2,
                max_overflow=1,
                pool_recycle=300,
            )
        else:
            raise RuntimeError("DATABASE_URL is not set")
        app.state.engine = engine
        yield
        engine.dispose()

    app = FastAPI(
        title="Fantasy Helper API",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,  # nothing about the API is browsable from outside; the schema is committed
        redoc_url=None,
        openapi_url=None,
    )
    app.state.verifier = verifier or (
        supabase_verifier(settings.supabase_url) if settings.supabase_url else None
    )
    app.state.chat = chat
    app.state.recalculations = PerUserLimit(*RECALCULATIONS)
    app.state.vapid_public_key = settings.vapid_public_key
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins(settings),
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
        allow_credentials=False,  # tokens travel in a header, never a cookie
        max_age=600,
    )
    app.add_exception_handler(RequestValidationError, _invalid_request)
    app.include_router(router)
    return app
