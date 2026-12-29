import { useState } from 'react';
import type { LeagueScreen, ScreenMove } from '../api/types';
import type { EspnIds } from '../lib/players';
import { dayList, percent, sentence, shortName, signed } from '../lib/screen';
import { DayToDay } from './DayToDay';
import { Face } from './Face';
import { Icon } from './icons';

const LEVELS: Record<string, number> = { low: 1, medium: 2, high: 3 };
const MOST_DOTS = 10; // more adds than this a week are written as a number

function AddsLeft({ adds }: { adds: LeagueScreen['adds'] }) {
  if (!adds) return null;
  const text = `${adds.left} of ${adds.allowed} adds left`;
  if (adds.allowed > MOST_DOTS) return <span className="lk-muted">{text}</span>;
  return (
    <span className="lk-adds" role="img" aria-label={text}>
      {Array.from({ length: adds.allowed }, (_, i) => (
        <span key={i} className={i < adds.left ? 'lk-add-left' : ''} />
      ))}
    </span>
  );
}

function Confidence({ word }: { word: string }) {
  const level = LEVELS[word] ?? 0;
  return (
    <span className="lk-bars" aria-hidden="true">
      {[1, 2, 3].map((bar) => (
        <span key={bar} className={bar <= level ? 'lk-bar-on' : ''} />
      ))}
    </span>
  );
}

/** Why, the case against and the numbers: only what was logged with the move. */
function Reasons({ move, listed, later, start }: { move: ScreenMove; listed: ScreenMove['add'][]; later: boolean; start: string }) {
  const { games_added: added, add_days: days } = move;
  const games = `${added > 0 ? `+${added}` : added || 'No more'} ${added === 1 ? 'game' : 'games'} in a starting slot`;
  const starts = days.length > 0 ? `${move.add.name} would start ${dayList(days, start)}.` : '';
  const why = move.why || starts;
  const word = move.confidence ?? '';
  const numbers = [
    word ? `${word.charAt(0).toUpperCase()}${word.slice(1)} confidence, ${games}` : games,
    typeof move.ahead === 'number' && `Comes out ahead ${percent(move.ahead)} of the time`,
    later && `Counts on the ${move.source === 'claude' ? 'moves above' : 'engine’s earlier moves'} being made first`,
  ].filter(Boolean);
  return (
    <div className="lk-note">
      <p>{sentence(`Add ${move.add.name}, drop ${move.drop.name}`)}</p>
      {listed.map((player) => (
        <p key={player.player_id} className="lk-reason lk-reason-against">
          <Icon name="warning" weight={2.2} /> <span>{player.name} is listed day to day, so he is projected lower this week.</span>
        </p>
      ))}
      {why && (
        <p className="lk-reason lk-reason-for">
          <Icon name="check" weight={3} /> <span>{why}</span>
        </p>
      )}
      {move.against && (
        <p className="lk-reason lk-reason-against">
          <Icon name="warning" weight={2.2} /> <span>{move.against}</span>
        </p>
      )}
      <p className="lk-reason lk-muted">
        {word && <Confidence word={word} />}
        <span>{sentence(numbers.join('. '))}</span>
      </p>
    </div>
  );
}

/** `later`: not the first in the list. Each gain was worked out as if the moves before it were made.
 *  `start`: the matchup's first day. `dayToDay`: players listed day to day, by id. */
function Move({ move, dayToDay, later, start, espnIds }: { move: ScreenMove; dayToDay: string[]; later: boolean; start: string; espnIds: EspnIds }) {
  const [open, setOpen] = useState(false);
  const claude = move.source === 'claude';
  const who = claude ? 'Claude’s pick' : 'From the engine';
  const listed = [move.add, move.drop].filter((player) => dayToDay.includes(player.player_id));
  const care = listed.map((player) => ` ${player.name} is day to day.`).join('');
  return (
    <li>
      <button
        type="button"
        className="lk-plain lk-move"
        aria-expanded={open}
        aria-label={`Add ${move.add.name}, drop ${move.drop.name}, ${signed(move.gain)} points. ${who}${care && `.${care}`}`}
        onClick={() => setOpen(!open)}
      >
        <Face player={move.add} espnIds={espnIds} size="lg" badge="add" />
        <Face player={move.drop} espnIds={espnIds} size="sm" badge="drop" dim />
        <span className="lk-move-names">
          <b>{shortName(move.add.name)}</b>
          {listed.includes(move.add) && <DayToDay />}
          <span>{shortName(move.drop.name)}</span>
          {listed.includes(move.drop) && <DayToDay />}
        </span>
        <span className="lk-muted" title={who}>
          <Icon name={claude ? 'claude' : 'engine'} size={16} weight={2.2} />
        </span>
        <b className={`lk-gain${move.gain < 0 ? ' lk-gain-down' : ''}`}>{signed(move.gain)}</b>
        <span className="lk-chevron">
          <Icon name="chevron" />
        </span>
      </button>
      {open && <Reasons move={move} listed={listed} later={later} start={start} />}
    </li>
  );
}

/** The adds worth making, best first: who, for whom, and the points it is worth. Everything else is
 *  a tap away. */
export function Moves({ screen, espnIds }: { screen: LeagueScreen; espnIds: EspnIds }) {
  return (
    <section className="lk-card" aria-label="Moves">
      <div className="lk-head">
        <h2>Moves</h2>
        <AddsLeft adds={screen.adds} />
      </div>
      {screen.moves.length === 0 ? (
        <p className="lk-quiet">{screen.warnings.length > 0 ? 'No moves to show today.' : 'No moves today.'}</p>
      ) : (
        <ul className="lk-moves">
          {screen.moves.map((move, i) => (
            <Move key={move.recommendation_id} move={move} dayToDay={screen.day_to_day ?? []} later={i > 0} start={screen.week_start} espnIds={espnIds} />
          ))}
        </ul>
      )}
    </section>
  );
}
