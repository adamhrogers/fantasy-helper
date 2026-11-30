"""The baseline draft's request (M4 A2): a writer prompt over one daily sheet, answered as a
`ReportDraft`.

`made_up_sheet` is a hand-built daily sheet with no real player, team or league. It is what
`fh brain draft` and `fh fixtures record --draft` send: nothing on that path reads the database,
so no real league data can reach the prompt.
"""

import json
from datetime import UTC, date, datetime
from uuid import UUID

from fantasy_helper.brain.gateway import LEAGUE_TAG_SYNTHETIC, BrainRequest
from fantasy_helper.domain.drafts import (
    MAX_CHALLENGE_CHARS,
    MAX_ITEMS,
    MAX_SUMMARY_CHARS,
    MAX_TEXT_CHARS,
    ReportDraft,
)
from fantasy_helper.domain.facts import (
    DailyFactSheet,
    FactAdds,
    FactMoveSet,
    FactRecap,
    FactRecapPlayer,
    FactScoredMove,
    MoveStatus,
)

SETUP = "baseline"
PROMPT_VERSION = "baseline-draft-1"
RECAP_CANDIDATE = "recap"


def _made_up_id(n: int) -> UUID:
    return UUID(f"00000000-0000-4000-8000-{n:012d}")


def made_up_sheet() -> DailyFactSheet:
    """Made up: the names below are not real players or teams, and the league doesn't exist."""
    ben, cy, dee, eve, ada = (_made_up_id(n) for n in range(1, 6))
    moves = (
        FactScoredMove(
            id="m1",
            add=dee,
            add_name="Dee Imaginary",
            drop=ben,
            drop_name="Ben Placeholder",
            gain=9.5,
            games_added=2,
        ),
        FactScoredMove(
            id="m2",
            add=eve,
            add_name="Eve Fictional",
            drop=cy,
            drop_name="Cy Sample",
            gain=5.0,
            games_added=1,
        ),
    )
    return DailyFactSheet(
        id=_made_up_id(100),
        league_id=_made_up_id(101),
        for_date=date(2026, 1, 6),
        week=12,
        as_of=datetime(2026, 1, 6, 13, 0, tzinfo=UTC),
        settings_version=1,
        points_league=True,
        lock_in=False,
        first_tip_utc=datetime(2026, 1, 7, 0, 0, tzinfo=UTC),
        recap=FactRecap(
            game_day=date(2026, 1, 5),
            week=12,
            games=6,
            lineup_known=True,
            unit="points",
            good_line=35.0,
            my_starters=(
                FactRecapPlayer(
                    player_id=ada,
                    name="Ada Example",
                    value=48.0,
                    played=True,
                    expected=31.5,
                    owner="yours",
                    slot="G",
                ),
            ),
        ),
        adds=FactAdds(allowed=4, left=2),
        move_status=MoveStatus.SCORED,
        min_gain=2.0,
        no_move_points=400.0,
        moves=moves,
        move_sets=(
            FactMoveSet(move_ids=("m1",), points=409.5),
            FactMoveSet(move_ids=("m1", "m2"), points=413.0),
            FactMoveSet(move_ids=("m2",), points=405.0),
        ),
    )


def candidate_ids(sheet: DailyFactSheet) -> frozenset[str]:
    """The ids a draft item may point at: each move, each lock call, and the recap."""
    ids = {m.id for m in sheet.moves} | {c.dedupe_key for c in sheet.lock_choices}
    if sheet.recap is not None:
        ids.add(RECAP_CANDIDATE)
    return frozenset(ids)


def draft_prompt(sheet: DailyFactSheet) -> str:
    ids = ", ".join(sorted(candidate_ids(sheet))) or "(none)"
    return (
        "You write the words of a fantasy basketball daily report. The engine has already made "
        "every decision and computed every number; you explain them, you don't change them.\n"
        "Rules:\n"
        "- Use only numbers that appear in the sheet. Never compute or invent one.\n"
        "- Each item explains one card, named by its candidate_id. Valid ids: "
        f"{ids}. A move's id is its `id`; `recap` is last night's recap.\n"
        "- Don't suggest a move the sheet doesn't list.\n"
        "- `challenge` is the strongest reason against, or null if there is none worth saying.\n"
        "- `confidence` is low, medium or high.\n"
        f"- Keep the summary under {MAX_SUMMARY_CHARS} characters, each text under "
        f"{MAX_TEXT_CHARS}, each challenge under {MAX_CHALLENGE_CHARS}, and at most "
        f"{MAX_ITEMS} items, one per id.\n\n"
        "The sheet (JSON):\n" + json.dumps(sheet.writer_view(), indent=1, sort_keys=True)
    )


def draft_request(sheet: DailyFactSheet, run_id: str, league: str) -> BrainRequest:
    return BrainRequest(
        prompt=draft_prompt(sheet),
        schema=ReportDraft,
        run_id=run_id,
        setup=SETUP,
        prompt_version=PROMPT_VERSION,
        league=league,
    )


def made_up_request(run_id: str) -> BrainRequest:
    """The request for the made-up sheet, tagged `synthetic`. Takes nothing but the run id."""
    return draft_request(made_up_sheet(), run_id, LEAGUE_TAG_SYNTHETIC)
