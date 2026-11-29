import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { LockTarget, LocksOut } from '../api/types';
import { LEAGUE_B, ME, NOW, card, fail, ok, report, reports } from '../test-fixtures';
import { LockControl, isLocked, lockTargetOf, type LockActions } from './LockControl';
import { ReportsView } from './ReportsView';

const PLAYER = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const GAME = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';

const lockCard = (overrides = {}) =>
  card({ id: 'lock-1', kind: 'lock_or_pass', title: 'Lock A Player: 52.0', data: { player_id: PLAYER, game_id: GAME }, ...overrides });
const target = (): LockTarget => ({ league_id: LEAGUE_B.id, player_id: PLAYER, game_id: GAME });

function actions(overrides: Partial<LockActions> = {}): LockActions {
  return {
    locks: { locks: [] },
    lock: vi.fn(async () => ok({ ...target(), locked_at: '2026-11-16T15:00:00Z' })),
    unlock: vi.fn(async () => ok(null)),
    ...overrides,
  };
}

function view(a: LockActions | undefined, cards = [lockCard()]) {
  render(<ReportsView reports={reports('2026-11-16', [report(LEAGUE_B, { cards })])} me={ME} now={NOW} lockActions={a} />);
}

describe('which cards get the button', () => {
  it('reads the player and game from a lock-or-pass card, and sends them with the card’s league', () => {
    expect(lockTargetOf(lockCard(), LEAGUE_B.id)).toEqual(target());
  });

  it.each([
    ['another kind of card', card({ kind: 'recap', data: { player_id: PLAYER, game_id: GAME } })],
    ['a lock card saved before the button existed', lockCard({ data: {} })],
    ['a card with no data at all', lockCard({ data: undefined })],
    ['ids that are not text', lockCard({ data: { player_id: 7, game_id: GAME } })],
    ['empty ids', lockCard({ data: { player_id: '', game_id: GAME } })],
  ])('gives %s no button', (_name, c) => {
    expect(lockTargetOf(c, LEAGUE_B.id)).toBeNull();
  });

  it('knows a lock by league, player and game together', () => {
    const locks: LocksOut = { locks: [{ ...target(), locked_at: '2026-11-16T15:00:00Z' }] };
    expect(isLocked(locks, target())).toBe(true);
    expect(isLocked(locks, { ...target(), game_id: 'cccccccc-cccc-4ccc-8ccc-cccccccccccc' })).toBe(false);
    expect(isLocked(locks, { ...target(), league_id: ME.leagues[0]!.id })).toBe(false);
    expect(isLocked(null, target())).toBe(false);
  });
});

describe('the lock button on a card', () => {
  it('is “I locked this”, and there is no pass button: not tapping is the pass', () => {
    view(actions());
    const section = screen.getByRole('region', { name: 'Test League B' });
    expect(within(section).getByRole('button', { name: 'I locked this' })).toBeInTheDocument();
    expect(within(section).getAllByRole('button')).toHaveLength(1);
    expect(screen.queryByText(/pass/i, { selector: 'button' })).toBeNull();
  });

  it('sends the tap, then says it was recorded and offers to undo', async () => {
    const a = actions();
    const { rerender } = render(
      <ReportsView reports={reports('2026-11-16', [report(LEAGUE_B, { cards: [lockCard()] })])} me={ME} now={NOW} lockActions={a} />,
    );
    await userEvent.click(screen.getByRole('button', { name: 'I locked this' }));
    expect(a.lock).toHaveBeenCalledWith(target());
    expect(a.lock).toHaveBeenCalledTimes(1);

    // The screen's lock list now holds it (the dashboard keeps it), so the card shows it.
    const locked = actions({ locks: { locks: [{ ...target(), locked_at: '2026-11-16T15:00:00Z' }] } });
    rerender(<ReportsView reports={reports('2026-11-16', [report(LEAGUE_B, { cards: [lockCard()] })])} me={ME} now={NOW} lockActions={locked} />);
    expect(screen.getByText(/Locked\. You won.t get a card for him again this week\./)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'I locked this' })).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: 'Undo' }));
    expect(locked.unlock).toHaveBeenCalledWith(target());
  });

  it('says so when the tap could not be saved, and keeps the button to try again', async () => {
    const a = actions({ lock: vi.fn(async () => fail('network', 'Couldn’t reach the server. Check your connection and try again.')) });
    view(a);
    await userEvent.click(screen.getByRole('button', { name: 'I locked this' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Couldn’t reach the server');
    expect(screen.getByRole('button', { name: 'I locked this' })).toBeEnabled();
  });

  it('cannot be tapped twice while it is saving', async () => {
    let finish: (value: unknown) => void = () => undefined;
    const a = actions({ lock: vi.fn(() => new Promise((resolve) => (finish = resolve))) as LockActions['lock'] });
    view(a);
    await userEvent.click(screen.getByRole('button', { name: 'I locked this' }));
    const saving = screen.getByRole('button', { name: 'Saving…' });
    expect(saving).toBeDisabled();
    await userEvent.click(saving);
    expect(a.lock).toHaveBeenCalledTimes(1);
    finish(ok(null));
  });

  it('shows no button on a card that cannot send one, or when the screen offers no locks', () => {
    view(actions(), [lockCard({ data: {} }), card({ id: 'x', kind: 'recap' })]);
    expect(screen.queryByRole('button', { name: 'I locked this' })).toBeNull();
    view(undefined);
    expect(screen.queryByRole('button', { name: 'I locked this' })).toBeNull();
  });

  it('works on its own too', () => {
    render(<LockControl target={target()} actions={actions()} />);
    expect(screen.getByRole('button', { name: 'I locked this' })).toBeInTheDocument();
  });
});
