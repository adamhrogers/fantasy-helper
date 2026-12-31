"""The question for Claude's own add of the day (ADR 0067): which free agents are on offer, and
what is known about each this morning.

It is the question the paid tests asked (74 adds, 2026-12-28), except that a day to day player's
projected games count at his chance of playing, as everywhere else in the app (ADR 0063). It never
reads the user's takes: the pick has to be Claude's own before it hears them.

Everything is in the league's own value (`engine.recap.GameValue`), counted so a game he misses is
0: fantasy points, or a categories league's index above an empty box score.
"""

from collections import defaultdict
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from uuid import UUID

from sqlalchemy.orm import Session

from fantasy_helper.domain.calendar import NBA_TIMEZONE, sleeper_week_of
from fantasy_helper.domain.league import League
from fantasy_helper.domain.picks import PickFact, PickLeftOut, PickOption, PickSheet
from fantasy_helper.domain.projections import InjuryStatus
from fantasy_helper.domain.stats import StatLine
from fantasy_helper.engine.recap import GameValue
from fantasy_helper.engine.scoring import projected_points
from fantasy_helper.facts.availability import SITTING, chances_to_play
from fantasy_helper.facts.lock_in import MissingFactsError
from fantasy_helper.facts.projections import ProjectionBook, snapshots_as_of
from fantasy_helper.storage.repositories import league_data, nba, news, players
from fantasy_helper.storage.tables import PlayerGameStatRow, PlayerNewsRow, stat_line

DAYS = 7  # this many days count, today included
BY_NUMBERS = 8  # offered: the most projected,
BY_FORM = 4  # then the best of the rest over the last `FORM_DAYS`, with `FORM_GAMES` or more
FORM_DAYS, FORM_GAMES = 7, 2
SHOWN_GAMES = 6
NOTES, NOTE_CHARS = 3, 600
BIG_MINUTES = 20  # a teammate who plays less isn't worth a line when he's hurt
NOT_PLAYING = SITTING | {InjuryStatus.DAY_TO_DAY.value}
ACTIVE = InjuryStatus.ACTIVE.value


