import { useState } from 'react';
import type { LeagueScreen, SeasonMove, SeasonView } from '../api/types';
import type { EspnIds } from '../lib/players';
import { percent, sentence, shortName, signed, tenths } from '../lib/screen';
import { Face } from './Face';
import { Icon } from './icons';
import { Listed, listedWords, useListed } from './Listed';

const MOST_NAMED = 3; // categories named on the row; the rest are a tap away

/** The numbers logged with the move. A categories league has no points, so it names categories. */
function Reasons({ move }: { move: SeasonMove }) {
  const points = typeof move.add_value === 'number' && typeof move.drop_value === 'number';
  const player = (name: string, value?: number | null, average?: number | null) =>
    `${name} is worth ${tenths(value ?? 0)} a game from here on${typeof average === 'number' ? `, averaging ${tenths(average)}` : ''}.`;
  return (
    <div className="lk-note">
      <p>{sentence(`Add ${move.add.name}, drop ${move.drop.name}`)}</p>
      {points ? (
        <>
          <p>{player(move.add.name, move.add_value, move.add_average)}</p>
          {move.add_last.length > 0 && <p>His last games, newest last: {move.add_last.map(tenths).join(', ')}.</p>}
          <p>{player(move.drop.name, move.drop_value, move.drop_average)}</p>
        </>
      ) : (
        <>
          <p className="lk-reason lk-reason-for">
            <Icon name="check" weight={3} /> <span>{move.helps.length > 0 ? `Helps ${move.helps.join(', ')}` : 'A little better all round'}</span>
          </p>
          {move.costs.length > 0 && (
            <p className="lk-reason lk-reason-against">
              <Icon name="warning" weight={2.2} /> <span>Costs {move.costs.join(', ')}</span>
            </p>
          )}
        </>
      )}
      <p className="lk-muted">
        {points
          ? `Expect about ${signed(move.gain)} a game: half the gap, because that is how much has lasted in past seasons. The better player about ${percent(move.ahead)} of the time.`
          : 'This way of picking hasn’t been tested on past seasons for categories.'}
      </p>
    </div>
  );
}

function Move({ move, espnIds }: { move: SeasonMove; espnIds: EspnIds }) {
  const [open, setOpen] = useState(false);
  const listed = useListed();
  const said = (player: SeasonMove['add']) => player.name + listedWords(listed(player.player_id));
  const points = typeof move.add_value === 'number';
  const named = move.helps.slice(0, MOST_NAMED).join(', ');
  const worth = points ? `${signed(move.gain)} points a game` : named ? `helps ${named}` : 'a little better all round';
  return (
    <li>
      <button type="button" className="lk-plain lk-move" aria-expanded={open} aria-label={`Add ${said(move.add)}, drop ${said(move.drop)}, ${worth}. From the engine`} onClick={() => setOpen(!open)}>
        <Face player={move.add} espnIds={espnIds} size="lg" badge="add" />
        <Face player={move.drop} espnIds={espnIds} size="sm" badge="drop" dim />
        <span className="lk-move-names">
          <b>{shortName(move.add.name)}</b>
          <Listed id={move.add.player_id} />
          <span>{shortName(move.drop.name)}</span>
          <Listed id={move.drop.player_id} />
        </span>
        {points ? <b className="lk-gain">{signed(move.gain)}</b> : <span className="lk-helps">{named || 'All round'}</span>}
        <span className="lk-chevron">
          <Icon name="chevron" />
        </span>
      </button>
      {open && <Reasons move={move} />}
    </li>
  );
}

/** Who wasn't compared, and why. */
function compared({ judged, hurt, few_games: few, idle, unmatched }: SeasonView): string {
  const left = [
    hurt > 0 && `${hurt} listed out`,
    few > 0 && `${few} with too few games`,
    idle > 0 && `${idle} who haven’t played lately`,
    unmatched > 0 && `${unmatched} we couldn’t match to this league’s site`,
  ].filter(Boolean);
  const line = `Compared ${judged} free ${judged === 1 ? 'agent who has' : 'agents who have'} played this season.`;
  return left.length > 0 ? `${line} Left out: ${left.join(', ')}.` : line;
}

/** Free agents worth more than someone on my team from here on, whatever this week's schedule says
 *  (ADR 0061). In every kind of league. */
export function Season({ view, adds, espnIds }: { view: SeasonView; adds: LeagueScreen['adds']; espnIds: EspnIds }) {
  const points = view.moves.some((move) => typeof move.add_value === 'number');
  return (
    <section className="lk-card" aria-label="Rest of season">
      <div className="lk-head">
        <h2>Rest of season</h2>
        {points && <span className="lk-muted">points a game</span>}
      </div>
      {view.moves.length === 0 ? (
        <p className="lk-quiet">No free agent is clearly better than anyone you have.</p>
      ) : (
        <ul className="lk-moves">
          {view.moves.map((move) => (
            <Move key={move.recommendation_id} move={move} espnIds={espnIds} />
          ))}
        </ul>
      )}
      {view.moves.length > 0 && adds?.left === 0 && <p className="lk-quiet">You have no adds left this week, so this waits for the next one.</p>}
      <p className="lk-quiet">{compared(view)}</p>
    </section>
  );
}
