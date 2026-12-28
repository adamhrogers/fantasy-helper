"""RatBall's daily file: its own projections and DARKO's, for every player (ADR 0062).

RatBall's owner made it for this app and asked that bulk data come from it, not from the MCP
server. Its address isn't in this public repository: it's a setting, FH_RATBALL_FILE_URL. One row a
player and source, identified by the NBA's own player ID.

The two sources predict different things: DARKO the next game, RatBall the average over the rest of
the season. They are never compared with each other.
"""

import csv
import io
import math
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta

import httpx
from pydantic import SecretStr

from fantasy_helper.adapters import _http
from fantasy_helper.adapters._http import RETRY_STATUSES, RawResponse
from fantasy_helper.domain.ports import SystemClock

SOURCE = "ratball"
DATASET = "daily_file"
SOURCES = ("RatBall", "DARKO")
STATS = (
    "MIN", "PTS", "REB", "AST", "STL", "BLK", "TOV",
    "FG3M", "FG3A", "FGM", "FGA", "FTM", "FTA",
)  # fmt: skip
COLUMNS = ("source", "as_of", "player_id", "name", "team", "games_left", *STATS)
MIN_PLAYERS = 300  # for each source: there were 516 and 486 on 2026-12-28
ATTEMPTS = 3
TIMEOUT_SECONDS = 20.0  # for each read
TOTAL_SECONDS = 60.0  # for a whole answer
MAX_BYTES = 5_000_000  # it was 112 KB on 2026-12-28


@dataclass(frozen=True)
class Checked:
    rows: int
    as_of: date | None
    problem: str | None  # what looks wrong, without any of the file's own words


def daily_file(
    client: httpx.Client, url: SecretStr, *, monotonic: Callable[[], float] = time.monotonic
) -> RawResponse:
    """The file, or the last answer that wasn't one. Unlike `get_raw`, an answer has a limit on its
    whole time and its size: httpx only limits each read, and an endless one would hold the
    snapshot job until it's killed. Raises httpx.TransportError when no attempt gets an answer."""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            status, body = _read(client, url, monotonic)
        except httpx.TransportError:
            if attempt == ATTEMPTS:
                raise
        else:
            if status not in RETRY_STATUSES or attempt == ATTEMPTS:
                return RawResponse(
                    source=SOURCE, dataset=DATASET, url=url.get_secret_value(), params={},
                    headers={}, status_code=status, body=body, fetched_at=SystemClock().now(),
                    attempts=attempt,
                )  # fmt: skip
        _http._sleep(2.0 * attempt)
    raise AssertionError("unreachable")  # pragma: no cover


def _read(
    client: httpx.Client, url: SecretStr, monotonic: Callable[[], float]
) -> tuple[int, bytes]:
    deadline = monotonic() + TOTAL_SECONDS
    body = bytearray()
    with client.stream("GET", url.get_secret_value(), timeout=TIMEOUT_SECONDS) as response:
        for chunk in response.iter_bytes():
            body += chunk
            if len(body) > MAX_BYTES:
                raise httpx.ReadError("an answer far too long")
            if monotonic() > deadline:
                raise httpx.ReadTimeout("the answer took too long")
    return response.status_code, bytes(body)


def check(body: bytes, today: date) -> Checked:
    """Whether this is the file we know, whole and current. `today` is the NBA's Eastern day."""
    try:
        reader = csv.DictReader(io.StringIO(body.decode("utf-8-sig"), newline=""), strict=True)
        missing = set(COLUMNS) - set(reader.fieldnames or ())
        if missing:
            return Checked(0, None, f"{len(missing)} of {len(COLUMNS)} columns are missing")
        rows = list(reader)
    except (UnicodeDecodeError, csv.Error):
        return Checked(0, None, "not a CSV file")
    players = Counter(row["source"] for row in rows)
    for source in SOURCES:
        if players[source] < MIN_PLAYERS:
            few = f"only {players[source]} {source} players (expected at least {MIN_PLAYERS})"
            return Checked(len(rows), None, few)
    if len({(row["source"], row["player_id"]) for row in rows}) < len(rows):
        return Checked(len(rows), None, "a player is listed twice under one source")
    try:
        days = {date.fromisoformat(row["as_of"]) for row in rows}
        good = all(row["player_id"].isdecimal() for row in rows) and all(
            math.isfinite(value := float(row[stat])) and value >= 0
            for row in rows
            for stat in STATS
        )
    except (
        AttributeError,
        TypeError,
        ValueError,
    ):  # a short row leaves its last columns empty (None)
        good, days = False, set()
    if not good:
        return Checked(len(rows), None, "some values can't be read")
    oldest = min(days)
    if max(days) > today + timedelta(days=1):  # or a wrong date would hide a stale file
        return Checked(len(rows), max(days), f"it's dated {max(days)}, in the future")
    # It may not be made yet when the morning snapshot runs, so yesterday's is fine.
    if oldest < today - timedelta(days=1):
        return Checked(len(rows), oldest, f"it hasn't been updated since {oldest}")
    return Checked(len(rows), oldest, None)
