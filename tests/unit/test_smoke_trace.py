"""The doctor's smoke trace: sent, then read back through LangSmith's v2 lookup."""

import uuid
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from fantasy_helper.config import Settings
from fantasy_helper.observability.tracing import send_smoke_trace
from tests.fake_servers import FakeLangSmith

PROJECT = "fh-test-project"
PROJECT_ID = str(uuid.UUID(int=7))


class ReadableLangSmith(FakeLangSmith):
    """Also answers the project lookup and the v2 run lookup, after `misses` 404s."""

    def __init__(self, misses: int = 0) -> None:
        super().__init__()
        self.misses = misses

    def respond(self, path: str) -> tuple[int, Any, dict[str, str]]:
        route = urlsplit(path).path
        if route == "/sessions":
            project = {
                "id": PROJECT_ID,
                "name": PROJECT,
                "tenant_id": str(uuid.UUID(int=8)),
                "start_time": "2026-12-24T00:00:00Z",
                "reference_dataset_id": None,
            }
            return 200, [project], {}
        if route.startswith("/api/v2/runs/"):
            if self.misses > 0:
                self.misses -= 1
                return 404, {"error": "not found"}, {}
            return 200, {"id": route.rsplit("/", 1)[1]}, {}
        return super().respond(path)

    def gets(self, prefix: str) -> list[str]:
        return [
            r["path"]
            for r in self.requests
            if r["method"] == "GET" and r["path"].startswith(prefix)
        ]


@pytest.fixture
def ls() -> Iterator[ReadableLangSmith]:
    server = ReadableLangSmith()
    yield server
    server.close()


def settings_for(ls: FakeLangSmith) -> Settings:
    return Settings.model_validate(
        {
            "LANGSMITH_API_KEY": "ls-test-KEY",
            "LANGSMITH_TRACING": "true",
            "LANGSMITH_PROJECT": PROJECT,
            "LANGSMITH_ENDPOINT": ls.url,
        }
    )


def test_the_smoke_trace_is_sent_and_read_back_from_its_project(ls: ReadableLangSmith) -> None:
    run_id = send_smoke_trace(settings_for(ls))

    assert ls.run_posts()
    [project_lookup] = ls.gets("/sessions")
    assert parse_qs(urlsplit(project_lookup).query)["name"] == [PROJECT]
    [lookup] = ls.gets("/api/v2/runs/")
    assert urlsplit(lookup).path == f"/api/v2/runs/{run_id}"
    assert parse_qs(urlsplit(lookup).query)["project_id"] == [PROJECT_ID]
    assert ls.gets("/runs/") == []  # the old lookup stops working on 2027-02-15


def test_a_trace_that_is_not_readable_yet_is_asked_for_again(ls: ReadableLangSmith) -> None:
    ls.misses = 1
    run_id = send_smoke_trace(settings_for(ls))
    assert [urlsplit(p).path for p in ls.gets("/api/v2/runs/")] == [f"/api/v2/runs/{run_id}"] * 2


def test_a_trace_that_never_becomes_readable_is_a_timeout(ls: ReadableLangSmith) -> None:
    ls.misses = 1000
    with pytest.raises(TimeoutError, match="not visible in LangSmith yet"):
        send_smoke_trace(settings_for(ls), wait_seconds=0.5)
