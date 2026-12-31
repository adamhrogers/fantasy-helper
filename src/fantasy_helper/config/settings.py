"""Typed system settings, read from the environment or a local, git-ignored `.env` file.

Only the system's own secrets and switches live here. League IDs, platform credentials and
anything per user live in the database, with credentials encrypted (docs/architecture.md §12.1).

Values in `.env` are read by this process only and are never exported to your shell, so the
Claude API key cannot leak into the shell you run Claude Code in.
"""

from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

BrainEffort = Literal["low", "medium"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,  # `KEY=` (as in .env.example) means unset, not ""
        # Env vars are matched by alias only. Matching by field name too would let the
        # shell's ANTHROPIC_API_KEY fill `anthropic_api_key` (tests/unit/test_settings.py).
    )

    env: Literal["dev", "test", "prod"] = Field(default="dev", alias="FH_ENV")
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = Field(
        default="INFO", alias="FH_LOG_LEVEL"
    )
    log_json: bool = Field(default=False, alias="FH_LOG_JSON")

    database_url: SecretStr | None = Field(default=None, alias="DATABASE_URL")
    encryption_key: SecretStr | None = Field(default=None, alias="FH_ENCRYPTION_KEY")
    # The login that can only look (ADR 0032). Only `fh sql` reads it, and it refuses any login that
    # can write. scripts/fh-sql.sh fetches it from Secret Manager for the one process.
    readonly_database_url: SecretStr | None = Field(default=None, alias="FH_READONLY_DATABASE_URL")

    langsmith_api_key: SecretStr | None = Field(default=None, alias="LANGSMITH_API_KEY")
    langsmith_tracing: bool = Field(default=False, alias="LANGSMITH_TRACING")
    langsmith_project: str = Field(default="fantasy-helper", alias="LANGSMITH_PROJECT")
    langsmith_endpoint: str | None = Field(default=None, alias="LANGSMITH_ENDPOINT")

    ntfy_topic: SecretStr | None = Field(default=None, alias="FH_NTFY_TOPIC")
    ntfy_server: str = Field(default="https://ntfy.sh", alias="FH_NTFY_SERVER")
    # Quiet run events (started, steps, succeeded). Failures and warnings are always sent.
    notify_progress: bool = Field(default=True, alias="FH_NOTIFY_PROGRESS")

    # The missed-run watchdog (Healthchecks.io, ADR 0025). Only the scheduled cloud jobs have
    # it, so runs started by hand or by the laptop never ping.
    healthchecks_ping_key: SecretStr | None = Field(default=None, alias="FH_HEALTHCHECKS_PING_KEY")
    healthchecks_server: str = Field(default="https://hc-ping.com", alias="FH_HEALTHCHECKS_SERVER")

    # The next job in the morning chain, as `projects/<id>/locations/<region>/jobs/<name>` (ADR
    # 0028). Set by the deploy on the jobs that hand over: the morning snapshot starts the daily
    # run, which starts the weekly one. Unset on the laptop, so hand runs never start a job.
    next_job: str | None = Field(default=None, alias="FH_NEXT_JOB")

    # The phone app's API (ADR 0029). The Supabase project it checks sign-ins against, the
    # addresses the app is served from (comma-separated: the API's CORS allow-list, and the first
    # is the VAPID subject the report jobs sign pushes with, ADR 0030), and the public half of the
    # Web Push key the app subscribes with.
    supabase_url: str | None = Field(default=None, alias="FH_SUPABASE_URL")
    app_origins: str = Field(default="", alias="FH_APP_ORIGINS")
    vapid_public_key: str | None = Field(default=None, alias="FH_VAPID_PUBLIC_KEY")
    # The private half, which signs every push (ADR 0030). Only the report jobs hold it: the API,
    # which faces the internet, has the public half only.
    vapid_private_key: SecretStr | None = Field(default=None, alias="FH_VAPID_PRIVATE_KEY")

    # Local working folder (git-ignored): the raw store when FH_RAW_STORE=local, and HTML reports.
    data_dir: Path = Field(default=Path("data"), alias="FH_DATA_DIR")

    # Where raw snapshots live (ADR 0023): `local` is data_dir/raw, `r2` is the Cloudflare R2
    # bucket that the scheduled jobs and the laptop share. `fh raw upload` needs the R2 values
    # even while this is `local`.
    raw_store: Literal["local", "r2"] = Field(default="local", alias="FH_RAW_STORE")
    r2_endpoint: SecretStr | None = Field(default=None, alias="FH_R2_ENDPOINT")
    r2_access_key_id: SecretStr | None = Field(default=None, alias="FH_R2_ACCESS_KEY_ID")
    r2_secret_access_key: SecretStr | None = Field(default=None, alias="FH_R2_SECRET_ACCESS_KEY")
    r2_bucket: str = Field(default="fantasy-helper-raw", alias="FH_R2_BUCKET")

    # Where RatBall's daily file is (ADR 0062). Only the morning snapshot has it. A secret because
    # this repository is public and the address opens without a login.
    ratball_file_url: SecretStr | None = Field(default=None, alias="FH_RATBALL_FILE_URL")

    # The backup bucket (ADR 0031): its own bucket and its own token, so the jobs that read the
    # public internet can't reach it. The endpoint is the same account's (FH_R2_ENDPOINT).
    backup_bucket: str = Field(default="fantasy-helper-backups", alias="FH_BACKUP_BUCKET")
    backup_r2_access_key_id: SecretStr | None = Field(
        default=None, alias="FH_BACKUP_R2_ACCESS_KEY_ID"
    )
    backup_r2_secret_access_key: SecretStr | None = Field(
        default=None, alias="FH_BACKUP_R2_SECRET_ACCESS_KEY"
    )

    # Used from M4. Deliberately not ANTHROPIC_API_KEY (spec: Cost and tokens).
    anthropic_api_key: SecretStr | None = Field(default=None, alias="FH_ANTHROPIC_API_KEY")

    # The model gateway (ADR 0038 to 0040). The limit is the most one run may spend, in dollars.
    brain_model: str = Field(default="claude-sonnet-5-6", alias="FH_BRAIN_MODEL")
    brain_effort: BrainEffort = Field(default="medium", alias="FH_BRAIN_EFFORT")
    brain_run_limit_usd: Decimal = Field(
        default=Decimal("1.00"), alias="FH_BRAIN_RUN_LIMIT_USD", gt=0, allow_inf_nan=False
    )
    # The chat in the app (ADR 0073): the owner's alone, and off until this says so. It also needs
    # the Claude and LangSmith keys.
    chat_on: bool = Field(default=False, alias="FH_CHAT")
    # The most the chat may spend in one Eastern day and in one calendar month (ADR 0071), apart
    # from the morning run's limit.
    chat_day_limit_usd: Decimal = Field(
        default=Decimal("0.75"), alias="FH_CHAT_DAY_LIMIT_USD", gt=0, allow_inf_nan=False
    )
    chat_month_limit_usd: Decimal = Field(
        default=Decimal("15.00"), alias="FH_CHAT_MONTH_LIMIT_USD", gt=0, allow_inf_nan=False
    )


