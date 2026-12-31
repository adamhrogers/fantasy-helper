"""The NBA's official injury report: a PDF, published every 15 minutes, free and without a login
(ADR 0073). It lists every team's players for today's games, and tomorrow's from the evening on.

It is undocumented. The file name is the Eastern time it was made at.
"""

import io
import re
from collections.abc import Iterator
from datetime import date, datetime, timedelta

import httpx
from pypdf import PdfReader

from fantasy_helper.adapters._http import RawResponse, get_limited
from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.projections import InjuryStatus
from fantasy_helper.domain.records import GameStatusRecord

SOURCE = "nba"
DATASET = "injury_report"
URL = "https://ak-static.cms.nba.com/referee/injury/Injury-Report_{at:%Y-%m-%d_%I_%M%p}.pdf"
EVERY = timedelta(minutes=15)
MAX_BYTES = 5_000_000  # a busy night's is under 200 KB

# The app has one status for "may play" (ADR 0063), so three of the NBA's become it.
STATUSES = {
    "Out": InjuryStatus.OUT,
    "Doubtful": InjuryStatus.DAY_TO_DAY,
    "Questionable": InjuryStatus.DAY_TO_DAY,
    "Probable": InjuryStatus.DAY_TO_DAY,
    "Available": InjuryStatus.ACTIVE,
}
TEAMS = {
    "Atlanta Hawks": "ATL", "Boston Celtics": "BOS", "Brooklyn Nets": "BKN",
    "Charlotte Hornets": "CHA", "Chicago Bulls": "CHI", "Cleveland Cavaliers": "CLE",
    "Dallas Mavericks": "DAL", "Denver Nuggets": "DEN", "Detroit Pistons": "DET",
    "Golden State Warriors": "GSW", "Houston Rockets": "HOU", "Indiana Pacers": "IND",
    "LA Clippers": "LAC", "Los Angeles Clippers": "LAC", "Los Angeles Lakers": "LAL",
    "Memphis Grizzlies": "MEM", "Miami Heat": "MIA", "Milwaukee Bucks": "MIL",
    "Minnesota Timberwolves": "MIN", "New Orleans Pelicans": "NOP", "New York Knicks": "NYK",
    "Oklahoma City Thunder": "OKC", "Orlando Magic": "ORL", "Philadelphia 76ers": "PHI",
    "Phoenix Suns": "PHX", "Portland Trail Blazers": "POR", "Sacramento Kings": "SAC",
    "San Antonio Spurs": "SAS", "Toronto Raptors": "TOR", "Utah Jazz": "UTA",
    "Washington Wizards": "WAS",
}  # fmt: skip
_DATE = re.compile(r"\b(\d\d)/(\d\d)/(\d{4})\b")
_SLACK = 3.0  # a column's text can start this much left of its heading


class ReportUnreadableError(ValueError):
    """The report isn't laid out the way it was: none of it is used."""


def fetch(client: httpx.Client, now: datetime, *, tries: int = 3) -> RawResponse | None:
    """The newest report, up to `tries` back: one can be a few minutes late. None when none of them
    is there (the NBA's server answers 403 or 404 for a file it doesn't have)."""
    local = now.astimezone(NBA_TIMEZONE)
    at = local.replace(minute=local.minute - local.minute % 15, second=0, microsecond=0)
    for _ in range(tries):
        response = get_limited(
            client, source=SOURCE, dataset=DATASET, url=URL.format(at=at), max_bytes=MAX_BYTES
        )
        if response.ok:
            return response
        if response.status_code not in (403, 404):
            break
        at -= EVERY
    return None


def read(body: bytes) -> list[GameStatusRecord]:
    """Every listed player, by game day. The words are placed by where they are on the page: each
    belongs to the column whose heading starts at or before it."""
    found: list[GameStatusRecord] = []
    day: date | None = None
    team: str | None = None
    columns: tuple[float, float, float, float] | None = None
    unread = 0
    for line in _lines(body):
        words = [word for _, word in line]
        if {"Player", "Current", "Reason"} <= set(words):
            columns = _columns(line)
            continue
        if columns is None or "Report:" in words or "Page" in words:
            continue  # the title above the headings, and each page's number
        at_team, at_player, at_status, at_reason = columns
        if when := _DATE.search(_between(line, 0, at_team)):
            month, dom, year = (int(part) for part in when.groups())
            day = date(year, month, dom)
        # Each is named once, above all of its games or players.
        if named := _between(line, at_team, at_player):
            team = TEAMS.get(named)  # one we don't know leaves his players unread, not misplaced
        name, status = _between(line, at_player, at_status), _between(line, at_status, at_reason)
        if not name and not status:
            continue  # a reason that runs on to another line, or a team that hasn't reported yet
        if day is None or team is None or status not in STATUSES or "," not in name:
            unread += 1
            continue
        last, first = name.split(",", 1)
        found.append(
            GameStatusRecord(
                name=f"{first.strip()} {last.strip()}",
                nba_team=team,
                game_date=day,
                status=STATUSES[status],
            )
        )
    if columns is None:
        raise ReportUnreadableError("no column headings")
    if unread > max(2, 0.03 * len(found)):
        raise ReportUnreadableError(f"{unread} lines couldn't be read, {len(found)} could")
    return found


Line = list[tuple[float, str]]  # (how far from the left, word)


def _lines(body: bytes) -> Iterator[Line]:
    try:
        reader = PdfReader(io.BytesIO(body))
        for page in reader.pages:
            rows: dict[int, Line] = {}

            def see(
                text: str, _cm: object, tm: list[float], _font: object, _size: object,
                rows: dict[int, Line] = rows,
            ) -> None:  # fmt: skip
                if text.strip():
                    rows.setdefault(round(tm[5]), []).append((tm[4], text.strip()))

            page.extract_text(visitor_text=see)
            for height in sorted(rows):  # measured from the top of the page
                yield sorted(rows[height])
    except Exception as exc:  # pypdf raises many kinds on a file that isn't what it says
        raise ReportUnreadableError(f"not a readable PDF ({type(exc).__name__})") from exc


def _columns(line: Line) -> tuple[float, float, float, float]:
    starts = {word: x - _SLACK for x, word in line}
    try:
        return starts["Team"], starts["Player"], starts["Current"], starts["Reason"]
    except KeyError as exc:
        raise ReportUnreadableError(f"no {exc} column") from exc


def _between(line: Line, start: float, end: float) -> str:
    return " ".join(word for x, word in line if start <= x < end)
