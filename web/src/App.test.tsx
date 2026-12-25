import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from './App';
import {
  LEAGUE_A,
  LEAGUE_B,
  ME,
  NOW,
  fail,
  fakeApi,
  fakeAuth,
  card,
  ok,
  report,
  reports,
} from './test-fixtures';
import { FakeBrowser, IPHONE_APP } from './test-push-fixtures';

beforeEach(() => {
  window.history.replaceState(null, '', '/');
  vi.useFakeTimers({ toFake: ['Date'], now: NOW });
});

afterEach(() => {
  vi.useRealTimers();
});

describe('signed out', () => {
  it('shows the sign-in screen and nothing else, and asks the API for nothing', async () => {
    const api = fakeApi();
    render(<App auth={fakeAuth(false)} api={api} codeSignIn={false} />);
    expect(await screen.findByRole('form', { name: 'Sign in' })).toBeInTheDocument();
    expect(screen.queryByRole('navigation')).toBeNull();
    expect(screen.queryByText('Card for Test League A')).toBeNull();
    expect(api.me).not.toHaveBeenCalled();
    expect(api.reports).not.toHaveBeenCalled();
  });

  it('moves to the reports when the sign-in succeeds', async () => {
    const auth = fakeAuth(false);
    render(<App auth={auth} api={fakeApi()} codeSignIn={false} />);
    await screen.findByRole('form', { name: 'Sign in' });
    auth.emit(true);
    expect(await screen.findByText('Card for Test League A')).toBeInTheDocument();
    expect(screen.queryByRole('form', { name: 'Sign in' })).toBeNull();
  });
});

