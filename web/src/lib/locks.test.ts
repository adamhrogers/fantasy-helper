import { describe, expect, it } from 'vitest';
import type { LocksOut } from '../api/types';
import { gameId, LEAGUE_A, LEAGUE_B, lockScreen, lockStarter } from '../test-fixtures';
import { lockedGame, lockReason, locksToDecide, lockWeek } from './locks';

const THURSDAY = new Date('2026-11-05T14:00:00Z');
const player = (n: number) => lockStarter(n, '').player_id;
/** The locks as the server lists them, first tapped first: [player, day]. */
const taps = (...list: [n: number, day: number][]): LocksOut => ({
  locks: list.map(([n, day], i) => ({ league_id: LEAGUE_B.id, player_id: player(n), game_id: gameId(n, day), locked_at: `2026-11-05T10:0${i}:00Z` })),
});
const SAVED = taps([3, 2], [11, 3]); // what the fixture's report already knew
const week = (locks: LocksOut | null = SAVED, now = THURSDAY) => lockWeek(LEAGUE_B.id, lockScreen(), locks, now)!;

describe('which game counts', () => {
  const starter = lockStarter(3, 'Twice', [[2, 44.5], [4, 12]], { locked_game_id: gameId(3, 2) });

  it('is the first one tapped, the server’s own rule', () => {
    expect(lockedGame(LEAGUE_B.id, starter, taps([3, 4], [3, 2]))?.points).toBe(12);
  });

  it('ignores another league’s lock, another player’s, and a game from another week', () => {
    expect(lockedGame(LEAGUE_A.id, starter, taps([3, 2]))).toBeNull();
    expect(lockedGame(LEAGUE_B.id, starter, taps([4, 2]))).toBeNull();
    expect(lockedGame(LEAGUE_B.id, starter, taps([3, 1], [3, 2]))?.points).toBe(44.5);
  });

  it('is what the report knew until the taps load, and nothing after an undo', () => {
    expect(lockedGame(LEAGUE_B.id, starter, null)?.points).toBe(44.5);
    expect(lockedGame(LEAGUE_B.id, starter, taps())).toBeNull();
  });
});

describe('the score', () => {
  it('adds up the locked games only, best first', () => {
    const { mine, theirs, changed } = week(taps([3, 2], [2, 4], [11, 3]));
    expect(mine.points).toBe(90.5);
    expect(mine.locked.map(({ starter }) => starter.name)).toEqual(['Mine High', 'Mine Locked']);
    expect(mine.starters).toBe(5);
    expect(theirs?.points).toBe(40);
    expect(changed).toBe(true); // since the report was built
    expect(week().changed).toBe(false);
  });

  it('has no other side without an opponent, and no week at all without the locks', () => {
    const alone = lockScreen({ locks: { mine: lockScreen().locks!.mine, theirs: [] } });
    expect(lockWeek(LEAGUE_B.id, alone, SAVED, THURSDAY)?.theirs).toBeNull();
    expect(lockWeek(LEAGUE_B.id, lockScreen({ locks: null }), SAVED, THURSDAY)).toBeNull();
  });
});

describe('what is left to decide', () => {
  it('puts suggested locks first, then waits, then a player with no call', () => {
    expect(week().decisions.map(({ starter }) => starter.name)).toEqual(['Mine High', 'Mine Low', 'Mine Done']);
    expect(locksToDecide(week())).toBe(2);
  });

  it('drops a player once he is locked', () => {
    expect(week(taps([3, 2], [2, 4])).decisions.map(({ starter }) => starter.name)).toEqual(['Mine Low', 'Mine Done']);
  });

  it('takes the advice away once his next game has started, but not the button', () => {
    const late = week(SAVED, new Date('2026-11-07T00:30:00Z'));
    expect(late.decisions).toHaveLength(3);
    expect(locksToDecide(late)).toBe(0);
    expect(lockReason(late.decisions[0]!)).toMatch(/can’t be locked any more/);
  });

  it('gives the reason in the logged numbers', () => {
    const [high, low, done] = week().decisions;
    expect(lockReason(high!)).toBe('Locking is ahead by 6.2, and comes out ahead in 79% of simulated weeks. His one game left is Sat.');
    expect(lockReason(low!)).toBe('Waiting is ahead by 7.1, and comes out ahead in 79% of simulated weeks. He plays Fri and Sun.');
    expect(lockReason(done!)).toMatch(/^He has no games left, so this one counts on its own\./);
  });

  it('says when it is close', () => {
    const decision = week().decisions[0]!;
    expect(lockReason({ ...decision, advice: { ...decision.advice!, near_tie: true } })).toMatch(/^A close call\. Locking/);
  });
});

describe('my earlier games that can still be marked as locked', () => {
  const earlier = (made: ReturnType<typeof week>) => made.earlier.map(({ starter, games }) => [starter.name, games.map((g) => g.points)]);

  it('are the ones with no button above, for players not locked yet', () => {
    expect(earlier(week())).toEqual([['Mine High', [20]]]);
    expect(earlier(week(taps([3, 2], [2, 4])))).toEqual([]);
  });

  it('include every game once his next one has started, when nothing can be locked any more', () => {
    const mine = [lockStarter(6, 'Mine Playing', [[2, 30], [4, 18]])];
    const made = lockWeek(LEAGUE_B.id, lockScreen({ locks: { mine, theirs: [] } }), taps(), THURSDAY)!;
    expect(made.decisions).toEqual([]);
    expect(earlier(made)).toEqual([['Mine Playing', [30, 18]]]);
  });

  it('leave out the game whose lock was just undone, which has its own button', () => {
    expect(earlier(week(taps()))).toEqual([['Mine High', [20]], ['Mine Locked', [12]]]);
  });
});
