"""What really went out: the saved report, read back the way the phone app gets it, and looked at.

The browser check on a pull request (`web/e2e`) shows that the code draws a good report well. It
runs on made-up data, so it can't see a bad morning: a player with no usual range, or a photo ESPN
doesn't have. This runs on the real one, after the reports are committed (ADR 0054, Update
2026-12-28). It can't see the phone's own drawing.

It only looks. It never raises and never changes a report, and what it says for the phone is counts
only (ADR 0011). Names are for the owner's own terminal (`fh report check`).
"""

from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date, timedelta
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from fantasy_helper.adapters.espn.photos import has_photo
from fantasy_helper.domain.reports import ReportDocument, ReportKind
from fantasy_helper.domain.screens import LeagueScreen, ScreenMode
from fantasy_helper.observability.logs import get_logger
from fantasy_helper.storage.repositories import reports as saved_reports
from fantasy_helper.storage.tables import PlayerGameStatRow

log = get_logger(__name__)

PHOTOS_AT_ONCE = 8
PHOTO_SECONDS = 30.0  # for all of them: the morning's next job waits for this one
MANY_PHOTOS = 3  # this many missing is never just a player ESPN has no picture of


@dataclass(frozen=True)
class AppCheck:
    leagues: int = 0
    no_screen: int = 0  # reports the app can only show as plain cards
    players: int = 0
    no_range: tuple[str, ...] = ()  # played, and has no usual range or no mark
    first_games: int = 0  # no range by design: his first game, and nobody projected him
    no_night: int = 0  # screens that say last night's recap couldn't be built
    no_photo: tuple[str, ...] = ()  # ESPN has no number for him, or no picture at that number
    # Of those, the ones the report before this showed too. The app shows their initials, and a
    # player ESPN never photographed would otherwise warn every morning (ADR 0026).
    no_photo_again: int = 0
    photos_unknown: int = 0  # ESPN couldn't be asked
    broke: str | None = None  # the check itself failed: the kind of error, never its text

    def problems(self) -> list[str]:
        """For the run's warning: counts only."""
        if self.broke is not None:
            return [f"the saved report couldn't be checked ({self.broke})"]
        ranges, photos = len(self.no_range), len(self.no_photo)
        if photos < MANY_PHOTOS:
            photos -= self.no_photo_again
        lines = []
        if self.no_screen:
            lines.append(
                f"in the app, {self.no_screen} league report(s) can't be drawn as a screen"
            )
        if self.no_night:
            lines.append(f"in the app, {self.no_night} league(s) have no recap of last night")
        if ranges:
            lines.append(f"in the app, {ranges} player(s) played but have no usual range")
        if photos:
            lines.append(f"in the app, {photos} player(s) have no photo")
        return lines

    def detail(self) -> str:
        if self.broke is not None:
            return f"not checked ({self.broke})."
        unknown = f" ESPN couldn't be asked about {self.photos_unknown}." * bool(
            self.photos_unknown
        )
        return (
            f"{self.leagues} league reports, {self.players} players: {len(self.no_range)} without "
            f"a usual range ({self.first_games} more in a first game), {len(self.no_photo)} "
            f"without a photo.{unknown}"
        )


