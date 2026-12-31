import { createContext, use, useMemo, useState, type ReactNode } from 'react';
import type { ApiResult } from '../api/client';
import type { LeagueScreen, LockGame, LockStarter, LockTarget } from '../api/types';
import type { LockActions } from '../components/LockControl';
import { PhotoFace } from '../components/PlayerPhoto';
import { weekday } from '../lib/chart';
import { formatTime, todayIn } from '../lib/freshness';
import { lockReason, type Decision, type LockWeek, type Locked, type LockScore } from '../lib/locks';
import type { EspnIds } from '../lib/players';
import { lastName, possessive, tenths } from '../lib/screen';
import { Face } from './Face';
import { Hourglass, Icon } from './icons';
import { Listed, listedWords, useListed } from './Listed';
import { WinBar } from './WinBar';

// A lock-in league's screen, in the order Adam set: the score from the locks tapped in the app,
// the players who can still be locked, the ones already locked, my earlier games that can still be
// marked as locked, and the opponent's locks. Every tap goes to the same list as today's cards (PUT and DELETE /v1/locks), and the score follows it.

/** "Wed 46.0". */
const gameWords = (game: LockGame) => `${weekday(game.day)} ${tenths(game.points)}`;

/** The players with a tap on its way. One of mine can have a button in two sections, and a tap in
 *  one holds the other, so he never ends up with two locks. */
const Saving = createContext<{ players: ReadonlySet<string>; set: (playerId: string, on: boolean) => void }>({ players: new Set(), set: () => undefined });

/** Sends one tap at a time for a player, and keeps what went wrong until the next one. */
function useTap(leagueId: string, starter: LockStarter) {
  const saving = use(Saving);
  const busy = saving.players.has(starter.player_id);
  const [problem, setProblem] = useState<string | null>(null);
  const tap = async (send: (target: LockTarget) => Promise<ApiResult<unknown>>, game: LockGame) => {
    saving.set(starter.player_id, true);
    setProblem(null);
    const result = await send({ league_id: leagueId, player_id: starter.player_id, game_id: game.game_id });
    if (!result.ok) setProblem(result.error.message);
    saving.set(starter.player_id, false);
  };
  return { busy, problem, tap };
}

function Problem({ text }: { text: string | null }) {
  return text ? (
    <p className="lk-problem" role="alert">
      {text}
    </p>
  ) : null;
}

// ------------------------------------------------------------------------------------ the score

function LockBar({ name, side, score, full }: { name: string; side: 'me' | 'them'; score: LockScore; full: number }) {
  const { locked, starters } = score;
  return (
    <li className={`lk-lockbar lk-line-${side}`} role="img" aria-label={`${name}: ${locked.length} of ${starters} locked`}>
      <span className="lk-lockbar-games">
        {locked.map(({ starter, game }) => (
          <span key={starter.player_id} style={{ width: `${(Math.max(game.points, 0) / full) * 100}%` }} />
        ))}
      </span>
      <span className="lk-lockbar-count">
        <Icon name="lock" size={15} /> {locked.length}/{starters}
      </span>
    </li>
  );
}

