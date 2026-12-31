import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { LeagueScreen, Recalculated } from '../api/types';
import { App } from '../App';
import { fail, fakeApi, fakeAuth, gameId, LEAGUE_A, LEAGUE_B, lockScreen, lockStarter, ME, ok, pointsScreen, report, reports, rostered } from '../test-fixtures';

// Asking for the chance to win again, after taps and without some games, through the whole app.

const DAY = '2026-11-05'; // a Thursday

beforeEach(() => {
  window.history.replaceState(null, '', '/');
  window.localStorage.clear();
  vi.useFakeTimers({ toFake: ['Date'], now: new Date('2026-11-05T14:00:00Z') });
});

afterEach(() => {
  vi.useRealTimers();
});

const MAX = rostered(1, 'Tyrell Maxwell').player_id;
const matchup = (mine: number, theirs: number, chance: number) => ({ opponent: 'Rivals', my_points: mine, my_sd: 20, their_points: theirs, their_sd: 20, win_probability: chance });

/** The server's answer: from 66.5% (or the screen's own) to `chance`. */
const answer = (chance: number, overrides: Partial<Recalculated> = {}): Recalculated => ({
  before: matchup(224, 211, 0.665),
  after: matchup(186, 211, chance),
  totals: null,
  mine: [
    { player_id: MAX, name: 'Tyrell Maxwell', espn_id: null, games: [{ day: DAY, points: 38, chance: 1 }, { day: '2026-11-07', points: 36.5, chance: 0.76 }] },
    { player_id: rostered(2, '').player_id, name: 'Evan Mobleyson', espn_id: null, games: [{ day: DAY, points: 0, chance: 0 }] },
  ],
  theirs: [{ player_id: rostered(3, '').player_id, name: 'Donovan Mitchum', espn_id: null, games: [{ day: '2026-11-06', points: 40, chance: 1 }] }],
  ...overrides,
});

async function open(league: typeof LEAGUE_A, made: LeagueScreen, recalculate = vi.fn(async () => ok(answer(0.42)))) {
  const documents = [report(league, { for_date: DAY, cards: [], screen: made })];
  const api = fakeApi({
    me: vi.fn(async () => ok({ ...ME, leagues: [league] })),
    reports: vi.fn(async () => ok(reports(DAY, documents))),
    locks: vi.fn(async () => ok({ locks: [3, 11].map((n) => ({ league_id: LEAGUE_B.id, player_id: lockStarter(n, '').player_id, game_id: gameId(n, n === 3 ? 2 : 3), locked_at: '2026-11-04T10:00:00Z' })) })),
    recalculate,
  });
  const user = userEvent.setup();
  render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
  await screen.findByRole('heading', { level: 1, name: league.name });
  return { user, api, id: documents[0]?.id };
}

const recalculateButton = () => screen.queryByRole('button', { name: 'Recalculate' });

