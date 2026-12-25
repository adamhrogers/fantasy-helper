"""The card a report shows in place of a league's calls when its data failed a check (ADR 0057)."""

from collections.abc import Sequence

from fantasy_helper.domain.holds import Hold
from fantasy_helper.domain.reports import Card, CardKind

HELD_ID = "calls-held"


def held_card(held: Sequence[Hold]) -> Card:
    return Card(
        id=HELD_ID,
        kind=CardKind.RECAP,
        title="Today's calls are on hold",
        body=(
            f"The reason: {'; '.join(h.why for h in held)}. No moves, lock calls or chance to "
            "win were made for this league, so check it yourself today."
        ),
    )
