"""Reading the NBA's injury report (ADR 0073). The players here are made up: the real reports stay
out of this public repo. The layout is the real one, and the reader gave the same players as
`pdftotext` on 220 reports from 2026-12-29 to 2026-12-31."""

import io
from datetime import UTC, date, datetime

import httpx
import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from fantasy_helper.adapters import _http
from fantasy_helper.adapters.nba import injury_report as nba
from fantasy_helper.domain.projections import InjuryStatus

HEADINGS = (
    (23, "Game Date"), (120, "Game Time"), (200, "Matchup"), (264, "Team"), (425, "Player Name"),
    (586, "Current Status"), (666, "Reason"),
)  # fmt: skip
Row = tuple[tuple[float, str], ...]


def pdf(*pages: tuple[Row, ...]) -> bytes:
    """Each word is placed on its own, from the top left, as the NBA's are."""
    writer = PdfWriter()
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })  # fmt: skip
    for rows in pages:
        page = writer.add_blank_page(width=842, height=595)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
        drawn = ["1 0 0 -1 0 595 cm"]
        for i, row in enumerate(rows):
            for x, text in row:
                for n, word in enumerate(text.split()):
                    escaped = word.replace("(", r"\(").replace(")", r"\)")
                    drawn.append(
                        f"BT /F1 8 Tf 1 0 0 1 {x + 34 * n} {62 + 20 * i} Tm ({escaped}) Tj ET"
                    )
        stream = DecodedStreamObject()
        stream.set_data(" ".join(drawn).encode())
        page[NameObject("/Contents")] = writer._add_object(stream)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def player(name: str, status: str, *, before: Row = (), reason: str = "Injury/Illness") -> Row:
    return (*before, (426, name), (586, status), (667, reason))


TITLE: Row = ((289, "Injury Report: 12/31/26 03:00 PM"),)
REPORT = pdf(
    (
        TITLE,
        HEADINGS,
        player("Alpha, Al", "Out", before=((24, "12/31/2026"), (121, "07:00 (ET)"),
                                          (201, "SAS@CHA"), (265, "San Antonio Spurs"))),
        player("Beta III, Bo", "Questionable"),
        ((667, "Left Knee Surgery"),),  # the reason runs on
        player("Gamma, Gus", "Available", before=((265, "Charlotte Hornets"),)),
        ((121, "08:00 (ET)"), (201, "LAC@CLE"), (265, "LA Clippers"), (667, "NOT YET SUBMITTED")),
        ((398, "Page 1 of 2"),),
    ),
    (
        TITLE,
        HEADINGS,
        player("Delta, Dee", "Doubtful", before=((265, "Cleveland Cavaliers"),)),
        player("Echo, Ed", "Probable", before=((24, "01/01/2027"), (265, "Utah Jazz"))),
    ),
)  # fmt: skip


def test_each_player_gets_his_team_day_and_status() -> None:
    today, tomorrow = date(2026, 12, 31), date(2027, 1, 1)
    maybe = InjuryStatus.DAY_TO_DAY
    assert [(r.name, r.nba_team, r.game_date, r.status) for r in nba.read(REPORT)] == [
        ("Al Alpha", "SAS", today, InjuryStatus.OUT),
        ("Bo Beta III", "SAS", today, maybe),
        ("Gus Gamma", "CHA", today, InjuryStatus.ACTIVE),
        ("Dee Delta", "CLE", today, maybe),
        ("Ed Echo", "UTA", tomorrow, maybe),
    ]


@pytest.mark.parametrize(
    "body",
    [
        b"<html>not a report</html>",
        pdf((TITLE,)),
        pdf((TITLE, tuple(h for h in HEADINGS if h[1] != "Team"))),
        pdf((TITLE, HEADINGS, *[player(f"P{n}, Q", "Resting") for n in range(3)])),
        # A team under a name we don't know: its players mustn't go to the team above.
        pdf(
            (
                TITLE,
                HEADINGS,
                player("A, Q", "Out", before=((24, "12/31/2026"), (265, "Utah Jazz"))),
                player("B, Q", "Out", before=((265, "Seattle SuperSonics"),)),
                *[player(f"P{n}, Q", "Out") for n in range(2)],
            )
        ),
    ],
)
def test_a_report_with_another_layout_is_refused_whole(body: bytes) -> None:
    with pytest.raises(nba.ReportUnreadableError):
        nba.read(body)


def test_every_team_has_a_code() -> None:
    assert len(set(nba.TEAMS.values())) == 30


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_http, "_sleep", lambda _s: None)


def ask(status: dict[str, int], now: datetime) -> tuple[list[str], bool]:
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("_", 3)
        asked.append("_".join(name[1:]).removesuffix(".pdf"))
        return httpx.Response(status.get(asked[-1], status["else"]), content=REPORT)

    client = _http.make_client(transport=httpx.MockTransport(answer))
    return asked, nba.fetch(client, now) is not None


def test_a_late_report_falls_back_to_the_one_before() -> None:
    now = datetime(2026, 12, 31, 18, 1, tzinfo=UTC)  # 1:01 PM Eastern
    assert ask({"else": 200}, now) == (["2026-12-31_01_00PM"], True)
    late = ask({"2026-12-31_01_00PM": 403, "else": 200}, now)
    assert late == (["2026-12-31_01_00PM", "2026-12-31_12_45PM"], True)
    none = ask({"else": 404}, now)
    assert none == (["2026-12-31_01_00PM", "2026-12-31_12_45PM", "2026-12-31_12_30PM"], False)


def test_midnight_is_twelve_and_belongs_to_the_eastern_day() -> None:
    assert ask({"else": 200}, datetime(2027, 1, 1, 5, 4, tzinfo=UTC))[0] == ["2027-01-01_12_00AM"]
