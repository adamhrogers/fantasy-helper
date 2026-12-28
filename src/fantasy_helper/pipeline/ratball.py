"""RatBall's and DARKO's projections, saved once a day (ADR 0060).

One request a team and source, for every team in the user's ESPN leagues. The answers go to the raw
store exactly as they came, and nothing reads them yet: no call, report or number depends on them.

It runs once the daily run is over, so it can't delay or cost a report. Nothing here raises: what
fails is counted, and the phone hears.
"""

import json
import time
from collections import Counter, deque
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from uuid import UUID

import httpx
from sqlalchemy.orm import Session

from fantasy_helper.adapters.ratball import (
    RatballFormatError,
    RatballMcp,
    RatballToolError,
    read_tool,
    refresh,
)
from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.league import League, Platform
from fantasy_helper.domain.ports import Clock, SystemClock
from fantasy_helper.domain.runs import FailureKind
from fantasy_helper.domain.users import Service
from fantasy_helper.observability.logs import get_logger
from fantasy_helper.pipeline.retry import classify_exception
from fantasy_helper.storage.raw_store import RawStore, fetched_at_from_key
from fantasy_helper.storage.repositories import credentials, league_data, leagues

log = get_logger(__name__)

SOURCE = "ratball"
# What RatBall calls each source, and how its answer names the numbers it used. The second is
# checked, so one source's numbers are never saved as another's.
BASIS = {"ratball": "RatBall projections", "darko": "DARKO projections"}
SECONDS_BETWEEN = 2.2  # from one request to the next: RatBall allows 30 a minute
BUDGET_SECONDS = 300.0  # 40 requests take about 90, or this when each answer takes 7.5
MIN_SECONDS = 30.0  # with less than this left, don't start
REQUEST_SECONDS = 20.0
GIVE_UP_AFTER = 3  # failures in a row: from RatBall itself, or about one league
RATE_LIMIT_SECONDS = 30.0  # it counts by the minute
STORE_RETRY_SECONDS = 5.0

type Transaction = Callable[[], AbstractContextManager[Session]]


@dataclass(frozen=True)
class _Want:
    """One team's roster under one source."""

    league: League
    team: str
    name: str

    @property
    def label(self) -> str:
        return f"{self.league.external_id}/{self.team}"


@dataclass
class RatballResult:
    signed_in: bool = False  # False: this user never connected RatBall, so there's nothing to say
    due: int = 0  # answers wanted that today's files didn't have yet: teams times sources
    saved: int = 0
    failure: FailureKind | None = None  # the last thing that went wrong

    def detail(self) -> str:
        if self.signed_in and not self.due and self.failure is None:
            return "RatBall: nothing left to save today."
        return f"RatBall: {self.saved} of {self.due} team projections saved."

    def problems(self) -> list[str]:
        """For the phone: counts and kinds only (ADR 0011)."""
        if self.failure is None and self.saved == self.due:
            return []
        if self.failure is FailureKind.AUTH:
            missing = (
                f"{self.due - self.saved} of {self.due} team projections are missing"
                if self.saved
                else "its projections weren't saved"
            )
            return [
                f"RatBall's sign-in has run out, so {missing}: connect it again "
                "(docs/runbooks/ratball.md)"
            ]
        why = "time ran out" if self.failure is None else self.failure.describe
        if not self.due:  # it stopped before the teams were counted
            return [f"RatBall's projections weren't saved ({why})"]
        return [f"RatBall: {self.due - self.saved} of {self.due} team projections missing ({why})"]


