"""Players' photos on ESPN: the one address the phone app loads pictures from (ADR 0029).

The app asks for them itself. This is only for checking, before the app does, that a photo is
really there (`pipeline/app_check.py`).
"""

import httpx

from fantasy_helper.adapters._http import get_raw

# The same address the app builds (`web/src/lib/players.ts:photoUrl`; a test compares the two).
PHOTO_URL = (
    "https://a.espncdn.com/combiner/i?img=/i/headshots/nba/players/full/{id}.png&w=176&h=128"
)
PNG = b"\x89PNG\r\n\x1a\n"
# The smallest of 307 real photos at this size was 15,835 bytes (2026-12-28). An empty picture of
# the same size is a few hundred.
MIN_BYTES = 5_000


def has_photo(client: httpx.Client, espn_id: str, *, timeout: float = 5.0) -> bool:
    """Whether ESPN answers with a real picture of this player. Raises httpx.HTTPError when ESPN
    couldn't be asked, which says nothing about the photo."""
    response = get_raw(
        client, source="espn", dataset="photo", url=PHOTO_URL.format(id=espn_id), attempts=2,
        backoff_seconds=0.5, timeout=timeout,
    )  # fmt: skip
    if response.status_code not in (200, 404):  # refused or broken: only a 404 means "no photo"
        raise httpx.TransportError(f"photo server answered {response.status_code}")
    return response.ok and response.body.startswith(PNG) and len(response.body) >= MIN_BYTES
