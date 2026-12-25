// A lock-in league's score and decisions, as they stand right now: what the morning's report saved
// (every game with its points, ADR 0054) and the locks tapped in the app since. Adding up the
// points of locked games is the only sum the app does.
import type { LeagueScreen, LockAdvice, LockGame, LockOut, LocksOut, LockStarter, ReportsOut } from '../api/types';
import { dayList, percent, tenths } from './screen';

/** The game that counts for this player: the first one tapped of those he played this week, the
 *  server's own rule (`domain.locks.first_locked_game`). Until the taps have loaded, it is the one
 *  the report knew. */
export function lockedGame(leagueId: string, starter: LockStarter, locks: LocksOut | null): LockGame | null {
  if (!locks) return starter.games.find((game) => game.game_id === starter.locked_game_id) ?? null;
  for (const lock of locks.locks) {
    if (lock.league_id !== leagueId || lock.player_id !== starter.player_id) continue;
    const game = starter.games.find((g) => g.game_id === lock.game_id);
    if (game) return game;
  }
  return null;
}

/** Every lock the reports knew when they were built. A tap goes on top of these when the user's own
 *  list never loaded, so one tap can't make the others look undone. */
export function reportLocks(daily: ReportsOut | null): LockOut[] {
  return (daily?.reports ?? []).flatMap((report) => {
    const board = report.screen?.locks;
    return [...(board?.mine ?? []), ...(board?.theirs ?? [])].flatMap(({ player_id, locked_game_id }): LockOut[] =>
      locked_game_id ? [{ league_id: report.league_id, player_id, game_id: locked_game_id, locked_at: report.generated_at }] : [],
    );
  });
}

/** One of my players whose last game can still be locked, or whose lock was just undone. */
export interface Decision {
  starter: LockStarter;
  game: LockGame;
  /** The logged call. None once its deadline has passed: his next game has started, and the only
   *  thing left to say is whether he was locked in time. */
  advice: LockAdvice | null;
  late: boolean;
  /** The report had this game locked and the lock was undone since. The report has no call on him,
   *  so this is the way to put it back. */
  undone: boolean;
}

export interface Locked {
  starter: LockStarter;
  game: LockGame;
}

export interface LockScore {
  points: number;
  locked: Locked[]; // best first
  starters: number;
}

export interface LockWeek {
  mine: LockScore;
  /** None: no opponent is stored for this week. */
  theirs: LockScore | null;
  /** Suggested locks first, then waits, then the ones with no call; each from the best game down. */
  decisions: Decision[];
  /** My unlocked starters with a game played that `decisions` doesn't offer, in lineup order: where a
   *  lock made in Sleeper and never tapped here can still be recorded. */
  earlier: { starter: LockStarter; games: LockGame[] }[];
  /** The opponent's starters who have played, in lineup order, each with his locked game. */
  opponents: { starter: LockStarter; locked: LockGame | null }[];
  /** A lock was tapped or undone since the report was built, so its chance to win is older. */
  changed: boolean;
}

function scoreOf(leagueId: string, starters: LockStarter[], locks: LocksOut | null): LockScore {
  const locked = starters
    .flatMap((starter): Locked[] => {
      const game = lockedGame(leagueId, starter, locks);
      return game ? [{ starter, game }] : [];
    })
    .sort((a, b) => b.game.points - a.game.points);
  return { points: locked.reduce((sum, { game }) => sum + game.points, 0), locked, starters: starters.length };
}

const order = ({ advice }: Decision): number => (advice ? (advice.lock ? 0 : 1) : 2);

/** The week in a lock-in league, or null when the report couldn't build it. */
export function lockWeek(leagueId: string, screen: LeagueScreen, locks: LocksOut | null, now: Date): LockWeek | null {
  const board = screen.locks;
  if (!board) return null;
  const decisions = board.mine.flatMap((starter): Decision[] => {
    if (lockedGame(leagueId, starter, locks)) return [];
    const lockable = starter.games.find((g) => g.game_id === starter.lockable_game_id);
    const game = lockable ?? starter.games.find((g) => g.game_id === starter.locked_game_id);
    if (!game) return [];
    const late = starter.advice ? new Date(starter.advice.decide_by) <= now : false;
    return [{ starter, game, late, undone: !lockable, advice: late ? null : (starter.advice ?? null) }];
  });
  decisions.sort((a, b) => order(a) - order(b) || b.game.points - a.game.points);
  const offered = new Set(decisions.map(({ starter, game }) => `${starter.player_id} ${game.game_id}`));
  return {
    mine: scoreOf(leagueId, board.mine, locks),
    theirs: board.theirs.length > 0 ? scoreOf(leagueId, board.theirs, locks) : null,
    decisions,
    earlier: board.mine.flatMap((starter) => {
      if (lockedGame(leagueId, starter, locks)) return [];
      const games = starter.games.filter((game) => !offered.has(`${starter.player_id} ${game.game_id}`));
      return games.length > 0 ? [{ starter, games }] : [];
    }),
    opponents: board.theirs
      .filter((starter) => starter.games.length > 0)
      .map((starter) => ({ starter, locked: lockedGame(leagueId, starter, locks) })),
    changed: [...board.mine, ...board.theirs].some(
      (starter) => (lockedGame(leagueId, starter, locks)?.game_id ?? null) !== (starter.locked_game_id ?? null),
    ),
  };
}

/** The calls still open: what the league menu counts. */
export function locksToDecide(week: LockWeek): number {
  return week.decisions.filter(({ advice }) => advice).length;
}

/** Why to lock or to wait, in a sentence or two. */
export function lockReason({ starter, advice, late, undone }: Decision): string {
  if (undone) return 'You undid this lock. If he is locked after all, tap the lock to put it back.';
  if (late) return 'His next game has started, so this one can’t be locked any more. If you locked it in time, tap the lock.';
  const left = starter.days_left;
  const games = left.length === 0 ? '' : ` ${left.length === 1 ? 'His one game left is' : 'He plays'} ${dayList(left)}.`;
  if (!advice) {
    return left.length === 0
      ? 'He has no games left, so this one counts on its own. Tap the lock to add it to your score.'
      : `There is no call on him today.${games}`;
  }
  const side = advice.lock ? 'Locking' : 'Waiting';
  const gap = tenths(Math.abs(advice.score - advice.waiting));
  const call = `${side} is ahead by ${gap}, and comes out ahead in ${percent(advice.ahead)} of simulated weeks.`;
  return `${advice.near_tie ? 'A close call. ' : ''}${call}${games}`;
}
