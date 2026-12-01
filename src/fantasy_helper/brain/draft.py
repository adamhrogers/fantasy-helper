"""The writer's requests (M4 A2, A3): a prompt over one sheet's briefing, answered as a
`ReportDraft` that uses placeholders instead of numbers and names (ADR 0044).

`first_request` asks for a draft; `rewrite_request` asks for a fresh one from the same briefing
plus the guardrails' problems. A rewrite never sees the earlier draft or any earlier thinking.

The `made_up_*` sheets are hand-built with no real player, team or league. They are what
`fh brain draft`, `fh brain bad-drafts` and `fh fixtures record --draft` use: nothing on those
paths reads the database, so no real league data can reach the prompt.
"""

from collections.abc import Sequence
from datetime import UTC, date, datetime
from uuid import UUID

from fantasy_helper.brain.briefing import RECAP_CANDIDATE, Briefing, brief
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
    FactLockChoice,
    FactMatchup,
    FactMove,
    FactMoveSet,
    FactPlayer,
    FactRecap,
    FactRecapPlayer,
    FactScoredMove,
    FactSheet,
    FactUpcomingGame,
    MoveStatus,
    SheetKind,
)
from fantasy_helper.domain.recommendations import Action

SETUP = "guarded"
PROMPT_VERSION = "guarded-draft-1"
REWRITE_PROMPT_VERSION = "guarded-rewrite-1"

__all__ = ["RECAP_CANDIDATE"]  # re-exported for callers that named it here in A2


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
        # The greedy plan: m1 first, then m2 for what it adds after m1.
        engine_plan=(
            FactMove(
                add=dee,
                add_name="Dee Imaginary",
                drop=ben,
                drop_name="Ben Placeholder",
                gain=9.5,
                games_added=2,
            ),
            FactMove(
                add=eve,
                add_name="Eve Fictional",
                drop=cy,
                drop_name="Cy Sample",
                gain=3.5,
                games_added=1,
            ),
        ),
    )


def made_up_lock_sheet() -> DailyFactSheet:
    """A made-up lock-in league's day: two engine calls (one lock, one pass) and no moves."""
    fay, gus = _made_up_id(11), _made_up_id(12)

    def call(pid: UUID, name: str, action: Action, ev: float, wait: float) -> FactLockChoice:
        return FactLockChoice(
            dedupe_key=f"lock:{pid}:2026-01-06",
            player_id=pid,
            player=name,
            action=action,
            baseline_action=Action.PASS,
            score=ev,
            value_of_waiting=wait,
            margin=abs(ev - wait),
            near_tie=False,
            confidence=0.8,
            expected_value=ev,
            games_left=2,
            deadline=datetime(2026, 1, 7, 0, 30, tzinfo=UTC),
            upcoming=(
                FactUpcomingGame(day=date(2026, 1, 8), mean=wait, sd=8.0, play_probability=0.9),
            ),
        )

    return DailyFactSheet(
        id=_made_up_id(110),
        league_id=_made_up_id(111),
        for_date=date(2026, 1, 6),
        week=12,
        as_of=datetime(2026, 1, 6, 13, 0, tzinfo=UTC),
        settings_version=1,
        points_league=True,
        lock_in=True,
        lock_choices=(
            call(fay, "Fay Notreal", Action.LOCK, 41.0, 30.5),
            call(gus, "Gus Pretend", Action.PASS, 22.0, 29.0),
        ),
        move_status=MoveStatus.LOCK_IN,
        min_gain=2.0,
    )


def made_up_weekly_sheet() -> FactSheet:
    """A made-up weekly sheet: a matchup, a few players and four engine moves in order."""
    ids = [_made_up_id(n) for n in range(21, 31)]
    mine = ("Hal Madeup", "Ivy Unreal", "Jon Invented", "Kit Mock")
    free = ("Lu Fabricated", "Mo Dreamt", "Ned Fancy", "Oz Sketch")

    def player(pid: UUID, name: str, slot: str, games: int, per_game: float) -> FactPlayer:
        return FactPlayer(
            player_id=pid,
            name=name,
            nba_team="ZZA" if slot != "FA" else "ZZB",
            slot=slot,
            games=games,
            started=games if slot != "FA" else 0,
            per_game=per_game,
            value_over_replacement=round(per_game - 20.0, 1),
        )

    my_players = tuple(player(ids[n], name, "UTIL", 2, 24.0 - n) for n, name in enumerate(mine))
    free_agents = tuple(player(ids[4 + n], name, "FA", 4, 26.0 - n) for n, name in enumerate(free))
    moves = tuple(
        FactMove(
            add=free_agents[n].player_id,
            add_name=free[n],
            drop=my_players[3 - n].player_id,
            drop_name=mine[3 - n],
            gain=gain,
            games_added=2,
        )
        for n, gain in enumerate((14.5, 9.0, 6.5, 3.0))
    )
    return FactSheet(
        id=_made_up_id(120),
        league_id=_made_up_id(121),
        kind=SheetKind.WEEKLY,
        week=12,
        from_day=date(2026, 1, 5),
        as_of=datetime(2026, 1, 5, 13, 0, tzinfo=UTC),
        settings_version=1,
        points_league=True,
        games=4,
        startable=10,
        matchup=FactMatchup(
            opponent="Team Nonesuch",
            my_points=812.5,
            my_sd=60.0,
            their_points=790.0,
            their_sd=58.0,
            win_probability=0.61,
        ),
        adds=FactAdds(allowed=4, left=4),
        my_players=my_players,
        free_agents=free_agents,
        moves=moves,
    )