# The roles a brain setup may name (ADR 0045). Setups never name a model: this maps each role to
# the settings it runs on.
BRAIN_ROLES = ("writer", "picker", "carter", "check")


@dataclass(frozen=True)
class RoleModel:
    model: str
    effort: BrainEffort


def role_model(settings: Settings, role: str) -> RoleModel:
    """The model and effort a brain role runs on. Every role reads FH_BRAIN_MODEL and
    FH_BRAIN_EFFORT today; a role that needs its own model gets its own setting and its own line
    here, so each value still lives in one place."""
    if role not in BRAIN_ROLES:
        raise KeyError(f"no such brain role: {role}")
    return RoleModel(model=settings.brain_model, effort=settings.brain_effort)


def origins(settings: Settings) -> list[str]:
    """The addresses the phone app may call the API from."""
    return [o.strip().rstrip("/") for o in settings.app_origins.split(",") if o.strip()]


def app_address(settings: Settings) -> str | None:
    """The app's own address, which is the VAPID subject a push is signed with (ADR 0030): the
    first of the app's addresses, if it is a real https one. The placeholder the API's secret holds
    before the app exists (`*.invalid`) is not one, and Apple refuses a subject that isn't a URL."""
    first = origins(settings)[:1]
    if not first:
        return None
    parts = urlsplit(first[0])
    host = parts.hostname or ""
    if parts.scheme != "https" or not host or host.endswith(".invalid"):
        return None
    return first[0]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