describe('after tapping locks', () => {
  it('offers to recalculate only while a tap isn’t counted', async () => {
    const { user, api, id } = await open(LEAGUE_B, lockScreen({ can_recalculate: true }));
    expect(recalculateButton()).toBeNull();
    await user.click(screen.getByRole('button', { name: 'I locked Mine High' }));
    await user.click(await screen.findByRole('button', { name: 'Recalculate' }));
    expect(api.recalculate).toHaveBeenCalledExactlyOnceWith({ report_id: id, missed: [] });
    expect(await screen.findByRole('img', { name: '42% chance to win' })).toBeInTheDocument();
    expect(screen.getByText('It was 58% in the report.')).toBeInTheDocument();
    expect(recalculateButton()).toBeNull(); // nothing new to count

    // The opponent's lock counts too.
    await user.click(screen.getByRole('button', { name: /Rivals’ locks/ }));
    await user.click(screen.getByRole('button', { name: 'Mon 38.0' }));
    expect(await screen.findByRole('button', { name: 'Recalculate' })).toBeEnabled();
    expect(screen.getByText(/latest changes aren’t counted yet/)).toBeInTheDocument();
  });

  it('goes back to the report’s own chance when the tap is undone', async () => {
    const { user } = await open(LEAGUE_B, lockScreen({ can_recalculate: true }));
    await user.click(screen.getByRole('button', { name: 'I locked Mine High' }));
    await user.click(await screen.findByRole('button', { name: 'Recalculate' }));
    await screen.findByRole('img', { name: '42% chance to win' });
    await user.click(screen.getByRole('button', { name: 'Mine High, Wed 46.0' }));
    await user.click(screen.getByRole('button', { name: 'Undo' }));
    expect(await screen.findByRole('img', { name: '58% chance to win' })).toBeInTheDocument();
    expect(recalculateButton()).toBeNull();
  });

  it('can’t be tapped twice while one is running, and says what went wrong', async () => {
    let finish: (value: unknown) => void = () => undefined;
    const recalculate = vi.fn(() => new Promise((resolve) => (finish = resolve)));
    const { user } = await open(LEAGUE_B, lockScreen({ can_recalculate: true }), recalculate as never);
    await user.click(screen.getByRole('button', { name: 'I locked Mine High' }));
    await user.click(await screen.findByRole('button', { name: 'Recalculate' }));
    const running = screen.getByRole('button', { name: 'Recalculating…' });
    expect(running).toBeDisabled();
    await user.click(running);
    expect(recalculate).toHaveBeenCalledTimes(1);
    finish(fail('server', 'That was a lot at once. Try again in a minute.'));
    expect(await screen.findByRole('alert')).toHaveTextContent('That was a lot at once.');
    expect(screen.getByRole('img', { name: '58% chance to win' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Recalculate' })).toBeEnabled();
  });
});

describe('who won’t play', () => {
  it('takes a player out of one game, recalculates, and puts him back', async () => {
    const { user, api, id } = await open(LEAGUE_A, pointsScreen({ can_recalculate: true }));
    await user.click(screen.getByRole('button', { name: 'Who won’t play?' }));
    const sheet = screen.getByRole('dialog', { name: 'Who won’t play?' });
    const game = await within(sheet).findByRole('button', { name: 'Tyrell Maxwell won’t play Thu, 38.0 points expected' });
    expect(within(sheet).getByRole('button', { name: 'Donovan Mitchum won’t play Fri, 40.0 points expected' })).toBeInTheDocument();
    expect(within(sheet).getByRole('group', { name: 'Evan Mobleyson’s games left' })).toHaveTextContent('Thu Out');
    // Opening it changed nothing.
    expect(within(sheet).getByRole('img', { name: '66% chance to win' })).toBeInTheDocument();
    expect(within(sheet).getByRole('button', { name: 'Recalculate' })).toBeDisabled();

    await user.click(game);
    expect(game).toHaveAttribute('aria-pressed', 'true');
    await user.click(within(sheet).getByRole('button', { name: 'Recalculate' }));
    expect(api.recalculate).toHaveBeenLastCalledWith({ report_id: id, missed: [{ player_id: MAX, day: DAY }] });
    await waitFor(() => expect(within(sheet).getByRole('group', { name: 'Projected' })).toHaveTextContent('You 186.0'));

    await user.click(within(sheet).getByRole('button', { name: 'Close' }));
    expect(screen.getByRole('img', { name: '42% chance to win' })).toBeInTheDocument();
    expect(screen.getByText('It was 66% in the report. Without Maxwell Thu.')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Who won’t play?' }));
    await user.click(screen.getByRole('button', { name: 'Everyone plays' }));
    await user.click(screen.getByRole('button', { name: 'Close' }));
    expect(screen.getByRole('img', { name: '66% chance to win' })).toBeInTheDocument();
    expect(api.recalculate).toHaveBeenCalledTimes(2); // opening it, and the one asked for
  });

  it('isn’t offered when the report has no week to work from', async () => {
    await open(LEAGUE_A, pointsScreen());
    expect(screen.getByRole('img', { name: '66% chance to win' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Who won’t play?' })).toBeNull();
  });

  it('says so when the server can’t recalculate this report', async () => {
    const refused = vi.fn(async () => ({ ok: false as const, error: { kind: 'server' as const, message: 'x', status: 409 } }));
    const { user } = await open(LEAGUE_A, pointsScreen({ can_recalculate: true }), refused as never);
    await user.click(screen.getByRole('button', { name: 'Who won’t play?' }));
    expect(await within(screen.getByRole('dialog')).findByRole('alert')).toHaveTextContent('This report can’t be recalculated.');
  });
});
