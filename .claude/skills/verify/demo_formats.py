"""Made-up lock-in and categories leagues for `demo.py`: what the new look's other two screens draw
(ADR 0054). Both are a busy mid-week morning with Claude's words. Every player and number is
invented. The locks are real rows, so the buttons work against the real API.
"""

from collections.abc import Iterator
from datetime import date, datetime, timedelta
from uuid import UUID

from demo_points import ending, games, night, pid, rostered, season_view, swing

from fantasy_helper.domain._base import utc_now
from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.facts import FactMatchup
from fantasy_helper.domain.projections import InjuryStatus
from fantasy_helper.domain.reports import Card, CardKind, ReportDocument, ReportKind
from fantasy_helper.domain.screens import (
    CategoryBar,
    CategoryBoard,
    DayStatus,
    LastNight,
    LeagueScreen,
    LockAdvice,
    LockBoard,
    LockGame,
    LockStarter,
    ScreenMode,
    Standing,
)

RIVALS = "Rim Protectors United"
LOCK_SUMMARY = (
    "Lock Tatham and give Foxworth another game. You lead by 48.5, so a safe score helps you more "
    "than a big swing from here."
)
CATEGORY_SUMMARY = (
    "You are winning five and losing three. Steals are level and threes are one make apart, so "
    "those two decide your cushion."
)


def starter(name: str, start: date, played: dict[int, float], *, locked: int | None = None,
            can_lock: bool = False, advice: LockAdvice | None = None,
            left: tuple[date, ...] = ()) -> LockStarter:  # fmt: skip
    """`played` is {day of the week: points}, and `locked` is one of those days."""
    made = {
        day: LockGame(
            game_id=pid(f"game {day} {name}"), day=start + timedelta(days=day), points=pts
        )
        for day, pts in played.items()
    }
    return LockStarter(
        player_id=pid(name), name=name, slot="UTIL", games=tuple(made.values()),
        locked_game_id=None if locked is None else made[locked].game_id,
        lockable_game_id=made[max(made)].game_id if can_lock else None,
        advice=advice, days_left=left,
    )  # fmt: skip


def call(name: str, score: float, waiting: float, ahead: float, by: datetime,
         claude: str) -> LockAdvice:  # fmt: skip
    return LockAdvice(
        recommendation_id=pid(f"lock {name}"), lock=score >= waiting, score=score, waiting=waiting,
        near_tie=abs(score - waiting) < 2, ahead=ahead, decide_by=by, claude=claude,
    )  # fmt: skip


def lock_board(today: date) -> LockBoard:
    start = today - timedelta(days=3)
    d = [today + timedelta(days=i) for i in range(4)]
    # Each decision is due when his next game starts, at 7:30 PM Eastern.
    fri, sat = (datetime(x.year, x.month, x.day, 19, 30, tzinfo=NBA_TIMEZONE) for x in d[1:3])
    return LockBoard(
        mine=(
            starter("Shai Gilford-Alexandrov", start, {0: 38.0, 1: 52.5}, locked=1, left=(d[2],)),
            starter("Tyrese Hallibird", start, {2: 47.0}, locked=2, left=(d[1], d[3])),
            starter("Anton Edwardson", start, {0: 44.5, 2: 29.0}, locked=0),
            starter("Bam Adebayor", start, {1: 41.0}, locked=1, left=(d[1],)),
            starter("Paolo Bancherini", start, {2: 36.5}, locked=2, left=(d[2],)),
            starter("Jason Tatham", start, {0: 31.0, 2: 46.0}, can_lock=True, left=(d[2],),
                    advice=call("Tatham", 46.0, 39.8, 0.79, sat,
                                "Take it. He would need one of his best games to beat this.")),
            starter("Chester Holmgrenson", start, {2: 40.5}, can_lock=True, left=(d[1], d[3]),
                    advice=call("Holmgrenson", 40.5, 39.7, 0.53, fri,
                                "Close to a coin flip. You are ahead, so the safe score wins.")),
            starter("De'Marcus Foxworth", start, {2: 31.5}, can_lock=True, left=(d[1], d[3]),
                    advice=call("Foxworth", 31.5, 38.6, 0.81, fri,
                                "Two chances left to beat a below average night.")),
            starter("Jaylen Bruntson", start, {}, left=(d[0], d[2])),
            starter("Walker Kesslering", start, {0: 18.0, 2: 24.5}, can_lock=True),
        ),
        theirs=(
            starter("Donovan Mitchum", start, {1: 49.0}, locked=1, left=(d[1],)),
            starter("Jaylen Brownfield", start, {0: 45.5, 2: 33.0}, locked=0),
            starter("Brandon Millerton", start, {2: 40.0}, locked=2),
            starter("Darius Garlander", start, {0: 38.5}, locked=0, left=(d[1],)),
            starter("Jalen Willingham", start, {0: 38.0, 2: 44.5}, left=(d[1],)),
            starter("Josh Hartwell", start, {0: 33.5, 1: 27.0, 2: 30.0}, left=(d[2],)),
            starter("Jamal Murrayfield", start, {1: 36.0}, left=(d[0],)),
            starter("Jaden McDanielson", start, {1: 29.5}),
            starter("Lauri Markkanova", start, {}, left=(d[0], d[3])),
            starter("Myles Turnbull", start, {}, left=(d[1],)),
        ),
    )  # fmt: skip


