"""ESPN's injury list, saved raw with the date each player is expected back. Made-up players under
the real field names."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from fantasy_helper.adapters import _http
from fantasy_helper.adapters.espn import public as espn
from fantasy_helper.pipeline.injuries import save_injuries
from fantasy_helper.storage.raw_store import LocalRawStore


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
    assert espn.validate_injuries(data) == problem


def test_the_list_is_kept_exactly_as_it_came(tmp_path: Path) -> None:
    store = LocalRawStore(tmp_path)
    body = json.dumps(answer([listed("A")], [listed("B"), listed("C")]))
    assert save(store, lambda _r: httpx.Response(200, text=body)) == ("3 players saved.", None)
    (key,) = store.keys("espn", "injuries")
    assert store.get(key) == body.encode()
    assert (store.meta(key)["items"], store.meta(key)["validation"]) == (3, "ok")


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