def candidate_ids(sheet: DailyFactSheet | FactSheet) -> frozenset[str]:
    """The ids a draft item may point at: each move the writer may keep, each lock call (`l1`,
    ...) and the recap."""
    return brief(sheet).candidates()


def _instructions(b: Briefing) -> str:
    ids = ", ".join(sorted(b.candidates())) or "(none)"
    report = "weekly overview" if b.kind is SheetKind.WEEKLY else "daily report"
    return (
        f"You write the words of a fantasy basketball {report}. The engine has made every "
        "decision and computed every number. You choose which of its moves to keep and explain "
        "them; you never change a number or a lock-or-pass call.\n"
        "How to write:\n"
        "- Never type a number: no digit, no percentage, no number word (one, two, twice, half, "
        "a couple, third...). Every number is a fact placeholder such as {p1.per_game}, and code "
        "fills it in.\n"
        "- Never type a player's or team's name, or a team code. Write its subject placeholder, "
        'such as {p1} or {t1}. {me} is the reader and is filled in as "you".\n'
        "- A fact follows its subject in the same sentence, with no other subject placeholder "
        'between: "{p1} averages {p1.per_game}". A fact marked "about {x}" follows {x}.\n'
        "- Use only the placeholders listed below, written exactly, with their braces. Braces "
        "mean nothing else.\n"
        "- `moves` lists the move ids you keep, in the order to make them. Follow the briefing's "
        "move_rule. You may keep fewer than the engine found, or none; never others. Each kept "
        "move needs one item. {mN.gain} is that move's gain at its place in your order, and "
        "{moves.total} is the kept moves' gains added up.\n"
        "- Lock-or-pass calls (the `locks`) were made by the engine; code shows each one as "
        "made. An item named by a lock's id may explain it through its placeholders, such as "
        "{l1.call}, and takes no challenge. When there are locks, no sentence anywhere may use "
        "the words lock, pass, wait, hold, skip, tap or bench, and nothing may argue against a "
        "call.\n"
        f"- Each item explains one card, named by its candidate_id. Valid ids: {ids}. "
        "`recap` is last night's recap.\n"
        "- `challenge` is the strongest reason against a move, or null if there is none worth "
        "saying. It is always null for a lock's item.\n"
        "- `confidence` is low, medium or high.\n"
        f"- Keep the summary under {MAX_SUMMARY_CHARS} characters, each text under "
        f"{MAX_TEXT_CHARS}, each challenge under {MAX_CHALLENGE_CHARS}, and at most "
        f"{MAX_ITEMS} items, one per id.\n\n"
        "The briefing (JSON):\n" + b.model_view_json()
    )


def draft_prompt(b: Briefing) -> str:
    return _instructions(b)


def rewrite_prompt(b: Briefing, problems: Sequence[str]) -> str:
    """A fresh start: the same instructions and briefing, plus what was wrong. Never the earlier
    draft."""
    listed = "\n".join(f"- {p}" for p in problems)
    return (
        _instructions(b)
        + "\n\nAn earlier draft for this briefing was rejected. Write a new draft from the "
        "briefing above, avoiding these problems:\n" + listed
    )


def first_request(b: Briefing, run_id: str, league: str) -> BrainRequest:
    return BrainRequest(
        prompt=draft_prompt(b),
        schema=ReportDraft,
        run_id=run_id,
        setup=SETUP,
        prompt_version=PROMPT_VERSION,
        league=league,
    )


def rewrite_request(b: Briefing, problems: Sequence[str], run_id: str, league: str) -> BrainRequest:
    return BrainRequest(
        prompt=rewrite_prompt(b, problems),
        schema=ReportDraft,
        run_id=run_id,
        setup=SETUP,
        prompt_version=REWRITE_PROMPT_VERSION,
        league=league,
    )


def made_up_request(run_id: str) -> BrainRequest:
    """The first request for the made-up daily sheet, tagged `synthetic`. Takes nothing but the
    run id."""
    return first_request(brief(made_up_sheet()), run_id, LEAGUE_TAG_SYNTHETIC)