def lock_screen(today: date) -> LeagueScreen:
    d = [today + timedelta(days=i) for i in range(4)]
    board = lock_board(today)
    starts = DayStatus.STARTS
    return LeagueScreen(
        mode=ScreenMode.LOCK_IN, week=9, week_start=today - timedelta(days=3), week_end=d[3],
        opponent=RIVALS,
        matchup=FactMatchup(opponent=RIVALS, my_points=402.0, my_sd=24.0, their_points=392.0,
                            their_sd=30.0, win_probability=0.58),
        my_range=ending(402.0, 24.0, lock_in=True),
        their_range=ending(392.0, 30.0, lock_in=True),
        swings=(swing("Jason Tatham", True, 0.45, 1, 21.7, 9.8, (0.74, 0.46)),),
        odds_call_id=pid("lock odds"),
        games_left=games(d[0], [(1, 0, 2), (2, 0, 2), (2, 0, 1), (2, 0, 1)]),
        night=LastNight(
            day=today - timedelta(days=1), games=8, opponent=RIVALS, lineups_known=True,
            my_points=201.5, their_points=114.5,
            mine=(
                night("Tyrese Hallibird", 47.0, (41.2, 8.0), line="24 5 12 9 17"),
                night("Jason Tatham", 46.0, (39.7, 9.0), line="31 8 4 11 21"),
                night("Chester Holmgrenson", 40.5, (35.5, 7.5), line="19 11 2 7 12"),
                night("Paolo Bancherini", 36.5, (37.0, 8.0), line="22 7 4 8 19"),
                night("De'Marcus Foxworth", 31.5, (40.4, 7.5), line="18 3 6 7 20"),
            ),
            theirs=(
                night("Jalen Willingham", 44.5, (36.0, 8.0), owner=RIVALS, line="26 6 6 10 18"),
                night("Brandon Millerton", 40.0, (33.0, 8.8), owner=RIVALS, line="25 6 3 9 17"),
                night("Josh Hartwell", 30.0, (31.0, 6.0), owner=RIVALS, line="14 9 4 5 11"),
            ),
            top=(night("Nikola Jokanović", 66.5, (55.0, 12.0), owner="Glass Cleaners",
                       line="34 16 13 13 21"),),
        ),
        roster=(
            rostered("Tyrese Hallibird", "PG", {d[1]: starts, d[3]: starts}, 0),
            rostered("Jason Tatham", "SF", {d[2]: starts}, 0),
            rostered("Jaylen Bruntson", "PG", {d[0]: starts, d[2]: starts}, 0),
            rostered("Ayo Dosanto", "BENCH", {d[1]: DayStatus.BENCH}, 0),
        ),
        listed={pid("Jason Tatham"): InjuryStatus.OUT,
                pid("Brandon Millerton"): InjuryStatus.DAY_TO_DAY,
                pid("Jaylen Bruntson"): InjuryStatus.DAY_TO_DAY},
        locks=board, season=season_view(points=True), summary=LOCK_SUMMARY,
    )  # fmt: skip


