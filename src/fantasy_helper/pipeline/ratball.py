"""RatBall's and DARKO's projections, saved once a day (ADR 0060).

One request a team and source, for every team in the user's ESPN leagues. The answers go to the raw
store exactly as they came, and nothing reads them yet: no call, report or number depends on them.

It runs after the reports are saved, so it can't delay or cost one. Nothing here raises: what fails
is counted, and the run's ending says so.
"""

import json
import time
from collections import deque
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from uuid import UUID

import httpx
from sqlalchemy.orm import Session

from fantasy_helper.adapters.ratball import RatballFormatError, RatballMcp, read_tool, refresh
from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.league import League, Platform
from fantasy_helper.domain.ports import Clock, SystemClock
from fantasy_helper.domain.runs import FailureKind
from fantasy_helper.observability.logs import get_logger
from fantasy_helper.pipeline.retry import classify_exception
from fantasy_helper.storage.raw_store import RawStore, fetched_at_from_key
from fantasy_helper.storage.repositories import credentials, league_data, leagues

log = get_logger(__name__)

SOURCE = "ratball"
# What RatBall calls each source, and how its answer names the numbers it used. The second is
# checked, so one source's numbers are never saved as another's.
BASIS = {"ratball": "RatBall projections", "darko": "DARKO projections"}
SECONDS_BETWEEN = 2.1  # RatBall allows 30 requests a minute
BUDGET_SECONDS = 180.0  # 40 requests take about 85
MIN_SECONDS = 30.0  # with less than this left, don't start
REQUEST_SECONDS = 20.0
GIVE_UP_AFTER = 3  # failures in a row

type Transaction = Callable[[], AbstractContextManager[Session]]


@dataclass
class RatballResult:
    signed_in: bool = False  # False: this user never connected RatBall, so there's nothing to say
    already: bool = False  # today's are saved
    due: int = 0  # answers wanted: teams times sources
    saved: int = 0
    failure: FailureKind | None = None  # the last thing that went wrong

    def detail(self) -> str:
        if self.already:
            return "RatBall: today's projections were already saved."
        return f"RatBall: {self.saved} of {self.due} team projections saved."

    def problems(self) -> list[str]:
        """For the phone: counts and kinds only (ADR 0011)."""
        if not self.signed_in or self.already or (self.failure is None and self.saved == self.due):
            return []
        if self.failure is FailureKind.AUTH:
            return [
                "RatBall's sign-in has run out, so its projections weren't saved: connect it "
                "again (docs/runbooks/ratball.md)"
            ]
        why = "time ran out" if self.failure is None else self.failure.describe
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
            result.signed_in = credentials.load_ratball(session, user_id, key) is not None
            wanted = _teams(session, user_id) if result.signed_in else []
        if not result.signed_in:
            return result
        missing = [name for name in BASIS if not _saved_today(store, name, clock)]
        result.already = not missing
        result.due = len(wanted) * len(missing)
        if not result.due or deadline - monotonic() < MIN_SECONDS:
            return result
        with transaction() as session:  # its own, so a new refresh token is saved at once
            token = credentials.load_ratball(session, user_id, key)
            if token is None:  # disconnected a moment ago
                return RatballResult()
            tokens = refresh(client, token)
            if tokens.refresh is not None:
                credentials.save_ratball(session, user_id, tokens.refresh, key)
        mcp = RatballMcp(client, tokens.access, clock=clock)
        mcp.connect()
        _fetch(mcp, wanted, missing, result, store, clock, deadline, monotonic, sleep)
    except Exception as exc:
        result.failure = _kind(exc)
        log.error("ratball_failed", kind=result.failure.value, error=type(exc).__name__)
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


def _saved_today(store: RawStore, name: str, clock: Clock) -> bool:
    """Whether today's file is saved with every team in it (NBA days are Eastern)."""
    keys = store.keys(SOURCE, _dataset(name))
    if not keys:
        return False
    today = clock.now().astimezone(NBA_TIMEZONE).date()
    if fetched_at_from_key(keys[-1]).astimezone(NBA_TIMEZONE).date() != today:
        return False
    return store.meta(keys[-1]).get("complete") is True


def _fetch(
    mcp: RatballMcp,
    wanted: Sequence[tuple[League, str]],
    names: Sequence[str],
    result: RatballResult,
    store: RawStore,
    clock: Clock,
    deadline: float,
    monotonic: Callable[[], float],
    sleep: Callable[[float], None],
) -> None:
    """Each team under every source before the next team, so if time runs out the sources still
    cover the same players. A request that failed is asked once more, after the others."""
    answers: dict[str, list[bytes]] = {name: [] for name in names}
    waiting = deque((league, team, name, 1) for league, team in wanted for name in names)
    in_a_row = 0
    try:
        while waiting and in_a_row < GIVE_UP_AFTER:
            league, team, name, attempt = waiting.popleft()
            sleep(SECONDS_BETWEEN)
            left = deadline - monotonic()
            if left <= 0:
                return
            try:
                found = _ask(mcp, league, team, name, timeout=min(REQUEST_SECONDS, left))
            except Exception as exc:
                result.failure = _kind(exc)
                if result.failure is FailureKind.AUTH:
                    return
                in_a_row += 1
                if attempt == 1 and result.failure.retryable:
                    waiting.append((league, team, name, 2))
            else:
                answers[name].append(found)
                in_a_row = 0
    finally:  # what did come is kept, whatever stopped the rest
        for name, got in answers.items():
            if got:
                store.put(
                    source=SOURCE,
                    dataset=_dataset(name),
                    fetched_at=clock.now(),
                    body=b'{"rosters":[' + b",".join(got) + b"]}",
                    meta={
                        "teams": len(got),
                        "of": len(wanted),
                        "complete": len(got) == len(wanted),
                    },
                )
                result.saved += len(got)
        if result.saved == result.due:
            result.failure = None  # the second try got it


def _ask(mcp: RatballMcp, league: League, team: str, name: str, *, timeout: float) -> bytes:
    """One team's roster under one source: which it was, and the answer as it came."""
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
    return classify_exception(exc)