/** `children` stands in for the chance to win, where it can be recalculated. */
function Score({ screen, week, opponent, children }: { screen: LeagueScreen; week: LockWeek; opponent: string; children?: ReactNode }) {
  const { mine, theirs, changed } = week;
  const { matchup } = screen;
  const chance = matchup?.win_probability;
  const lead = theirs ? mine.points - theirs.points : 0;
  // The bars fill toward the higher projected total, so they also show how much of the week is in.
  const full = Math.max(1, mine.points, theirs?.points ?? 0, matchup?.my_points ?? 0, matchup?.their_points ?? 0);
  return (
    <section className="lk-flat" aria-label="Score">
      <div className="lk-lock-score">
        <div className="lk-side lk-side-me">
          <span className="lk-side-name">You</span>
          <span className="lk-lock-mine">
            <b>{tenths(mine.points)}</b>
            {lead !== 0 && (
              <span className={lead > 0 ? 'lk-ahead' : 'lk-behind-by'}>
                <Icon name={lead > 0 ? 'up' : 'down'} size={20} weight={3} />
                {tenths(Math.abs(lead))}
                <span className="sr-only"> {lead > 0 ? 'ahead' : 'behind'}</span>
              </span>
            )}
          </span>
        </div>
        {theirs && (
          <div className="lk-side lk-side-them">
            <span className="lk-side-name">{opponent}</span>
            <b>{tenths(theirs.points)}</b>
          </div>
        )}
      </div>
      <ul className="lk-lockbars">
        <LockBar name="You" side="me" score={mine} full={full} />
        {theirs && <LockBar name={opponent} side="them" score={theirs} full={full} />}
      </ul>
      {children ?? (
        <>
          {typeof chance === 'number' && <WinBar chance={chance} />}
          {typeof chance === 'number' && changed && <p className="lk-muted">Your latest taps count in the chance to win from the next report.</p>}
        </>
      )}
    </section>
  );
}

// ------------------------------------------------------------------------------------ lock or wait

function LockOrWait({ decision, most, leagueId, actions, espnIds, timeZone }: { decision: Decision; most: number; leagueId: string; actions: LockActions; espnIds: EspnIds; timeZone: string }) {
  const [open, setOpen] = useState(false);
  const { starter, game, advice } = decision;
  const listed = useListed();
  const { busy, problem, tap } = useTap(leagueId, starter);
  const suggested = advice ? (advice.lock ? 'lock' : 'wait') : null;
  const width = (points: number) => `${(Math.max(points, 0) / most) * 100}%`;
  const by = advice && `${weekday(todayIn(timeZone, new Date(advice.decide_by)))} ${formatTime(advice.decide_by, timeZone)}`;
  return (
    <li className="lk-lock">
      <div className="lk-lock-row">
        <button
          type="button"
          className="lk-plain lk-lock-main"
          aria-expanded={open}
          aria-label={`${starter.name}${listedWords(listed(starter.player_id))}, ${tenths(game.points)} on ${weekday(game.day, 'long')}. ${suggested ? `Suggested: ${suggested}` : 'No suggestion'}`}
          onClick={() => setOpen(!open)}
        >
          <span className="lk-lock-photo" aria-hidden="true">
            <PhotoFace name={starter.name} espnId={espnIds[starter.player_id]} />
            {suggested && (
              <span className={`lk-lock-badge lk-lock-badge-${suggested}`}>{suggested === 'lock' ? <Icon name="lock" size={21} weight={2.8} /> : <Hourglass size={23} />}</span>
            )}
          </span>
          <span className="lk-lock-info">
            <span className="lk-lock-title">
              <b className="lk-lock-name">{starter.name}</b> <Listed id={starter.player_id} />
            </span>
            <span className={`lk-lock-bars${suggested ? ` lk-lock-bars-${suggested}` : ''}`}>
              <Icon name="lock" size={19} weight={2.6} />
              <span className="lk-lock-bar lk-lock-bar-lock">
                <span style={{ width: width(game.points) }} />
              </span>
              <b>{tenths(game.points)}</b>
              {advice && (
                <>
                  <Hourglass size={19} />
                  <span className="lk-lock-bar lk-lock-bar-wait">
                    <span style={{ width: width(advice.waiting) }} />
                  </span>
                  <span className="lk-lock-waiting">{tenths(advice.waiting)}</span>
                </>
              )}
            </span>
          </span>
        </button>
        <button
          type="button"
          className={`lk-plain lk-lock-button${suggested === 'lock' ? ' lk-lock-button-yes' : ''}`}
          aria-label={`I locked ${starter.name}`}
          disabled={busy}
          onClick={() => void tap(actions.lock, game)}
        >
          <Icon name="lock" size={27} weight={2.5} />
        </button>
      </div>
      <Problem text={problem} />
      {open && (
        <div className="lk-note">
          <p>{lockReason(decision)}</p>
          {advice?.claude && (
            <p className="lk-reason">
              <Icon name="claude" weight={2} /> <span>{advice.claude}</span>
            </p>
          )}
          {by && <p className="lk-muted">Decide before {by}.</p>}
        </div>
      )}
    </li>
  );
}

