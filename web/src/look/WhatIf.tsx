import { useEffect } from 'react';
import type { LeagueScreen, PlayerAhead } from '../api/types';
import { percent, tenths } from '../lib/screen';
import { gameDay, isMissed, withoutWhom } from '../lib/whatIf';
import type { WhatIf } from '../useWhatIf';
import { Face } from './Face';
import { Icon } from './icons';
import { Listed } from './Listed';
import { useSheet } from './useSheet';
import { WinBar } from './WinBar';

function RecalculateButton({ whatIf }: { whatIf: WhatIf }) {
  const failed = !whatIf.players && whatIf.problem !== null; // the sheet has nothing to show yet
  return (
    <button type="button" className="lk-recalculate" disabled={whatIf.busy || !(whatIf.behind || failed)} onClick={() => void whatIf.run()}>
      <Icon name="refresh" size={18} /> {whatIf.busy ? 'Recalculating…' : failed && !whatIf.behind ? 'Try again' : 'Recalculate'}
    </button>
  );
}

/** What the chance was without the changes. A report built twice in a morning shows the chance logged
 *  first, so its own can differ from what the newer numbers give: then that is said, and the gap
 *  isn't put down to the user's changes. */
function wasBefore({ before }: WhatIf, { matchup, live }: LeagueScreen): string {
  const reported = matchup?.win_probability;
  if (before === null || typeof reported !== 'number') return '';
  return percent(before) === percent(reported) ? `It was ${percent(reported)} ${live?.changes.length ? 'at the last update' : 'in the report'}.` : `Without your changes, the latest numbers give ${percent(before)}.`;
}

const everyone = ({ players }: WhatIf): PlayerAhead[] => [...(players?.mine ?? []), ...(players?.theirs ?? [])];

/** The chance to win on a league's main screen: the morning's, or as recalculated since. The button
 *  is there only while something isn't counted yet, so there is nothing to tap over and over. */
export function Chance({ whatIf, morning, onOpen }: { whatIf: WhatIf; morning: LeagueScreen; onOpen: () => void }) {
  const chance = whatIf.screen.matchup?.win_probability;
  const without = withoutWhom(whatIf.missed, everyone(whatIf));
  return (
    <div className="lk-chance">
      {typeof chance === 'number' && <WinBar chance={chance} />}
      {(whatIf.recalculated || whatIf.behind) && (
        <p className="lk-muted" role="status">
          {[wasBefore(whatIf, morning), without, whatIf.behind && 'Your latest changes aren’t counted yet.'].filter(Boolean).join(' ')}
        </p>
      )}
      {whatIf.problem && (
        <p className="lk-problem" role="alert">
          {whatIf.problem}
        </p>
      )}
      <div className="lk-chance-actions">
        {(whatIf.behind || whatIf.busy) && <RecalculateButton whatIf={whatIf} />}
        <button type="button" className="lk-plain lk-sit" aria-haspopup="dialog" onClick={onOpen}>
          Who won’t play?
        </button>
      </div>
    </div>
  );
}

function PlayerRow({ player, days, whatIf }: { player: PlayerAhead; days: string[]; whatIf: WhatIf }) {
  return (
    <li className="lk-their-row">
      <Face player={player} espnIds={player.espn_id ? { [player.player_id]: player.espn_id } : {}} size="sm" />
      <span className="lk-their-name">
        {player.name} <Listed id={player.player_id} />
      </span>
      <span className="lk-their-games" role="group" aria-label={`${player.name}’s games left`}>
        {player.games.map(({ day, points, chance }) => {
          const game = { player_id: player.player_id, day };
          const out = isMissed(whatIf.missed, game);
          if (chance <= 0) {
            return (
              <span key={day} className="lk-chip lk-chip-sits">
                <span>{gameDay(day, days)}</span> Out
              </span>
            );
          }
          return (
            <button key={day} type="button" className={`lk-plain lk-chip${out ? ' lk-chip-out' : ''}`} aria-pressed={out} aria-label={`${player.name} won’t play ${gameDay(day, days)}, ${tenths(points)} points expected`} onClick={() => whatIf.toggle(game)}>
              <span>{gameDay(day, days)}</span> <b>{tenths(points)}</b>
            </button>
          );
        })}
      </span>
    </li>
  );
}

function Team({ name, players, days, whatIf }: { name: string; players: PlayerAhead[]; days: string[]; whatIf: WhatIf }) {
  return (
    <section className="lk-flat" aria-label={name}>
      <h2>{name}</h2>
      {players.length === 0 ? (
        <p className="lk-quiet">Nobody has a game left.</p>
      ) : (
        <ul className="lk-theirs">
          {players.map((player) => (
            <PlayerRow key={player.player_id} player={player} days={days} whatIf={whatIf} />
          ))}
        </ul>
      )}
    </section>
  );
}

/** Any player on either team can be taken out of any game he has left, and the totals and the chance
 *  to win worked out again without it. */
export function WhatIfSheet({ whatIf, opponent, onClose }: { whatIf: WhatIf; opponent: string; onClose: () => void }) {
  const sheet = useSheet(onClose);
  const { players, run, screen, missed, fresh } = whatIf;
  useEffect(() => {
    if (!fresh) void run(); // who has games left, which a lock tapped or undone since changes
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once, as it opens
  }, []);
  const { matchup } = screen;
  const chance = matchup?.win_probability;
  const days = everyone(whatIf).flatMap((player) => player.games.map((game) => game.day));
  return (
    <div className="lk-over">
      <button type="button" className="lk-plain lk-behind" onClick={onClose} tabIndex={-1} aria-hidden="true" />
      <div className="lk-sheet" role="dialog" aria-modal="true" aria-label="Who won’t play?" ref={sheet} tabIndex={-1}>
        <div className="lk-sheet-top lk-sheet-title">
          <h2>Who won’t play?</h2>
          <button type="button" className="lk-plain lk-round" onClick={onClose} aria-label="Close">
            <Icon name="close" size={22} />
          </button>
        </div>
        <div className="lk-what-if" role="group" aria-label="Projected">
          <p className="lk-muted">Projected final</p>
          {matchup && (
            <p className="lk-what-if-totals">
              <span className="lk-side-me">
                You <b>{tenths(matchup.my_points)}</b>
              </span>
              <span className="lk-side-them">
                <span className="lk-cut">{opponent}</span> <b>{tenths(matchup.their_points)}</b>
              </span>
            </p>
          )}
          {typeof chance === 'number' && <WinBar chance={chance} />}
          <div className="lk-chance-actions">
            <RecalculateButton whatIf={whatIf} />
            {missed.length > 0 && (
              <button type="button" className="lk-plain lk-sit" onClick={whatIf.clear}>
                Everyone plays
              </button>
            )}
          </div>
          {whatIf.problem && (
            <p className="lk-problem" role="alert">
              {whatIf.problem}
            </p>
          )}
        </div>
        <div className="lk-sheet-body">
          {players ? (
            <>
              <p className="lk-muted">Tap a game he’ll miss, then Recalculate. Each number is what he’s expected to score. This changes only what you see here, not the report’s advice.</p>
              <Team name="You" players={players.mine} days={days} whatIf={whatIf} />
              <Team name={opponent} players={players.theirs} days={days} whatIf={whatIf} />
            </>
          ) : (
            !whatIf.problem && <p className="lk-quiet">Loading…</p>
          )}
        </div>
      </div>
    </div>
  );
}