describe('signed in', () => {
  it('opens on Today, with one section per league', async () => {
    const api = fakeApi();
    render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
    expect(await screen.findByRole('heading', { level: 1, name: 'Today' })).toBeInTheDocument();
    expect(await screen.findByRole('region', { name: 'Test League A' })).toBeInTheDocument();
    expect(screen.getByRole('region', { name: 'Test League B' })).toBeInTheDocument();
    expect(api.reports).toHaveBeenCalledWith('daily');
    expect(window.location.pathname).toBe('/today');
  });

  it('switches to This Week, which shows the weekly report', async () => {
    const api = fakeApi({
      reports: vi.fn(async (kind: string) =>
        ok(
          reports('2026-11-16', [
            report(LEAGUE_A, { kind: kind as 'daily', cards: [{ id: 'x', kind: 'move', title: `The ${kind} card`, body: 'b', items: [] }] }),
          ]),
        ),
      ),
    });
    const user = userEvent.setup();
    render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
    expect(await screen.findByText('The daily card')).toBeInTheDocument();
    await user.click(within(screen.getByRole('navigation')).getByRole('link', { name: 'This Week' }));
    expect(await screen.findByRole('heading', { level: 1, name: 'This Week' })).toBeInTheDocument();
    expect(screen.getByText('The weekly card')).toBeInTheDocument();
    expect(screen.queryByText('The daily card')).toBeNull();
    expect(window.location.pathname).toBe('/week');
    expect(screen.getByRole('link', { name: 'This Week' })).toHaveAttribute('aria-current', 'page');
  });

  it('opens straight on This Week from /week', async () => {
    window.history.replaceState(null, '', '/week');
    render(<App auth={fakeAuth(true)} api={fakeApi()} codeSignIn={false} />);
    expect(await screen.findByRole('heading', { level: 1, name: 'This Week' })).toBeInTheDocument();
  });

  it('says so, above the cards, when the latest report is from yesterday', async () => {
    const api = fakeApi({
      reports: vi.fn(async () => ok(reports('2026-11-15', [report(LEAGUE_A, { for_date: '2026-11-15' })]))),
    });
    render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
    expect(await screen.findByRole('status')).toHaveTextContent('This report is from yesterday (Sun, Nov 15)');
  });

  it('shows who is signed in and signs out on request', async () => {
    const auth = fakeAuth(true);
    const user = userEvent.setup();
    render(<App auth={auth} api={fakeApi()} codeSignIn={false} />);
    expect(await screen.findByText(/Signed in as Test User/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Sign out' }));
    expect(auth.signOut).toHaveBeenCalled();
  });

  it('refreshes on request', async () => {
    const api = fakeApi();
    const user = userEvent.setup();
    render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
    await screen.findByRole('region', { name: 'Test League A' });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Refresh' })).toBeEnabled());
    expect(api.me).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole('button', { name: 'Refresh' }));
    await waitFor(() => expect(api.me).toHaveBeenCalledTimes(2));
  });
});

describe('when something is wrong', () => {
  it('says this sign-in is not set up, with a way out, when the API answers 403', async () => {
    const auth = fakeAuth(true);
    const user = userEvent.setup();
    render(<App auth={auth} api={fakeApi({ me: vi.fn(async () => fail('forbidden')) })} codeSignIn={false} />);
    expect(await screen.findByRole('heading', { name: 'This sign-in isn’t set up' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Sign out' }));
    expect(auth.signOut).toHaveBeenCalled();
  });

  it('signs out and says why when the API answers 401', async () => {
    const auth = fakeAuth(true);
    auth.signOut.mockImplementation(async () => {
      auth.emit(false);
      return undefined;
    });
    render(<App auth={auth} api={fakeApi({ me: vi.fn(async () => fail('unauthorized')) })} codeSignIn={false} />);
    expect(await screen.findByRole('form', { name: 'Sign in' })).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent('Your sign-in expired. Please sign in again.');
  });

  it('offers a retry when the API cannot be reached at first', async () => {
    const me = vi.fn().mockResolvedValueOnce(fail('network', 'Couldn’t reach the server.')).mockResolvedValue(ok(ME));
    const user = userEvent.setup();
    render(<App auth={fakeAuth(true)} api={fakeApi({ me })} codeSignIn={false} />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Couldn’t reach the server.');
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await screen.findByRole('region', { name: 'Test League A' })).toBeInTheDocument();
  });

  it('keeps showing the reports it has when a refresh fails, and says so', async () => {
    // Each report loads once, then every later request fails (the connection dropped).
    const seen = new Set<string>();
    const api = fakeApi({
      reports: vi.fn(async (kind: string) => {
        if (seen.has(kind)) return fail('network');
        seen.add(kind);
        return ok(reports('2026-11-16', [report(LEAGUE_A), report(LEAGUE_B)]));
      }),
    });
    const user = userEvent.setup();
    render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
    await screen.findByText('Card for Test League A');
    await waitFor(() => expect(screen.getByRole('button', { name: 'Refresh' })).toBeEnabled());
    await user.click(screen.getByRole('button', { name: 'Refresh' }));
    expect(await screen.findByText(/Couldn.t refresh\. Showing what loaded at 10:00\sAM\./)).toBeInTheDocument();
    expect(screen.getByText('Card for Test League A')).toBeInTheDocument();
  });

  it('offers a retry on a tab whose report could not load, while the other tab still works', async () => {
    const api = fakeApi({
      reports: vi.fn(async (kind: string) => (kind === 'daily' ? fail('server', 'The server had a problem (status 500).') : ok(reports('2026-11-16', [report(LEAGUE_A)])))),
    });
    const user = userEvent.setup();
    render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
    expect(await screen.findByRole('alert')).toHaveTextContent('status 500');
    await user.click(screen.getByRole('link', { name: 'This Week' }));
    expect(await screen.findByText('Card for Test League A')).toBeInTheDocument();
  });
});

describe('notifications', () => {
  /** The page's side of the service worker: it posts {type: 'OPEN', path} when a notification is tapped. */
  function serviceWorker() {
    const worker = new EventTarget();
    Object.defineProperty(navigator, 'serviceWorker', { value: worker, configurable: true });
    return (data: unknown) => act(() => void worker.dispatchEvent(new MessageEvent('message', { data })));
  }

  afterEach(() => {
    Reflect.deleteProperty(navigator, 'serviceWorker');
  });

  it('shows the control below the report, and turns them on from a tap', async () => {
    const user = userEvent.setup();
    const push = { platform: new FakeBrowser(), device: IPHONE_APP };
    render(<App auth={fakeAuth(true)} api={fakeApi()} codeSignIn={false} push={push} />);
    await user.click(await screen.findByRole('button', { name: 'Enable notifications' }));
    expect(await screen.findByRole('button', { name: 'Turn off' })).toBeInTheDocument();
  });

  it('offers nothing while signed out, and asks the push service for nothing', async () => {
    const api = fakeApi();
    const push = { platform: new FakeBrowser(), device: IPHONE_APP };
    render(<App auth={fakeAuth(false)} api={api} codeSignIn={false} push={push} />);
    await screen.findByRole('form', { name: 'Sign in' });
    expect(screen.queryByRole('button', { name: 'Enable notifications' })).toBeNull();
    expect(api.pushPublicKey).not.toHaveBeenCalled();
    expect(push.platform.subscription).not.toHaveBeenCalled();
  });

  it('goes to the tab a tapped notification names, and loads the latest reports', async () => {
    const send = serviceWorker();
    const api = fakeApi();
    render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
    await screen.findByRole('region', { name: 'Test League A' });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Refresh' })).toBeEnabled());
    expect(api.me).toHaveBeenCalledTimes(1);
    send({ type: 'OPEN', path: '/week' });
    expect(await screen.findByRole('heading', { level: 1, name: 'This Week' })).toBeInTheDocument();
    expect(window.location.pathname).toBe('/week');
    await waitFor(() => expect(api.me).toHaveBeenCalledTimes(2)); // the report it announced is fetched
  });

  it('stays on the new look for the daily report it already shows, and loads the latest', async () => {
    window.history.replaceState(null, '', '/new');
    const send = serviceWorker();
    const api = fakeApi();
    render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
    await screen.findByRole('heading', { level: 1, name: 'Test League A' });
    send({ type: 'OPEN', path: '/today' });
    await waitFor(() => expect(api.me).toHaveBeenCalledTimes(2));
    expect(window.location.pathname).toBe('/new');
    send({ type: 'OPEN', path: '/week' });
    expect(await screen.findByRole('heading', { level: 1, name: 'This Week' })).toBeInTheDocument();
  });

  it('ignores any other message from the service worker', async () => {
    const send = serviceWorker();
    const api = fakeApi();
    render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
    await screen.findByRole('region', { name: 'Test League A' });
    send({ type: 'SOMETHING_ELSE', path: '/week' });
    send('/week');
    send(null);
    send({ type: 'OPEN' });
    expect(screen.getByRole('heading', { level: 1, name: 'Today' })).toBeInTheDocument();
    expect(api.me).toHaveBeenCalledTimes(1);
  });
});

describe('locking a player from a card', () => {
  const PLAYER = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
  const GAME = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';
  const lockReport = () =>
    report(LEAGUE_B, {
      cards: [{ ...card(), id: 'lock-1', kind: 'lock_or_pass', title: 'Lock A Player: 52.0', data: { player_id: PLAYER, game_id: GAME } }],
    });
  const daily = () => ok(reports('2026-11-16', [report(LEAGUE_A), lockReport()]));

  it('shows the answer after a tap, and undoes it', async () => {
    const api = fakeApi({ reports: vi.fn(async () => daily()) });
    render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
    const section = await screen.findByRole('region', { name: 'Test League B' });
    await userEvent.click(within(section).getByRole('button', { name: 'I locked this' }));
    expect(api.lock).toHaveBeenCalledWith({ league_id: LEAGUE_B.id, player_id: PLAYER, game_id: GAME });
    expect(await within(section).findByText(/Locked\./)).toBeInTheDocument();

    await userEvent.click(within(section).getByRole('button', { name: 'Undo' }));
    expect(api.unlock).toHaveBeenCalledWith({ league_id: LEAGUE_B.id, player_id: PLAYER, game_id: GAME });
    expect(await within(section).findByRole('button', { name: 'I locked this' })).toBeInTheDocument();
  });

  it('shows a card as locked when the API already has the lock, after a reload', async () => {
    const api = fakeApi({
      reports: vi.fn(async () => daily()),
      locks: vi.fn(async () => ok({ locks: [{ league_id: LEAGUE_B.id, player_id: PLAYER, game_id: GAME, locked_at: '2026-11-16T14:00:00Z' }] })),
    });
    render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
    const section = await screen.findByRole('region', { name: 'Test League B' });
    expect(await within(section).findByText(/Locked\./)).toBeInTheDocument();
    expect(within(section).queryByRole('button', { name: 'I locked this' })).toBeNull();
  });

  it('still shows the button when the locks could not be loaded, and never hides the reports', async () => {
    const api = fakeApi({ reports: vi.fn(async () => daily()), locks: vi.fn(async () => fail('server', 'The server had a problem (status 500).')) });
    render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
    const section = await screen.findByRole('region', { name: 'Test League B' });
    expect(within(section).getByRole('button', { name: 'I locked this' })).toBeInTheDocument();
    expect(await screen.findByText('Card for Test League A')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  describe('when a refresh was reading while the tap happened', () => {
    const SAVED = { league_id: LEAGUE_B.id, player_id: PLAYER, game_id: GAME, locked_at: '2026-11-16T14:00:00Z' };
    const deferred = () => {
      let resolve: (value: ReturnType<typeof daily>) => void = () => undefined;
      const promise = new Promise<ReturnType<typeof daily>>((r) => (resolve = r));
      return { promise, resolve };
    };

    async function openThenRefresh(api: ReturnType<typeof fakeApi>) {
      render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
      const section = await screen.findByRole('region', { name: 'Test League B' });
      await waitFor(() => expect(screen.getByRole('button', { name: 'Refresh' })).toBeEnabled());
      return section;
    }

    it('keeps a lock tapped while the refresh was loading, and a later refresh brings the server answer', async () => {
      const pending = deferred();
      const api = fakeApi({
        reports: vi.fn(async () => daily()),
        locks: vi.fn(async () => ok({ locks: [] })), // the server answered before the tap
      });
      // Each load asks daily then weekly: the refresh's daily is the third call, held until the tap is done.
      api.reports.mockImplementation(async (kind: string) => {
        if (api.reports.mock.calls.length === 3 && kind === 'daily') return pending.promise;
        return daily();
      });
      const section = await openThenRefresh(api);
      await userEvent.click(screen.getByRole('button', { name: 'Refresh' }));
      await waitFor(() => expect(api.locks).toHaveBeenCalledTimes(2));

      await userEvent.click(within(section).getByRole('button', { name: 'I locked this' }));
      expect(await within(section).findByText(/Locked\./)).toBeInTheDocument();
      await act(async () => pending.resolve(daily()));
      await waitFor(() => expect(screen.getByRole('button', { name: 'Refresh' })).toBeEnabled());
      expect(within(section).getByText(/Locked\./)).toBeInTheDocument(); // the old answer didn't undo the tap

      // A refresh that starts after the tap does apply what the server says.
      await userEvent.click(screen.getByRole('button', { name: 'Refresh' }));
      await waitFor(() => expect(api.locks).toHaveBeenCalledTimes(3));
      expect(await within(section).findByRole('button', { name: 'I locked this' })).toBeInTheDocument();
    });

    it('keeps an undo made while the refresh was loading, and a later refresh brings the server answer', async () => {
      const pending = deferred();
      const api = fakeApi({
        reports: vi.fn(async () => daily()),
        locks: vi.fn(async () => ok({ locks: [SAVED] })), // the server answered before the undo
      });
      api.reports.mockImplementation(async (kind: string) => {
        if (api.reports.mock.calls.length === 3 && kind === 'daily') return pending.promise;
        return daily();
      });
      const section = await openThenRefresh(api);
      expect(within(section).getByText(/Locked\./)).toBeInTheDocument();
      await userEvent.click(screen.getByRole('button', { name: 'Refresh' }));
      await waitFor(() => expect(api.locks).toHaveBeenCalledTimes(2));

      await userEvent.click(within(section).getByRole('button', { name: 'Undo' }));
      expect(await within(section).findByRole('button', { name: 'I locked this' })).toBeInTheDocument();
      await act(async () => pending.resolve(daily()));
      await waitFor(() => expect(screen.getByRole('button', { name: 'Refresh' })).toBeEnabled());
      expect(within(section).getByRole('button', { name: 'I locked this' })).toBeInTheDocument();

      await userEvent.click(screen.getByRole('button', { name: 'Refresh' }));
      await waitFor(() => expect(api.locks).toHaveBeenCalledTimes(3));
      expect(await within(section).findByText(/Locked\./)).toBeInTheDocument();
    });
  });

  it('has no lock buttons on This Week', async () => {
    const api = fakeApi({ reports: vi.fn(async () => daily()) });
    render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
    await screen.findByRole('button', { name: 'I locked this' });
    await userEvent.click(screen.getByRole('link', { name: 'This Week' }));
    expect(await screen.findByRole('heading', { level: 1, name: 'This Week' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'I locked this' })).toBeNull();
  });
});
