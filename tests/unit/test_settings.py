from pathlib import Path

import pytest

from fantasy_helper.config import Settings


def test_defaults_when_nothing_is_configured() -> None:
    settings = Settings()
    assert settings.env == "dev"
    assert settings.database_url is None
    assert settings.encryption_key is None
    assert settings.langsmith_tracing is False


def test_reads_a_local_env_file(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("DATABASE_URL=postgresql://u:p@localhost/db\nFH_ENV=prod\n")
    settings = Settings()
    assert settings.env == "prod"
    assert settings.database_url is not None
    assert settings.database_url.get_secret_value() == "postgresql://u:p@localhost/db"


def test_secrets_never_appear_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FH_ANTHROPIC_API_KEY", "sk-very-secret")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:hunter2@localhost/db")
    rendered = repr(Settings())
    assert "sk-very-secret" not in rendered
    assert "hunter2" not in rendered


def test_app_ignores_the_claude_code_api_key_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    """The app's key is FH_ANTHROPIC_API_KEY, so it can't come from the Claude Code shell."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-from-the-shell")
    assert Settings().anthropic_api_key is None


def test_the_next_job_in_the_morning_chain_is_unset_unless_the_deploy_sets_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert Settings().next_job is None  # the laptop: a hand run never starts a cloud job
    job = "projects/fantasy-helper-123456/locations/us-east4/jobs/weekly"
    monkeypatch.setenv("FH_NEXT_JOB", job)
    assert Settings().next_job == job


def test_brain_settings_have_safe_defaults() -> None:
    settings = Settings()
    assert settings.brain_model == "claude-sonnet-5-5"
    assert settings.brain_effort == "medium"
    assert str(settings.brain_run_limit_usd) == "1.00"


@pytest.mark.parametrize("limit", ["0", "-1", "nan", "inf", "abc"])
def test_a_brain_run_limit_must_be_a_real_amount_above_zero(
    monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    monkeypatch.setenv("FH_BRAIN_RUN_LIMIT_USD", limit)
    with pytest.raises(ValueError, match=r"FH_BRAIN_RUN_LIMIT_USD|brain_run_limit_usd"):
        Settings()


def test_brain_effort_is_low_or_medium(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FH_BRAIN_EFFORT", "high")
    with pytest.raises(ValueError, match=r"FH_BRAIN_EFFORT|brain_effort"):
        Settings()
