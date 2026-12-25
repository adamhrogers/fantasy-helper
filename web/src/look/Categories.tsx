import { useState } from 'react';
import type { CategoryBar, LeagueScreen } from '../api/types';
import { weekday } from '../lib/chart';
import { categoryGap, categoryValue, record } from '../lib/screen';

const STANDINGS = ['winning', 'losing', 'tied'] as const;
// The week is still going until its last day has been counted.
const SO_FAR = { winning: 'Winning', losing: 'Losing', tied: 'Tied' } as const;
const FINAL = { winning: 'Won', losing: 'Lost', tied: 'Tied' } as const;

/** One category: a bar from the middle toward whoever is ahead, longer and stronger the clearer
 *  the lead. Left and green is the user's, right and red the opponent's. */
function Bar({ bar, words, opponent }: { bar: CategoryBar; words: typeof SO_FAR | typeof FINAL; opponent: string }) {
  const [open, setOpen] = useState(false);
  const { name, standing, ratio } = bar;
  const size = Math.min(Math.abs(bar.lean), 1);
  const mine = categoryValue(bar.mine, ratio);
  const theirs = categoryValue(bar.theirs, ratio);
  return (
    <li>
      <button
        type="button"
        className={`lk-plain lk-cat lk-cat-${standing}`}
        aria-expanded={open}
        aria-label={`${name}, you ${mine}, ${opponent} ${theirs}. ${words[standing]}`}
        onClick={() => setOpen(!open)}
      >
        <span className="lk-cat-name">{name}</span>
        <span className="lk-cat-mine">{mine}</span>
        <span className="lk-cat-track">
          {standing !== 'tied' && <span style={{ width: `${size * 50}%`, opacity: 0.35 + size * 0.65 }} />}
        </span>
        <span className="lk-cat-theirs">{theirs}</span>
      </button>
      {open && <p className="lk-note">{categoryGap(bar)}</p>}
    </li>
  );
}

/** A categories league's screen: the count, then a bar for each category. */
export function Categories({ screen }: { screen: LeagueScreen }) {
  const board = screen.categories;
  if (!board) {
    return (
      <section className="lk-card" aria-label="Categories">
        <p className="lk-quiet">The categories can’t be counted yet this week.</p>
      </section>
    );
  }
  const words = board.final ? FINAL : SO_FAR;
  const counts = record(board);
  return (
    <section className="lk-card" aria-label="Categories">
      <div className="lk-record">
        <dl>
          {STANDINGS.map((standing) => (
            <div key={standing} className={`lk-record-${standing}`}>
              <dt>{words[standing]}</dt>
              <dd>{counts[standing]}</dd>
            </div>
          ))}
        </dl>
        <p className="lk-record-sides">
          <span className="lk-side-name lk-side-me">Left: you</span>
          <span className="lk-side-name lk-side-them">Right: {board.opponent}</span>
        </p>
      </div>
      <p className="lk-muted">{board.final ? `Week ${board.week}, final` : `Through ${weekday(board.through, 'long')}`}</p>
      <ul className="lk-cats">
        {board.bars.map((bar) => (
          <Bar key={bar.name} bar={bar} words={words} opponent={board.opponent} />
        ))}
      </ul>
    </section>
  );
}
