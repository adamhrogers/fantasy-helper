"""ESPN's injury list, saved raw with the date each player is expected back."""

import json
from collections.abc import Callable, Iterator
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest

from fantasy_helper.adapters import _http
from fantasy_helper.adapters.espn import public as espn
from fantasy_helper.adapters.redaction import redact_injuries
from fantasy_helper.pipeline.fixtures import INJURIES_FIXTURE
from fantasy_helper.pipeline.injuries import save_injuries
from fantasy_helper.storage.raw_store import LocalRawStore
from tests.contract.conftest import recorded

JULY, JANUARY = date(2027, 7, 1), date(2027, 1, 5)


def listed(name: str, back: str | None = "2027-01-11") -> dict[str, Any]:
    details = {"type": "Foot", "detail": "Fracture", "side": "Left"}
    return {
        "status": "Out", "date": "2026-12-28T23:11Z", "athlete": {"displayName": name},
        "details": details if back is None else {**details, "returnDate": back},
    }  # fmt: skip


def answer(*teams: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "timestamp": "2026-12-31T15:00:00Z",
        "injuries": [{"id": str(i), "injuries": team} for i, team in enumerate(teams)],
    }


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_http, "_sleep", lambda _seconds: None)


def save(
    store: LocalRawStore, respond: Callable[[httpx.Request], httpx.Response]
) -> tuple[str, str | None]:
    with _http.make_client(transport=httpx.MockTransport(respond)) as client:
        return save_injuries(client, store)


@pytest.mark.parametrize(
    ("data", "problem"),
    [
        (answer([listed("A"), listed("B")], [listed("C", None)]), None),
        (answer(), None),  # nobody listed: a summer day
        ([], "no injuries list"),
        ({"injuries": None}, "no injuries list"),
        (answer([]), "teams without any listed player"),
        ({"injuries": ["x", {"injuries": 3}]}, "teams without any listed player"),
        (
            answer([listed("A"), listed("B", None), listed("C", None)]),
            "only 1 of 3 listed players have a return date",
        ),
        (answer([{"details": None}]), "only 0 of 1 listed players have a return date"),
    ],
)
def test_a_list_that_looks_wrong_says_how(data: Any, problem: str | None) -> None:
    assert espn.validate_injuries(data, JULY) == problem


@pytest.mark.parametrize(
    ("today", "problem"),
    [
        (JANUARY, "only 29 listed players (expected at least 30)"),
        (date(2026, 10, 25), "only 29 listed players (expected at least 30)"),
        (date(2027, 4, 10), "only 29 listed players (expected at least 30)"),
        (date(2027, 4, 11), None),
        (date(2026, 10, 24), None),
    ],
)
def test_a_short_list_is_wrong_only_in_the_regular_season(today: date, problem: str | None) -> None:
    assert espn.validate_injuries(answer([listed("A")] * 29), today) == problem
    assert espn.validate_injuries(answer([listed("A")] * 30), today) is None


def test_a_recorded_list_is_read() -> None:
    """Real answers, names and words removed (`fh fixtures record --injuries`)."""
    data = recorded(INJURIES_FIXTURE)
    rows = espn.listed_injuries(data)
    assert len(rows) == 7
    assert espn.validate_injuries(data, JULY) is None
    assert {row["status"] for row in rows} <= {"Out", "Day-To-Day"}
    assert all(date.fromisoformat(row["details"]["returnDate"]) for row in rows)


def test_a_recording_holds_no_names_ids_or_words() -> None:
    links = [{"href": "https://www.espn.com/nba/player/_/id/1966/x"}]
    real = listed("LeBron James") | {
        "athlete": {"displayName": "LeBron James", "links": links},
        "type": {"name": "INJURY_STATUS_OUT"}, "shortComment": "He is out.", "longComment": "Foot.",
    }  # fmt: skip
    text = json.dumps(redact_injuries(answer([real])))
    assert not any(word in text for word in ("LeBron", "1966", "He is out", "longComment"))
    assert "Player 1" in text


def test_the_list_is_kept_exactly_as_it_came(tmp_path: Path) -> None:
    store = LocalRawStore(tmp_path)
    body = json.dumps(answer([listed("A")] * 20, [listed("B")] * 20))
    assert save(store, lambda _r: httpx.Response(200, text=body)) == ("40 players saved.", None)
    (key,) = store.keys("espn", "injuries")
    assert store.get(key) == body.encode()
    assert (store.meta(key)["items"], store.meta(key)["validation"]) == (40, "ok")


def test_an_answer_that_looks_wrong_is_kept_as_evidence(tmp_path: Path) -> None:
    store = LocalRawStore(tmp_path)
    saved = save(store, lambda _r: httpx.Response(200, text="<p>Sorry</p>"))
    assert saved == ("0 players saved.", "response is not JSON")
    assert len(store.keys("espn", "injuries")) == 1


def test_an_outage_is_a_problem_and_never_an_error(tmp_path: Path) -> None:
    store = LocalRawStore(tmp_path)
    assert save(store, lambda _r: httpx.Response(503)) == (
        "Not saved.", "the source's servers erred",
    )  # fmt: skip

    def offline(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline")

    assert save(store, offline) == ("Not saved.", "couldn't connect")
    assert store.keys("espn", "injuries") == []


def test_an_endless_answer_is_dropped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """It would hold the snapshot job until it's killed."""
    monkeypatch.setattr(espn, "INJURIES_MAX_BYTES", 1000)

    def drip() -> Iterator[bytes]:
        while True:
            yield b"a" * 100

    store = LocalRawStore(tmp_path)
    assert save(store, lambda _r: httpx.Response(200, content=drip())) == (
        "Not saved.", "couldn't connect",
    )  # fmt: skip
