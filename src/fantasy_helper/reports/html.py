"""Render ReportDocuments as one local HTML page: what `fh report open` shows, drawn like the
phone app's cards (title, body, bullets, reason), with the day's first game at the top. A card's
chart is shown as the table of its numbers (the phone app draws the lines)."""

import html
from collections.abc import Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.reports import CardKind, GameDay, ReportDocument
from fantasy_helper.domain.totals import RunningTotals

_STYLE = """
:root { --bg: #f6f6f4; --card: #fff; --ink: #1d1d1b; --muted: #6b6b66; --lock: #1f7a4d;
        --pass: #9a5b00; --line: #e4e4df; }
@media (prefers-color-scheme: dark) {
  :root { --bg: #161615; --card: #22221f; --ink: #ecece8; --muted: #a3a39c; --lock: #5fcf95;
          --pass: #f0b45a; --line: #33332f; }
}
body { margin: 0; background: var(--bg); color: var(--ink);
       font: 16px/1.45 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
main { max-width: 640px; margin: 0 auto; padding: 24px 16px 48px; }
h1 { font-size: 22px; margin: 0 0 4px; } .sub { color: var(--muted); margin: 0 0 20px; }
h2 { font-size: 15px; color: var(--muted); text-transform: uppercase; letter-spacing: .04em;
     margin: 28px 0 10px; }
.card { background: var(--card); border: 1px solid var(--line); border-radius: 12px;
        padding: 14px 16px; margin: 0 0 12px; }
.card h3 { margin: 0 0 6px; font-size: 17px; }
.card.lock h3 { color: var(--lock); } .card.pass h3 { color: var(--pass); }
.card p { margin: 0 0 6px; } .why { color: var(--muted); font-size: 14px; margin: 0; }
.card ul { margin: 0 0 6px; padding-left: 20px; } .card li { margin: 0 0 2px; }
.games { margin: 0 0 20px; font-weight: 600; }
.card table { border-collapse: collapse; font-size: 14px; margin: 0 0 6px; }
.card th, .card td { padding: 2px 10px 2px 0; text-align: left; border-top: 1px solid var(--line); }
"""


def first_game(games: GameDay, time_zone: str) -> str:
    """ "First game on Sun Nov 15: 7:00 PM EST" in the user's zone, or that there are none. The
    page can be opened for any saved date, so it names the day rather than saying "today"."""
    day = f"{games.day:%a %b} {games.day.day}"
    if games.first_tip_utc is None:
        return f"No NBA games on {day}."
    try:
        zone = ZoneInfo(time_zone)
    except (ZoneInfoNotFoundError, ValueError):
        zone = NBA_TIMEZONE
    local = games.first_tip_utc.astimezone(zone)
    return f"First game on {day}: {local.strftime('%I:%M %p').lstrip('0')} {local:%Z}"


def chart_table(chart: RunningTotals) -> str:
    """The chart's numbers as a table: running points at the end of each day, banked or (marked)
    projected. The origin row is the day before the week, at zero."""
    me, them = chart.teams
    rows = []
    for mine, theirs in zip(me.points, them.points, strict=True):

        def cell(actual: float | None, projected: float | None) -> str:
            if actual is not None:
                return f"{actual:.1f}"
            return f"{projected:.1f} (projected)" if projected is not None else "-"

        rows.append(
            f"<tr><td>{mine.day:%a %b} {mine.day.day}</td>"
            f"<td>{cell(mine.actual, mine.projected)}</td>"
            f"<td>{cell(theirs.actual, theirs.projected)}</td></tr>"
        )
    head = f"<tr><th>Day</th><th>{html.escape(me.name)}</th><th>{html.escape(them.name)}</th></tr>"
    return f"<table>{head}{''.join(rows)}</table>"


def _written_by(reports: Sequence[ReportDocument]) -> str:
    """Whose words the page holds. A league Claude couldn't write for keeps the engine's report."""
    by_claude = sum(not report.engine_only for report in reports)
    if not by_claude:
        return "written by code (engine-only)"
    if by_claude == len(reports):
        return "with Claude's words, every number by code"
    return f"with Claude's words in {by_claude} of {len(reports)} leagues, every number by code"


def render(
    reports: Sequence[ReportDocument],
    *,
    title: str,
    league_names: dict[str, str],
    games: GameDay | None = None,
    time_zone: str = NBA_TIMEZONE.key,
) -> str:
    sections = []
    for report in reports:
        cards = []
        for card in report.cards:
            tone = ""
            if card.kind is CardKind.LOCK_OR_PASS:
                tone = " lock" if card.title.startswith("Lock") else " pass"
            body = f"<p>{html.escape(card.body)}</p>" if card.body else ""
            items = (
                "<ul>" + "".join(f"<li>{html.escape(item)}</li>" for item in card.items) + "</ul>"
                if card.items
                else ""
            )
            chart = chart_table(card.chart) if card.chart else ""
            why = f'<p class="why">{html.escape(card.reason)}</p>' if card.reason else ""
            heading = f"<h3>{html.escape(card.title)}</h3>"
            cards.append(f'<div class="card{tone}">{heading}{body}{items}{chart}{why}</div>')
        name = league_names.get(str(report.league_id), "League")
        sections.append(f"<h2>{html.escape(name)}</h2>" + "".join(cards))
    first = reports[0] if reports else None
    subtitle = f"{first.for_date:%A, %B %d} · {_written_by(reports)}" if first else "No reports"
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{html.escape(title)}</title><style>{_STYLE}</style></head><body><main>"
        f'<h1>{html.escape(title)}</h1><p class="sub">{html.escape(subtitle)}</p>'
        + (f'<p class="games">{html.escape(first_game(games, time_zone))}</p>' if games else "")
        + "".join(sections)
        + "</main></body></html>"
    )