def bar(name: str, mine: float, theirs: float, lean: float, *, ratio: bool = False,
        lower: bool = False) -> CategoryBar:  # fmt: skip
    standing = Standing.WINNING if lean > 0 else Standing.LOSING if lean < 0 else Standing.TIED
    return CategoryBar(name=name, mine=mine, theirs=theirs, ratio=ratio,
                       higher_is_better=not lower, standing=standing, lean=lean)  # fmt: skip


def category_screen(today: date) -> LeagueScreen:
    d = [today + timedelta(days=i) for i in range(4)]
    last = today - timedelta(days=1)
    starts, bench = DayStatus.STARTS, DayStatus.BENCH
    return LeagueScreen(
        mode=ScreenMode.CATEGORIES, week=9, week_start=today - timedelta(days=3), week_end=d[3],
        opponent=RIVALS,
        games_left=games(d[0], [(7, 0, 6), (10, 1, 8), (8, 0, 9), (6, 0, 7)]),
        night=LastNight(
            day=last, games=8, opponent=RIVALS, lineups_known=True,
            mine=(
                night("Vic Wembley", 4.6, (2.7, 1.7), line="31 12 4 11 20"),
                night("Pasqual Siakamoto", 1.8, (1.1, 1.5), line="22 7 3 9 13"),
                night("Kevin Durante", 1.4, (1.3, 1.4), line="27 5 4 10 18"),
                night("Joey Embleton", -1.5, (2.2, 1.8), line="11 5 1 4 13", expected=False),
                night("Tyrell Maxwell", -1.2, (1.2, 1.9), line="9 3 5 3 14"),
            ),
            theirs=(
                night("Donovan Mitchum", 2.4, (1.9, 1.6), owner=RIVALS, line="31 4 6 11 22"),
                night("Darius Garlander", -2.1, (0.4, 1.5), owner=RIVALS, line="8 2 5 3 13"),
            ),
            top=(night("Nikola Jokanović", 5.4, (4.1, 2.0), owner="Glass Cleaners",
                       line="34 16 13 13 21"),),
        ),
        roster=(
            rostered("Vic Wembley", "C", {d[0]: starts, d[2]: starts}, 0),
            rostered("Pasqual Siakamoto", "PF", {d[1]: starts}, 0),
            rostered("Kevin Durante", "SF", {d[1]: starts, d[3]: starts}, 0),
            rostered("Joey Embleton", "C", {d[1]: starts}, 0),
            rostered("Tyrell Maxwell", "SG", {d[1]: starts}, 0),
            rostered("Donovan Clingman", "BENCH", {d[1]: bench}, 0),
        ),
        categories=CategoryBoard(
            week=9, through=last, final=False, opponent=RIVALS,
            bars=(
                bar("PTS", 1412, 1388, 0.35), bar("REB", 171, 158, 0.45),
                bar("AST", 96, 118, -0.85), bar("STL", 24, 24, 0), bar("BLK", 14, 19, -0.55),
                bar("3PM", 52, 51, 0.1), bar("FG%", 0.4812, 0.4623, 0.7, ratio=True),
                bar("FT%", 0.7718, 0.8209, -1, ratio=True), bar("TO", 47, 55, 0.5, lower=True),
            ),
        ),
        season=season_view(points=False),
        summary=CATEGORY_SUMMARY,
    )  # fmt: skip


def told(today: date) -> Iterator[tuple[LockStarter, LockGame]]:
    """The locks to save as already tapped."""
    board = lock_board(today)
    for s in (*board.mine, *board.theirs):
        for game in s.games:
            if game.game_id == s.locked_game_id:
                yield s, game


def format_reports(user_id: UUID, today: date, lock: UUID, cats: UUID) -> list[ReportDocument]:
    def summary(text: str) -> Card:
        return Card(id="ai-summary", kind=CardKind.RECAP, title="Claude's take", body=text)

    return [
        ReportDocument(user_id=user_id, league_id=league, kind=ReportKind.DAILY, for_date=today,
                       generated_at=utc_now(), cards=(summary(text),), screen=screen)
        for league, text, screen in (
            (lock, LOCK_SUMMARY, lock_screen(today)),
            (cats, CATEGORY_SUMMARY, category_screen(today)),
        )
    ]  # fmt: skip
