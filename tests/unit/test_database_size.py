"""The database-size warning (ADR 0021): a run's summary says so at 60% of the free plan's 500 MB
and again, louder, at 80%. Tested by choosing the size here, never in prod."""

import pytest

from fantasy_helper.pipeline import ingest
from fantasy_helper.pipeline.ingest import (
    DATABASE_QUOTA_BYTES,
    DATABASE_WARN_AT,
    MB,
    IngestReport,
    phone_summary,
)


def _problems(megabytes: float) -> list[str]:
    report = IngestReport(database_bytes=int(megabytes * MB))
    detail, problems = phone_summary(report, attempts=1)
    assert f"Database {megabytes:.0f} MB" in detail  # the size is always in the summary
    return [p for p in problems if p.startswith("database at")]


def test_the_warning_lines_are_300_and_400_megabytes_of_the_free_plan() -> None:
    assert DATABASE_QUOTA_BYTES == 500 * MB
    assert DATABASE_WARN_AT == (0.6, 0.8)


def test_a_summary_stays_quiet_below_the_first_line_and_warns_from_it() -> None:
    assert _problems(299) == []
    (first,) = _problems(300)
    assert "60%" in first
    assert "second warning line" not in first


def test_a_summary_warns_louder_past_the_second_line() -> None:
    (second,) = _problems(400)
    assert "80%" in second
    assert "second warning line" in second
    (almost,) = _problems(480)
    assert "96%" in almost


def test_lowering_the_quota_in_a_test_raises_the_warning_without_touching_prod(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _problems(100) == []
    monkeypatch.setattr(ingest, "DATABASE_QUOTA_BYTES", 150 * MB)  # 100 MB is now 67%
    (warning,) = _problems(100)
    assert "67%" in warning