// ------------------------------------------------------------------------------------ locked

function LockedNote({ locked, leagueId, actions }: { locked: Locked; leagueId: string; actions: LockActions }) {
  const { starter, game } = locked;
  const { busy, problem, tap } = useTap(leagueId, starter);
  return (
    <div className="lk-note" role="status">
      <p>
        <b>{starter.name}</b>, locked {gameWords(game)}.{' '}
        <button type="button" className="lk-plain lk-undo" disabled={busy} onClick={() => void tap(actions.unlock, game)}>
          Undo
        </button>
      </p>
      <Problem text={problem} />
    </div>
  );
}

/** The locked players, best first. A tap on one shows his game, with the undo. */
function LockedList({ locked, leagueId, actions, espnIds }: { locked: Locked[]; leagueId: string; actions: LockActions; espnIds: EspnIds }) {
  const [picked, setPicked] = useState<string | null>(null);
  const open = locked.find(({ starter }) => starter.player_id === picked);
  return (
    <section className="lk-flat" aria-label="Locked">
      <h2>Locked</h2>
      {locked.length === 0 ? (
        <p className="lk-quiet">Nobody yet this week. Tap a lock once you’ve locked him in Sleeper.</p>
      ) : (
        <ul className="lk-locked">
          {locked.map(({ starter, game }) => (
            <li key={starter.player_id}>
              <button
                type="button"
                className="lk-plain lk-tile"
                aria-pressed={starter.player_id === picked}
                aria-label={`${starter.name}, ${gameWords(game)}`}
                onClick={() => setPicked(starter.player_id === picked ? null : starter.player_id)}
              >
                <Face player={starter} espnIds={espnIds} size="lg" badge="lock" />
                <span className="lk-cut">{lastName(starter.name)}</span>
                <b>{tenths(game.points)}</b>
              </button>
            </li>
          ))}
        </ul>
      )}
      {open && <LockedNote key={open.starter.player_id} locked={open} leagueId={leagueId} actions={actions} />}
    </section>
  );
}

// ------------------------------------------------------------------------------------ a tap per game

interface TapRow {
  starter: LockStarter;
  games: LockGame[];
  locked: LockGame | null;
}

/** One starter with a tap per game he played, for either team. Once a game is tapped the others go
 *  away, with an undo, so nobody shows two locks. */
function GamesRow({ row, leagueId, actions, espnIds }: { row: TapRow; leagueId: string; actions: LockActions; espnIds: EspnIds }) {
  const { starter, games, locked } = row;
  const { busy, problem, tap } = useTap(leagueId, starter);
  return (
    <li>
      <div className="lk-their-row">
        <Face player={starter} espnIds={espnIds} size="sm" />
        <span className="lk-their-name">
          {starter.name} <Listed id={starter.player_id} />
        </span>
        <span className="lk-their-games" role="group" aria-label={`Which game ${starter.name} locked`}>
          {locked ? (
            <button type="button" className="lk-plain lk-chip lk-chip-on" disabled={busy} aria-label={`Undo the lock on ${starter.name}, ${gameWords(locked)}`} onClick={() => void tap(actions.unlock, locked)}>
              <Icon name="lock" size={16} weight={2.8} /> {gameWords(locked)}
            </button>
          ) : (
            games.map((game) => (
              <button key={game.game_id} type="button" className="lk-plain lk-chip" disabled={busy} onClick={() => void tap(actions.lock, game)}>
                <span>{weekday(game.day)}</span> {tenths(game.points)}
              </button>
            ))
          )}
        </span>
      </div>
      <Problem text={problem} />
    </li>
  );
}

const FACES = 4;