def load_pick(
    session: Session,
    league: League,
    *,
    now: datetime,
    box_scores: Sequence[PlayerGameStatRow],
    news_complete: bool = True,
) -> PickSheet | None:
    """None when there is nobody to offer, or no game left to pick before."""
    found = league_data.latest_rules(session, league.id)
    opening = nba.season_start(session, league.season)
    if found is None or opening is None:
        raise MissingFactsError("settings or the schedule aren't loaded yet")
    version, rules = found
    today = now.astimezone(NBA_TIMEZONE).date()
    last = today + timedelta(days=DAYS - 1)

    ahead: dict[str, list[tuple[date, str]]] = defaultdict(list)
    tips = []
    for _, tip, day, home, away in nba.games_between(session, league.season, today, last):
        if tip > now:  # a player can't be added in time for a game that has started
            tips.append(tip)
            ahead[home].append((day, f"vs {away}"))
            ahead[away].append((day, f"at {home}"))
    if not tips:
        return None

    past: dict[UUID, list[PlayerGameStatRow]] = defaultdict(list)  # oldest first, sat out or not
    for row in sorted(box_scores, key=lambda r: r.game_date):
        if row.game_date < today:
            past[row.player_id].append(row)
    played = {pid for pid, rows in past.items() if any(r.played for r in rows)}
    value = GameValue.for_league(
        rules.scoring, [stat_line(r) for rows in past.values() for r in rows if r.played]
    )
    nothing = value.of({})

    def worth(line: StatLine) -> float:
        return value.of(line) - nothing

    def projected(line: StatLine) -> float:
        if not line:
            return 0.0
        return projected_points(line, rules.scoring) if value.is_points else worth(line)

    rostered = {pid for _, pid, _ in league_data.latest_rosters(session, league.id)}
    known = players.with_external_id(session, league.platform.value)
    profiles = players.profiles(session, sorted(past))
    health = nba.latest_injuries(session, sorted(past), as_of=now)
    snapshots = snapshots_as_of(session, sleeper_week_of(opening, today), now)
    free = sorted(played - rostered)

    def status(pid: UUID) -> str:
        return health.get(pid, (ACTIVE, None))[0]

    def team(pid: UUID) -> str:
        return (profiles[pid][1] or "") if pid in profiles else ""

    left_out: dict[str, int] = defaultdict(int)
    pool = []
    for pid in free:
        if pid not in known:
            left_out["unmatched"] += 1
        elif status(pid) in SITTING:
            left_out["hurt"] += 1
        elif not ahead.get(team(pid)):
            left_out["no_games"] += 1
        else:
            pool.append(pid)
    if not pool:
        return None

    chances = chances_to_play(
        session, league.season, {pid: InjuryStatus(status(pid)) for pid in pool},
        before=today, box_scores=box_scores,
    )  # fmt: skip
    book = ProjectionBook(session, snapshots, pool, set())
    games: dict[UUID, list[tuple[date, str, float | None]]] = {}  # None: nobody projects it
    for pid in pool:
        lines = [(day, foe, book.for_game(pid, day)) for day, foe in sorted(ahead[team(pid)])]
        games[pid] = [
            (day, foe, None if line is None else projected(line) * chances[pid])
            for day, foe, line in lines
        ]
    total = {pid: sum(p or 0.0 for *_, p in games[pid]) for pid in pool}

    def form(pid: UUID) -> list[float]:
        since = today - timedelta(days=FORM_DAYS)
        return [worth(stat_line(r)) for r in past[pid] if r.played and r.game_date >= since]

    ranked = sorted(pool, key=lambda p: (-total[p], p))
    recent = {p: form(p) for p in ranked[BY_NUMBERS:]}
    hot = sorted(
        (p for p, scores in recent.items() if len(scores) >= FORM_GAMES),
        key=lambda p: (-sum(recent[p]) / len(recent[p]), p),
    )
    offered = sorted(ranked[:BY_NUMBERS] + hot[:BY_FORM], key=lambda p: (profiles[p][0], p))
    notes = news.newest(session, offered, as_of=now, season=league.season, limit=NOTES)

    def missing_teammates(pid: UUID) -> list[str]:
        lines = []
        for mate, rows in past.items():
            if mate == pid or not team(pid) or team(mate) != team(pid):
                continue
            minutes = [float(r.minutes or 0) for r in rows if r.played]
            average = sum(minutes) / len(minutes) if minutes else 0.0
            if average < BIG_MINUTES or status(mate) not in NOT_PLAYING:
                continue
            missed = 0
            for r in reversed(rows):
                if r.played:
                    break
                missed += 1
            lines.append(
                (-average, f"Teammate {profiles[mate][0]}: {_health(health[mate])}, averages "
                 f"{average:.0f} minutes, team games missed in a row: {missed}.")
            )  # fmt: skip
        return [line for _, line in sorted(lines)]

    unit = "fantasy points" if value.is_points else "category score"

    def marked_down(pid: UUID) -> str:
        if chances[pid] == 1 or not total[pid]:
            return ""
        return (
            f" These numbers already count each game at {chances[pid]:.0%} of its projection, "
            f"because he is listed {status(pid).replace('_', ' ')} and may sit."
        )

    def about(pid: UUID) -> list[str]:
        mine = [r for r in past[pid] if r.played]
        scores = [worth(stat_line(r)) for r in mine]
        minutes = [float(r.minutes or 0) for r in mine]
        days = "; ".join(
            f"{day:%a %b} {day.day} {foe} "
            + ("no projection" if p is None else "not expected to play" if p == 0 else f"{p:.1f}")
            for day, foe, p in games[pid]
        )
        shown = "; ".join(
            f"{_date(r.game_date)} {worth(stat_line(r)):.1f} in {float(r.minutes or 0):.0f} min"
            if r.played
            else f"{_date(r.game_date)} did not play"
            for r in reversed(past[pid][-SHOWN_GAMES:])
        )
        return [
            f"Team {team(pid)}. Status: {_health(health.get(pid, (ACTIVE, None)))}.",
            f"Projected {unit} from {_date(today)} to {_date(last)}: {total[pid]:.1f}, games: "
            f"{len(games[pid])}. {days}.{marked_down(pid)}",
            f"This season: {_count(len(mine), 'game')}, {sum(scores) / len(scores):.1f} {unit} and "
            f"{sum(minutes) / len(minutes):.1f} minutes a game.",
            f"Last {_count(len(past[pid][-SHOWN_GAMES:]), 'team game')}, newest first ({unit}): "
            f"{shown}.",
            *missing_teammates(pid),
            *([_note(n) for n in notes.get(pid, ())] or ["News: no notes this season."]),
        ]

    options, n = [], 0
    for k, pid in enumerate(offered, start=1):
        facts = []
        for line in about(pid):
            n += 1
            facts.append(PickFact(f"F{n}", line))
        options.append(
            PickOption(
                id=f"P{k}", player_id=pid, name=profiles[pid][0], projected=total[pid],
                games=len(games[pid]), status=status(pid), facts=tuple(facts),
            )
        )  # fmt: skip
    return PickSheet(
        day=today,
        last=last,
        points=value.is_points,
        options=tuple(options),
        considered=len(pool),
        left_out=PickLeftOut(**left_out),
        first_tip_utc=min(tips),
        projection_snapshot_ids=tuple(s for s in snapshots.values() if s),
        settings_version=version,
        news_complete=news_complete,
    )


def _count(n: int, what: str) -> str:
    return f"{n} {what}{'' if n == 1 else 's'}"


def _date(day: date) -> str:
    return f"{day:%b} {day.day}"


def _health(found: tuple[str, str | None]) -> str:
    status, note = found
    words = status.replace("_", " ")
    return f"{words} ({note})" if note and status != ACTIVE else words


def _note(note: PlayerNewsRow) -> str:
    """A provider's note on one line, so its text can't look like a fact of ours."""
    body = " ".join((note.body or "").split())
    cut = body[:NOTE_CHARS] + ("..." if len(body) > NOTE_CHARS else "")
    headline = " ".join(note.headline.split()).rstrip(".")
    day = note.published_at.astimezone(NBA_TIMEZONE).date()
    return f"News, {_date(day)}: {headline}. {cut}".rstrip()
