import type { Card } from '../api/types';

export interface HeadToHeadSide {
  name: string;
  slot: string;
  average: string;
  status: string;
}

export interface HeadToHeadRow {
  rank: number;
  mine: HeadToHeadSide | null;
  theirs: HeadToHeadSide | null;
}

function text(value: unknown): string | null {
  return typeof value === 'string' && value !== '' ? value : null;
}

/** One side of a row. `null` is a missing counterpart (the team has fewer starters); `undefined` is
 *  something unreadable, which makes the whole card fall back to its bullets. */
function sideOf(raw: unknown): HeadToHeadSide | null | undefined {
  if (raw === null) return null;
  if (typeof raw !== 'object') return undefined;
  const side = raw as Record<string, unknown>;
  const name = text(side.name);
  const status = text(side.status);
  if (!name || !status) return undefined;
  return { name, slot: text(side.slot) ?? '', average: text(side.average) ?? '', status };
}

/** The pairs on a head-to-head card, read from `card.data.rows` (untyped on the wire). All or
 *  nothing: one row that can't be read returns null, so the card shows its bullets (the same rows
 *  as text) rather than half a table. */
export function headToHeadRowsOf(card: Card): HeadToHeadRow[] | null {
  if (card.kind !== 'head_to_head') return null;
  const data: Record<string, unknown> = card.data ?? {};
  const raw: unknown = data.rows;
  if (!Array.isArray(raw) || raw.length === 0) return null;
  const rows: HeadToHeadRow[] = [];
  for (const entry of raw as unknown[]) {
    if (typeof entry !== 'object' || entry === null) return null;
    const row = entry as Record<string, unknown>;
    const mine = sideOf(row.mine);
    const theirs = sideOf(row.theirs);
    if (typeof row.rank !== 'number' || !Number.isFinite(row.rank)) return null;
    if (mine === undefined || theirs === undefined || (mine === null && theirs === null)) return null;
    rows.push({ rank: row.rank, mine, theirs });
  }
  return rows;
}

/** The opponent's team name for the column heading; "Opponent" when the card doesn't carry it. */
export function opponentNameOf(card: Card): string {
  const data: Record<string, unknown> = card.data ?? {};
  return text(data.opponent) ?? 'Opponent';
}

function Side({ side }: { side: HeadToHeadSide | null }) {
  if (side === null) return <p className="h2h-none">No counterpart</p>;
  const detail = [side.slot, side.average].filter(Boolean).join(' · ');
  return (
    <>
      <p className="h2h-name">{side.name}</p>
      {detail && <p className="h2h-detail">{detail}</p>}
      <p className="h2h-status">{side.status}</p>
    </>
  );
}

/** Both teams' starters side by side, paired by rank: yours on the left, the opponent's on the
 *  right. A real table, so a screen reader announces which team a cell belongs to from its column
 *  heading. The rows are the card's own text, ready-made: nothing is computed here. */
export function HeadToHead({ rows, opponent }: { rows: HeadToHeadRow[]; opponent: string }) {
  return (
    <table className="h2h">
      <caption className="sr-only">Starters paired by rank, yours against {opponent}’s</caption>
      <thead>
        <tr>
          <th scope="col" className="h2h-rank">
            <span className="sr-only">Rank</span>
          </th>
          <th scope="col">You</th>
          <th scope="col">{opponent}</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row, index) => (
          <tr key={index}>
            <th scope="row" className="h2h-rank">
              {row.rank}
            </th>
            <td>
              <Side side={row.mine} />
            </td>
            <td>
              <Side side={row.theirs} />
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
