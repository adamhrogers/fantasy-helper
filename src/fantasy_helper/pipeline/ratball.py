"""Save RatBall's daily file as it came, once a morning (ADR 0062).

Nothing reads it yet: the accuracy comparison lives in the separate lab. So it isn't one of the
snapshot's datasets, where a failure would stop the morning's reports (ADR 0028).
"""

import httpx
from pydantic import SecretStr

from fantasy_helper.adapters import ratball
from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.observability.logs import get_logger
from fantasy_helper.pipeline.retry import classify_exception, classify_status
from fantasy_helper.storage.raw_store import RawStore

log = get_logger(__name__)


def save_daily_file(
    client: httpx.Client, store: RawStore, url: SecretStr
) -> tuple[str, str | None]:
    """(what was saved, what went wrong). Never raises. A file that looks wrong is still saved, as
    evidence of what changed."""
    try:
        response = ratball.daily_file(client, url)
        if not response.ok:
            return "Not saved.", classify_status(response.status_code).describe
        today = response.fetched_at.astimezone(NBA_TIMEZONE).date()
        checked = ratball.check(response.body, today)
        store.put(
            source=ratball.SOURCE,
            dataset=ratball.DATASET,
            fetched_at=response.fetched_at,
            body=response.body,
            meta={  # never the address
                "status_code": response.status_code,
                "attempts": response.attempts,
                "content_type": "text/csv",  # the store's file names say .json whatever is inside
                "items": checked.rows,
                "as_of": checked.as_of.isoformat() if checked.as_of else None,
                "validation": checked.problem or "ok",
            },
        )
    except Exception as exc:
        kind = classify_exception(exc)
        log.error("ratball_not_saved", kind=kind.value, error=type(exc).__name__)
        return "Not saved.", kind.describe
    log.info("ratball_saved", rows=checked.rows, problem=checked.problem)
    return f"{checked.rows} rows saved.", checked.problem
