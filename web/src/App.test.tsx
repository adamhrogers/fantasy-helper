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
import { FakeBrowser, IPHONE_APP, subscription } from './test-push-fixtures';

beforeEach(() => {
  window.history.replaceState(null, '', '/');
  window.localStorage.clear();
  vi.useFakeTimers({ toFake: ['Date'], now: NOW });
});

afterEach(() => {
  vi.useRealTimers();
});

const openMenu = async (user: ReturnType<typeof userEvent.setup>) => {
  const top = await screen.findByRole('banner');
  await user.click(within(top).getByRole('button', { name: /Test League/, expanded: false }));
};
/** Refresh from the menu, which stays open: its button says when the load is done. */
const refreshed = () => waitFor(() => expect(screen.getByRole('button', { name: 'Refresh' })).toBeEnabled());

describe('signed out', () => {
  it('shows the sign-in screen and nothing else, and asks the API for nothing', async () => {
    const api = fakeApi();
    render(<App auth={fakeAuth(false)} api={api} codeSignIn={false} />);
    expect(await screen.findByRole('form', { name: 'Sign in' })).toBeInTheDocument();
    expect(screen.queryByRole('banner')).toBeNull();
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
  it.each(['/', '/today', '/week', '/new'])('opens on the first league’s screen from %s, with no tabs', async (path) => {
    window.history.replaceState(null, '', path); // the old addresses: a bookmark, or a notification
    const api = fakeApi();
    render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
    expect(await screen.findByRole('heading', { level: 1, name: 'Test League A' })).toBeInTheDocument();
    expect(await screen.findByText('Card for Test League A')).toBeInTheDocument();
    expect(screen.queryByRole('navigation')).toBeNull();
    expect(api.reports.mock.calls).toEqual([['daily']]); // the weekly report isn't shown, so it isn't asked for
  });

  it('has its own colors before and after the sign-in, dark until the person switches', async () => {
    const auth = fakeAuth(false);
    const user = userEvent.setup();
    render(<App auth={auth} api={fakeApi()} codeSignIn={false} />);
    await screen.findByRole('form', { name: 'Sign in' });
    expect(document.documentElement).toHaveAttribute('data-look', 'dark');
    auth.emit(true);
    await user.click(await screen.findByRole('button', { name: 'Switch to light mode' }));
    auth.emit(false);
    await screen.findByRole('form', { name: 'Sign in' });
    expect(document.documentElement).toHaveAttribute('data-look', 'light');
  });

  it('shows who is signed in and signs out on request', async () => {
    const auth = fakeAuth(true);
    const user = userEvent.setup();
    render(<App auth={auth} api={fakeApi()} codeSignIn={false} />);
    await screen.findByText('Card for Test League A');
    await openMenu(user);
    expect(screen.getByText(/Report built 6:19\sAM · Signed in as Test User/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Sign out' }));
    expect(auth.signOut).toHaveBeenCalled();
  });

  it('refreshes on request', async () => {
    const api = fakeApi();
    const user = userEvent.setup();
    render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
    await openMenu(user);
    await refreshed();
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
    expect(await screen.findByRole('heading', { level: 1, name: 'Test League A' })).toBeInTheDocument();
  });

  it('keeps showing the report it has when a refresh fails, and says so', async () => {
    // The report loads once, then every later request fails (the connection dropped).
    let loaded = false;
    const api = fakeApi({
      reports: vi.fn(async () => {
        if (loaded) return fail('network');
        loaded = true;
        return ok(reports('2026-11-16', [report(LEAGUE_A), report(LEAGUE_B)]));
      }),
    });
    const user = userEvent.setup();
    render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
    await screen.findByText('Card for Test League A');
    await openMenu(user);
    await refreshed();
    await user.click(screen.getByRole('button', { name: 'Refresh' }));
    expect(await screen.findByText(/Couldn.t refresh\. Showing what loaded at 10:00\sAM\./)).toBeInTheDocument();
    expect(screen.getByText('Card for Test League A')).toBeInTheDocument();
  });

  it('offers a retry when the report could not load, and the menu still works', async () => {
    const api = fakeApi();
    api.reports.mockResolvedValueOnce(fail('server', 'The server had a problem (status 500).'));
    const user = userEvent.setup();
    render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
    expect(await screen.findByRole('alert')).toHaveTextContent('status 500');
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await screen.findByText('Card for Test League A')).toBeInTheDocument();
    await openMenu(user);
    expect(screen.getByRole('button', { name: 'Sign out' })).toBeInTheDocument();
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

  it('shows the control in the menu, and turns them on from a tap', async () => {
    const user = userEvent.setup();
    const push = { platform: new FakeBrowser(), device: IPHONE_APP };
    render(<App auth={fakeAuth(true)} api={fakeApi()} codeSignIn={false} push={push} />);
    await openMenu(user);
    await user.click(await screen.findByRole('button', { name: 'Enable notifications' }));
    expect(await screen.findByRole('button', { name: 'Turn off' })).toBeInTheDocument();
  });

  it('saves this phone’s address again each time the app opens, with the menu closed', async () => {
    const api = fakeApi();
    const platform = new FakeBrowser();
    platform.state = 'granted';
    platform.current = subscription();
    render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} push={{ platform, device: IPHONE_APP }} />);
    await waitFor(() => expect(api.saveSubscription).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole('region', { name: 'Notifications' })).toBeNull();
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

  it.each(['/today', '/week'])('loads the latest report when one is tapped (%s, from an older server too)', async (path) => {
    const send = serviceWorker();
    const api = fakeApi();
    render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
    await screen.findByText('Card for Test League A');
    expect(api.me).toHaveBeenCalledTimes(1);
    send({ type: 'OPEN', path });
    await waitFor(() => expect(api.me).toHaveBeenCalledTimes(2));
    expect(screen.getByRole('heading', { level: 1, name: 'Test League A' })).toBeInTheDocument();
  });

  it('ignores any other message from the service worker', async () => {
    const send = serviceWorker();
    const api = fakeApi();
    render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
    await screen.findByText('Card for Test League A');
    send({ type: 'SOMETHING_ELSE', path: '/today' });
    send('/today');
    send(null);
    expect(api.me).toHaveBeenCalledTimes(1);
  });
});

describe('locking a player from a card, on a day its screen couldn’t be built', () => {
  beforeEach(() => window.localStorage.setItem('fh-look-league', LEAGUE_B.id));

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
    await screen.findByText('Lock A Player: 52.0');
    const section = screen.getByRole('main');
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
    await screen.findByText('Lock A Player: 52.0');
    const section = screen.getByRole('main');
    expect(await within(section).findByText(/Locked\./)).toBeInTheDocument();
    expect(within(section).queryByRole('button', { name: 'I locked this' })).toBeNull();
  });

  it('still shows the button when the locks could not be loaded, and never hides the reports', async () => {
    const api = fakeApi({ reports: vi.fn(async () => daily()), locks: vi.fn(async () => fail('server', 'The server had a problem (status 500).')) });
    render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
    await screen.findByText('Lock A Player: 52.0');
    const section = screen.getByRole('main');
    expect(within(section).getByRole('button', { name: 'I locked this' })).toBeInTheDocument();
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
      await screen.findByText('Lock A Player: 52.0');
    const section = screen.getByRole('main');
      await openMenu(userEvent.setup());
      await refreshed();
      return section;
    }

    it('keeps a lock tapped while the refresh was loading, and a later refresh brings the server answer', async () => {
      const pending = deferred();
      const api = fakeApi({
        reports: vi.fn(async () => daily()),
        locks: vi.fn(async () => ok({ locks: [] })), // the server answered before the tap
      });
      // The refresh's report is the second call, held until the tap is done.
      api.reports.mockImplementation(async () => (api.reports.mock.calls.length === 2 ? pending.promise : daily()));
      const section = await openThenRefresh(api);
      await userEvent.click(screen.getByRole('button', { name: 'Refresh' }));
      await waitFor(() => expect(api.locks).toHaveBeenCalledTimes(2));

      await userEvent.click(within(section).getByRole('button', { name: 'I locked this' }));
      expect(await within(section).findByText(/Locked\./)).toBeInTheDocument();
      await act(async () => pending.resolve(daily()));
      await refreshed();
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
      api.reports.mockImplementation(async () => (api.reports.mock.calls.length === 2 ? pending.promise : daily()));
      const section = await openThenRefresh(api);
      expect(within(section).getByText(/Locked\./)).toBeInTheDocument();
      await userEvent.click(screen.getByRole('button', { name: 'Refresh' }));
      await waitFor(() => expect(api.locks).toHaveBeenCalledTimes(2));

      await userEvent.click(within(section).getByRole('button', { name: 'Undo' }));
      expect(await within(section).findByRole('button', { name: 'I locked this' })).toBeInTheDocument();
      await act(async () => pending.resolve(daily()));
      await refreshed();
      expect(within(section).getByRole('button', { name: 'I locked this' })).toBeInTheDocument();

      await userEvent.click(screen.getByRole('button', { name: 'Refresh' }));
      await waitFor(() => expect(api.locks).toHaveBeenCalledTimes(3));
      expect(await within(section).findByText(/Locked\./)).toBeInTheDocument();
    });
  });
});
