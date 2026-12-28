"""What really went out: the saved report, read back the way the phone app gets it, and looked at.

The browser check on a pull request (`web/e2e`) shows that the code draws a good report well. It
runs on made-up data, so it can't see a bad morning: a player with no usual range, or a photo ESPN
doesn't have. This runs on the real one, after the reports are committed (ADR 0054, Update
2026-12-28). It can't see the phone's own drawing.

It only looks. It never raises and never changes a report, and what it says for the phone is counts
only (ADR 0011). Names are for the owner's own terminal (`fh report check`).
"""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date
from uuid import UUID

import httpx
from sqlalchemy.orm import Session

from fantasy_helper.adapters.espn.photos import has_photo
from fantasy_helper.domain.reports import ReportKind
from fantasy_helper.domain.screens import LeagueScreen
from fantasy_helper.observability.logs import get_logger
from fantasy_helper.storage.repositories import reports as saved_reports

log = get_logger(__name__)

PHOTOS_AT_ONCE = 8
PHOTO_SECONDS = 30.0  # for all of them: the morning's next job waits for this one


@dataclass(frozen=True)
class AppCheck:
    leagues: int = 0
    no_screen: int = 0  # reports the app can only show as plain cards
    players: int = 0
    no_range: tuple[str, ...] = ()  # played, and has no usual range or no mark
    no_photo: tuple[str, ...] = ()  # ESPN has no number for him, or no picture at that number
    photos_unknown: int = 0  # ESPN couldn't be asked
    broke: str | None = None  # the check itself failed: the kind of error, never its text

    def problems(self) -> list[str]:
        """For the run's warning: counts only."""
        if self.broke is not None:
            return [f"the saved report couldn't be checked ({self.broke})"]
        ranges, photos = len(self.no_range), len(self.no_photo)
        lines = []
        if self.no_screen:
            lines.append(
                f"in the app, {self.no_screen} league report(s) can't be drawn as a screen"
            )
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
            f"a usual range, {len(self.no_photo)} without a photo.{unknown}"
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
        screens = [report.screen for report in served.reports if report.screen is not None]
        names = {pid: name for screen in screens for pid, name in _players(screen).items()}
        numbers = {pid: served.espn_ids[pid] for pid in names if pid in served.espn_ids}
        with open_client() as client:
            missing, unknown = _photos(client, numbers, photo_seconds)
        found = AppCheck(
            leagues=len(served.reports),
            no_screen=len(served.reports) - len(screens),
            players=len(names),
            no_range=tuple(sorted({n for screen in screens for n in _without_range(screen)})),
            no_photo=tuple(sorted(names[pid] for pid in (names.keys() - numbers.keys()) | missing)),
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
    ]
    return {player.player_id: player.name for player in shown}


def _without_range(screen: LeagueScreen) -> list[str]:
    return [
        p.name
        for p in (screen.night.players() if screen.night else ())
        if p.value is not None and (p.low is None or p.high is None or p.mark is None)
    ]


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
