"""`fh fixtures record`: save redacted real responses as test fixtures (ADR 0012).

`--draft` instead records one Claude reply to the made-up daily sheet (M4 A2): the reply body
only, redacted to an allowlist and verified before anything is written. It reads no database.
`--news` instead records one player's public news feed (M4), without its words. No database either.
`--injuries` does the same for three teams of ESPN's injury list, without names.
"""

import uuid
from pathlib import Path
from typing import Annotated

import typer

from fantasy_helper.adapters._http import make_client
from fantasy_helper.adapters.espn.league import EspnAccessError
from fantasy_helper.adapters.redaction import RedactionLeakError
from fantasy_helper.cli._common import fail, require_db_and_key, transaction
from fantasy_helper.config import get_settings
from fantasy_helper.domain.ports import SystemClock
from fantasy_helper.pipeline.fixtures import (
    FIXTURES_ROOT,
    INJURIES_FIXTURE,
    NEWS_FIXTURE,
    Fixture,
    record_fixtures,
    record_injuries,
    record_news,
    write_fixtures,
)
from fantasy_helper.pipeline.onboarding import MissingCredentialsError
from fantasy_helper.storage.repositories import users

DRAFT_FIXTURE = "brain/baseline_draft.json"

app = typer.Typer(
    help="Record redacted test fixtures from your real leagues.", no_args_is_help=True
)


@app.command("record")
def record(
    root: Annotated[Path, typer.Option(help="Where fixtures are written")] = FIXTURES_ROOT,
    only: Annotated[
        list[str] | None,
        typer.Option(
            "--only",
            help="Write only these fixtures (e.g. espn_public/game_logs.json); keep the rest.",
        ),
    ] = None,
    draft: Annotated[
        bool,
        typer.Option(
            "--draft",
            help=f"Instead, record one paid Claude reply to the made-up sheet ({DRAFT_FIXTURE}).",
        ),
    ] = False,
    news: Annotated[
        bool,
        typer.Option(
            "--news",
            help=f"Instead, record one player's public news, without its words ({NEWS_FIXTURE}).",
        ),
    ] = False,
    injuries: Annotated[
        bool,
        typer.Option(
            "--injuries",
            help=f"Instead, record part of the injury list, without names ({INJURIES_FIXTURE}).",
        ),
    ] = False,
) -> None:
    """Fetch every league dataset once, redact it, verify it's clean, then write it."""
    alone = sum((draft, news, injuries))
    if alone > 1 or (alone and only):
        raise fail("--draft, --news and --injuries each record one file; use one, without --only")
    if news or injuries:
        with make_client() as client:
            fixture = record_news(client) if news else record_injuries(client)
        for path in write_fixtures(
            [fixture], root, SystemClock().now(), only=frozenset({fixture.path})
        ):
            typer.echo(f"✓ {path}  {path.stat().st_size / 1024:.1f} KB (words removed)")
        return
    if draft:
        _record_draft(root)
        return
    url, key = require_db_and_key(get_settings())
    try:
        with transaction(url) as session, make_client() as client:
            owner = users.get_owner(session)
            if owner is None:
                raise fail("no user yet: run `fh league add` first")
            fixtures = record_fixtures(session, client, user=owner, key=key)
    except RedactionLeakError as exc:
        raise fail(f"nothing written: redaction incomplete ({exc})") from exc
    except (EspnAccessError, MissingCredentialsError) as exc:
        raise fail(str(exc)) from exc
    chosen = frozenset(only) if only else None
    unknown = (chosen or frozenset()) - {f.path for f in fixtures}
    if unknown:
        raise fail(f"no such fixture: {', '.join(sorted(unknown))}")
    written = write_fixtures(fixtures, root, SystemClock().now(), only=chosen)
    for path in written:
        typer.echo(f"✓ {path}  {path.stat().st_size / 1024:.0f} KB")
    typer.echo(f"{len(written)} fixtures written to {root} (redacted and verified)")


def _record_draft(root: Path) -> None:
    # Imported here: the league path above doesn't need the model libraries.
    from fantasy_helper.brain.briefing import brief
    from fantasy_helper.brain.draft import made_up_request, made_up_sheet
    from fantasy_helper.brain.guardrails import check, counts
    from fantasy_helper.brain.recording import UnsafeRecordingError, redact_reply, verify_clean
    from fantasy_helper.cli.brain import confirm_paid_call, make_gateway
    from fantasy_helper.config.settings import role_model

    settings = get_settings()
    request = made_up_request(run_id=str(uuid.uuid4()))
    effort = role_model(settings, request.rendered.role).effort
    confirm_paid_call(settings, request, effort, "recording")
    replies: list[bytes] = []
    # One gateway call (and its retry), not the writer: a recording needs one reply, not a rewrite.
    result = make_gateway(settings, effort, on_reply=replies.append).run(request)
    typer.echo(f"outcome: {result.outcome}")
    if not result.ok or not replies:
        raise fail("nothing written: the call did not succeed")
    try:
        body = redact_reply(replies[-1])
        verify_clean(body)
    except UnsafeRecordingError as exc:
        raise fail(f"nothing written: {exc}") from None
    fixture = Fixture(
        path=DRAFT_FIXTURE,
        data=body,
        note="Claude's reply to the made-up daily sheet (body only; ids and thinking removed)",
    )
    written = write_fixtures([fixture], root, SystemClock().now(), only=frozenset({fixture.path}))
    for path in written:
        typer.echo(f"✓ {path}  {path.stat().st_size / 1024:.1f} KB (redacted and verified)")
    verdict = check(result.answer, brief(made_up_sheet()))
    for kind, n in sorted(counts(verdict.problems).items()):
        typer.echo(f"  guardrail rejections (recorded anyway): {kind} {n}")
