import { useState } from 'react';
import type { LeagueScreen, Swing } from '../api/types';
import { formatPoints } from '../lib/chart';
import type { EspnIds } from '../lib/players';
import { endScale, percent, signed } from '../lib/screen';
import { Face } from './Face';
import { Icon } from './icons';
import { Listed, listedWords, useListed } from './Listed';

function Range({ name, side, total, range, at }: { name: string; side: 'me' | 'them'; total: number; range: { low: number; high: number }; at: (value: number) => number }) {
  const words = `${formatPoints(range.low)} to ${formatPoints(range.high)}`;
  return (
    <li className={`lk-end-row lk-line-${side}`}>
      <span className="lk-end-words">
        <span className="lk-side-name">{name}</span> <b>{words}</b>
      </span>
      <span className="lk-range" aria-hidden="true">
        <span className="lk-range-usual lk-end-likely" style={{ left: `${at(range.low)}%`, width: `${at(range.high) - at(range.low)}%` }} />
        <span className="lk-range-dot lk-end-dot" style={{ left: `${at(total)}%` }} />
      </span>
    </li>
  );
}

/** One player who may miss games: his team's points if he sits, as counted, and if he plays. */
function MayMiss({ swing, opponent, most, espnIds }: { swing: Swing; opponent: string; most: number; espnIds: EspnIds }) {
  const word = useListed()(swing.player_id);
  const width = (points: number) => `${Math.min(100, (Math.abs(points) / most) * 100)}%`;
  const games = swing.games === 1 ? '1 game' : `each of ${swing.games} games`;
  const win = (chance: number | null | undefined) => (typeof chance === 'number' ? `${percent(chance)} to win` : null);
  return (
    <li className={`lk-swing lk-line-${swing.mine ? 'me' : 'them'}`} aria-label={`${swing.name}${listedWords(word)}`}>
      <div className="lk-swing-who">
        <Face player={swing} espnIds={espnIds} size="sm" />
        <span className="lk-swing-name">
          <span>
            <b>{swing.name}</b> <Listed id={swing.player_id} />
          </span>
          <span className="lk-muted">
            {!swing.mine && `${opponent} · `}
            {percent(swing.chance)} to play {games}
          </span>
        </span>
      </div>
      <span className="lk-swing-bar" aria-hidden="true">
        <span style={{ width: width(swing.gain) }} />
        <span style={{ width: width(swing.counted) }} />
      </span>
      <dl className="lk-swing-if">
        <div>
          <dt>If he sits</dt>
          <dd>
            <b>0</b> <span>{win(swing.win_if_sits)}</span>
          </dd>
        </div>
        <div>
          <dt>Counted now</dt>
          <dd>
            <b>{signed(swing.counted)}</b>
          </dd>
        </div>
        <div>
          <dt>If he plays</dt>
          <dd>
            <b>{signed(swing.gain)}</b> <span>{win(swing.win_if_plays)}</span>
          </dd>
        </div>
      </dl>
    </li>
  );
}

/** How far the final score could land from the projection, and the players who may not play. The
 *  players are a tap away, so the moves stay near the top. */
export function HowItCouldEnd({ screen, opponent, espnIds }: { screen: LeagueScreen; opponent: string; espnIds: EspnIds }) {
  const [open, setOpen] = useState(false);
  const { matchup, my_range: mine, their_range: theirs } = screen;
  const swings = screen.swings ?? [];
  if (!matchup || !mine || !theirs) return null;
  const at = endScale([mine, theirs]);
  const most = Math.max(...swings.map((swing) => Math.abs(swing.gain)));
  return (
    <section className="lk-card" aria-label="How it could end">
      <h2>How it could end</h2>
      <ul className="lk-ends">
        <Range name="You" side="me" total={matchup.my_points} range={mine} at={at} />
        <Range name={opponent} side="them" total={matchup.their_points} range={theirs} at={at} />
      </ul>
      <p className="lk-muted">About 8 in 10 finals land in the bar. The dot is the projection.</p>
      {swings.length > 0 && (
        <>
          <button type="button" className="lk-plain lk-swing-open" aria-expanded={open} onClick={() => setOpen(!open)}>
            <span>{swings.length === 1 ? '1 player may not play' : `${swings.length} players may not play`}</span>
            <span className="lk-chevron">
              <Icon name="chevron" />
            </span>
          </button>
          {open && (
            <ul className="lk-swings">
              {swings.map((swing) => (
                <MayMiss key={swing.player_id} swing={swing} opponent={opponent} most={most} espnIds={espnIds} />
              ))}
            </ul>
          )}
        </>
      )}
    </section>
  );
}