def save_projections(
    transaction: Transaction,
    client: httpx.Client,
    *,
    store: RawStore,
    user_id: UUID,
    key: bytes,
    seconds: float = BUDGET_SECONDS,
    clock: Clock | None = None,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> RatballResult:
    result = RatballResult()
    clock = clock or SystemClock()
    deadline = monotonic() + min(seconds, BUDGET_SECONDS)
    try:
        with transaction() as session:
            result.signed_in = credentials.has(session, user_id, Service.RATBALL)
            teams = _teams(session, user_id) if result.signed_in else []
        if not result.signed_in:
            return result
        have = {name: _saved_today(store, name, clock) for name in BASIS}
        # Each team under every source before the next team, so if time runs out the sources
        # still cover the same players.
        wanted = [
            want for league, team in teams for name in BASIS
            if (want := _Want(league, team, name)).label not in have[name]
        ]  # fmt: skip
        result.due = len(wanted)
        if not wanted or deadline - monotonic() < MIN_SECONDS:
            return result
        with transaction() as session:  # its own, so a new refresh token is saved at once
            token = credentials.load_ratball(session, user_id, key)
            if token is None:  # disconnected a moment ago
                return RatballResult()
            tokens = refresh(client, token)
            if tokens.refresh is not None:
                credentials.save_ratball(session, user_id, tokens.refresh, key)
        mcp = RatballMcp(client, tokens.access, clock=clock, monotonic=monotonic)
        mcp.connect()
        answers = _fetch(mcp, wanted, result, deadline, monotonic, sleep)
        _keep(store, answers, result, clock, sleep)
    except Exception as exc:
        result.failure = _kind(exc)
        log.error("ratball_failed", kind=result.failure.value, error=type(exc).__name__)
    if result.due and result.saved == result.due:
        result.failure = None  # a second try got what the first one missed
    log.info("ratball_saved", due=result.due, saved=result.saved)
    return result


def _teams(session: Session, user_id: UUID) -> list[tuple[League, str]]:
    """Every team in the user's ESPN leagues. RatBall doesn't cover Sleeper."""
    return [
        (league, team)
        for league in leagues.list_for_user(session, user_id)
        if league.platform is Platform.ESPN
        for team in sorted(league_data.team_names(session, league.id))
    ]


def _dataset(name: str) -> str:
    return f"{name}_rosters"


def _saved_today(store: RawStore, name: str, clock: Clock) -> set[str]:
    """The teams today's files already hold (NBA days are Eastern)."""
    today = clock.now().astimezone(NBA_TIMEZONE).date()
    found: set[str] = set()
    for key in reversed(store.keys(SOURCE, _dataset(name))):  # newest first
        if fetched_at_from_key(key).astimezone(NBA_TIMEZONE).date() != today:
            break
        found |= set(store.meta(key)["teams"])
    return found


def _fetch(
    mcp: RatballMcp,
    wanted: Sequence[_Want],
    result: RatballResult,
    deadline: float,
    monotonic: Callable[[], float],
    sleep: Callable[[float], None],
) -> list[tuple[_Want, bytes]]:
    """What came, whatever stopped the rest. A request that failed is asked once more, after the
    others. Being told to slow down isn't a failure: it waits and asks again while there's time.
    An answer's own time counts toward the gap, so a slow RatBall isn't slowed down further."""
    answers: list[tuple[_Want, bytes]] = []
    waiting = deque((want, 1) for want in wanted)
    down = 0  # failures in a row that are about RatBall, not about one league
    refused: Counter[UUID] = Counter()  # the same, for each league
    ready = monotonic()  # when the next request may go
    while waiting and down < GIVE_UP_AFTER:
        want, attempt = waiting.popleft()
        if refused[want.league.id] >= GIVE_UP_AFTER:
            continue
        if max(ready, monotonic()) >= deadline:
            break
        if (wait := ready - monotonic()) > 0:
            sleep(wait)
        ready = monotonic() + SECONDS_BETWEEN
        try:
            found = _ask(mcp, want, timeout=min(REQUEST_SECONDS, deadline - monotonic()))
        except Exception as exc:
            kind = result.failure = _kind(exc)
            if kind is FailureKind.AUTH:
                break
            if kind is FailureKind.RATE_LIMITED:
                waiting.appendleft((want, attempt))
                ready = monotonic() + RATE_LIMIT_SECONDS
                continue
            if isinstance(exc, (RatballToolError, RatballFormatError)):
                refused[want.league.id] += 1
                down = 0  # it did answer
            else:
                down += 1
            if attempt == 1 and kind.retryable:
                waiting.append((want, 2))
        else:
            answers.append((want, found))
            down = 0
            refused[want.league.id] = 0
    return answers


def _keep(
    store: RawStore,
    answers: Sequence[tuple[_Want, bytes]],
    result: RatballResult,
    clock: Clock,
    sleep: Callable[[float], None],
) -> None:
    """One raw file a source. One that can't be saved doesn't cost the other."""
    for name in BASIS:
        got = [(want.label, body) for want, body in answers if want.name == name]
        if not got:
            continue
        body = b'{"rosters":[' + b",".join(b for _, b in got) + b"]}"
        for attempt in (1, 2):
            try:
                store.put(
                    source=SOURCE,
                    dataset=_dataset(name),
                    fetched_at=clock.now(),
                    body=body,
                    meta={"teams": [label for label, _ in got]},
                )
            except Exception as exc:
                result.failure = _kind(exc)
                log.error("ratball_not_kept", kind=result.failure.value, attempt=attempt)
                if attempt == 2 or not result.failure.retryable:
                    break
                sleep(STORE_RETRY_SECONDS)
            else:
                result.saved += len(got)
                break


def _ask(mcp: RatballMcp, want: _Want, *, timeout: float) -> bytes:
    """One team's roster under one source: which it was, and the answer as it came."""
    league, team, name = want.league, want.team, want.name
    answer = mcp.call(
        "get_roster",
        {
            "platform": league.platform.value,
            "league_id": league.external_id,
            "year": league.season,
            "team": team,
            "stats": name,
        },
        timeout=timeout,
    )
    payload = read_tool(answer.message)
    if not str(payload.get("stats_basis", "")).startswith(BASIS[name]):
        raise RatballFormatError("numbers from another source")
    if str(payload.get("team_id")) != team or not payload.get("roster"):
        raise RatballFormatError("another team, or no players")
    which = {
        "league": league.external_id,
        "season": league.season,
        "team": team,
        "fetched_at": answer.fetched_at.isoformat(),
    }
    return json.dumps(which)[:-1].encode() + b',"answer":' + answer.message + b"}"


def _kind(exc: Exception) -> FailureKind:
    if isinstance(exc, RatballFormatError):
        return FailureKind.FORMAT_CHANGED
    if isinstance(exc, RatballToolError):  # said in words we don't read, so it may be a blip
        return FailureKind.BAD_RESPONSE
    return classify_exception(exc)
