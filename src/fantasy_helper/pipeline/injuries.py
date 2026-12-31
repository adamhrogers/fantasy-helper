"""Save ESPN's injury list as it came, with the date each player is expected back, twice a day.

Nothing reads it yet: the dates get tested against what happened first, and a day that isn't saved
can't be recovered (ADR 0014). So, like RatBall's file (ADR 0062), it isn't one of the snapshot's
datasets, where a failure would stop the morning's reports (ADR 0028).
"""

import json

import httpx

from fantasy_helper.adapters.espn import public as espn
from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.observability.logs import get_logger
from fantasy_helper.pipeline.retry import classify_exception, classify_status
from fantasy_helper.storage.raw_store import RawStore

log = get_logger(__name__)
DATASET = "injuries"


def save_injuries(client: httpx.Client, store: RawStore) -> tuple[str, str | None]:
    """(what was saved, what went wrong). Never raises. An answer that looks wrong is still saved,
    as evidence of what changed."""
    try:
        response = espn.injuries(client)
        if not response.ok:
            return "Not saved.", classify_status(response.status_code).describe
        try:
            data = json.loads(response.body)
            today = response.fetched_at.astimezone(NBA_TIMEZONE).date()
            count, problem = len(espn.listed_injuries(data)), espn.validate_injuries(data, today)
        except ValueError:
            count, problem = 0, "response is not JSON"
        store.put(
            source=espn.SOURCE,
            dataset=DATASET,
            fetched_at=response.fetched_at,
            body=response.body,
            meta={
                "url": response.url,
                "status_code": response.status_code,
                "attempts": response.attempts,
                "items": count,
                "validation": problem or "ok",
            },
        )
    except Exception as exc:
        kind = classify_exception(exc)
        log.error("injuries_not_saved", kind=kind.value, error=type(exc).__name__)
        return "Not saved.", kind.describe
    log.info("injuries_saved", players=count, problem=problem)
    return f"{count} players saved.", problem
