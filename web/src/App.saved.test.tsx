// Opening on the copy saved on the phone (ADR 0059): shown at once, replaced by the server's answer,
// and never left behind for someone who isn't signed in.
import { act, render, renderHook, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from './App';
import type { ReportsOut } from './api/types';
import { useDashboard } from './useDashboard';
import { readSaved, save } from './lib/saved';
import { LEAGUE_A, LEAGUE_B, ME, NOW, card, fail, fakeApi, fakeAuth, ok, report, reports } from './test-fixtures';

const titled = (title: string, day = '2026-11-16') =>
  reports(day, [report(LEAGUE_A, { id: title, for_date: day, cards: [card({ title })] })]);
const saveCopy = (daily = titled('Saved card')) => save({ me: ME, daily, locks: null, at: NOW });

/** Someone whose sign-in is still being checked. */
function checking() {
  const auth = fakeAuth(true);
  let answer: (signedIn: boolean) => void = () => undefined;
  auth.watch.mockImplementation((onChange: (signedIn: boolean) => void) => {
    answer = onChange;
    return () => undefined;
  });
  return Object.assign(auth, { answer: (signedIn: boolean) => answer(signedIn) });
}

beforeEach(() => {
  window.localStorage.clear();
  vi.useFakeTimers({ toFake: ['Date'], now: NOW });
});
afterEach(() => vi.useRealTimers());

describe('opening the app again', () => {
  it('shows the saved report at once, while the sign-in and the server are still answering', () => {
    saveCopy();
    render(<App auth={checking()} api={fakeApi({ reports: () => new Promise(() => undefined) })} codeSignIn={false} />);
    expect(screen.getByText('Saved card')).toBeInTheDocument(); // no waiting: the first thing drawn
  });

  it('replaces it with the server’s answer, and saves that for next time', async () => {
    saveCopy();
    render(<App auth={fakeAuth(true)} api={fakeApi({ reports: async () => ok(titled('New card')) })} codeSignIn={false} />);
    expect(await screen.findByText('New card')).toBeInTheDocument();
    expect(screen.queryByText('Saved card')).toBeNull();
    // Saved just after it is drawn (an effect), so wait for it.
    await waitFor(() => expect(readSaved()?.daily).toEqual(titled('New card')));
  });

  it('says it is updating while it shows yesterday’s, not that none was built', async () => {
    saveCopy(titled('Saved card', '2026-11-15'));
    let answer: (result: { ok: true; data: ReportsOut }) => void = () => undefined;
    render(<App auth={fakeAuth(true)} api={fakeApi({ reports: () => new Promise((resolve) => (answer = resolve)) })} codeSignIn={false} />);
    expect(screen.getByText('Updating… This report is from Sun, Nov 15.')).toBeInTheDocument();
    await waitFor(() => answer(ok(titled('Saved card', '2026-11-15'))));
    expect(await screen.findByText('This report is from Sun, Nov 15. Today’s hasn’t been built yet.')).toBeInTheDocument();
  });

  it('keeps showing it when the server can’t be reached, and says from when it is', async () => {
    save({ me: ME, daily: titled('Saved card'), locks: null, at: new Date('2026-11-15T15:00:00Z') });
    const down = async () => fail('network');
    render(<App auth={fakeAuth(true)} api={fakeApi({ me: down, reports: down, locks: down })} codeSignIn={false} />);
    expect(await screen.findByText('Couldn’t refresh. Showing what loaded on Sun, Nov 15.')).toBeInTheDocument();
    expect(screen.getByText('Saved card')).toBeInTheDocument();
  });

  it('doesn’t claim today’s report wasn’t built when it couldn’t ask', async () => {
    saveCopy(titled('Saved card', '2026-11-15'));
    const down = async () => fail('network');
    render(<App auth={fakeAuth(true)} api={fakeApi({ me: down, reports: down, locks: down })} codeSignIn={false} />);
    await userEvent.click(await screen.findByRole('button', { name: /Couldn’t refresh/ }));
    expect(screen.getByText('This report is from Sun, Nov 15.')).toBeInTheDocument();
    expect(screen.queryByText(/hasn’t been built/)).toBeNull();
  });
});

describe('the saved locks', () => {
  const target = (player: string) => ({ league_id: LEAGUE_B.id, player_id: player, game_id: 'game' });
  const told = (player: string) => ({ ...target(player), locked_at: '2026-11-15T15:00:00Z' });

  it('give way to the new report’s own when the server’s can’t be loaded', async () => {
    save({ me: ME, daily: titled('Saved card'), locks: { locks: [told('old')] }, at: NOW });
    const { result } = renderHook(({ api }) => useDashboard(api), {
      initialProps: { api: fakeApi({ locks: async () => fail('server') }) },
    });
    expect(result.current.locks).toEqual({ locks: [told('old')] });
    await waitFor(() => expect(result.current.refreshing).toBe(false));
    expect(result.current.locks).toBeNull(); // null: the report's own locks stand in
  });

  it('are replaced by the server’s even when a lock is tapped before it answers', async () => {
    save({ me: ME, daily: titled('Saved card'), locks: { locks: [] }, at: NOW });
    let first: (result: unknown) => void = () => undefined;
    const locks = vi
      .fn()
      .mockImplementationOnce(() => new Promise((resolve) => (first = resolve)))
      .mockImplementation(async () => ok({ locks: [told('elsewhere'), told('tapped')] }));
    const { result } = renderHook(({ api }) => useDashboard(api), { initialProps: { api: fakeApi({ locks }) } });
    await act(async () => void (await result.current.lock(target('tapped'))));
    await act(async () => first(ok({ locks: [told('elsewhere')] })));
    await waitFor(() => expect(result.current.locks?.locks.map((l) => l.player_id)).toEqual(['elsewhere', 'tapped']));
  });
});

describe('someone who isn’t signed in', () => {
  it('never sees it, even before the sign-in was checked', () => {
    saveCopy();
    const auth = checking();
    auth.remembersSignIn.mockReturnValue(false);
    render(<App auth={auth} api={fakeApi()} codeSignIn={false} />);
    expect(screen.queryByText('Saved card')).toBeNull();
  });

  it('loses it when the sign-in turns out to be over, and a late answer doesn’t bring it back', async () => {
    saveCopy();
    const auth = checking();
    let answer: (result: { ok: true; data: ReportsOut }) => void = () => undefined;
    render(<App auth={auth} api={fakeApi({ reports: () => new Promise((resolve) => (answer = resolve)) })} codeSignIn={false} />);
    auth.answer(false);
    expect(await screen.findByRole('form', { name: 'Sign in' })).toBeInTheDocument();
    answer(ok(titled('Late card')));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(readSaved()).toBeNull();
  });

  it('loses it the moment they sign out, however long the sign-out takes', async () => {
    saveCopy();
    const auth = checking();
    auth.signOut.mockImplementation(() => new Promise(() => undefined));
    render(<App auth={auth} api={fakeApi({ reports: () => new Promise(() => undefined) })} codeSignIn={false} />);
    await userEvent.click(screen.getByRole('button', { name: /Test League A/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Sign out' }));
    expect(screen.getByRole('form', { name: 'Sign in' })).toBeInTheDocument();
    expect(readSaved()).toBeNull();
  });

  it('loses it when the server says this sign-in isn’t set up', async () => {
    saveCopy();
    render(<App auth={fakeAuth(true)} api={fakeApi({ me: async () => fail('forbidden') })} codeSignIn={false} />);
    expect(await screen.findByRole('heading', { name: 'This sign-in isn’t set up' })).toBeInTheDocument();
    await waitFor(() => expect(readSaved()).toBeNull());
  });
});