/** A closed section that opens to a row per starter. The faces are the ones with nothing tapped. */
function GameTaps({ title, note, hint, rows, leagueId, actions, espnIds }: { title: string; note: string; hint: string; rows: TapRow[]; leagueId: string; actions: LockActions; espnIds: EspnIds }) {
  const [open, setOpen] = useState(false);
  if (rows.length === 0) return null;
  return (
    <section className="lk-flat" aria-label={title}>
      <button type="button" className="lk-plain lk-their-top" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className="lk-their-title">
          <h2>{title}</h2>
          <span className="lk-muted">{note}</span>
        </span>
        <span className="lk-stack" aria-hidden="true">
          {rows
            .filter(({ locked }) => !locked)
            .slice(0, FACES)
            .map(({ starter }) => (
              <Face key={starter.player_id} player={starter} espnIds={espnIds} size="xs" />
            ))}
        </span>
        <span className="lk-chevron">
          <Icon name="chevron" size={20} />
        </span>
      </button>
      {open && (
        <>
          <p className="lk-muted">{hint}</p>
          <ul className="lk-theirs">
            {rows.map((row) => (
              <GamesRow key={row.starter.player_id} row={row} leagueId={leagueId} actions={actions} espnIds={espnIds} />
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

/** My own locks made in Sleeper and never tapped here. A tapped player moves up to Locked, where
 *  the undo is. */
function EarlierLocks({ week, ...rest }: { week: LockWeek; leagueId: string; actions: LockActions; espnIds: EspnIds }) {
  const rows = week.earlier.map((row) => ({ ...row, locked: null }));
  return <GameTaps title="Locked an earlier game?" note="Mark it here" hint="Tap the game you locked in Sleeper." rows={rows} {...rest} />;
}

/** The opponent's starters. Not tapped means not known, so there is no "didn't lock" (ADR 0037). */
function OpponentLocks({ week, opponent, ...rest }: { week: LockWeek; opponent: string; leagueId: string; actions: LockActions; espnIds: EspnIds }) {
  const rows = week.opponents.map(({ starter, locked }) => ({ starter, games: starter.games, locked }));
  const untold = rows.filter(({ locked }) => !locked).length;
  return <GameTaps title={`${possessive(opponent)} locks`} note={untold > 0 ? `${untold} not known` : 'All known'} hint="Tap the game each one locked, once you know it." rows={rows} {...rest} />;
}

// ------------------------------------------------------------------------------------ the screen

export function LockIn({ screen, week, leagueId, actions, espnIds, timeZone, children }: { screen: LeagueScreen; week: LockWeek; leagueId: string; actions: LockActions; espnIds: EspnIds; timeZone: string; children?: ReactNode }) {
  const opponent = screen.opponent ?? 'Opponent';
  const { decisions } = week;
  const most = Math.max(1, ...decisions.flatMap(({ game, advice }) => [game.points, advice?.waiting ?? 0]));
  const [players, setPlayers] = useState<ReadonlySet<string>>(new Set());
  const saving = useMemo(
    () => ({
      players,
      set: (playerId: string, on: boolean) =>
        setPlayers((before) => {
          const after = new Set(before);
          if (on) after.add(playerId);
          else after.delete(playerId);
          return after;
        }),
    }),
    [players],
  );
  return (
    <Saving value={saving}>
      <Score screen={screen} week={week} opponent={opponent}>
        {children}
      </Score>
      <section className="lk-flat" aria-label="Lock or wait">
        <h2>Lock or wait</h2>
        {decisions.length === 0 ? (
          <p className="lk-quiet">Nothing to decide right now.</p>
        ) : (
          <ul className="lk-locks">
            {decisions.map((decision) => (
              <LockOrWait key={decision.starter.player_id} decision={decision} most={most} leagueId={leagueId} actions={actions} espnIds={espnIds} timeZone={timeZone} />
            ))}
          </ul>
        )}
      </section>
      <LockedList locked={week.mine.locked} leagueId={leagueId} actions={actions} espnIds={espnIds} />
      <EarlierLocks week={week} leagueId={leagueId} actions={actions} espnIds={espnIds} />
      <OpponentLocks week={week} opponent={opponent} leagueId={leagueId} actions={actions} espnIds={espnIds} />
    </Saving>
  );
}
