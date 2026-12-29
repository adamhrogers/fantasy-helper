"""RatBall's daily file (ADR 0062). The column names are the real file's, read on 2026-12-28. The
rows are made up: the repo is public, so RatBall's numbers can't be in it."""

import json
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from fantasy_helper.adapters import _http
from fantasy_helper.adapters.ratball import MAX_BYTES, check, daily_file
from fantasy_helper.pipeline.ratball import save_daily_file
from fantasy_helper.storage.raw_store import LocalRawStore, RawStoreUnavailableError

HEADER = (
    "source,as_of,player_id,name,team,games_left,"
    "MIN,PTS,REB,AST,STL,BLK,TOV,FG3M,FG3A,FGM,FGA,FTM,FTA"
)
URL = SecretStr("https://ratball.example/file")
TODAY = date(2026, 12, 29)


def made_up(*, players: int = 300, as_of: str = "2026-12-29") -> str:
    rows = [
        f'{source},{as_of},{i},"Example, Ada {i}",WAS,{"40.5" if source == "RatBall" else ""},'
        "30.0,20.0,5.0,4.0,1.0,0.5,2.0,2.0,5.0,7.0,15.0,4.0,5.0"
        for source in ("RatBall", "DARKO")
        for i in range(players)
    ]
    return "\r\n".join([HEADER, *rows]) + "\r\n"


def test_a_whole_file_from_today_or_yesterday_passes() -> None:
    assert check(made_up().encode(), TODAY).problem is None
    checked = check(made_up(as_of="2026-12-28").encode(), TODAY)
    assert (checked.rows, checked.as_of, checked.problem) == (600, date(2026, 12, 28), None)


@pytest.mark.parametrize(
    ("body", "problem"),
    [
        (made_up(as_of="2026-12-27"), "it hasn't been updated since 2026-12-27"),
        (made_up(players=299), "only 299 RatBall players (expected at least 300)"),
        (made_up().replace("DARKO", "Other"), "only 0 DARKO players (expected at least 300)"),
        (made_up().replace(",FTM,", ",FT,"), "1 of 19 columns are missing"),
        (made_up().replace("DARKO,2026-12-29,1,", "DARKO,2026-12-29,2,"), "listed twice"),
        (made_up().replace("30.0,20.0", "30.0,", 1), "some values can't be read"),
        (made_up().replace("30.0,20.0", "30.0,nan", 1), "some values can't be read"),
        (made_up(as_of="2027-12-29"), "it's dated 2027-12-29, in the future"),
        (made_up().replace("2026-12-29,1,", "2026-12-29,,", 1), "some values can't be read"),
        (made_up().replace("30.0,20.0", "30.0,-2.0", 1), "some values can't be read"),
        (made_up()[:-12], "some values can't be read"),  # cut off partway through the last row
        ("<!DOCTYPE html><p>Sign in</p>", "19 of 19 columns are missing"),
        ("", "19 of 19 columns are missing"),
    ],
)
def test_a_file_that_looks_wrong_says_how(body: str, problem: str) -> None:
    assert problem in (check(body.encode(), TODAY).problem or "")


def test_bytes_that_arent_text_are_a_problem_not_a_crash() -> None:
    assert check(b"\xff\xfe\x00", TODAY).problem == "not a CSV file"


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_http, "_sleep", lambda _seconds: None)


def save(
    store: LocalRawStore, answer: Callable[[httpx.Request], httpx.Response]
) -> tuple[str, str | None]:
    with _http.make_client(transport=httpx.MockTransport(answer)) as client:
        return save_daily_file(client, store, URL)


def test_the_file_is_kept_exactly_as_it_came(tmp_path: Path) -> None:
    store = LocalRawStore(tmp_path)
    body = made_up(as_of=datetime.now(UTC).date().isoformat())
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return httpx.Response(200, text=body, headers={"set-cookie": "session=x"})

    assert save(store, answer) == ("600 rows saved.", None)
    assert asked == [URL.get_secret_value()]
    (key,) = store.keys("ratball", "daily_file")
    assert store.get(key) == body.encode()
    meta = store.meta(key)
    assert (meta["items"], meta["validation"]) == (600, "ok")
    text = json.dumps(meta)
    assert "session" not in text
    assert "example" not in text  # nor the address


def test_a_file_that_looks_wrong_is_kept_as_evidence(tmp_path: Path) -> None:
    store = LocalRawStore(tmp_path)
    saved, problem = save(store, lambda _r: httpx.Response(200, text="<p>Sign in</p>"))
    assert (saved, problem) == ("0 rows saved.", "19 of 19 columns are missing")
    assert len(store.keys("ratball", "daily_file")) == 1


def test_an_outage_is_a_problem_and_never_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = LocalRawStore(tmp_path)
    down = save(store, lambda _r: httpx.Response(503))
    assert down == ("Not saved.", "the source's servers erred")

    def offline(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline")

    assert save(store, offline) == ("Not saved.", "couldn't connect")

    def full(**_kwargs: object) -> str:
        raise RawStoreUnavailableError("down")

    monkeypatch.setattr(store, "put", full)
    unsaved = save(store, lambda _r: httpx.Response(200, text=made_up()))
    assert unsaved == ("Not saved.", "the raw store (R2) was unreachable")
    assert store.keys("ratball", "daily_file") == []


def test_an_endless_answer_ends_on_time() -> None:
    """httpx limits each read, not the whole answer, so this would hold the job."""
    seconds = [0.0]

    def drip() -> Iterator[bytes]:
        while True:
            seconds[0] += 15
            yield b"a"

    transport = httpx.MockTransport(lambda _r: httpx.Response(200, content=drip()))
    with _http.make_client(transport=transport) as client, pytest.raises(httpx.ReadTimeout):
        daily_file(client, URL, monotonic=lambda: seconds[0])
    assert seconds[0] == 3 * 75  # three attempts, a minute each


def test_a_huge_answer_is_dropped(tmp_path: Path) -> None:
    store = LocalRawStore(tmp_path)
    big = b"a" * (MAX_BYTES + 1)
    assert save(store, lambda _r: httpx.Response(200, content=big)) == (
        "Not saved.", "couldn't connect",
    )  # fmt: skip


def test_a_blip_is_asked_again(tmp_path: Path) -> None:
    answers = [httpx.Response(503), httpx.Response(200, text=made_up())]
    saved, _ = save(LocalRawStore(tmp_path), lambda _r: answers.pop(0))
    assert (saved, answers) == ("600 rows saved.", [])
