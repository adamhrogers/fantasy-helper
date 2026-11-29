import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { Card, LockTarget } from '../api/types';
import { LEAGUE_B, ME, NOW, card, fail, ok, report, reports } from '../test-fixtures';
import type { LockActions } from './LockControl';
import { gameLabel, opponentPlayersOf } from './OpponentLocks';
import { ReportsView } from './ReportsView';

const PLAYER = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const MON = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';
const WED = 'cccccccc-cccc-4ccc-8ccc-cccccccccccc';

const games = [
  { game_id: MON, day: '2026-11-02', points: 25 },
  { game_id: WED, day: '2026-11-04', points: 45.5 },
];
const opponentCard = (players: unknown = [{ player_id: PLAYER, name: 'Their Guard', slot: 'PG', locked_game_id: null, games }]) =>
  card({ id: 'opponent-locks', kind: 'opponent_locks', title: 'Week 3 vs Them: 62% to win', data: { players } as unknown as Card['data'] });
const target = (game: string): LockTarget => ({ league_id: LEAGUE_B.id, player_id: PLAYER, game_id: game });

function actions(overrides: Partial<LockActions> = {}): LockActions {
  return {
    locks: { locks: [] },
    lock: vi.fn(async () => ok({ ...target(MON), locked_at: '2026-11-16T15:00:00Z' })),
    unlock: vi.fn(async () => ok(null)),
    ...overrides,
  };
}

function view(a: LockActions | undefined, c = opponentCard()) {
  return render(<ReportsView reports={reports('2026-11-16', [report(LEAGUE_B, { cards: [c] })])} me={ME} now={NOW} lockActions={a} />);
}

describe('reading the opponent card', () => {
  it('reads each starter and the games he played', () => {
    expect(opponentPlayersOf(opponentCard())).toEqual([{ player_id: PLAYER, name: 'Their Guard', slot: 'PG', games }]);
  });

  it.each([
    ['another kind of card', card({ kind: 'recap', data: { players: [] } })],
    ['no players', opponentCard('none')],
    ['a starter without an id', opponentCard([{ name: 'X', games }])],
    ['a starter whose games lack ids', opponentCard([{ player_id: PLAYER, games: [{ day: '2026-11-02', points: 1 }] }])],
  ])('draws no taps for %s', (_name, c) => {
    expect(opponentPlayersOf(c)).toEqual([]);
  });

  it('labels a game by its day and score', () => {
    expect(gameLabel(games[0]!)).toBe('Mon 25.0');
    expect(gameLabel(games[1]!)).toBe('Wed 45.5');
  });
});

describe('the taps on the opponent card', () => {
  it('gives one tap per game and no "didn’t lock" button: not tapping is not knowing', () => {
    view(actions());
    const group = screen.getByRole('group', { name: 'Which game Their Guard locked' });
    expect(within(group).getAllByRole('button').map((b) => b.textContent)).toEqual(['Mon 25.0', 'Wed 45.5']);
    expect(screen.getAllByRole('button')).toHaveLength(2);
  });

  it('sends the tapped game, then shows it locked with an undo and no other games', async () => {
    const a = actions();
    const { rerender } = view(a);
    await userEvent.click(screen.getByRole('button', { name: 'Wed 45.5' }));
    expect(a.lock).toHaveBeenCalledWith(target(WED));

    const locked = actions({ locks: { locks: [{ ...target(WED), locked_at: '2026-11-16T15:00:00Z' }] } });
    rerender(<ReportsView reports={reports('2026-11-16', [report(LEAGUE_B, { cards: [opponentCard()] })])} me={ME} now={NOW} lockActions={locked} />);
    expect(screen.getByText(/Locked Wed 45\.5\./)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Mon 25.0' })).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: 'Undo' }));
    expect(locked.unlock).toHaveBeenCalledWith(target(WED));
  });

  it('says so when a tap could not be saved, and keeps the games to try again', async () => {
    view(actions({ lock: vi.fn(async () => fail('network', 'Could not save the lock.')) }));
    await userEvent.click(screen.getByRole('button', { name: 'Mon 25.0' }));
    expect(screen.getByRole('alert')).toHaveTextContent('Could not save the lock.');
    expect(screen.getByRole('button', { name: 'Mon 25.0' })).toBeEnabled();
  });

  it('draws no taps where locks can’t be sent (the weekly view)', () => {
    view(undefined);
    expect(screen.getByText('Week 3 vs Them: 62% to win')).toBeInTheDocument();
    expect(screen.queryAllByRole('button')).toHaveLength(0);
  });
});