def check_app(
    open_session: Callable[[], AbstractContextManager[Session]],
    open_client: Callable[[], AbstractContextManager[httpx.Client]],
    *,
    user_id: UUID,
    for_date: date | None = None,
    photo_seconds: float = PHOTO_SECONDS,
) -> AppCheck:
    """Look at one day's saved daily reports (default: the latest). Never raises."""
    try:
        with open_session() as session:
            # The API's own read, so an answer the app would get is what is looked at.
            served = saved_reports.for_phone(session, user_id, ReportKind.DAILY, for_date)
            screens = [r.screen for r in served.reports if r.screen and _can_be_drawn(r.screen)]
            bare = {pid: name for screen in screens for pid, name in _without_range(screen)}
            nights = [screen.night.day for screen in screens if screen.night]
            known = _played_before(session, bare.keys(), max(nights)) if nights else set()
            before = _shown_before(session, user_id, served.reports)
        names = {pid: name for screen in screens for pid, name in _players(screen).items()}
        numbers = {pid: served.espn_ids[pid] for pid in names if pid in served.espn_ids}
        with open_client() as client:
            missing, unknown = _photos(client, numbers, photo_seconds)
        without = (names.keys() - numbers.keys()) | missing
        found = AppCheck(
            leagues=len(served.reports),
            no_screen=len(served.reports) - len(screens),
            players=len(names),
            no_range=tuple(sorted(name for pid, name in bare.items() if pid in known)),
            first_games=len(bare.keys() - known),
            no_night=sum(screen.night is None for screen in screens),
            no_photo=tuple(sorted(names[pid] for pid in without)),
            no_photo_again=len(without & before),
            photos_unknown=unknown,
        )
    except Exception as exc:
        found = AppCheck(broke=type(exc).__name__)
    log.info(
        "app_checked", leagues=found.leagues, no_screen=found.no_screen, players=found.players,
        no_range=len(found.no_range), no_photo=len(found.no_photo),
        photos_unknown=found.photos_unknown, broke=found.broke,
    )  # fmt: skip
    return found


def _players(screen: LeagueScreen) -> dict[UUID, str]:
    """Everyone the screen shows a circle for."""
    shown = [
        *screen.roster,
        *(screen.night.players() if screen.night else ()),
        *((*screen.locks.mine, *screen.locks.theirs) if screen.locks else ()),
        *(player for move in screen.moves for player in (move.add, move.drop)),
        *(
            player
            for move in (screen.season.moves if screen.season else ())
            for player in (move.add, move.drop)
        ),
        *((screen.agent.pick,) if screen.agent else ()),
    ]
    return {player.player_id: player.name for player in shown}


def _can_be_drawn(screen: LeagueScreen) -> bool:
    """The app's own rule (`web/src/lib/screen.ts:screenOf`): anything else is shown as cards."""
    return screen.mode is not ScreenMode.LOCK_IN or screen.locks is not None


def _without_range(screen: LeagueScreen) -> list[tuple[UUID, str]]:
    return [
        (p.player_id, p.name)
        for p in (screen.night.players() if screen.night else ())
        if p.value is not None and (p.low is None or p.high is None or p.mark is None)
    ]


def _played_before(session: Session, player_ids: Iterable[UUID], night: date) -> set[UUID]:
    """The players with an earlier game: their own games are enough for a range."""
    return set(
        session.scalars(
            select(PlayerGameStatRow.player_id).where(
                PlayerGameStatRow.player_id.in_(list(player_ids)),
                PlayerGameStatRow.game_date < night,
                PlayerGameStatRow.played,
            )
        )
    )


def _shown_before(session: Session, user_id: UUID, reports: Sequence[ReportDocument]) -> set[UUID]:
    """Everyone the day before's screens showed."""
    if not reports:
        return set()
    earlier = saved_reports.for_phone(
        session, user_id, ReportKind.DAILY, reports[0].for_date - timedelta(days=1)
    )
    return {pid for r in earlier.reports if r.screen is not None for pid in _players(r.screen)}


def _photos(
    client: httpx.Client, numbers: dict[UUID, str], seconds: float
) -> tuple[set[UUID], int]:
    """The players with no picture, and how many couldn't be asked about in time."""
    pool = ThreadPoolExecutor(PHOTOS_AT_ONCE)
    try:
        asked = {pool.submit(has_photo, client, espn_id): pid for pid, espn_id in numbers.items()}
        done, late = wait(asked, timeout=seconds)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    failed = {f for f in done if f.exception() is not None}
    return {asked[f] for f in done - failed if not f.result()}, len(failed) + len(late)
